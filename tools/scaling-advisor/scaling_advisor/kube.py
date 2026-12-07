"""Every Kubernetes call goes through kubectl, so the advisor sees the same kubeconfig, context,
credentials and exec plugins as the user's own kubectl.

Adapted from llm-d-autoscaling-research tools/cv.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import List, Optional


class KubectlError(RuntimeError):
    def __init__(self, args: List[str], code: int, stderr: str):
        self.args_ = args
        self.code = code
        self.stderr = stderr.strip()
        super().__init__(f"kubectl {' '.join(args)}: {self.stderr or f'exit {code}'}")

    @property
    def forbidden(self) -> bool:
        return "forbidden" in self.stderr.lower()

    @property
    def not_found(self) -> bool:
        s = self.stderr.lower()
        return "notfound" in s.replace(" ", "") or "the server doesn't have a resource type" in s


class Kube:
    def __init__(self, context: Optional[str] = None, kubeconfig: Optional[str] = None,
                 kubectl: Optional[str] = None):
        self.context = context
        self.kubeconfig = kubeconfig
        self.kubectl = kubectl or os.environ.get("SCALING_ADVISOR_KUBECTL") or "kubectl"

    def global_flags(self) -> List[str]:
        flags = []
        if self.kubeconfig:
            flags += ["--kubeconfig", self.kubeconfig]
        if self.context:
            flags += ["--context", self.context]
        return flags

    def check(self) -> None:
        if not shutil.which(self.kubectl):
            raise SystemExit(f"scaling-advisor: {self.kubectl} not found on PATH")

    def run(self, args: List[str], timeout: float = 60) -> str:
        cmd = [self.kubectl] + self.global_flags() + args
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            raise SystemExit(f"scaling-advisor: {self.kubectl} not found on PATH")
        except subprocess.TimeoutExpired:
            raise KubectlError(args, -1, f"timed out after {timeout:.0f}s")
        if p.returncode != 0:
            raise KubectlError(args, p.returncode, p.stderr)
        return p.stdout

    def json(self, args: List[str], timeout: float = 60):
        return json.loads(self.run(args + ["-o", "json"], timeout=timeout))

    def current_context(self) -> str:
        if self.context:
            return self.context
        try:
            return self.run(["config", "current-context"]).strip()
        except KubectlError:
            return "default"

    def current_namespace(self) -> str:
        try:
            ns = self.run(["config", "view", "--minify",
                           "-o", "jsonpath={.contexts[0].context.namespace}"]).strip()
        except KubectlError:
            ns = ""
        return ns or "default"

    def bearer_token(self) -> Optional[str]:
        """The kubeconfig user's static token, if it has one (OpenShift `oc login` does)."""
        try:
            tok = self.run(["config", "view", "--minify", "--raw",
                            "-o", "jsonpath={.users[0].user.token}"]).strip()
        except KubectlError:
            return None
        return tok or None

    def get_raw(self, path: str, timeout: float = 120) -> str:
        return self.run(["get", "--raw", path], timeout=timeout)

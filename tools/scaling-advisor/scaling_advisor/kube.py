"""Every Kubernetes call goes through kubectl, so the advisor sees the same kubeconfig, context,
credentials and exec plugins as the user's own kubectl.

Adapted from llm-d-autoscaling-research tools/cv.
"""
from __future__ import annotations

import atexit
import base64
import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Dict, List, Optional, Tuple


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
    def unauthorized(self) -> bool:
        """The API server rejects the credentials: expired, revoked or wrong (HTTP 401)."""
        s = self.stderr.lower()
        return "unauthorized" in s or "must be logged in" in s

    @property
    def no_credentials(self) -> bool:
        """kubectl cannot get credentials: an exec plugin or auth provider fails."""
        s = self.stderr.lower()
        return "getting credentials" in s or "exec plugin" in s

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

    def credentials(self, now: Optional[float] = None) -> dict:
        """Whether the cluster accepts the kube context's credentials: {"ok", "expired",
        "expires" (seconds since the epoch, when the token says), "message"}. A static token
        that is a JWT gives its expiry without a call; any other (an OpenShift token, an
        exec plugin, a client certificate) is tried on /api, which only an authenticated
        user may read."""
        now = time.time() if now is None else now
        ctx = self.current_context()
        exp = jwt_expiry(self.bearer_token() or "")
        if exp is not None and exp <= now:
            return {"ok": False, "expired": True, "expires": exp,
                    "message": f"The token of kube context {ctx} expired "
                               f"{_ago(now - exp)} ago, at "
                               f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(exp))}. "
                               f"Log in again, for example with `oc login`, then pick the "
                               f"cluster again."}
        try:
            self.run(["get", "--raw", "/api"], timeout=20)
        except KubectlError as e:
            if e.unauthorized:
                return {"ok": False, "expired": True, "expires": exp,
                        "message": f"The cluster rejects the credentials of kube context "
                                   f"{ctx}: they have expired or been revoked. Log in again, "
                                   f"for example with `oc login` or your cloud provider's "
                                   f"CLI, then pick the cluster again."}
            if e.no_credentials:
                return {"ok": False, "expired": True, "expires": exp,
                        "message": f"kubectl cannot get credentials for kube context {ctx}: "
                                   f"{e.stderr}. Log in again, then pick the cluster again."}
            return {"ok": False, "expired": False, "expires": exp,
                    "message": f"Cannot reach the cluster of kube context {ctx}: "
                               f"{e.stderr or e}."}
        return {"ok": True, "expired": False, "expires": exp, "message": ""}

    def get_raw(self, path: str, timeout: float = 120) -> str:
        return self.run(["get", "--raw", path], timeout=timeout)

    def proxy_url(self) -> str:
        """The address of a `kubectl proxy` to the API server, started on first use and stopped
        when the process exits. Unlike `get --raw`, it passes a request's headers on."""
        key = (self.kubectl, self.kubeconfig, self.context)
        with _proxies_lock:
            p = _proxies.get(key)
            if p and p[0].poll() is None:
                return p[1]
            cmd = [self.kubectl] + self.global_flags() + ["proxy", "--port=0",
                                                          "--address=127.0.0.1"]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True)
            except FileNotFoundError:
                raise SystemExit(f"scaling-advisor: {self.kubectl} not found on PATH")
            line = proc.stdout.readline() if proc.stdout else ""
            m = re.search(r"Starting to serve on ([\w.\-\[\]:]+)", line)
            if not m:
                proc.kill()
                rest = proc.stdout.read() if proc.stdout else ""
                raise KubectlError(["proxy"], proc.wait(), line + rest)
            # Keep reading what it logs, so a full pipe never blocks it.
            threading.Thread(target=lambda: [None for _ in proc.stdout], daemon=True).start()
            url = f"http://{m.group(1)}"
            _proxies[key] = (proc, url)
            return url


_proxies: Dict[Tuple, Tuple[subprocess.Popen, str]] = {}
_proxies_lock = threading.Lock()


@atexit.register
def stop_proxies() -> None:
    """Stop every `kubectl proxy` started, as the process does when it exits."""
    with _proxies_lock:
        for proc, _ in _proxies.values():
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
        _proxies.clear()


def jwt_expiry(token: str) -> Optional[float]:
    """The `exp` claim of a JWT (a service account's or an OIDC token); None for any other."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        return float(claims["exp"])
    except (ValueError, KeyError, TypeError):
        return None


def _ago(seconds: float) -> str:
    for unit, n in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= n:
            k = int(seconds // n)
            return f"{k} {unit}{'' if k == 1 else 's'}"
    return "less than a minute"

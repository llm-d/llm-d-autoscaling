"""The llm-d-router Coordinator in front of a model, read from its Deployment and configuration.

The Coordinator (llm-d-router cmd/coordinator, image llm-d-router-coordinator) is the other
way llm-d runs P/D: a Deployment behind the Gateway's client routes that runs each request
through a pipeline of steps, and sends each phase back through the Gateway tagged with an
`x-llm-d-epp-profile: encode|prefill|decode` header for the EPP to place. Its decode pods
run no routing sidecar. It knows no pod, pool or selector: its configuration names only the
Gateway's address, so the advisor finds it by its image, not from the InferencePool.

  Deployment -> the `coordinator` container's --config (default
  /config/coordinator/coordinator.yaml) -> the ConfigMap mounted over it -> its key:

    gateway:
      address: http://<gateway>:80
    pipeline:
      steps:
        - type: conditional-decode   # decode first; a 412 from the EPP means prefill
        - type: prefill
        - type: decode

Each step that calls the Gateway is one EPP request, so the EPP's request metrics count a
client request once per phase it goes through. Behind one EPP per role, the EPP of a role
whose step runs once for every request counts each request once (see `once`). The
Coordinator's own llm_d_coordinator_request_total is no substitute: it is incremented when a
request finishes, so its rate is the departure rate, which lags arrivals by each request's
duration.

Two topologies: one EPP and InferencePool span every role, with a scheduling profile per
phase; or one EPP and InferencePool per role (the "3 EPPs" variant). Either way the pools
front one model, which `discover` lists with all of them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from . import eppconfig, yamlsub
from .kube import Kube, KubectlError

DEFAULT_CONFIG = "/config/coordinator/coordinator.yaml"   # Dockerfile.coordinator ENTRYPOINT
# The steps that send a phase through the Gateway, and the role whose pods serve it.
PHASES = {"conditional-decode": "decode", "encode": "encode", "prefill": "prefill",
          "decode": "decode"}


@dataclass
class Coordinator:
    deployment: str
    namespace: str
    labels: Dict[str, str] = field(default_factory=dict)   # its pods' labels
    image: str = ""
    replicas: int = 1
    ready: int = 0
    steps: List[str] = field(default_factory=list)
    gateway: str = ""
    source: str = ""            # where the configuration comes from, in words
    error: str = ""             # why the configuration cannot be read

    def roles(self) -> List[str]:
        """The roles the pipeline sends work to, in pipeline order."""
        return list(dict.fromkeys(PHASES[s] for s in self.steps if s in PHASES))

    def calls(self) -> int:
        """How many EPP requests one client request can make: one per phase step."""
        return sum(1 for s in self.steps if s in PHASES)

    def calls_through(self, role: str, epps_of: Dict[str, Set[str]]) -> int:
        """How many EPP requests one client request can make to the EPPs that place `role`'s
        phase: every phase step when one EPP places every role, only that role's behind one
        EPP per role. `epps_of` maps each role to the EPPs (their jobs) that place it."""
        mine = epps_of.get(role, set())
        return sum(1 for s in self.steps if s in PHASES and epps_of.get(PHASES[s], set()) & mine)

    def once(self, role: str) -> bool:
        """Does every client request send exactly one phase to `role`? Its only step must be
        prefill or decode, and no conditional-decode may decide whether the others run;
        encode runs only for requests with media."""
        mine = [s for s in self.steps if PHASES.get(s) == role]
        return (len(mine) == 1 and mine[0] in ("prefill", "decode")
                and "conditional-decode" not in self.steps)

    def pipeline(self) -> str:
        return " → ".join(self.steps) or "an unknown pipeline"


def _container(spec: dict) -> Optional[dict]:
    """The container that runs a Coordinator image, whatever its name."""
    return next((c for c in spec.get("containers") or []
                 if "coordinator" in str(c.get("image", "")).rsplit("/", 1)[-1]), None)


def _flag(args: List[str], name: str) -> str:
    for i, a in enumerate(args):
        if a in (name, "-" + name.lstrip("-")) and i + 1 < len(args):
            return args[i + 1]
        if a.startswith((name + "=", "-" + name.lstrip("-") + "=")):
            return a.split("=", 1)[1]
    return ""


def find(kube: Kube, ns: str, deployments: Optional[List[dict]] = None) -> List[Coordinator]:
    """The Coordinators in `ns`, each with its configuration read. Empty when Deployments
    cannot be listed."""
    if deployments is None:
        try:
            deployments = kube.json(["get", "deployments", "-n", ns],
                                    timeout=30).get("items", [])
        except KubectlError:
            return []
    out = []
    for d in deployments:
        tpl = (d.get("spec") or {}).get("template") or {}
        pod = tpl.get("spec") or {}
        c = _container(pod)
        if c is None:
            continue
        co = Coordinator(deployment=d["metadata"]["name"], namespace=ns,
                         labels=(tpl.get("metadata") or {}).get("labels") or {},
                         image=str(c.get("image") or ""),
                         replicas=int((d.get("spec") or {}).get("replicas", 1)),
                         ready=int((d.get("status") or {}).get("readyReplicas", 0) or 0))
        args = [str(a) for a in (c.get("command") or []) + (c.get("args") or [])]
        path = _flag(args, "--config") or DEFAULT_CONFIG
        text, co.source, co.error = eppconfig.mounted(kube, ns, pod, c, path, "--config")
        if not co.error:
            parse(text, co)
        out.append(co)
    return out


def parse(text: str, co: Coordinator) -> None:
    """Read the pipeline's steps and the Gateway's address from a Coordinator configuration."""
    try:
        doc = yamlsub.load(text) or {}
    except Exception as e:  # noqa: BLE001  (a config the subset cannot read)
        co.error = f"cannot parse the Coordinator's configuration: {e}"
        return
    pipe = doc.get("pipeline") or {}
    co.steps = [str(s.get("type")) for s in (pipe.get("steps") or [])
                if isinstance(s, dict) and s.get("type")]
    co.gateway = str((doc.get("gateway") or {}).get("address") or "")
    if not co.steps:
        co.error = "its configuration lists no pipeline steps"


def pick(found: List[Coordinator], selector: Dict[str, str],
         name: str = "") -> Optional[Coordinator]:
    """The Coordinator in front of a pool: the one named, the only one, or the only one whose
    pods share a label with the pool's selector. None when none or several are left."""
    if name:
        return next((c for c in found if c.deployment == name), None)
    if len(found) == 1:
        return found[0]
    near = [c for c in found if any(c.labels.get(k) == v for k, v in selector.items())]
    return near[0] if len(near) == 1 else None

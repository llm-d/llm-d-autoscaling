"""Find the llm-d stack a template scales: one InferencePool, its EPP and its workloads by
role (Deployments, or LeaderWorkerSets, which a DisaggregatedSet may own), then the label
selectors its metrics carry in Prometheus.

The values it fills, for templates to use:
  namespace, pool, epp.service, epp.job, epp.selector,
  <role>.deployment, <role>.selector, <role>.epp.selector, <role>.size  (per role: prefill,
  decode, ...; size is the pods per replica, a LeaderWorkerSet's group size, else 1)
  coordinator.deployment, coordinator.selector  (when a Coordinator fronts the stack)
  model  (the model the pods run, their llm-d.ai/model label, when they carry one)

A stack behind an llm-d-router Coordinator may have one InferencePool and EPP per role (see
coordinator.py). Those pools are followed as one stack: epp.selector picks every role's EPP,
and <role>.epp.selector the one EPP that places that role's phase.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import coordinator
from .kube import Kube, KubectlError
from .prom import Prom, PromError

POOL_RESOURCES = ("inferencepools.inference.networking.k8s.io",
                  "inferencepools.inference.networking.x-k8s.io")
ROLE_LABELS = ("llm-d.ai/role", "llm-d.ai/llm-d-role", "disaggregatedset.x-k8s.io/role")
MODEL_LABEL = "llm-d.ai/model"     # the model the stack's pods run
LWS = "leaderworkersets.leaderworkerset.x-k8s.io"
# Labels a scrape may stamp with the role: the benchmark PodMonitors' `role`, and the pod
# label `llm-d.ai/role` as Prometheus names it.
METRIC_ROLE_LABELS = ("role", "llm_d_ai_role")


# --set keys that pick what discovery follows, which a template need not use.
CHOICES = ("coordinator.deployment",)


class DiscoveryError(RuntimeError):
    pass


def pod_regex(name: str, kind: str = "Deployment", identity: str = "") -> str:
    """The pods of one workload. A Deployment's are <name>-<pod-template-hash>-<5 characters>,
    anchored on the hash, so `x-decode` does not match the pods of `x-decode-canary`. The API
    server cuts the part before those 5 characters to 58, so the pods of a long name lose the
    hyphen after the hash: they are exactly 63 characters. A LeaderWorkerSet's are
    <name>-<group> (the leaders) and <name>-<group>-<worker>; with groupIdentity Hash its leaders
    are the pods of its leader Deployment, and each group's workers are <leader pod>-<worker>."""
    if kind == "LeaderWorkerSet" and identity == "Hash":
        return name.replace(".", "\\.") + "-[0-9a-z]+-[0-9a-z]{5}(-[0-9]+)?"
    if kind == "LeaderWorkerSet":
        return name.replace(".", "\\.") + "-[0-9]+(-[0-9]+)?"
    regex = name.replace(".", "\\.") + "-[0-9a-z]+-[0-9a-z]{5}"
    if len(name) >= 47:     # with a hash of up to 10 characters, past 58
        head = (name + "-")[:58]
        # only the characters Kubernetes generates in hashes and suffixes, which keeps out most
        # longer siblings; a name near 57 characters is cut before they differ
        regex += "|" + head.replace(".", "\\.") + "[bcdfghjklmnpqrstvwxz2456789]{%d}" % (63 - len(head))
    return regex


def _re_literal(v: str) -> str:
    """`v` as a PromQL regular expression that matches only itself."""
    return re.sub(r"([\\.^$*+?()\[\]{}|])", r"\\\1", v)


def q(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


@dataclass
class Role:
    name: str
    deployment: str        # the workload's name, a Deployment or a LeaderWorkerSet
    replicas: int          # pods, or a LeaderWorkerSet's groups
    ready: int
    selector: str = ""
    gpus: int = 0          # GPUs per replica: the pod's */gpu limits, or the whole group's
    kind: str = "Deployment"
    size: int = 1          # pods per replica: a LeaderWorkerSet's group size
    owner: str = ""        # the DisaggregatedSet that owns the LeaderWorkerSet, if any
    identity: str = ""     # a LeaderWorkerSet's groupIdentity: "Hash", or "" for Ordinal
    set_role: str = ""     # the role's name in its DisaggregatedSet, when one owns it

    def scale_targets(self) -> List[Tuple[str, str]]:
        """What a ScaledObject's scaleTargetRef names to scale this role, as (kind, name):
        the workload itself (any kind), and for a role a DisaggregatedSet owns, the set's
        DisaggregatedSetRoleScaler <set>-<role>."""
        out = [("", self.deployment)]
        if self.owner:
            out.append(("DisaggregatedSetRoleScaler", f"{self.owner}-{self.set_role or self.name}"))
        return out

    @property
    def runs_as(self) -> str:
        """The kind whose replica counts kube-state-metrics reports for the role: a
        LeaderWorkerSet with groupIdentity Hash manages its leaders through a Deployment of
        its own name, one with Ordinal through a StatefulSet."""
        if self.kind == "LeaderWorkerSet" and self.identity == "Hash":
            return "Deployment"
        return self.kind

    def workload(self) -> str:
        """`Deployment x`, or `LeaderWorkerSet x of DisaggregatedSet y`."""
        return f"{self.kind} {self.deployment}" + (
            f" of DisaggregatedSet {self.owner}" if self.owner else "")

    def counted(self, n: int) -> str:
        """`n replicas`, or for a LeaderWorkerSet `n groups of 4 pods`."""
        if self.kind == "LeaderWorkerSet":
            return (f"{n} group{'' if n == 1 else 's'} of {self.size} "
                    f"pod{'' if self.size == 1 else 's'}")
        return f"{n} replica{'' if n == 1 else 's'}"


@dataclass
class Workload:
    kind: str
    name: str
    labels: Dict[str, str]   # its pods' labels
    replicas: int
    ready: int
    gpus: int
    size: int = 1
    owner: str = ""
    identity: str = ""     # a LeaderWorkerSet's groupIdentity: "Hash", or "" for Ordinal
    proxy: str = ""        # the routing proxy container its pods run, if any


def gpus_per_pod(deployment: dict) -> int:
    return _pod_gpus((deployment.get("spec", {}).get("template") or {}).get("spec") or {})


def routing_proxy(spec: dict) -> str:
    """The llm-d routing sidecar a pod runs in front of vLLM (llm-d-routing-sidecar, which
    the router chart names routing-proxy, usually as an init container that keeps running):
    its container name, or "". In P/D it sends each request's prefill to the prefill pod the
    EPP picked, so decode pods that run it need no Coordinator."""
    for c in (spec.get("initContainers") or []) + (spec.get("containers") or []):
        if c.get("name") == "routing-proxy" or "routing-sidecar" in str(c.get("image") or ""):
            return str(c.get("name") or "routing-proxy")
    return ""


def _pod_gpus(spec: dict) -> int:
    total = 0
    for c in spec.get("containers") or []:
        res = c.get("resources") or {}
        lim = {**(res.get("requests") or {}), **(res.get("limits") or {})}
        for k, v in lim.items():
            if k.endswith("/gpu"):
                try:
                    total += int(float(str(v)))
                except ValueError:
                    pass
    return total


@dataclass
class Stack:
    namespace: str
    pool: str
    epp_service: str
    epp_job: str = ""
    epp_deployment: str = ""   # the EPP's Deployment, when known
    roles: Dict[str, Role] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    # One EPP per role, behind a Coordinator: the role's EPP Service, and its job.
    epps: Dict[str, str] = field(default_factory=dict)
    epp_jobs: Dict[str, str] = field(default_factory=dict)
    coordinator: Optional[coordinator.Coordinator] = None
    model: str = ""            # the model its pods run, their llm-d.ai/model label

    def values(self) -> Dict[str, str]:
        ns = q(self.namespace)
        jobs = sorted(set(self.epp_jobs.values()) | {self.epp_job})
        v = {"namespace": self.namespace, "pool": self.pool, "epp.service": self.epp_service,
             "epp.job": self.epp_job,
             "epp.selector": f"namespace={ns},job={q(self.epp_job)}" if len(jobs) == 1 else
             f"namespace={ns},job=~{q('|'.join(map(_re_literal, jobs)))}"}
        if self.model:
            v["model"] = self.model
        for r in self.roles.values():
            v[f"{r.name}.deployment"] = r.deployment
            v[f"{r.name}.selector"] = r.selector
            v[f"{r.name}.epp.selector"] = (f"namespace={ns},job={q(self.epp_jobs[r.name])}"
                                           if r.name in self.epp_jobs else v["epp.selector"])
            v[f"{r.name}.size"] = str(r.size)
        if self.coordinator:
            v["coordinator.deployment"] = self.coordinator.deployment
            v["coordinator.selector"] = (f"namespace={ns},"
                                         f"pod=~{q(pod_regex(self.coordinator.deployment))}")
        return v


def workloads(kube: Kube, ns: str) -> List[Workload]:
    """The Deployments and LeaderWorkerSets in `ns`. Raises KubectlError when Deployments
    cannot be listed; LeaderWorkerSets that cannot be (not installed, or not allowed) are
    left out."""
    out = []
    for d in kube.json(["get", "deployments", "-n", ns], timeout=30).get("items", []):
        # A LeaderWorkerSet with groupIdentity Hash manages its leaders through a
        # Deployment it owns: the LeaderWorkerSet is the workload, not that Deployment.
        if any(r.get("kind") == "LeaderWorkerSet"
               for r in d["metadata"].get("ownerReferences") or []):
            continue
        out.append(Workload(
            kind="Deployment", name=d["metadata"]["name"],
            labels=((d.get("spec", {}).get("template") or {}).get("metadata") or {})
            .get("labels") or {},
            replicas=int(d.get("spec", {}).get("replicas", 1)),
            ready=int(d.get("status", {}).get("readyReplicas", 0) or 0),
            gpus=gpus_per_pod(d),
            proxy=routing_proxy((d.get("spec", {}).get("template") or {}).get("spec") or {})))
    try:
        sets = kube.json(["get", LWS, "-n", ns], timeout=30).get("items", [])
    except KubectlError:
        sets = []
    for w in sets:
        out.append(_lws(w))
    return out


def _lws(w: dict) -> Workload:
    """A LeaderWorkerSet as a workload: a replica is a group of `size` pods, a leader and
    its workers, and the leader uses the worker template unless it has its own."""
    lwt = (w.get("spec") or {}).get("leaderWorkerTemplate") or {}
    worker = lwt.get("workerTemplate") or {}
    leader = lwt.get("leaderTemplate") or worker
    size = int(lwt.get("size", 1) or 1)
    labels = {**((worker.get("metadata") or {}).get("labels") or {}),
              **((leader.get("metadata") or {}).get("labels") or {})}
    owner = next((r.get("name", "") for r in w["metadata"].get("ownerReferences") or []
                  if r.get("kind") == "DisaggregatedSet"), "")
    return Workload(kind="LeaderWorkerSet", name=w["metadata"]["name"], labels=labels,
                    replicas=int((w.get("spec") or {}).get("replicas", 1)),
                    ready=int((w.get("status") or {}).get("readyReplicas", 0) or 0),
                    gpus=_pod_gpus(leader.get("spec") or {})
                    + (size - 1) * _pod_gpus(worker.get("spec") or {}),
                    size=size, owner=owner,
                    proxy=routing_proxy(leader.get("spec") or {}),
                    identity=str((w.get("spec") or {}).get("groupIdentity") or "")
                    .replace("Ordinal", ""))


def refresh(kube: Kube, ns: str, role: Role) -> None:
    """Re-read one role's size from the API server."""
    if role.kind == "LeaderWorkerSet":
        w = _lws(kube.json(["get", LWS, role.deployment, "-n", ns]))
    else:
        d = kube.json(["get", "deployment", role.deployment, "-n", ns])
        w = Workload("Deployment", role.deployment, {},
                     int(d.get("spec", {}).get("replicas", role.replicas)),
                     int(d.get("status", {}).get("readyReplicas", 0) or 0), role.gpus)
    role.replicas, role.ready = w.replicas, w.ready


def search_pools(kube: Kube, namespace: Optional[str]) -> Tuple[List[dict], str]:
    """InferencePools the user can see, in `namespace` or everywhere, and where it looked:
    the namespace, or "" for all of them. A user who may not list across namespaces gets
    the kube context's namespace instead."""
    scope, denied = namespace or "", ""
    for res in POOL_RESOURCES:
        try:
            items = kube.json(["get", res] + (["-n", scope] if scope else ["-A"]),
                              timeout=30).get("items", [])
        except KubectlError as e:
            _raise_on_credentials(kube, e)
            if not e.forbidden:
                continue
            if scope:
                denied = scope
                continue
            scope = kube.current_namespace()
            try:
                items = kube.json(["get", res, "-n", scope], timeout=30).get("items", [])
            except KubectlError as e2:
                _raise_on_credentials(kube, e2)
                denied = scope if e2.forbidden else denied
                continue
        out = []
        for it in items:
            md, spec = it.get("metadata", {}), it.get("spec", {})
            sel = spec.get("selector", {}) or {}
            sel = sel.get("matchLabels", sel) if isinstance(sel, dict) else {}
            ext = spec.get("endpointPickerRef") or spec.get("extensionRef") or {}
            out.append({"namespace": md.get("namespace", ""), "name": md.get("name", ""),
                        "selector": sel, "epp": ext.get("name", "")})
        if out:
            return coordinated(kube, out), scope
    # No InferencePool to read, or none readable: the EPP pods name their pool.
    found, scope = _search(kube, namespace or "", "pods")
    if found is not None:
        out = epp_stacks(kube, found)
        if out:
            return coordinated(kube, out), scope
    if denied:
        raise DiscoveryError(f"you may not list InferencePools in namespace {denied}, and "
                             f"no EPP pod there names one; enter a namespace you have "
                             f"access to")
    return [], scope


def _search(kube: Kube, scope: str, res: str) -> Tuple[Optional[List[dict]], str]:
    """List `res` in `scope`, or everywhere when it is "", falling back to the kube context's
    namespace when listing everywhere is forbidden. None when it cannot be listed."""
    try:
        return kube.json(["get", res] + (["-n", scope] if scope else ["-A"]),
                         timeout=30).get("items", []), scope
    except KubectlError as e:
        _raise_on_credentials(kube, e)
        if scope or not e.forbidden:
            return None, scope
    scope = kube.current_namespace()
    try:
        return kube.json(["get", res, "-n", scope], timeout=30).get("items", []), scope
    except KubectlError as e:
        _raise_on_credentials(kube, e)
        return None, scope


def _raise_on_credentials(kube: Kube, e: KubectlError) -> None:
    """Expired or missing credentials fail every call: say so, rather than report that
    the cluster holds nothing."""
    if e.unauthorized or e.no_credentials:
        raise DiscoveryError(kube.credentials().get("message") or str(e)) from e


def _epp_container(pod_spec: dict) -> Optional[dict]:
    containers = pod_spec.get("containers") or []
    return next((c for c in containers if c.get("name") == "epp"), None) or next(
        (c for c in containers if any(a.startswith(("--pool-name", "--endpoint-selector"))
                                      for a in map(str, (c.get("command") or [])
                                                   + (c.get("args") or [])))), None)


def _flag(args: List[str], name: str) -> str:
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return ""


def _owner(pod: dict) -> str:
    """The Deployment that runs a pod: its ReplicaSet's name without the template hash."""
    md = pod.get("metadata", {})
    h = (md.get("labels") or {}).get("pod-template-hash", "")
    for ref in md.get("ownerReferences") or []:
        if ref.get("kind") == "ReplicaSet":
            n = ref.get("name", "")
            return n[:-len(h) - 1] if h and n.endswith("-" + h) else n
    return md.get("name", "")


def epp_stacks(kube: Kube, pods: List[dict]) -> List[dict]:
    """Stacks found from their EPP pods, for a user who cannot read InferencePools. Each pod's
    `epp` container names its pool (`--pool-name`, `--pool-namespace`) and, when it runs
    without one, the model servers' selector (`--endpoint-selector`). Otherwise the selector
    is the labels the namespace's role workloads share, which is only sure with one EPP
    in the namespace. When several EPP Deployments name one pool, `_route` picks one."""
    cands: Dict[Tuple[str, str], Dict[str, dict]] = {}
    for p in pods:
        md = p.get("metadata", {})
        c = _epp_container(p.get("spec") or {})
        if c is None:
            continue
        args = [str(a) for a in (c.get("command") or []) + (c.get("args") or [])]
        ns = md.get("namespace", "")
        dep = _owner(p)
        pool = _flag(args, "--pool-name") or dep
        key = (_flag(args, "--pool-namespace") or ns, pool)
        e = cands.setdefault(key, {}).setdefault(dep, {
            "deployment": dep, "labels": md.get("labels") or {}, "pod": md.get("name", ""),
            "selector_flag": _flag(args, "--endpoint-selector"), "ready": 0, "newest": ""})
        e["ready"] += _pod_ready(p)
        e["newest"] = max(e["newest"], md.get("creationTimestamp", ""))
    routes: Dict[str, _Routes] = {}
    out = []
    by_ns: Dict[str, int] = {}
    for ns, _ in cands:
        by_ns[ns] = by_ns.get(ns, 0) + 1
    for (ns, pool), eps in sorted(cands.items()):
        if ns not in routes:
            routes[ns] = _Routes(kube, ns)
        e, why = routes[ns].pick(list(eps.values()))
        st = {"namespace": ns, "name": pool, "epp_deployment": e["deployment"],
              "epp": routes[ns].service_of(e["labels"]) or e["deployment"]}
        if e["selector_flag"]:
            st["selector"] = _equalities(e["selector_flag"])
            st["models"] = (f"its model servers are the pods its --endpoint-selector "
                            f"{e['selector_flag']} picks")
        else:
            st["selector"] = _shared_role_labels(kube, ns)
            st["models"] = (f"its model servers are taken to be the workloads with a role "
                            f"label in {ns}, which share "
                            + (", ".join(f"{k}={v}" for k, v in sorted(st["selector"].items()))
                               or "no label"))
            if by_ns[ns] > 1:
                st["models"] += (f". {by_ns[ns]} pools have EPPs in {ns}, so pass --set "
                                 f"<role>.deployment=NAME to pick this stack's workloads")
        st["note"] = (f"InferencePools cannot be read, so the stack comes from EPP pod "
                      f"{e['pod']}; {st['models']}")
        if why:
            st["note"] += f". {why}"
        out.append(st)
    return out


def _pod_ready(pod: dict) -> int:
    return int(any(c.get("type") == "Ready" and c.get("status") == "True"
                   for c in (pod.get("status") or {}).get("conditions") or []))


class _Routes:
    """What routes traffic in one namespace: its Services, and the Services a proxy names in
    its configuration when a Service routes to that proxy. Anything it may not read counts
    as absent."""

    def __init__(self, kube: Kube, ns: str):
        self.ns = ns
        try:
            self.services = kube.json(["get", "services", "-n", ns],
                                      timeout=30).get("items", [])
        except KubectlError:
            self.services = []
        self.routed_text = ""
        try:
            deps = kube.json(["get", "deployments", "-n", ns], timeout=30).get("items", [])
        except KubectlError:
            deps = []
        maps = set()
        for d in deps:
            tpl = (d.get("spec") or {}).get("template") or {}
            if not self.selecting(((tpl.get("metadata") or {}).get("labels") or {})):
                continue
            for v in (tpl.get("spec") or {}).get("volumes") or []:
                if v.get("configMap"):
                    maps.add(v["configMap"].get("name", ""))
                for src in (v.get("projected") or {}).get("sources") or []:
                    if src.get("configMap"):
                        maps.add(src["configMap"].get("name", ""))
        texts = []
        for m in sorted(maps - {""}):
            try:
                cm = kube.json(["get", "configmap", m, "-n", ns], timeout=30)
            except KubectlError:
                continue
            texts += [str(v) for v in (cm.get("data") or {}).values()]
        self.routed_text = "\n".join(texts)

    def selecting(self, labels: Dict[str, str]) -> List[dict]:
        """The Services whose selector picks pods with `labels`."""
        return [svc for svc in self.services
                if (sel := (svc.get("spec") or {}).get("selector") or {})
                and all(labels.get(k) == v for k, v in sel.items())]

    def service_of(self, labels: Dict[str, str]) -> str:
        """The EPP's Service: the one with a metrics port, as Prometheus scrapes it, else
        the first. "" when none selects it."""
        svcs = self.selecting(labels)
        metrics = [s for s in svcs if any("metrics" in str(p.get("name", ""))
                                          for p in (s.get("spec") or {}).get("ports") or [])]
        return (metrics or svcs or [{"metadata": {"name": ""}}])[0]["metadata"]["name"]

    def routed(self, labels: Dict[str, str]) -> str:
        """A Service of the pods that a routed proxy's configuration names; "" if none."""
        for svc in self.selecting(labels):
            name = svc["metadata"]["name"]
            if re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", self.routed_text):
                return name
        return ""

    def pick(self, eps: List[dict]) -> Tuple[dict, str]:
        """The EPP traffic reaches, and why it was chosen over the others ("" if alone):
        first one whose Service a routed proxy names, then one a Service selects, then the
        most Ready pods, then the newest."""
        if len(eps) == 1:
            return eps[0], ""
        scored = sorted(eps, key=lambda e: (bool(self.routed(e["labels"])),
                                            bool(self.selecting(e["labels"])),
                                            e["ready"], e["newest"]), reverse=True)
        best = scored[0]
        names = [e["deployment"] for e in scored]
        listed = ", ".join(names[:-1]) + " and " + names[-1]
        svc = self.routed(best["labels"])
        if svc:
            why = f"a proxy that a Service routes to names its Service {svc}"
        elif self.selecting(best["labels"]) and not self.selecting(scored[1]["labels"]):
            why = "it is the only one a Service selects"
        elif best["ready"] != scored[1]["ready"]:
            why = f"it has the most Ready pods ({best['ready']})"
        else:
            why = "it is the newest"
        return best, (f"EPP Deployments {listed} name the same pool; the advisor uses "
                      f"{best['deployment']}, because {why}")


def _equalities(selector: str) -> Dict[str, str]:
    """The `key=value` terms of a label selector; set-based terms are left out."""
    out = {}
    for term in selector.split(","):
        k, sep, v = term.strip().partition("=")
        if sep and not k.endswith("!"):
            out[k.strip()] = v.lstrip("=").strip()
    return out


def _shared_role_labels(kube: Kube, ns: str) -> Dict[str, str]:
    """The pod labels every workload with a role label in `ns` carries, but the role
    itself."""
    try:
        items = workloads(kube, ns)
    except KubectlError:
        return {}
    shared: Optional[Dict[str, str]] = None
    for w in items:
        labels = w.labels
        if not any(labels.get(k) for k in ROLE_LABELS):
            continue
        mine = {k: v for k, v in labels.items() if k not in ROLE_LABELS}
        shared = mine if shared is None else {k: v for k, v in shared.items()
                                              if mine.get(k) == v}
    return shared or {}


PHASE_ROLES = ("encode", "prefill", "decode")


def _pool_role(pool: dict) -> str:
    """The one role a pool serves: its selector's role label, else a <stack>-<role> name."""
    sel = pool.get("selector") or {}
    for k in ROLE_LABELS:
        if sel.get(k):
            return sel[k]
    return next((r for r in PHASE_ROLES if pool["name"].endswith("-" + r)), "")


def _stem(pool: dict, role: str) -> str:
    """The stack a per-role pool belongs to: its name without the -<role> suffix, or "" when
    its name has none (its role comes from its selector)."""
    n = pool["name"]
    return n[:-len(role) - 1] if n.endswith("-" + role) else ""


def _near(cos: List[coordinator.Coordinator], stem: str,
          selector: Dict[str, str]) -> Optional[coordinator.Coordinator]:
    """The Coordinator in front of the stack `stem`: the only one whose Deployment is named
    after it (<stem>-coordinator), else as coordinator.pick finds it."""
    named = [c for c in cos if stem and c.deployment.startswith(stem + "-")]
    return named[0] if len(named) == 1 else coordinator.pick(cos, selector)


def coordinated(kube: Kube, found: List[dict]) -> List[dict]:
    """Name each pool's Coordinator, and join the pools a Coordinator sends one phase each
    (one InferencePool and EPP per role) into one stack. A namespace may run several such
    stacks: pools named <stack>-<role> are joined by <stack>; pools whose role comes from
    their selector are joined when the namespace has one of each role."""
    by_ns: Dict[str, List[dict]] = {}
    for p in found:
        by_ns.setdefault(p["namespace"], []).append(p)
    out = []
    for ns, ps in by_ns.items():
        cos = coordinator.find(kube, ns)
        if not cos:
            out += ps
            continue
        groups: Dict[str, Dict[str, List[dict]]] = {}
        for p in ps:
            r = _pool_role(p)
            if r:
                groups.setdefault(_stem(p, r), {}).setdefault(r, []).append(p)
        joined: List[dict] = []
        for stem, roles in groups.items():
            if len(roles) < 2 or any(len(v) > 1 for v in roles.values()):
                continue
            parts = {r: v[0] for r, v in roles.items()}
            joined += parts.values()
            out.append(_joined(kube, ns, parts, cos))
        for p in ps:
            if any(p is q for q in joined):
                continue
            r = _pool_role(p)
            c = _near(cos, _stem(p, r) if r else "", p.get("selector") or {})
            out.append({**p, "coordinator": c.deployment} if c else p)
    return out


def _joined(kube: Kube, ns: str, parts: Dict[str, dict],
            cos: List[coordinator.Coordinator]) -> dict:
    """One stack from a pool per role. Its EPP is decode's, which a conditional-decode
    pipeline calls first."""
    names = [p["name"] for p in parts.values()]
    prefix = names[0]
    for n in names[1:]:
        while not n.startswith(prefix):
            prefix = prefix[:-1]
    sel: Optional[Dict[str, str]] = None
    for p in parts.values():
        mine = {k: v for k, v in (p.get("selector") or {}).items() if k not in ROLE_LABELS}
        sel = mine if sel is None else {k: v for k, v in sel.items() if mine.get(k) == v}
    sel = sel or _shared_role_labels(kube, ns)
    c = _near(cos, prefix.rstrip("-."), sel)
    main = parts.get("decode") or parts[sorted(parts)[0]]
    by_role = ", ".join(f"{r} to {p['name']}"
                        for r, p in sorted(parts.items(), key=lambda x: PHASE_ROLES.index(x[0])
                                           if x[0] in PHASE_ROLES else 9))
    who = f"Coordinator {c.deployment}" if c else f"a Coordinator in {ns}"
    # The stack is the Coordinator's, which clients reach; its pools are an implementation.
    st = {"namespace": ns, "name": c.deployment if c else prefix.rstrip("-.") or main["name"],
          "selector": sel, "epp": main["epp"],
          "epps": {r: p["epp"] for r, p in parts.items()},
          "epp_deployments": {r: p.get("epp_deployment", "") for r, p in parts.items()},
          "pools": {r: p["name"] for r, p in parts.items()},
          "note": f"{who} sends each phase to its own pool: {by_role}; the advisor follows "
                  f"them as one stack"}
    if c:
        st["coordinator"] = c.deployment
    if main.get("epp_deployment"):
        # The pools come from their EPP pods: say so, as for a single one.
        st["epp_deployment"] = main["epp_deployment"]
        st["models"] = (f"its model servers are the workloads the pools share "
                        + (", ".join(f"{k}={v}" for k, v in sorted(sel.items())) or "no label"))
        st["note"] = (f"InferencePools cannot be read, so the stack comes from the EPP pods "
                      f"of {', '.join(p.get('epp_deployment', '') for p in parts.values())}; "
                      f"{st['note']}")
    return st


def pools(kube: Kube, namespace: Optional[str]) -> List[dict]:
    """InferencePools the user can see, in `namespace` or everywhere."""
    return search_pools(kube, namespace)[0]


def namespaces(kube: Kube) -> List[str]:
    """The namespaces the user may list: all of them, or on OpenShift their projects. Empty
    when neither is allowed; the user then enters one."""
    for res in ("namespaces", "projects.project.openshift.io"):
        try:
            items = kube.json(["get", res], timeout=30).get("items", [])
        except KubectlError:
            continue
        return sorted(it.get("metadata", {}).get("name", "") for it in items
                      if it.get("metadata", {}).get("name"))
    return []


def pick_pool(kube: Kube, namespace: Optional[str], name: Optional[str]) -> dict:
    found, scope = search_pools(kube, namespace)
    where = f"namespace {scope}" if scope else "any namespace"
    if scope and not namespace:
        where += " (you may not list them in every namespace; pass -n)"
    if name:
        found = [p for p in found if p["name"] == name]
    if not found:
        raise DiscoveryError(f"no InferencePool{' ' + name if name else ''} in {where}. The "
                             f"router chart creates it: is the stack deployed? "
                             f"`scaling-advisor discover` lists the pools it can see")
    if len(found) > 1:
        names = ", ".join(f"{p['namespace']}/{p['name']}" for p in found)
        raise DiscoveryError(f"{len(found)} InferencePools in {where} ({names}); "
                             "pick one with --pool and -n")
    return found[0]


def _role_of(labels: Dict[str, str], deployment: str, wanted: List[str]) -> Optional[str]:
    for k in ROLE_LABELS:
        if labels.get(k):
            return labels[k]
    for r in wanted:          # no role label: a Deployment named <stack>-<role>
        if deployment.endswith("-" + r):
            return r
    return None


def _members(kube: Kube, pool: dict, wanted: List[str]) -> Dict[str, List[Workload]]:
    """The pool's workloads by role: those whose pods carry the pool's selector labels. A
    workload with no role label or suffix in `wanted` is left out."""
    want = pool["selector"] or {}
    out: Dict[str, List[Workload]] = {}
    for w in workloads(kube, pool["namespace"]):
        if not want or any(w.labels.get(k) != v for k, v in want.items()):
            continue
        role = _role_of(w.labels, w.name, wanted)
        if role:
            out.setdefault(role, []).append(w)
    return out


def pool_roles(kube: Kube, pool: dict, wanted: Optional[List[str]] = None) -> Dict[str, List[str]]:
    """The names of the pool's workloads by role."""
    try:
        found = _members(kube, pool, wanted or ["prefill", "decode"])
    except KubectlError:
        return {}
    return {r: [w.name for w in ws] for r, ws in found.items()}


def stack(kube: Kube, prom: Optional[Prom], pool: dict, roles: List[str],
          given: Optional[Dict[str, str]] = None) -> Stack:
    """Resolve the pool's roles to workloads and their metrics' selectors. `given` holds
    --set values: a `<role>.deployment` there names the role's workload and skips the search.

    A workload belongs to the pool when its pod template carries the pool's selector labels,
    so a role scaled to zero is found too."""
    given = given or {}
    ns = pool["namespace"]
    st = Stack(namespace=ns, pool=pool["name"], epp_service=pool["epp"],
               epp_deployment=pool.get("epp_deployment") or _epp_deployment(kube, ns,
                                                                           pool["epp"]))
    if pool.get("note"):
        st.notes.append(pool["note"])
    st.epps = dict(pool.get("epps") or {})
    _attach_coordinator(kube, st, pool, given.get("coordinator.deployment", ""))
    try:
        everything = workloads(kube, ns)
        by_role = _members(kube, pool, roles)
    except KubectlError as e:
        raise DiscoveryError(f"cannot list Deployments in {ns}: {e.stderr or e}") from None
    models: List[str] = []
    for r in roles:
        deps = by_role.get(r, [])
        if given.get(f"{r}.deployment"):
            deps = [w for w in everything if w.name == given[f"{r}.deployment"]]
            if not deps:
                raise DiscoveryError(f"no Deployment or LeaderWorkerSet "
                                     f"{ns}/{given[f'{r}.deployment']}")
        if not deps:
            have = ", ".join(sorted(by_role)) or "none"
            raise DiscoveryError(f"pool {ns}/{pool['name']} has no {r} workload (roles "
                                 f"found: {have}); pass --set {r}.deployment=NAME")
        if len(deps) > 1:
            owners = {w.owner for w in deps}
            names = ", ".join(sorted(w.name for w in deps))
            if len(owners) != 1 or "" in owners:
                raise DiscoveryError(f"pool {ns}/{pool['name']} has {len(deps)} {r} workloads "
                                     f"({names}); pick one with --set {r}.deployment=NAME")
            # A DisaggregatedSet rolling out runs one LeaderWorkerSet per revision.
            deps = sorted(deps, key=lambda w: (w.replicas, w.name), reverse=True)
            st.notes.append(f"{r}: DisaggregatedSet {deps[0].owner} runs {len(deps)} "
                            f"revisions ({names}); following {deps[0].name}, the largest. "
                            f"Pass --set {r}.deployment=NAME for another")
        w = deps[0]
        st.roles[r] = Role(name=r, deployment=w.name, replicas=w.replicas, ready=w.ready,
                           gpus=w.gpus, kind=w.kind, size=w.size, owner=w.owner,
                           identity=w.identity,
                           set_role=w.labels.get("disaggregatedset.x-k8s.io/role", ""))
        if w.labels.get(MODEL_LABEL) and w.labels[MODEL_LABEL] not in models:
            models.append(w.labels[MODEL_LABEL])
    if len(models) == 1:
        st.model = models[0]
    elif models:
        # Roles that run different models: the first names what the advisor reads.
        st.model = sorted(models)[0]
        st.notes.append(f"the roles run different models ({', '.join(sorted(models))}); "
                        f"the advisor reads {st.model}")
    _metric_labels(prom, st, given.get("epp.job", ""))
    if st.epps:
        _role_jobs(prom, kube, st, pool.get("epp_deployments") or {})
    return st


def _attach_coordinator(kube: Kube, st: Stack, pool: dict, name: str) -> None:
    cos = coordinator.find(kube, st.namespace)
    if name and not any(c.deployment == name for c in cos):
        raise DiscoveryError(f"no Coordinator Deployment {st.namespace}/{name}")
    st.coordinator = coordinator.pick(cos, pool.get("selector") or {},
                                      name or pool.get("coordinator", ""))
    c = st.coordinator
    if c is None:
        if len(cos) > 1:
            st.notes.append(f"{len(cos)} Coordinators in {st.namespace} "
                            f"({', '.join(x.deployment for x in cos)}); pass --set "
                            f"coordinator.deployment=NAME to name this stack's")
        return
    if c.error:
        st.notes.append(f"requests reach the stack through Coordinator {c.deployment}, whose "
                        f"configuration cannot be read: {c.error}")


def _role_jobs(prom: Optional[Prom], kube: Kube, st: Stack, deps: Dict[str, str]) -> None:
    """The job of each role's EPP: its Service's name when Prometheus has it, else the job
    its own pods' series carry."""
    jobs: List[str] = []
    if prom is not None:
        try:
            jobs = sorted({r["metric"].get("job", "") for r in prom.query(
                f'count by (job) ({{__name__=~"llm_d_epp_.*",namespace={q(st.namespace)}}})')}
                - {""})
        except PromError:
            jobs = []
    for role, svc in st.epps.items():
        if svc == st.epp_service:
            st.epp_jobs[role] = st.epp_job
            continue
        mine = []
        if prom is not None and svc not in jobs:
            mine = _jobs_of(prom, st.namespace, deps.get(role) or _epp_deployment(
                kube, st.namespace, svc))
        st.epp_jobs[role] = mine[0] if len(mine) == 1 else svc


def _epp_deployment(kube: Kube, ns: str, service: str) -> str:
    """The Deployment whose pods the EPP Service selects; "" when it cannot be read."""
    if not service:
        return ""
    try:
        sel = (kube.json(["get", "service", service, "-n", ns], timeout=30).get("spec") or {}) \
            .get("selector") or {}
        items = kube.json(["get", "deployments", "-n", ns], timeout=30).get("items", [])
    except KubectlError:
        return ""
    for d in items:
        labels = ((d.get("spec", {}).get("template") or {}).get("metadata") or {}) \
            .get("labels") or {}
        if sel and all(labels.get(k) == v for k, v in sel.items()):
            return d["metadata"]["name"]
    return ""


def _jobs_of(prom: Prom, ns: str, deployment: str) -> List[str]:
    """The jobs of the EPP series that `deployment`'s pods emit."""
    if not deployment:
        return []
    try:
        rows = prom.query(f'count by (job) ({{__name__=~"llm_d_epp_.*",namespace={ns},'
                          f'pod=~{q(pod_regex(deployment))}}})')
    except PromError:
        return []
    return sorted({r["metric"].get("job", "") for r in rows} - {""})


def _metric_labels(prom: Optional[Prom], st: Stack, job: str = "") -> None:
    """Pick the EPP's `job` and each role's role matcher from what Prometheus holds."""
    ns = q(st.namespace)
    st.epp_job = st.epp_service
    for r in st.roles.values():
        r.selector = f"namespace={ns},pod=~{q(pod_regex(r.deployment, r.kind, r.identity))}"
    if prom is None:
        st.notes.append("no Prometheus: epp.job is the EPP Service name, and the vLLM selectors "
                        "carry no role label")
        return
    try:
        jobs = sorted({r["metric"].get("job", "") for r in prom.query(
            f'count by (job) ({{__name__=~"llm_d_epp_.*",namespace={ns}}})')} - {""})
    except PromError as e:
        st.notes.append(f"cannot list the EPP's jobs: {e}")
        jobs = []
    mine = _jobs_of(prom, ns, st.epp_deployment) if len(jobs) > 1 else []
    if job:
        st.epp_job = job
    elif st.epp_service in jobs:
        st.epp_job = st.epp_service
    elif len(mine) == 1:
        # The job is the scrape config's, a PodMonitor's say: the EPP's own pods tell it.
        st.epp_job = mine[0]
        st.notes.append(f"EPP metrics are scraped as job {mine[0]}, the job of "
                        f"{st.epp_deployment}'s pods")
    elif len(jobs) == 1:
        st.epp_job = jobs[0]
        st.notes.append(f"EPP metrics are scraped as job {jobs[0]}, not the Service name "
                        f"{st.epp_service}")
    elif jobs:
        near = [j for j in jobs if st.epp_service and (st.epp_service in j or j in st.epp_service)]
        if len(near) == 1:
            st.epp_job = near[0]
        else:
            raise DiscoveryError(f"EPP metrics in {st.namespace} come from jobs "
                                 f"{', '.join(jobs)}; pick one with --set epp.job=NAME")
    else:
        st.notes.append(f"no llm_d_epp_* series in {st.namespace} yet; using job "
                        f"{st.epp_service}")
    for r in st.roles.values():
        base = f"namespace={ns},pod=~{q(pod_regex(r.deployment, r.kind, r.identity))}"
        try:
            rows = prom.query(f"vllm:num_requests_running{{{base}}}")
        except PromError as e:
            st.notes.append(f"{r.name}: cannot read vLLM series: {e}")
            rows = []
        if not rows:
            st.notes.append(f"{r.name}: no vllm:num_requests_running series for "
                            f"{r.deployment} yet")
        # A role label that some series carry picks those series: a second scrape that
        # does not stamp it (trap T14) would otherwise count each pod twice.
        for lbl in METRIC_ROLE_LABELS:
            with_role = [x for x in rows if x["metric"].get(lbl) == r.name]
            if with_role:
                base += f",{lbl}={q(r.name)}"
                rows = with_role
                break
        per_pod: Dict[str, int] = {}
        for x in rows:
            p = x["metric"].get("pod", "")
            per_pod[p] = per_pod.get(p, 0) + 1
        if any(n > 1 for n in per_pod.values()):
            st.notes.append(f"{r.name}: some pods have more than one vllm series (two scrapes?); "
                            f"sums over them count those pods twice")
        r.selector = base

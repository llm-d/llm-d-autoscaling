"""Find the model a template scales: the role workloads of one namespace that serve one
model, as their pods' llm-d.ai/model label names it (Deployments, or LeaderWorkerSets,
which a DisaggregatedSet may own), and what sends them requests: every InferencePool whose
selector picks their pods, those pools' EPPs, and the llm-d-router Coordinators. Then the
label selectors their metrics carry in Prometheus.

The values it fills, for templates to use:
  namespace, model, pools (a regex of the pool names), epp.selector (every EPP),
  <role>.deployment, <role>.selector, <role>.epp.selector, <role>.size, <role>.ready,
  <role>.requested  (per role: prefill, decode, ...; size is the pods per replica, a
  LeaderWorkerSet's group size, else 1; ready and requested are PromQL queries for the role's
  Ready and spec replicas, which for a LeaderWorkerSet count groups, from kube-state-metrics)
  pool, epp.service, epp.job  (only with one pool and EPP)
  coordinator.deployment, coordinator.selector  (when a Coordinator fronts the model)

A model may sit behind several pools: one per role behind a Coordinator (coordinator.py),
or several pairs. epp.selector sums every EPP; <role>.epp.selector reads the EPPs whose pool
serves only that role (by its selector's role label or a -<role> name suffix), else those
that serve every role.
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
MODEL_LABEL = "llm-d.ai/model"     # the model a workload's pods run
LWS = "leaderworkersets.leaderworkerset.x-k8s.io"
# The labels the LeaderWorkerSet controller adds to every leader pod, whatever its group: the
# set's name and worker index 0 (the group-index and group-key labels differ per group).
LWS_NAME_LABEL = "leaderworkerset.sigs.k8s.io/name"
LWS_WORKER_INDEX_LABEL = "leaderworkerset.sigs.k8s.io/worker-index"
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


def replica_queries(namespace: str, name: str, kind: str = "Deployment") -> Dict[str, str]:
    """The workload's requested and Ready replicas, from kube-state-metrics. A
    LeaderWorkerSet's are its leader StatefulSet's, which has one pod per group."""
    if kind == "LeaderWorkerSet":
        sel = f"{{namespace={q(namespace)},statefulset={q(name)}}}"
        return {"requested": f"max(kube_statefulset_replicas{sel})",
                "ready": f"max(kube_statefulset_status_replicas_ready{sel})",
                "metric": "kube_statefulset_replicas"}
    sel = f"{{namespace={q(namespace)},deployment={q(name)}}}"
    return {"requested": f"max(kube_deployment_spec_replicas{sel})",
            "ready": f"max(kube_deployment_status_replicas_ready{sel})",
            "metric": "kube_deployment_spec_replicas"}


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
    added_labels: Dict[str, str] = field(default_factory=dict)   # labels a controller adds to
    # the pods a pool selects, which its template does not carry

    def selectable_labels(self) -> Dict[str, str]:
        """The labels a pool's selector is matched against: those of the pods it picks."""
        return {**self.labels, **self.added_labels}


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
class EPP:
    """One EPP in front of a model: the Service Prometheus scrapes, its Deployment, the
    InferencePool it places requests for, the one role that pool serves ("" for every
    role), and the job its series carry."""
    service: str
    deployment: str = ""
    pool: str = ""
    role: str = ""
    job: str = ""


def _jobs_selector(ns: str, jobs: List[str]) -> str:
    jobs = sorted(set(jobs))
    if len(jobs) == 1:
        return f"namespace={q(ns)},job={q(jobs[0])}"
    return f"namespace={q(ns)},job=~{q('|'.join(map(_re_literal, jobs)))}"


@dataclass
class Model:
    """The workloads in one namespace that serve one model, and what sends them requests:
    every InferencePool whose selector picks their pods, those pools' EPPs, and the
    Coordinators in front of them."""
    namespace: str
    name: str                  # the llm-d.ai/model label, else the pool it is named after
    model: str = ""            # the llm-d.ai/model label its pods carry, "" when none
    roles: Dict[str, Role] = field(default_factory=dict)
    epps: List[EPP] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    coordinators: List[coordinator.Coordinator] = field(default_factory=list)
    # The Coordinator whose pipeline the advisor reads: the only one, or the one named.
    coordinator: Optional[coordinator.Coordinator] = None

    @property
    def pools(self) -> List[str]:
        return sorted({e.pool for e in self.epps if e.pool})

    def role_epps(self, role: str) -> List[EPP]:
        """The EPPs that place `role`'s requests: those whose pool serves only that role,
        else those that serve every role, else all of them."""
        return ([e for e in self.epps if e.role == role]
                or [e for e in self.epps if not e.role] or list(self.epps))

    def epp_jobs(self) -> Dict[str, List[str]]:
        """The jobs of the EPPs that place each role's requests, by role."""
        return {r: sorted({e.job for e in self.role_epps(r)}) for r in
                set(self.roles) | {e.role for e in self.epps if e.role}}

    def summary(self) -> dict:
        """The model as the dashboard's answers describe it."""
        return {"namespace": self.namespace, "name": self.name, "label": self.model,
                "pools": self.pools,
                "epps": [{"service": e.service, "pool": e.pool, "role": e.role, "job": e.job}
                         for e in self.epps],
                "coordinators": [c.deployment for c in self.coordinators],
                "coordinator": self.coordinator.deployment if self.coordinator else ""}

    def values(self) -> Dict[str, str]:
        ns = self.namespace
        v = {"namespace": ns, "model": self.name}
        pools = self.pools
        if pools:
            v["pools"] = "|".join(map(_re_literal, pools))
        if len(pools) == 1:
            v["pool"] = pools[0]
        if self.epps:
            v["epp.selector"] = _jobs_selector(ns, [e.job for e in self.epps])
        if len(self.epps) == 1:
            v["epp.service"], v["epp.job"] = self.epps[0].service, self.epps[0].job
        for r in self.roles.values():
            v[f"{r.name}.deployment"] = r.deployment
            v[f"{r.name}.selector"] = r.selector
            if self.epps:
                v[f"{r.name}.epp.selector"] = _jobs_selector(
                    ns, [e.job for e in self.role_epps(r.name)])
            v[f"{r.name}.size"] = str(r.size)
            rq = replica_queries(ns, r.deployment, r.runs_as)
            v[f"{r.name}.ready"], v[f"{r.name}.requested"] = rq["ready"], rq["requested"]
        if self.coordinator:
            v["coordinator.deployment"] = self.coordinator.deployment
            v["coordinator.selector"] = (f"namespace={q(ns)},"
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
                    added_labels={LWS_NAME_LABEL: w["metadata"]["name"],
                                  LWS_WORKER_INDEX_LABEL: "0"},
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
    the kube context's namespace instead. Without InferencePools to read, the EPP pods name
    their pools."""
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
            return out, scope
    # No InferencePool to read, or none readable: the EPP pods name their pool.
    found, scope = _search(kube, namespace or "", "pods")
    if found is not None:
        out = epp_pools(kube, found)
        if out:
            return out, scope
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


def epp_pools(kube: Kube, pods: List[dict]) -> List[dict]:
    """Pools found from their EPP pods, for a user who cannot read InferencePools. Each pod's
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
    for (ns, pool), eps in sorted(cands.items()):
        if ns not in routes:
            routes[ns] = _Routes(kube, ns)
        e, why = routes[ns].pick(list(eps.values()))
        p = {"namespace": ns, "name": pool, "epp_deployment": e["deployment"],
             "epp": routes[ns].service_of(e["labels"]) or e["deployment"],
             "note": f"InferencePool {pool} cannot be read, so it comes from EPP pod {e['pod']}"}
        if e["selector_flag"]:
            p["selector"] = _equalities(e["selector_flag"])
        else:
            # Without --endpoint-selector, the pool's pods are a guess: see models().
            p["selector"] = _shared_role_labels(kube, ns)
            p["guessed"] = True
        if why:
            p["note"] += f". {why}"
        out.append(p)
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


def role_members(roles: Dict[str, List[str]], role: str) -> List[str]:
    """The workloads of a model (`roles`, its workload names by role label) that run a
    template's `role`: those labelled with it; else, for decode on a model that does not run
    prefill apart, those whose role is no phase (`both`, say), which run every phase."""
    if roles.get(role):
        return roles[role]
    if role == "decode" and "prefill" not in roles:
        return sorted(n for r, names in roles.items() if r not in PHASE_ROLES for n in names)
    return []


def scalable_roles(roles: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """The model's workloads by the template role that scales them (see role_members)."""
    return {r: ws for r in PHASE_ROLES if (ws := role_members(roles, r))}


def _pool_role(pool: dict) -> str:
    """The one role a pool serves: its selector's role label, else a <name>-<role> name."""
    sel = pool.get("selector") or {}
    for k in ROLE_LABELS:
        if sel.get(k):
            return sel[k]
    return next((r for r in PHASE_ROLES if pool["name"].endswith("-" + r)), "")


def _picks(selector: Dict[str, str], labels: Dict[str, str]) -> bool:
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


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


def _role_of(labels: Dict[str, str], deployment: str, wanted: List[str]) -> Optional[str]:
    for k in ROLE_LABELS:
        if labels.get(k):
            return labels[k]
    for r in wanted:          # no role label: a workload named <name>-<role>
        if deployment.endswith("-" + r):
            return r
    return None


def models(kube: Kube, namespace: Optional[str]) -> Tuple[List[dict], str]:
    """The models in `namespace`, or everywhere the user may look, and where it looked (as
    search_pools says). A model is the role workloads of one namespace whose pods carry one
    llm-d.ai/model label, with every pool whose selector picks them, those pools' EPPs, and
    the Coordinators. A workload without the label joins its DisaggregatedSet's model; the
    other unlabelled ones that a pool picks form a model named after that pool."""
    found, scope = search_pools(kube, namespace)
    namespaces_ = sorted({p["namespace"] for p in found} | ({scope} if scope else set()))
    out = []
    for ns in namespaces_:
        try:
            ws = workloads(kube, ns)
        except KubectlError as e:
            _raise_on_credentials(kube, e)
            continue
        out += _models_in(kube, ns, ws, [p for p in found if p["namespace"] == ns])
    return out, scope


def _models_in(kube: Kube, ns: str, ws: List[Workload], pools: List[dict]) -> List[dict]:
    roled = [w for w in ws if _role_of(w.labels, w.name, list(PHASE_ROLES))]
    by_set = {w.owner: w.labels[MODEL_LABEL] for w in roled if w.owner and w.labels.get(MODEL_LABEL)}
    groups: Dict[str, List[Workload]] = {}
    for w in roled:
        name = w.labels.get(MODEL_LABEL) or by_set.get(w.owner, "")
        if name:
            groups.setdefault(name, []).append(w)
    out: List[dict] = []
    for name, members in sorted(groups.items()):
        out.append({"namespace": ns, "name": name, "label": True, "members": members,
                    "pools": [], "notes": []})
    # Unlabelled workloads: one model per pool that picks them, named after the pool.
    loose = [w for w in roled if not any(w in m["members"] for m in out)]
    for p in pools:
        members = [w for w in loose if _picks(p.get("selector") or {}, w.selectable_labels())]
        if members and not any(m["name"] == p["name"] for m in out):
            out.append({"namespace": ns, "name": p["name"], "label": False, "members": members,
                        "pools": [], "notes": [f"its pods carry no {MODEL_LABEL} label, so the "
                                               f"model is named after InferencePool {p['name']}, "
                                               f"which picks them"]})
    for p in pools:
        mine = [m for m in out if any(_picks(p.get("selector") or {}, w.selectable_labels())
                                      for w in m["members"])]
        if p.get("guessed") and len(out) == 1:
            mine = out
        elif p.get("guessed") and len(mine) > 1:
            for m in mine:
                m["notes"].append(f"EPP {p['epp']} runs without --endpoint-selector and "
                                  f"InferencePool {p['name']} cannot be read, so which model it "
                                  f"serves is a guess: it is counted for each of "
                                  + ", ".join(x["name"] for x in mine))
        for m in mine:
            m["pools"].append(p)
    cos = coordinator.find(kube, ns) if out else []
    for m in out:
        m["coordinators"] = _coordinators_of(m, cos, len(out))
    return [_listed(m) for m in out]


def _coordinators_of(m: dict, cos: List[coordinator.Coordinator], n: int) -> List[str]:
    """The Coordinators in front of model `m`: every one in the namespace when it runs one
    model; else those whose pods carry its model label, or are named after one of its pools
    (<stem>-... for a pool <stem>-<role>)."""
    if n == 1:
        return [c.deployment for c in cos]
    if m["label"]:
        mine = [c for c in cos if c.labels.get(MODEL_LABEL) == m["name"]]
        if mine:
            return [c.deployment for c in mine]
    stems = {p["name"][:-len(r) - 1] for p in m["pools"]
             if (r := _pool_role(p)) and p["name"].endswith("-" + r)}
    return [c.deployment for c in cos if any(c.deployment.startswith(s + "-") for s in stems)]


def _listed(m: dict) -> dict:
    """A model as discovery lists it (and the dashboard's /api/models returns it)."""
    roles: Dict[str, List[str]] = {}
    for w in m["members"]:
        roles.setdefault(_role_of(w.labels, w.name, list(PHASE_ROLES)) or "", []).append(w.name)
    owners = sorted({w.owner for w in m["members"] if w.owner})
    kinds = sorted({w.kind for w in m["members"]})
    order = {r: i for i, r in enumerate(PHASE_ROLES)}
    pools = sorted(({"name": p["name"], "epp": p.get("epp", ""),
                     "epp_deployment": p.get("epp_deployment", ""), "role": _pool_role(p)}
                    for p in m["pools"]),
                   key=lambda p: (p["name"].removesuffix("-" + p["role"]) if p["role"]
                                  else p["name"], order.get(p["role"], -1), p["name"]))
    notes = list(m["notes"]) + list(dict.fromkeys(p["note"] for p in m["pools"] if p.get("note")))
    if not pools:
        notes.append("no InferencePool or EPP picks its pods")
    return {"namespace": m["namespace"], "name": m["name"], "label": m["label"],
            "roles": {r: sorted(v) for r, v in sorted(roles.items())},
            "workloads": ("DisaggregatedSet " + ", ".join(owners)) if owners else
            " and ".join(k + "s" for k in kinds),
            "pools": pools, "coordinators": m["coordinators"], "notes": notes}


def pick_model(kube: Kube, namespace: Optional[str], name: Optional[str],
               pool: Optional[str] = None) -> dict:
    """The model named `name`, or the one in front of which runs the pool (or Coordinator)
    `pool`, or the only one."""
    found, scope = models(kube, namespace)
    where = f"namespace {scope}" if scope else "any namespace"
    if scope and not namespace:
        where += " (you may not list them in every namespace; pass -n)"
    if name:
        found = [m for m in found if m["name"] == name]
    elif pool:
        found = [m for m in found if pool == m["name"] or pool in m["coordinators"]
                 or any(p["name"] == pool for p in m["pools"])]
    if not found:
        what = f" {name}" if name else f" behind pool {pool}" if pool else ""
        raise DiscoveryError(f"no model{what} in {where}: no role workload carries "
                             f"{MODEL_LABEL}{'=' + name if name else ''}, and no InferencePool "
                             f"picks one. `scaling-advisor discover` lists the models it can see")
    if len(found) > 1:
        names = ", ".join(m["name"] + ("" if namespace else f" in {m['namespace']}")
                          for m in found)
        raise DiscoveryError(f"{len(found)} models in {where} ({names}); pick one with "
                             f"--model and -n")
    return found[0]


def model(kube: Kube, prom: Optional[Prom], m: dict, roles: List[str],
          given: Optional[Dict[str, str]] = None) -> Model:
    """Resolve model `m` (as models() lists it) for a template's roles: each role's workload,
    its EPPs and their jobs, and its metrics' selectors. `given` holds --set values: a
    `<role>.deployment` there names the role's workload and skips the search, and
    `coordinator.deployment` the Coordinator whose pipeline is read."""
    given = given or {}
    ns = m["namespace"]
    st = Model(namespace=ns, name=m["name"], model=m["name"] if m.get("label") else "",
               notes=list(m.get("notes") or []))
    seen = set()
    for p in m.get("pools") or []:
        if not p.get("epp") or p["epp"] in seen:
            continue
        seen.add(p["epp"])
        st.epps.append(EPP(service=p["epp"], pool=p["name"], role=p.get("role", ""),
                           deployment=p.get("epp_deployment") or _epp_deployment(kube, ns,
                                                                                p["epp"])))
    _attach_coordinators(kube, st, m.get("coordinators") or [],
                         given.get("coordinator.deployment", ""))
    try:
        everything = workloads(kube, ns)
    except KubectlError as e:
        raise DiscoveryError(f"cannot list Deployments in {ns}: {e.stderr or e}") from None
    have = m.get("roles") or {}
    for r in roles:
        names = role_members(have, r)
        deps = [w for w in everything if w.name in names]
        if given.get(f"{r}.deployment"):
            deps = [w for w in everything if w.name == given[f"{r}.deployment"]]
            if not deps:
                raise DiscoveryError(f"no Deployment or LeaderWorkerSet "
                                     f"{ns}/{given[f'{r}.deployment']}")
        if not deps:
            runs = ", ".join(sorted(x for x in have if x)) or "none"
            raise DiscoveryError(f"the template scales a {r} role, and model {m['name']} in "
                                 f"{ns} does not run one (its workloads' roles: {runs}); pick "
                                 f"a template for the roles it runs")
        if len(deps) > 1:
            owners = {w.owner for w in deps}
            names = ", ".join(sorted(w.name for w in deps))
            if len(owners) != 1 or "" in owners:
                raise DiscoveryError(f"model {m['name']} in {ns} has {len(deps)} {r} workloads "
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
    _epp_jobs(prom, st, given.get("epp.job", ""))
    _role_selectors(prom, st)
    return st


def _attach_coordinators(kube: Kube, st: Model, names: List[str], name: str) -> None:
    cos = coordinator.find(kube, st.namespace) if names or name else []
    if name and not any(c.deployment == name for c in cos):
        raise DiscoveryError(f"no Coordinator Deployment {st.namespace}/{name}")
    st.coordinators = [c for c in cos if c.deployment in names or c.deployment == name]
    if name:
        st.coordinator = next(c for c in cos if c.deployment == name)
    elif st.coordinators:
        st.coordinator = st.coordinators[0]
        if len(st.coordinators) > 1:
            st.notes.append(f"{len(st.coordinators)} Coordinators front the model "
                            f"({', '.join(c.deployment for c in st.coordinators)}); the advisor "
                            f"reads the pipeline of {st.coordinator.deployment}. Pass --set "
                            f"coordinator.deployment=NAME for another")
    c = st.coordinator
    if c is not None and c.error:
        st.notes.append(f"requests reach the model through Coordinator {c.deployment}, whose "
                        f"configuration cannot be read: {c.error}")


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


def _epp_jobs(prom: Optional[Prom], st: Model, job: str = "") -> None:
    """The job each EPP's series carry: its Service's name when Prometheus has it, else the
    job its own pods' series carry. With one EPP, `job` (--set epp.job) pins it, and the only
    EPP job in the namespace, or the one named like the Service, is taken."""
    for e in st.epps:
        e.job = e.service
    if prom is None:
        if st.epps:
            st.notes.append("no Prometheus: each EPP's job is its Service name, and the vLLM "
                            "selectors carry no role label")
        return
    if not st.epps:
        return
    try:
        jobs = sorted({r["metric"].get("job", "") for r in prom.query(
            f'count by (job) ({{__name__=~"llm_d_epp_.*",namespace={q(st.namespace)}}})')} - {""})
    except PromError as e:
        st.notes.append(f"cannot list the EPPs' jobs: {e}")
        jobs = []
    if job and len(st.epps) == 1:
        st.epps[0].job = job
        return
    for e in st.epps:
        if e.service in jobs:
            continue
        mine = _jobs_of(prom, q(st.namespace), e.deployment) if len(jobs) > 1 else []
        near = [j for j in jobs if e.service and (e.service in j or j in e.service)]
        if len(mine) == 1:
            # The job is the scrape config's, a PodMonitor's say: the EPP's own pods tell it.
            e.job = mine[0]
            st.notes.append(f"EPP {e.service}'s metrics are scraped as job {mine[0]}, the job "
                            f"of {e.deployment}'s pods")
        elif len(jobs) == 1 and len(st.epps) == 1:
            e.job = jobs[0]
            st.notes.append(f"EPP metrics are scraped as job {jobs[0]}, not the Service name "
                            f"{e.service}")
        elif len(near) == 1:
            e.job = near[0]
        elif not jobs:
            st.notes.append(f"no llm_d_epp_* series in {st.namespace} yet; using job "
                            f"{e.service}")
        elif len(st.epps) == 1:
            raise DiscoveryError(f"EPP metrics in {st.namespace} come from jobs "
                                 f"{', '.join(jobs)}; pick one with --set epp.job=NAME")
        else:
            st.notes.append(f"no EPP job in {st.namespace} ({', '.join(jobs)}) is EPP "
                            f"{e.service}'s; using job {e.service}")


def _role_selectors(prom: Optional[Prom], st: Model) -> None:
    """Each role's vLLM selector: its pods, and a role label some of their series carry."""
    ns = q(st.namespace)
    for r in st.roles.values():
        base = f"namespace={ns},pod=~{q(pod_regex(r.deployment, r.kind, r.identity))}"
        r.selector = base
        if prom is None:
            continue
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

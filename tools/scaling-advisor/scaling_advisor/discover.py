"""Find the llm-d stack a template scales: one InferencePool, its EPP and its Deployments by
role, then the label selectors its metrics carry in Prometheus.

The values it fills, for templates to use:
  namespace, pool, epp.service, epp.job, epp.selector,
  <role>.deployment, <role>.selector  (one pair per role: prefill, decode, ...)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .kube import Kube, KubectlError
from .prom import Prom, PromError

POOL_RESOURCES = ("inferencepools.inference.networking.k8s.io",
                  "inferencepools.inference.networking.x-k8s.io")
ROLE_LABELS = ("llm-d.ai/role", "llm-d.ai/llm-d-role")
# Labels a scrape may stamp with the role: the benchmark PodMonitors' `role`, and the pod
# label `llm-d.ai/role` as Prometheus names it.
METRIC_ROLE_LABELS = ("role", "llm_d_ai_role")


class DiscoveryError(RuntimeError):
    pass


def pod_regex(deployment: str) -> str:
    """The pods of one Deployment: <deployment>-<pod-template-hash>-<5 characters>. Anchored
    on the hash, so `x-decode` does not match the pods of `x-decode-canary`."""
    return deployment.replace(".", "\\.") + "-[0-9a-z]+-[0-9a-z]{5}"


def q(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


@dataclass
class Role:
    name: str
    deployment: str
    replicas: int
    ready: int
    selector: str = ""
    gpus: int = 0          # GPUs per pod: the pod template's */gpu limits


def gpus_per_pod(deployment: dict) -> int:
    spec = ((deployment.get("spec", {}).get("template") or {}).get("spec") or {})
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
    roles: Dict[str, Role] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)

    def values(self) -> Dict[str, str]:
        v = {"namespace": self.namespace, "pool": self.pool, "epp.service": self.epp_service,
             "epp.job": self.epp_job,
             "epp.selector": f"namespace={q(self.namespace)},job={q(self.epp_job)}"}
        for r in self.roles.values():
            v[f"{r.name}.deployment"] = r.deployment
            v[f"{r.name}.selector"] = r.selector
        return v


def search_pools(kube: Kube, namespace: Optional[str]) -> Tuple[List[dict], str]:
    """InferencePools the user can see, in `namespace` or everywhere, and where it looked:
    the namespace, or "" for all of them. A user who may not list across namespaces gets
    the context's namespace instead."""
    scope, denied = namespace or "", ""
    for res in POOL_RESOURCES:
        try:
            items = kube.json(["get", res] + (["-n", scope] if scope else ["-A"]),
                              timeout=30).get("items", [])
        except KubectlError as e:
            if not e.forbidden:
                continue
            if scope:
                denied = scope
                continue
            scope = kube.current_namespace()
            try:
                items = kube.json(["get", res, "-n", scope], timeout=30).get("items", [])
            except KubectlError as e2:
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
    if denied:
        raise DiscoveryError(f"you may not list InferencePools in namespace {denied}; "
                             f"enter a namespace you have access to")
    return [], scope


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


def pool_roles(kube: Kube, pool: dict, wanted: Optional[List[str]] = None) -> Dict[str, List[str]]:
    """The pool's Deployments by role: those whose pod template carries the pool's
    selector labels. A Deployment with no role label or suffix in `wanted` is left out."""
    want = pool["selector"] or {}
    try:
        items = kube.json(["get", "deployments", "-n", pool["namespace"]],
                          timeout=30).get("items", [])
    except KubectlError:
        return {}
    out: Dict[str, List[str]] = {}
    for d in items:
        labels = ((d.get("spec", {}).get("template") or {}).get("metadata") or {}) \
            .get("labels") or {}
        if not want or any(labels.get(k) != v for k, v in want.items()):
            continue
        name = d["metadata"]["name"]
        role = _role_of(labels, name, wanted or ["prefill", "decode"])
        if role:
            out.setdefault(role, []).append(name)
    return out


def stack(kube: Kube, prom: Optional[Prom], pool: dict, roles: List[str],
          given: Optional[Dict[str, str]] = None) -> Stack:
    """Resolve the pool's roles to Deployments and their metrics' selectors. `given` holds
    --set values: a `<role>.deployment` there skips the search for that role.

    A Deployment belongs to the pool when its pod template carries the pool's selector
    labels, so a role scaled to zero is found too."""
    given = given or {}
    ns = pool["namespace"]
    st = Stack(namespace=ns, pool=pool["name"], epp_service=pool["epp"])
    want = pool["selector"] or {}
    try:
        items = kube.json(["get", "deployments", "-n", ns], timeout=30).get("items", [])
    except KubectlError as e:
        raise DiscoveryError(f"cannot list Deployments in {ns}: {e.stderr or e}") from None
    by_role: Dict[str, List[dict]] = {}
    for d in items:
        labels = ((d.get("spec", {}).get("template") or {}).get("metadata") or {}) \
            .get("labels") or {}
        if not want or any(labels.get(k) != v for k, v in want.items()):
            continue
        name = d["metadata"]["name"]
        role = _role_of(labels, name, roles)
        if role:
            by_role.setdefault(role, []).append(d)
    for r in roles:
        deps = by_role.get(r, [])
        if given.get(f"{r}.deployment"):
            deps = [d for d in items if d["metadata"]["name"] == given[f"{r}.deployment"]]
            if not deps:
                raise DiscoveryError(f"no Deployment {ns}/{given[f'{r}.deployment']}")
        if not deps:
            have = ", ".join(sorted(by_role)) or "none"
            raise DiscoveryError(f"pool {ns}/{pool['name']} has no {r} Deployment (roles "
                                 f"found: {have}); pass --set {r}.deployment=NAME")
        if len(deps) > 1:
            names = ", ".join(sorted(d["metadata"]["name"] for d in deps))
            raise DiscoveryError(f"pool {ns}/{pool['name']} has {len(deps)} {r} Deployments "
                                 f"({names}); pick one with --set {r}.deployment=NAME")
        d = deps[0]
        st.roles[r] = Role(name=r, deployment=d["metadata"]["name"],
                           replicas=int(d.get("spec", {}).get("replicas", 1)),
                           ready=int(d.get("status", {}).get("readyReplicas", 0) or 0),
                           gpus=gpus_per_pod(d))
    _metric_labels(prom, st)
    return st


def _metric_labels(prom: Optional[Prom], st: Stack) -> None:
    """Pick the EPP's `job` and each role's role matcher from what Prometheus holds."""
    ns = q(st.namespace)
    st.epp_job = st.epp_service
    for r in st.roles.values():
        r.selector = f"namespace={ns},pod=~{q(pod_regex(r.deployment))}"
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
    if st.epp_service in jobs:
        st.epp_job = st.epp_service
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
        base = f"namespace={ns},pod=~{q(pod_regex(r.deployment))}"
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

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
    # No InferencePool to read, or none readable: the EPP pods name their pool.
    found, scope = _search(kube, namespace or "", "pods")
    if found is not None:
        out = epp_stacks(kube, found)
        if out:
            return out, scope
    if denied:
        raise DiscoveryError(f"you may not list InferencePools in namespace {denied}, and "
                             f"no EPP pod there names one; enter a namespace you have "
                             f"access to")
    return [], scope


def _search(kube: Kube, scope: str, res: str) -> Tuple[Optional[List[dict]], str]:
    """List `res` in `scope`, or everywhere when it is "", falling back to the context's
    namespace when listing everywhere is forbidden. None when it cannot be listed."""
    try:
        return kube.json(["get", res] + (["-n", scope] if scope else ["-A"]),
                         timeout=30).get("items", []), scope
    except KubectlError as e:
        if scope or not e.forbidden:
            return None, scope
    scope = kube.current_namespace()
    try:
        return kube.json(["get", res, "-n", scope], timeout=30).get("items", []), scope
    except KubectlError:
        return None, scope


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
    is the labels the namespace's role Deployments share, which is only sure with one EPP
    in the namespace."""
    seen: Dict[Tuple[str, str], dict] = {}
    for p in pods:
        md = p.get("metadata", {})
        c = _epp_container(p.get("spec") or {})
        if c is None:
            continue
        args = [str(a) for a in (c.get("command") or []) + (c.get("args") or [])]
        ns = md.get("namespace", "")
        dep = _owner(p)
        pool = _flag(args, "--pool-name") or dep
        sel_flag = _flag(args, "--endpoint-selector")
        key = (_flag(args, "--pool-namespace") or ns, pool)
        if key in seen:
            continue
        seen[key] = {"namespace": key[0], "name": pool, "epp": dep, "epp_deployment": dep,
                     "epp_labels": md.get("labels") or {}, "selector_flag": sel_flag,
                     "from_epp": md.get("name", "")}
    out = []
    by_ns: Dict[str, int] = {}
    for st in seen.values():
        by_ns[st["namespace"]] = by_ns.get(st["namespace"], 0) + 1
    for st in seen.values():
        ns = st["namespace"]
        st["epp"] = _epp_service(kube, ns, st["epp_labels"]) or st["epp"]
        if st["selector_flag"]:
            st["selector"] = _equalities(st["selector_flag"])
            st["models"] = (f"its model servers are the pods its --endpoint-selector "
                            f"{st['selector_flag']} picks")
        else:
            st["selector"] = _shared_role_labels(kube, ns)
            st["models"] = (f"its model servers are taken to be the Deployments with a role "
                            f"label in {ns}, which share "
                            + (", ".join(f"{k}={v}" for k, v in sorted(st["selector"].items()))
                               or "no label"))
            if by_ns[ns] > 1:
                st["models"] += (f". {by_ns[ns]} EPPs run in {ns}, so pass --set "
                                 f"<role>.deployment=NAME to pick this stack's Deployments")
        st["note"] = (f"InferencePools cannot be read, so the stack comes from EPP pod "
                      f"{st['from_epp']}; {st['models']}")
        for k in ("epp_labels", "selector_flag", "from_epp"):
            st.pop(k)
        out.append(st)
    return sorted(out, key=lambda x: (x["namespace"], x["name"]))


def _equalities(selector: str) -> Dict[str, str]:
    """The `key=value` terms of a label selector; set-based terms are left out."""
    out = {}
    for term in selector.split(","):
        k, sep, v = term.strip().partition("=")
        if sep and not k.endswith("!"):
            out[k.strip()] = v.lstrip("=").strip()
    return out


def _epp_service(kube: Kube, ns: str, labels: Dict[str, str]) -> str:
    """The Service whose selector picks the EPP pod; "" when none can be read."""
    try:
        items = kube.json(["get", "services", "-n", ns], timeout=30).get("items", [])
    except KubectlError:
        return ""
    for svc in items:
        sel = (svc.get("spec") or {}).get("selector") or {}
        if sel and all(labels.get(k) == v for k, v in sel.items()):
            return svc["metadata"]["name"]
    return ""


def _shared_role_labels(kube: Kube, ns: str) -> Dict[str, str]:
    """The pod-template labels every Deployment with a role label in `ns` carries, but the
    role itself."""
    try:
        items = kube.json(["get", "deployments", "-n", ns], timeout=30).get("items", [])
    except KubectlError:
        return {}
    shared: Optional[Dict[str, str]] = None
    for d in items:
        labels = ((d.get("spec", {}).get("template") or {}).get("metadata") or {}) \
            .get("labels") or {}
        if not any(labels.get(k) for k in ROLE_LABELS):
            continue
        mine = {k: v for k, v in labels.items() if k not in ROLE_LABELS}
        shared = mine if shared is None else {k: v for k, v in shared.items()
                                              if mine.get(k) == v}
    return shared or {}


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
    if pool.get("note"):
        st.notes.append(pool["note"])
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

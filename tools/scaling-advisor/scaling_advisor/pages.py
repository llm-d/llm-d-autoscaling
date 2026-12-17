"""The dashboard's Templates page: what a template is, and what a stack runs.

A template page describes a template as written, before any stack fills it in: its
scalers and their signals, every metric those read (the component that produces it, since
which release, and what it measures), its parameters and whether any must be calibrated.

An instance page describes the ScaledObjects KEDA runs on one stack, role by role, and the
built-in template they are an instance of: the one whose scalers, filled in with the
stack's names and the values the ScaledObjects set, match them in everything that decides
the replica count (deployed.compare). When none matches, it names the closest one and
where it differs.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from . import deployed, discover, metrics, template, yamlsub
from .kube import Kube, KubectlError


def _metrics(used: Dict[str, List[str]]) -> List[dict]:
    return [{**metrics.entry(name), "used": where} for name, where in used.items()]


def _use(used: Dict[str, List[str]], query: str, where: str) -> List[str]:
    names = metrics.in_query(query)
    for n in names:
        used.setdefault(n, []).append(where)
    return names


def _text(v) -> str:
    return " ".join(str(v).split()) if v is not None else ""


def template_page(t: template.Template) -> dict:
    """The template as written: placeholders stay `${name}`."""
    doc = yamlsub.load(t.body)
    used: Dict[str, List[str]] = {}
    scalers = []
    for sc in doc.get("scalers") or []:
        name = str(sc.get("name") or "")
        sm = (sc.get("advanced") or {}).get("scalingModifiers") or {}
        signals = []
        for kind, items in (("trigger", sc.get("triggers") or []),
                            ("observed", sc.get("observe") or [])):
            for tr in items:
                q = (tr.get("metadata") or {}).get("query") if kind == "trigger" \
                    else tr.get("query")
                signals.append({
                    "name": str(tr.get("name") or ""), "kind": kind,
                    "says": _text(tr.get("says")), "explain": _text(tr.get("explain")),
                    "query": _text(q),
                    "threshold": _text((tr.get("metadata") or {}).get("threshold"))
                    if kind == "trigger" else "",
                    "metrics": _use(used, _text(q), f"{name} {tr.get('name')}")})
        peak = ((sc.get("tuning") or {}).get("capacity") or {}).get("peak")
        if peak:
            _use(used, _text(peak), f"{name} calibration")
        scalers.append({
            "name": name, "role": str(sc.get("role") or name),
            "min": _text(sc.get("minReplicaCount", 0)),
            "max": _text(sc.get("maxReplicaCount", 100)),
            "formula": _text(sm.get("formula")), "terms": [_text(x) for x in sm.get("terms") or []],
            "signals": signals})
    slos = []
    for m in (doc.get("slos") or {}).get("metrics") or []:
        hist = str(m.get("histogram") or "").removesuffix("_bucket")
        if hist:
            used.setdefault(hist, []).append(f"SLO {m.get('name')}")
        slos.append({"name": str(m.get("name") or ""), "says": _text(m.get("says")),
                     "kind": str(m.get("kind") or "attainment"), "role": str(m.get("role") or ""),
                     "histogram": hist, "threshold": _text(m.get("threshold")),
                     "optional": bool(m.get("optional"))})
    docs = t.parameter_docs()
    calibrated = {c.parameter for c in t.calibration}
    return {
        "name": t.name, "description": t.description, "source": t.source, "model": t.model,
        "builtin": t.path.parent == template.BUILTIN,
        "calibration": {"required": bool(t.calibration),
                        "parameters": [{"parameter": c.parameter, "how": c.how,
                                        "default": t.parameters.get(c.parameter, "")}
                                       for c in t.calibration]},
        "roles": t.roles(), "discovered": t.needs(),
        "parameters": [{"name": k, "default": v, "doc": docs.get(k, ""),
                        "calibrate": k in calibrated} for k, v in t.parameters.items()],
        "scalers": scalers, "slos": slos, "metrics": _metrics(used)}


def _scaledobject(obj: dict, used: Dict[str, List[str]], role: str) -> dict:
    spec = obj.get("spec") or {}
    sm = (spec.get("advanced") or {}).get("scalingModifiers") or {}
    triggers = []
    for i, tr in enumerate(spec.get("triggers") or []):
        md = tr.get("metadata") or {}
        name = str(tr.get("name") or f"#{i}")
        triggers.append({"name": name, "type": str(tr.get("type") or ""),
                         "query": _text(md.get("query")), "threshold": _text(md.get("threshold")),
                         "metricType": str(tr.get("metricType") or "AverageValue"),
                         "metrics": _use(used, _text(md.get("query")), f"{role} {name}")})
    ref = spec.get("scaleTargetRef") or {}
    return {"name": (obj.get("metadata") or {}).get("name", ""),
            "target": f"{ref.get('kind') or 'Deployment'} {ref.get('name', '')}",
            "min": spec.get("minReplicaCount", deployed.KEDA_DEFAULTS["minReplicaCount"]),
            "max": spec.get("maxReplicaCount", deployed.KEDA_DEFAULTS["maxReplicaCount"]),
            "polling": spec.get("pollingInterval", deployed.KEDA_DEFAULTS["pollingInterval"]),
            "formula": _text(sm.get("formula")), "triggers": triggers}


def match(t: template.Template, st: discover.Stack, items: List[dict]) -> Optional[dict]:
    """How the stack's ScaledObjects compare with one template: None when the stack lacks a
    role the template scales or the template cannot be filled in."""
    if not set(t.roles()) <= set(st.roles):
        return None
    targets = {r.name: r.scale_targets() for r in st.roles.values()}
    values, _ = deployed.parameter_values(t, items, targets)
    try:
        scalers = template.instantiate(t, {**st.values(), **values})
    except template.TemplateError:
        return None
    diffs, missing = [], []
    for sc in scalers:
        obj = (deployed.targeting(items, targets[sc.role]) or [None])[0]
        if obj is None:
            missing.append(sc.role)
        else:
            diffs += [f"{sc.role}: {d}" for d in deployed.compare(sc, obj)]
    scaled = {r for r in st.roles if deployed.targeting(items, targets[r])}
    extra = sorted(scaled - {sc.role for sc in scalers})
    return {"template": t.name, "matches": not diffs and not missing and not extra,
            "diffs": diffs, "missing": missing, "extra": extra}


def instance_page(kube: Kube, namespace: Optional[str], pool: Optional[str]) -> dict:
    """The ScaledObjects one stack runs, and the built-in template they instantiate."""
    found = discover.pick_pool(kube, namespace, pool)
    roles = sorted(discover.pool_roles(kube, found)) or ["decode"]
    st = discover.stack(kube, None, found, roles)
    out = {"namespace": st.namespace, "pool": st.pool, "model": st.model, "roles": [],
           "template": None, "closest": None, "error": "", "metrics": []}
    try:
        items = deployed.scaledobjects(kube, st.namespace)
    except KubectlError as e:
        items = []
        out["error"] = ("KEDA is not installed: the cluster has no ScaledObject resource."
                        if e.not_found else f"Cannot list the ScaledObjects: {e.stderr or e}")
    used: Dict[str, List[str]] = {}
    for r in st.roles.values():
        obj = (deployed.targeting(items, r.scale_targets()) or [None])[0]
        out["roles"].append({"role": r.name, "workload": r.workload(),
                             "replicas": r.replicas, "ready": r.ready,
                             "scaledobject": _scaledobject(obj, used, r.name) if obj else None})
    out["metrics"] = _metrics(used)
    if not any(r["scaledobject"] for r in out["roles"]):
        return out
    results = [m for m in (match(template.load(n), st, items) for n in template.builtin_names())
               if m]
    hit = next((m for m in results if m["matches"]), None)
    if hit:
        out["template"] = hit["template"]
    elif results:
        out["closest"] = min(results, key=lambda m: (len(m["missing"]) + len(m["extra"]),
                                                      len(m["diffs"])))
    return out

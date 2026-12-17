"""The dashboard's Templates page: a template filled in for the stack the page shows.

The page's main content is the template as the advisor replays it for the selection: its
scalers with the stack's names and the selection's parameter values filled in, each signal
and the metrics it reads (the component that produces each, since which release, and what
it measures), its parameters with where each value comes from, and whether any must be
calibrated. On top it says whether KEDA runs ScaledObjects for the stack's roles and
whether they are in sync with the filled-in template (deployed.compare), and beside each
parameter the ScaledObjects set, whether the deployed value is the one the page uses.

Without a stack, `template_page` describes the template as written, placeholders and all.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from . import deployed, discover, metrics, template, yamlsub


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


def _same(a: str, b: str) -> bool:
    """Two parameter values alike as written, or as numbers: 2 and 2.0."""
    if a == b:
        return True
    try:
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(a)))
    except ValueError:
        return False


def _keda(setup) -> dict:
    """Whether KEDA runs ScaledObjects for the template's roles, and whether each matches
    the filled-in scaler."""
    st, items = setup.stack, setup.scaledobjects
    if items is None:
        return {"listed": False, "deployed": False, "inSync": None, "roles": [], "instanceOf": None}
    targets = {r.name: r.scale_targets() for r in st.roles.values()}
    roles = []
    for sc in setup.scalers:
        obj = (deployed.targeting(items, targets[sc.role]) or [None])[0]
        diffs = deployed.compare(sc, obj) if obj is not None else []
        roles.append({"scaler": sc.name, "role": sc.role, "workload": st.roles[sc.role].workload(),
                      "scaledobject": obj["metadata"]["name"] if obj is not None else None,
                      "inSync": None if obj is None else not diffs, "diffs": diffs})
    found = [r for r in roles if r["scaledobject"]]
    out = {"listed": True, "deployed": bool(found),
           "inSync": bool(found) and len(found) == len(roles) and all(r["inSync"] for r in roles),
           "roles": roles, "instanceOf": None}
    if found and not out["inSync"]:
        # The ScaledObjects may be another built-in template's instance.
        for name in template.builtin_names():
            if name == setup.tpl.name:
                continue
            m = match(template.load(name), st, items)
            if m and m["matches"]:
                out["instanceOf"] = name
                break
    return out


def _raw(node, path):
    """The template's own text at a path, before filling in: policies by type, triggers by
    name. None when the template leaves the field out."""
    for step in path:
        if isinstance(node, list):
            node = next((x for x in node if isinstance(x, dict)
                         and step in (x.get("type"), x.get("name"))), None)
        elif isinstance(node, dict):
            node = node.get(step)
        else:
            return None
    return node


def _num(v) -> str:
    return f"{v:g}" if isinstance(v, float) else str(v)


def _settings(setup, sc, raw: dict) -> List[dict]:
    """The scaler's KEDA and HPA settings, editable: a field that is a lone placeholder is
    edited through its parameter, any other through keda.<scaler>.<field>. A trigger's
    carry its name in `trigger`."""
    beh = ("advanced", "horizontalPodAutoscalerConfig", "behavior")
    rows = [("KEDA", "minReplicaCount", "Minimum replicas", ("minReplicaCount",), sc.min_replicas, "int"),
            ("KEDA", "maxReplicaCount", "Maximum replicas", ("maxReplicaCount",), sc.max_replicas, "int"),
            ("KEDA", "pollingInterval", "Polling interval, s", ("pollingInterval",), sc.polling, "int"),
            ("KEDA", "cooldownPeriod", "Cooldown before zero, s", ("cooldownPeriod",), sc.cooldown, "int")]
    if sc.fallback:
        rows += [("KEDA", "fallback.failureThreshold", "Fallback after failed reads",
                  ("fallback", "failureThreshold"), sc.fallback_failures, "int"),
                 ("KEDA", "fallback.replicas", "Fallback replicas", ("fallback", "replicas"),
                  sc.fallback_replicas, "int"),
                 ("KEDA", "fallback.behavior", "Fallback behavior", ("fallback", "behavior"),
                  sc.fallback_behavior, "enum:" + ",".join(template.FALLBACK_BEHAVIORS))]
    if sc.formula:
        sm = ("advanced", "scalingModifiers")
        rows += [("KEDA", "target", "Formula target", sm + ("target",), sc.target, "number"),
                 ("KEDA", "activationTarget", "Formula activation target",
                  sm + ("activationTarget",), sc.activation_target, "number")]
    for tr in sc.triggers:
        tp = ("triggers", tr.name, "metadata")
        rows += [("Trigger " + tr.name, f"trigger.{tr.name}.threshold", "Threshold",
                  tp + ("threshold",), tr.threshold, "number"),
                 ("Trigger " + tr.name, f"trigger.{tr.name}.activationThreshold",
                  "Activation threshold", tp + ("activationThreshold",), tr.activation, "number"),
                 ("Trigger " + tr.name, f"trigger.{tr.name}.ignoreNullValues",
                  "No value reads zero", tp + ("ignoreNullValues",),
                  "true" if tr.ignore_null else "false", "enum:true,false")]
    for word, d, r in (("Scaling up", "scaleUp", sc.scale_up), ("Scaling down", "scaleDown", sc.scale_down)):
        g = "HPA " + word.lower()
        rows += [(g, f"{d}.stabilizationWindowSeconds", "Stabilization window, s",
                  beh + (d, "stabilizationWindowSeconds"), r.window, "int"),
                 (g, f"{d}.selectPolicy", "Policy chosen", beh + (d, "selectPolicy"), r.select,
                  "enum:Max,Min,Disabled"),
                 (g, f"{d}.tolerance", "Tolerance", beh + (d, "tolerance"), r.tolerance, "number")]
        for pol in r.policies:
            pp = beh + (d, "policies", pol.type)
            unit = "pods" if pol.type == "Pods" else "percent"
            rows += [(g, f"{d}.{pol.type}.value", f"{pol.type} policy: at most, {unit}",
                      pp + ("value",), pol.value, "int"),
                     (g, f"{d}.{pol.type}.periodSeconds", f"{pol.type} policy: per period, s",
                      pp + ("periodSeconds",), pol.period, "int")]
    out = []
    for group, field_, label, path, value, kind in rows:
        key = f"{template.SETTING}{sc.name}.{field_}"
        trig = field_.split(".")[1] if field_.startswith("trigger.") else ""
        node = _raw(raw, path)
        m = template.PLACEHOLDER.fullmatch(str(node).strip()) if node is not None else None
        param = m.group(1) if m and key not in setup.given else None
        source = ("set" if key in setup.given else setup.source(param) if param else
                  "template" if node is not None else "KEDA default" if group == "KEDA"
                  or group.startswith("Trigger") else "HPA default")
        out.append({"group": group, "key": key, "label": label, "value": _num(value),
                    "parameter": param, "kind": kind, "source": source, "trigger": trig})
    return out


def filled_page(setup) -> dict:
    """The template filled in for a stack: a cli.Setup, with the deployed ScaledObjects
    read (setup.scaledobjects is None when they cannot be listed)."""
    t, st = setup.tpl, setup.stack
    page = template_page(t)
    used: Dict[str, List[str]] = {}
    raws = {str(x.get("name") or ""): x for x in yamlsub.load(t.body).get("scalers") or []}
    scalers = []
    for sc in setup.scalers:
        role = st.roles[sc.role]
        signals = [{"name": tr.name, "kind": "trigger" if tr in sc.triggers else "observed",
                    "says": tr.says, "explain": tr.explain, "query": tr.query,
                    "threshold": f"{tr.threshold:g}" if tr in sc.triggers else "",
                    "metricType": tr.metric_type if tr in sc.triggers else "",
                    "metrics": _use(used, tr.query, f"{sc.name} {tr.name}")}
                   for tr in sc.triggers + sc.observed]
        if sc.capacity and sc.capacity.peak:
            _use(used, sc.capacity.peak, f"{sc.name} calibration")
        # A trigger's settings sit with its query; the scaler's own, in its table.
        settings = _settings(setup, sc, raws.get(sc.name) or {})
        for g in signals:
            g["settings"] = [f for f in settings if f["trigger"] == g["name"]]
        scalers.append({
            "name": sc.name, "role": sc.role, "workload": role.workload(),
            "replicas": role.replicas, "ready": role.ready,
            "min": sc.min_replicas, "max": sc.max_replicas, "polling": sc.polling,
            "cooldown": sc.cooldown, "formula": sc.formula or "", "terms": sc.terms,
            "target": sc.target,
            "fallback": {"failures": sc.fallback_failures, "replicas": sc.fallback_replicas,
                         "behavior": sc.fallback_behavior} if sc.fallback else None,
            "scaleUp": deployed.rules_text(sc.scale_up),
            "scaleDown": deployed.rules_text(sc.scale_down),
            "settings": [f for f in settings if not f["trigger"]],
            "signals": signals})
    for m in (setup.slos.metrics if setup.slos else []):
        used.setdefault(m.histogram, []).append(f"SLO {m.name}")
    docs = t.parameter_docs()
    calibrated = {c.parameter for c in t.calibration}
    dv = setup.deployed_values
    params = []
    for name in t.placeholders():
        value = setup.values.get(name, t.parameters.get(name, ""))
        have = dv.get(name)
        params.append({"name": name, "value": value, "source": setup.source(name),
                       "default": t.parameters.get(name), "doc": docs.get(name, ""),
                       "calibrate": name in calibrated, "deployed": have,
                       "sync": "not-deployed" if have is None else
                               "in-sync" if _same(value, have) else "differs"})
    for c in page["calibration"]["parameters"]:
        c["value"] = setup.values.get(c["parameter"], c["default"])
        c["source"] = setup.source(c["parameter"])
    page.update({
        "filled": True,
        "stack": {"cluster": setup.context, "namespace": st.namespace, "pool": st.pool,
                  "model": st.model},
        "modelMismatch": bool(t.model and st.model and t.model.lower() != st.model.lower()),
        "keda": _keda(setup),
        "scalers": scalers,
        "slos": [{"name": m.name, "says": m.says, "kind": m.kind, "role": m.role,
                  "histogram": m.histogram,
                  "threshold": "" if m.threshold is None else f"{m.threshold:g}",
                  "unit": m.unit, "optional": m.optional}
                 for m in (setup.slos.metrics if setup.slos else [])],
        "parameters": params,
        "metrics": _metrics(used),
        "notes": sorted(set(st.notes + setup.notes))})
    return page

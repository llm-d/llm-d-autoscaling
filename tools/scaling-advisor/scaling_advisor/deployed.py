"""The ScaledObjects deployed on the cluster, beside the template.

The advisor sees two configurations per role: the template it was given and the
ScaledObject KEDA runs. `compare` lists where they differ in what decides the replica
count (bounds, polling, cooldown, triggers and their thresholds, activation and missing
values, the formula and its targets, fallback, the behavior), not in how the template's
parameters are written: `0.7 * 53628` matches a deployed `37540`, and the
queries' label selectors, which discovery fills in, are not compared. `to_scaler` turns a
deployed ScaledObject into a scaler the engine replays like a template's.
"""
from __future__ import annotations

import math
import random
from typing import Dict, List, Optional

from . import formula, template, yamlsub
from .kube import Kube, KubectlError


def same_formula(a: str, b: str) -> bool:
    """Whether two scalingModifiers formulas compute the same thing: written alike, or
    within 0.1 percent of each other on the same inputs."""
    if " ".join(a.split()) == " ".join(b.split()):
        return True
    if not a or not b:
        return False
    try:
        fa, fb = formula.parse(a), formula.parse(b)
    except formula.FormulaError:
        return False
    names = sorted(set(formula.names(fa)) | set(formula.names(fb)))
    rng = random.Random(0)
    for _ in range(20):
        env = {n: rng.choice([0.0, rng.uniform(0.1, 10), rng.uniform(10, 1e5)]) for n in names}
        x, y = formula.evaluate(fa, env), formula.evaluate(fb, env)
        if math.isnan(x) and math.isnan(y) or x == y:
            continue
        if not (math.isfinite(x) and math.isfinite(y)) or \
                abs(x - y) > 1e-3 * max(abs(x), abs(y)):
            return False
    return True


def scaledobjects(kube: Kube, namespace: str) -> List[dict]:
    """The namespace's ScaledObjects. Raises KubectlError (not_found when KEDA is absent)."""
    return kube.json(["get", "scaledobjects.keda.sh", "-n", namespace],
                     timeout=30).get("items", [])


PAUSED = "autoscaling.keda.sh/paused"
PAUSED_REPLICAS = "autoscaling.keda.sh/paused-replicas"


def paused(obj: Optional[dict]) -> Optional[str]:
    """How a ScaledObject is paused, in words, or None. KEDA stops scaling it while the
    autoscaling.keda.sh/paused annotation is "true", or holds it at the count that
    autoscaling.keda.sh/paused-replicas names; its Paused condition reports either."""
    if not obj:
        return None
    ann = (obj.get("metadata") or {}).get("annotations") or {}
    if str(ann.get(PAUSED_REPLICAS, "")).strip():
        return f"paused at {ann[PAUSED_REPLICAS]} replicas ({PAUSED_REPLICAS})"
    if str(ann.get(PAUSED, "")).strip().lower() == "true":
        return f"paused ({PAUSED})"
    cond = {c.get("type"): c for c in ((obj.get("status") or {}).get("conditions") or [])}
    if (cond.get("Paused") or {}).get("status") == "True":
        return "paused (its Paused condition is True)"
    return None


def targeting(items: List[dict], targets) -> List[dict]:
    """The ScaledObjects that scale a role. `targets` is the workload's name, or the
    (kind, name) pairs of Role.scale_targets(); a pair with kind "" matches any kind."""
    if isinstance(targets, str):
        targets = [("", targets)]
    out = []
    for o in items:
        ref = o.get("spec", {}).get("scaleTargetRef") or {}
        if any(ref.get("name") == n and (not k or ref.get("kind") == k) for k, n in targets):
            out.append(o)
    return out


def rules_text(r: template.Rules) -> str:
    pols = ", ".join(f"{p.type} {p.value} per {p.period} s" for p in r.policies)
    tol = "" if abs(r.tolerance - 0.1) < 1e-12 else f", tolerance {r.tolerance:g}"
    return f"window {r.window} s, {r.select} of {pols}{tol}"


def _fallback_text(s: template.Scaler) -> str:
    if not s.fallback:
        return "none"
    return (f"{s.fallback_replicas} replicas after {s.fallback_failures} failed reads, "
            f"{s.fallback_behavior}")


def compare(sc: template.Scaler, obj: dict) -> List[str]:
    """Where a deployed ScaledObject differs from the template's scaler, in words: bounds,
    polling and cooldown, triggers (thresholds, activation, metric types, missing values),
    the formula and its targets, fallback, and the HPA's behavior."""
    spec = obj.get("spec", {})
    diffs = []
    for field, have, want in (("minReplicaCount", spec.get("minReplicaCount", 0),
                               sc.min_replicas),
                              ("maxReplicaCount", spec.get("maxReplicaCount", 100),
                               sc.max_replicas)):
        if int(have) != want:
            diffs.append(f"{field} {have} (the template says {want})")
    trig = {t.get("name") or f"#{i}": t for i, t in enumerate(spec.get("triggers") or [])}
    want_names = [t.name for t in sc.triggers]
    if sorted(trig) != sorted(want_names):
        diffs.append(f"triggers {', '.join(sorted(trig)) or 'none'} (the template has "
                     f"{', '.join(want_names)})")
    else:
        for t in sc.triggers:
            md = trig[t.name].get("metadata") or {}
            try:
                th = float(md.get("threshold", 1))
            except ValueError:
                th = None
            if th is not None and abs(th - t.threshold) > 1e-9 * max(1, abs(th)):
                diffs.append(f"{t.name} threshold {md.get('threshold')} (the template says "
                             f"{t.threshold:g})")
            mt = trig[t.name].get("metricType") or "AverageValue"
            if mt != t.metric_type:
                diffs.append(f"{t.name} metricType {mt} (the template says {t.metric_type})")
    sm = ((spec.get("advanced") or {}).get("scalingModifiers") or {})
    have_f = " ".join(str(sm.get("formula") or "").split())
    if not same_formula(have_f, sc.formula or ""):
        diffs.append(f"its formula is {have_f or 'none'} (the template's is "
                     f"{sc.formula or 'none'})")
    try:
        mine = to_scaler(obj, sc)
    except template.TemplateError:
        mine = None
    if mine:
        for word, have_r, want_r in (("scale-up", mine.scale_up, sc.scale_up),
                                     ("scale-down", mine.scale_down, sc.scale_down)):
            if rules_text(have_r) != rules_text(want_r):
                diffs.append(f"{word} {rules_text(have_r)} (the template says {rules_text(want_r)})")
        for field, have_v, want_v in (("pollingInterval", mine.polling, sc.polling),
                                      ("cooldownPeriod", mine.cooldown, sc.cooldown)):
            if have_v != want_v:
                diffs.append(f"{field} {have_v} (the template says {want_v})")
        if _fallback_text(mine) != _fallback_text(sc):
            diffs.append(f"fallback {_fallback_text(mine)} (the template says "
                         f"{_fallback_text(sc)})")
        if sc.formula and mine.formula:
            for field, have_v, want_v in (("target", mine.target, sc.target),
                                          ("activationTarget", mine.activation_target,
                                           sc.activation_target)):
                if abs(have_v - want_v) > 1e-9 * max(1, abs(want_v)):
                    diffs.append(f"scalingModifiers {field} {have_v:g} (the template says "
                                 f"{want_v:g})")
        theirs = {t.name: t for t in mine.triggers}
        for t in sc.triggers:
            d = theirs.get(t.name)
            if d is None:
                continue
            if abs(d.activation - t.activation) > 1e-9 * max(1, abs(t.activation)):
                diffs.append(f"{t.name} activationThreshold {d.activation:g} (the template says "
                             f"{t.activation:g})")
            if d.ignore_null != t.ignore_null:
                diffs.append(f"{t.name} ignoreNullValues {str(d.ignore_null).lower()} (the "
                             f"template says {str(t.ignore_null).lower()})")
    return diffs


def to_scaler(obj: dict, like: template.Scaler) -> template.Scaler:
    """The deployed ScaledObject as a scaler, named and described like the template's
    where the two agree: the role, each trigger's `says`, the formula's terms."""
    spec = dict(obj.get("spec", {}))
    spec["name"], spec["role"] = like.name, like.role
    says = {t.name: t for t in like.triggers}
    spec["triggers"] = [{**t, "says": (says[t["name"]].says if t.get("name") in says
                                       else t.get("name")),
                         "explain": (says[t["name"]].explain if t.get("name") in says else ""),
                         "hold": t.get("name") in says and says[t["name"]].hold}
                        for t in spec.get("triggers") or []]
    sm = dict(((spec.get("advanced") or {}).get("scalingModifiers") or {}))
    if sm and like.terms:
        try:
            n = len(formula.compile_formula(" ".join(str(sm.get("formula") or "").split()))[1])
        except formula.FormulaError:
            n = -1
        if n == len(like.terms):
            sm["terms"] = like.terms
        spec["advanced"] = {**spec["advanced"], "scalingModifiers": sm}
    return template._scaler(spec)


KEDA_DEFAULTS = {"minReplicaCount": 0, "maxReplicaCount": 100, "pollingInterval": 30,
                 "cooldownPeriod": 300}
# Template fields that are the advisor's own, with nothing to read on a ScaledObject.
NOT_KEDA = {"name", "role", "says", "explain", "hold", "terms", "flow", "tuning", "observe",
            "query", "formula"}


def _text(v) -> str:
    """A deployed scalar as a parameter value: 2, not 2.0 or "2"."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(x)) if x.is_integer() else f"{x:g}"


def _walk(tnode, dnode, found: Dict[str, List[str]]) -> None:
    """Pair the template's raw scaler with the deployed spec: each lone `${name}` takes the
    deployed value at the same place. Triggers pair by name, policies by type."""
    if isinstance(tnode, str):
        m = template.PLACEHOLDER.fullmatch(tnode.strip())
        if m and dnode is not None and not isinstance(dnode, (dict, list)):
            found.setdefault(m.group(1), []).append(_text(dnode))
        return
    if isinstance(tnode, dict) and isinstance(dnode, dict):
        for k, v in tnode.items():
            if k in NOT_KEDA:
                continue
            if k in ("triggers", "policies") and isinstance(v, list):
                key = "name" if k == "triggers" else "type"
                theirs = {d.get(key): d for d in dnode.get(k) or [] if isinstance(d, dict)}
                for t in v:
                    if isinstance(t, dict) and t.get(key) in theirs:
                        _walk(t, theirs[t.get(key)], found)
            else:
                _walk(v, dnode.get(k), found)


def parameter_values(t: template.Template, items: List[dict],
                     deployments: Dict[str, str]) -> "tuple[Dict[str, str], List[str]]":
    """The template parameters the deployed ScaledObjects set: each lone `${name}` field
    takes the deployed value. A parameter the ScaledObjects disagree on keeps its default,
    with a note. Returns (values, notes)."""
    found: Dict[str, List[str]] = {}
    for raw in yamlsub.load(t.body).get("scalers") or []:
        role = str(raw.get("role") or raw.get("name") or "")
        obj = (targeting(items, deployments.get(role, "")) or [None])[0]
        if obj is not None:
            # A field the ScaledObject leaves out has KEDA's default, which is its value.
            _walk(raw, {**KEDA_DEFAULTS, **(obj.get("spec") or {})}, found)
    values, notes = {}, []
    for name, vs in found.items():
        if len(set(vs)) == 1:
            values[name] = vs[0]
        else:
            notes.append(f"the deployed ScaledObjects disagree on {name} "
                         f"({', '.join(sorted(set(vs)))}); using the template's default")
    return values, notes


def for_roles(kube: Kube, namespace: str, scalers: List[template.Scaler],
              deployments: Dict[str, str]) -> Dict[str, Optional[dict]]:
    """Each scaler's deployed ScaledObject (the first that targets its Deployment), or
    None; {} when the ScaledObjects cannot be listed."""
    try:
        items = scaledobjects(kube, namespace)
    except KubectlError:
        return {}
    return {sc.name: (targeting(items, deployments[sc.role]) or [None])[0] for sc in scalers}

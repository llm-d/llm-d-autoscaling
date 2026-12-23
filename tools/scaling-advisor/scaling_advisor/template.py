"""Templates: KEDA ScaledObject-like scalers with `${name}` placeholders.

A template's `parameters` give defaults. Discovery fills the model's names, and `--set`
overrides either. Placeholders are replaced in the text before it is parsed, so a value
can sit anywhere: in a query, a formula or a replica bound. `${name|seconds}` is a duration
parameter (`90s`, `5m`, `1h`) in seconds, so a query can divide by the window it reads over.
"""
from __future__ import annotations

import functools
import math
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Dict, List, Optional

from . import formula, yamlsub

PLACEHOLDER = re.compile(r"\$\{([\w.\-]+)(?:\|(seconds))?\}")
DURATION = re.compile(r"(?:[0-9]+[smhdwy])+")
UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}
BUILTIN = Path(__file__).parent / "templates"


class TemplateError(ValueError):
    pass


@dataclass
class Policy:
    type: str          # Pods | Percent
    value: int
    period: int        # seconds


@dataclass
class Rules:
    window: int                    # stabilizationWindowSeconds
    select: str = "Max"            # Max | Min | Disabled
    policies: List[Policy] = field(default_factory=list)
    tolerance: float = 0.1         # the HPA's default (--horizontal-pod-autoscaler-tolerance)


@dataclass
class Trigger:
    name: str
    query: str
    says: str
    threshold: float = 1.0
    activation: float = 0.0
    metric_type: str = "AverageValue"
    ignore_null: bool = True
    explain: str = ""              # what it measures and why, for the dashboard
    hold: bool = False             # reads no value unless the pool is stressed, and then at
                                   # most the Ready replicas: it holds the pool, never grows it


@dataclass
class Flow:
    """The triggers that measure the work arriving at a role and leaving it, at the same
    unit per second. `backlog` is the work in the role now; each replica is sized to
    `per_replica` of it. `wait` is the time, in seconds, a queue must clear within."""
    incoming: str
    outgoing: str
    backlog: str = ""
    per_replica: Optional[float] = None
    wait: Optional[float] = None


@dataclass
class Capacity:
    """What one replica holds, for tuning: the parameter that sets it, the trigger that
    measures the role's load in its unit, and the SLO it protects. The parameter times
    `scale` is the load one replica is sized to. The load is the role's total; per replica,
    it is divided by the Ready replicas.

    A knee, such as prefill.knee, names a `peak` query instead of `load` and `slo`: the
    rate each pod reaches, by pod, whose highest value over `lookback` the advisor
    reports against the parameter."""
    parameter: str
    load: str = ""
    slo: str = ""
    scale: float = 1.0
    unit: str = ""         # the load's unit, for the text: "prompt tokens/s"
    peak: str = ""         # PromQL, one series per pod
    lookback: str = ""     # Prometheus duration: 24h


@dataclass
class Scaler:
    name: str
    role: str
    min_replicas: int
    max_replicas: int
    triggers: List[Trigger]
    scale_up: Rules
    scale_down: Rules
    polling: int = 30
    cooldown: int = 300
    formula: Optional[str] = None
    target: float = 1.0
    activation_target: float = 0.0
    metric_type: str = "AverageValue"
    terms: List[str] = field(default_factory=list)   # what each term of the formula measures
    fallback: bool = False
    fallback_failures: int = 3
    fallback_replicas: int = 0
    fallback_behavior: str = "static"
    flow: Optional[Flow] = None
    capacity: Optional[Capacity] = None
    # Signals the advisor reads that KEDA does not: inputs to predictions and tuning only.
    observed: List[Trigger] = field(default_factory=list)

    def signal(self, name: str) -> Optional[Trigger]:
        """A trigger or an observed signal, by name."""
        return next((t for t in self.triggers + self.observed if t.name == name), None)

    @property
    def tolerance_up(self) -> float:
        return self.scale_up.tolerance

    @property
    def tolerance_down(self) -> float:
        return self.scale_down.tolerance

    def compiled(self):
        return formula.compile_formula(self.formula) if self.formula else None


@dataclass
class Calibration:
    """A constant measured for one model and hardware, and how to measure it again."""
    parameter: str
    how: str


@dataclass
class Template:
    name: str
    description: str
    source: str
    path: Path
    text: str
    parameters: Dict[str, str]
    model: str = ""     # the model its constants were calibrated for, when one is named
    # The parameters to measure again for another model or hardware; none when its
    # constants are targets rather than measurements.
    calibration: List[Calibration] = field(default_factory=list)

    @property
    def body(self) -> str:
        """The text without comment lines, which may mention placeholders."""
        return "\n".join(ln for ln in self.text.splitlines() if not ln.lstrip().startswith("#"))

    def placeholders(self) -> List[str]:
        return list(_placeholders(self.body))

    def roles(self) -> List[str]:
        return list(_roles(self.body))

    def needs(self) -> List[str]:
        """Placeholders with no default: the values discovery or --set must give."""
        return [p for p in self.placeholders() if p not in self.parameters]

    def parameter_docs(self) -> Dict[str, str]:
        """Each parameter's comment, the comment lines right above it under `parameters`."""
        out: Dict[str, str] = {}
        inside, lines = False, []
        for ln in self.text.splitlines():
            if not ln.strip():
                lines = []
            elif not ln[0].isspace():
                inside, lines = ln.startswith("parameters:"), []
            elif inside and ln.lstrip().startswith("#"):
                lines.append(ln.lstrip()[1:].strip())
            elif inside:
                key = ln.split(":", 1)[0].strip()
                if lines and key in self.parameters:
                    out[key] = " ".join(lines)
                lines = []
        return out


@functools.lru_cache(maxsize=64)
def _placeholders(body: str) -> tuple:
    return tuple(sorted({m.group(1) for m in PLACEHOLDER.finditer(body)}))


def seconds(duration: str) -> int:
    """A Prometheus duration, such as 90s, 5m or 1m30s, in seconds."""
    text = duration.strip()
    total = (sum(int(n) * UNIT_SECONDS[u] for n, u in re.findall(r"([0-9]+)([smhdwy])", text))
             if DURATION.fullmatch(text) else 0)
    if total <= 0:
        raise TemplateError(f"{duration!r} is not a duration such as 90s, 5m or 1h")
    return total


def substitute(text: str, env: Dict[str, str]) -> str:
    """`text` with each placeholder replaced by its value in `env`."""
    return PLACEHOLDER.sub(lambda m: str(seconds(env[m.group(1)])) if m.group(2)
                           else env[m.group(1)], text)


@functools.lru_cache(maxsize=64)
def _roles(body: str) -> tuple:
    doc = yamlsub.load(body)
    return tuple(str(x.get("role") or x.get("name")) for x in doc.get("scalers") or [])


BEHAVIOR = ("advanced", "horizontalPodAutoscalerConfig", "behavior")
# Where each tunable setting sits in a scaler, for `params`.
SETTINGS = {
    "min": ("minReplicaCount",),
    "max": ("maxReplicaCount",),
    "scaleUpWindow": BEHAVIOR + ("scaleUp", "stabilizationWindowSeconds"),
    "scaleDownWindow": BEHAVIOR + ("scaleDown", "stabilizationWindowSeconds"),
    "scaleUpPods": BEHAVIOR + ("scaleUp", "policies", "Pods", "value"),
}


def params(t: Template, scaler: str) -> Dict[str, str]:
    """The template parameters behind a scaler's tunable settings, when each is a lone
    placeholder: {"min": "prefill.minReplicas", "scaleUpWindow": ..., ...}."""
    for sc in yamlsub.load(t.body).get("scalers") or []:
        if str(sc.get("name") or "") != scaler:
            continue
        out = {}
        for key, path in SETTINGS.items():
            node = sc
            for step in path:
                if isinstance(node, list):      # a policy list: the policy of that type
                    node = next((p for p in node if isinstance(p, dict)
                                 and p.get("type") == step), None)
                elif isinstance(node, dict):
                    node = node.get(step)
                else:
                    node = None
                if node is None:
                    break
            m = PLACEHOLDER.fullmatch(str(node).strip()) if node is not None else None
            if m:
                out[key] = m.group(1)
        return out
    return {}


def builtin_names() -> List[str]:
    return sorted(p.stem for p in BUILTIN.glob("*.yaml"))


# Loaded templates by file and modification time: the dashboard loads each on every call.
_LOADED: Dict[tuple, Template] = {}


def load(ref: str) -> Template:
    """A template by file or built-in name. The result is shared: do not change it."""
    p = Path(ref)
    if not p.exists():
        p = BUILTIN / f"{ref}.yaml"
        if not p.exists():
            raise TemplateError(f"no template {ref!r}: not a file, and not one of "
                                f"{', '.join(builtin_names())}")
    key = (str(p.resolve()), p.stat().st_mtime_ns)
    if key not in _LOADED:
        _LOADED[key] = _load(p)
    return _LOADED[key]


def _load(p: Path) -> Template:
    text = p.read_text()
    doc = yamlsub.load(text)
    params = {str(k): _text(v) for k, v in (doc.get("parameters") or {}).items()}
    cal = []
    for c in doc.get("calibration") or []:
        name = str((c or {}).get("parameter") or "")
        if name not in params:
            raise TemplateError(f"{p}: calibration names {name or 'no parameter'}, which is not "
                                f"one of its parameters")
        cal.append(Calibration(parameter=name, how=" ".join(str(c.get("how") or "").split())))
    return Template(name=str(doc.get("name") or p.stem), description=str(doc.get("description") or ""),
                    source=str(doc.get("source") or ""), path=p, text=text, parameters=params,
                    model=str(doc.get("model") or ""), calibration=cal)


def _text(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return "" if v is None else str(v)


@dataclass
class SLOMetric:
    """One latency histogram. An `attainment` metric is the share of requests under its
    threshold; a `distribution` metric has no threshold and is shown as its quantiles, as
    for TTFT, whose target grows with the prompt. An `optional` one may have no series."""
    name: str
    says: str
    role: str
    histogram: str        # a Prometheus histogram, without the _bucket suffix
    selector: str
    threshold: Optional[float] = None   # in `unit`; None for a distribution
    window: str = "2m"    # the rate() window
    kind: str = "attainment"
    unit: str = "s"
    optional: bool = False


@dataclass
class SLOs:
    attainment: float     # the share of requests that must meet each threshold
    metrics: List[SLOMetric] = field(default_factory=list)


def _filled(t: Template, values: Dict[str, str]) -> dict:
    env = {**t.parameters, **values}
    missing = [m for m in t.placeholders() if m not in env]
    if missing:
        raise TemplateError("no value for " + ", ".join(missing) +
                            "; discovery did not find them, so pass --set name=value")
    doc = yamlsub.load(substitute(t.body, env))
    for key, v in values.items():
        if key.startswith(SETTING):
            apply_setting(doc, key, v)
    return doc


# A KEDA or HPA field the template writes as a literal, set like a parameter:
# keda.<scaler>.<field>, with <field> one of
#   minReplicaCount maxReplicaCount pollingInterval cooldownPeriod
#   fallback.failureThreshold fallback.replicas fallback.behavior
#   target activationTarget                      (scalingModifiers)
#   trigger.<name>.threshold trigger.<name>.activationThreshold trigger.<name>.ignoreNullValues
#   scaleUp|scaleDown.stabilizationWindowSeconds .selectPolicy .tolerance
#   scaleUp|scaleDown.Pods|Percent.value .periodSeconds
# It applies after the placeholders are filled in, so it wins over a parameter in the field.
SETTING = "keda."
TOP = ("minReplicaCount", "maxReplicaCount", "pollingInterval", "cooldownPeriod")
FALLBACK = ("failureThreshold", "replicas", "behavior")
MODIFIERS = ("target", "activationTarget")
TRIGGER = ("threshold", "activationThreshold", "ignoreNullValues")
RULES = ("stabilizationWindowSeconds", "selectPolicy", "tolerance")
POLICY = ("value", "periodSeconds")


def _rules_dict(r: "Rules") -> dict:
    return {"stabilizationWindowSeconds": r.window, "selectPolicy": r.select,
            "policies": [{"type": p.type, "value": p.value, "periodSeconds": p.period}
                         for p in r.policies]}


def apply_setting(doc: dict, key: str, value: str) -> None:
    """Set one keda.<scaler>.<field> in a filled-in template's document."""
    scaler, _, field_ = key[len(SETTING):].partition(".")
    sc = next((x for x in doc.get("scalers") or [] if str(x.get("name") or "") == scaler), None)
    if sc is None:
        raise TemplateError(f"--set {key}: the template has no scaler {scaler}")
    parts = field_.split(".")
    bad = TemplateError(f"--set {key}: {field_ or 'nothing'} is not a KEDA or HPA setting "
                        f"of {scaler}")
    if len(parts) == 1 and parts[0] in TOP:
        sc[parts[0]] = value
    elif len(parts) == 2 and parts[0] == "fallback" and parts[1] in FALLBACK:
        fb = sc.get("fallback")
        if not isinstance(fb, dict):
            raise TemplateError(f"--set {key}: {scaler} has no fallback")
        fb[parts[1]] = value
    elif len(parts) == 1 and parts[0] in MODIFIERS:
        sm = (sc.get("advanced") or {}).get("scalingModifiers")
        if not isinstance(sm, dict):
            raise TemplateError(f"--set {key}: {scaler} has no scalingModifiers")
        sm[parts[0]] = value
    elif len(parts) == 3 and parts[0] == "trigger" and parts[2] in TRIGGER:
        tr = next((x for x in sc.get("triggers") or [] if x.get("name") == parts[1]), None)
        if tr is None:
            raise TemplateError(f"--set {key}: {scaler} has no trigger {parts[1]}")
        tr.setdefault("metadata", {})[parts[2]] = value
    elif parts[0] in ("scaleUp", "scaleDown") and len(parts) in (2, 3):
        beh = sc.setdefault("advanced", {}).setdefault("horizontalPodAutoscalerConfig", {}) \
            .setdefault("behavior", {})
        if not isinstance(beh.get(parts[0]), dict):
            # The HPA's defaults, written out, so that one field changes and the rest stays.
            beh[parts[0]] = _rules_dict(DEFAULT_UP if parts[0] == "scaleUp" else DEFAULT_DOWN)
        rules = beh[parts[0]]
        if len(parts) == 2 and parts[1] in RULES:
            rules[parts[1]] = value
        elif len(parts) == 3 and parts[1] in ("Pods", "Percent") and parts[2] in POLICY:
            pol = next((p for p in rules.get("policies") or [] if p.get("type") == parts[1]), None)
            if pol is None:
                raise TemplateError(f"--set {key}: {scaler} {parts[0]} has no {parts[1]} policy")
            pol[parts[2]] = value
        else:
            raise bad
    else:
        raise bad


def instantiate(t: Template, values: Dict[str, str]) -> List[Scaler]:
    """Fill the placeholders and build the scalers. `values` holds the discovered names and
    the --set overrides, the latter last."""
    scalers = [_scaler(s) for s in _filled(t, values).get("scalers") or []]
    if not scalers:
        raise TemplateError(f"{t.path}: no scalers")
    return scalers


def slos(t: Template, values: Dict[str, str]) -> Optional[SLOs]:
    """The template's `slos` section filled in, or None when it has none."""
    d = _filled(t, values).get("slos")
    if not d:
        return None
    att = _num(d.get("attainment", 0.9), "slos attainment")
    if not 0 < att <= 1:
        raise TemplateError(f"slos attainment {att:g} is not a share between 0 and 1")
    out = SLOs(attainment=att)
    for m in d.get("metrics") or []:
        name = str(m.get("name") or "")
        if not m.get("histogram"):
            raise TemplateError(f"slos: metric {name} has no histogram")
        kind = str(m.get("kind") or "attainment")
        if kind not in ("attainment", "distribution"):
            raise TemplateError(f"slos: metric {name} kind {kind} is not attainment or "
                                f"distribution")
        out.metrics.append(SLOMetric(
            name=name, says=str(m.get("says") or name), role=str(m.get("role") or ""),
            histogram=str(m["histogram"]).removesuffix("_bucket"), selector=str(m.get("selector") or ""),
            threshold=_positive(m.get("threshold"), f"slos {name} threshold")
            if kind == "attainment" else None,
            window=str(m.get("window") or "2m"), kind=kind, unit=str(m.get("unit") or "s"),
            optional=bool(m.get("optional"))))
    return out


def _num(v, what: str) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise TemplateError(f"{what}: {v!r} is not a number") from None
    if not math.isfinite(x):
        raise TemplateError(f"{what}: {v!r} is not a finite number")
    return x


def _expr(v, what: str) -> float:
    """A number, or arithmetic on numbers such as `15928 * 1.5`."""
    try:
        float(v)
    except (TypeError, ValueError):
        try:
            x = formula.evaluate(formula.parse(str(v)), {})
        except (formula.FormulaError, KeyError):
            raise TemplateError(f"{what}: {v!r} is not a number") from None
        if not math.isfinite(x):
            raise TemplateError(f"{what}: {v!r} is not a finite number")
        return x
    return _num(v, what)            # a plain number: _num refuses NaN and infinity


def _positive(v, what: str) -> float:
    x = _expr(v, what)
    if x <= 0:
        raise TemplateError(f"{what}: {v!r} must be more than 0")
    return x


def _rules(d: Optional[dict], default: Rules) -> Rules:
    if not d:
        return default
    pols = [Policy(type=str(p["type"]), value=int(_num(p["value"], "policy value")),
                   period=int(_num(p["periodSeconds"], "periodSeconds")))
            for p in d.get("policies") or []]
    return Rules(window=int(_num(d.get("stabilizationWindowSeconds", default.window),
                                 "stabilizationWindowSeconds")),
                 select=str(d.get("selectPolicy") or "Max"),
                 policies=pols or default.policies,
                 tolerance=_num(d.get("tolerance", default.tolerance), "tolerance"))


FALLBACK_BEHAVIORS = ("static", "currentReplicas", "currentReplicasIfHigher",
                      "currentReplicasIfLower")

# The HPA's defaults (autoscaling/v2), used when a template sets no behavior.
DEFAULT_UP = Rules(window=0, policies=[Policy("Pods", 4, 15), Policy("Percent", 100, 15)])
DEFAULT_DOWN = Rules(window=300, policies=[Policy("Percent", 100, 15)])


def _scaler(s: dict) -> Scaler:
    name = str(s.get("name") or "")
    adv = s.get("advanced") or {}
    beh = (adv.get("horizontalPodAutoscalerConfig") or {}).get("behavior") or {}
    sm = adv.get("scalingModifiers") or {}
    triggers = []
    for tr in s.get("triggers") or []:
        if tr.get("type") != "prometheus":
            raise TemplateError(f"{name}: trigger {tr.get('name')}: only prometheus triggers "
                                f"are supported, not {tr.get('type')}")
        md = tr.get("metadata") or {}
        if not md.get("query"):
            raise TemplateError(f"{name}: trigger {tr.get('name')} has no query")
        triggers.append(Trigger(
            name=str(tr.get("name") or f"trigger{len(triggers)}"),
            query=" ".join(str(md["query"]).split()),
            says=str(tr.get("says") or tr.get("name") or "a signal"),
            threshold=_positive(md.get("threshold", 1), "threshold"),
            activation=_num(md.get("activationThreshold", 0), "activationThreshold"),
            metric_type=str(tr.get("metricType") or "AverageValue"),
            ignore_null=str(md.get("ignoreNullValues", "true")).lower() != "false",
            explain=" ".join(str(tr.get("explain") or "").split()),
            hold=str(tr.get("hold", "false")).lower() == "true"))
        if triggers[-1].hold and not triggers[-1].ignore_null:
            raise TemplateError(f"{name}: trigger {triggers[-1].name} is a hold: it reads no "
                                f"value while the pool is not stressed, so ignoreNullValues "
                                f"must be true")
    if not triggers:
        raise TemplateError(f"{name}: no triggers")
    for tr in triggers:
        if tr.metric_type not in ("AverageValue", "Value") and not sm:
            raise TemplateError(f"{name}: trigger {tr.name}: only AverageValue and Value "
                                f"are supported, not {tr.metric_type}")
    fb = s.get("fallback") or {}
    sc = Scaler(
        name=name, role=str(s.get("role") or name),
        min_replicas=int(_num(s.get("minReplicaCount", 0), "minReplicaCount")),
        max_replicas=int(_num(s.get("maxReplicaCount", 100), "maxReplicaCount")),
        triggers=triggers,
        scale_up=_rules(beh.get("scaleUp"), DEFAULT_UP),
        scale_down=_rules(beh.get("scaleDown"), DEFAULT_DOWN),
        polling=int(_num(s.get("pollingInterval", 30), "pollingInterval")),
        cooldown=int(_num(s.get("cooldownPeriod", 300), "cooldownPeriod")),
        fallback=bool(fb),
        fallback_failures=int(_num(fb.get("failureThreshold", 3), "failureThreshold")),
        fallback_replicas=int(_num(fb.get("replicas", 0), "fallback replicas")),
        fallback_behavior=str(fb.get("behavior") or "static"))
    if sc.fallback_behavior not in FALLBACK_BEHAVIORS:
        raise TemplateError(f"{name}: fallback behavior {sc.fallback_behavior} is not supported "
                            f"(use one of {', '.join(FALLBACK_BEHAVIORS)})")
    if sm:
        sc.formula = " ".join(str(sm.get("formula") or "").split())
        if not sc.formula:
            raise TemplateError(f"{name}: scalingModifiers has no formula")
        if str(sm.get("metricType") or "AverageValue") != "AverageValue":
            raise TemplateError(f"{name}: scalingModifiers: only AverageValue is supported")
        sc.target = _positive(sm.get("target", 1), "scalingModifiers target")
        sc.activation_target = _num(sm.get("activationTarget", 0), "activationTarget")
        try:
            node, terms = formula.compile_formula(sc.formula)
        except formula.FormulaError as e:
            raise TemplateError(f"{name}: formula: {e}") from None
        known = {t.name for t in triggers}
        unknown = sorted(set(formula.names(node)) - known)
        if unknown:
            raise TemplateError(f"{name}: formula uses {', '.join(unknown)}, which no trigger defines")
        sc.terms = [str(x) for x in sm.get("terms") or []]
        if sc.terms and len(sc.terms) != len(terms):
            raise TemplateError(f"{name}: {len(sc.terms)} terms described, the formula has "
                                f"{len(terms)}")
        if not sc.terms:
            sc.terms = [f"term {i + 1} of the formula" for i in range(len(terms))]
    for ob in s.get("observe") or []:
        if not ob.get("name") or not ob.get("query"):
            raise TemplateError(f"{name}: an observed signal needs a name and a query")
        sc.observed.append(Trigger(name=str(ob["name"]), query=" ".join(str(ob["query"]).split()),
                                   says=str(ob.get("says") or ob["name"]),
                                   explain=" ".join(str(ob.get("explain") or "").split())))
    clash = {t.name for t in triggers} & {o.name for o in sc.observed}
    if clash:
        raise TemplateError(f"{name}: {', '.join(sorted(clash))} is both a trigger and observed")
    fl = s.get("flow")
    if fl:
        known = {t.name for t in triggers + sc.observed}
        names = {k: str(fl.get(k) or "") for k in ("incoming", "outgoing", "backlog")}
        if not names["incoming"] or not names["outgoing"]:
            raise TemplateError(f"{name}: flow needs incoming and outgoing")
        bad = sorted(v for v in names.values() if v and v not in known)
        if bad:
            raise TemplateError(f"{name}: flow names {', '.join(bad)}, which no trigger defines")
        sc.flow = Flow(incoming=names["incoming"], outgoing=names["outgoing"],
                       backlog=names["backlog"],
                       per_replica=_positive(fl["perReplica"], "flow perReplica")
                       if fl.get("perReplica") is not None else None,
                       wait=_positive(fl["wait"], "flow wait")
                       if fl.get("wait") is not None else None)
        if sc.flow.per_replica and not sc.flow.backlog:
            raise TemplateError(f"{name}: flow perReplica needs a backlog trigger")
    cap = (s.get("tuning") or {}).get("capacity")
    if cap:
        unknown = set(cap) - {f.name for f in fields(Capacity)}
        if unknown:
            raise TemplateError(f"{name}: unknown capacity field {min(unknown)}")
        peak = str(cap.get("peak") or "").strip()
        if peak:
            if not cap.get("parameter"):
                raise TemplateError(f"{name}: tuning capacity needs parameter")
            lookback = str(cap.get("lookback") or "24h")
            if not re.fullmatch(r"[1-9][0-9]*[smhdw]", lookback):
                raise TemplateError(f"{name}: tuning capacity lookback {lookback} is not a "
                                    f"duration such as 24h")
        elif not cap.get("parameter") or not cap.get("load") or not cap.get("slo"):
            raise TemplateError(f"{name}: tuning capacity needs parameter, load and slo, "
                                f"or parameter and peak")
        elif not sc.signal(str(cap["load"])):
            raise TemplateError(f"{name}: tuning capacity load {cap['load']} is not a signal")
        sc.capacity = Capacity(parameter=str(cap["parameter"]),
                               load="" if peak else str(cap["load"]),
                               slo="" if peak else str(cap["slo"]),
                               scale=_positive(cap.get("scale", 1), "tuning capacity scale"),
                               unit=str(cap.get("unit") or ""),
                               peak=peak, lookback=lookback if peak else "")
    if sc.min_replicas > sc.max_replicas:
        raise TemplateError(f"{name}: minReplicaCount {sc.min_replicas} > maxReplicaCount "
                            f"{sc.max_replicas}")
    return sc

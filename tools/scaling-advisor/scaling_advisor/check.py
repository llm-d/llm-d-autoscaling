"""`scaling-advisor check`: is a stack compatible with a scaling template?

A static check, with no replay: it reads the cluster and Prometheus as they are now.

  template    it loads, and every placeholder gets a value
  stack       the InferencePool, its EPP Service, one Deployment per role, GPUs per pod
  prometheus  reachable
  signals     each trigger's query returns the one series KEDA needs; for each metric it
              uses, whether the metric exists and carries the labels the query selects
  history     kube_deployment_spec_replicas, which the replay reads scale events from
  keda        the ScaledObjects on the cluster that target the role Deployments, against
              the template, and whether KEDA reports them Ready and out of fallback

Each result passes, warns or fails, with a fix. A failure means the advisor, or KEDA with
this template, cannot work on the stack as it is.
"""
from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import discover, eppconfig, formula, prom, template
from .kube import Kube, KubectlError

OK, WARN, FAIL = "ok", "warn", "fail"

# What a missing metric usually means, by name.
HINTS = [
    ("llm_d_epp_flow_control_", "The EPP needs Flow Control enabled."),
    ("llm_d_epp_inflight_", "The EPP needs the inflight-load-producer plugin."),
    ("llm_d_epp_prefix_", "The EPP needs a prefix producer plugin (llm-d-router v1.0.0 or "
                          "later)."),
    ("llm_d_epp_", "Prometheus does not scrape the EPP's metrics: check its ServiceMonitor."),
    ("vllm:", "Prometheus does not scrape the model servers: check their PodMonitor."),
    ("kube_deployment_", "kube-state-metrics is not installed, or Prometheus does not "
                         "scrape it."),
]


@dataclass
class Result:
    area: str
    status: str
    text: str
    fix: str = ""


@dataclass
class Report:
    results: List[Result] = field(default_factory=list)

    def add(self, area: str, status: str, text: str, fix: str = "") -> None:
        self.results.append(Result(area, status, text, fix))

    @property
    def failed(self) -> bool:
        return any(r.status == FAIL for r in self.results)

    @property
    def warned(self) -> bool:
        return any(r.status == WARN for r in self.results)


def selectors(query: str) -> List[Tuple[str, str]]:
    """Each `metric{matchers}` in a PromQL query, as (metric, matchers). Quoted values may
    hold braces, as a pod regex's `{5}` does."""
    out = []
    for m in re.finditer(r"([a-zA-Z_:][a-zA-Z0-9_:]*)\s*\{", query):
        i, quote = m.end(), None
        while i < len(query):
            c = query[i]
            if quote:
                if c == "\\":
                    i += 1
                elif c == quote:
                    quote = None
            elif c in "\"'`":
                quote = c
            elif c == "}":
                break
            i += 1
        out.append((m.group(1), query[m.end():i]))
    return list(dict.fromkeys(out))


def same_formula(a: str, b: str) -> bool:
    """Whether two scalingModifiers formulas compute the same thing: written alike, or
    within 0.1 percent of each other on the same inputs (`0.7 * 53628` against its rounded
    `37540`, for example)."""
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


def _hint(metric: str) -> str:
    return next((h for p, h in HINTS if metric.startswith(p)), "")


def _count(p: prom.Prom, expr: str) -> Optional[int]:
    v = p.scalar(f"count({expr})")
    return int(v) if v is not None else 0


Verdicts = Dict[Tuple[str, str], bool]     # (metric, matchers): the EPP config emits it


def _metrics(rep: Report, area: str, p: prom.Prom, query: str, namespace: str,
             severity: str, verdicts: Verdicts) -> None:
    """For each metric the query selects: does it exist, and with the query's labels?
    For an EPP metric, the EPP's configuration says whether no series is expected."""
    for metric, matchers in selectors(query):
        emitted = verdicts.get((metric, matchers))
        if emitted is False:
            continue                    # the epp section says why it cannot exist
        try:
            with_labels = _count(p, f"{metric}{{{matchers}}}")
            if with_labels:
                continue
            anywhere = _count(p, f'{metric}{{namespace="{namespace}"}}')
        except prom.PromError as e:
            rep.add(area, WARN, f"Cannot look up {metric}: {str(e).splitlines()[0][:120]}.")
            continue
        if emitted and not anywhere:
            if "pool_saturation" in metric:
                rep.add(area, severity, f"No series of {metric} in {namespace}, though the EPP "
                                        f"enables Flow Control and writes it even at idle.",
                        _hint("llm_d_epp_"))
            else:
                rep.add(area, OK, f"No series of {metric} yet: the EPP's configuration emits "
                                  f"it, and the EPP writes it on the first request"
                                  + (", then drops it after 5 idle minutes"
                                     if "flow_control" in metric else "") + ".")
            continue
        if anywhere:
            rep.add(area, severity, f"{metric} exists in {namespace}, but no series carries "
                                    f"the labels the template selects: {matchers}.",
                    "Check the discovered values with `scaling-advisor discover`, and "
                    "correct them with --set.")
        else:
            rep.add(area, severity, f"No series of {metric} in {namespace}.", _hint(metric))


def _signal(rep: Report, area: str, p: prom.Prom, tr: template.Trigger, namespace: str,
            keda: bool, verdicts: Verdicts) -> None:
    try:
        rows = p.query(tr.query)
    except prom.PromError as e:
        rep.add(area, FAIL if keda else WARN,
                f"{tr.name}: the query fails: {str(e).splitlines()[0][:160]}.",
                "Fix the query in the template, or the values it is filled with.")
        return
    if len(rows) > 1:
        rep.add(area, FAIL if keda else WARN,
                f"{tr.name}: the query returns {len(rows)} series; "
                f"{'KEDA needs exactly one' if keda else 'the advisor needs one'}.",
                "Aggregate it, for example with sum(), so it returns a single series.")
        return
    if rows:
        v = rows[0].get("value", [0, "nan"])[1]
        try:
            neg = float(v) < 0
        except ValueError:
            neg = False
        if neg:
            # Every template signal is a count, a rate or a share: below zero, the series
            # is wrong, for example an EPP gauge that kept a removed endpoint's decrements.
            rep.add(area, FAIL if keda else WARN,
                    f"{tr.name}: {tr.says} reads {v}, below zero: the metric is inconsistent, "
                    f"and {'KEDA would never scale on it' if keda else 'predictions read it wrong'}.",
                    "Find which series are negative, for example with the query without its "
                    "sum(); restarting the EPP resets its gauges.")
            return
        rep.add(area, OK, f"{tr.name}: {tr.says} reads {v}.")
        return
    off = [m for m, sel in selectors(tr.query) if verdicts.get((m, sel)) is False]
    if off:
        rep.add(area, FAIL if keda else WARN,
                f"{tr.name}: the query returns no series, and cannot: the EPP does not emit "
                f"{', '.join(dict.fromkeys(off))} (see epp).")
        _metrics(rep, area, p, tr.query, namespace, WARN, verdicts)
        return
    if keda and not tr.ignore_null:
        rep.add(area, FAIL, f"{tr.name}: the query returns no series. With ignoreNullValues "
                            f"false, KEDA counts that as an error and falls back.",
                "Make sure the metric exists (see below), or add `or vector(0)` if no "
                "series means no load.")
    else:
        rep.add(area, WARN, f"{tr.name}: the query returns no series, so "
                            f"{'KEDA' if keda else 'the advisor'} reads zero. That is "
                            f"expected only while there is no load.")
    _metrics(rep, area, p, tr.query, namespace, FAIL if keda and not tr.ignore_null else WARN,
             verdicts)


def _epp(rep: Report, kube: Kube, st: discover.Stack, service: str,
         scalers: List[template.Scaler]) -> Verdicts:
    """Does the EPP's configuration emit each EPP metric the template's signals use?"""
    verdicts: Verdicts = {}
    if not service:
        rep.add("epp", WARN, "The InferencePool names no EPP, so its configuration cannot "
                             "be read.")
        return verdicts
    cfg = eppconfig.read(kube, st.namespace, service)
    if cfg.error:
        rep.add("epp", WARN, f"Cannot read the EPP's configuration: {cfg.error}.",
                "The signal checks below fall back to what Prometheus has now.")
        return verdicts
    infl = cfg.producers("inflight-load-producer")
    pref = cfg.producers("prefix")
    rep.add("epp", OK, f"Deployment {cfg.deployment} runs {cfg.image or 'an unknown image'}, "
                       f"configured by {cfg.source}. Flow Control is "
                       f"{'on' if cfg.flow_control else 'off'}; in-flight producer: "
                       f"{', '.join(sorted(infl)) or 'none'}; prefix cache producer: "
                       f"{', '.join(sorted(pref)) or 'none'}.")
    seen = set()
    for sc in scalers:
        for tr in sc.triggers + sc.observed:
            keda = tr not in sc.observed
            for metric, matchers in selectors(tr.query):
                if not metric.startswith("llm_d_epp_"):
                    continue
                req = eppconfig.requirement(cfg, metric, matchers)
                if req is None:
                    continue
                emitted, why, fix = req
                verdicts[(metric, matchers)] = emitted
                key = (sc.name, tr.name, metric)
                if key in seen:
                    continue
                seen.add(key)
                if emitted:
                    rep.add("epp", OK, f"{sc.name} {tr.name}: {metric}: {why}.")
                else:
                    rep.add("epp", FAIL if keda else WARN, f"{sc.name} {tr.name}: {metric} "
                                                         f"{why}.", fix)
                if emitted and metric.startswith("llm_d_epp_inflight_") and cfg.version \
                        and cfg.version <= (1, 0, 0) and ("inflight", sc.name) not in seen:
                    seen.add(("inflight", sc.name))
                    rep.add("epp", WARN, f"{sc.name}: on {cfg.image}, the in-flight series of a "
                                         f"removed endpoint can come back below zero and stay "
                                         f"there, so their sum undercounts.",
                            "Use an EPP built after v1.0.0 (llm-d-router#2577 prunes them), or "
                            "restart the EPP after scaling down.")
    return verdicts


def _scaledobjects(rep: Report, kube: Kube, st: discover.Stack,
                   scalers: List[template.Scaler]) -> None:
    try:
        items = kube.json(["get", "scaledobjects.keda.sh", "-n", st.namespace],
                          timeout=30).get("items", [])
    except KubectlError as e:
        if e.not_found:
            rep.add("keda", WARN, "KEDA is not installed: the cluster has no ScaledObject "
                                  "resource.", "Install KEDA to scale with the template.")
        else:
            rep.add("keda", WARN, f"Cannot list ScaledObjects: {e.stderr or e}.")
        return
    for sc in scalers:
        dep = st.roles[sc.role].deployment
        mine = [o for o in items
                if (o.get("spec", {}).get("scaleTargetRef") or {}).get("name") == dep]
        if not mine:
            rep.add("keda", WARN, f"{sc.name}: no ScaledObject scales {dep}, so nothing acts on "
                                  f"the recommendations.",
                    "That is fine to evaluate a template before deploying it.")
            continue
        if len(mine) > 1:
            rep.add("keda", FAIL, f"{sc.name}: {len(mine)} ScaledObjects scale {dep}; they "
                                  f"fight over its replicas.", "Keep one.")
        for o in mine:
            name = o["metadata"]["name"]
            spec = o.get("spec", {})
            diffs = []
            for field_, mine_v, want in (("minReplicaCount", spec.get("minReplicaCount", 0),
                                          sc.min_replicas),
                                         ("maxReplicaCount", spec.get("maxReplicaCount", 100),
                                          sc.max_replicas)):
                if int(mine_v) != want:
                    diffs.append(f"{field_} {mine_v} (the template says {want})")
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
                        diffs.append(f"{t.name} threshold {md.get('threshold')} (the template "
                                     f"says {t.threshold:g})")
                    mt = trig[t.name].get("metricType") or "AverageValue"
                    if mt != t.metric_type:
                        diffs.append(f"{t.name} metricType {mt} (the template says "
                                     f"{t.metric_type})")
            sm = ((spec.get("advanced") or {}).get("scalingModifiers") or {})
            have_f = " ".join(str(sm.get("formula") or "").split())
            if not same_formula(have_f, sc.formula or ""):
                diffs.append(f"its formula is {have_f or 'none'} (the template's is "
                             f"{sc.formula or 'none'})")
            if diffs:
                rep.add("keda", WARN, f"{sc.name}: ScaledObject {name} differs from the "
                                      f"template: {'; '.join(diffs)}.",
                        "The advisor replays the template, not the ScaledObject: its "
                        "recommendations differ from what KEDA does.")
            else:
                rep.add("keda", OK, f"{sc.name}: ScaledObject {name} matches the template's "
                                    f"bounds and triggers.")
            cond = {c.get("type"): c for c in (o.get("status", {}).get("conditions") or [])}
            if (cond.get("Ready") or {}).get("status") == "False":
                rep.add("keda", FAIL, f"{sc.name}: KEDA reports {name} not Ready: "
                                      f"{(cond['Ready'].get('message') or '').strip()}.")
            if (cond.get("Fallback") or {}).get("status") == "True":
                rep.add("keda", FAIL, f"{sc.name}: {name} is in fallback: KEDA cannot read at "
                                      f"least one trigger, so it does not follow the load.",
                        "Check KEDA's access to Prometheus, for example the token in its "
                        "TriggerAuthentication's Secret.")


def check(kube: Kube, prom_: Optional[prom.Prom], tpl_ref: str, namespace: Optional[str],
          pool: Optional[str], given: Dict[str, str]) -> Report:
    rep = Report()
    try:
        tpl = template.load(tpl_ref)
    except template.TemplateError as e:
        rep.add("template", FAIL, str(e))
        return rep
    rep.add("template", OK, f"Template {tpl.name} loads: roles {', '.join(tpl.roles())}.")

    try:
        found = discover.pick_pool(kube, namespace, pool)
    except discover.DiscoveryError as e:
        rep.add("stack", FAIL, str(e))
        return rep
    rep.add("stack", OK, f"InferencePool {found['namespace']}/{found['name']}, EPP "
                         f"{found['epp'] or 'not named'}.")
    if found["epp"]:
        try:
            kube.json(["get", "service", found["epp"], "-n", found["namespace"]], timeout=30)
        except KubectlError as e:
            rep.add("stack", FAIL if e.not_found else WARN,
                    f"The EPP Service {found['epp']} {'does not exist' if e.not_found else 'cannot be read'}.",
                    "Check the InferencePool's endpointPickerRef.")
    try:
        st = discover.stack(kube, prom_, found, tpl.roles(), given)
    except discover.DiscoveryError as e:
        rep.add("stack", FAIL, str(e))
        return rep
    others = sorted(set(discover.pool_roles(kube, found)) - set(tpl.roles()))
    if others:
        rep.add("stack", WARN, f"The pool also has {', '.join(others)} Deployments, which the "
                               f"template does not scale.",
                "Check that the template is meant for this topology.")
    for r in st.roles.values():
        rep.add("stack", OK, f"{r.name}: Deployment {r.deployment}, {r.replicas} replicas, "
                             f"{r.ready} ready.")
        if not r.gpus:
            rep.add("stack", WARN, f"{r.name}: the pods request no */gpu resource, so GPU "
                                   f"counts read zero.")
    for n in st.notes:
        rep.add("stack", WARN, n[:1].upper() + n[1:] + ".")

    values = {**st.values(), **given}
    try:
        unknown = sorted(set(given) - set(tpl.placeholders()))
        if unknown:
            raise template.TemplateError(f"--set {', '.join(unknown)}: the template does not "
                                         f"use {'it' if len(unknown) == 1 else 'them'}")
        scalers = template.instantiate(tpl, values)
        slos = template.slos(tpl, values)
    except template.TemplateError as e:
        rep.add("template", FAIL, str(e))
        return rep
    rep.add("template", OK, "Every placeholder has a value.")

    verdicts = _epp(rep, kube, st, found["epp"], scalers)

    if prom_ is None:
        rep.add("prometheus", FAIL, "No Prometheus to read.",
                "Pass --prom URL, or pick one with `scaling-advisor prom select`.")
        return rep
    ok, msg = prom.probe(prom_)
    rep.add("prometheus", OK if ok else FAIL, f"{prom_.ep.describe()}: {msg}.")
    if not ok:
        return rep

    for sc in scalers:
        area = f"signals: {sc.name}"
        for tr in sc.triggers:
            _signal(rep, area, prom_, tr, st.namespace, keda=True, verdicts=verdicts)
        for ob in sc.observed:
            _signal(rep, area, prom_, ob, st.namespace, keda=False, verdicts=verdicts)
    for m in (slos.metrics if slos else []):
        expr = f"{m.histogram}_bucket{{{m.selector}}}"
        try:
            n = _count(prom_, expr)
        except prom.PromError as e:
            rep.add("slos", WARN, f"{m.name}: cannot read {m.histogram}: {e}.")
            continue
        if n:
            rep.add("slos", OK, f"{m.name}: {m.histogram} has {n} bucket series.")
        else:
            rep.add("slos", WARN, f"{m.name}: no {m.histogram} buckets for {m.role}, so its "
                                  f"attainment has no data.", _hint(m.histogram))

    for sc in scalers:
        r = st.roles[sc.role]
        q = (f'kube_deployment_spec_replicas{{namespace="{st.namespace}",'
             f'deployment="{r.deployment}"}}')
        try:
            n = _count(prom_, q)
        except prom.PromError:
            n = 0
        if n:
            rep.add("history", OK, f"{sc.name}: Prometheus has {r.deployment}'s replica "
                                   f"history.")
        else:
            rep.add("history", WARN, f"{sc.name}: no kube_deployment_spec_replicas for "
                                     f"{r.deployment}, so the replay assumes today's size "
                                     f"over the whole window.", _hint("kube_deployment_"))

    _scaledobjects(rep, kube, st, scalers)
    return rep

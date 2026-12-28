"""`scaling-advisor check`: is a model compatible with a scaling template?

A static check, with no replay: it reads the cluster and Prometheus as they are now.

  template    it loads, and every placeholder gets a value
  model       the model's workloads (one per role), its InferencePools and their EPP
              Services, GPUs per pod
  coordinator the llm-d-router Coordinator in front of the model, if any: its pipeline has
              a step for each role, and which signals count its phases as requests
  prometheus  reachable
  signals     each trigger's query returns the one series KEDA needs; for each metric it
              uses, whether the metric exists and carries the labels the query selects
  history     kube_deployment_spec_replicas, which the replay reads scale events from
  keda        the ScaledObjects on the cluster that target the role Deployments, against
              the template (without the --set overrides, which are the user's own)
  keda status whether KEDA reports them Ready and out of fallback

Each result passes, warns or fails, with a fix. A failure means the advisor, or KEDA with
this template, cannot work on the model as it is. A failure in keda status is not the
template's: KEDA itself is not working, for example it cannot reach Prometheus.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import collect, deployed, discover, eppconfig, prom, slo, template
from .deployed import same_formula  # noqa: F401  (part of check's API)
from .kube import Kube, KubectlError

OK, WARN, FAIL = "ok", "warn", "fail"

# What a missing metric usually means, by name.
HINTS = [
    ("llm_d_epp_request_cached_tokens", "vLLM needs --enable-prompt-tokens-details for the EPP "
                                        "to record cached tokens (and usage in every response)."),
    ("llm_d_epp_request_input_tokens", "The EPP records tokens only from responses that carry "
                                       "usage: set requestHandler.requestStreamUsage: true."),
    ("llm_d_epp_request_output_tokens", "The EPP records tokens only from responses that carry "
                                        "usage: set requestHandler.requestStreamUsage: true."),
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
    runtime: bool = False       # about KEDA's state, not the template's fit to the model


@dataclass
class Report:
    results: List[Result] = field(default_factory=list)
    flow_control: Optional[bool] = None   # from the EPP's configuration; None when unread

    def add(self, area: str, status: str, text: str, fix: str = "",
            runtime: bool = False) -> None:
        self.results.append(Result(area, status, text, fix, runtime))

    @property
    def failed(self) -> bool:
        """The template is not compatible with the model."""
        return any(r.status == FAIL and not r.runtime for r in self.results)

    @property
    def broken(self) -> bool:
        """KEDA is not working on the model, whatever the template."""
        return any(r.status == FAIL and r.runtime for r in self.results)

    @property
    def warned(self) -> bool:
        return any(r.status == WARN for r in self.results)

    @property
    def verdict(self) -> str:
        return ("not compatible" if self.failed else
                "compatible, but KEDA is not working" if self.broken else
                "compatible, with warnings" if self.warned else "compatible")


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
            if eppconfig.reads_usage(metric):
                inputs = _count(p, f'llm_d_epp_request_input_tokens_count{{namespace="{namespace}"}}')
                if metric.startswith("llm_d_epp_request_cached_tokens") and inputs:
                    rep.add(area, WARN,
                            f"No series of {metric} in {namespace}, though the EPP records "
                            f"input tokens: no response's usage carries prompt_tokens_details, "
                            f"so the query counts every prompt token as computed.",
                            _hint(metric))
                else:
                    rep.add(area, OK, f"No series of {metric} yet: the EPP records it when a "
                                      f"response ends, if its usage has the count.")
            elif "pool_saturation" in metric:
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
            keda: bool, verdicts: Verdicts, role: str = "", replicas: Optional[int] = None) -> None:
    """`replicas` is the role's: at 0 no pod exports vLLM series, so a query that reads
    them cannot be checked, which is not a failure of the template."""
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
    if tr.hold and not off:
        rep.add(area, OK, f"{tr.name}: the query returns no series, as it does while the pool "
                          f"is not stressed (or the hold is turned off): KEDA reads 0, and "
                          f"the other triggers decide.")
        _metrics(rep, area, p, tr.query, namespace, WARN, verdicts)
        return
    if off:
        rep.add(area, FAIL if keda else WARN,
                f"{tr.name}: the query returns no series, and cannot: the EPP does not emit "
                f"{', '.join(dict.fromkeys(off))} (see epp).")
        _metrics(rep, area, p, tr.query, namespace, WARN, verdicts)
        return
    podless = sorted({m for m, _ in selectors(tr.query) if m.startswith("vllm:")})
    if replicas == 0 and podless:
        rep.add(area, WARN, f"{tr.name}: the query returns no series, and cannot be checked: "
                            f"{role} has 0 replicas, so no pod exports {', '.join(podless)}.",
                "Check again once a pod runs.")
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


def _epp(rep: Report, kube: Kube, st: discover.Model,
         scalers: List[template.Scaler]) -> Verdicts:
    """Does the configuration of each EPP a scaler reads emit each EPP metric its signals
    use? A scaler reads the EPPs that place its role's requests."""
    verdicts: Verdicts = {}
    if not st.epps:
        rep.add("epp", WARN, "No EPP fronts the model, so no configuration can be read.")
        return verdicts
    by_service: Dict[str, List[template.Scaler]] = {}
    for sc in scalers:
        for e in st.role_epps(sc.role):
            by_service.setdefault(e.service, []).append(sc)
    for svc, scs in by_service.items():
        _epp_config(rep, kube, st, svc, scs, verdicts)
    return verdicts


def _epp_config(rep: Report, kube: Kube, st: discover.Model, service: str,
                scalers: List[template.Scaler], verdicts: Verdicts) -> None:
    cfg = eppconfig.read(kube, st.namespace, service)
    if cfg.error:
        rep.add("epp", WARN, f"Cannot read the EPP's configuration: {cfg.error}.",
                "The signal checks below fall back to what Prometheus has now.")
        return
    rep.flow_control = bool(rep.flow_control) or cfg.flow_control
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
                if emitted and eppconfig.reads_usage(metric) and ("usage", sc.name) not in seen:
                    seen.add(("usage", sc.name))
                    on, why, fix = eppconfig.usage_note(cfg)
                    rep.add("epp", OK if on else WARN, f"{sc.name}: {why}.", fix)
                if emitted and metric.startswith("llm_d_epp_inflight_") and cfg.version \
                        and cfg.version <= (1, 0, 0) and ("inflight", sc.name) not in seen:
                    seen.add(("inflight", sc.name))
                    rep.add("epp", WARN, f"{sc.name}: on {cfg.image}, the in-flight series of a "
                                         f"removed endpoint can come back below zero and stay "
                                         f"there, so their sum undercounts.",
                            "Use an EPP of v1.1.0 or later (llm-d-router#3439 keeps them pruned), "
                            "or restart the EPP after scaling down.")


# EPP metrics that count each request the EPP schedules: behind a Coordinator, each phase.
PER_PHASE = ("llm_d_epp_request_total", "llm_d_epp_request_running",
             "llm_d_epp_request_error_total")


def _jobs(matchers: str) -> List[str]:
    """The jobs a selector's job matcher names: job="x", or job=~"a|b" of literal names."""
    m = re.search(r'(?<![\w])job(=~|=)"((?:[^"\\]|\\.)*)"', matchers)
    if not m:
        return []
    v = m.group(2).replace("\\\\", "\\")
    if m.group(1) == "=":
        return [v]
    return [re.sub(r"\\(.)", r"\1", x) for x in re.split(r"(?<!\\)\|", v)]


def _coordinator(rep: Report, st: discover.Model, scalers: List[template.Scaler]) -> None:
    """Does the Coordinator's pipeline send work to each role the template scales, and which
    signals count its phases as requests?"""
    c = st.coordinator
    if c is None:
        return
    if c.error:
        rep.add("coordinator", WARN, f"Deployment {c.deployment} fronts the model, and its "
                                     f"configuration cannot be read: {c.error}.",
                "The checks of its pipeline are skipped.")
        return
    rep.add("coordinator", OK, f"Deployment {c.deployment} runs {c.image or 'an unknown image'}, "
                               f"{c.ready} of {c.replicas} ready, configured by {c.source}: "
                               f"{c.pipeline()}.")
    for role in dict.fromkeys(sc.role for sc in scalers):
        if role not in c.roles():
            rep.add("coordinator", WARN, f"{role}: the pipeline has no {role} step, so the "
                                         f"Coordinator sends {role} no work.",
                    "Check that the template is meant for this pipeline.")
    if c.calls() < 2:
        return
    # The EPPs dedicated to one role, behind a pool per role: their jobs, exactly matched.
    dedicated: Dict[str, set] = {}
    for e in st.epps:
        if e.role:
            dedicated.setdefault(e.role, set()).add(e.job)
    role_of = {frozenset(jobs): r for r, jobs in dedicated.items()
               if list(dedicated.values()).count(jobs) == 1}
    seen = set()
    for sc in scalers:
        for tr in sc.triggers + sc.observed:
            for metric, matchers in selectors(tr.query):
                if metric not in PER_PHASE or (sc.name, tr.name) in seen:
                    continue
                role = role_of.get(frozenset(_jobs(matchers)))
                if role and c.once(role):
                    continue                # one phase per request: it counts requests
                seen.add((sc.name, tr.name))
                where = (f"the {role} EPP, which the pipeline does not call exactly once per "
                         f"request" if role else
                         f"the EPP, up to {c.calls()} times per client request")
                rep.add("coordinator", WARN,
                        f"{sc.name} {tr.name}: {metric} counts each phase the Coordinator "
                        f"sends through {where}, so it does not read client requests.",
                        "Read the EPP of a role whose step runs once per request "
                        "(${<role>.epp.selector}), behind one EPP per role. "
                        "llm_d_coordinator_request_total is no substitute: the Coordinator "
                        "counts a request when it finishes, so its rate lags arrivals.")


def _scaledobjects(rep: Report, kube: Kube, st: discover.Model,
                   scalers: List[template.Scaler],
                   base: Optional[List[template.Scaler]] = None) -> None:
    """The deployed ScaledObjects against the template. `base` is the template without the
    --set overrides: a value the user overrides is meant to differ from the deployed one."""
    base_of = {b.name: b for b in base or []}
    try:
        items = deployed.scaledobjects(kube, st.namespace)
    except KubectlError as e:
        if e.not_found:
            rep.add("keda", WARN, "KEDA is not installed: the cluster has no ScaledObject "
                                  "resource.", "Install KEDA to scale with the template.")
        else:
            rep.add("keda", WARN, f"Cannot list ScaledObjects: {e.stderr or e}.")
        return
    for sc in scalers:
        dep = st.roles[sc.role].deployment
        mine = deployed.targeting(items, st.roles[sc.role].scale_targets())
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
            diffs = deployed.compare(base_of.get(sc.name, sc), o)
            if diffs:
                rep.add("keda", WARN, f"{sc.name}: ScaledObject {name} differs from the "
                                      f"template: {'; '.join(diffs)}.",
                        "The dashboard replays both and shows what each would set; the "
                        "recommendations follow the template.")
            elif sc.name in base_of and deployed.compare(sc, o):
                rep.add("keda", OK, f"{sc.name}: ScaledObject {name} matches the template; "
                                    f"the overrides change "
                                    f"{'; '.join(deployed.compare(sc, o))}.")
            else:
                rep.add("keda", OK, f"{sc.name}: ScaledObject {name} matches the template's "
                                    f"bounds and triggers.")
            cond = {c.get("type"): c for c in (o.get("status", {}).get("conditions") or [])}
            if (cond.get("Ready") or {}).get("status") == "False":
                rep.add("keda status", FAIL, f"{sc.name}: KEDA reports {name} not Ready: "
                                             f"{(cond['Ready'].get('message') or '').strip()}.",
                        runtime=True)
            if (cond.get("Fallback") or {}).get("status") == "True":
                rep.add("keda status", FAIL, f"{sc.name}: {name} is in fallback: KEDA cannot "
                                             f"read at least one trigger, so it does not "
                                             f"follow the load.",
                        "Check KEDA's access to Prometheus, for example the token in its "
                        "TriggerAuthentication's Secret.", runtime=True)
            how = deployed.paused(o)
            if how:
                rep.add("keda status", WARN, f"{sc.name}: {name} is {how}: KEDA does not act on "
                                             f"the recommendations.",
                        "Remove the annotation to let KEDA scale the role.")


def check(kube: Kube, prom_: Optional[prom.Prom], tpl_ref: str, namespace: Optional[str],
          name: Optional[str], given: Dict[str, str], use_deployed: bool = True,
          pool: Optional[str] = None) -> Report:
    """Check model `name` (or the one behind pool `pool`) against the template."""
    rep = Report()
    try:
        tpl = template.load(tpl_ref)
    except template.TemplateError as e:
        rep.add("template", FAIL, str(e))
        return rep
    rep.add("template", OK, f"Template {tpl.name} loads: roles {', '.join(tpl.roles())}.")

    try:
        found = discover.pick_model(kube, namespace, name, pool)
    except discover.DiscoveryError as e:
        rep.add("model", FAIL, str(e))
        return rep
    where = f"{found['name']} in {found['namespace']}"
    pools = ", ".join(f"{p['name']} ({(p['role'] + ', ') if p['role'] else ''}EPP "
                      f"{p['epp'] or 'not named'})" for p in found["pools"])
    rep.add("model", OK, f"Model {where}: {found['workloads']}"
                         + (f", behind InferencePools {pools}" if pools else "")
                         + (f", and Coordinators {', '.join(found['coordinators'])}"
                            if found["coordinators"] else "") + ".")
    if not found["pools"]:
        rep.add("model", WARN, f"No InferencePool or EPP picks the pods of {where}, so its "
                               f"EPP signals read nothing.",
                "Check the InferencePools' selectors, or that the EPPs run.")
    for p in found["pools"]:
        if not p["epp"]:
            continue
        try:
            kube.json(["get", "service", p["epp"], "-n", found["namespace"]], timeout=30)
        except KubectlError as e:
            from_epp = bool(p.get("epp_deployment"))
            rep.add("model", FAIL if e.not_found and not from_epp else WARN,
                    f"The EPP Service {p['epp']} of pool {p['name']} "
                    f"{'does not exist' if e.not_found else 'cannot be read'}.",
                    "No Service selects the EPP pods, or Services cannot be listed. The "
                    "EPP's job then defaults to its Deployment name." if from_epp
                    else "Check the InferencePool's endpointPickerRef.")
    try:
        st = discover.model(kube, prom_, found, tpl.roles(), given)
    except discover.DiscoveryError as e:
        rep.add("model", FAIL, str(e))
        return rep
    others = sorted(set(discover.scalable_roles(found["roles"])) - set(tpl.roles()))
    if others:
        rep.add("model", WARN, f"The model also has {', '.join(others)} workloads, which the "
                               f"template does not scale.",
                "Check that the template is meant for this topology.")
    for r in st.roles.values():
        rep.add("model", OK, f"{r.name}: {r.workload()}, {r.counted(r.replicas)}, "
                             f"{r.ready} ready.")
        if not r.gpus:
            rep.add("model", WARN, f"{r.name}: the pods request no */gpu resource, so GPU "
                                   f"counts read zero.")
    for n in st.notes:
        rep.add("model", WARN, n[:1].upper() + n[1:] + ".")

    # The deployed ScaledObjects set the template's parameters where a field is one.
    items: Optional[List[dict]] = None
    dv: Dict[str, str] = {}
    if use_deployed:
        try:
            items = deployed.scaledobjects(kube, st.namespace)
        except KubectlError:
            items = None
        if items is not None:
            dv, conflicts = deployed.parameter_values(
                tpl, items, {r.name: r.scale_targets() for r in st.roles.values()})
            for c in conflicts:
                rep.add("template", WARN, c[:1].upper() + c[1:] + ".")
            changed = [f"{k} {v} (default {tpl.parameters[k]})" for k, v in sorted(dv.items())
                       if k in tpl.parameters and tpl.parameters[k] != v and k not in given]
            if dv:
                rep.add("template", OK, f"{len(dv)} parameters take the deployed ScaledObjects' "
                                        f"values" + (f"; these differ from the template's "
                                                     f"defaults: {', '.join(changed)}"
                                                     if changed else ", all the template's "
                                                                     "defaults") + ".")
    values = {**st.values(), **dv, **given}
    try:
        unknown = sorted(set(given) - set(tpl.placeholders()) - set(discover.CHOICES))
        if unknown:
            raise template.TemplateError(f"--set {', '.join(unknown)}: the template does not "
                                         f"use {'it' if len(unknown) == 1 else 'them'}")
        scalers = template.instantiate(tpl, values)
        slos = template.slos(tpl, values)
    except template.TemplateError as e:
        rep.add("template", FAIL, str(e))
        return rep
    rep.add("template", OK, "Every placeholder has a value.")
    for sc in scalers:
        if sc.capacity and sc.capacity.peak and not slo.peak_metric(slos):
            rep.add("slos", WARN, f"{sc.name}: peak gate needs a prefill queue-time histogram "
                                  "with a non-empty selector. The knee gate cannot run.")
    base = None
    if given:
        try:
            base = template.instantiate(tpl, {**st.values(), **dv})
        except template.TemplateError:
            pass                        # a placeholder only --set fills: compare with it

    verdicts = _epp(rep, kube, st, scalers)
    _coordinator(rep, st, scalers)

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
        r = st.roles.get(sc.role)
        n = r.replicas if r is not None else None
        for tr in sc.triggers:
            _signal(rep, area, prom_, tr, st.namespace, keda=True, verdicts=verdicts,
                    role=sc.role, replicas=n)
        for ob in sc.observed:
            _signal(rep, area, prom_, ob, st.namespace, keda=False, verdicts=verdicts,
                    role=sc.role, replicas=n)
    for m in (slos.metrics if slos else []):
        expr = f"{m.histogram}_bucket{{{m.selector}}}"
        try:
            n = _count(prom_, expr)
        except prom.PromError as e:
            rep.add("slos", WARN, f"{m.name}: cannot read {m.histogram}: {e}.")
            continue
        what = "distribution" if m.kind == "distribution" else "attainment"
        if n:
            rep.add("slos", OK, f"{m.name}: {m.histogram} has {n} bucket series.")
        elif m.optional:
            why = ("That is expected until a request goes through the EPP's Flow Control "
                   "queue." if rep.flow_control else "That is expected while the feature is off.")
            rep.add("slos", OK, f"{m.name}: no {m.histogram} buckets, so the dashboard leaves "
                                f"its {what} out. {why}")
        else:
            r = st.roles.get(m.role)
            hint = (f"{m.role} has 0 replicas, so no pod exports it."
                    if r is not None and r.replicas == 0 and m.histogram.startswith("vllm:")
                    else _hint(m.histogram))
            rep.add("slos", WARN, f"{m.name}: no {m.histogram} buckets"
                                  + (f" for {m.role}" if m.role else "")
                                  + f", so its {what} has no data.", hint)

    for sc in scalers:
        r = st.roles[sc.role]
        rq = collect.replica_queries(st.namespace, r.deployment, r.runs_as)
        try:
            n = _count(prom_, rq["requested"][len("max("):-1])
        except prom.PromError:
            n = 0
        if n:
            rep.add("history", OK, f"{sc.name}: Prometheus has {r.deployment}'s replica "
                                   f"history.")
        else:
            rep.add("history", WARN, f"{sc.name}: no {rq['metric']} for "
                                     f"{r.deployment}, so the replay assumes today's size "
                                     f"over the whole window.", _hint("kube_deployment_"))

    _scaledobjects(rep, kube, st, scalers, base)
    return rep

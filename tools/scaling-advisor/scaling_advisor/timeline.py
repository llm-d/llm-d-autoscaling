"""The dashboard's view of a model over a time range: signals, replicas, recommendations,
SLO attainment and predictions, on one display grid.

Each recommendation on the grid is the decision KEDA and the HPA would make at that point,
from the history before it and the workload's size then.
"""
from __future__ import annotations

import dataclasses
import math
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional

from . import (calibrate, check, collect, coordinator, deployed, describe, diagnose, engine,
               eppconfig, explain, flowrate, predict, slo, template, tune)
from .engine import HPA_SYNC
from .prom import PromError

MAX_SPAN = 24 * 3600
MAX_DISPLAY = 720


class RangeError(ValueError):
    pass


def _num(v) -> Optional[float]:
    return v if isinstance(v, float) and math.isfinite(v) else None


def gpus(per_replica: int, current: Optional[int], recommended: Optional[int]) -> Optional[dict]:
    """A role's GPUs now and at the recommended size, and the change: negative when the
    recommendation frees GPUs. None when its pods request no GPUs or a size is unknown."""
    if not per_replica or current is None or recommended is None:
        return None
    return {"perReplica": per_replica, "current": current * per_replica,
            "recommended": recommended * per_replica,
            "change": (recommended - current) * per_replica}


def gpu_total(roles: List[Optional[dict]]) -> Optional[dict]:
    """The model's GPUs over all its roles, from each role's `gpus`. None when a role has
    none, since a total without it would read as the whole model."""
    if not roles or any(r is None for r in roles):
        return None
    return {k: sum(r[k] for r in roles) for k in ("current", "recommended", "change")}


def _deployed(setup, sc, obj, st, times, start_t, end_t, live, notes) -> Optional[dict]:
    """The role's deployed ScaledObject against the template: whether it matches, where it
    differs, and when it does, its own replay on the same grid. None when none is deployed."""
    if obj is None:
        return {"name": None, "matches": None, "diffs": []}
    diffs = deployed.compare(sc, obj)
    out = {"name": obj["metadata"]["name"], "matches": not diffs, "diffs": diffs}
    if not diffs:
        return out
    try:
        dsc = deployed.to_scaler(obj, sc)
    except template.TemplateError as e:
        out["error"] = f"The advisor cannot replay it: {e}."
        return out
    h = collect.history(setup.prom, dsc, st.roles[sc.role], st.namespace, end_t, notes,
                        start=start_t, live=live)
    index = {t: i for i, t in enumerate(h.times)}
    decisions = engine.replay(dsc, h, [index[t] for t in times])
    e = explain.explain(decisions[-1])
    out.update({
        "recommended": [d.final for d in decisions],
        "asked": [d.now.ask if d.now.ask is not None and not d.now.fallback else None
                  for d in decisions],
        "min": dsc.min_replicas, "max": dsc.max_replicas,
        "latest": {"headline": e.headline, "current": e.current, "final": e.final,
                   "reasons": e.reasons, "severity": e.severity or None}})
    return out


def _idle(sc, h) -> bool:
    """No work arrives at the role now, by its flow's incoming trigger."""
    if not sc.flow:
        return False
    v = _num(h.reads[sc.flow.incoming][-1])
    return v is not None and v <= 0


# The EPP's request count, taken when it dispatches a request.
DISPATCHED = "llm_d_epp_request_total"


def _outlook(setup, sc, h, flow_control: bool):
    """The history the Outlook and the idle test read, and whether it differs from `h`. A
    flow's incoming signal that counts the EPP's requests (llm_d_epp_request_total) stops
    while Flow Control holds requests, since the EPP counts them at dispatch: with Flow
    Control on, these two read the EPP's Flow Control arrivals instead (flowrate.arrivals).
    The replay, the signal's chart and the forecast keep the signal as KEDA reads it."""
    if not (flow_control and sc.flow and setup.prom is not None):
        return h, False
    tr = sc.signal(sc.flow.incoming)
    sel = next((m for name, m in check.selectors(tr.query) if name == DISPATCHED), None) \
        if tr is not None else None
    if sel is None:
        return h, False
    step = int(round(h.times[1] - h.times[0])) if len(h.times) > 1 else HPA_SYNC
    vals = flowrate.series(setup.prom, {"query": flowrate.arrivals(sel)}, h.times, step)
    if all(v is None for v in vals):
        return h, False
    return dataclasses.replace(h, reads={**h.reads, sc.flow.incoming: vals}), True


def _peak(setup, sc, role, end_t, notes) -> Optional[dict]:
    """Check queue-time attainment, at the prefill pods and in Flow Control, over the two
    minutes ending at the peak."""
    def held(at):
        out = {"Prefill": None}
        for queue, m in (("Prefill", slo.peak_metric(setup.slos)),
                         ("Flow Control", slo.flow_control_metric(setup.slos))):
            if m is None:
                continue
            present, share = slo.at_peak(setup.prom, m, at)
            # An optional metric with no series is a feature that is off, not a miss.
            if present or not m.optional:
                out[queue] = None if share is None else share >= setup.slos.attainment
        return out

    q = calibrate.peak_query(sc.capacity)
    rows: List[dict] = []
    if setup.prom is not None:
        try:
            rows = setup.prom.query(q, end_t)
        except PromError as e:
            notes.append(f"{sc.name}: cannot read the peak of {sc.capacity.parameter}: "
                         f"{str(e).splitlines()[0][:120]}")
    out = calibrate.peak(sc.capacity, {**setup.tpl.parameters, **setup.values}, rows,
                         "group" if role.kind == "LeaderWorkerSet" else "replica", held)
    if out:
        out["query"] = q
    return out


def _advice(setup, sc, h, decisions, asked, slo_out, gpus, live):
    """Tuning advice for one scaler from its decision now, against the SLO its capacity
    protects or, without one, the first SLO measured on its role. None in a historical
    range: advice is about now."""
    if not live or not decisions:
        return []
    metrics = (slo_out or {}).get("metrics") or []
    want = sc.capacity.slo if sc.capacity else None
    m = next((x for x in metrics if x["name"] == want), None) or \
        next((x for x in metrics if x["role"] == sc.role), None)
    ready = h.ready[-1] if h.ready and h.ready[-1] is not None else h.replicas[-1]
    load = _num(h.reads[sc.capacity.load][-1]) if sc.capacity and sc.capacity.load else None
    return tune.advise(sc, template.params(setup.tpl, sc.name),
                       {**setup.tpl.parameters, **setup.values}, decisions[-1], asked[-1],
                       ready, load, m["latest"] if m else None,
                       slo_out["target"] if slo_out else None, m["says"] if m else "SLO",
                       gpus)


def _rates(setup, kube, times, step, end_t, span) -> Optional[dict]:
    """The model's incoming and outgoing prompt-token rates over the range, independent of
    the template: see flowrate."""
    if not setup.prom:
        return None
    st = setup.model
    role = "prefill" if "prefill" in st.roles else "decode"
    fc, producers, source = None, set(), ""
    # The EPPs that place the role's requests: Flow Control is on when any of them runs it.
    for e in st.role_epps(role) if kube is not None else []:
        cfg = eppconfig.read(kube, st.namespace, e.service)
        if not cfg.error:
            fc = bool(fc) or cfg.flow_control
            producers |= cfg.producers("prefix")
            source = source or cfg.source
    # Behind a Coordinator, the EPP read may see each request once per phase.
    c = st.coordinator
    calls = (c.calls_through(role, {r: {e.job for e in st.role_epps(r)}
                                    for r in set(coordinator.PHASES.values())})
             if c is not None and not c.error else 1)
    p = flowrate.plan(setup.prom, setup.values, list(st.roles), end_t, span, fc, producers,
                      source, epp_calls=calls, coordinator=c.deployment if c else "")
    out = {"flowControl": p["flowControl"], "role": p["role"], "notes": p["notes"],
           "metrics": []}
    for r in (p["incoming"], p["outgoing"]):
        vals = flowrate.series(setup.prom, r, times, step)
        out["metrics"].append({**r, "values": vals,
                               "latest": next((v for v in reversed(vals) if v is not None),
                                              None)})
    return out


def build(setup, start: float, end: Optional[float] = None, horizon: float = 1800,
          kube=None) -> dict:
    """`setup` is a cli.Setup. `end` None is now (live). A negative `start` counts back
    from `end`."""
    now = time.time()
    live = end is None
    end_t = now if live else float(end)
    if not live and end_t > now:
        end_t, live = now, True
    start_t = end_t + start if start < 0 else float(start)
    if start_t >= end_t:
        raise RangeError("the range starts after it ends")
    if end_t - start_t > MAX_SPAN:
        raise RangeError("the range is longer than 24 hours")
    if not all(math.isfinite(x) for x in (start_t, end_t, horizon)):
        raise RangeError("start, end and horizon must be finite numbers")
    if not 60 <= horizon <= 6 * 3600:
        raise RangeError("the prediction horizon must be 1 minute to 6 hours")
    step = max(HPA_SYNC, int(math.ceil((end_t - start_t) / (MAX_DISPLAY - 1) / HPA_SYNC))
               * HPA_SYNC)
    k = step // HPA_SYNC
    st = setup.model
    notes: List[str] = list(st.notes) + list(setup.notes)

    # One end for every role, so their grids line up.
    def fetch(sc):
        return collect.history(setup.prom, sc, st.roles[sc.role], st.namespace, end_t, notes,
                               start=start_t, live=live)

    with ThreadPoolExecutor(len(setup.scalers)) as ex:
        hists = list(ex.map(fetch, setup.scalers))
    # The ScaledObjects KEDA runs, when the page can read them: each role's is compared
    # with the template, and replayed too when it differs.
    deps = {r.name: r.scale_targets() for r in st.roles.values()}
    if getattr(setup, "scaledobjects", None) is not None:      # read once, by Setup
        live_so = {sc.name: (deployed.targeting(setup.scaledobjects, deps[sc.role]) or [None])[0]
                   for sc in setup.scalers}
    else:
        live_so = deployed.for_roles(kube, st.namespace, setup.scalers, deps) \
            if kube is not None else {}

    h0 = hists[0]
    times = [t for t in h0.times[::-1][::k] if t >= start_t][::-1]
    slo_out = None
    if setup.slos:
        metrics, dists, sentences = [], [], []

        def read(m):
            if m.kind == "distribution":
                return slo.quantiles(setup.prom, m, times, step)
            return slo.series(setup.prom, m, times, step)
        with ThreadPoolExecutor(max(1, len(setup.slos.metrics))) as ex:
            got = list(ex.map(read, setup.slos.metrics))
        for m, vals in zip(setup.slos.metrics, got):
            base = {"name": m.name, "says": m.says, "unit": m.unit, "role": m.role,
                    "query": slo.query(m), "histogram": m.histogram, "window": m.window}
            if m.kind == "distribution":
                dists.append({**base, "quantiles": [
                    {"q": q, "values": v,
                     "latest": next((x for x in reversed(v) if x is not None), None)}
                    for q, v in zip(slo.QUANTILES, vals)]})
                continue
            # An optional metric with no data at all is a feature that is off, not a miss.
            if m.optional and all(v is None for v in vals):
                continue
            latest = vals[-1] if vals else None
            metrics.append({**base, "threshold": m.threshold, "values": vals,
                            "latest": latest})
            if live:
                sentences += predict.attainment(m.says, vals, setup.slos.attainment)
        slo_out = {"target": setup.slos.attainment, "metrics": metrics,
                   "distributions": dists, "prediction": sentences}

    rates = _rates(setup, kube, times, step, end_t, end_t - start_t)

    roles = []
    seen: Dict[str, tuple] = {}      # role: what the SLO diagnosis needs from its replay
    fc = bool(rates and rates.get("flowControl"))
    outlooks: Dict[str, object] = {}   # role: the history its Outlook and idle test read
    for sc, h in zip(setup.scalers, hists):
        index = {t: i for i, t in enumerate(h.times)}
        at_idx = [index[t] for t in times]
        decisions = engine.replay(sc, h, at_idx)
        role = st.roles[sc.role]
        labels = sc.terms if sc.formula else [t.says for t in sc.triggers]
        terms = [{"label": lb, "values": []} for lb in labels]
        need, recommended, asked = [], [], []
        for d in decisions:
            p = d.now
            need.append(p.metric / p.target if p.metric is not None and p.target else None)
            recommended.append(d.final)
            asked.append(p.ask if p.ask is not None and not p.fallback else None)
            for j, tm in enumerate(terms):
                tm["values"].append(p.needs[j] if j < len(p.needs) else None)
        e = explain.explain(decisions[-1])
        entry = {
            "name": sc.name, "deployment": role.deployment, "kind": role.kind,
            "groupSize": role.size, "owner": role.owner,
            "min": sc.min_replicas, "max": sc.max_replicas, "gpusPerPod": role.gpus,
            "replicas": h.replicas[-1] if not live else role.replicas,
            "ready": role.ready if live else (h.ready[-1] if h.ready else None),
            "actual": [h.replicas[i] for i in at_idx],
            "ready_series": [h.ready[i] for i in at_idx] if h.ready else [None] * len(times),
            "recommended": recommended, "asked": asked, "need": need, "terms": terms,
            "advice": _advice(setup, sc, h, decisions, asked, slo_out, role.gpus, live),
            "queries": {k: v for k, v in collect.replica_queries(
                st.namespace, role.deployment, role.runs_as).items() if k != "metric"},
            "formula": sc.formula or "",
            "signals": [{"name": tr.name, "says": tr.says, "explain": tr.explain,
                         "query": tr.query, "keda": tr not in sc.observed,
                         "usage": describe.usage(sc, tr),
                         "yaml": describe.trigger_yaml(tr) if tr not in sc.observed else None,
                         "values": [_num(h.reads[tr.name][i]) for i in at_idx]}
                        for tr in sc.triggers + sc.observed],
            "scaling": describe.scaling_yaml(sc),
            "latest": {"headline": e.headline, "current": e.current, "final": e.final,
                       "reasons": e.reasons, "asked": e.asked, "bound": e.bound or None,
                       "severity": e.severity or None,
                       "unbounded": e.unbounded},
            "prediction": None, "forecast": None,
            "gpus": gpus(role.gpus, e.current, e.final),
        }
        if live:
            oh, swapped = _outlook(setup, sc, h, fc)
            outlooks[sc.name] = oh
            pr = predict.role(sc, oh, role.replicas, horizon)
            if swapped:
                pr.sentences.append(
                    f"With Flow Control on, the EPP counts its requests only when it dispatches "
                    f"them, so {sc.signal(sc.flow.incoming).says} here is what Flow Control "
                    f"finished with (dispatched, rejected or evicted) plus its queue's growth.")
            entry["prediction"] = {
                "sentences": pr.sentences,
                "exceedsCurrentIn": pr.exceeds_current_in, "exceedsMaxIn": pr.exceeds_max_in,
                "violatesIn": pr.violates_in}
            # Drawn on the need chart only: the terms that read nothing but rates.
            entry["forecast"] = predict.forecast(sc, h, horizon)
        entry["deployed"] = _deployed(setup, sc, live_so.get(sc.name), st, times, start_t,
                                      end_t, live, notes) if sc.name in live_so else None
        roles.append(entry)
        seen[sc.role] = (sc, decisions, asked, entry["actual"],
                         [h.ready[i] if h.ready else None for i in at_idx], entry["advice"])

    # How each calibrated capacity fares against the range: load per Ready replica against
    # the attainment it protects.
    by_name = {m["name"]: m for m in (slo_out or {}).get("metrics") or []}
    for sc, entry in zip(setup.scalers, roles):
        entry["calibration"] = None
        if sc.capacity and sc.capacity.peak:
            entry["calibration"] = _peak(setup, sc, st.roles[sc.role], end_t, notes)
        else:
            m = by_name.get(sc.capacity.slo) if sc.capacity else None
            if m is not None:
                h = hists[setup.scalers.index(sc)]
                index = {t: i for i, t in enumerate(h.times)}
                idx = [index[t] for t in times]
                ready = [h.ready[i] if h.ready and h.ready[i] is not None else h.replicas[i]
                         for i in idx]
                role = st.roles[sc.role]
                entry["calibration"] = calibrate.assess(
                    sc.capacity, {**setup.tpl.parameters, **setup.values}, m["says"],
                    slo_out["target"], times, [_num(h.reads[sc.capacity.load][i]) for i in idx],
                    ready, m["values"], "group" if role.kind == "LeaderWorkerSet" else "replica")
                if entry["calibration"]:
                    entry["calibration"].update(load=sc.capacity.load,
                                                loadQuery=sc.signal(sc.capacity.load).query,
                                                sloQuery=m["query"], threshold=m["threshold"])
        if entry["calibration"]:
            # Which model this is and which the template was calibrated for: the
            # panel warns when they differ, since the constants are model-specific.
            entry["calibration"].update(modelLabel=st.model, templateModel=setup.tpl.model)

    for m in (slo_out or {}).get("metrics") or []:
        m["diagnosis"] = None
        if m["role"] in seen:
            sc, decs, asked, actual, ready, adv = seen[m["role"]]
            cap = next((a for a in adv if a["kind"] == "capacity"), None)
            m["diagnosis"] = diagnose.diagnose(
                sc, m["says"], m["values"], slo_out["target"], decs, asked, actual, ready,
                step, template.params(setup.tpl, sc.name), cap, live, end_t - start_t,
                times,
                idle=live and _idle(sc, outlooks.get(sc.name, hists[setup.scalers.index(sc)])),
                calibration=roles[setup.scalers.index(sc)]["calibration"],
                paused=deployed.paused(live_so.get(sc.name)))

    t = setup.tpl
    return {
        "now": now, "start": start_t, "end": end_t, "step": step, "live": live,
        "times": times,
        "model": {"cluster": setup.context, **st.summary(),
                  "prometheus": setup.prom.ep.describe() if setup.prom else ""},
        "template": {"name": t.name, "description": t.description, "model": t.model},
        "values": [{"name": n, "value": setup.values.get(n, t.parameters.get(n, "")),
                    "source": setup.source(n), "default": t.parameters.get(n)}
                   for n in t.placeholders()],
        "notes": sorted(set(notes)),
        "slo": slo_out,
        "rates": rates,
        "roles": roles,
        "gpus": gpu_total([r["gpus"] for r in roles]),
    }

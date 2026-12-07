"""The dashboard's view of a stack over a time range: signals, replicas, recommendations,
SLO attainment and predictions, on one display grid.

Each recommendation on the grid is the decision KEDA and the HPA would make at that point,
from the history before it and the Deployment's size then.
"""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional

from . import collect, describe, engine, explain, predict, slo, template
from .engine import HPA_SYNC, duration, hpa_min

MAX_SPAN = 24 * 3600
MAX_DISPLAY = 720


class RangeError(ValueError):
    pass


def _num(v) -> Optional[float]:
    return v if isinstance(v, float) and math.isfinite(v) else None


def _gpus(k: int) -> str:
    return f"{k} GPU{'s' if k != 1 else ''}"


def _n(k: int) -> str:
    return f"{k} replica{'s' if k != 1 else ''}"


def advice(sc, params: Dict[str, str], asked: List[Optional[int]], step: int, gpus: int,
           live: bool, span: float) -> List[dict]:
    """Changes to the replica bounds that the range supports: a lower minimum when the
    signals never reached it, a higher maximum when they asked for more. Each says what it
    would free or take, and carries the `set` that tries it."""
    vals = [a for a in asked if a is not None]
    if len(vals) * step < 600:          # under 10 minutes of signals says too little
        return []
    over = "the last " + duration(span) if live else "this range"
    out = []
    peak = max(vals)
    if sc.min_replicas > 1 and peak < hpa_min(sc):
        lower = max(1, peak)
        freed = (sc.min_replicas - lower) * gpus
        asked_for = (f"never asked for more than {_n(peak)}" if peak else
                     "never asked for any replica")
        out.append({
            "kind": "scale-down", "title": f"Lower the minimum to {lower}",
            "text": f"Over {over}, the signals {asked_for}, fewer than the minimum of "
                    f"{sc.min_replicas}. Lowering the minimum to {lower} would free "
                    f"{_gpus(freed) if gpus else _n(sc.min_replicas - lower)}. Keep the "
                    f"minimum if it is there on purpose, for example as headroom for cold "
                    f"sessions or a sudden burst.",
            "set": {params["min"]: str(lower)} if "min" in params else None})
    above = [a for a in vals if a > sc.max_replicas]
    if above:
        top = max(above)
        k, unit = ((top - sc.max_replicas) * gpus, "GPU") if gpus else \
            (top - sc.max_replicas, "replica")
        out.append({
            "kind": "raise-max", "title": f"Raise the maximum to {top}",
            "text": f"For {duration(len(above) * step)} of {over}, the signals asked for "
                    f"more than the maximum of {sc.max_replicas}, up to {top}. Raising the "
                    f"maximum to {top} would take up to {k} more {unit}{'s' if k != 1 else ''}. "
                    f"While the role is capped, the SLO is at risk.",
            "set": {params["max"]: str(top)} if "max" in params else None})
    return out


def build(setup, start: float, end: Optional[float] = None, window: float = 600,
          horizon: float = 1800) -> dict:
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
    if not all(math.isfinite(x) for x in (start_t, end_t, window, horizon)):
        raise RangeError("start, end, window and horizon must be finite numbers")
    if not 60 <= window <= 3 * 3600 or not 60 <= horizon <= 6 * 3600:
        raise RangeError("the trend window must be 1 minute to 3 hours, and the horizon "
                         "1 minute to 6 hours")
    step = max(HPA_SYNC, int(math.ceil((end_t - start_t) / (MAX_DISPLAY - 1) / HPA_SYNC))
               * HPA_SYNC)
    k = step // HPA_SYNC
    st = setup.stack
    notes: List[str] = list(st.notes) + list(setup.notes)

    # One end for every role, so their grids line up.
    def fetch(sc):
        return collect.history(setup.prom, sc, st.roles[sc.role], st.namespace, end_t, notes,
                               start=start_t, live=live)

    with ThreadPoolExecutor(len(setup.scalers)) as ex:
        hists = list(ex.map(fetch, setup.scalers))

    h0 = hists[0]
    times = [t for t in h0.times[::-1][::k] if t >= start_t][::-1]
    roles = []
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
            "name": sc.name, "deployment": role.deployment,
            "min": sc.min_replicas, "max": sc.max_replicas, "gpusPerPod": role.gpus,
            "replicas": h.replicas[-1] if not live else role.replicas,
            "ready": role.ready if live else (h.ready[-1] if h.ready else None),
            "actual": [h.replicas[i] for i in at_idx],
            "ready_series": [h.ready[i] for i in at_idx] if h.ready else [None] * len(times),
            "recommended": recommended, "asked": asked, "need": need, "terms": terms,
            "advice": advice(sc, template.bound_params(setup.tpl, sc.name), asked, step,
                             role.gpus, live, end_t - start_t),
            "queries": collect.replica_queries(st.namespace, role.deployment),
            "formula": sc.formula or "",
            "signals": [{"name": tr.name, "says": tr.says, "explain": tr.explain,
                         "query": tr.query,
                         "usage": describe.usage(sc, tr), "yaml": describe.trigger_yaml(tr),
                         "values": [_num(h.reads[tr.name][i]) for i in at_idx]}
                        for tr in sc.triggers],
            "scaling": describe.scaling_yaml(sc),
            "latest": {"headline": e.headline, "current": e.current, "final": e.final,
                       "reasons": e.reasons, "asked": e.asked, "bound": e.bound or None,
                       "unbounded": e.unbounded},
            "prediction": None,
        }
        if live:
            pr = predict.role(sc, h, role.replicas, window, horizon)
            entry["prediction"] = {
                "sentences": pr.sentences, "times": pr.times, "need": pr.need,
                "terms": [{"label": lb, "values": v} for lb, v in zip(labels, pr.terms)],
                "exceedsCurrentIn": pr.exceeds_current_in, "exceedsMaxIn": pr.exceeds_max_in}
        roles.append(entry)

    slo_out = None
    if setup.slos:
        fine = [t for t in h0.times if t >= start_t - window]
        metrics, sentences = [], []
        with ThreadPoolExecutor(max(1, len(setup.slos.metrics))) as ex:
            got = list(ex.map(lambda m: slo.series(setup.prom, m, fine, HPA_SYNC),
                              setup.slos.metrics))
        for m, vals in zip(setup.slos.metrics, got):
            by_t: Dict[float, Optional[float]] = dict(zip(fine, vals))
            latest = next((v for v in reversed(vals) if v is not None), None)
            metrics.append({"name": m.name, "says": m.says, "threshold": m.threshold,
                            "unit": "s", "role": m.role, "query": slo.query(m),
                            "values": [by_t.get(t) for t in times], "latest": latest})
            if live:
                sentences += predict.attainment(m.says, fine, vals, setup.slos.attainment,
                                                window, horizon)
        slo_out = {"target": setup.slos.attainment, "metrics": metrics,
                   "prediction": sentences}

    t = setup.tpl
    return {
        "now": now, "start": start_t, "end": end_t, "step": step, "live": live,
        "times": times,
        "stack": {"context": setup.context, "namespace": st.namespace, "pool": st.pool, "epp": st.epp_service,
                  "prometheus": setup.prom.ep.describe() if setup.prom else ""},
        "template": {"name": t.name, "description": t.description},
        "values": [{"name": n, "value": setup.values.get(n, t.parameters.get(n, "")),
                    "source": setup.source(n)} for n in t.placeholders()],
        "notes": sorted(set(notes)),
        "slo": slo_out,
        "roles": roles,
    }

"""Predictions from the work flowing in and out of a role now, not from its history.

A scaler's `flow` names two triggers in the same unit per second: the work arriving at the
role and the work it finishes. Only their latest reads count. When work arrives faster
than it leaves, the surplus builds up at that pace:

  backlog  with a `backlog` trigger and `perReplica`, the work in the role grows from its
           current read; the prediction says when it passes what the current replicas, then
           the maximum, are sized for.
  wait     with `wait`, the surplus queues from empty; the prediction says when that queue
           takes longer than `wait` seconds to clear at the rate the role finishes work.

Both assume the two rates hold. They say nothing about a load that turns.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import formula
from .engine import HPA_SYNC, History, Missing, duration
from .template import Scaler, Trigger

BALANCED = 0.02     # rates within 2 percent of each other are taken as equal


@dataclass
class Prediction:
    sentences: List[str]
    times: List[float] = field(default_factory=list)
    need: List[Optional[float]] = field(default_factory=list)
    terms: List[List[Optional[float]]] = field(default_factory=list)
    exceeds_current_in: Optional[float] = None
    exceeds_max_in: Optional[float] = None
    violates_in: Optional[float] = None     # when the SLO is likely to be violated


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _n(k: int) -> str:
    return f"{k} replica{'s' if k != 1 else ''}"


def _wait(sec: float) -> str:
    """A queueing SLO such as 0.5 s, which duration() would round to 0 seconds."""
    return f"{sec:g} seconds" if 0 < sec < 10 and sec != int(sec) else duration(sec)


def _about(sec: float) -> str:
    return "less than a minute" if sec < 60 else f"about {duration(sec)}"


def _fmt(v: float) -> str:
    if abs(v) >= 100:
        return f"{v:,.0f}"
    return f"{v:.3g}"


def _latest(s: Scaler, h: History, name: str) -> Optional[float]:
    """The trigger's read now, as KEDA takes it: no value reads 0 with ignoreNullValues."""
    tr = s.signal(name)
    v = h.reads.get(name, [None])[-1]
    if isinstance(v, Missing):
        return None
    if v is None or not math.isfinite(v):
        return 0.0 if tr.ignore_null else None
    return float(v)


def role(s: Scaler, h: History, current: int, horizon: float) -> Prediction:
    fl = s.flow
    if fl is None:
        return Prediction([f"This configuration does not say which signals measure the work "
                           f"arriving at {s.name} and leaving it, so there is no prediction."])
    says = {t.name: t.says for t in s.triggers + s.observed}
    names = [fl.incoming, fl.outgoing] + ([fl.backlog] if fl.backlog else [])
    reads = {n: _latest(s, h, n) for n in names}
    gone = [says[n] for n in names if reads[n] is None]
    if gone:
        return Prediction([f"Prometheus has no value now for {gone[0]}, so there is no "
                           f"prediction."])
    arriving, leaving = reads[fl.incoming], reads[fl.outgoing]
    net = arriving - leaving
    rates = (f"{_cap(says[fl.incoming])} ({_fmt(arriving)}) "
             f"{{verb}} {says[fl.outgoing]} ({_fmt(leaving)})")
    p = Prediction([])
    now = h.times[-1]
    if arriving <= 0 and leaving <= 0:
        p.sentences.append(f"No work reaches {s.name} now, so nothing builds up.")
        return p
    growing = net > BALANCED * max(arriving, leaving)

    if fl.per_replica:
        backlog = reads[fl.backlog]
        step = max(HPA_SYNC, int(math.ceil(horizon / 60 / HPA_SYNC)) * HPA_SYNC)
        p.times = [now + k * step for k in range(int(horizon // step) + 1)]
        rate = net if growing else 0.0
        p.need = [max(0.0, backlog + rate * (t - now)) / fl.per_replica for t in p.times]

        def reach(k: float) -> Optional[float]:
            left = fl.per_replica * k - backlog
            if left < 0:
                return 0.0
            return left / net if growing and left / net <= horizon else None

        p.exceeds_current_in = reach(current * (1 + s.tolerance_up))
        p.exceeds_max_in = reach(s.max_replicas)
        p.violates_in = p.exceeds_max_in
    elif fl.wait and growing:
        # The surplus queues from empty and clears at the rate the role finishes work.
        when = fl.wait * leaving / net
        p.violates_in = when if when <= horizon else None

    if not growing:
        verb = "are below" if net < 0 else "match"
        over = p.exceeds_current_in == 0
        if over:
            p.sentences.append(f"{_cap(s.name)} already holds more work than its current "
                               f"{_n(current)} {'is' if current == 1 else 'are'} sized for.")
        p.sentences.append(rates.format(verb=verb) + (
            ", so that backlog drains." if over and net < 0 else
            ", so it stays." if over else
            f", so nothing builds up and {s.name} should not need more than its current "
            f"{_n(current)}."))
        return p

    p.sentences.append(rates.format(verb="exceed") + ", so the surplus builds up.")
    w = s.scale_up.window
    late = (f" This configuration adds replicas only after {duration(w)} of sustained "
            f"demand, so the SLO is at risk for about that long from then." if w else "")
    if fl.per_replica:
        cur, top = p.exceeds_current_in, p.exceeds_max_in
        if top == 0:
            p.sentences.append(f"{_cap(s.name)} already needs more than its maximum of "
                               f"{_n(s.max_replicas)}. The SLO is likely to be violated "
                               f"until the load drops.")
        elif top is not None:
            first = f"more than its current {_n(current)} in {_about(cur)}, and " if cur else ""
            p.sentences.append(f"At this pace, {s.name} needs {first}more than its maximum of "
                               f"{_n(s.max_replicas)} in {_about(top)}. From then on, the "
                               f"SLO is likely to be violated.")
        elif cur == 0:
            p.sentences.append(f"{_cap(s.name)} already needs more than its current "
                               f"{_n(current)}.{late}")
        elif cur is not None:
            p.sentences.append(f"At this pace, {s.name} needs more than its current "
                               f"{_n(current)} in {_about(cur)}.{late}")
        else:
            p.sentences.append(f"At this pace, {s.name} should not need more than its "
                               f"current {_n(current)} in the next {duration(horizon)}.")
    elif fl.wait:
        if p.violates_in is not None:
            p.sentences.append(f"At this pace, in {_about(p.violates_in)} the work queued for "
                               f"{s.name} takes more than {_wait(fl.wait)} to clear. "
                               f"From then on, the SLO is likely to be violated unless "
                               f"{s.name} adds replicas.{late}")
        else:
            p.sentences.append(f"At this pace, the work queued for {s.name} still clears "
                               f"within {_wait(fl.wait)} in {duration(horizon)}.")
    return p


def attainment(says: str, values: List[Optional[float]], target: float) -> List[str]:
    """Attainment now against the target."""
    latest = next((v for v in reversed(values) if v is not None), None)
    pct = f"{target * 100:g} percent"
    if latest is None:
        return [f"No request finished recently, so there is no {says} attainment."]

    def share(v: float) -> str:
        # Near the target, one more digit keeps "94.9" from printing as the target itself.
        return f"{v * 100:.1f}" if abs(v - target) < 0.01 else f"{v * 100:.0f}"

    where = "below" if latest < target else "at" if latest == target else "above"
    return [f"{_cap(says)} attainment is {share(latest)} percent, {where} the {pct} target."]


# The need forecast. Only a term that reads nothing but rates is forecast: a rate has a
# trend to extend, while a level (requests in progress, KV cache use) or a latency does not
# say where it goes next. Each rate is extended along a straight line fitted to its reads
# over FIT_WINDOW, from its latest read, and the term is recomputed with the formula.
FIT_WINDOW = 600            # seconds of reads the trend is fitted to
MIN_FIT_POINTS = 4
RATE = re.compile(r"\b(rate|irate|increase)\s*\(")


def is_rate(tr: Trigger) -> bool:
    """A trigger whose query is a rate: it takes rate(), irate() or increase(), and no
    histogram_quantile(), which turns rates into a latency."""
    return bool(RATE.search(tr.query)) and "histogram_quantile" not in tr.query


def _fit(times: List[float], values: List[float]) -> float:
    """The least-squares slope of values over times, per second."""
    n = len(times)
    mt, mv = sum(times) / n, sum(values) / n
    var = sum((t - mt) ** 2 for t in times)
    return sum((t - mt) * (v - mv) for t, v in zip(times, values)) / var if var else 0.0


def method() -> str:
    return (f"Only a term whose triggers are all rates is forecast: a trigger whose query takes "
            f"rate(), irate() or increase(), and no histogram_quantile(). Each of its rates "
            f"is extended along a straight line, the least-squares fit of its reads over the "
            f"last {duration(FIT_WINDOW)}, starting from its latest read and never below 0. "
            f"The term is then recomputed with the formula from those values. A term that "
            f"reads a level or a latency has no forecast, and the need, the largest term, "
            f"is not forecast either, since its other terms are not.")


def forecast(s: Scaler, h: History, horizon: float) -> dict:
    """The need forecast of each term that reads only rates, and why the others have none."""
    now = h.times[-1]
    step = max(HPA_SYNC, int(math.ceil(horizon / 60 / HPA_SYNC)) * HPA_SYNC)
    times = [now + k * step for k in range(int(horizon // step) + 1)]
    out = {"method": method(), "window": FIT_WINDOW, "times": times, "terms": [],
           "skipped": []}
    if s.formula:
        _, nodes = s.compiled()
        parts = [(label, node, sorted(set(formula.names(node))))
                 for label, node in zip(s.terms, nodes)]
    else:
        parts = [(tr.says, None, [tr.name]) for tr in s.triggers]
    fits: Dict[str, Optional[dict]] = {}

    def fit(name: str) -> Optional[dict]:
        if name not in fits:
            pts = [(t, float(v)) for t, v in zip(h.times, h.reads.get(name, []))
                   if t >= now - FIT_WINDOW and isinstance(v, (int, float))
                   and math.isfinite(v)]
            latest = _latest(s, h, name)
            fits[name] = None if len(pts) < MIN_FIT_POINTS or latest is None else {
                "name": name, "says": s.signal(name).says, "latest": latest,
                "slope": _fit([p[0] for p in pts], [p[1] for p in pts]), "points": len(pts)}
        return fits[name]

    for j, (label, node, names) in enumerate(parts):
        trs = [s.signal(n) for n in names]
        levels = [tr.says for tr in trs if not is_rate(tr)]
        if levels:
            out["skipped"].append({"label": label, "index": j,
                                   "why": f"it reads {', '.join(levels)}, which "
                                          f"{'is' if len(levels) == 1 else 'are'} not a rate"})
            continue
        if node is None and trs[0].metric_type == "Value":
            out["skipped"].append({"label": label, "index": j,
                                   "why": "a Value target sizes the pool from its current size"})
            continue
        inputs = [fit(n) for n in names]
        if any(f is None for f in inputs):
            out["skipped"].append({"label": label, "index": j,
                                   "why": f"fewer than {MIN_FIT_POINTS} reads in the last "
                                          f"{duration(FIT_WINDOW)}"})
            continue
        values: List[Optional[float]] = []
        for t in times:
            env = {f["name"]: max(0.0, f["latest"] + f["slope"] * (t - now)) for f in inputs}
            if node is None:
                v = env[names[0]] / trs[0].threshold
            else:
                v = formula.evaluate(node, env) / s.target
            values.append(v if math.isfinite(v) else None)
        out["terms"].append({"label": label, "index": j, "values": values, "inputs": inputs})
    return out

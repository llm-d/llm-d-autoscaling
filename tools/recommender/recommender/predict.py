"""Best-effort predictions from the template itself.

Each trigger's recent trend (a least-squares line over the last `window` seconds) is
extended `horizon` seconds ahead and fed through the scaler's formula, or each trigger's
threshold without one. A trigger marked `trend: hold` measures supply, such as the pods
reporting metrics, and keeps its latest value. The prediction says when the role will need
more than its current replicas, and more than its maximum: past that point the template's
capacity, which is sized to the SLO, no longer covers the load.

SLO attainment gets the same treatment: its recent trend says when it falls below the
target.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import formula
from .engine import HPA_SYNC, History, duration
from .template import Scaler

MIN_POINTS = 4      # reads a trend needs


@dataclass
class Prediction:
    sentences: List[str]
    times: List[float] = field(default_factory=list)
    need: List[Optional[float]] = field(default_factory=list)
    terms: List[List[Optional[float]]] = field(default_factory=list)   # per term, per time
    exceeds_current_in: Optional[float] = None
    exceeds_max_in: Optional[float] = None


def trend(points: List[Tuple[float, float]], now: float) -> Optional[Tuple[float, float]]:
    """(value at `now`, change per second) of the least-squares line, or None."""
    if len(points) < MIN_POINTS:
        return None
    n = len(points)
    mt = sum(t for t, _ in points) / n
    mv = sum(v for _, v in points) / n
    var = sum((t - mt) ** 2 for t, _ in points)
    if var <= 0:
        return mv, 0.0
    slope = sum((t - mt) * (v - mv) for t, v in points) / var
    return mv + slope * (now - mt), slope


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _recent(times: List[float], values: List, now: float, window: float):
    return [(t, float(v)) for t, v in zip(times, values) if t > now - window and _number(v)]


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _n(k: int) -> str:
    return f"{k} replica{'s' if k != 1 else ''}"


def _about(sec: float) -> str:
    return "less than a minute" if sec < 60 else f"about {duration(sec)}"


def role(s: Scaler, h: History, current: int, window: float, horizon: float) -> Prediction:
    now = h.times[-1]
    lines: Dict[str, Tuple[float, float]] = {}
    for tr in s.triggers:
        vals = h.reads.get(tr.name, [])
        pts = _recent(h.times, vals, now, window)
        if tr.trend == "hold":
            last = next((float(v) for v in reversed(vals) if _number(v)), None)
            if last is None and tr.ignore_null:
                last = 0.0
            if last is not None:
                lines[tr.name] = (last, 0.0)
            continue
        fit = trend(pts, now)
        if fit is None and tr.ignore_null and not pts:
            fit = (0.0, 0.0)          # no data reads 0 for KEDA too
        if fit is not None:
            lines[tr.name] = fit
    role_ = _cap(s.name)
    if len(lines) < len(s.triggers):
        return Prediction([f"There is not enough recent data to predict what {s.name} "
                           f"will need."])

    step = max(HPA_SYNC, int(math.ceil(horizon / 60 / HPA_SYNC)) * HPA_SYNC)
    times = [now + k * step for k in range(int(horizon // step) + 1)]
    compiled = s.compiled()
    labels = s.terms if s.formula else [t.says for t in s.triggers]
    need: List[Optional[float]] = []
    terms: List[List[Optional[float]]] = [[] for _ in labels]
    for t in times:
        env = {n: max(0.0, v + sl * (t - now)) for n, (v, sl) in lines.items()}
        if compiled:
            node, tnodes = compiled
            vals = [formula.evaluate(x, env) / s.target for x in tnodes]
            total = formula.evaluate(node, env) / s.target
        else:
            vals = [env[tr.name] / tr.threshold for tr in s.triggers]
            total = max(vals)
        clean = [v if math.isfinite(v) else None for v in vals]
        for i, v in enumerate(clean):
            terms[i].append(v)
        need.append(total if math.isfinite(total) else None)

    def first(limit: float) -> Optional[int]:
        return next((i for i, v in enumerate(need) if v is not None and v > limit), None)

    def why(i: int) -> str:
        col = [terms[k][i] if terms[k][i] is not None else -1 for k in range(len(labels))]
        return labels[max(range(len(labels)), key=col.__getitem__)] if labels else "the load"

    p = Prediction([], times=times, need=need, terms=terms)
    over_cur = first(current * (1 + s.tolerance_up))
    over_max = first(s.max_replicas)
    if over_cur is not None:
        p.exceeds_current_in = times[over_cur] - now
    if over_max is not None:
        p.exceeds_max_in = times[over_max] - now
    ahead = f"in the next {duration(horizon)}"

    if over_max is not None:
        when = times[over_max] - now
        if when == 0:
            p.sentences.append(f"{role_} already needs more than its maximum of "
                               f"{_n(s.max_replicas)}, for {why(over_max)}. The SLO is likely "
                               f"to be violated until the load drops.")
        else:
            p.sentences.append(f"If the recent trend continues, {s.name} will need more than "
                               f"its maximum of {_n(s.max_replicas)} in {_about(when)}, for "
                               f"{why(over_max)}. From then on, the SLO is likely to be "
                               f"violated.")
    elif over_cur is not None and times[over_cur] > now:
        when = times[over_cur] - now
        p.sentences.append(f"If the recent trend continues, {s.name} will need more than its "
                           f"current {_n(current)} in {_about(when)}, for {why(over_cur)}.")
        w = s.scale_up.window
        if w:
            p.sentences.append(f"This configuration adds replicas only after {duration(w)} "
                               f"of sustained demand, so the SLO is at risk for about that "
                               f"long from then.")
        else:
            p.sentences.append("This configuration adds replicas as soon as that happens, "
                               "within its maximum.")
    elif over_cur is not None:
        k = int(math.ceil(need[-1] - 1e-9)) if need[-1] is not None else None
        p.sentences.append(f"{role_} already needs more than its current {_n(current)}, for "
                           f"{why(0)}." + (f" If the recent trend continues, it will need "
                                           f"{_n(k)} in {duration(horizon)}."
                                           if k and k > current else ""))
    else:
        end, begin = need[-1], need[0]
        falling = end is not None and begin is not None and end < begin - 0.1
        if falling and current > max(s.min_replicas, 1) and math.ceil(end - 1e-9) < current:
            k = max(int(math.ceil(end - 1e-9)), s.min_replicas, 1)
            p.sentences.append(f"The load is falling. If the trend continues, {s.name} will "
                               f"need only {_n(k)} in {duration(horizon)}.")
        else:
            p.sentences.append(f"{role_} should not need more than its current {_n(current)} "
                               f"{ahead}.")
    return p


def attainment(says: str, times: List[float], values: List[Optional[float]], target: float,
               window: float, horizon: float) -> List[str]:
    """When attainment falls below the target, at its recent pace."""
    now = times[-1] if times else 0
    latest = next((v for v in reversed(values) if v is not None), None)
    pct = f"{target * 100:g} percent"
    if latest is None:
        return [f"No request finished recently, so there is no {says} attainment to "
                f"predict."]

    def share(v: float) -> str:
        # Near the target, one more digit keeps "94.9" from printing as the target itself.
        return f"{v * 100:.1f}" if abs(v - target) < 0.01 else f"{v * 100:.0f}"

    if latest < target:
        return [f"{_cap(says)} attainment is {share(latest)} percent, below the {pct} "
                f"target."]
    fit = trend(_recent(times, values, now, window), now)
    if fit and fit[1] < 0:
        left = (fit[0] - target) / -fit[1]
        if left <= horizon:
            return [f"At its pace over the last {duration(window)}, {says} attainment falls "
                    f"below the {pct} target in {_about(max(left, 0))}."]
    where = "at" if latest == target else "above"
    return [f"{_cap(says)} attainment is {share(latest)} percent, {where} the {pct} "
            f"target, and should stay there for the next {duration(horizon)}."]

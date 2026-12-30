"""What KEDA and the HPA would do with a scaler, replayed over Prometheus history.

Each recommendation is computed from scratch from a window of history, one point per HPA
sync, so it does not depend on how long the advisor has been running:

  KEDA   reads each trigger: with ignoreNullValues an empty, NaN or infinite result reads 0,
         otherwise it is an error. It evaluates scalingModifiers.formula, counts each
         trigger's consecutive failures and falls back once one exceeds failureThreshold.
         With minReplicaCount 0 it scales to zero after cooldownPeriod without activity.
  HPA    turns the metric into replicas (AverageValue: ceil(metric / target); Value:
         ceil(ready x metric / target), with the Ready pods), skips changes
         within the tolerance, records the recommendation, then applies the stabilization
         windows (up: the lowest recommendation in its window; down: the highest), the rate
         policies (selectPolicy over Pods and Percent per period) and the replica bounds.
         KEDA gives the HPA a floor of 1 when minReplicaCount is 0.

The replicas the HPA starts from at each point are the Deployment's, from
kube_deployment_spec_replicas when Prometheus has it, so the rate policies see the scale
events that really happened.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Tuple, Union

from . import formula
from .template import Rules, Scaler

HPA_SYNC = 15      # seconds; the kube-controller-manager default


class Missing:
    """A trigger read that failed: why, in a few words."""

    def __init__(self, why: str):
        self.why = why

    def __repr__(self):
        return f"Missing({self.why!r})"


Sample = Union[float, None, Missing]     # None: the query returned no series


@dataclass
class History:
    """Trigger reads and Deployment replicas on a common time grid, oldest first."""
    times: List[float]
    reads: Dict[str, List[Sample]]
    replicas: List[int]
    ready: Optional[List[Optional[int]]] = None    # Ready replicas, when Prometheus has them


@dataclass
class Point:
    t: float
    current: int
    ok: bool = True                  # every trigger read and the formula has a value
    missing: Dict[str, str] = field(default_factory=dict)   # failed trigger: why
    failures: int = 0                # the most consecutive failures of a failed trigger
    bad_formula: bool = False        # every trigger read, the formula is NaN or infinite
    metric: Optional[float] = None   # composite metric (formula) or the deciding trigger's
    target: float = 1.0              # the target `metric` is divided by
    ask: Optional[int] = None        # replicas the metric asks for, before tolerance
    terms: List[Optional[int]] = field(default_factory=list)   # replicas each term asks for
    needs: List[Optional[float]] = field(default_factory=list)  # the same, before rounding up
    held: bool = False               # a change within the tolerance was skipped
    fallback: bool = False
    fallback_replicas: Optional[int] = None
    active: bool = True
    recommendation: Optional[int] = None   # what the HPA records; None: no recommendation


@dataclass
class Decision:
    scaler: Scaler
    now: Point
    final: int
    stage: Dict[str, int]          # replicas after each step, for the explanation
    recs: List[Tuple[float, int]]  # recommendations inside the longest window
    limited_by: str = ""           # "", stabilization-up, stabilization-down, rate-up, rate-down,
                                   # max, min, current-above-max, current-below-min, error, zero
    rate_policy: str = ""          # the policy that set the rate limit, in words
    idle_for: float = 0.0          # seconds since the last activity (minReplicaCount 0)
    reads: Dict[str, Sample] = field(default_factory=dict)   # the latest trigger reads
    bound: str = ""                # "min" or "max" when a replica bound sets `final` against
                                   # what the signals ask for
    unbounded: Optional[int] = None   # what the configuration would set without that bound
    unbounded_by: str = ""            # what holds that decision: its limited_by
    unbounded_policy: str = ""        # and its rate policy, in words


def hpa_min(s: Scaler) -> int:
    """The HPA's minReplicas: KEDA sets 1 when minReplicaCount is 0."""
    return max(1, s.min_replicas)


def lookback(s: Scaler) -> int:
    """Seconds of history a decision needs."""
    longest = max([s.scale_up.window, s.scale_down.window] +
                  [p.period for p in s.scale_up.policies + s.scale_down.policies] +
                  ([s.cooldown] if s.min_replicas == 0 else []) +
                  ([(s.fallback_failures + 1) * HPA_SYNC] if s.fallback else []))
    return longest + HPA_SYNC


def _read(s: Scaler, h: History, i: int) -> Tuple[Dict[str, float], Dict[str, str]]:
    vals, missing = {}, {}
    for tr in s.triggers:
        v = h.reads.get(tr.name, [None] * len(h.times))[i]
        if isinstance(v, Missing):
            missing[tr.name] = v.why
        elif v is None or math.isnan(v) or math.isinf(v):
            if tr.ignore_null:
                vals[tr.name] = 0.0
            else:
                missing[tr.name] = "no value" if v is None else f"{v} is not a number"
        else:
            vals[tr.name] = v
    return vals, missing


def within(s: Scaler, metric: float, target: float, current: int,
           ratio: Optional[float] = None) -> bool:
    """The HPA's tolerance test, per direction, on `ratio` when given, else on
    metric / (target x current)."""
    if ratio is None:
        if current <= 0 or target <= 0:
            return False
        ratio = metric / (target * current)
    return 1 - s.tolerance_down <= ratio <= 1 + s.tolerance_up


def _replicas(s: Scaler, metric: float, target: float, current: int,
              ratio: Optional[float] = None) -> Tuple[int, bool]:
    """The HPA's replica count for a metric, and whether tolerance held it. A Value metric
    passes its usage ratio, which the tolerance tests instead of metric / (target x current)."""
    want = int(math.ceil(metric / target - 1e-9)) if target > 0 else current
    if current > 0 and within(s, metric, target, current, ratio):
        return current, want != current
    return max(want, 0), False


def _ready(h: History, i: int, current: int) -> int:
    """The Ready replicas at point `i`, or `current` when Prometheus has no Ready count."""
    if h.ready is not None and i < len(h.ready) and h.ready[i] is not None:
        return h.ready[i]
    return current


def _fallback(s: Scaler, current: int) -> int:
    if s.fallback_behavior == "currentReplicasIfHigher":
        return max(current, s.fallback_replicas)
    if s.fallback_behavior == "currentReplicas":
        return current
    if s.fallback_behavior == "currentReplicasIfLower":
        return min(current, s.fallback_replicas)
    return s.fallback_replicas


def point(s: Scaler, h: History, i: int, fails: Dict[str, int]) -> Point:
    """One HPA sync. `fails` holds each trigger's consecutive failures and is updated."""
    current = h.replicas[i]
    vals, missing = _read(s, h, i)
    for tr in s.triggers:
        fails[tr.name] = fails.get(tr.name, 0) + 1 if tr.name in missing else 0
    p = Point(t=h.times[i], current=current, ok=not missing, missing=missing,
              failures=max([fails[n] for n in missing] or [0]))
    in_fallback = {n for n in missing if s.fallback and fails[n] > s.fallback_failures}

    if s.formula:
        if missing:
            p.active = False
            if in_fallback:
                p.fallback, p.active = True, True
                p.fallback_replicas = _fallback(s, current)
                p.ask = p.fallback_replicas
                p.recommendation, p.held = _replicas(s, p.fallback_replicas, 1.0, current)
            return p
        node, terms = s.compiled()
        m = formula.evaluate(node, vals)
        if math.isnan(m) or math.isinf(m):
            p.ok, p.bad_formula, p.active = False, True, False
            return p
        p.metric, p.target = m, s.target
        p.ask = int(math.ceil(m / s.target - 1e-9))
        for t in terms:
            v = formula.evaluate(t, vals)
            finite = not (math.isnan(v) or math.isinf(v))
            p.terms.append(int(math.ceil(v / s.target - 1e-9)) if finite else None)
            p.needs.append(v / s.target if finite else None)
        p.active = m > s.activation_target
        p.recommendation, p.held = _replicas(s, m, s.target, current)
        return p

    # One HPA metric per trigger; the HPA takes the largest. A trigger in fallback reports
    # the fallback size. One that failed below the threshold is invalid: the HPA then
    # scales only up, on the others.
    recs: List[int] = []
    best = None
    p.active = False
    for tr in s.triggers:
        if tr.name in vals:
            raw = v = vals[tr.name]
            ratio = None
            if tr.metric_type == "Value" and tr.threshold > 0:
                # The HPA tests the tolerance on metric / target and keeps the current
                # size within it. Outside it, it sizes the pool to that ratio times the
                # Ready pods, not the requested replicas: pods still starting do not count.
                ratio = v / tr.threshold
                in_tolerance = current > 0 and within(s, v, tr.threshold, current, ratio)
                v *= current if in_tolerance else _ready(h, i, current)
            r, held = _replicas(s, v, tr.threshold, current, ratio)
            a = int(math.ceil(v / tr.threshold - 1e-9))
            p.terms.append(a)
            p.needs.append(v / tr.threshold)
            recs.append(r)
            p.held = p.held or held
            # KEDA compares the trigger's own value with activationThreshold.
            p.active = p.active or raw > tr.activation
            if best is None or a > best[0]:
                best = (a, v, tr.threshold)
        elif tr.name in in_fallback:
            fb = _fallback(s, current)
            p.fallback, p.fallback_replicas, p.active = True, fb, True
            p.terms.append(fb)
            p.needs.append(float(fb))
            recs.append(_replicas(s, fb, 1.0, current)[0])
            if best is None or fb > best[0]:
                best = (fb, float(fb), 1.0)
        else:
            p.terms.append(None)
            p.needs.append(None)
    invalid = len(missing) - len(in_fallback)
    if not recs or (invalid and max(recs) < current):
        return p
    p.recommendation = max(recs)
    p.ask, p.metric, p.target = best
    p.held = p.held and p.recommendation == current
    return p


def _change(h: History, now: float, period: int) -> Tuple[int, int]:
    """Replicas added and removed within the last `period` seconds."""
    up = down = 0
    for i in range(1, len(h.times)):
        if h.times[i] > now - period:
            d = h.replicas[i] - h.replicas[i - 1]
            up += max(d, 0)
            down += max(-d, 0)
    return up, down


def _limit(rules: Rules, current: int, h: History, now: float, up: bool) -> Tuple[int, str]:
    """The HPA's scale-up (or scale-down) limit and the policy that sets it."""
    if rules.select == "Disabled" or not rules.policies:
        return current, f"never {'adds' if up else 'removes'} replicas"
    best, why = None, ""
    # Max picks the policy allowing the largest change, Min the smallest.
    largest = rules.select != "Min"
    for pol in rules.policies:
        added, removed = _change(h, now, pol.period)
        start = current - added + removed
        if up:
            prop = start + pol.value if pol.type == "Pods" else \
                int(math.ceil(start * (1 + pol.value / 100)))
        else:
            prop = start - pol.value if pol.type == "Pods" else \
                int(start * (1 - pol.value / 100))
        better = best is None or (prop > best if up == largest else prop < best)
        if better:
            best, why = prop, _policy_words(pol.type, pol.value, pol.period, up)
    return best, why


def _policy_words(kind: str, value: int, period: int, up: bool) -> str:
    verb = "adds" if up else "removes"
    every = duration(period)
    if kind == "Pods":
        return f"{verb} at most {value} replica{'s' if value != 1 else ''} every {every}"
    if up and value == 100:
        return f"at most doubles the pool every {every}"
    return f"{verb} at most {value} percent of the pool every {every}"


def points(s: Scaler, h: History) -> List[Point]:
    """Every HPA sync in the history, oldest first."""
    fails: Dict[str, int] = {}
    return [point(s, h, i, fails) for i in range(len(h.times))]


def decide(s: Scaler, h: History) -> Decision:
    pts = points(s, h)
    return _unbounded(s, h, pts, _decide(s, h, pts))


def replay(s: Scaler, h: History, at: List[int]) -> List[Decision]:
    """The decision at each index in `at`, from the history up to that point. The points
    are computed once, so each trigger's failures count from the start of the history."""
    pts = points(s, h)
    span = lookback(s)
    out, lo = [], 0
    for i in at:
        while h.times[lo] <= h.times[i] - span:
            lo += 1
        sub = History(times=h.times[lo:i + 1],
                      reads={k: v[lo:i + 1] for k, v in h.reads.items()},
                      replicas=h.replicas[lo:i + 1])
        out.append(_unbounded(s, sub, pts[lo:i + 1], _decide(s, sub, pts[lo:i + 1])))
    return out


def _unbounded(s: Scaler, h: History, pts: List[Point], d: Decision) -> Decision:
    """Mark a decision the replica bounds hold against the signals, and decide again
    without that bound: the points do not depend on the bounds, so only the HPA steps rerun."""
    ask = d.now.ask
    if ask is None or d.limited_by in ("error", "zero"):
        return d
    # A minimum of 1 is the HPA's own floor (KEDA sets 1 for minReplicaCount 0 too), not
    # a configured bound there is anything to relax.
    if s.min_replicas > 1 and d.final == hpa_min(s) and ask < d.final:
        d.bound = "min"
        alt = replace(s, min_replicas=min(s.min_replicas, 1))
    elif d.final == s.max_replicas and ask > d.final:
        d.bound = "max"
        alt = replace(s, max_replicas=max(ask, max(h.replicas)))
    else:
        return d
    alt_d = _decide(alt, h, pts)
    d.unbounded, d.unbounded_by, d.unbounded_policy = \
        alt_d.final, alt_d.limited_by, alt_d.rate_policy
    return d


def _decide(s: Scaler, h: History, points: List[Point]) -> Decision:
    now = points[-1]
    t, current = now.t, now.current
    stage: Dict[str, int] = {}
    recs = [(p.t, p.recommendation) for p in points if p.recommendation is not None]
    dec = Decision(scaler=s, now=now, final=current, stage=stage, recs=recs,
                   reads={k: v[-1] for k, v in h.reads.items()})
    floor_ = hpa_min(s)

    if s.min_replicas == 0:
        last_active = next((p.t for p in reversed(points) if p.active), None)
        dec.idle_for = t - last_active if last_active is not None else t - points[0].t
        if not now.active:
            if now.ok and (current == 0 or dec.idle_for >= s.cooldown):
                dec.final, dec.limited_by = 0, "zero"
                return dec
        elif current == 0:
            current = 1      # KEDA activates the target, then the HPA takes over

    if current > s.max_replicas:
        dec.final, dec.limited_by = s.max_replicas, "current-above-max"
        return dec
    if 0 < current < floor_ or (current == 0 and s.min_replicas > 0):
        dec.final, dec.limited_by = floor_, "current-below-min"
        return dec
    # A healthy metric below its activation threshold can still grow a running role.
    inactive_error = s.min_replicas == 0 and not now.active and not now.ok
    if now.recommendation is None or (inactive_error and (current == 0 or now.recommendation <= current)):
        dec.final, dec.limited_by = current, "error"
        return dec

    desired = now.recommendation
    stage["desired"] = desired
    up_cut, down_cut = t - s.scale_up.window, t - s.scale_down.window
    up_rec = min([r for (ts, r) in recs if ts > up_cut] + [desired])
    down_rec = max([r for (ts, r) in recs if ts > down_cut] + [desired])
    stab = min(max(current, up_rec), down_rec)
    stage["stabilized"] = stab
    def bounded(n: int) -> int:
        return min(max(n, floor_), s.max_replicas)

    # A window that the bounds overrule anyway is not what held the change back.
    if stab != desired and bounded(stab) != bounded(desired):
        dec.limited_by = "stabilization-up" if desired > current else "stabilization-down"

    final = stab
    if stab > current:
        lim, why = _limit(s.scale_up, current, h, t, True)
        lim = max(lim, current)
        cap = min(s.max_replicas, lim)
        if stab > cap:
            final = cap
            dec.limited_by = "rate-up" if lim < s.max_replicas else "max"
            dec.rate_policy = why
    elif stab < current:
        lim, why = _limit(s.scale_down, current, h, t, False)
        lim = min(lim, current)
        floor = max(floor_, lim)
        if stab < floor:
            final = floor
            dec.limited_by = "rate-down" if lim > floor_ else "min"
            dec.rate_policy = why
    dec.final = final
    return dec


def duration(sec: float) -> str:
    sec = int(round(sec))
    if sec < 90:
        return f"{sec} second{'s' if sec != 1 else ''}"
    m = int(round(sec / 60))
    if m < 60:
        return f"{m} minute{'s' if m != 1 else ''}"
    h = sec / 3600
    hs = f"{h:.1f}".rstrip("0").rstrip(".")
    return f"{hs} hour{'s' if hs != '1' else ''}"

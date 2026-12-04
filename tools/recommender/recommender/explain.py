"""Plain-English reasons for a decision: why the role keeps its size, grows or shrinks.

The sentences name the signal that sized the role and the rule that held the change back,
if any, in replicas and durations only.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from .engine import HPA_SYNC, Decision, duration, hpa_min, lookback


@dataclass
class Explanation:
    role: str
    current: int
    final: int
    headline: str
    reasons: List[str]


def _n(k: int) -> str:
    return f"{k} replica{'s' if k != 1 else ''}"


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _list(items: List[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def headline(current: int, final: int) -> str:
    if final > current:
        return f"add {_n(final - current)}: {current} → {final}"
    if final < current:
        return f"remove {_n(current - final)}: {current} → {final}"
    return f"keep {_n(current)}"


def _failed(d: Decision, missing: Dict[str, str], lasting: bool = False) -> str:
    """What went wrong with the failed triggers, as one clause."""
    by = {t.name: t.says for t in d.scaler.triggers}
    empty = [by.get(n, n) for n, why in missing.items() if why == "no value"]
    other = [f"{by.get(n, n)} ({why})" for n, why in missing.items() if why != "no value"]
    parts = []
    if empty:
        parts.append(f"Prometheus {'has returned' if lasting else 'returned'} no value for "
                     f"{_list(empty)}")
    if other:
        parts.append(f"the query for {_list(other)} {'has failed' if lasting else 'failed'}")
    return _cap("; ".join(parts))


def _fallback_size(d: Decision) -> str:
    s = d.scaler
    return {"static": _n(s.fallback_replicas),
            "currentReplicas": "the current size",
            "currentReplicasIfHigher": f"{_n(s.fallback_replicas)}, or the current size if "
                                       f"larger",
            "currentReplicasIfLower": f"{_n(s.fallback_replicas)}, or the current size if "
                                      f"smaller"}[s.fallback_behavior]


def _demand(d: Decision, current: int) -> List[str]:
    """What the signals ask for, and which one decides."""
    now, s = d.now, d.scaler
    ask = now.ask
    labels = s.terms if s.formula else [t.says for t in s.triggers]
    asks = now.terms
    if ask is None:
        return []
    if ask <= 0 and all((a or 0) <= 0 for a in asks):
        out = ["Every signal reads zero: no load reaches this role."]
        if d.final == hpa_min(s):
            out.append(f"The configuration keeps at least {_n(hpa_min(s))}.")
        return out
    win = max(range(len(asks)), key=lambda i: asks[i] if asks[i] is not None else -1) \
        if asks else None
    role = _cap(s.name)
    why = f" for {labels[win]}" if win is not None and win < len(labels) else ""
    if now.held and d.final == current and now.metric is not None:
        more = now.metric > now.target * current
        tol = s.tolerance_up if more else s.tolerance_down
        out = [f"{role} needs a little {'more' if more else 'less'} than the current "
               f"{_n(current)}{why}, but the difference is too small to act on: the HPA "
               f"ignores changes within {tol * 100:g} percent."]
    elif ask > s.max_replicas:
        out = [f"{role} needs {_n(ask)}{why} but is capped at {s.max_replicas}."]
    elif ask > current:
        out = [f"{role} needs {_n(ask)}{why}, more than the current {current}."]
    elif ask < current:
        out = [f"{role} needs only {_n(ask)}{why}, fewer than the current {current}."]
    else:
        out = [f"{role} needs the current {_n(current)}{why}."]
    others = [a for i, a in enumerate(asks) if i != win and a is not None]
    if others:
        top = max(others)
        out.append("The other signals ask for as many." if top >= ask else
                   f"The other signals ask for {top} or fewer.")
    if ask < hpa_min(s) and d.final == hpa_min(s):
        out.append(f"The configuration keeps at least {_n(hpa_min(s))}.")
    return out


def _stabilization(d: Decision, current: int) -> List[str]:
    s, t = d.scaler, d.now.t
    stab = d.stage.get("stabilized", current)
    if d.limited_by == "stabilization-up":
        since = t
        for ts, r in reversed(d.recs):
            if r <= current:
                break
            since = ts
        out = [f"The signals have asked for more than {current} for only {duration(t - since)}, "
               f"and this configuration adds replicas only after "
               f"{duration(s.scale_up.window)} of sustained demand."]
        if stab > current:
            out.append(f"Over that time they never asked for fewer than {stab}, "
                       f"so it grows to {stab} now.")
        return out
    if d.limited_by == "stabilization-down":
        win = s.scale_down.window
        last = max((ts for ts, r in d.recs if r >= stab and ts > t - win), default=t)
        when = "just now" if t - last < 1 else f"{duration(t - last)} ago"
        out = [f"The signals asked for {_n(stab)} {when}, and this configuration removes "
               f"replicas only after {duration(win)} of lower demand."]
        if stab < current:
            out.append(f"Over that time they never asked for more than {stab}, "
                       f"so it shrinks to {stab} now.")
        return out
    return []


def _error(d: Decision) -> List[str]:
    s, now = d.scaler, d.now
    if now.bad_formula:
        return ["The formula has no finite value for the current signals, so KEDA reports "
                "an error and the HPA keeps the current size."]
    out = [_failed(d, now.missing) + "."]
    if s.formula:
        out.append("KEDA cannot compute the formula while a signal is missing, so the HPA "
                   "keeps the current size.")
    else:
        out.append("The HPA does not remove replicas while a signal is missing, and the other "
                   "signals ask for no more.")
    if s.fallback:
        left = s.fallback_failures + 1 - now.failures
        out.append(f"After {left} more failed read{'s' if left != 1 else ''}, KEDA falls back "
                   f"to {_fallback_size(d)}.")
    return out


def explain(d: Decision) -> Explanation:
    s, now = d.scaler, d.now
    current = now.current
    final = d.final
    r: List[str] = []
    lb = d.limited_by
    if lb == "zero":
        r.append(f"Every signal has been idle for {duration(d.idle_for)}, so KEDA scales "
                 f"this role to zero." if current else
                 "Every signal is idle, so KEDA keeps this role at zero.")
    elif lb == "current-above-max":
        r.append(f"The Deployment runs more replicas than the maximum of {s.max_replicas}, "
                 f"so the HPA brings it down to the maximum.")
    elif lb == "current-below-min":
        r.append(f"The Deployment runs fewer replicas than the minimum of {hpa_min(s)}, "
                 f"so the HPA brings it up to the minimum.")
    elif lb == "error":
        r += _error(d)
    else:
        if now.fallback:
            gone = now.failures * HPA_SYNC
            span = ("at least " if gone >= lookback(s) - HPA_SYNC else "") + duration(gone)
            r.append(f"{_failed(d, now.missing, lasting=True)} for {span}, so KEDA's fallback applies: "
                     f"{_fallback_size(d)}.")
        else:
            if now.missing:
                r.append(_failed(d, now.missing) + "; the HPA goes on with the other signals.")
            r += _demand(d, current)
        r += _stabilization(d, current)
        if lb in ("rate-up", "rate-down"):
            moved = abs(final - current)
            if moved:
                r.append(f"This configuration {d.rate_policy}, so it "
                         f"{'adds' if lb == 'rate-up' else 'removes'} {_n(moved)} now.")
            else:
                r.append(f"This configuration {d.rate_policy}, and it has used that "
                         f"allowance, so it waits.")
    if final == current and not r:
        r.append("Nothing asks for a change.")
    return Explanation(role=s.name, current=current, final=final,
                       headline=headline(current, final), reasons=r)

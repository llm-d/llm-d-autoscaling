"""Tuning advice for a scaler's KEDA configuration, from what its replay did over a range.

Each item names a setting, says what the range showed (how long replicas were held back
or kept, how long attainment missed the target, the GPUs at stake) and proposes a value.
Its `set` is the override that tries it, when the setting is a lone template parameter.

  bounds       a lower minimum when the signals never reached it; a higher maximum when
               they asked for more
  scale-up     a shorter scale-up window, or larger steps, when they held back replicas
               the signals asked for while attainment missed the target
  scale-down   a shorter scale-down window when it kept replicas the signals no longer
               asked for and attainment never missed; a longer one when the
               recommendation kept changing direction
  capacity     a capacity parameter that pods do not hold (attainment missed while the
               configuration found the replicas enough), from the load per replica at
               which attainment still met the target

The replay starts from the Deployment's real size at each point, so "held back" is what
the configuration would have done then, not a simulation of another history.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

from .engine import Decision, duration, hpa_min
from .template import Scaler

CATEGORIES = {"lower-min": "Bounds", "raise-max": "Bounds", "scale-up-window": "Scaling up",
              "scale-up-step": "Scaling up", "scale-down-window": "Scaling down",
              "capacity": "Capacity"}
MIN_SPAN = 600          # seconds of signals the advice needs
MIN_EVIDENCE = 120      # seconds of a pattern before it counts


def _n(k: int, unit: str = "replica") -> str:
    return f"{k:g} {unit}{'s' if k != 1 else ''}"


def _round(v: float) -> float:
    """Two significant digits, so a proposal does not read as more exact than it is."""
    if v <= 0:
        return v
    mag = 10 ** (math.floor(math.log10(v)) - 1)
    return round(v / mag) * mag


def _minutes(sec: float) -> int:
    return max(60, int(round(sec / 60)) * 60)


def advise(s: Scaler, params: Dict[str, str], values: Dict[str, str],
           decisions: List[Decision], asked: List[Optional[int]],
           ready: List[Optional[int]], loads: List[Optional[float]],
           attainment: Optional[List[Optional[float]]], target: Optional[float],
           slo_says: str, step: int, gpus: int, live: bool, span: float) -> List[dict]:
    vals = [a for a in asked if a is not None]
    if len(vals) * step < MIN_SPAN:
        return []
    over = "the last " + duration(span) if live else "this range"
    unit = "GPU" if gpus else "replica"
    per = gpus or 1
    missed = [attainment is not None and target is not None and attainment[i] is not None
              and attainment[i] < target for i in range(len(decisions))]
    known = attainment is not None and any(v is not None for v in attainment)
    out: List[dict] = []

    def item(kind, title, text, key=None, value=None, name=None):
        name = name or (params.get(key) if key else None)
        out.append({"kind": kind, "category": CATEGORIES[kind], "title": title, "text": text,
                    "set": {name: f"{value:g}"} if name and value is not None else None})

    # Bounds.
    peak = max(vals)
    if s.min_replicas > 1 and peak < hpa_min(s):
        lower = max(1, peak)
        asked_for = (f"never asked for more than {_n(peak)}" if peak else
                     "never asked for any replica")
        item("lower-min", f"Lower the minimum to {lower}",
             f"Over {over}, the signals {asked_for}, fewer than the minimum of "
             f"{s.min_replicas}. Lowering the minimum to {lower} would free "
             f"{_n((s.min_replicas - lower) * per, unit)}. Keep the minimum if it is there "
             f"on purpose, for example as headroom for cold sessions or a sudden burst.",
             "min", lower)
    above = [a for a in vals if a > s.max_replicas]
    if above:
        top = max(above)
        item("raise-max", f"Raise the maximum to {top}",
             f"{'Throughout' if len(above) == len(vals) else 'For ' + duration(len(above) * step) + ' of'} "
             f"{over}, the signals asked for more than "
             f"the maximum of {s.max_replicas}, up to {top}. Raising the maximum to {top} "
             f"would take up to {_n((top - s.max_replicas) * per, unit)} more. While the "
             f"role is capped, the SLO is at risk.", "max", top)

    # Scale-up: the window or the rate policy held back replicas while attainment missed.
    held_up = [d.limited_by == "stabilization-up" for d in decisions]
    held_rate = [d.limited_by == "rate-up" for d in decisions]
    w = s.scale_up.window
    t_up = sum(held_up) * step
    bad_up = sum(h and m for h, m in zip(held_up, missed)) * step
    if w >= 120 and t_up >= MIN_EVIDENCE and bad_up >= MIN_EVIDENCE:
        new = _minutes(w / 2)
        item("scale-up-window", f"Shorten the scale-up window to {duration(new)}",
             f"Over {over}, the {duration(w)} scale-up window held back replicas the signals "
             f"asked for during {duration(t_up)}, and {slo_says} attainment was below the "
             f"target for {duration(bad_up)} of that time. A {duration(new)} window adds them "
             f"sooner, at the cost of reacting to shorter bursts.", "scaleUpWindow", new)
    pods = next((p for p in s.scale_up.policies if p.type == "Pods"), None)
    bad_rate = sum(h and m for h, m in zip(held_rate, missed)) * step
    if pods and bad_rate >= MIN_EVIDENCE:
        item("scale-up-step", f"Add up to {2 * pods.value} replicas per step",
             f"Over {over}, the rate policy, which adds at most {_n(pods.value)} every "
             f"{duration(pods.period)}, held back replicas for {duration(sum(held_rate) * step)}, "
             f"and {slo_says} attainment was below the target for {duration(bad_rate)} of that "
             f"time. Allowing {2 * pods.value} per step reaches the size the signals ask for "
             f"sooner.", "scaleUpPods", 2 * pods.value)

    # Scale-down: flapping first, since it argues the other way.
    rec = [d.final for d in decisions]
    moves = [b - a for a, b in zip(rec, rec[1:]) if b != a]
    turns = sum(1 for a, b in zip(moves, moves[1:]) if (a > 0) != (b > 0))
    per_hour = turns * 3600 / max(span, 1)
    wd = s.scale_down.window
    if turns >= 3 and per_hour > 4:
        new = _minutes(max(2 * wd, 300))
        item("scale-down-window", f"Lengthen the scale-down window to {duration(new)}",
             f"Over {over}, the recommendation changed direction {turns} times. Each change "
             f"starts or stops pods, which takes minutes and can cost a session's prefix "
             f"cache. A {duration(new)} scale-down window keeps replicas through short dips.",
             "scaleDownWindow", new)
    else:
        held = [d.limited_by == "stabilization-down" for d in decisions]
        kept = sum(max(0, d.final - max(d.stage.get("desired", d.final), hpa_min(s)))
                   for d, h in zip(decisions, held) if h) * step
        total = sum(d.now.current for d in decisions) * step
        if wd >= 120 and kept >= MIN_EVIDENCE and total and kept >= 0.1 * total \
                and known and not any(missed):
            new = _minutes(wd / 2)
            item("scale-down-window", f"Shorten the scale-down window to {duration(new)}",
                 f"Over {over}, the {duration(wd)} scale-down window kept replicas the "
                 f"signals no longer asked for, about {round(kept * per / 3600, 1):g} "
                 f"{unit}-hours, and {slo_says} attainment never fell below the target. A "
                 f"{duration(new)} window frees them sooner; it may remove replicas that a "
                 f"returning burst then has to wait for.", "scaleDownWindow", new)

    # Capacity: does a replica hold what the configuration sizes it to? Look at the points
    # where attainment missed although the signals asked for no more than the current size.
    cap = s.capacity
    if cap and known and target is not None:
        try:
            now_v = float(values.get(cap.parameter, "nan"))
        except ValueError:
            now_v = math.nan
        load = {i: loads[i] / ready[i] for i in range(len(decisions))
                if loads[i] is not None and ready[i] and attainment[i] is not None}
        blind = [i for i in load if missed[i] and asked[i] is not None
                 and asked[i] <= decisions[i].now.current]
        if math.isfinite(now_v) and len(blind) * step >= MIN_EVIDENCE:
            misses = sorted(load[i] for i in blind)
            worst = misses[len(misses) // 4]                # a low miss, not an outlier
            held = [x for i, x in load.items() if not missed[i] and x < worst]
            proposal = _round(max(held) / cap.scale) if held else None
            if proposal and proposal < now_v:
                item("capacity", f"Lower {cap.parameter} to {proposal:g}",
                     f"For {duration(len(blind) * step)} of {over}, {slo_says} attainment was "
                     f"below the target while the configuration found the replicas enough: "
                     f"each pod is sized to more load than it holds within the SLO. "
                     f"Attainment met the target at up to {_round(max(held)):g} per pod and "
                     f"missed it from about {_round(worst):g}. Lowering {cap.parameter} to "
                     f"{proposal:g} adds replicas before that point.",
                     name=cap.parameter, value=proposal)
                out[-1]["evidence"] = {"parameter": cap.parameter, "held": _round(max(held)),
                                       "missed": _round(worst), "proposal": proposal}
    return out

"""Tuning advice for a scaler's KEDA configuration, from what it does now.

Advice reads only the latest decision and the latest attainment, never a pattern over the
range: what the configuration does at this moment, and whether the SLO holds now. Each item
names a setting, says what holds now and proposes a value. Its `set` is the override that
tries it, when the setting is a lone template parameter.

  lower-min          the signals ask for fewer replicas than the minimum
  raise-max          they ask for more than the maximum
  scale-up-window    the scale-up window holds back replicas they ask for, and attainment
                     is below the target
  scale-up-step      the rate policy holds them back, and attainment is below the target
  scale-down-window  the scale-down window keeps replicas they no longer ask for, and
                     attainment meets the target
  capacity           attainment is below the target although they ask for no more than
                     the current size: each pod holds less than the configuration assumes
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

from .engine import Decision, duration, hpa_min
from .template import Scaler

CATEGORIES = {"lower-min": "Bounds", "raise-max": "Bounds", "scale-up-window": "Scaling up",
              "scale-up-step": "Scaling up", "scale-down-window": "Scaling down",
              "capacity": "Capacity"}


def _n(k: float, unit: str = "replica") -> str:
    return f"{k:g} {unit}{'s' if k != 1 else ''}"


def _sig(v: float) -> float:
    """Two significant digits, so a figure does not read as more exact than it is."""
    if v <= 0:
        return v
    mag = 10 ** (math.floor(math.log10(v)) - 1)
    return round(v / mag) * mag


def _minutes(sec: float) -> int:
    return max(60, int(round(sec / 60)) * 60)


def advise(s: Scaler, params: Dict[str, str], values: Dict[str, str], d: Decision,
           asked: Optional[int], ready: Optional[int], load: Optional[float],
           attainment: Optional[float], target: Optional[float], slo_says: str,
           gpus: int) -> List[dict]:
    """Advice from the decision now. `attainment` is the role's latest attainment, or None
    when it has none."""
    if asked is None or d.limited_by in ("error", "zero"):
        return []
    unit = "GPU" if gpus else "replica"
    per = gpus or 1
    current = d.now.current
    missing = attainment is not None and target is not None and attainment < target
    meets = attainment is not None and target is not None and attainment >= target
    out: List[dict] = []

    def item(kind, title, text, key=None, value=None):
        name = params.get(key) if key else None
        out.append({"kind": kind, "category": CATEGORIES[kind], "title": title, "text": text,
                    "set": {name: f"{value:g}"} if name and value is not None else None})

    if d.bound == "min" and s.min_replicas > 1:
        lower = max(1, asked)
        item("lower-min", f"Lower the minimum to {lower}",
             f"The signals ask for {_n(max(asked, 0))} now, fewer than the minimum of "
             f"{s.min_replicas}. Lowering the minimum to {lower} would free "
             f"{_n((s.min_replicas - lower) * per, unit)}. Keep the minimum if it is there on "
             f"purpose, for example as headroom for cold sessions or a sudden burst.",
             "min", lower)
    if d.bound == "max":
        item("raise-max", f"Raise the maximum to {asked}",
             f"The signals ask for {_n(asked)} now, above the maximum of {s.max_replicas}. "
             f"Raising the maximum to {asked} would take "
             f"{_n((asked - s.max_replicas) * per, unit)} more. While the role is capped, the "
             f"SLO is at risk.", "max", asked)

    w = s.scale_up.window
    if d.limited_by == "stabilization-up" and missing and w >= 120:
        new = _minutes(w / 2)
        item("scale-up-window", f"Shorten the scale-up window to {duration(new)}",
             f"Now, the {duration(w)} scale-up window holds back replicas the signals ask "
             f"for, and {slo_says} attainment is below the target. A {duration(new)} window "
             f"adds them sooner, at the cost of reacting to shorter bursts.",
             "scaleUpWindow", new)
    pods = next((p for p in s.scale_up.policies if p.type == "Pods"), None)
    if d.limited_by == "rate-up" and missing and pods:
        item("scale-up-step", f"Add up to {2 * pods.value} replicas per step",
             f"Now, the rate policy, which adds at most {_n(pods.value)} every "
             f"{duration(pods.period)}, holds back replicas the signals ask for, and "
             f"{slo_says} attainment is below the target. Allowing {2 * pods.value} per step "
             f"reaches the size they ask for sooner.", "scaleUpPods", 2 * pods.value)

    wd = s.scale_down.window
    if d.limited_by == "stabilization-down" and meets and wd >= 120:
        kept = d.final - max(d.stage.get("desired", d.final), hpa_min(s))
        if kept > 0:
            new = _minutes(wd / 2)
            item("scale-down-window", f"Shorten the scale-down window to {duration(new)}",
                 f"Now, the {duration(wd)} scale-down window keeps {_n(kept)} the signals no "
                 f"longer ask for, and {slo_says} attainment meets the target. A "
                 f"{duration(new)} window frees them sooner; it may remove replicas that a "
                 f"returning burst then has to wait for.", "scaleDownWindow", new)

    cap = s.capacity
    # A ceiling (cap.peak) is not judged by the SLO: missing it says nothing about how much
    # a pod computes.
    if cap and cap.load and missing and asked <= current and ready and ready >= current \
            and load is not None:
        try:
            sized = float(values.get(cap.parameter, "nan"))
        except ValueError:
            sized = math.nan
        per_pod = load / ready
        if math.isfinite(sized) and per_pod / cap.scale < sized:
            ceiling = _sig(per_pod / cap.scale)
            item("capacity", f"Lower {cap.parameter} below {ceiling:g}",
                 f"Now, {slo_says} attainment is below the target although the signals ask "
                 f"for no more than the current {_n(current)}: each pod holds less within "
                 f"the SLO than the configuration assumes. The pods carry about "
                 f"{_sig(per_pod):g} each now and miss the target, so {cap.parameter}, "
                 f"{sized:g} today, must come down below {ceiling:g} for the configuration to "
                 f"add replicas at this load.")
    return out

"""How a template's calibrated capacity fares against the range's own data.

A scaler's `tuning.capacity` names the parameter that sets what one replica holds (for
example decode.concurrency), the trigger that measures the role's load, and the SLO that load
must keep. Each point of the range pairs the load each Ready replica carried with that
SLO's attainment then. Sorted by load, the points show where attainment starts to miss
the target, which is the knee the data shows; the verdict compares it with the parameter.

  too-high      misses begin below the load each replica is sized to
  tight         misses begin between that load and the parameter
  agrees        misses begin at or above the parameter
  conservative  no misses, at loads above the parameter
  unproven      no misses, past the sized load but short of the parameter
  untested      no misses, and never loaded to the sized load
  no-data       too few points with both a load and an attainment

A ceiling, such as prefill.knee (the prompt tokens per second one prefill pod can
compute), names a `peak` query instead: the advisor reports the highest rate any pod
reached over a long lookback, not where an SLO starts to miss.

  low           a pod computed more than the parameter
  agrees        the highest rate is within PEAK_TOLERANCE of the parameter
  unproven      every pod stayed below it: never pushed to the ceiling, or it is too high
  no-data       no pod has a rate in the lookback
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

from .template import Capacity

BINS = 12
MIN_PER_BIN = 3
MIN_POINTS = 20          # 5 minutes at the 15 s grid
PEAK_TOLERANCE = 0.05
PEAK_STEP = "1m"         # the subquery's resolution, and the shortest rate window it shows


def _sig(v: float) -> float:
    """Three significant digits."""
    if v <= 0 or not math.isfinite(v):
        return v
    mag = 10 ** (math.floor(math.log10(v)) - 2)
    return round(v / mag) * mag


def _f(v: float) -> str:
    v = _sig(v)
    return f"{v:,.0f}" if v >= 100 else f"{v:g}"


def assess(cap: Capacity, values: Dict[str, str], slo_says: str, target: float,
           times: List[float], loads: List[Optional[float]], ready: List[Optional[int]],
           attainment: List[Optional[float]], per: str = "replica") -> Optional[dict]:
    """The calibration verdict for one scaler, or None when its parameter has no number."""
    try:
        param = float(values.get(cap.parameter, "nan"))
    except ValueError:
        return None
    if not math.isfinite(param) or param <= 0:
        return None
    sized = param * cap.scale
    unit = f" {cap.unit}" if cap.unit else ""
    points = []
    for t, load, r, a in zip(times, loads, ready, attainment):
        if load is None or a is None or not math.isfinite(load) or load < 0:
            continue
        if not r:
            continue
        points.append([t, load / r, a])
    out = {"parameter": cap.parameter, "value": param, "scale": cap.scale, "sized": sized,
           "unit": cap.unit, "per": per, "slo": cap.slo, "says": slo_says,
           "target": target, "points": points, "knee": None, "heldUpTo": None,
           "verdict": None, "title": "", "text": "", "set": None}
    pv = f"{cap.parameter} {param:,.0f}" if param >= 100 else f"{cap.parameter} {param:g}"
    where = pv + (f" times {cap.scale:g}" if cap.scale != 1 else "")
    if len(points) < MIN_POINTS:
        out.update(verdict="no-data", title="Not enough data",
                   text=f"Fewer than {MIN_POINTS} points of the range have both a load and "
                        f"{slo_says} attainment, so they cannot judge {where}.")
        return out
    top = max(p[1] for p in points)
    width = top / BINS if top > 0 else 1.0
    bins: List[List[List[float]]] = [[] for _ in range(BINS)]
    for _, x, a in points:
        bins[min(BINS - 1, int(x / width))].append([x, a])
    # (lowest load, highest load, median attainment) of each bin with enough points.
    rows = [(min(p[0] for p in b), max(p[0] for p in b), sorted(p[1] for p in b)[len(b) // 2])
            for b in bins if len(b) >= MIN_PER_BIN]
    first_miss = next((r for r in rows if r[2] < target), None)
    below = [r for r in rows if r[2] >= target and (first_miss is None or r[0] < first_miss[0])]
    held = below[-1][1] if below else None
    out["heldUpTo"] = held
    pct = f"{target * 100:g} percent"
    if first_miss is not None:
        knee = first_miss[0]
        out["knee"] = knee
        missed = (f"{slo_says[:1].upper() + slo_says[1:]} attainment falls below the {pct} "
                  f"target from about {_f(knee)}{unit} per {per}")
        if held is None:
            # No load in the range met the target: the knee is there or lower.
            missed = (f"{slo_says[:1].upper() + slo_says[1:]} attainment is below the {pct} "
                      f"target at every load the range shows, from about {_f(knee)}{unit} "
                      f"per {per}, so the knee is there or lower")
        if knee < sized:
            out.update(verdict="too-high", title=f"{cap.parameter} is too high for this data",
                       text=f"{missed}, below the {_f(sized)} the configuration sizes each "
                            f"{per} to ({where}). The pods hold less within the SLO than "
                            f"calibrated, so the configuration adds replicas too late. Try "
                            f"{cap.parameter} at about {_f(knee)}, where the misses begin"
                            + (", or lower" if held is None else "") + ".",
                       set={cap.parameter: f"{_sig(knee):g}"})
        elif knee < param:
            out.update(verdict="tight", title=f"{cap.parameter} is a little high",
                       text=f"{missed}, above the {_f(sized)} each {per} is sized to but "
                            f"below {pv}. The headroom covers it at this "
                            f"load. A {cap.parameter} of about {_f(knee)} would match where "
                            f"the misses begin.",
                       set={cap.parameter: f"{_sig(knee):g}"})
        else:
            out.update(verdict="agrees", title="The data agrees with the calibration",
                       text=f"{missed}, at or above {pv}"
                            + (f", and meets it up to about {_f(held)}{unit}" if held else "")
                            + ". The calibration holds for this workload.")
        return out
    if top >= param:
        out.update(verdict="conservative", title=f"{cap.parameter} may be conservative",
                   text=f"{slo_says[:1].upper() + slo_says[1:]} attainment met the {pct} "
                        f"target at every load, up to about {_f(top)}{unit} per {per}, above "
                        f"{pv}. The pods hold more within the SLO than "
                        f"calibrated; a {cap.parameter} of at least {_f(top)} fits this data.",
                   set={cap.parameter: f"{_sig(top):g}"})
    elif top >= sized:
        out.update(verdict="unproven", title="Consistent so far",
                   text=f"{slo_says[:1].upper() + slo_says[1:]} attainment met the {pct} "
                        f"target at every load, up to about {_f(top)}{unit} per {per}, past "
                        f"the {_f(sized)} each {per} is sized to. The range never reached "
                        f"{pv}, so it cannot confirm the value itself.")
    else:
        out.update(verdict="untested", title="Not loaded enough to judge",
                   text=f"The pods carried at most about {_f(top)}{unit} per {per}, below "
                        f"the {_f(sized)} each is sized to, and {slo_says} attainment met the "
                        f"{pct} target throughout. Pick a range with more load, such as a "
                        f"knee run, to judge {pv}.")
    return out


def peak_query(cap: Capacity) -> str:
    """Each pod's highest value of the capacity's `peak` query over its lookback."""
    return f"max_over_time(({cap.peak.strip()})[{cap.lookback}:{PEAK_STEP}])"


def peak(cap: Capacity, values: Dict[str, str], rows: List[dict],
         per: str = "replica") -> Optional[dict]:
    """The verdict on a ceiling, from the instant rows of peak_query(), one per pod. None
    when its parameter has no number."""
    try:
        param = float(values.get(cap.parameter, "nan"))
    except ValueError:
        return None
    if not math.isfinite(param) or param <= 0:
        return None
    pods = []
    for r in rows:
        try:
            v = float(r["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if math.isfinite(v) and v >= 0:
            # One label names the pod, or the group its pods add up to.
            m = r.get("metric") or {}
            pods.append({"pod": m.get("pod") or next(iter(m.values()), ""), "peak": v})
    pods.sort(key=lambda p: -p["peak"])
    sized = param * cap.scale
    unit = f" {cap.unit}" if cap.unit else ""
    who = "group" if per == "group" else "pod"
    pv = f"{cap.parameter} {param:,.0f}" if param >= 100 else f"{cap.parameter} {param:g}"
    out = {"kind": "peak", "parameter": cap.parameter, "value": param, "scale": cap.scale,
           "sized": sized, "unit": cap.unit, "per": per, "lookback": cap.lookback,
           "pods": pods, "peak": pods[0]["peak"] if pods else None,
           "pod": pods[0]["pod"] if pods else None,
           "verdict": None, "title": "", "text": "", "set": None}
    if not pods:
        out.update(verdict="no-data", title="No data",
                   text=f"No {who} has a rate in the last {cap.lookback}, so nothing shows how "
                        f"much one computes.")
        return out
    top, name = pods[0]["peak"], pods[0]["pod"]
    seen = (f"The most any {who} computed in the last {cap.lookback} is about {_f(top)}{unit}"
            + (f" ({name})" if name else ""))
    if top > param * (1 + PEAK_TOLERANCE):
        out.update(verdict="low", title=f"{cap.parameter} is lower than the pods computed",
                   text=f"{seen}, above {pv}. A {per} holds more than the configuration "
                        f"assumes, so it adds replicas early. Try {cap.parameter} at about "
                        f"{_f(top)}, or rerun the knee.",
                   set={cap.parameter: f"{_sig(top):g}"})
    elif top >= param * (1 - PEAK_TOLERANCE):
        out.update(verdict="agrees", title="The pods reached the calibrated ceiling",
                   text=f"{seen}, at {pv}. The calibration holds.")
    else:
        past = (f"past the {_f(sized)} each {per} is sized to"
                if top >= sized else f"short of the {_f(sized)} each {per} is sized to")
        out.update(verdict="unproven", title="Not pushed to the ceiling",
                   text=f"{seen}, below {pv} and {past}. Either no {per} was saturated in "
                        f"that time, or {cap.parameter} is too high; a knee run tells which.")
    return out

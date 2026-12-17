"""Why SLO attainment was below the target, and what should change.

Each point where a role's attainment missed the target gets one cause, the first that
holds at that point, in this order:

  signals      a trigger had no value, so the configuration could not size the role
  cold-start   replicas were requested but not Ready: pods were still starting
  not-applied  the configuration would set more replicas than the Deployment had
  capped       the signals asked for more than the maximum
  window       the scale-up stabilization window held back replicas the signals asked for
  rate         the scale-up rate policy held them back
  capacity     none of the above: the configuration found the replicas enough

Causes are added up over the range and ranked by time, the cause now first. Each says
what should change, which for a cold start is nothing in the KEDA configuration.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from .engine import Decision, duration
from .template import Scaler

MIN_EVIDENCE = 60       # seconds of a cause before it is reported


def _n(k: int) -> str:
    return f"{k} replica{'s' if k != 1 else ''}"


def _cause(s: Scaler, d: Decision, asked: Optional[int], actual: int,
           ready: Optional[int]) -> str:
    if d.now.missing or d.now.fallback or d.limited_by == "error":
        return "signals"
    if ready is not None and ready < actual:
        return "cold-start"
    if d.final > actual and actual < s.max_replicas:
        return "not-applied"
    if asked is not None and asked > s.max_replicas and d.final >= s.max_replicas:
        return "capped"
    if d.limited_by == "stabilization-up":
        return "window"
    if d.limited_by == "rate-up":
        return "rate"
    return "capacity"


def _f(v: float) -> str:
    return f"{v:,.0f}" if v >= 100 else f"{v:.2g}"


def _capacity_fix(s: Scaler, t: str, role: str, advice: Optional[dict],
                  cal: Optional[dict]) -> dict:
    """The capacity cause: the replicas were enough by the configuration, yet attainment
    missed. What to fix is the capacity the configuration assumes per replica, the
    scaler's tuning parameter, at a value from the range's data when it shows one."""
    found = (f"For {t}, the configuration found {role}'s replicas enough, but attainment "
             f"missed: each replica holds less load within the SLO than the configuration "
             f"assumes")
    cap = s.capacity
    if cap is None:
        return {"title": "Lower the capacity each replica is sized to",
                "text": found + ". Check first that the triggers measure all the work "
                        f"{role} does. If they do, lower the per-replica figure the "
                        "configuration divides the load by, so it adds replicas at a lower "
                        "load."}
    if cal and cal.get("verdict") in ("too-high", "tight") and cal.get("set"):
        return {"title": cal["title"], "text": found + ". " + cal["text"], "set": cal["set"]}
    if advice:
        return {"title": advice["title"], "text": advice["text"], "set": advice.get("set")}
    per = (cal or {}).get("per") or "replica"
    unit = f" {cap.unit}" if cap.unit else ""
    value = (cal or {}).get("value")
    target = (cal or {}).get("target")
    loads = sorted(p[1] for p in (cal or {}).get("points") or []
                   if target is not None and p[2] < target)
    text = found
    if value is not None:
        text += (f": {cap.parameter} is {_f(value)}" +
                 (f", so each {per} is sized to {_f(value * cap.scale)}{unit}"
                  if cap.scale != 1 else f"{unit} per {per}"))
    text += ". "
    if loads:
        at = loads[len(loads) // 2]
        below = at / cap.scale
        text += (f"At the misses, each {per} carried about {_f(at)}{unit} (the median). "
                 f"Lower {cap.parameter} below {_f(below)} so the configuration adds "
                 f"replicas before that load, then measure the knee with a knee run "
                 f"(benchmark/protocol/) to set it.")
        return {"title": f"Lower {cap.parameter} below {_f(below)}", "text": text}
    text += (f"Lower {cap.parameter}, and measure the knee with a knee run "
             f"(benchmark/protocol/) to set it. If the triggers miss part of {role}'s work, "
             f"fix them first: {cap.load} is the load {cap.parameter} sizes.")
    return {"title": f"Lower {cap.parameter}, or calibrate it", "text": text}


def startup(actual: List[int], ready: List[Optional[int]], step: int) -> List[float]:
    """Seconds from each increase of the requested replicas to Ready catching up."""
    out = []
    for i in range(1, len(actual)):
        if actual[i] <= actual[i - 1]:
            continue
        for j in range(i, len(actual)):
            if ready[j] is not None and ready[j] >= actual[i]:
                out.append((j - i + 1) * step)
                break
    return out


def _clock(t: float) -> str:
    return time.strftime("%H:%M", time.localtime(t))


def diagnose(s: Scaler, says: str, attainment: List[Optional[float]], target: float,
             decisions: List[Decision], asked: List[Optional[int]], actual: List[int],
             ready: List[Optional[int]], step: int, params: Dict[str, str],
             capacity: Optional[dict], live: bool, span: float, times: List[float],
             idle: bool = False, calibration: Optional[dict] = None,
             paused: Optional[str] = None) -> Optional[dict]:
    """None when attainment never missed the target over the range. `idle` says no work
    arrives at the role now, so past misses are not read as the state now. `capacity` is
    the tuning advice of that kind, if any, and `calibration` the range's verdict on the
    scaler's capacity parameter (calibrate.assess)."""
    miss = [i for i, a in enumerate(attainment) if a is not None and a < target]
    if not miss:
        return None
    causes: Dict[str, List[int]] = {}
    for i in miss:
        causes.setdefault(_cause(s, decisions[i], asked[i], actual[i], ready[i]), []).append(i)
    last = len(attainment) - 1
    latest = next((i for i in range(last, -1, -1) if attainment[i] is not None), None)
    now_cause = next((c for c, ix in causes.items() if latest in ix), None) \
        if live and latest is not None and latest in miss else None
    over = "the last " + duration(span) if live else "this range"
    role = s.name
    starts = startup(actual, ready, step)
    pct = f"{target * 100:g} percent"

    def item(cause: str, ix: List[int]) -> dict:
        # When it last held, so a past cause does not read as the state now.
        t = duration(len(ix) * step) + ("" if cause == now_cause else
                                         f", last at {_clock(times[ix[-1]])}")
        out = {"cause": cause, "last": times[ix[-1]], "seconds": len(ix) * step, "now": cause == now_cause,
               "set": None}
        if cause == "signals":
            out["title"] = "Fix the scaling signals"
            out["text"] = (f"For {t}, a scaling signal had no value, so the configuration "
                           f"could not size {role}: KEDA keeps the size, then falls back. "
                           f"Check the trigger queries and KEDA's access to Prometheus.")
        elif cause == "cold-start":
            took = sorted(starts)[len(starts) // 2] if starts else None
            out["title"] = "Nothing in the KEDA configuration: improve cold start"
            out["text"] = (f"For {t}, {role} had replicas requested but not Ready yet"
                           + (f": new pods took about {duration(took)} to start" if took
                              else "") +
                           f". Scaling earlier would not have helped once the pods were "
                           f"asked for. Shorten pod startup, for example by loading the "
                           f"model from a local cache or pre-pulling the image.")
        elif cause == "not-applied":
            top = max(decisions[i].final for i in ix)
            if paused:
                out["title"] = "KEDA is paused on this role"
                out["text"] = (f"For {t}, the configuration would have set {role} to up to "
                               f"{_n(top)}, but the workload did not grow: its ScaledObject is "
                               f"{paused}, so KEDA does not scale it. Remove the annotation "
                               f"to let KEDA act.")
            else:
                out["title"] = "Check that KEDA acts on the configuration"
                out["text"] = (f"For {t}, the configuration would have set {role} to up to "
                               f"{_n(top)}, but the workload did not grow. Check that the "
                               f"ScaledObject is Ready and not in fallback, for example because "
                               f"KEDA cannot read Prometheus with its own credentials.")
        elif cause == "capped":
            top = max(asked[i] for i in ix if asked[i] is not None)
            out["title"] = f"Raise the maximum to {top}"
            out["text"] = (f"For {t}, {role} was at its maximum of {_n(s.max_replicas)} "
                           f"while the signals asked for up to {top}.")
            if "max" in params:
                out["set"] = {params["max"]: str(top)}
        elif cause == "window":
            w = s.scale_up.window
            new = max(60, int(round(w / 2 / 60)) * 60)
            short = w > new                 # a window this short is already about a minute
            out["title"] = (f"Shorten the scale-up window to {duration(new)}" if short else
                            "The scale-up window held back replicas")
            out["text"] = (f"For {t}, the {duration(w)} scale-up window held back replicas "
                           f"the signals asked for.")
            if short and "scaleUpWindow" in params:
                out["set"] = {params["scaleUpWindow"]: str(new)}
        elif cause == "rate":
            pods = next((p for p in s.scale_up.policies if p.type == "Pods"), None)
            out["title"] = "Allow larger scale-up steps"
            out["text"] = (f"For {t}, the rate policy held back replicas the signals asked "
                           f"for" + (f": it adds at most {_n(pods.value)} every "
                                     f"{duration(pods.period)}." if pods else "."))
            if pods and "scaleUpPods" in params:
                out["set"] = {params["scaleUpPods"]: str(2 * pods.value)}
        else:
            out.update(_capacity_fix(s, t, role, capacity, calibration))
        return out

    items = sorted((item(c, ix) for c, ix in causes.items()
                    if len(ix) * step >= MIN_EVIDENCE or c == now_cause),
                   key=lambda x: (not x["now"], -x["seconds"]))
    below = duration(len(miss) * step)
    first = items[0] if items else None
    known = sum(a is not None for a in attainment)
    when = f"throughout {over}" if len(miss) == known else f"for {below} of {over}"
    summary = (f"{says[:1].upper() + says[1:]} attainment was below the {pct} target {when}"
               + (", and is now" if now_cause and len(miss) != known else
                  f", last at {_clock(times[miss[-1]])}" if not now_cause else "") + ".")
    if first:
        is_ = "is" if first["now"] else "was"
        are = "are" if first["now"] else "were"
        holds = "holds" if first["now"] else "held"
        summary += (" Now, " if first["now"] else " Mostly, ") + {
            "signals": f"a scaling signal {is_} missing",
            "cold-start": f"new {role} pods {are} still starting",
            "not-applied": (f"KEDA {'is' if first['now'] else 'was'} paused on {role}"
                            if paused else
                            f"KEDA {'does' if first['now'] else 'did'} not act on the "
                            f"configuration"),
            "capped": f"{role} {is_} held at its maximum",
            "window": f"the scale-up window {holds} back replicas",
            "rate": f"the rate policy {holds} back replicas",
            "capacity": f"{role}'s pods {'hold' if first['now'] else 'held'} less than the "
                        f"configuration assumes",
        }[first["cause"]] + "."
    if idle and not now_cause:
        summary += (f" No work arrives at {role} now: the misses came while the load was "
                    f"running.")
    return {"seconds": len(miss) * step, "now": bool(now_cause), "summary": summary,
            "causes": items}

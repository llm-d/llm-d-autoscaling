"""Live demand against what the replicas can carry, now and with one replica more or fewer,
from uncached-concurrency(-fc)'s own parameters and signals, for the dashboard's Throughput chart.

  prefill: demand = offered x comp / done (the uncached prompt work the router sends to prefill);
           capacity per group = prefill.target x prefill.knee
  decode:  demand = conc (the requests running and waiting on decode);
           capacity per group = decode.concurrency
What the replicas carry = Ready replicas x capacity per group. Other templates get nothing.
"""
import math
from typing import Dict, List, Optional

TEMPLATES = ("uncached-concurrency", "uncached-concurrency-fc")


def _num(v):
    return v if isinstance(v, (int, float)) and math.isfinite(v) else None


def _val(d: dict, name: str) -> Optional[float]:
    for v in d.get("values") or []:
        if v["name"] == name:
            try:
                return float(v["value"])
            except (TypeError, ValueError):
                return None
    return None


def _demand(role: dict) -> Optional[List[Optional[float]]]:
    S = {s["name"]: s["values"] for s in role.get("signals") or []}
    if role["name"] == "prefill" and all(k in S for k in ("offered", "comp", "done")):
        out = []
        for o, c, dn in zip(S["offered"], S["comp"], S["done"]):
            o, c, dn = _num(o), _num(c), _num(dn)
            out.append(o * min(1.0, c / dn) if o is not None and c is not None and dn else c)
        return out
    if role["name"] == "decode" and "conc" in S:
        return [_num(v) for v in S["conc"]]
    return None


def attach(d: dict) -> Optional[Dict[str, dict]]:
    if (d.get("template") or {}).get("name") not in TEMPLATES:
        return None
    caps = {"prefill": ((_val(d, "prefill.target") or 0) * (_val(d, "prefill.knee") or 0), "computed prompt tok/s",
                        "prefill.target × prefill.knee"),
            "decode": (_val(d, "decode.concurrency") or 0, "requests in progress", "decode.concurrency")}
    out = {}
    for role in d.get("roles") or []:
        name = role["name"]
        cap, unit, src = caps.get(name, (0, "", ""))
        demand = _demand(role)
        if not cap or demand is None:
            continue
        ready = [r if r is not None else a for r, a in zip(role.get("ready_series") or role["actual"], role["actual"])]
        at = [r * cap if r is not None else None for r in ready]
        up = [min(role["max"], r + 1) * cap if r is not None else None for r in ready]
        down = [max(role["min"], r - 1) * cap if r is not None else None for r in ready]
        # In words, for the latest point and the range on screen.
        n = next((r for r in reversed(ready) if r is not None), None)
        now = next((v for v in reversed(demand) if v is not None), None)
        peak = max((v for v in demand if v is not None), default=None)
        fewest = None if peak is None else max(role["min"], math.ceil(peak / cap - 1e-9))
        out[name] = {"unit": unit, "capacity": cap, "source": src, "demand": demand, "atReady": at,
                     "plusOne": up, "minusOne": down, "readyNow": n, "demandNow": now, "peak": peak,
                     "fewestForPeak": fewest, "min": role["min"], "max": role["max"]}
    return out or None

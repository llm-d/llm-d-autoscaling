"""SLO attainment: the share of requests under a latency threshold, from a vLLM histogram.

The share is read from the histogram's cumulative buckets, interpolated linearly inside the
bucket the threshold falls in, the way histogram_quantile() interpolates.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

from .collect import range_rows
from .prom import Prom, PromError
from .template import SLOMetric


def share_under(buckets: List[Tuple[float, float]], threshold: float) -> Optional[float]:
    """The share of observations at or under `threshold`, from cumulative (le, count)
    buckets. None when there are no observations."""
    bs = sorted(buckets)
    if len(bs) < 2 or not math.isinf(bs[-1][0]):
        return None             # without a finite bucket, nothing places an observation
    total = bs[-1][1]
    if not total or total <= 0 or math.isnan(total):
        return None
    lo_le, lo_n = 0.0, 0.0
    for le, n in bs:
        if math.isinf(le):
            return min(1.0, max(0.0, lo_n / total))
        if threshold <= le:
            frac = (threshold - lo_le) / (le - lo_le) if le > lo_le else 1.0
            return min(1.0, max(0.0, (lo_n + (n - lo_n) * frac) / total))
        lo_le, lo_n = le, n
    return None


def query(m: SLOMetric) -> str:
    return (f"sum by (le) (rate({m.histogram}_bucket{{{m.selector}}}[{m.window}]))")


def series(prom: Prom, m: SLOMetric, times: List[float], step: int) -> List[Optional[float]]:
    """Attainment at each time; None where no request finished in the rate window."""
    try:
        rows = range_rows(prom, query(m), times, step)
    except PromError:
        return [None] * len(times)
    by_t: Dict[int, List[Tuple[float, float]]] = {}
    for r in rows:
        try:
            le = float(r.get("metric", {}).get("le", "nan"))
        except ValueError:
            continue
        if math.isnan(le):
            continue
        for t, v in r.get("values", []):
            by_t.setdefault(int(round(float(t))), []).append((le, float(v)))
    return [share_under(by_t.get(int(round(t)), []), m.threshold) for t in times]

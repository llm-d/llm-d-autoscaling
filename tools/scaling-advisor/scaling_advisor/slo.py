"""SLO attainment, the share of requests under a latency threshold, and latency
distributions, from Prometheus histograms.

Both read the histogram's cumulative buckets and interpolate linearly inside a bucket, the
way histogram_quantile() does.
"""
from __future__ import annotations

import dataclasses
import math
from typing import Dict, List, Optional, Tuple

from .collect import range_rows
from .prom import Prom, PromError
from .template import SLOMetric, SLOs


FLOW_CONTROL_QUEUE = "llm_d_epp_flow_control_request_queue_duration_seconds"


def peak_metric(slos: Optional[SLOs]) -> Optional[SLOMetric]:
    """Find a scoped prefill queue-time histogram for the knee gate."""
    return next((m for m in slos.metrics if m.role == "prefill"
                 and m.histogram == "vllm:request_queue_time_seconds"
                 and m.threshold is not None
                 and m.selector.strip()), None) if slos else None


def flow_control_metric(slos: Optional[SLOs]) -> Optional[SLOMetric]:
    """Find the Flow Control queue-time histogram for the knee gate."""
    return next((m for m in slos.metrics
                 if m.histogram == FLOW_CONTROL_QUEUE
                 and m.threshold is not None), None) if slos else None


def share_under(buckets: List[Tuple[float, float]], threshold: float) -> Optional[float]:
    """The share of observations at or under `threshold`, from cumulative (le, count)
    buckets. None when there are no observations."""
    bs = sorted(buckets)
    if len(bs) < 2 or not math.isinf(bs[-1][0]):
        return None             # without a finite bucket, nothing places an observation
    total = bs[-1][1]
    if total <= 0:
        return None
    previous = 0.0
    for _, count in bs:
        if not math.isfinite(count) or count < previous:
            return None
        previous = count
    lo_le, lo_n = 0.0, 0.0
    for le, n in bs:
        if math.isinf(le):
            return min(1.0, max(0.0, lo_n / total))
        if threshold <= le:
            frac = (threshold - lo_le) / (le - lo_le) if le > lo_le else 1.0
            return min(1.0, max(0.0, (lo_n + (n - lo_n) * frac) / total))
        lo_le, lo_n = le, n
    return None


def quantile(buckets: List[Tuple[float, float]], q: float) -> Optional[float]:
    """The `q` quantile of cumulative (le, count) buckets, as histogram_quantile() computes
    it: the upper bound of the last finite bucket when it falls in the +Inf one. None when
    there are no observations."""
    bs = sorted(buckets)
    if len(bs) < 2 or not math.isinf(bs[-1][0]):
        return None
    total = bs[-1][1]
    if not total or total <= 0 or math.isnan(total):
        return None
    rank = q * total
    lo_le, lo_n = 0.0, 0.0
    for le, n in bs:
        if math.isinf(le):
            return lo_le
        if n >= rank:
            return lo_le + (le - lo_le) * ((rank - lo_n) / (n - lo_n) if n > lo_n else 1.0)
        lo_le, lo_n = le, n
    return None


QUANTILES = (0.5, 0.9, 0.99)


def query(m: SLOMetric) -> str:
    return (f"sum by (le) (rate({m.histogram}_bucket{{{m.selector}}}[{m.window}]))")


def peak_query(m: SLOMetric) -> str:
    """The metric's buckets over the knee gate's two minutes. Flow Control records a request
    it rejects with almost no wait, so those count only in the total, as misses."""
    if m.histogram != FLOW_CONTROL_QUEUE:
        return query(dataclasses.replace(m, window="2m"))
    bucket = f"{m.histogram}_bucket"
    return (f'sum by (le) (rate({bucket}{{{m.selector},outcome!~"Rejected.*"}}[2m]) '
            f'or rate({bucket}{{{m.selector},le="+Inf"}}[2m]))')


def series(prom: Prom, m: SLOMetric, times: List[float], step: int) -> List[Optional[float]]:
    """Attainment at each time; None where no request finished in the rate window."""
    by_t = _buckets(prom, m, times, step)
    return [share_under(by_t.get(int(round(t)), []), m.threshold) for t in times]


def at_peak(prom: Prom, m: SLOMetric, t: float) -> Tuple[bool, Optional[float]]:
    """Whether the histogram may have series over the two minutes ending at `t`, and its
    attainment then. A failed read does not show that there are none: (True, None)."""
    try:
        by_t = _read(prom, peak_query(m), [t], 60)
    except PromError:
        return True, None
    return bool(by_t), share_under(by_t.get(int(round(t)), []), m.threshold)


def quantiles(prom: Prom, m: SLOMetric, times: List[float], step: int,
              qs=QUANTILES) -> List[List[Optional[float]]]:
    """For each quantile in `qs`, its value at each time."""
    by_t = _buckets(prom, m, times, step)
    return [[quantile(by_t.get(int(round(t)), []), q) for t in times] for q in qs]


def _buckets(prom: Prom, m: SLOMetric, times: List[float],
             step: int) -> Dict[int, List[Tuple[float, float]]]:
    try:
        return _read(prom, query(m), times, step)
    except PromError:
        return {}


def _read(prom: Prom, expr: str, times: List[float],
          step: int) -> Dict[int, List[Tuple[float, float]]]:
    rows = range_rows(prom, expr, times, step)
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
    return by_t

"""Read a scaler's triggers and its Deployment's replicas from Prometheus, as History."""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

from .discover import Role, q
from .engine import HPA_SYNC, History, Missing, Sample, lookback
from .prom import Prom, PromError
from .template import Scaler

# Prometheus refuses a range query of more than 11,000 points per series.
MAX_POINTS = 10000


def grid(span: int, now: Optional[float] = None, step: int = HPA_SYNC) -> List[float]:
    end = math.floor((now if now is not None else time.time()) / step) * step
    n = span // step + 1
    return [end - (n - 1 - i) * step for i in range(n)]


def range_rows(prom: Prom, expr: str, times: List[float], step: int) -> List[dict]:
    """A range query over `times`, in chunks Prometheus accepts."""
    rows: List[dict] = []
    for a in range(0, len(times), MAX_POINTS):
        chunk = times[a:a + MAX_POINTS]
        rows += prom.query_range(expr, chunk[0], chunk[-1], step)
    return rows


def _series(prom: Prom, expr: str, times: List[float], step: int) -> List[Sample]:
    try:
        res = range_rows(prom, expr, times, step)
    except PromError as e:
        return [Missing(str(e).splitlines()[0][:120])] * len(times)
    by_t: Dict[int, List[float]] = {}
    for s in res:
        for t, v in s.get("values", []):
            by_t.setdefault(int(round(float(t))), []).append(float(v))
    out: List[Sample] = []
    for t in times:
        vs = by_t.get(int(round(t)), [])
        if not vs:
            out.append(None)
        elif len(vs) > 1:
            out.append(Missing(f"the query returned {len(vs)} series"))
        else:
            out.append(vs[0])
    return out


def _carried(raw: List[Sample]) -> List[Optional[int]]:
    """Integer reads, each gap filled with the read before it (or the first one)."""
    out, last = [], None
    for v in raw:
        last = int(v) if isinstance(v, float) else last
        out.append(last)
    first = next((r for r in out if r is not None), None)
    return [first if r is None else r for r in out]


def replica_queries(namespace: str, name: str, kind: str = "Deployment") -> Dict[str, str]:
    """The workload's requested and Ready replicas, from kube-state-metrics. A
    LeaderWorkerSet's are its leader StatefulSet's, which has one pod per group."""
    if kind == "LeaderWorkerSet":
        sel = f"{{namespace={q(namespace)},statefulset={q(name)}}}"
        return {"requested": f"max(kube_statefulset_replicas{sel})",
                "ready": f"max(kube_statefulset_status_replicas_ready{sel})",
                "metric": "kube_statefulset_replicas"}
    sel = f"{{namespace={q(namespace)},deployment={q(name)}}}"
    return {"requested": f"max(kube_deployment_spec_replicas{sel})",
            "ready": f"max(kube_deployment_status_replicas_ready{sel})",
            "metric": "kube_deployment_spec_replicas"}


def history(prom: Prom, scaler: Scaler, role: Role, namespace: str,
            now: Optional[float] = None, notes: Optional[List[str]] = None,
            start: Optional[float] = None, live: Optional[bool] = None) -> History:
    """The history a decision at `now` needs. With `start`, it reaches back far enough for a
    decision at every point from `start` to `now`. When `live` (by default, when `now` is
    None), the last point is the Deployment's size from the API server."""
    end = now if now is not None else time.time()
    span = lookback(scaler) + (int(end - start) if start is not None else 0)
    times = grid(span, end)
    exprs: List[Tuple[str, str]] = [(t.name, t.query) for t in scaler.triggers + scaler.observed]
    rq = replica_queries(namespace, role.deployment, role.runs_as)
    exprs.append(("__replicas__", rq["requested"]))
    exprs.append(("__ready__", rq["ready"]))
    with ThreadPoolExecutor(min(8, len(exprs))) as ex:
        got = dict(zip([n for n, _ in exprs],
                       ex.map(lambda e: _series(prom, e[1], times, HPA_SYNC), exprs)))
    raw = got.pop("__replicas__")
    ready = got.pop("__ready__")
    if all(not isinstance(v, float) for v in raw):
        if notes is not None:
            notes.append(f"{scaler.name}: no {rq['metric']} for "
                         f"{role.deployment}; assuming it ran {role.replicas} replicas "
                         f"for the whole window")
        replicas = [role.replicas] * len(times)
    else:
        replicas = _carried(raw)
    if live if live is not None else now is None:
        replicas[-1] = role.replicas      # the workload now, from the API server
    return History(times=times, reads=got, replicas=replicas,
                   ready=[int(v) if isinstance(v, float) else None for v in ready]
                   if any(isinstance(v, float) for v in ready) else None)

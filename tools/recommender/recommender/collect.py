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


def grid(span: int, now: Optional[float] = None, step: int = HPA_SYNC) -> List[float]:
    end = math.floor((now if now is not None else time.time()) / step) * step
    n = span // step + 1
    return [end - (n - 1 - i) * step for i in range(n)]


def _series(prom: Prom, expr: str, times: List[float], step: int) -> List[Sample]:
    try:
        res = prom.query_range(expr, times[0], times[-1], step)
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


def history(prom: Prom, scaler: Scaler, role: Role, namespace: str,
            now: Optional[float] = None, notes: Optional[List[str]] = None) -> History:
    times = grid(lookback(scaler), now)
    exprs: List[Tuple[str, str]] = [(t.name, t.query) for t in scaler.triggers]
    spec = (f"kube_deployment_spec_replicas{{namespace={q(namespace)},"
            f"deployment={q(role.deployment)}}}")
    exprs.append(("__replicas__", f"max({spec})"))
    with ThreadPoolExecutor(min(8, len(exprs))) as ex:
        got = dict(zip([n for n, _ in exprs],
                       ex.map(lambda e: _series(prom, e[1], times, HPA_SYNC), exprs)))
    raw = got.pop("__replicas__")
    if all(not isinstance(v, float) for v in raw):
        if notes is not None:
            notes.append(f"{scaler.name}: no kube_deployment_spec_replicas for "
                         f"{role.deployment}; assuming it ran {role.replicas} replicas "
                         f"for the whole window")
        replicas = [role.replicas] * len(times)
    else:
        replicas, last = [], None
        for v in raw:
            last = int(v) if isinstance(v, float) else last
            replicas.append(last)
        first = next(r for r in replicas if r is not None)
        replicas = [first if r is None else r for r in replicas]
    replicas[-1] = role.replicas      # the Deployment now, from the API server
    return History(times=times, reads=got, replicas=replicas)

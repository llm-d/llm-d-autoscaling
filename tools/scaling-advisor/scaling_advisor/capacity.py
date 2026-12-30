"""How close each model server is to its hard capacity, whatever the scaling template.

A pod is saturated when more load stops buying more output and only adds waiting: one of
its resources is at its limit AND work is waiting for that resource or thrown back. A
resource at its limit with nothing waiting is busy, not saturated. The resources, their
limits and the evidence of pressure:

  slots    requests running against --max-num-seqs (times the data-parallel engines the
           pod runs; unset, vLLM's default for the pod's hardware); pressure: requests
           waiting in vLLM
  kv       KV cache use against 1 (vllm:kv_cache_usage_perc, from 0 to 1); pressure: the
           engine preempts (vllm:num_preemptions_total rises), or requests wait while
           batch slots are free
  budget   the token budget of one engine step (--max-num-batched-tokens): the share of
           steps that use more than half of it; pressure: requests wait while slots and KV
           cache are free, so the steps' budget holds them
  router   a per-pod limit the EPP's scheduling filters enforce (the requests or tokens of
           a concurrency-detector, or the queue and KV thresholds of a utilization-
           detector): at it, the router stops sending the pod requests. It protects the
           pod, so it is never its saturation; work it turns away waits in Flow Control

A pod's status is `saturated` (a vLLM resource at its limit with pressure, or any
preemption), `at-limit` (a resource at its limit, nothing waiting), `near` (a resource at
NEAR of its limit or more) or `headroom`. The pool is saturated when the router holds
requests in Flow Control at a pool saturation of 1 or more, or when every pod is; when
only some pods are, the load is uneven, a routing problem rather than a capacity one.

The limits come from configuration: each pod's vLLM arguments (and, for an unset
--max-num-seqs, the default vLLM picks for its hardware), and the configuration of each EPP in
front of the model (eppconfig). The readings come from
Prometheus, over a window or a range, or straight from the pods through the API server's
pod proxy (scrape.py) when no Prometheus can be queried: two scrapes a window apart give
the counters' rates.

Over several readings, the throughput a pod delivers while saturated is its hard capacity
for the request mix it saw; while it is not, the most it delivered is a lower bound.
"""
from __future__ import annotations

import math
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from . import discover, eppconfig, scrape
from .kube import Kube, KubectlError

AT_LIMIT = 0.95          # share of a limit at which a resource is at it
NEAR = 0.8               # share of a limit at which a resource is near it
FULL_STEPS = 0.5         # share of steps over half the token budget at which it is in use

LWS_WORKER = discover.LWS_WORKER_LABEL
CONCURRENCY = "concurrency-detector"
UTILIZATION = "utilization-detector"
# The EPP's built-in defaults (llm-d-router v1.1.0).
CONCURRENCY_DEFAULTS = {"maxConcurrency": 100, "maxTokenConcurrency": 1000000, "headroom": 0.0,
                        "concurrencyMode": "requests"}
UTILIZATION_DEFAULTS = {"queueDepthThreshold": 5, "kvCacheUtilThreshold": 0.8, "headroom": 0.0}
ENGINE_CAPACITY_EXTRACTOR = "engine-capacity-extractor"

RESOURCES = {"slots": "its batch slots", "kv": "its KV cache",
             "budget": "its token budget per step", "router": "the router's per-pod limit"}


# ---------------------------------------------------------------- limits

@dataclass
class EngineLimits:
    """One model server's limits, from its vLLM arguments."""
    pod: str
    port: str = "8000"
    max_num_seqs: Optional[int] = None
    max_num_seqs_default: str = ""   # why vLLM's default applies, when the flag is unset
    max_batched_tokens: Optional[int] = None
    max_model_len: Optional[int] = None
    notes: List[str] = field(default_factory=list)


@dataclass
class RouterLimits:
    """The limits the EPPs in front of the model enforce: the per-pod scheduling filters,
    and the pool-wide Flow Control gate."""
    flow_control: Optional[bool] = None
    filters: List[dict] = field(default_factory=list)   # per-pod limits, see _filters
    gate: List[dict] = field(default_factory=list)      # detectors that gate dispatch
    source: str = ""
    error: str = ""


_FLAG = r"(?:^|[\s'\"])--{name}(?:=|\s+)['\"]?(\S+?)['\"]?(?=\s|$|\\)"


def _arg(text: str, name: str) -> Optional[str]:
    m = re.search(_FLAG.format(name=re.escape(name)), text)
    return m.group(1) if m else None


def _int(v: Optional[str]) -> Optional[int]:
    if v is None:
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def serving_container(spec: dict) -> Optional[dict]:
    """The vLLM container of a pod: the one whose command line runs vLLM, else one named
    vllm, else the only one."""
    cs = spec.get("containers") or []
    for c in cs:
        if re.search(r"vllm|--max-num-seqs|--served-model-name",
                     " ".join(map(str, (c.get("command") or []) + (c.get("args") or [])))):
            return c
    return next((c for c in cs if c.get("name") == "vllm"), cs[0] if len(cs) == 1 else None)


_PARALLEL = r"(?:^|\s)(?:--{long}(?:=|\s+)|-{short}\s+)['\"]?(\d+)"


def _parallel(text: str, long: str, short: str) -> int:
    m = re.search(_PARALLEL.format(long=long, short=short), text)
    return int(m.group(1)) if m else 1


def _gpu_gib(labels: Dict[str, str]) -> Optional[float]:
    mib = _int(labels.get("nvidia.com/gpu.memory"))
    if mib:
        return mib / 1024
    m = re.search(r"(\d+)GB", labels.get("nvidia.com/gpu.product", ""), re.I)
    return float(m.group(1)) if m else None


def default_max_num_seqs(c: dict, text: str, node: Dict[str, str]) -> Tuple[Optional[int], str]:
    """vLLM's --max-num-seqs when the flag is unset, as `vllm serve` picks it per engine
    (v0.10.0 and later): 1024 on a GPU of 70 GiB or more other than an A100 or a GB10, else
    256; on CPU 128 x the tensor- and pipeline-parallel size; twice that with
    --performance-mode throughput. The GPU is read from its node's GPU Feature Discovery
    labels (`node`). Returns the value and the hardware it was picked for, or None and why
    it cannot be told."""
    image = (c.get("image") or "").lower()
    if "inference-sim" in image or "model-sim" in image:
        return None, "the server is a simulator, not vLLM"
    res = c.get("resources") or {}
    accel = {**(res.get("requests") or {}), **(res.get("limits") or {})}
    accel = {k: v for k, v in accel.items() if k not in ("cpu", "memory")
             and not k.startswith(("ephemeral-storage", "hugepages-"))}
    if accel.get("nvidia.com/gpu") and len(accel) == 1:
        product = node.get("nvidia.com/gpu.product", "")
        gib = _gpu_gib(node)
        if gib is None:
            return None, "the GPU's memory is unknown (no nvidia.com/gpu.memory node label)"
        small = gib < 70 or "A100" in product.upper() or "GB10" in product.upper().split("-")
        seqs, why = 256 if small else 1024, f"{product or 'a GPU'} ({gib:.0f} GiB)"
    elif not accel and ("cpu" in image or any(str(e.get("name", "")).startswith("VLLM_CPU_")
                                                for e in c.get("env") or [])):
        ranks = _parallel(text, "tensor-parallel-size", "tp") * \
            _parallel(text, "pipeline-parallel-size", "pp")
        seqs, why = 128 * ranks, "CPU" + (f", {ranks} ranks" if ranks > 1 else "")
    else:
        return None, "its accelerator is unknown"
    if _arg(text, "performance-mode") == "throughput":
        seqs, why = seqs * 2, why + ", --performance-mode throughput"
    return seqs, why


def engine_limits(pod: dict, node_labels: Callable[[], Dict[str, str]] = dict) -> EngineLimits:
    """The limits a pod's vLLM arguments set. Its command line may be a shell script (as a
    LeaderWorkerSet's often is); a flag whose value is a variable cannot be read. Without
    --max-num-seqs, vLLM's default for the pod's hardware (see default_max_num_seqs), whose
    node's labels `node_labels` reads."""
    name = (pod.get("metadata") or {}).get("name", "")
    out = EngineLimits(pod=name)
    c = serving_container(pod.get("spec") or {})
    if c is None:
        out.notes.append(f"{name}: no vLLM container found")
        return out
    text = " ".join(map(str, (c.get("command") or []) + (c.get("args") or [])))
    for flag, attr in (("max-num-seqs", "max_num_seqs"),
                       ("max-num-batched-tokens", "max_batched_tokens"),
                       ("max-model-len", "max_model_len")):
        raw = _arg(text, flag)
        v = _int(raw)
        setattr(out, attr, v)
        if raw is not None and v is None:
            out.notes.append(f"{name}: --{flag} is {raw}, which cannot be read")
    if _arg(text, "max-num-seqs") is None:
        out.max_num_seqs, why = default_max_num_seqs(c, text, node_labels())
        if out.max_num_seqs:
            out.max_num_seqs_default = why
        else:
            out.notes.append(f"{name}: --max-num-seqs is not set and vLLM's default cannot be "
                             f"told: {why}")
    port = _int(_arg(text, "port"))
    if port:
        out.port = str(port)
    else:
        ports = c.get("ports") or []
        named = next((p for p in ports if p.get("name") in ("http", "metrics")), None)
        if named or len(ports) == 1:
            out.port = str((named or ports[0]).get("containerPort", out.port))
    return out


def router_limits(cfg: eppconfig.EPPConfig) -> RouterLimits:
    """What an EPP's configuration enforces, from its plugins and their parameters.

    A saturation detector filters candidate pods when a scheduling profile lists it, and
    the EPP adds the one flowControl.saturationDetector names to every profile when it is a
    filter itself (a concurrency- or utilization-detector; a max-saturation-detector is
    not, so its children filter only where a profile lists them). Unset, that detector is
    the built-in utilization-detector. Flow Control, when on, stops dispatch once the
    detector's pool saturation reaches 1."""
    out = RouterLimits(flow_control=cfg.flow_control if not cfg.error else None,
                       source=cfg.source, error=cfg.error)
    if cfg.error:
        return out
    types = {n: t for t, n in cfg.plugins}
    ref = cfg.saturation_ref or UTILIZATION
    if ref not in types and ref == UTILIZATION:
        types[ref] = UTILIZATION
    listed = {r for refs in cfg.profile_refs.values() for r in refs}
    filtering = {n for n in listed if types.get(n) in (CONCURRENCY, UTILIZATION)}
    if types.get(ref) in (CONCURRENCY, UTILIZATION):
        filtering.add(ref)
    engine_caps = any(t == ENGINE_CAPACITY_EXTRACTOR for t, _ in cfg.plugins)
    for n in sorted(filtering):
        out.filters.append(_detector(n, types[n], cfg.params.get(n) or {}, engine_caps,
                                     injected=n not in listed))
    if cfg.flow_control:
        gate = [ref]
        while any(types.get(g) == eppconfig.COMPOSITE_DETECTOR for g in gate):
            gate = [c for g in gate for c in (cfg.detectors.get(g, [])
                                               if types.get(g) == eppconfig.COMPOSITE_DETECTOR
                                               else [g])]
        out.gate = [_detector(n, types.get(n, ""), cfg.params.get(n) or {}, engine_caps)
                    for n in gate if types.get(n) in (CONCURRENCY, UTILIZATION)]
    return out


def _num(params: dict, key: str, default):
    v = params.get(key, default)
    try:
        return type(default)(v) if not isinstance(default, str) else str(v)
    except (TypeError, ValueError):
        return default


def _detector(name: str, kind: str, params: dict, engine_caps: bool,
              injected: bool = False) -> dict:
    if kind == CONCURRENCY:
        d = CONCURRENCY_DEFAULTS
        mode = _num(params, "concurrencyMode", d["concurrencyMode"])
        req = params.get("maxConcurrency")
        out = {"name": name, "kind": kind, "mode": mode, "injected": injected,
               "headroom": _num(params, "headroom", d["headroom"]),
               "requests": _int(str(req)) if req is not None else None,
               "requestsFrom": "config" if req is not None else
               ("engine" if engine_caps else "default"),
               "tokens": _num(params, "maxTokenConcurrency", d["maxTokenConcurrency"]),
               "overrides": bool(params.get("endpointOverrides"))}
        if out["requests"] is None and not engine_caps:
            out["requests"] = d["maxConcurrency"]
        return out
    d = UTILIZATION_DEFAULTS
    return {"name": name, "kind": kind, "injected": injected,
            "headroom": _num(params, "headroom", d["headroom"]),
            "queue": _num(params, "queueDepthThreshold", d["queueDepthThreshold"]),
            "kv": _num(params, "kvCacheUtilThreshold", d["kvCacheUtilThreshold"])}


# ---------------------------------------------------------------- readings

@dataclass
class PodReading:
    """One pod over one window: gauges at its end, counters as rates over it."""
    pod: str
    t: float
    window: float
    engines: int = 1
    running: Optional[float] = None
    waiting: Optional[float] = None
    waiting_capacity: Optional[float] = None    # waiting for scheduling capacity
    waiting_deferred: Optional[float] = None    # deferred: KV transfer, LoRA, blocked
    kv: Optional[float] = None
    preemptions: Optional[float] = None         # per second
    computed: Optional[float] = None            # prompt tokens computed per second
    prompt: Optional[float] = None              # prompt tokens per second, cached or not
    output: Optional[float] = None              # output tokens per second
    done: Optional[float] = None                # requests finished per second
    queue_time: Optional[float] = None          # mean seconds waiting in vLLM, over the window
    itl: Optional[float] = None                 # mean inter-token latency, seconds
    steps: List[Tuple[float, float]] = field(default_factory=list)   # (le, steps) cumulative
    epp_inflight: Optional[float] = None        # requests the EPPs have in flight on it


@dataclass
class PoolReading:
    t: float
    queue: Optional[float] = None               # requests Flow Control holds
    saturation: Optional[float] = None          # the most saturated EPP's pool saturation
    capacity: Dict[str, float] = field(default_factory=dict)   # unit -> detector capacity


@dataclass
class Reading:
    t: float
    pods: List[PodReading]
    pool: PoolReading


VLLM_GAUGES = {"running": "vllm:num_requests_running", "waiting": "vllm:num_requests_waiting",
               "kv": "vllm:kv_cache_usage_perc"}


def _sum(samples: scrape.Samples, name: str, match: Optional[Dict[str, str]] = None
         ) -> Optional[float]:
    rows = scrape.select(samples, name, match)
    return sum(v for _, v in rows) if rows else None


def _mean(samples: scrape.Samples, name: str) -> Optional[float]:
    rows = scrape.select(samples, name)
    return sum(v for _, v in rows) / len(rows) if rows else None


def _rate(a: Optional[float], b: Optional[float], dt: float) -> Optional[float]:
    if a is None or b is None or dt <= 0 or b < a:      # absent, or a counter reset
        return None
    return (b - a) / dt


def _buckets(samples: scrape.Samples, name: str) -> Dict[float, float]:
    out: Dict[float, float] = {}
    for lb, v in scrape.select(samples, name):
        try:
            le = float(lb.get("le", "nan"))
        except ValueError:
            continue
        out[le] = out.get(le, 0.0) + v
    return out


def _computed(s: scrape.Samples) -> Optional[float]:
    v = _sum(s, "vllm:prompt_tokens_by_source_total", {"source": "local_compute"})
    if v is not None:
        return v
    q, h = _sum(s, "vllm:prefix_cache_queries_total"), _sum(s, "vllm:prefix_cache_hits_total")
    return q - h if q is not None and h is not None else None


def from_scrapes(pod: str, t0: float, s0: scrape.Samples, t1: float, s1: scrape.Samples
                 ) -> PodReading:
    """A pod's reading from two scrapes of its vLLM metrics."""
    dt = t1 - t0
    r = PodReading(pod=pod, t=t1, window=dt)
    r.engines = max(1, len({lb.get("engine", "") for lb, _ in
                            scrape.select(s1, VLLM_GAUGES["running"])}))
    r.running = _sum(s1, VLLM_GAUGES["running"])
    r.waiting = _sum(s1, VLLM_GAUGES["waiting"])
    r.waiting_capacity = _sum(s1, "vllm:num_requests_waiting_by_reason", {"reason": "capacity"})
    r.waiting_deferred = _sum(s1, "vllm:num_requests_waiting_by_reason", {"reason": "deferred"})
    r.kv = _mean(s1, VLLM_GAUGES["kv"])
    for attr, name in (("preemptions", "vllm:num_preemptions_total"),
                       ("prompt", "vllm:prompt_tokens_total"),
                       ("output", "vllm:generation_tokens_total"),
                       ("done", "vllm:request_success_total")):
        setattr(r, attr, _rate(_sum(s0, name), _sum(s1, name), dt))
    r.computed = _rate(_computed(s0), _computed(s1), dt)
    for attr, name in (("queue_time", "vllm:request_queue_time_seconds"),
                       ("itl", "vllm:inter_token_latency_seconds")):
        n = _rate(_sum(s0, name + "_count"), _sum(s1, name + "_count"), dt)
        total = _rate(_sum(s0, name + "_sum"), _sum(s1, name + "_sum"), dt)
        setattr(r, attr, total / n if n and total is not None else None)
    b0, b1 = _buckets(s0, "vllm:iteration_tokens_total_bucket"), \
        _buckets(s1, "vllm:iteration_tokens_total_bucket")
    if b1 and all(b1[le] >= b0.get(le, 0.0) for le in b1):
        r.steps = sorted((le, b1[le] - b0.get(le, 0.0)) for le in b1)
    return r


ENDPOINT_RANK = re.compile(r"-rank-\d+$")


def endpoint_pod(endpoint: str) -> str:
    """The pod an EPP endpoint is on: endpoint names carry `-rank-<n>` since v1.1.0."""
    return ENDPOINT_RANK.sub("", endpoint)


def epp_view(samples: List[scrape.Samples]) -> Tuple[Dict[str, float], PoolReading]:
    """Per-pod in-flight requests and the Flow Control state, summed (or for the
    saturation, the highest) across EPP replicas: each replica counts what it dispatched."""
    inflight: Dict[str, float] = {}
    pool = PoolReading(t=0.0)
    for s in samples:
        for lb, v in scrape.select(s, "llm_d_epp_inflight_requests"):
            p = endpoint_pod(lb.get("endpoint_name", ""))
            inflight[p] = inflight.get(p, 0.0) + v
        q = _sum(s, "llm_d_epp_flow_control_queue_size")
        if q is not None:
            pool.queue = (pool.queue or 0.0) + q
        for _, v in scrape.select(s, "llm_d_epp_flow_control_pool_saturation"):
            pool.saturation = v if pool.saturation is None else max(pool.saturation, v)
        for lb, v in scrape.select(s, "llm_d_epp_flow_control_detector_capacity"):
            u = lb.get("unit", "")
            pool.capacity[u] = max(pool.capacity.get(u, 0.0), v)
    return inflight, pool


class Scraper:
    """Reads the model's pods and EPPs through the API server's pod proxy."""

    def __init__(self, kube: Kube, namespace: str, engines: List[EngineLimits],
                 epps: List[Tuple[str, str]]):
        self.kube, self.ns, self.engines, self.epps = kube, namespace, engines, epps
        self.notes: List[str] = []

    def _one(self, pod: str, port: str) -> Optional[scrape.Samples]:
        try:
            return scrape.pod_metrics(self.kube, self.ns, pod, port)
        except KubectlError as e:
            self.notes.append(f"cannot scrape {pod}:{port}: "
                              f"{(e.stderr or str(e)).splitlines()[-1][:160]}")
            return None

    def snapshot(self) -> Tuple[float, Dict[str, scrape.Samples], List[scrape.Samples]]:
        jobs = [(e.pod, e.port) for e in self.engines] + self.epps
        with ThreadPoolExecutor(max(1, min(16, len(jobs)))) as ex:
            got = list(ex.map(lambda j: self._one(*j), jobs))
        t = time.time()
        n = len(self.engines)
        pods = {e.pod: s for e, s in zip(self.engines, got[:n]) if s is not None}
        return t, pods, [s for s in got[n:] if s is not None]

    @staticmethod
    def reading(a, b) -> Reading:
        (t0, p0, _), (t1, p1, e1) = a, b
        pods = [from_scrapes(name, t0, p0[name], t1, p1[name]) for name in p1 if name in p0]
        inflight, pool = epp_view(e1)
        pool.t = t1
        for r in pods:
            r.epp_inflight = inflight.get(r.pod)
        return Reading(t=t1, pods=pods, pool=pool)


def prom_queries(pods: str, epp: str, window: str) -> Dict[str, str]:
    """The Prometheus expressions of a reading, by field, one series per pod (`pods` is the
    role's vLLM selector, `epp` the EPPs'). Those without `by (pod)` are the pool's."""
    sel, w = pods, window

    def rate(m, extra=""):
        return f"sum by (pod) (rate({m}{{{sel}{extra}}}[{w}]))"

    def mean(m):
        return (f"sum by (pod) (rate({m}_sum{{{sel}}}[{w}])) / "
                f"(sum by (pod) (rate({m}_count{{{sel}}}[{w}])) > 0)")
    q = {"engines": f"count by (pod) (count by (pod, engine) (vllm:num_requests_running{{{sel}}}))",
         "running": f"sum by (pod) (vllm:num_requests_running{{{sel}}})",
         "waiting": f"sum by (pod) (vllm:num_requests_waiting{{{sel}}})",
         "waiting_capacity": f'sum by (pod) (vllm:num_requests_waiting_by_reason{{{sel},reason="capacity"}})',
         "waiting_deferred": f'sum by (pod) (vllm:num_requests_waiting_by_reason{{{sel},reason="deferred"}})',
         "kv": f"avg by (pod) (vllm:kv_cache_usage_perc{{{sel}}})",
         "preemptions": rate("vllm:num_preemptions_total"),
         "computed": (rate("vllm:prompt_tokens_by_source_total", ',source="local_compute"')
                      + " or (" + rate("vllm:prefix_cache_queries_total") + " - "
                      + rate("vllm:prefix_cache_hits_total") + ")"),
         "prompt": rate("vllm:prompt_tokens_total"),
         "output": rate("vllm:generation_tokens_total"),
         "done": rate("vllm:request_success_total"),
         "queue_time": mean("vllm:request_queue_time_seconds"),
         "itl": mean("vllm:inter_token_latency_seconds"),
         "steps": f"sum by (pod, le) (rate(vllm:iteration_tokens_total_bucket{{{sel}}}[{w}]))"}
    if epp:
        q.update({"epp_inflight": f"sum by (endpoint_name) (llm_d_epp_inflight_requests{{{epp}}})",
                  "pool_queue": f"sum(llm_d_epp_flow_control_queue_size{{{epp}}})",
                  "pool_saturation": f"max(llm_d_epp_flow_control_pool_saturation{{{epp}}})",
                  "pool_capacity": f"max by (unit) (llm_d_epp_flow_control_detector_capacity{{{epp}}})"})
    return q


def from_prometheus(prom, pods: str, epp: str, times: List[float], step: int,
                    window: float, notes: List[str]) -> List[Reading]:
    """A reading at each of `times`, each over the `window` seconds before it (at least one
    step, so the readings cover the range)."""
    from .collect import range_rows
    from .prom import PromError
    w = f"{max(int(window), step if len(times) > 1 else 0, 30)}s"
    qs = prom_queries(pods, epp, w)

    def fetch(item):
        k, q = item
        try:
            return k, range_rows(prom, q, times, step)
        except PromError as e:
            notes.append(f"{k}: {str(e).splitlines()[0][:160]}")
            return k, []
    with ThreadPoolExecutor(min(8, len(qs))) as ex:
        rows = dict(ex.map(fetch, qs.items()))
    at = {int(round(t)): i for i, t in enumerate(times)}
    by: Dict[str, Dict[str, Dict[int, object]]] = {}
    pool_by: Dict[str, Dict[int, object]] = {}
    for k, rs in rows.items():
        for r in rs:
            m = r.get("metric") or {}
            for t, v in r.get("values", []):
                i = at.get(int(round(float(t))))
                x = float(v)
                if i is None or not math.isfinite(x):
                    continue
                if k == "epp_inflight":
                    p = endpoint_pod(m.get("endpoint_name", ""))
                    d = by.setdefault(p, {}).setdefault(k, {})
                    d[i] = d.get(i, 0.0) + x
                elif k == "steps":
                    by.setdefault(m.get("pod", ""), {}).setdefault(k, {}).setdefault(i, []) \
                        .append((float(m.get("le", "nan")), x))
                elif k == "pool_capacity":
                    pool_by.setdefault(k, {}).setdefault(i, {})[m.get("unit", "")] = x
                elif k.startswith("pool_"):
                    pool_by.setdefault(k, {})[i] = x
                else:
                    by.setdefault(m.get("pod", ""), {}).setdefault(k, {})[i] = x
    names = sorted(p for p, d in by.items() if "running" in d)
    out = []
    for i, t in enumerate(times):
        prs = []
        for p in names:
            d = by[p]
            if i not in d.get("running", {}):
                continue
            r = PodReading(pod=p, t=t, window=float(w[:-1]))
            for k in ("running", "waiting", "waiting_capacity", "waiting_deferred", "kv",
                      "preemptions", "computed", "prompt", "output", "done", "queue_time",
                      "itl", "epp_inflight"):
                setattr(r, k, d.get(k, {}).get(i))
            r.engines = int(d.get("engines", {}).get(i) or 1)
            r.steps = sorted(d.get("steps", {}).get(i) or [])
            prs.append(r)
        pool = PoolReading(t=t, queue=pool_by.get("pool_queue", {}).get(i),
                           saturation=pool_by.get("pool_saturation", {}).get(i),
                           capacity=pool_by.get("pool_capacity", {}).get(i) or {})
        out.append(Reading(t=t, pods=prs, pool=pool))
    return out


# ---------------------------------------------------------------- verdicts

@dataclass
class Resource:
    key: str
    use: Optional[float]          # share of its limit, 0 to 1 and beyond
    at_limit: bool
    pressure: bool
    text: str                     # what it reads, against what limit


@dataclass
class PodVerdict:
    pod: str
    status: str                   # saturated | at-limit | near | headroom | unknown
    binding: str                  # the resource key that decides, "" when none
    resources: List[Resource]
    reading: PodReading
    why: str


def full_steps(steps: List[Tuple[float, float]], budget: Optional[int]) -> Optional[float]:
    """The share of engine steps that used more than half the token budget, from the
    iteration_tokens histogram's cumulative buckets. None without steps or a budget."""
    if not budget or not steps:
        return None
    total = next((n for le, n in steps if math.isinf(le)), None)
    if not total:
        return None
    below = max((n for le, n in steps if not math.isinf(le) and le <= budget / 2), default=0.0)
    return max(0.0, min(1.0, (total - below) / total))


def _fmt(v: Optional[float], digits: int = 0) -> str:
    if v is None:
        return "no data"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    return f"{v:.{digits}f}" if digits else f"{v:.0f}" if v == round(v) else f"{v:.1f}"


def judge(lim: EngineLimits, router: RouterLimits, r: PodReading) -> PodVerdict:
    """One pod's status from its limits and one reading (see the module's docstring)."""
    res: List[Resource] = []
    waiting = r.waiting or 0.0
    held = r.waiting_capacity if r.waiting_capacity is not None else waiting
    seqs = lim.max_num_seqs * r.engines if lim.max_num_seqs else None
    slots_full = bool(seqs and r.running is not None and r.running >= AT_LIMIT * seqs)
    slots_free = bool(seqs) and not slots_full
    kv_full = r.kv is not None and r.kv >= AT_LIMIT
    preempting = (r.preemptions or 0.0) > 0

    if seqs and r.running is not None:
        res.append(Resource("slots", r.running / seqs, slots_full, slots_full and held > 0,
                            f"{_fmt(r.running)} running of {seqs} (--max-num-seqs"
                            + (f" {lim.max_num_seqs} x {r.engines} engines" if r.engines > 1 else "")
                            + (", vLLM's default" if lim.max_num_seqs_default else "")
                            + f"), {_fmt(waiting)} waiting"))
    if r.kv is not None:
        res.append(Resource("kv", r.kv, kv_full or preempting,
                            preempting or (kv_full and held > 0 and slots_free),
                            f"{r.kv * 100:.0f}% used"
                            + (f", {r.preemptions:.2g} preemptions/s" if preempting else "")
                            + (f", {_fmt(waiting)} waiting" if waiting else "")))
    share = full_steps(r.steps, lim.max_batched_tokens)
    if share is not None:
        busy = share >= FULL_STEPS
        res.append(Resource("budget", share / FULL_STEPS if FULL_STEPS else share, busy,
                            busy and held > 0 and slots_free and not kv_full,
                            f"{share * 100:.0f}% of steps over half the "
                            f"{lim.max_batched_tokens:,}-token budget"
                            + (f", {_fmt(waiting)} waiting" if waiting else "")))
    for f in router.filters:
        if f["kind"] == CONCURRENCY and f["mode"] in ("requests", "hybrid") and \
                f.get("requests") and r.epp_inflight is not None and not f.get("overrides"):
            limit = f["requests"] * (1 + f["headroom"])
            res.append(Resource("router", r.epp_inflight / limit, r.epp_inflight >= limit, False,
                                f"{_fmt(r.epp_inflight)} in flight of the {limit:g} that "
                                f"{f['name']} admits"))
        elif f["kind"] == UTILIZATION and r.kv is not None:
            q, kv = f["queue"] * (1 + f["headroom"]), min(1.0, f["kv"] * (1 + f["headroom"]))
            use = max(waiting / q if q else 0.0, r.kv / kv if kv else 0.0)
            res.append(Resource("router", use, use >= 1.0, False,
                                f"{_fmt(waiting)} waiting of {q:g} and {r.kv * 100:.0f}% KV of "
                                f"{kv * 100:.0f}% that {f['name']} admits"))

    sat = [x for x in res if x.at_limit and x.pressure]
    full = [x for x in res if x.at_limit]
    near = [x for x in res if x.use is not None and x.use >= NEAR]
    unattributed = not seqs and held > 0
    if not res:
        return PodVerdict(r.pod, "unknown", "", res, r, "no vLLM reading")
    if sat:
        b = sat[0]
        status = "saturated"
        verb = {"slots": "are full", "kv": "is exhausted" if preempting else "is full",
                "budget": "is in use"}.get(b.key, "is full")
        why = f"{RESOURCES[b.key]} {verb} and work waits ({b.text})"
    elif full:
        b = full[0]
        status = "at-limit"
        why = (f"the router stops sending it requests ({b.text})" if b.key == "router" else
               f"{RESOURCES[b.key]} is at its limit ({b.text})"
               + ("" if unattributed else ", and nothing waits for it"))
    else:
        b = max(res, key=lambda x: x.use or 0.0)
        status = "near" if near else "headroom"
        why = f"the most used is {RESOURCES[b.key]} ({b.text})"
    if unattributed and not sat:
        why += (f"; the batch-slot limit is unknown (--max-num-seqs not on the command line, "
                f"and vLLM's default unknown for its hardware), "
                f"so the {_fmt(held)} waiting cannot be attributed")
    return PodVerdict(r.pod, status, b.key, res, r, why)


@dataclass
class PoolVerdict:
    status: str                   # saturated | uneven | near | headroom | unknown
    why: str
    pods: List[PodVerdict]
    pool: PoolReading


def pool_verdict(verdicts: List[PodVerdict], pool: PoolReading,
                 router: RouterLimits) -> PoolVerdict:
    held = (pool.queue or 0) > 0 and (pool.saturation or 0) >= 1
    sat = [v for v in verdicts if v.status == "saturated"]
    full = [v for v in verdicts if v.status in ("saturated", "at-limit")]
    room = [v for v in verdicts if v.status in ("headroom", "near")]
    n = len(verdicts)
    if not verdicts:
        return PoolVerdict("unknown", "no model server could be read", verdicts, pool)
    if held:
        return PoolVerdict("saturated", f"the router holds {_fmt(pool.queue)} requests in Flow "
                           f"Control at a pool saturation of {pool.saturation:.2f}", verdicts, pool)
    if sat and len(sat) == n:
        return PoolVerdict("saturated", f"every model server is saturated", verdicts, pool)
    if full and room:
        return PoolVerdict("uneven", f"{len(full)} of {n} model servers are at a limit while "
                           f"{len(room)} have room: the router spreads the load unevenly",
                           verdicts, pool)
    if full:
        return PoolVerdict("near", f"every model server is at a limit, and no work waits",
                           verdicts, pool)
    if pool.saturation is not None and pool.saturation >= NEAR and router.gate:
        return PoolVerdict("near", f"Flow Control's pool saturation is {pool.saturation:.2f}: "
                           f"at 1 it holds requests in the router", verdicts, pool)
    if any(v.status == "near" for v in verdicts):
        k = sum(v.status == "near" for v in verdicts)
        return PoolVerdict("near", f"{k} of {n} model servers are near a limit", verdicts, pool)
    top = max(verdicts, key=lambda v: max((x.use or 0) for x in v.resources) if v.resources else 0)
    return PoolVerdict("headroom", f"no model server is near a limit; the busiest is {top.pod}: "
                       f"{top.why}", verdicts, pool)


# ---------------------------------------------------------------- over several readings

THROUGHPUT = (("computed", "computed prompt tokens/s"), ("output", "output tokens/s"),
              ("done", "requests/s"))


def summarize(readings: List[Tuple[Reading, PoolVerdict]]) -> dict:
    """Per pod: how often each status held, which resource bound it, and the throughput it
    delivered while saturated (its hard capacity at that mix) or, when it never was, the
    most it delivered (a lower bound)."""
    per: Dict[str, dict] = {}
    pool_counts: Dict[str, int] = {}
    for _, pv in readings:
        pool_counts[pv.status] = pool_counts.get(pv.status, 0) + 1
        for v in pv.pods:
            d = per.setdefault(v.pod, {"pod": v.pod, "n": 0, "status": {}, "binding": {},
                                       "saturated": {k: [] for k, _ in THROUGHPUT},
                                       "seen": {k: [] for k, _ in THROUGHPUT}})
            d["n"] += 1
            d["status"][v.status] = d["status"].get(v.status, 0) + 1
            if v.status in ("saturated", "at-limit"):
                d["binding"][v.binding] = d["binding"].get(v.binding, 0) + 1
            for k, _ in THROUGHPUT:
                x = getattr(v.reading, k)
                if x is None:
                    continue
                d["seen"][k].append(x)
                if v.status == "saturated":
                    d["saturated"][k].append(x)
    pods = []
    for p, d in sorted(per.items()):
        cap = {k: statistics.median(d["saturated"][k]) for k, _ in THROUGHPUT if d["saturated"][k]}
        lower = {k: max(d["seen"][k]) for k, _ in THROUGHPUT if d["seen"][k]}
        pods.append({"pod": p, "readings": d["n"], "status": d["status"], "binding": d["binding"],
                     "capacity": cap, "atLeast": lower})
    return {"readings": len(readings), "pool": pool_counts, "pods": pods}


# ---------------------------------------------------------------- the model

@dataclass
class Plan:
    """What `capacity` reads for one model: its model servers with their limits, the EPPs
    in front of them and the router's limits."""
    model: discover.Model
    role: str
    engines: List[EngineLimits]
    epp_pods: List[Tuple[str, str]]
    router: RouterLimits
    notes: List[str] = field(default_factory=list)


def plan(kube: Kube, model: discover.Model) -> Plan:
    """The model's serving pods (a LeaderWorkerSet's leaders) and their limits, its EPPs'
    pods and the limits their configuration sets. With several roles, the one that runs
    decode (in P/D, decode's pods)."""
    ns = model.namespace
    role = model.roles.get("decode") or next(iter(model.roles.values()))
    notes: List[str] = []
    rx = re.compile(discover.pod_regex(role.deployment, role.kind, role.identity))
    pods = [p for p in kube.json(["get", "pods", "-n", ns], timeout=30).get("items", [])
            if rx.fullmatch(p["metadata"]["name"])
            and (p.get("status") or {}).get("phase", "Running") == "Running"]
    if role.kind == "LeaderWorkerSet":
        pods = [p for p in pods if (p["metadata"].get("labels") or {}).get(LWS_WORKER, "0") == "0"]
    nodes: Dict[str, Dict[str, str]] = {}
    engines = [engine_limits(p, lambda p=p: _node_labels(kube, p, nodes))
               for p in sorted(pods, key=lambda p: p["metadata"]["name"])]
    for e in engines:
        notes += e.notes
    router = RouterLimits()
    epp_pods: List[Tuple[str, str]] = []
    for e in model.role_epps(role.name):
        cfg = eppconfig.read(kube, ns, e.service)
        lim = router_limits(cfg)
        if lim.error:
            notes.append(f"EPP {e.service}: {lim.error}")
        if not router.source:
            router = lim
        epp_pods += _epp_pods(kube, ns, cfg.deployment or e.deployment)
    if not model.epps:
        notes.append("no InferencePool or EPP picks the model's pods: the router's limits and "
                     "Flow Control are not read")
    return Plan(model, role.name, engines, epp_pods, router, notes)


def _node_labels(kube: Kube, pod: dict, cache: Dict[str, Dict[str, str]]) -> Dict[str, str]:
    """The labels of the pod's node, or its nodeSelector when the node cannot be read."""
    spec = pod.get("spec") or {}
    node = spec.get("nodeName", "")
    if node and node not in cache:
        try:
            cache[node] = (kube.json(["get", "node", node], timeout=30).get("metadata")
                           or {}).get("labels") or {}
        except KubectlError:
            cache[node] = {}
    return {**(spec.get("nodeSelector") or {}), **cache.get(node, {})}


def _epp_pods(kube: Kube, ns: str, deployment: str) -> List[Tuple[str, str]]:
    if not deployment:
        return []
    try:
        d = kube.json(["get", "deployment", deployment, "-n", ns], timeout=30)
        sel = ((d.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
        items = scrape.pods(kube, ns, sel) if sel else []
    except KubectlError:
        return []
    out = []
    for p in items:
        c = next(iter((p.get("spec") or {}).get("containers") or []), {})
        ports = c.get("ports") or []
        port = next((str(x.get("containerPort")) for x in ports if x.get("name") == "metrics"),
                    "9090")
        out.append((p["metadata"]["name"], port))
    return out


def describe_limits(pl: Plan) -> List[str]:
    """The limits in force, in words."""
    out = []
    seqs = {e.max_num_seqs for e in pl.engines}
    tok = {e.max_batched_tokens for e in pl.engines}

    defaults = sorted({e.max_num_seqs_default for e in pl.engines if e.max_num_seqs_default})

    def one(vals, flag, unit, default=""):
        vals = sorted(v for v in vals if v is not None)
        if not vals:
            return f"{flag} not set on the command line (vLLM's default, which depends on the GPU)"
        return f"{flag} {', '.join(f'{v:,}' for v in vals)}{unit}" + default
    out.append("vLLM: " + one(seqs, "--max-num-seqs", " requests per engine",
                              f" (vLLM's default for {'; '.join(defaults)})" if defaults else "") + "; "
               + one(tok, "--max-num-batched-tokens", " tokens per step"))
    r = pl.router
    if r.error or r.flow_control is None and not r.filters:
        return out + ["router: not read" + (f" ({r.error})" if r.error else "")]
    for f in r.filters:
        how = "added to every profile" if f["injected"] else "in a scheduling profile"
        if f["kind"] == CONCURRENCY:
            req = (f"{f['requests']:g}" if f.get("requests") else "--max-num-seqs") + \
                (" (default)" if f["requestsFrom"] == "default" else "")
            out.append(f"router filter {f['name']} ({how}): per pod, at most {req} requests"
                       + (f" and {f['tokens']:,.0f} tokens" if f["mode"] != "requests" else "")
                       + f" in flight, mode {f['mode']}, headroom {f['headroom']:g}")
        else:
            out.append(f"router filter {f['name']} ({how}): per pod, fewer than "
                       f"{f['queue']:g} waiting and under {f['kv'] * 100:.0f}% KV cache, "
                       f"headroom {f['headroom']:g}")
    if not r.filters:
        out.append("router: no per-pod limit (no saturation detector filters the pods)")
    if r.flow_control:
        n = len(pl.engines)
        for g in r.gate:
            if g["kind"] == CONCURRENCY:
                req = g.get("requests")
                out.append(f"Flow Control: dispatch stops when the pool's in-flight load reaches "
                           f"{g['name']}'s capacity" + (f", {n} x {req:g} = {n * req:g} requests"
                                                        if req else "")
                           + (f" or {n} x {g['tokens']:,.0f} tokens" if g["mode"] != "requests"
                              else ""))
            else:
                out.append(f"Flow Control: dispatch stops when {g['name']}'s pool saturation "
                           f"(waiting over {g['queue']:g}, KV over {g['kv'] * 100:.0f}%) "
                           f"reaches 1")
    elif r.flow_control is False:
        out.append("Flow Control: off; nothing holds requests in the router")
    return out


def evaluate(pl: Plan, reading: Reading) -> PoolVerdict:
    lims = {e.pod: e for e in pl.engines}
    vs = [judge(lims.get(r.pod) or EngineLimits(pod=r.pod), pl.router, r) for r in reading.pods]
    return pool_verdict(vs, reading.pool, pl.router)


def prom_results(prom, pl: Plan, times: List[float], step: int, window: float,
                 notes: List[str]) -> List[Tuple[Reading, PoolVerdict]]:
    """A verdict at each of `times` that Prometheus has readings for."""
    role = pl.model.roles[pl.role]
    epp = pl.model.values().get(f"{pl.role}.epp.selector", "")
    reads = from_prometheus(prom, role.selector, epp, times, step, window, notes)
    return [(rd, evaluate(pl, rd)) for rd in reads if rd.pods]


def series(pl: Plan, results: List[Tuple[Reading, PoolVerdict]]) -> dict:
    """The readings as the dashboard draws them: one value per reading for the pool and for
    each pod (None where a pod was not read), the latest verdicts, and the summary."""
    times = [rd.t for rd, _ in results]
    names = sorted({v.pod for _, pv in results for v in pv.pods})
    lims = {e.pod: e for e in pl.engines}
    pods = []
    for p in names:
        at = [next((v for v in pv.pods if v.pod == p), None) for _, pv in results]

        def col(f):
            return [None if v is None else f(v) for v in at]
        lim = lims.get(p)
        pods.append({"pod": p, "status": col(lambda v: v.status),
                     "running": col(lambda v: v.reading.running),
                     "waiting": col(lambda v: v.reading.waiting),
                     "kv": col(lambda v: v.reading.kv),
                     "computed": col(lambda v: v.reading.computed),
                     "output": col(lambda v: v.reading.output),
                     "slots": col(lambda v: lim.max_num_seqs * v.reading.engines
                                  if lim and lim.max_num_seqs else None)})
    count = {s: [sum(v.status == s for v in pv.pods) for _, pv in results]
             for s in ("saturated", "at-limit", "near", "headroom")}
    latest = None
    if results:
        rd, pv = results[-1]
        latest = {"t": rd.t, "status": pv.status, "why": pv.why, "window": _window(rd),
                  "queue": rd.pool.queue, "saturation": rd.pool.saturation,
                  "pods": [{"pod": v.pod, "status": v.status, "binding": v.binding,
                            "why": v.why, "running": v.reading.running,
                            "waiting": v.reading.waiting, "kv": v.reading.kv,
                            "computed": v.reading.computed, "output": v.reading.output,
                            "done": v.reading.done, "queueTime": v.reading.queue_time,
                            "itl": v.reading.itl} for v in pv.pods]}
    return {"model": pl.model.name, "role": pl.role, "limits": describe_limits(pl),
            "times": times, "pool": {"status": [pv.status for _, pv in results],
                                     "queue": [rd.pool.queue for rd, _ in results],
                                     "saturation": [rd.pool.saturation for rd, _ in results],
                                     "count": count},
            "pods": pods, "latest": latest, "summary": summarize(results),
            "notes": list(pl.notes)}


def prom_grid(start: float, end: Optional[float], points: int = 240) -> Tuple[List[float], int]:
    """Reading times over [start, end] (end None: now), about `points` of them, a multiple
    of 15 s apart."""
    from .collect import grid
    span = max(15, int((end if end is not None else time.time()) - start))
    step = max(15, -(-span // points // 15) * 15)
    return grid(span, end, step), step


def to_json(pl: Plan, results: List[Tuple[Reading, PoolVerdict]]) -> dict:
    return {"model": pl.model.summary(), "role": pl.role,
            "limits": {"engines": [asdict(e) for e in pl.engines],
                       "router": asdict(pl.router), "text": describe_limits(pl)},
            "readings": [{"t": rd.t, "status": pv.status, "why": pv.why,
                          "pool": asdict(rd.pool),
                          "pods": [{"pod": v.pod, "status": v.status, "binding": v.binding,
                                    "why": v.why, "resources": [asdict(x) for x in v.resources],
                                    "reading": asdict(v.reading)} for v in pv.pods]}
                         for rd, pv in results],
            "summary": summarize(results), "notes": pl.notes}


def render(pl: Plan, results: List[Tuple[Reading, PoolVerdict]],
           bold: Callable[[str], str] = str, warn: Callable[[str], str] = str,
           dim: Callable[[str], str] = str) -> str:
    """Each reading: the pool's status, then each pod's, with what it delivered."""
    out: List[str] = []
    mark = {"saturated": "⚠ ", "uneven": "⚠ ", "at-limit": "! ", "near": "! "}
    for rd, pv in results:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rd.t))
        head = f"{mark.get(pv.status, '')}pool {pv.status}: {pv.why}"
        out.append(bold(f"{stamp}  {pl.model.name}") + dim(f"  {len(pv.pods)} model servers, "
                                                          f"over {_window(rd)}"))
        out.append("  " + (warn(head) if pv.status in mark else head))
        if rd.pool.queue is not None or rd.pool.saturation is not None:
            out.append(dim(f"    Flow Control: {_fmt(rd.pool.queue)} queued, pool saturation "
                           f"{_fmt(rd.pool.saturation, 2)}"))
        for v in pv.pods:
            r = v.reading
            line = f"    {v.pod:<28} {mark.get(v.status, '  ')}{v.status:<9} {v.why}"
            out.append(warn(line) if v.status == "saturated" else line)
            out.append(dim(f"      {_fmt(r.computed)} computed prompt tok/s, {_fmt(r.output)} "
                           f"output tok/s, {_fmt(r.done, 2)} req/s; queue time "
                           f"{_latency(r.queue_time)}, ITL {_latency(r.itl)}"))
        out.append("")
    return "\n".join(out)


def render_summary(results: List[Tuple[Reading, PoolVerdict]],
                   bold: Callable[[str], str] = str, dim: Callable[[str], str] = str) -> str:
    """How often each status held, and each pod's hard capacity or its lower bound."""
    s = summarize(results)
    out = [bold(f"over {s['readings']} readings"),
           "  pool: " + ", ".join(f"{k} {n}" for k, n in sorted(s["pool"].items()))]
    for p in s["pods"]:
        out.append(f"    {p['pod']:<28} " + ", ".join(f"{k} {n}"
                                                    for k, n in sorted(p["status"].items())))
        if p["capacity"]:
            out.append("      hard capacity while saturated (median): " + ", ".join(
                f"{_fmt(p['capacity'][k])} {u}" for k, u in THROUGHPUT if k in p["capacity"])
                + (" (bound by " + ", ".join(RESOURCES[b] for b in p["binding"]) + ")"
                   if p["binding"] else ""))
        elif p["atLeast"]:
            out.append(dim("      never saturated; it delivered at least " + ", ".join(
                f"{_fmt(p['atLeast'][k])} {u}" for k, u in THROUGHPUT if k in p["atLeast"])))
    return "\n".join(out) + "\n"


def _window(rd: Reading) -> str:
    w = max((r.window for r in rd.pods), default=0)
    return f"{w:.0f}s" if w < 120 else f"{w / 60:.0f}m"


def _latency(s: Optional[float]) -> str:
    if s is None:
        return "no data"
    return f"{s * 1000:.0f} ms" if s < 1 else f"{s:.1f} s"

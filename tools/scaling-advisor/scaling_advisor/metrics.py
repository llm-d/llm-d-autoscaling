"""The Prometheus metrics the templates read: which component produces each, since which
release, and what it measures.

Versions are the first release whose source has the metric under this name: vLLM's git
history (vllm-project/vllm) and llm-d-router's (llm-d/llm-d-router). The EPP's metrics
are named `llm_d_epp_*` since llm-d-router v0.9.0; earlier releases had some of them under
other prefixes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

VLLM = "vLLM"
EPP = "llm-d-router EPP"
COORDINATOR = "llm-d-router Coordinator"
KSM = "kube-state-metrics"
PROMETHEUS = "Prometheus"


@dataclass(frozen=True)
class Metric:
    component: str
    kind: str               # counter | gauge | histogram
    since: str              # the component's first release with the metric, "" when unknown
    means: str
    needs: str = ""         # what must be configured for the component to emit it


CATALOG: Dict[str, Metric] = {
    "vllm:num_requests_running": Metric(
        VLLM, "gauge", "v0.2.3",
        "The requests the engine runs now, in its current batch."),
    "vllm:num_requests_waiting": Metric(
        VLLM, "gauge", "v0.2.3",
        "The requests waiting in the engine's queue for a place in the batch."),
    "vllm:kv_cache_usage_perc": Metric(
        VLLM, "gauge", "v0.9.2",
        "The share of the engine's KV cache blocks in use, from 0 to 1. It replaces "
        "vllm:gpu_cache_usage_perc."),
    "vllm:prompt_tokens_total": Metric(
        VLLM, "counter", "v0.3.1",
        "The prompt tokens of the prefills the engine finished, cached or not."),
    "vllm:prompt_tokens_by_source_total": Metric(
        VLLM, "counter", "v0.16.0",
        "The prompt tokens of the requests that finished their prefill, counted when the first "
        "token comes out, by where each came from: computed by the pod "
        "(source=\"local_compute\"), found in its prefix cache (\"local_cache_hit\") or "
        "received through a KV connector (\"external_kv_transfer\"). It counts requests that "
        "skip the cache, and does not count a preempted request's second prefill."),
    "vllm:prefix_cache_queries_total": Metric(
        VLLM, "counter", "v0.9.2",
        "The prompt tokens the engine looked up in its prefix cache, hit or not: every prompt "
        "token of a request that checked the cache, counted at admission. It equals the prompt "
        "tokens while prefix caching is on."),
    "vllm:prefix_cache_hits_total": Metric(
        VLLM, "counter", "v0.9.2",
        "The prompt tokens the engine found in its own prefix cache, counted at admission, "
        "out of those in prefix_cache_queries_total. It excludes tokens a KV connector "
        "supplies, which are in vllm:external_prefix_cache_hits_total."),
    "vllm:external_prefix_cache_hits_total": Metric(
        VLLM, "counter", "v0.12.0",
        "The prompt tokens a KV connector (cross-instance sharing or an offload tier) "
        "supplied instead of the engine computing them, counted at admission. It exists only "
        "with a KV connector, and is not part of vllm:prefix_cache_hits_total.",
        "a KV connector"),
    "vllm:generation_tokens_total": Metric(
        VLLM, "counter", "v0.3.1",
        "The output tokens the engine generated."),
    "vllm:request_success_total": Metric(
        VLLM, "counter", "v0.4.2",
        "The requests the engine finished, by finish reason."),
    "vllm:time_to_first_token_seconds": Metric(
        VLLM, "histogram", "v0.3.1",
        "The time from a request's arrival at the engine to its first output token."),
    "vllm:inter_token_latency_seconds": Metric(
        VLLM, "histogram", "v0.10.2",
        "The time between two output tokens of a request. It replaces "
        "vllm:time_per_output_token_seconds."),
    "vllm:request_queue_time_seconds": Metric(
        VLLM, "histogram", "v0.6.4",
        "The time a request waits in the engine's queue before it first runs."),
    "vllm:request_prompt_tokens": Metric(
        VLLM, "histogram", "v0.4.2",
        "The prompt length of each finished request, in tokens."),
    "llm_d_epp_request_total": Metric(
        EPP, "counter", "v0.9.0",
        "The requests the EPP processed. Behind a Coordinator, each phase it schedules "
        "counts once."),
    "llm_d_epp_request_error_total": Metric(
        EPP, "counter", "v0.9.0",
        "The requests the EPP failed, by error_code; ServiceUnavailable is a request no "
        "endpoint could take."),
    "llm_d_epp_flow_control_requests_total": Metric(
        EPP, "counter", "v0.10.0",
        "The requests Flow Control finalized, by outcome (dispatched, rejected or evicted). "
        "It counts a request when it leaves Flow Control, so a queued request shows only once "
        "it exits.",
        "the flowControl feature gate"),
    "llm_d_epp_request_ttft_seconds": Metric(
        EPP, "histogram", "v0.9.0",
        "The time from the EPP receiving a request to the first response byte, so it includes "
        "the wait in Flow Control's queue, which vllm:time_to_first_token_seconds does not."),
    "llm_d_epp_request_running": Metric(
        EPP, "gauge", "v0.9.0",
        "The requests the EPP is handling now."),
    "llm_d_epp_flow_control_queue_size": Metric(
        EPP, "gauge", "v0.9.0",
        "The requests Flow Control holds in its queue now, by priority and fairness_id.",
        "the flowControl feature gate"),
    "llm_d_epp_flow_control_request_queue_duration_seconds": Metric(
        EPP, "histogram", "v0.9.0",
        "The time a request spends in Flow Control, from enqueue to dispatch, rejection or "
        "eviction.",
        "the flowControl feature gate"),
    "llm_d_epp_flow_control_pool_saturation": Metric(
        EPP, "gauge", "v0.9.0",
        "The pool's saturation, which gates Flow Control's dispatch: 1 is the set point, "
        "above 1 is oversubscription. The stage label (prefill, decode, effective), since "
        "v0.11.0, splits it by P/D stage.",
        "the flowControl feature gate"),
    "llm_d_epp_inflight_requests": Metric(
        EPP, "gauge", "v0.10.0",
        "The requests in flight on each endpoint, as the in-flight load producer tracks "
        "them.",
        "an inflight-load-producer, listed or created for token-load-scorer, "
        "active-request-scorer or concurrency-detector"),
    "llm_d_epp_inflight_tokens": Metric(
        EPP, "gauge", "v0.10.0",
        "The tokens in flight on each endpoint: uncached prompt tokens, optionally plus the "
        "estimated output.",
        "an inflight-load-producer, listed or created for token-load-scorer, "
        "active-request-scorer or concurrency-detector"),
    "llm_d_epp_prefix_prompt_tokens": Metric(
        EPP, "histogram", "v1.0.0",
        "The prompt tokens of each request the EPP's prefix cache producer scored, recorded "
        "before the request is sent: the rate of its _sum is the prompt tokens per second "
        "offered, by endpoint_role.",
        "an approx- or precise-prefix-cache-producer; endpoint_role=\"prefill\" needs a "
        "scheduling profile named prefill"),
    "llm_d_epp_fairness_id_resolved_total": Metric(
        EPP, "counter", "v1.1.0",
        "The requests the EPP resolved a fairness ID for, by fairness_id, source and "
        "inference_pool, counted on arrival just before admission, with Flow Control on or off. "
        "Unlike request_total, it includes requests the EPP then sheds or Flow Control rejects "
        "or evicts. A retry counts again, and so does each phase behind a Coordinator. It "
        "misses a body the EPP rejects first (413, 408, request-body-budget 429, parse error). "
        "A fairness ID's series starts at its first request, so rate() skips that one."),
    "llm_d_epp_request_input_tokens": Metric(
        EPP, "histogram", "v0.9.0",
        "The prompt tokens of each request the EPP saw complete, observed once when the response "
        "ends, from the `usage` the model server reports. A response without usage adds "
        "nothing (it is not counted as 0), so a mean over _sum and _count covers only the "
        "requests that reported usage.",
        "usage in every response: requestHandler.requestStreamUsage (v1.1.0), or clients that "
        "send stream_options.include_usage, or vLLM --enable-force-include-usage"),
    "llm_d_epp_request_cached_tokens": Metric(
        EPP, "histogram", "v0.9.0",
        "The prompt tokens the model server reports as cached for each completed request: its "
        "prefix-cache hits plus, in vLLM, the tokens a KV connector or an offload tier "
        "supplied. Observed only when usage carries prompt_tokens_details, so it has no series "
        "without vLLM --enable-prompt-tokens-details.",
        "vLLM --enable-prompt-tokens-details, and usage in every response"),
    "llm_d_epp_request_output_tokens": Metric(
        EPP, "histogram", "v0.9.0",
        "The output tokens of each request the EPP saw complete, from the `usage` the model "
        "server reports. A response without usage adds nothing.",
        "usage in every response: requestHandler.requestStreamUsage (v1.1.0), or clients that "
        "send stream_options.include_usage, or vLLM --enable-force-include-usage"),
    "llm_d_epp_ready_endpoints": Metric(
        EPP, "gauge", "v0.9.0",
        "The endpoints the EPP sees Ready with fresh metrics (under 2 s old), by pool name: "
        "the Ready pods the InferencePool selects, times its target ports and data-parallel "
        "ranks. A LeaderWorkerSet's leaders are the pods, so it counts groups. Written every 5 s; "
        "0 when no endpoint has fresh metrics. Each EPP replica reports the whole pool."),
    "llm_d_epp_average_queue_size": Metric(
        EPP, "gauge", "v0.9.0",
        "The mean requests waiting in the model servers' queues, over the endpoints with fresh "
        "metrics, by pool name. Written every 5 s. Through v1.1.0 it keeps its last value when no "
        "endpoint has fresh metrics (the pool's ready_endpoints is then 0). Each EPP replica "
        "reports the whole pool."),
    "llm_d_epp_average_kv_cache_utilization": Metric(
        EPP, "gauge", "v0.9.0",
        "The mean KV-cache usage of the model servers, from 0 to 1, over the endpoints with "
        "fresh metrics, by pool name. Written every 5 s. Through v1.1.0 it keeps its last value "
        "when no endpoint has fresh metrics (the pool's ready_endpoints is then 0). Each EPP "
        "replica reports the whole pool."),
    "llm_d_epp_request_outcome_total": Metric(
        EPP, "counter", "v1.1.0",
        "The requests the EPP finished, by outcome (completed, rejected, evicted, cancelled "
        "or failed) and reason, counted once when the stream ends."),
    "llm_d_epp_request_body_budget_rejections_total": Metric(
        EPP, "counter", "v1.1.0",
        "The requests the EPP rejected with HTTP 429 because its request-body memory budget "
        "was full. They are in request_error_total, not in request_total."),
    "llm_d_epp_flow_control_detector_capacity": Metric(
        EPP, "gauge", "v1.1.0",
        "The aggregate capacity of the endpoints a concurrency detector evaluated, by "
        "detector, stage and unit (requests or tokens): the denominator of the pool "
        "saturation.",
        "the flowControl feature gate and a concurrency-detector that Flow Control evaluates "
        "(the flowControl saturationDetector, or a child of its max-saturation-detector)"),
    "up": Metric(
        PROMETHEUS, "gauge", "any release",
        "1 when Prometheus's last scrape of a target succeeded, 0 when it failed, by job. It "
        "exists even when the target exports nothing, so a query can tell a scrape outage from "
        "an idle service."),
    "kube_deployment_spec_replicas": Metric(
        KSM, "gauge", "v1.0.0",
        "The replicas a Deployment's spec asks for."),
    "kube_deployment_status_replicas_ready": Metric(
        KSM, "gauge", "v2.2.0",
        "The replicas of a Deployment whose pods are Ready."),
    "kube_statefulset_replicas": Metric(
        KSM, "gauge", "v1.0.0",
        "The replicas a StatefulSet's spec asks for. A LeaderWorkerSet's leader "
        "StatefulSet has one per group."),
    "kube_statefulset_status_replicas_ready": Metric(
        KSM, "gauge", "v1.2.0",
        "The replicas of a StatefulSet whose pods are Ready."),
}

# Components by name prefix, for a metric the catalog does not list.
PREFIXES = [("vllm:", VLLM), ("llm_d_epp_", EPP), ("llm_d_coordinator_", COORDINATOR),
            ("kube_", KSM)]
SUFFIXES = ("_bucket", "_sum", "_count")


def base(name: str) -> str:
    """A histogram's name without its _bucket, _sum or _count series suffix."""
    for s in SUFFIXES:
        if name.endswith(s) and name[:-len(s)] in CATALOG:
            return name[:-len(s)]
    return name


def lookup(name: str) -> Optional[Metric]:
    m = CATALOG.get(base(name))
    if m:
        return m
    comp = next((c for p, c in PREFIXES if name.startswith(p)), "")
    return Metric(comp, "", "", "") if comp else None


def in_query(query: str) -> List[str]:
    """The metrics a PromQL query selects, by base name, in order."""
    from .check import selectors        # check imports eppconfig, which imports this module
    return list(dict.fromkeys(base(m) for m, _ in selectors(query)))


def entry(name: str) -> dict:
    """One metric for the dashboard: its component, kind, release and meaning."""
    m = lookup(name)
    return {"name": name, "component": m.component if m else "",
            "kind": m.kind if m else "", "since": m.since if m else "",
            "means": m.means if m else "", "needs": m.needs if m else ""}

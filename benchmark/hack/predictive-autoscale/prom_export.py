#!/usr/bin/env python3
"""In-cluster Prometheus time-series exporter for autoscaling episodes.

Queries the cluster's local kube-prometheus-stack Prometheus instance directly
via the Kubernetes API Server service proxy (`kubectl get --raw ...`),
capturing KEDA, kube-state-metrics, PrometheusRule recording rules, EPP
predictive autoscaler gauges, and vLLM metrics at 5s resolution.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from concurrent import futures
import json
import logging
from pathlib import Path
import re
import subprocess
import types
from typing import Any
import urllib.parse

# Metric families exported for every autoscaling episode.
AUTOSCALE_FAMILIES: Mapping[str, str] = types.MappingProxyType({
    "autoscale": r"llm_d_epp_autoscaling_.+",
    "recording": r"(?:epp|autoscale):.+",
    "epp": (
        r"llm_d_epp_(?:inflight_|flow_control_|request_ttft_|"
        r"request_streaming_tpot_|request_predicted_|request_running|"
        r"request_total|request_error_total|ready_endpoints).*"
    ),
    "vllm": (
        r"vllm:(?:num_requests_(?:running|waiting)|kv_cache_usage_perc|"
        r"num_preemptions_total|prefix_cache_(?:hits|queries)_total|"
        r"request_success_total|prompt_tokens_total|generation_tokens_total|"
        r"(?:time_to_first_token|inter_token_latency|request_queue_time|"
        r"request_prefill_time|request_decode_time)_seconds_(?:bucket|count|sum))"
    ),
    "k8s": (
        r"kube_deployment_status_replicas(?:_ready|_available|_unavailable)?|"
        r"kube_deployment_spec_replicas|"
        r"kube_horizontalpodautoscaler_status_(?:desired|current)_replicas"
    ),
    "keda": r"keda_scaler_metrics_value",
    "up": r"up",
})

_SKIPPED_SUFFIXES = ("_created",)

RawGet = Callable[[str], Mapping[str, Any]]


def proxy_base_path(
    prometheus_namespace: str = "monitoring",
    prometheus_service: str = "prometheus-operated",
    port: int = 9090,
) -> str:
    """Returns the Kubernetes API server proxy path to in-cluster Prometheus."""
    return (
        f"/api/v1/namespaces/{prometheus_namespace}/services/"
        f"http:{prometheus_service}:{port}/proxy/api/v1/"
    )


def kubectl_raw_getter(
    kubeconfig: str = "",
    *,
    context: str = "",
    timeout_s: float = 60.0,
) -> RawGet:
    """Returns a RawGet callable backed by `kubectl get --raw`."""

    def _get(path: str) -> Mapping[str, Any]:
        cmd = ["kubectl"]
        if kubeconfig:
            cmd.extend(["--kubeconfig", kubeconfig])
        if context:
            cmd.extend(["--context", context])
        cmd.extend(["get", "--raw", path])
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if proc.returncode != 0:
            return {
                "status": "error",
                "error": proc.stderr.strip() or f"kubectl rc={proc.returncode}",
            }
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            return {"status": "error", "error": f"invalid json: {e}"}

    return _get


def build_selector_queries(
    metric_names: Sequence[str],
    pattern: str,
    namespace: str,
    family: str,
) -> list[str]:
    """Builds per-metric PromQL selectors scoped to one run namespace."""
    regex = re.compile(pattern)
    matched = sorted(
        name
        for name in set(metric_names)
        if regex.fullmatch(name) and not name.endswith(_SKIPPED_SUFFIXES)
    )
    queries: list[str] = []
    for name in matched:
        if family == "recording":
            queries.append(f'{name}{{target_namespace="{namespace}"}}')
        else:
            queries.append(f'{name}{{namespace="{namespace}"}}')
    return queries


def export_episode_prometheus(
    namespace: str,
    start_epoch: float,
    end_epoch: float,
    raw_get: RawGet,
    *,
    prometheus_namespace: str = "monitoring",
    prometheus_service: str = "prometheus-operated",
    port: int = 9090,
    step_s: float = 5.0,
    pad_s: float = 30.0,
    families: Mapping[str, str] | None = None,
    parallelism: int = 4,
) -> dict[str, Mapping[str, Any]]:
    """Exports all autoscaling metric families from in-cluster Prometheus."""
    if families is None:
        families = AUTOSCALE_FAMILIES
    base = proxy_base_path(prometheus_namespace, prometheus_service, port=port)
    lo = start_epoch - pad_s
    hi = end_epoch + pad_s

    names_params = urllib.parse.urlencode(
        {"start": f"{lo:.3f}", "end": f"{hi:.3f}"}
    )
    names_resp = raw_get(f"{base}label/__name__/values?{names_params}")
    if names_resp.get("status") != "success":
        err = {
            "status": "error",
            "error": f"label/__name__/values failed: {names_resp}",
        }
        return {fam: err for fam in families}
    names = [str(n) for n in names_resp.get("data") or []]

    def _fetch(query: str) -> Mapping[str, Any]:
        params = urllib.parse.urlencode({
            "query": query,
            "start": f"{lo:.3f}",
            "end": f"{hi:.3f}",
            "step": f"{step_s:g}s",
        })
        return raw_get(f"{base}query_range?{params}")

    out: dict[str, Mapping[str, Any]] = {}
    with futures.ThreadPoolExecutor(max_workers=parallelism) as pool:
        for family, pattern in families.items():
            queries = build_selector_queries(names, pattern, namespace, family)
            series: list[Any] = []
            errors: list[str] = []
            for resp in pool.map(_fetch, queries):
                if resp.get("status") == "success":
                    series.extend((resp.get("data") or {}).get("result") or [])
                else:
                    errors.append(str(resp.get("error", resp)))
            merged: dict[str, Any] = {
                "status": "error" if errors else "success",
                "data": {"resultType": "matrix", "result": series},
                "queries": queries,
            }
            if errors:
                merged["error"] = "; ".join(errors)
            out[family] = merged
    return out


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export EPP/vLLM/KEDA/k8s Prometheus series for an autoscaling run."
    )
    parser.add_argument(
        "--namespace", required=True, help="Target llm-d benchmark namespace."
    )
    parser.add_argument(
        "--start-epoch", type=float, required=True, help="Episode start Unix epoch (s)."
    )
    parser.add_argument(
        "--end-epoch", type=float, required=True, help="Episode end Unix epoch (s)."
    )
    parser.add_argument(
        "--out", required=True, help="Output JSON file path."
    )
    parser.add_argument(
        "--kubeconfig", default="", help="Optional kubeconfig path."
    )
    parser.add_argument(
        "--kube-context", default="", help="Optional kubectl context name."
    )
    parser.add_argument(
        "--prometheus-namespace",
        default="monitoring",
        help="Namespace of in-cluster Prometheus (default: %(default)s).",
    )
    parser.add_argument(
        "--prometheus-service",
        default="prometheus-operated",
        help="Service name of in-cluster Prometheus (default: %(default)s).",
    )
    parser.add_argument(
        "--prometheus-port",
        type=int,
        default=9090,
        help="Service port of in-cluster Prometheus (default: %(default)s).",
    )
    parser.add_argument(
        "--step-s",
        type=float,
        default=5.0,
        help="Query range step in seconds (default: %(default)s).",
    )
    parser.add_argument(
        "--pad-s",
        type=float,
        default=30.0,
        help="Padding seconds before start and after end (default: %(default)s).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = _parse_args(argv)
    raw_get = kubectl_raw_getter(args.kubeconfig, context=args.kube_context)
    exported = export_episode_prometheus(
        namespace=args.namespace,
        start_epoch=args.start_epoch,
        end_epoch=args.end_epoch,
        raw_get=raw_get,
        prometheus_namespace=args.prometheus_namespace,
        prometheus_service=args.prometheus_service,
        port=args.prometheus_port,
        step_s=args.step_s,
        pad_s=args.pad_s,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(exported, indent=2) + "\n", encoding="utf-8")
    total_series = sum(
        len(((v.get("data") or {}).get("result")) or []) for v in exported.values()
    )
    logging.info(
        "Exported %d Prometheus series across %d families to %s.",
        total_series,
        len(exported),
        out_path,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

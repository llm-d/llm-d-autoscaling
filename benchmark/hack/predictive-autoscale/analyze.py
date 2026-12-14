#!/usr/bin/env python3
"""Analysis, hindsight-Oracle bounding, and optional plotting for autoscaling runs.

Reads raw `inference-perf` per-request lifecycle JSON (unpacked or inside
`workspace.tar.zst`), optional 5s Kubernetes timeline JSONL, and fault audit
records; computes headline SLO/cost/stability metrics alongside the hindsight
Oracle lower bound; and emits `summary.json`, `summary.csv`, `report.md`, and
optional Matplotlib plots (`--plots`).

Supports two input modes:
  1. Multi-arm campaign directories (`--run-dirs <dir>...`), where each
     directory holds a `spec.yaml` and `<arm>/rep<N>/` subdirectories.
  2. Standalone `llm-d-benchmark` results directory (`--results-dir <dir>`),
     paired with optional `--workload <profile.yaml.in>` and `--timeline`.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import csv
import dataclasses
import datetime
import io
import json
import logging
import math
from pathlib import Path
import subprocess
import tarfile
from typing import Any

import yaml


DEFAULT_MAX_ERROR_RATE = 0.99
DEFAULT_MAX_UNSCHEDULED_POD_S = 420.0
_NODE_LOSS_REASONS = frozenset({
    "Terminated",
    "NodeShutdown",
    "Shutdown",
    "Evicted",
})


def _parse_event_epoch(val: Any) -> float | None:
    """Parses a float epoch or ISO-8601 timestamp into epoch seconds."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            pass
        try:
            return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def classify_unplanned_disruptions(
    timeline_entries: Sequence[Mapping[str, Any]],
    executed_faults: Sequence[Mapping[str, Any]],
    window_start: float,
    window_end: float,
    *,
    scaleup_events_doc: Mapping[str, Any] | None = None,
    max_unscheduled_pod_s: float = DEFAULT_MAX_UNSCHEDULED_POD_S,
) -> list[str]:
    """Identifies unplanned spot preemptions, stockouts, or crashes during an episode."""
    scripted_epp_windows = [
        (float(f["executed_epoch"]) - 5.0, float(f["executed_epoch"]) + 45.0)
        for f in executed_faults
        if f.get("kind") == "epp_restart" and f.get("executed_epoch") is not None
    ]
    scripted_quota_windows: list[tuple[float, float]] = []
    for f in executed_faults:
        if f.get("kind") == "quota_cap" and f.get("executed_epoch") is not None:
            lo = float(f["executed_epoch"]) - 5.0
            hi = (
                float(f["reverted_epoch"]) + 45.0
                if f.get("reverted_epoch") is not None
                else window_end + 60.0
            )
            scripted_quota_windows.append((lo, hi))
    scripted_kill_pods: set[str] = set()
    for f in executed_faults:
        if f.get("kind") == "pod_kill_wave":
            scripted_kill_pods.update(f.get("affected_pods") or [])

    def _in_quota_window(ts: float) -> bool:
        return any(lo <= ts <= hi for lo, hi in scripted_quota_windows)

    unplanned: list[str] = []
    seen: set[str] = set()

    def _add(desc: str) -> None:
        if desc not in seen:
            seen.add(desc)
            unplanned.append(desc)

    if scaleup_events_doc:
        gave_up = scaleup_events_doc.get("gave_up")
        if gave_up and not scripted_quota_windows:
            _add(f"cluster autoscaler gave up: {gave_up}")
        for ev in scaleup_events_doc.get("events") or []:
            if str(ev.get("reason") or "") != "FailedScaleUp":
                continue
            ev_first = _parse_event_epoch(ev.get("first"))
            ev_last = _parse_event_epoch(ev.get("last"))
            if ev_first is not None or ev_last is not None:
                ev_lo = ev_first if ev_first is not None else ev_last
                ev_hi = ev_last if ev_last is not None else ev_first
                assert ev_lo is not None and ev_hi is not None
                overlaps = (ev_hi >= window_start - 60.0) and (
                    ev_lo <= window_end + 60.0
                )
                in_quota = any(
                    lo <= ev_lo and ev_hi <= hi for lo, hi in scripted_quota_windows
                )
            else:
                overlaps = True
                in_quota = bool(scripted_quota_windows)
            if overlaps and not in_quota:
                pod_ref = str(ev.get("pod") or "").strip()
                msg = str(ev.get("message") or "").strip()
                prefix = (
                    f"cluster autoscaler FailedScaleUp on {pod_ref}"
                    if pod_ref
                    else "cluster autoscaler FailedScaleUp"
                )
                _add(f"{prefix}: {msg}" if msg else prefix)

    prev_restarts: dict[str, int] = {}
    epp_uids_seen: set[str] = set()
    serving_dep_snapshots = 0
    serving_dep_spec_pos = False
    serving_dep_ready_sum = 0
    has_pod_records = False
    unsched_start: dict[str, float] = {}
    unsched_max_s: dict[str, tuple[str, float]] = {}
    dep_shortfall_start: float | None = None
    dep_shortfall_max_s = 0.0

    for entry in timeline_entries:
        ts = float(entry.get("epoch") or 0.0)
        if ts < window_start - 5.0 or ts > window_end + 5.0:
            continue

        dep_spec = 0
        dep_ready = 0
        saw_serving_dep = False
        for dep in entry.get("deployments") or []:
            dep_name = str(dep.get("name") or "")
            if "decode" in dep_name or "prefill" in dep_name:
                saw_serving_dep = True
                dep_spec += int(dep.get("spec_replicas") or 0)
                dep_ready += int(dep.get("ready_replicas") or 0)
        if saw_serving_dep:
            serving_dep_snapshots += 1
            if dep_spec > 0:
                serving_dep_spec_pos = True
            serving_dep_ready_sum += dep_ready
            if dep_spec > 0 and dep_ready < dep_spec and not _in_quota_window(ts):
                if dep_shortfall_start is None:
                    dep_shortfall_start = ts
                else:
                    dep_shortfall_max_s = max(
                        dep_shortfall_max_s, ts - dep_shortfall_start
                    )
            else:
                dep_shortfall_start = None

        cur_unsched_uids: set[str] = set()
        for pod in entry.get("pods") or []:
            has_pod_records = True
            name = str(pod.get("name") or "")
            uid = str(pod.get("uid") or name)
            role = str(pod.get("role") or "")
            phase = str(pod.get("phase") or "")
            reason = str(pod.get("reason") or "")
            msg = str(pod.get("message") or "")
            restarts = int(pod.get("restarts") or 0)

            if (
                reason in _NODE_LOSS_REASONS or "node shutdown" in msg.lower()
            ) and name not in scripted_kill_pods:
                _add(
                    f"unplanned node-loss on {role} pod {name}: {reason} {msg}".strip()
                )

            if role in ("epp", "loadgen"):
                prev = prev_restarts.get(uid)
                if prev is not None and restarts > prev:
                    in_scripted = role == "epp" and any(
                        lo <= ts <= hi for lo, hi in scripted_epp_windows
                    )
                    if not in_scripted:
                        _add(
                            f"unplanned container restart on {role} pod {name}"
                            f" ({prev}->{restarts})"
                        )
                prev_restarts[uid] = restarts

            if role == "epp" and uid:
                if epp_uids_seen and uid not in epp_uids_seen:
                    in_scripted = any(
                        lo <= ts <= hi for lo, hi in scripted_epp_windows
                    )
                    if not in_scripted:
                        _add(f"unplanned EPP pod replacement: {name}")
                epp_uids_seen.add(uid)

            if (
                role in ("decode", "prefill")
                and phase == "Pending"
                and not pod.get("node")
                and not _in_quota_window(ts)
            ):
                cur_unsched_uids.add(uid)
                if uid not in unsched_start:
                    unsched_start[uid] = ts
                dur = ts - unsched_start[uid]
                prev_name, prev_dur = unsched_max_s.get(uid, (name, 0.0))
                if dur >= prev_dur:
                    unsched_max_s[uid] = (name or prev_name, dur)

        for uid in list(unsched_start):
            if uid not in cur_unsched_uids:
                del unsched_start[uid]

    if (
        serving_dep_snapshots > 0
        and serving_dep_spec_pos
        and serving_dep_ready_sum == 0
        and not scripted_quota_windows
    ):
        _add(
            "zero ready serving replicas throughout episode"
            " (avg_ready_replicas == 0)"
        )

    if has_pod_records:
        for _, (pod_name, max_dur) in sorted(unsched_max_s.items()):
            if max_dur > max_unscheduled_pod_s:
                _add(
                    f"sustained unscheduled Pending pod {pod_name} for {max_dur:.0f}s"
                    f" (> {max_unscheduled_pod_s:.0f}s)"
                )
    elif dep_shortfall_max_s > max_unscheduled_pod_s:
        _add(
            f"sustained replica shortfall (ready < spec) for"
            f" {dep_shortfall_max_s:.0f}s (> {max_unscheduled_pod_s:.0f}s)"
        )

    return unplanned


@dataclasses.dataclass(frozen=True)
class StageSpec:
    rate: float
    duration_s: int


@dataclasses.dataclass(frozen=True)
class StreamSpec:
    name: str
    priority_class: str = "all"
    start_offset_s: int = 0
    stages: tuple[StageSpec, ...] = ()


@dataclasses.dataclass(frozen=True)
class SloSpec:
    ttft_s: float = 2.0
    tpot_s: float = 0.08
    critical_ttft_s: float | None = None
    critical_tpot_s: float | None = None


@dataclasses.dataclass(frozen=True)
class RunSpec:
    """Portable experiment specification parsed from spec.yaml or CLI flags."""

    name: str
    family: str = "A"
    topology: str = "colocated"
    min_replicas: int = 1
    max_replicas: int = 8
    min_prefill_replicas: int = 1
    repeats: int = 1
    post_drain_s: int = 300
    slo: SloSpec = dataclasses.field(default_factory=SloSpec)
    arm_params: Mapping[str, Any] = dataclasses.field(default_factory=dict)
    arms: tuple[str, ...] = ()
    streams: tuple[StreamSpec, ...] = ()

    @property
    def episode_load_duration_s(self) -> int:
        if not self.streams:
            return 0
        return max(
            st.start_offset_s + sum(s.duration_s for s in st.stages)
            for st in self.streams
        )


@dataclasses.dataclass(frozen=True)
class EpisodeMetrics:
    """Aggregated metrics for one (spec, arm, rep) autoscaling episode."""

    spec_name: str
    family: str
    arm: str
    rep: int
    valid: bool
    total_requests: int
    success_requests: int
    error_rate: float
    slo_attainment: float
    critical_slo_attainment: float
    ttft_p50_s: float
    ttft_p90_s: float
    ttft_p99_s: float
    tpot_p50_s: float
    tpot_p90_s: float
    tpot_p99_s: float
    avg_replicas: float
    avg_ready_replicas: float
    peak_desired_replicas: int
    gpu_hours: float
    oracle_gpu_hours: float
    oracle_overhead_pct: float
    peak_overshoot_ratio: float
    drain_time_s: float
    scale_up_events: int
    flaps_per_hour: float
    duration_s: float


# Default capacity priors used when neither --single-replica-rps nor
# arm_params overrides are provided.
_DEFAULT_ARM_PARAMS: Mapping[str, float] = {
    "PEAK_PREFILL_THROUGHPUT": 12000.0,
    "PREFILL_BASE_S": 0.015,
    "DEFAULT_PROMPT_TOKENS": 512.0,
    "DEFAULT_OUTPUT_TOKENS": 128.0,
    "DEFAULT_OUTPUT_CV2": 0.25,
    "MAX_NUM_SEQS": 64.0,
    "KV_TOKEN_BUDGET": 65536.0,
    "KV_RESERVE_FRACTION": 0.10,
    "TPOT_BASE_S": 0.015,
    "TPOT_STEP_SLOPE": 0.001,
    "TPOT_MEM_SLOPE": 1e-6,
    "INITIAL_ETA": 0.80,
}


def parse_spec(text: str) -> RunSpec:
    """Parses a portable run spec.yaml into a RunSpec."""
    raw = yaml.safe_load(text) or {}
    slo_raw = raw.get("slo") or {}
    slo = SloSpec(
        ttft_s=float(slo_raw.get("ttft_s", 2.0)),
        tpot_s=float(slo_raw.get("tpot_s", 0.08)),
        critical_ttft_s=(
            float(slo_raw["critical_ttft_s"])
            if slo_raw.get("critical_ttft_s") is not None
            else None
        ),
        critical_tpot_s=(
            float(slo_raw["critical_tpot_s"])
            if slo_raw.get("critical_tpot_s") is not None
            else None
        ),
    )
    arms_raw = raw.get("arms") or []
    arms = tuple(
        str(a["name"]) if isinstance(a, Mapping) else str(a) for a in arms_raw
    )
    streams: list[StreamSpec] = []
    for st in raw.get("streams") or []:
        stages = tuple(
            StageSpec(
                rate=float(s.get("rate", 0.0)),
                duration_s=int(s.get("duration_s", s.get("duration", 0))),
            )
            for s in (st.get("stages") or [])
        )
        streams.append(
            StreamSpec(
                name=str(st.get("name", "main")),
                priority_class=str(st.get("priority_class", "all")),
                start_offset_s=int(st.get("start_offset_s", 0)),
                stages=stages,
            )
        )
    return RunSpec(
        name=str(raw.get("name", "unnamed")),
        family=str(raw.get("family", "A")),
        topology=str(raw.get("topology", "colocated")),
        min_replicas=int(raw.get("min_replicas", 1)),
        max_replicas=int(raw.get("max_replicas", 8)),
        min_prefill_replicas=int(raw.get("min_prefill_replicas", 1)),
        repeats=int(raw.get("repeats", 1)),
        post_drain_s=int(raw.get("post_drain_s", 300)),
        slo=slo,
        arm_params=dict(raw.get("arm_params") or {}),
        arms=arms,
        streams=tuple(streams),
    )


def _percentile(values: Sequence[float], q: float) -> float:
    """Computes linear-interpolated percentile q in [0, 100] without NumPy."""
    if not values:
        return float("nan")
    s = sorted(values)
    if len(s) == 1:
        return float(s[0])
    pos = (q / 100.0) * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    frac = pos - lo
    return float(s[lo] + frac * (s[hi] - s[lo]))


def _extract_request_latencies(
    record: Mapping[str, Any],
) -> tuple[float | None, float | None, bool]:
    """Extracts (ttft_s, tpot_s, ok) from one inference-perf per-request record."""
    if record.get("error"):
        return None, None, False
    info = record.get("info") or {}
    resp_metrics = info.get("response_metrics") or {}
    start = record.get("start_time")
    end = record.get("end_time")
    output_tokens = int(
        resp_metrics.get("output_tokens") or info.get("output_tokens") or 0
    )

    ttft = record.get("ttft")
    tpot = record.get("tpot")
    token_times = (
        resp_metrics.get("output_token_times")
        or info.get("output_token_times")
        or record.get("output_token_times")
    )
    if ttft is None and start is not None and token_times:
        ttft = float(token_times[0]) - float(start)
    if ttft is None and start is not None and end is not None:
        ttft = float(end) - float(start)

    if tpot is None and token_times and len(token_times) > 1:
        tpot = (float(token_times[-1]) - float(token_times[0])) / float(
            len(token_times) - 1
        )
    elif (
        tpot is None
        and ttft is not None
        and start is not None
        and end is not None
        and output_tokens > 1
    ):
        decode_s = max(0.0, (float(end) - float(start)) - float(ttft))
        tpot = decode_s / float(output_tokens - 1)

    ttft_f = float(ttft) if ttft is not None else None
    tpot_f = float(tpot) if tpot is not None else 0.0
    return ttft_f, tpot_f, True


def _infer_single_replica_rps(spec: RunSpec) -> float:
    """Estimates single-replica SLO RPS capacity from hardware constants."""
    p = {**_DEFAULT_ARM_PARAMS, **spec.arm_params}
    v_p = float(p["PEAK_PREFILL_THROUGHPUT"])
    t_pf_base = float(p["PREFILL_BASE_S"])
    prompt_tok = float(p["DEFAULT_PROMPT_TOKENS"])
    out_tok = float(p["DEFAULT_OUTPUT_TOKENS"])
    cv2 = float(p["DEFAULT_OUTPUT_CV2"])
    s_cfg = float(p["MAX_NUM_SEQS"])
    b_kv = float(p["KV_TOKEN_BUDGET"]) * (1.0 - float(p["KV_RESERVE_FRACTION"]))
    t_base = float(p["TPOT_BASE_S"])
    a_step = float(p["TPOT_STEP_SLOPE"])
    a_mem = float(p["TPOT_MEM_SLOPE"])
    s_tpot = float(spec.slo.tpot_s)

    t_pf = t_pf_base + prompt_tok / max(v_p, 1.0)
    m_bar = prompt_tok + 0.5 * out_tok * (1.0 + cv2)
    n_kv = max(1.0, b_kv / max(m_bar, 1.0))
    n_tpot = max(
        1.0,
        max(1e-4, s_tpot - t_base) / max(1e-9, a_step + a_mem * m_bar),
    )
    n_eff = min(s_cfg, n_kv, n_tpot)
    t_dec = out_tok * min(s_tpot, t_base + (a_step + a_mem * m_bar) * n_eff)
    return n_eff / max(n_eff * t_pf + t_dec, 1e-4)


def compute_oracle_bound(
    spec: RunSpec,
    total_duration_s: float,
    single_replica_rps: float,
) -> tuple[float, int]:
    """Returns (oracle_gpu_hours, oracle_peak_replicas) over [0, total_duration_s]."""
    eta = float(spec.arm_params.get("INITIAL_ETA", 0.80))
    horizon = max(1, int(math.ceil(total_duration_s)))
    demand = [0.0] * horizon
    for stream in spec.streams:
        cursor = stream.start_offset_s
        for st in stream.stages:
            lo = min(horizon, max(0, cursor))
            hi = min(horizon, max(0, cursor + st.duration_s))
            for idx in range(lo, hi):
                demand[idx] += st.rate
            cursor += st.duration_s

    denom = max(eta * single_replica_rps, 1e-6)
    total_req = 0
    peak_req = spec.min_replicas
    for d in demand:
        r = max(spec.min_replicas, min(spec.max_replicas, int(math.ceil(d / denom))))
        total_req += r
        if r > peak_req:
            peak_req = r
    return float(total_req) / 3600.0, peak_req


def _timeline_series(
    entries: Sequence[Mapping[str, Any]],
    t0: float,
    t_end: float,
) -> tuple[list[float], list[float], list[float], list[float]]:
    """Extracts (rel_t, provisioned, ready, desired) lists from k8s_timeline."""
    ts: list[float] = []
    prov: list[float] = []
    ready: list[float] = []
    desired: list[float] = []
    for entry in entries:
        epoch = float(entry.get("epoch") or 0.0)
        if epoch < t0 - 5.0 or epoch > t_end + 5.0:
            continue
        p_sum = 0
        r_sum = 0
        d_sum = 0
        for dep in entry.get("deployments") or []:
            name = str(dep.get("name") or "")
            if "decode" in name or "prefill" in name:
                p_sum += int(dep.get("replicas") or dep.get("spec_replicas") or 0)
                r_sum += int(dep.get("ready_replicas") or 0)
                d_sum += int(dep.get("spec_replicas") or 0)
        hpa_desired = sum(
            int(h.get("desired_replicas") or 0) for h in (entry.get("hpas") or [])
        )
        if hpa_desired > 0:
            d_sum = hpa_desired
        ts.append(epoch - t0)
        prov.append(float(p_sum))
        ready.append(float(r_sum))
        desired.append(float(d_sum))
    return ts, prov, ready, desired


def _parse_per_request_text(text: str) -> list[dict[str, Any]]:
    """Loads per-request JSON, recovering complete records if truncated."""
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        idx = text.find("[")
        if idx < 0:
            return []
        idx += 1
        out: list[dict[str, Any]] = []
        n = len(text)
        while idx < n:
            while idx < n and text[idx] in " \r\n\t,":
                idx += 1
            if idx >= n or text[idx] == "]":
                break
            try:
                obj, end_idx = decoder.raw_decode(text, idx)
            except json.JSONDecodeError:
                break
            if isinstance(obj, dict):
                out.append(obj)
            idx = end_idx
        return out


def _load_per_request_records(path: Path) -> list[dict[str, Any]]:
    return _parse_per_request_text(path.read_text(encoding="utf-8"))


def _load_results_dir_records(results_dir: Path) -> list[dict[str, Any]]:
    """Reads per_request_lifecycle_metrics.json directly or from workspace.tar.zst."""
    direct = results_dir / "per_request_lifecycle_metrics.json"
    if direct.exists():
        return _load_per_request_records(direct)
    archive = results_dir / "workspace.tar.zst"
    if not archive.exists():
        raise FileNotFoundError(
            f"{results_dir}: neither per_request_lifecycle_metrics.json nor workspace.tar.zst"
        )
    raw = subprocess.run(
        ["zstd", "-dc", str(archive)], check=True, capture_output=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        for member in tar.getmembers():
            if Path(member.name).name == "per_request_lifecycle_metrics.json":
                extracted = tar.extractfile(member)
                if extracted is not None:
                    return _parse_per_request_text(extracted.read().decode("utf-8"))
    return []


def _read_timeline_jsonl(timeline_path: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not timeline_path.exists():
        return entries
    for lineno, line in enumerate(
        timeline_path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError as exc:
            logging.warning(
                "Skipping malformed JSONL line %d in %s: %s",
                lineno,
                timeline_path,
                exc,
            )
    return entries


def _compute_episode_from_parts(
    spec: RunSpec,
    arm_name: str,
    rep: int,
    valid: bool,
    t0: float,
    t_end: float,
    stream_records: Sequence[tuple[StreamSpec, Sequence[Mapping[str, Any]]]],
    timeline_entries: Sequence[Mapping[str, Any]],
    faults_exec: Sequence[Mapping[str, Any]],
    *,
    single_replica_rps: float = 0.0,
    scaleup_events_doc: Mapping[str, Any] | None = None,
) -> tuple[EpisodeMetrics, dict[str, Any]]:
    duration_s = max(1.0, t_end - t0)

    ttfts: list[float] = []
    tpots: list[float] = []
    total_reqs = 0
    success_reqs = 0
    slo_met = 0
    crit_total = 0
    crit_met = 0

    for stream, records in stream_records:
        s_ttft = (
            spec.slo.critical_ttft_s
            if stream.priority_class == "critical"
            and spec.slo.critical_ttft_s is not None
            else spec.slo.ttft_s
        )
        s_tpot = (
            spec.slo.critical_tpot_s
            if stream.priority_class == "critical"
            and spec.slo.critical_tpot_s is not None
            else spec.slo.tpot_s
        )
        for rec in records:
            total_reqs += 1
            if stream.priority_class == "critical":
                crit_total += 1
            ttft_s, tpot_s, ok = _extract_request_latencies(rec)
            if not ok or ttft_s is None:
                continue
            success_reqs += 1
            ttfts.append(ttft_s)
            if tpot_s is not None:
                tpots.append(tpot_s)
            if ttft_s <= s_ttft and (tpot_s is None or tpot_s <= s_tpot):
                slo_met += 1
                if stream.priority_class == "critical":
                    crit_met += 1

    rel_t, prov, ready, desired = _timeline_series(timeline_entries, t0, t_end)

    if len(rel_t) >= 2:
        dt = [max(0.0, rel_t[i + 1] - rel_t[i]) for i in range(len(rel_t) - 1)]
        span = max(sum(dt), 1.0)
        prov_area = sum(prov[i] * dt[i] for i in range(len(dt)))
        ready_area = sum(ready[i] * dt[i] for i in range(len(dt)))
        avg_prov = prov_area / span
        avg_ready = ready_area / span
        gpu_hours = ready_area / 3600.0
    elif len(rel_t) == 1:
        avg_prov = prov[0]
        avg_ready = ready[0]
        gpu_hours = avg_ready * duration_s / 3600.0
    else:
        avg_prov = float(spec.min_replicas)
        avg_ready = float(spec.min_replicas)
        gpu_hours = avg_ready * duration_s / 3600.0

    peak_desired = int(max(desired)) if desired else spec.min_replicas
    scale_ups = 0
    flaps = 0
    last_dir = 0
    for i in range(1, len(desired)):
        if desired[i] > desired[i - 1]:
            scale_ups += 1
            if last_dir == -1:
                flaps += 1
            last_dir = 1
        elif desired[i] < desired[i - 1]:
            if last_dir == 1:
                flaps += 1
            last_dir = -1

    load_end_rel = float(spec.episode_load_duration_s)
    min_floor = (
        spec.min_replicas + spec.min_prefill_replicas
        if spec.topology == "pd"
        else spec.min_replicas
    )
    drain_time_s = 0.0
    post_indices = [i for i, t_val in enumerate(rel_t) if t_val >= load_end_rel]
    if post_indices:
        first_idx = post_indices[0]
        if desired[first_idx] > min_floor:
            reached_idx = next(
                (i for i in post_indices if desired[i] <= min_floor), None
            )
            if reached_idx is not None:
                drain_time_s = float(rel_t[reached_idx] - load_end_rel)
            else:
                drain_time_s = float(rel_t[post_indices[-1]] - load_end_rel)

    cap_rps = (
        single_replica_rps
        if single_replica_rps > 0
        else _infer_single_replica_rps(spec)
    )
    oracle_gpuh, oracle_peak = compute_oracle_bound(spec, duration_s, cap_rps)

    error_rate = 1.0 - (success_reqs / max(total_reqs, 1))
    if total_reqs > 0 and (
        success_reqs == 0 or error_rate > DEFAULT_MAX_ERROR_RATE
    ):
        valid = False
    if valid:
        disruptions = classify_unplanned_disruptions(
            timeline_entries,
            faults_exec,
            t0,
            t_end,
            scaleup_events_doc=scaleup_events_doc,
        )
        if disruptions:
            valid = False

    metrics = EpisodeMetrics(
        spec_name=spec.name,
        family=spec.family,
        arm=arm_name,
        rep=rep,
        valid=valid,
        total_requests=total_reqs,
        success_requests=success_reqs,
        error_rate=error_rate,
        slo_attainment=slo_met / max(total_reqs, 1),
        critical_slo_attainment=(
            crit_met / crit_total if crit_total > 0 else float("nan")
        ),
        ttft_p50_s=_percentile(ttfts, 50),
        ttft_p90_s=_percentile(ttfts, 90),
        ttft_p99_s=_percentile(ttfts, 99),
        tpot_p50_s=_percentile(tpots, 50),
        tpot_p90_s=_percentile(tpots, 90),
        tpot_p99_s=_percentile(tpots, 99),
        avg_replicas=avg_prov,
        avg_ready_replicas=avg_ready,
        peak_desired_replicas=peak_desired,
        gpu_hours=gpu_hours,
        oracle_gpu_hours=oracle_gpuh,
        oracle_overhead_pct=100.0
        * (gpu_hours - oracle_gpuh)
        / max(oracle_gpuh, 1e-6),
        peak_overshoot_ratio=peak_desired / max(float(oracle_peak), 1.0),
        drain_time_s=drain_time_s,
        scale_up_events=scale_ups,
        flaps_per_hour=flaps / max(duration_s / 3600.0, 1e-6),
        duration_s=duration_s,
    )
    series = {
        "rel_t": rel_t,
        "provisioned": prov,
        "ready": ready,
        "desired": desired,
        "faults": list(faults_exec),
        "t0": t0,
    }
    return metrics, series


def analyze_episode(
    run_dir: str | Path,
    spec: RunSpec,
    arm_name: str,
    rep: int,
    *,
    single_replica_rps: float = 0.0,
    scaleup_events_doc: Mapping[str, Any] | None = None,
) -> tuple[EpisodeMetrics, dict[str, Any]]:
    """Computes EpisodeMetrics and time-series arrays for one (arm, rep)."""
    rep_dir = Path(run_dir) / arm_name / f"rep{rep}"
    status_path = rep_dir / "status.json"
    timeline_entries = _read_timeline_jsonl(rep_dir / "k8s_timeline.jsonl")

    if status_path.exists():
        status = json.loads(status_path.read_text(encoding="utf-8"))
        t0 = float(status["window_start_epoch"])
        t_end = float(status["window_end_epoch"])
    else:
        status = {"valid": False}
        manifest_path = rep_dir / "loadgen" / "streams_manifest.json"
        if manifest_path.exists():
            sm = json.loads(manifest_path.read_text(encoding="utf-8"))
            t0 = float(sm["episode_start_epoch"])
        elif timeline_entries:
            t0 = float(timeline_entries[0]["epoch"])
        else:
            t0 = 0.0
        t_end = (
            float(timeline_entries[-1]["epoch"])
            if timeline_entries
            else t0 + float(spec.episode_load_duration_s + spec.post_drain_s)
        )

    stream_records: list[tuple[StreamSpec, list[dict[str, Any]]]] = []
    for stream in spec.streams:
        per_req_path = (
            rep_dir / "loadgen" / stream.name / "per_request_lifecycle_metrics.json"
        )
        if per_req_path.exists():
            stream_records.append((stream, _load_per_request_records(per_req_path)))

    faults_path = rep_dir / "faults_executed.json"
    faults_exec = (
        json.loads(faults_path.read_text(encoding="utf-8"))
        if faults_path.exists()
        else []
    )
    scaleup_doc = scaleup_events_doc
    if scaleup_doc is None:
        scaleup_path = Path(run_dir) / arm_name / "scaleup_events.json"
        if scaleup_path.exists():
            try:
                scaleup_doc = json.loads(scaleup_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                logging.warning("Skipping malformed %s: %s", scaleup_path, exc)
    return _compute_episode_from_parts(
        spec,
        arm_name,
        rep,
        bool(status.get("valid", False)),
        t0,
        t_end,
        stream_records,
        timeline_entries,
        faults_exec,
        single_replica_rps=single_replica_rps,
        scaleup_events_doc=scaleup_doc,
    )


def analyze_standalone_results(
    results_dir: str | Path,
    *,
    spec_name: str,
    arm_name: str,
    workload_path: str | Path = "",
    timeline_path: str | Path = "",
    faults_path: str | Path = "",
    ttft_slo: float = 2.0,
    tpot_slo: float = 0.08,
    min_replicas: int = 1,
    max_replicas: int = 8,
    single_replica_rps: float = 0.0,
) -> tuple[EpisodeMetrics, dict[str, Any]]:
    """Analyzes a standalone llm-d-benchmark results directory."""
    records = _load_results_dir_records(Path(results_dir))
    stages: list[StageSpec] = []
    if workload_path:
        wl = yaml.safe_load(Path(workload_path).read_text(encoding="utf-8")) or {}
        for st in (wl.get("load") or {}).get("stages") or []:
            stages.append(
                StageSpec(
                    rate=float(st.get("rate", 0.0)),
                    duration_s=int(st.get("duration", st.get("duration_s", 0))),
                )
            )
    stream = StreamSpec(name="main", stages=tuple(stages))
    spec = RunSpec(
        name=spec_name,
        min_replicas=min_replicas,
        max_replicas=max_replicas,
        slo=SloSpec(ttft_s=ttft_slo, tpot_s=tpot_slo),
        arms=(arm_name,),
        streams=(stream,),
    )
    timeline_entries = (
        _read_timeline_jsonl(Path(timeline_path)) if timeline_path else []
    )
    faults_exec = (
        json.loads(Path(faults_path).read_text(encoding="utf-8"))
        if faults_path and Path(faults_path).exists()
        else []
    )
    if timeline_entries:
        t0 = float(timeline_entries[0]["epoch"])
        t_end = float(timeline_entries[-1]["epoch"])
    elif records:
        starts = [
            float(r["start_time"]) for r in records if r.get("start_time") is not None
        ]
        ends = [
            float(r["end_time"]) for r in records if r.get("end_time") is not None
        ]
        t0 = min(starts) if starts else 0.0
        t_end = max(ends) if ends else t0 + float(spec.episode_load_duration_s or 1)
    else:
        t0 = 0.0
        t_end = float(spec.episode_load_duration_s or 1)

    return _compute_episode_from_parts(
        spec,
        arm_name,
        1,
        True,
        t0,
        t_end,
        [(stream, records)],
        timeline_entries,
        faults_exec,
        single_replica_rps=single_replica_rps,
    )


def analyze_runs(
    run_dirs: Sequence[str | Path],
    out_dir: str | Path = "",
    *,
    single_replica_rps: float = 0.0,
    plots: bool = False,
) -> list[EpisodeMetrics]:
    """Analyzes all episodes across run_dirs and writes summaries (+ optional plots)."""
    all_metrics: list[EpisodeMetrics] = []
    by_spec_series: dict[str, dict[str, dict[str, Any]]] = {}

    for run_dir in run_dirs:
        run_path = Path(run_dir)
        spec_path = run_path / "spec.yaml"
        if not spec_path.exists():
            logging.warning("skipping %s: missing spec.yaml", run_path)
            continue
        spec = parse_spec(spec_path.read_text(encoding="utf-8"))
        for arm_name in spec.arms:
            for rep in range(1, spec.repeats + 1):
                rep_dir = run_path / arm_name / f"rep{rep}"
                if not (
                    (rep_dir / "status.json").exists()
                    or (rep_dir / "k8s_timeline.jsonl").exists()
                ):
                    continue
                m, series = analyze_episode(
                    run_path,
                    spec,
                    arm_name,
                    rep,
                    single_replica_rps=single_replica_rps,
                )
                all_metrics.append(m)
                if rep == 1:
                    by_spec_series.setdefault(spec.name, {})[arm_name] = series

    if out_dir:
        _write_outputs(all_metrics, by_spec_series, Path(out_dir), plots=plots)
    return all_metrics


def _sanitize_json_row(row: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            out[k] = None
        else:
            out[k] = v
    return out


def _write_outputs(
    metrics: Sequence[EpisodeMetrics],
    by_spec_series: Mapping[str, Mapping[str, Mapping[str, Any]]],
    out_dir: Path,
    *,
    plots: bool = False,
) -> None:
    """Writes summary.json, summary.csv, report.md, and optional plots."""
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_rows = [dataclasses.asdict(m) for m in metrics]
    json_rows = [_sanitize_json_row(r) for r in raw_rows]
    (out_dir / "summary.json").write_text(
        json.dumps(json_rows, indent=2) + "\n", encoding="utf-8"
    )

    if raw_rows:
        with (out_dir / "summary.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(raw_rows[0].keys()))
            writer.writeheader()
            writer.writerows(raw_rows)

    lines = [
        "# llm-d Autoscaling Evaluation Summary",
        "",
        "| Spec | Arm | Rep | Valid | SLO% | Crit SLO% | TTFT p90 (s) |"
        " TPOT p90 (ms) | Avg N | Avg Rdy | GPU-h | Oracle+% | OvSht |"
        " Drain (s) | ScaleUps |",
        "| :--- | :--- | ---: | :---: | ---: | ---: | ---: | ---: | ---: |"
        " ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for m in metrics:
        crit_str = (
            f"{100 * m.critical_slo_attainment:.1f}%"
            if not math.isnan(m.critical_slo_attainment)
            else "—"
        )
        lines.append(
            f"| {m.spec_name} | {m.arm} | {m.rep} | {'Y' if m.valid else 'N'} |"
            f" {100 * m.slo_attainment:.1f}% | {crit_str} | {m.ttft_p90_s:.3f} |"
            f" {1000 * m.tpot_p90_s:.1f} | {m.avg_replicas:.2f} |"
            f" {m.avg_ready_replicas:.2f} |"
            f" {m.gpu_hours:.3f} | {m.oracle_overhead_pct:+.1f}% |"
            f" {m.peak_overshoot_ratio:.2f}x | {m.drain_time_s:.0f} |"
            f" {m.scale_up_events} |"
        )
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if plots:
        _write_plots(metrics, by_spec_series, out_dir)


def _fault_offset_s(flt: Mapping[str, Any], t0: float) -> float:
    """Returns relative fault start offset in seconds from episode start t0."""
    if flt.get("scheduled_at_s") is not None:
        return float(flt["scheduled_at_s"])
    if flt.get("executed_epoch") is not None and t0 > 0.0:
        return max(0.0, float(flt["executed_epoch"]) - t0)
    return 0.0


def _write_plots(
    metrics: Sequence[EpisodeMetrics],
    by_spec_series: Mapping[str, Mapping[str, Mapping[str, Any]]],
    out_dir: Path,
) -> None:
    try:
        import matplotlib  # pylint: disable=import-outside-toplevel

        matplotlib.use("Agg")
        from matplotlib import pyplot as plt  # pylint: disable=import-outside-toplevel
    except ImportError as exc:
        raise RuntimeError(
            "matplotlib is required when --plots is enabled; install matplotlib "
            "or omit --plots."
        ) from exc

    for spec_name, arm_series in by_spec_series.items():
        fig, ax = plt.subplots(figsize=(10, 4.5), dpi=150)
        for arm_name, ser in sorted(arm_series.items()):
            rel_t = ser["rel_t"]
            if rel_t:
                ax.step(
                    [t / 60.0 for t in rel_t],
                    ser["desired"],
                    where="post",
                    label=f"{arm_name} (desired)",
                    linewidth=2.0,
                )
        first_ser = next(iter(arm_series.values()), None)
        if first_ser:
            t0 = float(first_ser.get("t0", 0.0))
            for flt in first_ser.get("faults") or []:
                t_min = _fault_offset_s(flt, t0) / 60.0
                ax.axvline(t_min, color="red", linestyle="--", alpha=0.6)
                ax.text(
                    t_min,
                    ax.get_ylim()[1] * 0.95,
                    str(flt.get("name", flt.get("mode", "fault"))),
                    color="red",
                    fontsize=8,
                    rotation=90,
                    va="top",
                )
        ax.set_title(f"{spec_name}: Desired Replicas Over Time")
        ax.set_xlabel("Elapsed Time (minutes)")
        ax.set_ylabel("Replicas")
        ax.grid(True, alpha=0.3)
        ax.legend(loc="best", fontsize=8)
        fig.tight_layout()
        fig.savefig(out_dir / f"{spec_name}_replicas.png", format="png")
        plt.close(fig)

    if metrics:
        fig, ax = plt.subplots(figsize=(8, 5), dpi=150)
        for m in metrics:
            ax.scatter(m.gpu_hours, 100.0 * m.slo_attainment, s=70)
            ax.annotate(
                f"{m.spec_name}:{m.arm}",
                (m.gpu_hours, 100.0 * m.slo_attainment),
                fontsize=7,
                xytext=(4, 4),
                textcoords="offset points",
            )
        ax.set_title("Autoscaling Pareto Frontier: SLO Attainment vs. GPU-Hours")
        ax.set_xlabel("Provisioned GPU-Hours")
        ax.set_ylabel("Combined SLO Attainment (%)")
        ax.grid(True, alpha=0.3)
        fig.tight_layout()
        fig.savefig(out_dir / "slo_vs_cost.png", format="png")
        plt.close(fig)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze llm-d autoscaling benchmark runs with hindsight Oracle."
    )
    parser.add_argument(
        "--run-dirs",
        nargs="*",
        default=[],
        help="One or more structured campaign run directories containing spec.yaml.",
    )
    parser.add_argument(
        "--results-dir",
        default="",
        help="Standalone llm-d-benchmark results dir (per_request_lifecycle_metrics.json or workspace.tar.zst).",
    )
    parser.add_argument(
        "--spec-name",
        default="a1-staged-ramp",
        help="Spec name when using --results-dir (default: %(default)s).",
    )
    parser.add_argument(
        "--arm",
        default="hybrid-pred-keda",
        help="Arm name when using --results-dir (default: %(default)s).",
    )
    parser.add_argument(
        "--workload",
        default="",
        help="Optional inference-perf workload YAML (.yaml.in) for Oracle bound with --results-dir.",
    )
    parser.add_argument(
        "--timeline",
        default="",
        help="Optional k8s_timeline.jsonl path with --results-dir.",
    )
    parser.add_argument(
        "--faults",
        default="",
        help="Optional faults_executed.json audit path with --results-dir.",
    )
    parser.add_argument("--ttft-slo", type=float, default=2.0)
    parser.add_argument("--tpot-slo", type=float, default=0.08)
    parser.add_argument("--min-replicas", type=int, default=1)
    parser.add_argument("--max-replicas", type=int, default=8)
    parser.add_argument(
        "--single-replica-rps",
        type=float,
        default=0.0,
        help="Calibrated single-replica SLO capacity (req/s); <=0 infers from spec.",
    )
    parser.add_argument(
        "--out-dir",
        default="",
        help="Output directory for summary.json, summary.csv, report.md, and optional plots.",
    )
    parser.add_argument(
        "--plots",
        action="store_true",
        help="Emit PNG replica-timeline and Pareto charts (requires matplotlib).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = _parse_args(argv)
    if not args.run_dirs and not args.results_dir:
        raise SystemExit("Error: specify either --run-dirs or --results-dir.")

    if args.results_dir:
        m, series = analyze_standalone_results(
            args.results_dir,
            spec_name=args.spec_name,
            arm_name=args.arm,
            workload_path=args.workload,
            timeline_path=args.timeline,
            faults_path=args.faults,
            ttft_slo=args.ttft_slo,
            tpot_slo=args.tpot_slo,
            min_replicas=args.min_replicas,
            max_replicas=args.max_replicas,
            single_replica_rps=args.single_replica_rps,
        )
        if args.out_dir:
            _write_outputs(
                [m], {m.spec_name: {m.arm: series}}, Path(args.out_dir), plots=args.plots
            )
        else:
            print(json.dumps(_sanitize_json_row(dataclasses.asdict(m)), indent=2))
        logging.info("Analyzed standalone run %s (%s).", m.spec_name, m.arm)
        return 0

    metrics = analyze_runs(
        args.run_dirs,
        args.out_dir,
        single_replica_rps=args.single_replica_rps,
        plots=args.plots,
    )
    logging.info("Analyzed %d episodes.", len(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

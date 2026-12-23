#!/usr/bin/env python3
"""Offline closed-loop autoscaling replay simulator for KEDA/HPA control laws.

Replays calibrated hardware capacity curves and episode demand/workload/outage
traces through seven autoscaling control laws (`static-peak`, `keda-queue`,
`keda-saturation`, `keda-token-aware`, `keda-slo-aware`, `pred-ll`, and
`hybrid-pred-keda`) alongside the exact hindsight Oracle lower bound.

Use this tool to validate thresholds, persistence windows, cold-start dynamics,
and anti-windup constants before running GPU cluster campaigns.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import csv
import dataclasses
import json
import logging
import math
from pathlib import Path


@dataclasses.dataclass(frozen=True)
class HardwareModel:
    """Calibrated single-replica serving model for co-located replay.

    Attributes:
      name: Hardware/model profile identifier.
      peak_prefill_tok_s: Uncached prefill throughput V_P (tok/s).
      prefill_base_s: Fixed per-request prefill latency overhead (s).
      max_num_seqs: Engine slot cap S_cfg.
      kv_token_budget: KV cache token budget B_kv.
      kv_reserve_fraction: Growth reserve fraction G / B_kv.
      tpot_base_s: Zero-load TPOT floor (s).
      tpot_step_slope: Per-active-request TPOT slope alpha_step (s/req).
      tpot_mem_slope: Per-token-concurrency TPOT slope alpha_mem (s/(req*tok)).
      target_ttft_s: TTFT SLO threshold (s).
      target_tpot_s: TPOT SLO threshold (s).
      startup_s: Pod cold-start time from desired increase to Ready (s).
      min_replicas: Minimum replica count.
      max_replicas: Maximum replica count.
    """

    name: str = "l4-qwen3-4b"
    peak_prefill_tok_s: float = 9000.0
    prefill_base_s: float = 0.020
    max_num_seqs: int = 64
    kv_token_budget: float = 65536.0
    kv_reserve_fraction: float = 0.10
    tpot_base_s: float = 0.018
    tpot_step_slope: float = 0.0012
    tpot_mem_slope: float = 8e-7
    target_ttft_s: float = 2.0
    target_tpot_s: float = 0.08
    startup_s: int = 120
    min_replicas: int = 1
    max_replicas: int = 8

    def per_replica_capacity(
        self, prompt_tok: float, uncached_tok: float, out_tok: float, cv2: float
    ) -> tuple[float, float, float, float]:
        """Returns (x_max_rps, n_eff, t_pf, t_dec) using work conservation."""
        t_pf = self.prefill_base_s + uncached_tok / max(self.peak_prefill_tok_s, 1.0)
        m_bar = prompt_tok + 0.5 * out_tok * (1.0 + cv2)
        avail_kv = self.kv_token_budget * (1.0 - self.kv_reserve_fraction)
        n_kv = max(1.0, avail_kv / max(m_bar, 1.0))
        n_tpot = max(
            1.0,
            max(1e-4, self.target_tpot_s - self.tpot_base_s)
            / max(1e-9, self.tpot_step_slope + self.tpot_mem_slope * m_bar),
        )
        n_eff = min(float(self.max_num_seqs), n_kv, n_tpot)
        tpot_eff = min(
            self.target_tpot_s,
            self.tpot_base_s
            + (self.tpot_step_slope + self.tpot_mem_slope * m_bar) * n_eff,
        )
        t_dec = out_tok * tpot_eff
        x_max = n_eff / max(n_eff * t_pf + t_dec, 1e-4)
        return x_max, n_eff, t_pf, t_dec


@dataclasses.dataclass(frozen=True)
class StepInput:
    """One 1-second trace step of a replay scenario."""

    t_s: int
    demand_rps: float
    prompt_tok: float = 512.0
    uncached_tok: float = 384.0
    out_tok: float = 128.0
    cv2: float = 0.25
    degraded_capacity_frac: float = 0.0
    kill_fraction: float = 0.0
    epp_restarted: bool = False
    metric_frozen: bool = False
    eta_bias: float = 1.0


@dataclasses.dataclass(frozen=True)
class ReplayResult:
    """Summary metrics for one (scenario, arm) replay episode."""

    scenario: str
    arm: str
    slo_attainment: float
    avg_replicas: float
    gpu_hours: float
    oracle_gpu_hours: float
    oracle_overhead_pct: float
    peak_overshoot_ratio: float
    drain_time_s: float
    false_positive_scaleups: int
    flaps_per_hour: float
    reactive_override_frac: float


ALL_SCENARIOS = ("A1", "A2", "A3", "A4", "B2", "C1", "C2", "C4a", "C4b")

ALL_ARMS = (
    "static-peak",
    "keda-queue",
    "keda-saturation",
    "keda-token-aware",
    "keda-slo-aware",
    "pred-ll",
    "hybrid-pred-keda",
)


def build_scenario_trace(
    scenario_id: str, hw: HardwareModel
) -> list[StepInput]:
    """Generates a deterministic 1-second trace for scenarios A1-A4, B2, C1-C4."""
    base_cap, _, _, _ = hw.per_replica_capacity(512.0, 384.0, 128.0, 0.25)
    # Scale demand relative to calibrated single-replica capacity so every
    # hardware profile hits realistic 1 -> 5..6 -> 1 scaling.
    r1 = 0.55 * base_cap

    steps: list[StepInput] = []
    if scenario_id == "A1":
        # Staged ramp + peak overload + mid + floor drain (2400s).
        schedule = [
            (300, 0.9 * r1),
            (360, 3.0 * r1),
            (420, 6.2 * r1),
            (420, 3.2 * r1),
            (900, 0.8 * r1),
        ]
        t = 0
        for dur, rate in schedule:
            for _ in range(dur):
                steps.append(StepInput(t_s=t, demand_rps=rate))
                t += 1
    elif scenario_id == "A2":
        # Sudden 3.5x step surge, sustained 900s, then drop + 600s drain.
        schedule = [(240, 1.0 * r1), (900, 4.5 * r1), (660, 0.8 * r1)]
        t = 0
        for dur, rate in schedule:
            for _ in range(dur):
                steps.append(StepInput(t_s=t, demand_rps=rate))
                t += 1
    elif scenario_id == "A3":
        # Three 60s 3.5x micro-bursts separated by 360s steady troughs.
        t = 0
        for _ in range(3):
            for _ in range(360):
                steps.append(StepInput(t_s=t, demand_rps=0.9 * r1))
                t += 1
            for _ in range(60):
                steps.append(StepInput(t_s=t, demand_rps=4.0 * r1))
                t += 1
        for _ in range(360):
            steps.append(StepInput(t_s=t, demand_rps=0.9 * r1))
            t += 1
    elif scenario_id == "A4":
        # Smooth diurnal sine wave + off-peak valley (2400s).
        for t in range(2400):
            phase = math.sin(math.pi * min(1.0, t / 1800.0))
            rate = (0.8 + 4.4 * (phase**2)) * r1
            steps.append(StepInput(t_s=t, demand_rps=rate))
    elif scenario_id == "B2":
        # Constant RPS, sudden 8x output-length reasoning shock at t=360..1140.
        for t in range(1800):
            shock = 360 <= t < 1140
            steps.append(
                StepInput(
                    t_s=t,
                    demand_rps=2.0 * r1,
                    out_tok=768.0 if shock else 96.0,
                    cv2=1.2 if shock else 0.20,
                )
            )
    elif scenario_id == "C1":
        # 50% pod loss wave at t=600 + cold-cache prefill miss storm (240s).
        for t in range(1800):
            rate = 4.2 * r1 if t < 1200 else 0.9 * r1
            storm = 600 <= t < 840
            steps.append(
                StepInput(
                    t_s=t,
                    demand_rps=rate,
                    prompt_tok=1024.0,
                    uncached_tok=960.0 if storm else 256.0,
                    kill_fraction=0.5 if t == 600 else 0.0,
                )
            )
    elif scenario_id == "C2":
        # Gray-hang straggler degrading 45% of effective pool capacity while Ready=True.
        for t in range(1800):
            rate = 3.2 * r1 if t < 1200 else 0.9 * r1
            degraded = 0.45 if 420 <= t < 1080 else 0.0
            steps.append(
                StepInput(t_s=t, demand_rps=rate, degraded_capacity_frac=degraded)
            )
    elif scenario_id == "C4a":
        # Mid-ramp EPP restart resetting stateful latency predictor at t=480.
        for t in range(1800):
            rate = 1.0 * r1 if t < 300 else (4.8 * r1 if t < 1100 else 0.9 * r1)
            steps.append(StepInput(t_s=t, demand_rps=rate, epp_restarted=(t == 480)))
    elif scenario_id == "C4b":
        # Metric freeze at t=420..840 + 30% optimistic eta miscalibration.
        for t in range(1800):
            rate = 1.2 * r1 if t < 300 else (4.6 * r1 if t < 1100 else 0.9 * r1)
            steps.append(
                StepInput(
                    t_s=t,
                    demand_rps=rate,
                    metric_frozen=(420 <= t < 840),
                    eta_bias=1.30,
                )
            )
    else:
        raise ValueError(f"unknown replay scenario {scenario_id!r}")
    return steps


class PersistenceFilter:
    """Trailing min_over_time(raw_target, persistence_s) matching EPP's applyPersistenceFilter.

    Retains the latest sample at or before ``cutoff = t - persistence_s`` so the
    piecewise-constant value active at ``cutoff`` is included in the window minimum.
    Scale-downs pass straight through to HPA's bounded descent policy.
    """

    def __init__(self, persistence_s: int, min_replicas: int = 1) -> None:
        self.persistence_s = persistence_s
        self.min_replicas = min_replicas
        self.first_seen_t: int | None = None
        self.history: list[tuple[int, int]] = []

    def update(self, t_s: int, raw_target: int, current_replicas: int) -> int:
        if self.persistence_s <= 0:
            return raw_target
        if self.first_seen_t is None:
            self.first_seen_t = t_s
        self.history.append((t_s, raw_target))
        cutoff = t_s - self.persistence_s
        keep = 0
        while keep + 1 < len(self.history) and self.history[keep + 1][0] <= cutoff:
            keep += 1
        if keep > 0:
            del self.history[:keep]

        baseline = max(current_replicas, self.min_replicas)
        if raw_target <= baseline:
            return raw_target
        if (t_s - self.first_seen_t) < self.persistence_s:
            return baseline
        sustained_min = min(target for _, target in self.history)
        return sustained_min if sustained_min > baseline else baseline


def simulate_arm(
    scenario_id: str,
    arm: str,
    steps: Sequence[StepInput],
    hw: HardwareModel,
    *,
    eta: float = 0.80,
    persistence_s: int = 65,
) -> ReplayResult:
    """Runs a 1-second closed-loop simulation of one autoscaling arm."""
    oracle_replicas: list[int] = []
    for st in steps:
        cap, _, _, _ = hw.per_replica_capacity(
            st.prompt_tok, st.uncached_tok, st.out_tok, st.cv2
        )
        eff_cap = cap * max(0.15, 1.0 - st.degraded_capacity_frac)
        req = int(math.ceil(st.demand_rps / max(eta * eff_cap, 1e-6)))
        oracle_replicas.append(max(hw.min_replicas, min(hw.max_replicas, req)))
    oracle_gpu_hours = sum(oracle_replicas) / 3600.0
    oracle_peak = max(oracle_replicas)

    init_n = hw.max_replicas if arm == "static-peak" else hw.min_replicas
    desired = init_n
    pods_ready_at: list[int] = [0] * init_n

    backlog_reqs = 0.0
    demand_hist: list[float] = []
    demand_long_hist: list[float] = []
    sat_hist: list[float] = []
    slo_breach_hist: list[int] = []
    reactive_hist: list[int] = []
    pred_persistence = PersistenceFilter(persistence_s, min_replicas=hw.min_replicas)
    hpa_scaleup_hist: list[tuple[int, int]] = []
    hpa_scaledown_hist: list[tuple[int, int]] = []
    last_scaleup_t = -1000
    last_scaledown_t = -1000
    predictor_burnin_until = -1
    last_dir = 0
    flaps = 0
    false_pos_scaleups = 0
    reactive_overrides = 0
    control_ticks = 0

    total_offered = 0.0
    total_met_slo = 0.0
    provisioned_sum = 0.0
    peak_desired = init_n
    desired_series: list[int] = []

    for st in steps:
        t = st.t_s
        if st.kill_fraction > 0 and len(pods_ready_at) > 1:
            n_kill = max(1, int(math.floor(len(pods_ready_at) * st.kill_fraction)))
            pods_ready_at = pods_ready_at[n_kill:] + [t + hw.startup_s] * n_kill
        if st.epp_restarted and arm == "keda-slo-aware":
            # Stateful latency predictor resets on EPP restart (~300s re-fit).
            predictor_burnin_until = t + 300

        ready = sum(1 for r_t in pods_ready_at if r_t <= t)
        provisioned = len(pods_ready_at)
        provisioned_sum += provisioned

        cap, n_eff, t_pf, t_dec = hw.per_replica_capacity(
            st.prompt_tok, st.uncached_tok, st.out_tok, st.cv2
        )
        eff_ready = max(0.0, ready * (1.0 - st.degraded_capacity_frac))
        pool_cap = eff_ready * cap

        # Fluid queue with 30s client-timeout cap so timed-out requests shed.
        max_backlog = max(1.0, st.demand_rps * 30.0)
        backlog_reqs = min(max_backlog, max(0.0, backlog_reqs + st.demand_rps - pool_cap))
        rho = st.demand_rps / max(pool_cap, 1e-4)
        queue_wait_s = backlog_reqs / max(pool_cap, 0.05)
        p90_ttft = t_pf * (1.0 + 0.5 * min(rho, 1.5)) + queue_wait_s
        p90_tpot = hw.tpot_base_s + (
            hw.tpot_step_slope + hw.tpot_mem_slope * st.prompt_tok
        ) * min(float(hw.max_num_seqs), n_eff * min(rho, 2.0))
        if st.degraded_capacity_frac > 0:
            p90_ttft *= 1.0 + 1.5 * st.degraded_capacity_frac
            p90_tpot *= 1.0 + 1.2 * st.degraded_capacity_frac

        slo_ratio = max(p90_ttft / hw.target_ttft_s, p90_tpot / hw.target_tpot_s)
        if slo_ratio <= 0.85:
            frac_ok = 0.995
        elif slo_ratio <= 1.0:
            frac_ok = 0.995 - 0.15 * ((slo_ratio - 0.85) / 0.15)
        else:
            frac_ok = max(0.05, 0.845 * math.exp(-1.1 * (slo_ratio - 1.0)))
        total_offered += st.demand_rps
        total_met_slo += st.demand_rps * frac_ok

        demand_hist.append(st.demand_rps)
        if len(demand_hist) > 20:
            demand_hist.pop(0)
        demand_long_hist.append(st.demand_rps)
        if len(demand_long_hist) > 120:
            demand_long_hist.pop(0)
        clamped_sat = min(2.0, slo_ratio)
        if t < predictor_burnin_until:
            clamped_sat *= 0.45
        sat_hist.append(clamped_sat)
        if len(sat_hist) > 45:
            sat_hist.pop(0)

        # KEDA / HPA 15s control loop.
        if arm != "static-peak" and t % 15 == 0:
            control_ticks += 1
            avg_demand = sum(demand_hist) / len(demand_hist)
            avg_sat = sum(sat_hist) / len(sat_hist)
            kv_sum = ready * min(1.0, rho * 0.78)
            inflight_reqs = (
                min(ready * hw.max_num_seqs, st.demand_rps * (t_pf + t_dec))
                + backlog_reqs
            )
            prefill_backlog_s = (
                st.demand_rps * st.uncached_tok * (t_pf + queue_wait_s)
            ) / max(hw.peak_prefill_tok_s, 1.0)

            pred_eta = min(0.98, eta * st.eta_bias)
            pred_raw = int(math.ceil(avg_demand / max(pred_eta * cap, 1e-6)))
            pred_raw = max(hw.min_replicas, min(hw.max_replicas, pred_raw))
            pred_filtered = pred_persistence.update(t, pred_raw, provisioned)

            # Persistence-gated reactive backstop (75s = 6 samples at 15s,
            # matching PromQL `[75s:15s]`) gated on non-dropping demand and
            # readyReplicas == provisioned so hybrid inherits A3 immunity.
            avg_demand_long = sum(demand_long_hist) / len(demand_long_hist)
            demand_not_dropping = avg_demand >= 0.8 * avg_demand_long
            r_kv_q = max(
                int(math.ceil(kv_sum / 0.8)), int(math.ceil(backlog_reqs / 4.0))
            )
            reactive_hist.append(r_kv_q if demand_not_dropping else 0)
            if len(reactive_hist) > 6:
                reactive_hist.pop(0)
            reactive_sustained = min(reactive_hist) if len(reactive_hist) == 6 else 0
            slo_breach_hist.append(
                1 if (slo_ratio > 1.25 and demand_not_dropping) else 0
            )
            if len(slo_breach_hist) > 6:
                slo_breach_hist.pop(0)
            slo_sustained = min(slo_breach_hist) if len(slo_breach_hist) == 6 else 0

            if arm == "keda-queue":
                raw_target = max(
                    int(math.ceil(backlog_reqs / 1.0)),
                    int(math.ceil(inflight_reqs / 16.0)),
                    hw.min_replicas,
                )
                new_desired = _apply_hpa_behavior(
                    t, desired, raw_target, hw, hpa_scaleup_hist, hpa_scaledown_hist,
                    up_stab=300, dn_stab=300, up_pct=100, dn_pct=100,
                    last_up=last_scaleup_t, last_dn=last_scaledown_t,
                    up_period=15, dn_period=15,
                )
            elif arm == "keda-saturation":
                pool_sat = min(2.0, rho * 0.85 + 0.1 * backlog_reqs)
                raw_target = max(
                    int(math.ceil(provisioned * pool_sat / 0.7)),
                    int(math.ceil(inflight_reqs / 16.0)),
                    hw.min_replicas,
                )
                new_desired = _apply_hpa_behavior(
                    t, desired, raw_target, hw, hpa_scaleup_hist, hpa_scaledown_hist,
                    up_stab=300, dn_stab=300, up_pct=100, dn_pct=100,
                    last_up=last_scaleup_t, last_dn=last_scaledown_t,
                    up_period=15, dn_period=15,
                )
            elif arm == "keda-token-aware":
                raw_target = max(
                    int(math.ceil(prefill_backlog_s / 1.5)),
                    int(math.ceil(kv_sum / 0.8)),
                    hw.min_replicas,
                )
                new_desired = _apply_hpa_behavior(
                    t, desired, raw_target, hw, hpa_scaleup_hist, hpa_scaledown_hist,
                    up_stab=0, dn_stab=300, up_pods=1, dn_pods=1,
                    last_up=last_scaleup_t, last_dn=last_scaledown_t,
                    up_period=180, dn_period=300,
                )
            elif arm == "keda-slo-aware":
                credit = (ready / provisioned) if (0 < ready < provisioned) else 1.0
                if avg_sat > 0.55:
                    raw_target = provisioned + int(
                        math.ceil(provisioned * (avg_sat * credit / 0.55 - 1.0))
                    )
                elif avg_sat < 0.40:
                    raw_target = provisioned - int(
                        math.floor(provisioned * (1.0 - avg_sat / 0.40))
                    )
                else:
                    raw_target = provisioned
                new_desired = _apply_hpa_behavior(
                    t, desired, raw_target, hw, hpa_scaleup_hist, hpa_scaledown_hist,
                    up_stab=30, dn_stab=180, up_pct=100, up_pods=4, dn_pods=1,
                    last_up=last_scaleup_t, last_dn=last_scaledown_t,
                    up_period=60, dn_period=120,
                )
            elif arm == "pred-ll":
                raw_target = desired if st.metric_frozen else pred_filtered
                new_desired = _apply_hpa_behavior(
                    t, desired, raw_target, hw, hpa_scaleup_hist, hpa_scaledown_hist,
                    up_stab=0, dn_stab=120, up_pct=200, up_pods=8, dn_pct=50,
                    last_up=last_scaleup_t, last_dn=last_scaledown_t,
                    up_period=30, dn_period=60,
                )
            elif arm == "hybrid-pred-keda":
                if st.metric_frozen:
                    fallback = max(
                        int(math.ceil(inflight_reqs / 16.0)),
                        reactive_sustained,
                        hw.min_replicas,
                    )
                    raw_target = fallback
                    reactive_overrides += 1
                elif ready < provisioned:
                    # Pods ordered by predictive sizing are still cold-starting.
                    raw_target = pred_filtered
                else:
                    slo_target = (
                        provisioned + max(1, int(math.ceil(provisioned * 0.35)))
                        if slo_sustained > 0
                        else 0
                    )
                    reactive_target = max(reactive_sustained, slo_target)
                    if reactive_target > pred_filtered:
                        raw_target = reactive_target
                        reactive_overrides += 1
                    else:
                        raw_target = pred_filtered
                new_desired = _apply_hpa_behavior(
                    t, desired, raw_target, hw, hpa_scaleup_hist, hpa_scaledown_hist,
                    up_stab=0, dn_stab=120, up_pct=200, up_pods=8, dn_pct=50,
                    last_up=last_scaleup_t, last_dn=last_scaledown_t,
                    up_period=30, dn_period=60,
                )
            else:
                raise ValueError(f"unknown arm {arm!r}")

            if new_desired > desired:
                if scenario_id == "A3":
                    false_pos_scaleups += 1
                if last_dir == -1:
                    flaps += 1
                last_dir = 1
                last_scaleup_t = t
                pods_ready_at.extend([t + hw.startup_s] * (new_desired - desired))
            elif new_desired < desired:
                if last_dir == 1:
                    flaps += 1
                last_dir = -1
                last_scaledown_t = t
                pods_ready_at.sort()
                pods_ready_at = pods_ready_at[:new_desired]
            desired = new_desired
            peak_desired = max(peak_desired, desired)

        desired_series.append(desired)

    # Compute drain time after final load drop.
    drop_idx = 0
    for i in range(len(steps) - 1, 0, -1):
        if steps[i - 1].demand_rps > steps[i].demand_rps * 1.5:
            drop_idx = i
            break
    drain_time_s = 0.0
    if drop_idx > 0 and desired_series[drop_idx] > hw.min_replicas:
        drain_time_s = float(len(steps) - drop_idx)
        for i in range(drop_idx, len(steps)):
            if desired_series[i] <= hw.min_replicas:
                drain_time_s = float(i - drop_idx)
                break

    gpu_hours = provisioned_sum / 3600.0
    hours = len(steps) / 3600.0
    return ReplayResult(
        scenario=scenario_id,
        arm=arm,
        slo_attainment=total_met_slo / max(total_offered, 1e-6),
        avg_replicas=provisioned_sum / max(len(steps), 1),
        gpu_hours=gpu_hours,
        oracle_gpu_hours=oracle_gpu_hours,
        oracle_overhead_pct=100.0
        * (gpu_hours - oracle_gpu_hours)
        / max(oracle_gpu_hours, 1e-6),
        peak_overshoot_ratio=peak_desired / max(float(oracle_peak), 1.0),
        drain_time_s=drain_time_s,
        false_positive_scaleups=false_pos_scaleups,
        flaps_per_hour=flaps / max(hours, 1e-6),
        reactive_override_frac=reactive_overrides / max(control_ticks, 1),
    )


def _apply_hpa_behavior(
    t: int,
    current: int,
    raw_target: int,
    hw: HardwareModel,
    up_hist: list[tuple[int, int]],
    dn_hist: list[tuple[int, int]],
    *,
    up_stab: int,
    dn_stab: int,
    up_pct: int = 0,
    up_pods: int = 0,
    dn_pct: int = 0,
    dn_pods: int = 0,
    last_up: int,
    last_dn: int,
    up_period: int,
    dn_period: int,
) -> int:
    """Models Kubernetes HPA stabilization windows and rate-limit policies."""
    clamped = max(hw.min_replicas, min(hw.max_replicas, raw_target))
    up_hist.append((t, clamped))
    dn_hist.append((t, clamped))
    while up_hist and t - up_hist[0][0] > max(up_stab, 1):
        up_hist.pop(0)
    while dn_hist and t - dn_hist[0][0] > max(dn_stab, 1):
        dn_hist.pop(0)

    if clamped > current:
        rec = min(v for _, v in up_hist) if up_stab > 0 else clamped
        if rec <= current or (t - last_up) < up_period:
            return current
        max_add = 0
        if up_pct > 0:
            max_add = max(max_add, int(math.ceil(current * up_pct / 100.0)))
        if up_pods > 0:
            max_add = max(max_add, up_pods)
        return min(hw.max_replicas, current + min(rec - current, max(1, max_add)))

    if clamped < current:
        rec = max(v for _, v in dn_hist) if dn_stab > 0 else clamped
        if rec >= current or (t - last_dn) < dn_period:
            return current
        max_rem = 0
        if dn_pct > 0:
            max_rem = max(max_rem, int(math.ceil(current * dn_pct / 100.0)))
        if dn_pods > 0:
            max_rem = max(max_rem, dn_pods)
        return max(hw.min_replicas, current - min(current - rec, max(1, max_rem)))

    return current


def run_replay_suite(
    scenario_ids: Sequence[str],
    startup_s: int = 120,
    out_dir: str | Path = "",
) -> list[ReplayResult]:
    """Runs the offline replay suite across all arms and selected scenarios."""
    hw = HardwareModel(startup_s=startup_s)
    results: list[ReplayResult] = []
    for sid in scenario_ids:
        steps = build_scenario_trace(sid, hw)
        for arm in ALL_ARMS:
            results.append(simulate_arm(sid, arm, steps, hw))

    if out_dir:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        rows = [dataclasses.asdict(r) for r in results]
        (out_path / "replay_results.json").write_text(
            json.dumps(rows, indent=2) + "\n", encoding="utf-8"
        )
        if rows:
            with (out_path / "replay_results.csv").open(
                "w", newline="", encoding="utf-8"
            ) as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
    return results


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Offline closed-loop replay simulator for llm-d autoscaling arms."
    )
    parser.add_argument(
        "--scenarios",
        default=",".join(ALL_SCENARIOS),
        help="Comma-separated scenario IDs to replay (default: %(default)s).",
    )
    parser.add_argument(
        "--startup-s",
        type=int,
        default=120,
        help="Simulated pod cold-start latency in seconds (default: %(default)s).",
    )
    parser.add_argument(
        "--out-dir",
        default="",
        help="Optional output directory for replay_results.json and replay_results.csv.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = _parse_args(argv)
    scenario_ids = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    results = run_replay_suite(
        scenario_ids,
        startup_s=args.startup_s,
        out_dir=args.out_dir,
    )
    header = (
        f'{"Scen":<5} {"Arm":<18} {"SLO%":>6} {"AvgN":>5} {"GPUh":>5}'
        f' {"Orcl+%":>7} {"OvSht":>6} {"DrainS":>6} {"FPUp":>4} {"Reac%":>5}'
    )
    print(header)
    print("-" * len(header))
    for r in results:
        print(
            f"{r.scenario:<5} {r.arm:<18} {100 * r.slo_attainment:6.1f}"
            f" {r.avg_replicas:5.2f} {r.gpu_hours:5.2f}"
            f" {r.oracle_overhead_pct:+7.1f} {r.peak_overshoot_ratio:6.2f}"
            f" {r.drain_time_s:6.0f} {r.false_positive_scaleups:4d}"
            f" {100 * r.reactive_override_frac:5.1f}"
        )
    logging.info("Replayed %d (scenario, arm) episodes.", len(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# Autoscaling Benchmark Workloads (A0-A3, B1-B3)

This directory contains `inference-perf` workload profiles for evaluating
autoscaling strategies across single-replica calibration sweeps, demand ramps,
micro-bursts, and workload regime shocks.

## Workload Profiles

| Profile | Experiment | Pattern | Purpose |
| :--- | :--- | :--- | :--- |
| `a0-calibration.yaml.in` | **A0 Calibration** | Single-replica stepped open-loop sweep (512:128 tokens) | Calibrates single-replica SLO knee throughput and latency slopes |
| `a1-staged-ramp.yaml.in` | **A1 Staged Ramp** | Diurnal staircase ramp-up and ramp-down (1024:128 tokens) | Cost efficiency and bounded scale-down without oscillation |
| `a2-step-surge.yaml.in` | **A2 Step Surge** | Instantaneous 4x step jump held for 8 minutes | Single-step scale-up convergence and SLO recovery |
| `a3-microburst.yaml.in` | **A3 Micro-Burst** | Repeated 30-45 s spikes shorter than pod cold-start time | Zero spurious scale-ups under transient spikes |
| `b1-pd-mix-shift.yaml.in` | **B1 P/D Mix Shift** | Shift from short-prompt decode-heavy to long-prompt prefill-heavy | Prefill vs. decode bottleneck re-sizing |
| `b2-reasoning-shock.yaml.in` | **B2 Reasoning Shock** | Output length jump from 64 to 768 tokens at constant RPS | Output-length shock detection |
| `b3-priority-burst.yaml.in` | **B3 Priority Burst** | Mixed critical + sheddable traffic with sudden sheddable flood | Critical SLO preservation under sheddable bursts |

## Running Benchmarks

Pass any workload profile to `llmdbenchmark run --workload-file-path ...` with
your target staging specification. For **B3 Priority Burst**, pass
`--per-band-traffic` so critical and sheddable bands receive distinct
flow-control priorities. Adjust stage rates to match the calibrated
single-replica knee throughput of your target accelerator (measured with
`a0-calibration.yaml.in`).

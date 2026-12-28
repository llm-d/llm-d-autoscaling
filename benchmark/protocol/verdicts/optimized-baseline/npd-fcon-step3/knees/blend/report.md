# Step 3, run 1, knee blend (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 1 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../../terms.json); threshold 14,938 (rendered; a pinned knee does not depend on it) work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-blend` in [`knee-blend.json`](knee-blend.json): four 300 s stages at 0.6, 0.8, 1.0 and 1.25 × an estimate of 0.827 req/s (1 / mean over M of 1 / μ_SLO(m), from runs 1a to 1c) |
| Arm | pinned at 1 replica (min = max = 1); the HPA reads and logs the trigger but cannot move the pool |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 0.57 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/knee-blend/` (not committed) |

![load vs supply](load-vs-supply.svg)

One replica under four 300 s stages of blend. A crossed X = 0.95 between the stages around 0.849 req/s; the trigger rose with the offered rate. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 0.496 | 0.500 | 1,749 | 1,067 | 150 | 0 | 100.0 % | 0.16/0.43/0.73 | 24.3/27.5/28.5 | 1–1 | – | 300 | 300 |
| 2 | 300 | 0.662 | 0.670 | 2,344 | 1,429 | 201 | 0 | 100.0 % | 0.17/0.44/0.50 | 27.6/30.5/32.2 | 1–1 | – | 300 | 300 |
| 3 | 300 | 0.827 | 0.830 | 2,904 | 1,771 | 249 | 0 | 100.0 % | 0.18/0.45/0.74 | 32.4/36.0/38.0 | 1–1 | – | 300 | 300 |
| 4 | 300 | 1.034 | 1.040 | 3,639 | 2,219 | 312 | 0 | 43.6 % | 3.02/13.13/20.90 | 39.3/41.9/47.8 | 1–1 | – | 300 | 300 |

- run: 912 sent, A 80.7 %, errors 0, requested 1,200 replica-s = 1,200 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok
- knee: μ_SLO = 0.849 req/s (A crosses 0.95 between stages 3 and 4)

## What the run shows

The run shows a problem when stage 1 fails or stage 4 passes. Stage 1 passed and stage 4 failed, so the crossing is inside the stages: **μ_SLO(blend) = 0.849 req/s**. No request was shed. C = 6 × 0.849 = **5.094 req/s**.

**Outcome: as expected.** μ_SLO = 0.849 req/s.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 912; replica snapshots 303; hpa snapshots 101; composite points 101, max 13377; stderr error/fatal lines 0; memory killed=None peak 0.57 GiB; fates sum 912 vs generated 912 ok; hpa rows after t0 100; errors by type {}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

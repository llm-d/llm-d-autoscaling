# Step 3, run 6, static-replica baseline (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 103 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | run 3's load (`mixshift` in [`index.json`](../index.json), same seed 103) |
| Arm | pinned at 5 replicas, run 3's peak Ready count (min = max = 5) |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 5.81 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/mixshift/` (not committed) |

![load vs supply](load-vs-supply.svg)

Run 3's schedule served by 5 fixed pods. A was 1.000 in every phase. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1280 | 1.977 | 1.977 | 16,198 | 506 | 2,531 | 0 | 100.0 % | 0.40/0.70/0.98 | 19.7/21.5/23.3 | 5–5 | 2 | 6,400 | 6,400 |
| 2 | 1280 | 1.977 | 1.977 | 4,050 | 4,050 | 2,531 | 0 | 100.0 % | 0.15/0.20/0.23 | 21.7/22.5/23.2 | 5–5 | 3 | 6,400 | 6,400 |
| 3 | 1280 | 1.977 | 1.977 | 506 | 8,099 | 2,531 | 0 | 100.0 % | 0.10/0.11/0.12 | 25.8/29.4/31.2 | 5–5 | 3 | 6,400 | 6,400 |

- run: 7,593 sent, A 100.0 %, errors 0, requested 19,200 replica-s = 19,200 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

Not a pass/fail run: the cost reference for run 3. A 1.000, 1.000, 1.000 per phase (run 3: 0.872, 1.000, 0.898); 19,200 GPU-s (run 3: 13,860, 28 % fewer). The comparison is in the summary.

**Outcome: cost reference.** 19,200 GPU-s at A 1.000.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 7593; replica snapshots 831; hpa snapshots 277; composite points 277, max 34056; stderr error/fatal lines 0; memory killed=None peak 5.81 GiB; fates sum 7593 vs generated 7593 ok; hpa rows after t0 276; errors by type {}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

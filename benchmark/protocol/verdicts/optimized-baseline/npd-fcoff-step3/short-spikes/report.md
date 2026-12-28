# Step 3, run 9, short spikes (optimized-baseline/npd-fcoff, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcoff-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control off (`router/default-plugins.yaml`) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 109 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (the npd-fcoff.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `short-spikes` in [`index.json`](../index.json): the blend at 1.067 req/s for 300 s, then 6 × (79 s at 3.734 req/s, 150 s gap at 1.067 req/s), the last gap 720 s |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 2.47 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/raw-npd-fcoff/short-spikes/` (not committed) |

![load vs supply](load-vs-supply.svg)

Six 79 s spikes 150 s apart. Each spike added a pod and the gaps were too short to shed: the pool ratcheted to the cap of 6 by 1,180 s and held it until 1,835 s. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 1.067 | 1.070 | 3,744 | 2,283 | 321 | 0 | 100.0 % | 0.17/0.46/0.72 | 29.1/37.0/42.3 | 1–2 | 2 | 585 | 455 |
| 2 | 79 | 3.734 | 3.759 | 13,153 | 8,020 | 297 | 0 | 92.3 % | 0.21/0.66/9.68 | 41.5/47.2/78.8 | 2–2 | 5 | 222 | 158 |
| 3 | 150 | 1.067 | 1.080 | 3,779 | 2,304 | 162 | 0 | 68.5 % | 0.42/9.68/31.42 | 29.6/42.9/73.6 | 2–3 | 2 | 450 | 384 |
| 4 | 79 | 3.734 | 3.759 | 13,153 | 8,020 | 297 | 0 | 100.0 % | 0.19/0.47/0.78 | 31.7/34.0/36.4 | 3–3 | 5 | 290 | 237 |
| 5 | 150 | 1.067 | 1.080 | 3,779 | 2,304 | 162 | 0 | 100.0 % | 0.17/0.45/0.61 | 23.8/30.7/32.4 | 3–4 | 2 | 600 | 523 |
| 6 | 79 | 3.734 | 3.759 | 13,153 | 8,020 | 297 | 0 | 100.0 % | 0.17/0.49/0.84 | 26.3/28.0/31.4 | 4–4 | 5 | 343 | 316 |
| 7 | 150 | 1.067 | 1.080 | 3,779 | 2,304 | 162 | 0 | 100.0 % | 0.16/0.43/1.03 | 21.8/25.1/27.6 | 4–5 | 2 | 750 | 647 |
| 8 | 79 | 3.734 | 3.759 | 13,153 | 8,020 | 297 | 0 | 100.0 % | 0.16/0.44/0.73 | 24.1/25.7/28.9 | 5–5 | 5 | 411 | 395 |
| 9 | 150 | 1.067 | 1.080 | 3,779 | 2,304 | 162 | 0 | 100.0 % | 0.15/0.42/0.69 | 20.4/22.7/25.3 | 5–6 | 2 | 900 | 786 |
| 10 | 79 | 3.734 | 3.759 | 13,153 | 8,020 | 297 | 0 | 100.0 % | 0.17/0.46/0.73 | 22.7/23.6/24.7 | 6–6 | 5 | 474 | 474 |
| 11 | 150 | 1.067 | 1.080 | 3,779 | 2,304 | 162 | 0 | 100.0 % | 0.15/0.42/0.76 | 19.9/21.9/22.8 | 6–6 | 2 | 900 | 900 |
| 12 | 79 | 3.734 | 3.759 | 13,153 | 8,020 | 297 | 0 | 100.0 % | 0.17/0.47/1.03 | 22.9/24.2/26.5 | 6–6 | 5 | 474 | 474 |
| 13 | 720 | 1.067 | 1.071 | 3,746 | 2,284 | 771 | 0 | 100.0 % | 0.15/0.41/0.70 | 19.2/20.3/22.3 | 4–6 | 2 | 3,792 | 3,802 |

- run: 3,684 sent, A 98.0 %, errors 0, requested 10,191 replica-s = 10,191 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X in a gap, or requests fail at a scale-down.

- Gap 1 (379–529 s): A 0.685 with 2 Ready (spike 1 A 0.923). Every later spike and gap: A 1.000.
- Each spike caused a scale-up (requested at 315, 555, 810, 1,050 s); none Ready before its spike ended.
- Ready 2 → 6 by 1,180 s, held 6 to 1,835 s against a gap need of 2; then 5, 4, 3 at 1,835, 2,135, 2,435 s. Replica-seconds: 10,191 requested.

**Outcome: problem shown.** A 0.685 in gap 1; the pool ratcheted to the cap and held it for 655 s.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 3684; replica snapshots 512; hpa snapshots 171; composite points 171, max 39632; stderr error/fatal lines 0; memory killed=None peak 2.47 GiB; fates sum 3684 vs generated 3684 ok; hpa rows after t0 170; errors by type {}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

# Step 3, run 9, short spikes (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 109 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `short-spikes` in [`index.json`](../index.json): the blend at 1.019 req/s for 300 s, then 6 × (79 s at 3.566 req/s, 150 s gap at 1.019 req/s), the last gap 720 s |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 2.04 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/short-spikes/` (not committed) |

![load vs supply](load-vs-supply.svg)

Six 79 s spikes to 0.7 × C 150 s apart. Each spike raised the trigger and added one pod, and the gaps were too short to shed: the pool ratcheted to the cap of 6 by 1,195 s and held it until 1,820 s. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 1.019 | 1.020 | 3,569 | 2,176 | 306 | 0 | 98.7 % | 0.17/0.46/2.02 | 28.7/36.1/40.1 | 1–2 | 2 | 585 | 455 |
| 2 | 79 | 3.566 | 3.570 | 12,489 | 7,615 | 282 | 0 | 67.4 % | 0.45/7.04/10.48 | 38.3/41.8/47.3 | 2–2 | 5 | 222 | 158 |
| 3 | 150 | 1.019 | 1.020 | 3,569 | 2,176 | 153 | 0 | 49.7 % | 2.54/18.75/22.78 | 28.2/37.9/49.0 | 2–3 | 2 | 450 | 384 |
| 4 | 79 | 3.566 | 3.570 | 12,489 | 7,615 | 282 | 0 | 100.0 % | 0.19/0.51/0.78 | 30.3/32.8/36.6 | 3–3 | 5 | 290 | 237 |
| 5 | 150 | 1.019 | 1.020 | 3,569 | 2,176 | 153 | 0 | 100.0 % | 0.17/0.44/0.58 | 23.2/29.6/31.4 | 3–4 | 2 | 600 | 523 |
| 6 | 79 | 3.566 | 3.570 | 12,489 | 7,615 | 282 | 0 | 100.0 % | 0.17/0.47/0.74 | 25.7/27.0/29.8 | 4–4 | 5 | 343 | 316 |
| 7 | 150 | 1.019 | 1.020 | 3,569 | 2,176 | 153 | 0 | 100.0 % | 0.16/0.43/1.02 | 21.5/24.5/26.7 | 4–5 | 2 | 750 | 647 |
| 8 | 79 | 3.566 | 3.570 | 12,489 | 7,615 | 282 | 0 | 100.0 % | 0.16/0.46/0.74 | 23.7/24.9/26.9 | 5–5 | 5 | 396 | 395 |
| 9 | 150 | 1.019 | 1.020 | 3,569 | 2,176 | 153 | 0 | 100.0 % | 0.15/0.41/0.68 | 20.2/22.1/24.8 | 5–6 | 2 | 900 | 771 |
| 10 | 79 | 3.566 | 3.570 | 12,489 | 7,615 | 282 | 0 | 100.0 % | 0.16/0.42/0.71 | 22.4/23.6/24.8 | 6–6 | 5 | 474 | 474 |
| 11 | 150 | 1.019 | 1.020 | 3,569 | 2,176 | 153 | 0 | 100.0 % | 0.15/0.41/0.71 | 19.8/21.5/22.4 | 6–6 | 2 | 900 | 900 |
| 12 | 79 | 3.566 | 3.570 | 12,489 | 7,615 | 282 | 0 | 100.0 % | 0.16/0.43/0.72 | 22.5/23.5/25.7 | 6–6 | 5 | 474 | 474 |
| 13 | 720 | 1.019 | 1.021 | 3,572 | 2,178 | 735 | 0 | 100.0 % | 0.15/0.41/0.71 | 19.1/20.2/21.8 | 4–6 | 2 | 3,762 | 3,772 |

- run: 3,498 sent, A 95.1 %, errors 0, requested 10,146 replica-s = 10,146 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X in a gap, or requests fail at a scale-down.

- Gap 1 (379–529 s): A 0.497, with 2 Ready while the backlog from spike 1 drained (spike 1 A 0.674). Every later spike and gap: A 1.000.
- Each spike caused a scale-up (requested at 315, 555, 810 and 1,065 s); none of those pods was Ready before its spike ended (Ready 128 s after the request, spikes last 79 s).
- Ready rose 2, 3, 4, 5, 6 and held 6 from 1,195 to 1,820 s against a need of 2 in gaps and 5 in spikes; after the last spike it fell to 5, 4, 3 at 1,820, 2,120, 2,420 s. Replica-seconds: 10,146 requested.

**Outcome: problem shown.** A 0.497 in gap 1; the pool then ratcheted to the cap (6 against a gap need of 2) and held it for 625 s.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 3498; replica snapshots 512; hpa snapshots 171; composite points 171, max 37768; stderr error/fatal lines 0; memory killed=None peak 2.04 GiB; fates sum 3498 vs generated 3498 ok; hpa rows after t0 170; errors by type {}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

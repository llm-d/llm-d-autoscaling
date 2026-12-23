# Step 3, run 2, SO-active staircase (optimized-baseline/npd-fcoff, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcoff-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control off (`router/default-plugins.yaml`) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 102 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (the npd-fcoff.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `stair` in [`index.json`](../index.json): the blend in five 640 s stages at 0.15, 0.3, 0.5, 0.7 and 0.9 × C (C = 5.334 req/s) |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 5.68 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/raw-npd-fcoff/stair/` (not committed) |

![load vs supply](load-vs-supply.svg)

The blend in five 640 s stages from 0.80 to 4.80 req/s. Ready replicas rose 1 → 6 one pod per 180 s, and A was 1.000 in every stage. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 640 | 0.800 | 0.802 | 2,804 | 1,710 | 513 | 0 | 100.0 % | 0.16/0.42/0.68 | 22.9/26.9/33.1 | 1–2 | 1 | 1,265 | 1,135 |
| 2 | 640 | 1.600 | 1.603 | 5,609 | 3,420 | 1,026 | 0 | 100.0 % | 0.17/0.43/0.70 | 25.3/28.5/30.5 | 2–3 | 2 | 1,870 | 1,740 |
| 3 | 640 | 2.667 | 2.667 | 9,332 | 5,690 | 1,707 | 0 | 100.0 % | 0.17/0.45/0.75 | 27.5/31.9/34.5 | 3–5 | 3 | 2,850 | 2,590 |
| 4 | 640 | 3.734 | 3.736 | 13,071 | 7,970 | 2,391 | 0 | 100.0 % | 0.17/0.47/0.77 | 26.8/28.6/30.8 | 5–6 | 5 | 3,795 | 3,665 |
| 5 | 640 | 4.801 | 4.805 | 16,810 | 10,250 | 3,075 | 0 | 100.0 % | 0.19/0.51/0.80 | 31.7/33.5/36.5 | 6–6 | 6 | 3,840 | 3,840 |

- run: 8,712 sent, A 100.0 %, errors 0, requested 13,620 replica-s = 13,620 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when replicas do not rise with the stages, or A < X once the pool settled. `need` is `ceil(q / 0.889)`.

- Ready per stage 1–2, 2–3, 3–5, 5–6, 6 against a need of 1, 2, 3, 5, 6. The trigger's second-half mean read 1.40, 2.68, 4.51, 6.24 and 8.05 pods.
- A 1.000 in every stage and every 120 s bin; 0 errors.
- Scale-ups at 15, 690, 1,305, 1,605 and 1,965 s. Unexplained: none.

**Outcome: as expected.** Replicas followed the staircase; A 1.000; 13,620 GPU-s.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 8712; replica snapshots 703; hpa snapshots 235; composite points 235, max 56528; stderr error/fatal lines 0; memory killed=None peak 5.68 GiB; fates sum 8712 vs generated 8712 ok; hpa rows after t0 234; errors by type {}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

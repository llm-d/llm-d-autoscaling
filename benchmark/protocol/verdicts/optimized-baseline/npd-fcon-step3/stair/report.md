# Step 3, run 2, SO-active staircase (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 102 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `stair` in [`index.json`](../index.json): the blend in five 640 s stages at 0.15, 0.3, 0.5, 0.7 and 0.9 × C (C = 5.094 req/s) |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 5.11 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/stair/` (not committed) |

![load vs supply](load-vs-supply.svg)

The blend in five 640 s stages from 0.76 to 4.59 req/s. Ready replicas rose 1 → 6 one pod per 180 s, and A was 1.000 in every stage. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 640 | 0.764 | 0.769 | 2,690 | 1,640 | 492 | 0 | 100.0 % | 0.16/0.43/0.72 | 22.6/26.9/32.6 | 1–2 | 1 | 1,250 | 1,120 |
| 2 | 640 | 1.528 | 1.533 | 5,363 | 3,270 | 981 | 0 | 100.0 % | 0.17/0.43/0.71 | 24.7/28.3/30.3 | 2–3 | 2 | 1,870 | 1,740 |
| 3 | 640 | 2.547 | 2.550 | 8,922 | 5,440 | 1,632 | 0 | 100.0 % | 0.17/0.45/0.75 | 26.8/31.7/34.2 | 3–5 | 4 | 2,805 | 2,545 |
| 4 | 640 | 3.566 | 3.567 | 12,480 | 7,610 | 2,283 | 0 | 100.0 % | 0.17/0.48/0.78 | 26.3/27.8/30.0 | 5–6 | 5 | 3,795 | 3,665 |
| 5 | 640 | 4.585 | 4.589 | 16,056 | 9,790 | 2,937 | 0 | 100.0 % | 0.18/0.49/0.76 | 30.3/31.9/34.5 | 6–6 | 6 | 3,840 | 3,840 |

- run: 8,325 sent, A 100.0 %, errors 0, requested 13,560 replica-s = 13,560 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when replicas do not rise with the stages, or A < X once the pool settled. `need` is `ceil(q / 0.849)`.

- Ready per stage 1–2, 2–3, 3–5, 5–6, 6 against a need of 1, 2, 4, 5, 6. Each stage ended at or one above its need. The trigger's second-half mean read 1.33, 2.57, 4.30, 6.03 and 7.70 pods (`hpa-phases.txt`); stage 5 sits at the cap of 6.
- A was 1.000 in every stage and every 120 s bin; 0 errors, no request shed by flow control.
- Scale-ups at 30, 690, 1,320, 1,635 and 1,965 s; each new pod Ready 128 s later. Unexplained: none.

**Outcome: as expected.** Replicas followed the staircase; A 1.000; 13,560 GPU-s.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 8325; replica snapshots 703; hpa snapshots 235; composite points 235, max 54472; stderr error/fatal lines 0; memory killed=None peak 5.11 GiB; fates sum 8325 vs generated 8325 ok; hpa rows after t0 234; errors by type {}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

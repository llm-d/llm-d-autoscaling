# Step 3, run 4b, overload over the cap (optimized-baseline/npd-fcoff, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcoff-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control off (`router/default-plugins.yaml`) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 105 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (the npd-fcoff.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `overload-over` in [`index.json`](../index.json): the blend at 1.067 req/s for 1,280 s, then 1.5 × C = 8.001 req/s for 1,280 s |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; the client timeout (requests past it keep running) |
| Memory | peak RSS 8.06 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/raw-npd-fcoff/overload-over/` (not committed) |

![load vs supply](load-vs-supply.svg)

A step to 1.5 × C. The trigger read 13.1 pods on average and did not fall; the pool reached the cap of 6 at 1,960 s and held it, while the backlog grew in vLLM. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1280 | 1.067 | 1.069 | 3,739 | 2,280 | 1,368 | 0 | 99.9 % | 0.16/0.43/0.71 | 24.8/32.1/44.0 | 1–2 | 2 | 2,545 | 2,415 |
| 2 | 1280 | 8.001 | 8.002 | 27,995 | 17,070 | 10,242 | 8221 timeout | 2.6 % | 34.68/213.68/291.61 | 46.9/59.5/101.1 | 2–6 | 9 | 6,560 | 6,040 |

- run: 11,610 sent, A 14.0 %, errors {'timeout': 8221}, requested 9,105 replica-s = 9,105 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when the trigger reads 0 or falls while the load holds, or replicas stop below `maxReplicaCount`.

- The composite read 25,104 to 100,524 work tok/s in phase 2 (second-half mean 83,480, 13.1 pods); it did not fall.
- Ready 6 from 1,960 s to the end.
- Errors: 8,221 timeouts (no shedding without flow control; requests queue in vLLM, p90 TTFT 213.7 s). A 0.026 in phase 2.

**Outcome: as expected.** Trigger held, replicas at `maxReplicaCount`; A 0.140, 8,221 timeouts.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 11610; replica snapshots 575; hpa snapshots 192; composite points 192, max 100524; stderr error/fatal lines 0; memory killed=None peak 8.06 GiB; fates sum 11610 vs generated 11610 ok; hpa rows after t0 191; errors by type {'timeout': 8221}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

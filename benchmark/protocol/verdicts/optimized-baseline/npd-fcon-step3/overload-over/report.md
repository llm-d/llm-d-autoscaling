# Step 3, run 4b, overload over the cap (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 105 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `overload-over` in [`index.json`](../index.json): the blend at 1.019 req/s for 1,280 s, then 1.5 × C = 7.641 req/s for 1,280 s |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 4.66 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/overload-over/` (not committed) |

![load vs supply](load-vs-supply.svg)

A step to 1.5 × C. The trigger read 12.4 pods on average and never fell; the pool reached the cap of 6 at 1,960 s and held it. Flow control shed what 6 pods could not serve. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1280 | 1.019 | 1.020 | 3,567 | 2,175 | 1,305 | 0 | 99.8 % | 0.16/0.43/0.72 | 24.3/30.6/41.3 | 1–2 | 2 | 2,545 | 2,415 |
| 2 | 1280 | 7.641 | 7.643 | 26,740 | 16,305 | 9,783 | 3867 gateway_expired | 0.7 % | 30.20/39.93/60.86 | 39.3/53.0/65.7 | 2–6 | 9 | 6,560 | 6,040 |

- run: 11,088 sent, A 12.4 %, errors {'gateway_expired': 3867}, requested 9,105 replica-s = 9,105 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when the trigger reads 0 or falls while the load holds, or replicas stop below `maxReplicaCount`.

- The composite read 23,967 to 92,643 work tok/s in phase 2 (mean 79,023 in the second half, 12.4 pods); it did not fall while the load held.
- Ready reached 6 at 1,960 s and held 6 to the end; requested 6 from 1,830 s.
- Errors: 3,867 `gateway_expired` (flow control's 30 s TTL), no timeout. A 0.007 in phase 2, 0.000 after 6 were Ready: the requests that reached a pod after waiting in the router queue missed the 2 s TTFT (p50 TTFT 30.2 s).

**Outcome: as expected.** Trigger held above the cap, replicas at `maxReplicaCount`; A 0.124, 3,867 shed.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 11088; replica snapshots 575; hpa snapshots 192; composite points 192, max 92643; stderr error/fatal lines 0; memory killed=None peak 4.66 GiB; fates sum 11088 vs generated 11088 ok; hpa rows after t0 191; errors by type {'gateway_expired': 3867}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

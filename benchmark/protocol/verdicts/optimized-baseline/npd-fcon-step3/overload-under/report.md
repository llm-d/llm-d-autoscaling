# Step 3, run 4a, overload under the cap (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 104 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `overload-under` in [`index.json`](../index.json): the blend at 1.2 × μ_SLO(B) = 1.019 req/s for 1,280 s, then 0.8 × C = 4.075 req/s for 1,280 s |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 3.98 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/overload-under/` (not committed) |

![load vs supply](load-vs-supply.svg)

A step from 1.02 to 4.08 req/s. The trigger read 6.8 pods; the pool rose 2 → 6 one pod per 180 s and reached 6 Ready 680 s after the step, when A recovered to 1.000. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1280 | 1.019 | 1.020 | 3,567 | 2,175 | 1,305 | 0 | 100.0 % | 0.16/0.43/0.70 | 24.5/28.7/37.0 | 1–2 | 2 | 2,545 | 2,415 |
| 2 | 1280 | 4.075 | 4.076 | 14,260 | 8,695 | 5,217 | 341 gateway_expired | 62.7 % | 0.43/28.55/40.83 | 30.9/43.3/57.3 | 2–6 | 5 | 6,560 | 6,040 |

- run: 6,522 sent, A 70.2 %, errors {'gateway_expired': 341}, requested 9,105 replica-s = 9,105 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X after Ready replicas stop rising.

- Phase 1: 2 Ready (need 2), A 1.000.
- Phase 2: the HPA asked for 3, 4, 5 and 6 at 1,290, 1,470, 1,650 and 1,830 s (the 1 pod / 180 s policy); Ready at 1,420, 1,600, 1,780 and 1,960 s. A per 120 s fell to 0.09, 0.00, 0.01, 0.00 while the pool grew, with 341 requests shed by flow control (`gateway_expired`).
- From 1,960 s (6 Ready) to the end of the phase, A = 1.000 over 2,457 requests (per-request records).

**Outcome: as expected.** A 1.000 once Ready stopped rising; the cost is the 680 s ramp (phase 2 A 0.627, 341 shed).

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 6522; replica snapshots 575; hpa snapshots 192; composite points 192, max 48284; stderr error/fatal lines 0; memory killed=None peak 3.98 GiB; fates sum 6522 vs generated 6522 ok; hpa rows after t0 191; errors by type {'gateway_expired': 341}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

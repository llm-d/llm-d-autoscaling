# Step 3, run 10, scale-down (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 110 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `scale-down` in [`index.json`](../index.json): the blend at 0.9 × C = 4.585 req/s for 1,178 s, then 1,020 s steps at 0.6, 0.3 and 0.1 × C (needs 6, 4, 2, 1) |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; the drain (no request can fail at a scale-down) |
| Memory | peak RSS 4.87 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/scale-down/` (not committed) |

![load vs supply](load-vs-supply.svg)

A hold at 0.9 × C from one pod, then three steps down. The pool rose one pod per 180 s to 6 at 865 s, then shed one pod per 300 s after the 300 s window; no step ended at its need. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1178 | 4.585 | 4.587 | 16,047 | 9,785 | 5,403 | 1248 gateway_expired | 38.0 % | 1.92/30.90/75.00 | 35.9/48.4/65.2 | 1–6 | 6 | 5,193 | 4,543 |
| 2 | 1020 | 3.056 | 3.059 | 10,702 | 6,525 | 3,120 | 0 | 100.0 % | 0.16/0.44/0.73 | 24.2/26.1/29.4 | 6–6 | 4 | 6,120 | 6,120 |
| 3 | 1020 | 1.528 | 1.529 | 5,351 | 3,263 | 1,560 | 0 | 100.0 % | 0.15/0.42/0.71 | 20.8/22.2/23.3 | 3–6 | 2 | 4,881 | 4,896 |
| 4 | 1020 | 0.509 | 0.512 | 1,790 | 1,092 | 522 | 0 | 100.0 % | 0.15/0.41/0.64 | 19.9/25.1/27.6 | 1–3 | 1 | 2,227 | 2,107 |

- run: 10,605 sent, A 68.4 %, errors {'gateway_expired': 1248}, requested 18,421 replica-s = 18,421 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X after a step down, requests fail at a scale-down, or replicas have not reached the new need at the end of a step.

- Opening hold: from 1 Ready at 4.5 × its blend capacity, A per 120 s was 0.09, then 0.00 until 6 pods were Ready at 865 s; 1,248 requests shed by flow control (`gateway_expired`). From 865 s A = 1.000 (1,515 requests).
- Steps: A 1.000 in each. Time to the need and replica-seconds above it (requested): 0.6 × C (need 4) held 6 for the whole step, 2,040 above; 0.3 × C (need 2) ended at 3, 2,841 above; 0.1 × C (need 1) ended at 2, 1,207 above. Ready reached 4 at 2,810 s, 2 at 3,515 s and 1 at 3,860 s, then rose to 2 at 4,090 s.
- Requests failed at a scale-down: 0, by construction (§3.2).

**Outcome: problem shown.** No step ended at its need (6/4, 3/2, 2/1): one pod per 300 s sheds slower than the load falls. A 1.000 after each step.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 10605; replica snapshots 910; hpa snapshots 304; composite points 304, max 56735; stderr error/fatal lines 0; memory killed=None peak 4.87 GiB; fates sum 10605 vs generated 10605 ok; hpa rows after t0 303; errors by type {'gateway_expired': 1248}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

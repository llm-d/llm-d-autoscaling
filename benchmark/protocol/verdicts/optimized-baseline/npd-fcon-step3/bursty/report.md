# Step 3, run 8, bursty (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 108 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `bursty` in [`index.json`](../index.json): the blend at 0.2 × C = 1.019 req/s for 720 s, then 3 × (158 s at 0.7 × C = 3.566 req/s, 720 s at 1.019 req/s) |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; the drain (no request can fail at a scale-down) |
| Memory | peak RSS 2.69 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/bursty/` (not committed) |

![load vs supply](load-vs-supply.svg)

Three 158 s spikes to 0.7 × C between 720 s quiet phases. Each spike's added pod was Ready only after or at the end of the spike, and the pool shed back to 2–3 between spikes. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 720 | 1.019 | 1.021 | 3,572 | 2,178 | 735 | 0 | 100.0 % | 0.17/0.43/0.71 | 24.8/32.6/36.4 | 1–2 | 2 | 1,425 | 1,295 |
| 2 | 158 | 3.566 | 3.570 | 12,489 | 7,615 | 564 | 122 gateway_expired | 37.4 % | 6.72/41.15/51.71 | 39.6/45.7/59.8 | 2–3 | 5 | 459 | 329 |
| 3 | 720 | 1.019 | 1.021 | 3,572 | 2,178 | 735 | 1 gateway_expired | 96.2 % | 0.16/0.43/22.47 | 21.2/26.2/37.2 | 2–4 | 2 | 2,377 | 2,257 |
| 4 | 158 | 3.566 | 3.570 | 12,489 | 7,615 | 564 | 45 gateway_expired | 38.3 % | 20.31/34.33/46.14 | 36.9/44.2/56.6 | 2–4 | 5 | 603 | 343 |
| 5 | 720 | 1.019 | 1.021 | 3,572 | 2,178 | 735 | 0 | 97.3 % | 0.15/0.42/16.24 | 20.9/25.3/31.5 | 3–4 | 2 | 2,489 | 2,494 |
| 6 | 158 | 3.566 | 3.570 | 12,489 | 7,615 | 564 | 0 | 84.2 % | 0.41/3.31/17.06 | 35.1/38.7/49.7 | 3–3 | 5 | 588 | 474 |
| 7 | 720 | 1.019 | 1.021 | 3,572 | 2,178 | 735 | 0 | 97.4 % | 0.16/0.42/10.81 | 21.2/22.9/27.4 | 3–4 | 2 | 2,481 | 2,470 |

- run: 4,632 sent, A 81.5 %, errors {'gateway_expired': 168}, requested 10,422 replica-s = 10,422 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X in a quiet phase, or requests fail at a scale-down.

- Quiet phases: A 1.000, 0.962, 0.973 and 0.974, all ≥ X; Ready 1–2, 2–4, 3–4, 3–4 against a need of 2.
- Spikes: A 0.374, 0.383 and 0.842, with 122, 45 and 0 requests shed (`gateway_expired`). In spike 1 (720–878 s) pods were requested at 735 and 915 s and Ready at 865 and 1,045 s. Before spike 2 the pool had shrunk to 2 (4 → 3 at 1,215 s, 3 → 2 at 1,515 s): the trigger's maximum over the 300 s scale-down window was 12,698 work tok/s, 1.997 pods, so it proposed 2. Spike 2 started from 2 pods.
- Requests failed at a scale-down: 0, by construction (a draining blis pod finishes its work, §3.2).
- Replica-seconds: 10,422 requested.

**Outcome: as expected** on the run's criteria (quiet phases ≥ 0.962, no scale-down failures). The spikes themselves had A 0.37 to 0.84: a spike shorter than the reaction is served by the pods held at its start, and the 0.2 × C quiet load sits at 1.6 pods, just under the 2 → 3 boundary.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 4632; replica snapshots 734; hpa snapshots 245; composite points 245, max 37239; stderr error/fatal lines 0; memory killed=None peak 2.69 GiB; fates sum 4632 vs generated 4632 ok; hpa rows after t0 244; errors by type {'gateway_expired': 168}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

# Step 3, run 1, knee 2048:2048 (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 1 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../../terms.json); threshold 14,938 (rendered; a pinned knee does not depend on it) work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-2048x2048` in [`knee-2048x2048.json`](knee-2048x2048.json): four 300 s stages at 0.6, 0.8, 1.0 and 1.25 × an estimate of 1.1 req/s (from a short probe at 1.5 req/s of 8192:256, and 1.0 / 0.7 req/s for the other mixes) |
| Arm | pinned at 1 replica (min = max = 1); the HPA reads and logs the trigger but cannot move the pool |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 0.65 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/knee-2048x2048/` (not committed) |

![load vs supply](load-vs-supply.svg)

One replica under four 300 s stages of 2048:2048. A crossed X = 0.95 between the stages around 0.897 req/s; the trigger rose with the offered rate. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 0.660 | 0.660 | 1,352 | 1,352 | 198 | 0 | 100.0 % | 0.17/0.18/0.23 | 26.8/27.7/27.9 | 1–1 | – | 300 | 300 |
| 2 | 300 | 0.880 | 0.880 | 1,802 | 1,802 | 264 | 0 | 99.2 % | 0.18/0.24/0.88 | 32.8/34.2/34.5 | 1–1 | – | 300 | 300 |
| 3 | 300 | 1.100 | 1.100 | 2,253 | 2,253 | 330 | 10 gateway_expired | 43.6 % | 3.04/16.24/24.57 | 37.7/40.4/40.6 | 1–1 | – | 300 | 300 |
| 4 | 300 | 1.375 | 1.377 | 2,819 | 2,819 | 413 | 104 gateway_expired | 0.0 % | 15.50/26.55/30.41 | 40.1/46.4/57.0 | 1–1 | – | 300 | 300 |

- run: 1,205 sent, A 50.1 %, errors {'gateway_expired': 114}, requested 1,200 replica-s = 1,200 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok
- knee: μ_SLO = 0.897 req/s (A crosses 0.95 between stages 2 and 3)

## What the run shows

The run shows a problem when stage 1 fails or stage 4 passes. Stage 1 passed and stage 4 failed, so the crossing is inside the stages: **μ_SLO(2048:2048) = 0.897 req/s**. Flow control shed 10 requests in stage 3 and 104 in stage 4 as `gateway_expired` (their 30 s queue TTL passed). Both stages are past the crossing; stages 1 and 2 shed none, so the TTL does not move μ_SLO. With the earlier 60 s TTL this knee gave 0.896 req/s (superseded attempt, summary).

**Outcome: as expected.** μ_SLO = 0.897 req/s.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 1205; replica snapshots 289; hpa snapshots 97; composite points 97, max 13450; stderr error/fatal lines 0; memory killed=None peak 0.65 GiB; fates sum 1205 vs generated 1205 ok; hpa rows after t0 96; errors by type {'gateway_expired': 114}; max prompt 2048 tokens (max-model-len 32768).

## Amendments

None.

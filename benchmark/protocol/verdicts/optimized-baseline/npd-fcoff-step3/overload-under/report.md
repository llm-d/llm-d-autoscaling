# Step 3, run 4a, overload under the cap (optimized-baseline/npd-fcoff, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcoff-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control off (`router/default-plugins.yaml`) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 104 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (the npd-fcoff.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `overload-under` in [`index.json`](../index.json): the blend at 1.067 req/s for 1,280 s, then 0.8 × C = 4.267 req/s for 1,280 s |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; the client timeout (requests past it keep running) |
| Memory | peak RSS 5.28 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/raw-npd-fcoff/overload-under/` (not committed) |

![load vs supply](load-vs-supply.svg)

A step from 1.07 to 4.27 req/s. The trigger read 7.1 pods; the pool rose 2 → 6 and reached 6 Ready 680 s after the step. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1280 | 1.067 | 1.069 | 3,739 | 2,280 | 1,368 | 0 | 100.0 % | 0.16/0.43/0.67 | 25.1/29.1/37.9 | 1–2 | 2 | 2,545 | 2,415 |
| 2 | 1280 | 4.267 | 4.268 | 14,932 | 9,105 | 5,463 | 104 timeout | 53.5 % | 0.56/94.37/145.94 | 42.0/50.9/65.8 | 2–6 | 5 | 6,560 | 6,040 |

- run: 6,831 sent, A 62.8 %, errors {'timeout': 104}, requested 9,105 replica-s = 9,105 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X after Ready replicas stop rising.

- Phase 1: 2 Ready, A 1.000.
- Phase 2: requested 3 to 6 at 1,290 to 1,830 s, Ready at 1,420, 1,600, 1,780 and 1,960 s. A per 120 s 0.29, 0.00, 0.13, 0.08, 0.00, 0.49 during the ramp; 104 client timeouts.
- From 1,960 s (6 Ready), A = 0.969 over 2,551 requests: the backlog built in vLLM during the ramp drained by 2,040 s (A 0.49 in the bin from 1,920 s). blis keeps serving requests past their timeout, which a cluster would free (§3.2), so this recovery is slower than a cluster's.

**Outcome: as expected.** A 0.969 once Ready stopped rising; phase 2 A 0.535, 104 timeouts.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 6831; replica snapshots 575; hpa snapshots 192; composite points 192, max 53748; stderr error/fatal lines 0; memory killed=None peak 5.28 GiB; fates sum 6831 vs generated 6831 ok; hpa rows after t0 191; errors by type {'timeout': 104}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

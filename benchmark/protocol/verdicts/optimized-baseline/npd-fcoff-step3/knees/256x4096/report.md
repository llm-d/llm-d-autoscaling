# Step 3, run 1, knee 256:4096 (optimized-baseline/npd-fcoff, Qwen3-14B variant)

Part of the [step 3 summary](../../../npd-fcoff-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control off (`router/default-plugins.yaml`) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 1 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (the npd-fcoff.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../../terms.json); threshold 14,619 (rendered; a pinned knee does not depend on it) work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-256x4096` in [`knee-256x4096.json`](knee-256x4096.json): four 300 s stages at 0.6, 0.8, 1.0 and 1.25 × an estimate of 0.8 req/s (from a short probe at 1.5 req/s of 8192:256, and 1.0 / 0.7 req/s for the other mixes) |
| Arm | pinned at 1 replica (min = max = 1); the HPA reads and logs the trigger but cannot move the pool |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 1.0 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/raw-npd-fcoff/knee-256x4096/` (not committed) |

![load vs supply](load-vs-supply.svg)

One replica under four 300 s stages of 256:4096. A crossed X = 0.95 between the stages around 0.700 req/s; the trigger rose with the offered rate. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 0.480 | 0.480 | 123 | 1,966 | 144 | 0 | 100.0 % | 0.11/0.12/0.13 | 25.4/27.3/28.7 | 1–1 | – | 300 | 300 |
| 2 | 300 | 0.640 | 0.640 | 164 | 2,621 | 192 | 0 | 100.0 % | 0.12/0.14/0.15 | 30.7/33.7/34.1 | 1–1 | – | 300 | 300 |
| 3 | 300 | 0.800 | 0.800 | 205 | 3,277 | 240 | 0 | 86.7 % | 0.14/3.55/24.83 | 38.7/41.8/46.3 | 1–1 | – | 300 | 300 |
| 4 | 300 | 1.000 | 1.000 | 256 | 4,096 | 300 | 35 timeout | 1.0 % | 68.78/140.52/166.34 | 38.2/55.0/58.4 | 1–1 | – | 300 | 300 |

- run: 876 sent, A 62.4 %, errors {'timeout': 35}, requested 1,200 replica-s = 1,200 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok
- knee: μ_SLO = 0.700 req/s (A crosses 0.95 between stages 2 and 3)

## What the run shows

The run shows a problem when stage 1 fails or stage 4 passes. Stage 1 passed and stage 4 failed, so the crossing is inside the stages: **μ_SLO(256:4096) = 0.700 req/s**. Stage 4 had 35 timeouts. The 300 s stages are under two request lifetimes at the TPOT limit, so this μ_SLO is an upper bound (run-set.md §2).

**Outcome: as expected.** μ_SLO = 0.700 req/s.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 876; replica snapshots 303; hpa snapshots 101; composite points 101, max 16027; stderr error/fatal lines 0; memory killed=None peak 1.0 GiB; fates sum 876 vs generated 876 ok; hpa rows after t0 100; errors by type {'timeout': 35}; max prompt 256 tokens (max-model-len 32768).

## Amendments

None.

# Step 3, run 5, agentic (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 106 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `agentic` in [`index.json`](../index.json): blis multi-turn sessions (shared 4,096-token system prompt, 10 rounds, 2 s pauses, context ≤ 32k), 0.124 then 0.372 req/s (0.1 and 0.3 × C × mean ISL of B, over an estimated 14,364-token mean prompt), sessions per second = rate / 10 |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 0.49 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/agentic/` (not committed) |

![load vs supply](load-vs-supply.svg)

Multi-turn sessions at 0.1 then 0.3 of the pool's prompt-token capacity. The trigger stayed under one pod's threshold except in bursts; the pool moved 1 ↔ 2. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1280 | 0.124 | 0.114 | 1,276 | 37 | 146 | 0 | 100.0 % | 0.14/0.20/0.24 | 18.2/19.2/22.1 | 1–1 | – | 1,280 | 1,280 |
| 2 | 2560 | 0.372 | 0.377 | 4,706 | 132 | 966 | 0 | 100.0 % | 0.16/0.23/0.29 | 20.5/23.6/25.4 | 1–2 | – | 4,885 | 4,630 |

- run: 1,112 sent, A 100.0 %, errors 0, requested 6,165 replica-s = 6,165 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 8 after the last (session rounds); stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X once settled, or any context-overflow error.

- A 1.000 in both phases; 0 errors; the longest prompt was 26,551 tokens (max-model-len 32,768): no context overflow.
- The trigger read 0.28 and 0.83 pods (second-half means); the pool scaled 1 → 2 at 1,600 s, 2 → 1 at 2,195 s, 1 → 2 at 2,365 s and 2 → 1 at 3,950 s. The sizing is not judged here (run-set.md §2).
- The sessions lack per-conversation system prompts and subagent fan-out (3-blis-evaluation.md §3.3).

**Outcome: as expected.** A 1.000, 0 errors, no context overflow.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 1120; replica snapshots 831; hpa snapshots 277; composite points 277, max 11009; stderr error/fatal lines 0; memory killed=None peak 0.49 GiB; fates sum 1120 vs generated 1120 ok; hpa rows after t0 276; errors by type {}; max prompt 26551 tokens (max-model-len 32768).

## Amendments

None.

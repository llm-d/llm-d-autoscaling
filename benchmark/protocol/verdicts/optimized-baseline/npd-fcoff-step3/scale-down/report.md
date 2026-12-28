# Step 3, run 10, scale-down (optimized-baseline/npd-fcoff, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcoff-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control off (`router/default-plugins.yaml`) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 110 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (the npd-fcoff.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `scale-down` in [`index.json`](../index.json): the blend at 0.9 × C = 4.801 req/s for 1,178 s, then 1,020 s steps at 0.6, 0.3 and 0.1 × C (needs 6, 4, 2, 1) |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; the client timeout and the drain |
| Memory | peak RSS 6.58 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/raw-npd-fcoff/scale-down/` (not committed) |

![load vs supply](load-vs-supply.svg)

A hold at 0.9 × C from one pod, then three steps down. The pool reached 6 at 865 s, but the backlog queued in vLLM kept A near 0 to 1,320 s; no step ended at its need. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1178 | 4.801 | 4.803 | 16,804 | 10,247 | 5,658 | 2204 timeout | 6.8 % | 115.21/204.24/283.98 | 47.0/59.5/157.0 | 1–6 | 6 | 5,193 | 4,543 |
| 2 | 1020 | 3.200 | 3.203 | 11,206 | 6,833 | 3,267 | 0 | 78.1 % | 0.41/63.21/110.03 | 25.2/44.1/62.2 | 6–6 | 4 | 6,120 | 6,120 |
| 3 | 1020 | 1.600 | 1.603 | 5,608 | 3,420 | 1,635 | 0 | 100.0 % | 0.16/0.42/0.71 | 21.0/22.5/23.9 | 4–6 | 2 | 4,994 | 5,004 |
| 4 | 1020 | 0.533 | 0.535 | 1,873 | 1,142 | 546 | 0 | 100.0 % | 0.15/0.42/0.70 | 19.8/25.2/27.7 | 1–4 | 1 | 2,309 | 2,194 |

- run: 11,106 sent, A 46.1 %, errors {'timeout': 2204}, requested 18,616 replica-s = 18,616 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X after a step down, requests fail at a scale-down, or replicas have not reached the new need at the end of a step.

- Opening hold: A 0.068, 2,204 timeouts. 6 Ready at 865 s, but A stayed 0.010 from 865 to 1,178 s: without flow control the backlog from the 1-pod ramp sits in vLLM, and blis serves every request past its timeout (§3.2), so 6 pods first drained it.
- Step 0.6 × C: A 0.781 (0.245 in its first 300 s, then 1.000) — **A < X after a step down**, a consequence of the hold's backlog.
- Steps: 0.6 × C held 6 (need 4), 2,040 replica-s above; 0.3 × C ended at 4 (need 2), 2,954 above; 0.1 × C ended at 2 (need 1), 1,289 above. Ready 4 at 2,810 s, 2 at 3,545 s, 1 at 3,845 s, then 2 at 4,045 s.
- Requests failed at a scale-down: 0, by construction.

**Outcome: problem shown.** No step ended at its need; A 0.781 in the first step (backlog from the hold). A 1.000 in the last two steps.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 11106; replica snapshots 910; hpa snapshots 304; composite points 304, max 58821; stderr error/fatal lines 0; memory killed=None peak 6.58 GiB; fates sum 11106 vs generated 11106 ok; hpa rows after t0 303; errors by type {'timeout': 2204}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

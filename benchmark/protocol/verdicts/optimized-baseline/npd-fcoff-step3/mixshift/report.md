# Step 3, run 3, mix-shift at constant rate (optimized-baseline/npd-fcoff, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcoff-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control off (`router/default-plugins.yaml`) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 103 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (the npd-fcoff.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `mixshift` in [`index.json`](../index.json): 2.100 req/s (0.5 × 6 × 0.700) throughout, 1,280 s each of 8192:256, 2048:2048 and 256:4096 |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; none beyond those |
| Memory | peak RSS 5.98 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/raw-npd-fcoff/mixshift/` (not committed) |

![load vs supply](load-vs-supply.svg)

A constant 2.1 req/s whose mix moves from prefill-heavy to decode-heavy. The trigger rose with the mix, and the pool held 4, 4, then 5–6. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1280 | 2.100 | 2.100 | 17,203 | 538 | 2,688 | 0 | 86.9 % | 0.41/5.30/29.25 | 22.6/70.1/72.7 | 1–4 | 3 | 4,520 | 4,130 |
| 2 | 1280 | 2.100 | 2.100 | 4,301 | 4,301 | 2,688 | 0 | 100.0 % | 0.16/0.21/0.25 | 23.9/24.9/25.6 | 4–4 | 3 | 5,120 | 5,120 |
| 3 | 1280 | 2.100 | 2.100 | 538 | 8,602 | 2,688 | 0 | 100.0 % | 0.10/0.11/0.13 | 25.5/29.2/33.7 | 4–6 | 4 | 6,920 | 6,665 |

- run: 8,064 sent, A 95.6 %, errors 0, requested 16,560 replica-s = 16,560 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X once settled, or settled replicas differ from the need by more than the headroom. Headroom needs `ceil(q / (0.7 × μ_SLO(m)))`: 3, 4, 5 (needs 3, 3, 4).

- **Phase 1 (8192:256):** Ready 1 → 4 by 520 s. A 0.679 in the first 520 s, then 1.000. The trigger's second-half mean read 2.94 pods; its maximum, 22,972 work tok/s (3.61 pods), asked for 4 at 390 s, one above the headroom need of 3, and the 300 s scale-down window held 4 for the rest of the phase (760 s).
- **Phase 2 (2048:2048):** 4 Ready (headroom need 4). A 1.000.
- **Phase 3 (256:4096):** trigger 4.42 pods; Ready 5 at 2,800 s and 6 at 3,070 s, back to 5 at 3,575 s. A 1.000 throughout (the 4 pods held from phase 2 absorbed the shift).
- Run 3 peaked at 6 Ready, so run 6 pins 6.

**Outcome: problem shown** (by one pod): phase 1 held 4 against a headroom need of 3 for 760 s, and phase 3 reached 6 against 5 for 505 s. A 1.000 once settled; A 0.956 for the run.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 8064; replica snapshots 831; hpa snapshots 277; composite points 277, max 35809; stderr error/fatal lines 0; memory killed=None peak 5.98 GiB; fates sum 8064 vs generated 8064 ok; hpa rows after t0 276; errors by type {}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

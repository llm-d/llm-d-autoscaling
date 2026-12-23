# Step 3, run 8, bursty (optimized-baseline/npd-fcoff, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcoff-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control off (`router/default-plugins.yaml`) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 108 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (the npd-fcoff.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `bursty` in [`index.json`](../index.json): the blend at 0.2 × C = 1.067 req/s for 720 s, then 3 × (158 s at 3.734 req/s, 720 s at 1.067 req/s) |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; the drain (no request can fail at a scale-down) |
| Memory | peak RSS 3.55 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/raw-npd-fcoff/bursty/` (not committed) |

![load vs supply](load-vs-supply.svg)

Three 158 s spikes to 0.7 × C between 720 s quiet phases. The pool held 3 between spikes and rose to 4 after each, and A stayed at or above 0.970 in every phase. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 720 | 1.067 | 1.071 | 3,746 | 2,284 | 771 | 0 | 100.0 % | 0.16/0.43/0.70 | 24.5/32.6/35.4 | 1–3 | 2 | 1,890 | 1,630 |
| 2 | 158 | 3.734 | 3.741 | 13,087 | 7,980 | 591 | 0 | 100.0 % | 0.20/0.49/0.75 | 34.8/38.4/43.7 | 3–4 | 5 | 617 | 487 |
| 3 | 720 | 1.067 | 1.071 | 3,746 | 2,284 | 771 | 0 | 100.0 % | 0.15/0.42/0.71 | 21.0/25.5/33.7 | 3–4 | 2 | 2,497 | 2,502 |
| 4 | 158 | 3.734 | 3.741 | 13,087 | 7,980 | 591 | 0 | 100.0 % | 0.20/0.49/0.78 | 35.7/39.7/44.0 | 3–4 | 5 | 610 | 480 |
| 5 | 720 | 1.067 | 1.071 | 3,746 | 2,284 | 771 | 0 | 100.0 % | 0.16/0.42/0.70 | 21.1/25.4/30.0 | 3–4 | 2 | 2,489 | 2,494 |
| 6 | 158 | 3.734 | 3.741 | 13,087 | 7,980 | 591 | 0 | 97.0 % | 0.21/0.58/6.14 | 36.7/40.9/45.3 | 3–3 | 5 | 603 | 474 |
| 7 | 720 | 1.067 | 1.071 | 3,746 | 2,284 | 771 | 0 | 100.0 % | 0.16/0.42/0.68 | 21.4/23.1/26.0 | 3–4 | 2 | 2,496 | 2,500 |

- run: 4,857 sent, A 99.6 %, errors 0, requested 11,202 replica-s = 11,202 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X in a quiet phase, or requests fail at a scale-down.

- Quiet phases: A 1.000 in all four; Ready 1–3, 3–4, 3–4, 3–4 against a need of 2.
- Spikes: A 1.000, 1.000 and 0.970. The pool already had 3 pods at each spike's start: in quiet phase 1 the trigger reached 14,873 work tok/s (2.34 pods) and asked for 3 at 255 s. In each quiet phase its maximum over the 300 s scale-down window stayed above 2 pods (13,282 in 1,215–1,515 s, 2.09 pods), so the pool never fell to 2 until the end.
- Each spike's added pod (requested 735, 1,620, 2,505 s) was Ready after the spike ended.
- Requests failed at a scale-down: 0, by construction (§3.2). Replica-seconds: 11,202 requested.

**Outcome: as expected.** Quiet phases A 1.000; spikes A ≥ 0.970 from the pods held between spikes; 11,202 GPU-s.

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 4857; replica snapshots 734; hpa snapshots 245; composite points 245, max 39341; stderr error/fatal lines 0; memory killed=None peak 3.55 GiB; fates sum 4857 vs generated 4857 ok; hpa rows after t0 244; errors by type {}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

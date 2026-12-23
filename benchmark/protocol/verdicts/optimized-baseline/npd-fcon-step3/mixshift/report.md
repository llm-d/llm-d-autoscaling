# Step 3, run 3, mix-shift at constant rate (optimized-baseline/npd-fcon, Qwen3-14B variant)

Part of the [step 3 summary](../../npd-fcon-step3.md). Simulator numbers: blis priced this plant; they are not GPU measurements. n = 1.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb`; blis-substrate `v0.14.0` catalog entry `qwen3-14b` |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](../qwen3-14b-h100-bf16-vllm-tp1.yaml): H100, bf16, TP1, block size 16, max-num-seqs 128, gpu-memory-utilization 0.90, max-model-len 32768; EPP flow control on (`router/npd-fcon-plugins.yaml`, defaultRequestTTL 30 s, noEndpointRequestTTL 60 s) |
| Cold start | 128 s (`loading_delay`), from the step 5 GPU run of this overlay (Qwen3-8B) |
| Metrics | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s (KEDA default) |
| Seed | load seed 103 (`schedule.seed` in `blis-run.json`); blis's default seed |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (the npd-fcon.yaml law, model changed to Qwen/Qwen3-14B), rendered with `standup --dry-run` against `ocp/vllm-npd.yaml`; [`scaledobjects-rendered.yaml`](../scaledobjects-rendered.yaml) |
| Policy | [`policy.json`](policy.json) as run (arm applied), from [`terms.json`](../terms.json); threshold 6,358 work tok/s |
| Model | `Qwen/Qwen3-14B` (step 3 substitute for Qwen/Qwen3-8B, absent from blis's catalog), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `mixshift` in [`index.json`](../index.json): 1.977 req/s (0.5 × 6 × 0.659) throughout, 1,280 s each of 8192:256, 2048:2048 and 256:4096 |
| Arm | ScaledObject active (translated policy, threshold 6,358 work tok/s), from `minReplicaCount` 1 Ready |
| Gaps exposed | see the summary's "Simulator gaps"; the flow-control metrics (the λ term reads blis's arrivals) |
| Memory | peak RSS 4.86 GiB of a 40.0 GiB budget; not killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/raw-npd-fcon/mixshift/` (not committed) |

![load vs supply](load-vs-supply.svg)

A constant 1.977 req/s whose mix moves from prefill-heavy to decode-heavy. The work-rate trigger rose with the mix's per-request work, and the pool went 3, 3–4, 5. A dipped after the start and after the shift to 256:4096. The trigger panel is the HPA's own reading at each sync (the composite metric of the translated formula), from blis's decision log, not a Prometheus query. Every number is a simulator number.

## Per stage

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1280 | 1.977 | 1.977 | 16,198 | 506 | 2,531 | 0 | 87.2 % | 0.41/6.15/23.13 | 24.5/59.6/70.9 | 1–3 | 2 | 3,630 | 3,370 |
| 2 | 1280 | 1.977 | 1.977 | 4,050 | 4,050 | 2,531 | 0 | 100.0 % | 0.16/0.22/0.25 | 26.2/27.7/29.4 | 3–4 | 3 | 4,230 | 4,105 |
| 3 | 1280 | 1.977 | 1.977 | 506 | 8,099 | 2,531 | 97 gateway_expired | 89.8 % | 0.10/0.12/26.87 | 25.8/33.1/42.0 | 3–5 | 3 | 6,000 | 5,740 |

- run: 7,593 sent, A 92.3 %, errors {'gateway_expired': 97}, requested 13,860 replica-s = 13,860 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## What the run shows

The run shows a problem when A < X once settled, or settled replicas differ from the need by more than the configuration's headroom. With `thresholdWork = 0.70 × ν_max` the headroom need is `ceil(q / (0.7 × μ_SLO(m)))`: 3, 4 and 5 for the three phases (need 2, 3, 3).

- **Phase 1 (8192:256):** Ready 1 → 3 by 325 s, settled at 3, the headroom need. A 0.690 in the first 520 s, from 1 pod at 2× its capacity, then 1.000.
- **Phase 2 (2048:2048):** Ready 3–4, ending at 3; the trigger read 2.65 pods (second half). A 1.000.
- **Phase 3 (256:4096):** the trigger rose to 4.15 pods; Ready 3 → 4 at 2,800 s and 5 at 2,980 s, the headroom need. A 0.797 from the shift (2,560 s) to 2,980 s, with 97 requests shed by flow control after the 30 s TTL; A 0.952 after 5 were Ready.
- The law sees the mix: the request rate never changed, and the trigger moved from 2.78 to 2.65 to 4.15 pods. Run 3 peaked at 5 Ready, so run 6 pins 5.

**Outcome: as expected.** Settled at 3, 3 and 5 against headroom needs of 3, 4 and 5; A ≥ 0.952 once settled. Transients: 520 s at the start, 420 s after the shift to 256:4096 (A 0.797, 97 shed).

Gate (run-set.md §4, 3-blis-evaluation.md §3.7): records 7593; replica snapshots 831; hpa snapshots 277; composite points 277, max 34056; stderr error/fatal lines 0; memory killed=None peak 4.86 GiB; fates sum 7593 vs generated 7593 ok; hpa rows after t0 276; errors by type {'gateway_expired': 97}; max prompt 8192 tokens (max-model-len 32768).

## Amendments

None.

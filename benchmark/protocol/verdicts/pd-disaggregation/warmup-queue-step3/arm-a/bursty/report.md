# Step 3, run 8: bursty (pd-disaggregation/warmup-queue, arm A)

Part of the [step 3 summary](../../../warmup-queue-step3.md). No simulator numbers: the run did not start.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb` was not checked out (`Repository not found`). No TTFT patch, no `blis` binary |
| BLIS scenario | [`deepseek-v2-lite-h100-pd.yaml`](../../../uncached-concurrency-step3/deepseek-v2-lite-h100-pd.yaml), router [`router/pd-always.yaml`](../../../uncached-concurrency-step3/router/pd-always.yaml) |
| Cold start | 120 s (`loading_delay`) |
| Metrics | scrape 15 s, `metrics_delay_s` 0, HPA sync 15 s, `pollingInterval` 15 s |
| Policy | [`policy.json`](../policy.json): queue trigger `waiting` sum, threshold 1, scale-up stabilization 0, scale-up 100% per 15 s. Approximated; see the summary |
| Model | `deepseek-ai/DeepSeek-V2-Lite`, 1 H100 per replica (TP1), both roles |
| SLO | TTFT <= 2 s, TPOT <= 0.05 s; X = 0.95 |
| Run | 8, bursty, arm A |
| Load | `bursty` in [`index.json`](../../load/index.json): quiet Q = 435 s at 0.2 × C = 7.753 req/s, then three cycles of a spike R = 135 s at 0.7 × C = 27.136 req/s and a quiet phase Q. Seed 108. 2,145 s, 24,481 requests expected |
| Arm | ScaledObjects active, each pool from `minReplicaCount` (2) |
| Raw results | not produced |

The load-vs-supply figures were not drawn. There is no HPA log, so the `ready` column was not read. `blis_run.py` would have counted `WarmingUp` as ready in the stage series; the ready-after-spike count for this trial is the HPA column, and neither series exists.

Spike stages would be 2, 4 and 6 (t = 435, 1,005 and 1,575 s). Decode need at the spike is 5 and in the quiet phase is 2 (`ceil(q / 6.461)`). Prefill need is 2 and 1 (`ceil(q / 15.328)`).

## What the run shows

**Outcome: inconclusive.** The lab checkout is unavailable, so A, errors, replica-seconds, and replicas Ready only after the spike were not measured.

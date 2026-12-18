# Step 3, run 9: short spikes (pd-disaggregation/warmup-queue, arm A)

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
| Run | 9, short spikes, arm A |
| Load | `short-spikes` in [`index.json`](../../load/index.json): 300 s at 0.2 × C = 7.753 req/s, then six spikes of 67 s at 0.7 × C = 27.136 req/s separated by gaps G = 150 s, then Q = 435 s. Seed 109. 1,887 s, 22,422 requests expected |
| Arm | ScaledObjects active, each pool from `minReplicaCount` (2) |
| Raw results | not produced |

The load-vs-supply figures were not drawn. There is no HPA log, so the `ready` column was not read. A replica requested during a 67 s spike would be scored Ready-after-spike from that column, not from `blis_run.py`'s stage series.

Spike stages would be 2, 4, 6, 8, 10 and 12. Decode need in a spike is 5 and in a gap is 2. Prefill need is 2 and 1.

## What the run shows

**Outcome: inconclusive.** The lab checkout is unavailable, so A, errors, replica-seconds, and whether each spike's replica was Ready before the spike ended were not measured.

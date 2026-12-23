# Step 3, run 9: short spikes (pd-disaggregation/warmup-queue, arm B)

Part of the [step 3 summary](../../../warmup-queue-step3.md). No simulator numbers: the run did not start.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb` was not checked out (`Repository not found`). No TTFT patch, no `blis` binary |
| BLIS scenario | [`deepseek-v2-lite-h100-pd.yaml`](../../../uncached-concurrency-step3/deepseek-v2-lite-h100-pd.yaml), router [`router/pd-always.yaml`](../../../uncached-concurrency-step3/router/pd-always.yaml) |
| Cold start | 120 s (`loading_delay`). Scale-up stabilization is 120 s. WarmingUp's own seconds were not read from the lab |
| Metrics | scrape 15 s, `metrics_delay_s` 0, HPA sync 15 s, `pollingInterval` 15 s |
| Policy | [`policy.json`](../policy.json): the same queue trigger as arm A, scale-up stabilization 120 s, no `scalingModifiers` |
| Model | `deepseek-ai/DeepSeek-V2-Lite`, 1 H100 per replica (TP1), both roles |
| SLO | TTFT <= 2 s, TPOT <= 0.05 s; X = 0.95 |
| Run | 9, short spikes, arm B |
| Load | The same `short-spikes` schedule as arm A ([`index.json`](../../load/index.json)): 300 s at 7.753 req/s, six spikes of 67 s at 27.136 req/s, gaps of 150 s, final quiet 435 s. Seed 109 |
| Arm | ScaledObjects active, each pool from `minReplicaCount` (2) |
| Raw results | not produced |

The load-vs-supply figures were not drawn. There is no HPA log. Whether a spike's replica was Ready before the spike ended would be column `ready` of `signals-hpa-<role>.csv`.

## What the run shows

**Outcome: inconclusive.** The lab checkout is unavailable. Gap attainment against 0.95, spike attainment, and replica-seconds against arm A were not measured.

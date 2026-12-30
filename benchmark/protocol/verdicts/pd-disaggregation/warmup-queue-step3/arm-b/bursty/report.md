# Step 3, run 8: bursty (pd-disaggregation/warmup-queue, arm B)

Part of the [step 3 summary](../../../warmup-queue-step3.md). No simulator numbers: the run did not start.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb` was not checked out (`Repository not found`). No TTFT patch, no `blis` binary |
| BLIS scenario | [`deepseek-v2-lite-h100-pd.yaml`](../../../uncached-concurrency-step3/deepseek-v2-lite-h100-pd.yaml), router [`router/pd-always.yaml`](../../../uncached-concurrency-step3/router/pd-always.yaml) |
| Cold start | 120 s (`loading_delay`). Scale-up stabilization is 120 s. WarmingUp's own seconds were not read from the lab; if they are extra time after Loading, this window is short of Loading + WarmingUp |
| Metrics | scrape 15 s, `metrics_delay_s` 0, HPA sync 15 s, `pollingInterval` 15 s |
| Policy | [`policy.json`](../policy.json): the same queue trigger as arm A, scale-up stabilization 120 s. No `scalingModifiers`: the recorder's metric table has `ready_pods` and no pods-that-exist gauge, so `queued + replicas - ready` was not written |
| Model | `deepseek-ai/DeepSeek-V2-Lite`, 1 H100 per replica (TP1), both roles |
| SLO | TTFT <= 2 s, TPOT <= 0.05 s; X = 0.95 |
| Run | 8, bursty, arm B |
| Load | The same `bursty` schedule as arm A ([`index.json`](../../load/index.json)): Q = 435 s at 7.753 req/s, three spikes of R = 135 s at 27.136 req/s. Seed 108 |
| Arm | ScaledObjects active, each pool from `minReplicaCount` (2) |
| Raw results | not produced |

The load-vs-supply figures were not drawn. There is no HPA log. Ready-after-spike would be column `ready` of `signals-hpa-<role>.csv`.

## What the run shows

**Outcome: inconclusive.** The lab checkout is unavailable. Spike attainment, quiet-phase attainment against 0.95, and replica-seconds against arm A were not measured.

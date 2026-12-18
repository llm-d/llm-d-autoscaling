# blis evaluation: pd-disaggregation/warmup-queue

Step 3 of the [evaluation protocol](../../README.md)
([`3-blis-evaluation.md`](../../3-blis-evaluation.md)), for
[llm-d-autoscaling#1640](https://github.com/llm-d/llm-d-autoscaling/issues/1640).
Two arms, runs 8 and 9 only, on the plant already priced in
[uncached-concurrency-step3](uncached-concurrency-step3.md). That tree is unchanged.

Every number this evaluation would report is a simulator number. None was
produced: the lab checkout is not available, so the four runs are *not run*.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb` (branch `signals-hpa`), the commit [§3.2](../../3-blis-evaluation.md) describes. `git clone https://github.com/vishakha-ramani/blis-signal-lab` returned `Repository not found`. That account's public repositories do not include it, and `25f2dfb6259853e784ee9e85911c8e4fa63770c6` is not a commit of `inference-sim/inference-sim`. No `blis` binary was built, and the TTFT projection patch was not applied |
| Catalog | The same as uncached-concurrency-step3: blis-substrate `v0.14.0`, identity `deepseek-v2-lite`. Not re-resolved; the lab was not checked out |
| BLIS scenario | [`deepseek-v2-lite-h100-pd.yaml`](uncached-concurrency-step3/deepseek-v2-lite-h100-pd.yaml) and router [`router/pd-always.yaml`](uncached-concurrency-step3/router/pd-always.yaml), reused. GPU type and parallelism match that evaluation |
| Scenario | Hand-written ScaledObjects, not a `standup --dry-run` of a new scenario file. Replica bounds and target names are copied from [`uncached-concurrency-step3/scaledobjects.json`](uncached-concurrency-step3/scaledobjects.json) |
| Arms | [Arm A](warmup-queue-step3/arm-a/policy.json): queue trigger, scale-up window 0. [Arm B](warmup-queue-step3/arm-b/policy.json): the same trigger, scale-up window 120 s. `so_to_policy.py` printed no note for either |
| Model | `deepseek-ai/DeepSeek-V2-Lite`, 1 H100 per replica (TP1), both roles |
| SLO | TTFT <= 2 s, TPOT <= 0.05 s; X = 0.95, the same statement as uncached-concurrency-step3 |
| μ_SLO and C | Copied from that evaluation's step 3 knees, not from step 5. Blend μ_SLO = 6.461 req/s, C = 6 × 6.461 = 38.766 req/s. These are properties of one replica on this plant. Prefill blend knee 15.328 req/s, from [`index-prefill.json`](uncached-concurrency-step3/index-prefill.json), is what a later table's prefill `need` would use |
| Cold start | 120 s (`loading_delay`): the protocol's default, the same value as the reused plant. No GPU measurement |
| Metrics pipeline | scrape 15 s, `metrics_delay_s` 0, HPA sync 15 s, `pollingInterval` 15 s, as the reused plant |
| Seed | blis's default (no `--seed`); load seeds are in [`load/index.json`](warmup-queue-step3/load/index.json) (bursty 108, short spikes 109) |
| Loads | [`load/`](warmup-queue-step3/load/): `gen_load.py runs --target blis` with `--spike 135 --quiet 435 --gap 150`. One schedule for both arms. `gen_load.py` also writes the other runs; those files were not kept |
| Lengths | From **Arm A**, on purpose. R = 15 + 0 + 120 = 135 s, Q = 300 + 15 + 120 = 435 s, run 9 spike = 67 s, G = min(2 × 135, 300 / 2) = 150 s. Arm B's 120 s window is longer than the time Arm A's spike leaves after a request at t = 0, so a hold that waits out the cold start finishes after Arm A's spike. Lengths taken from Arm B would hide that |
| Scope | Runs 8 and 9. Runs 1 to 7 and 10 are *not run*: #1640 asks for the burst and the short spikes. Prefix-cache fill and per-band attainment are out of scope, as the issue says |
| Memory | No run was started. The reused plant's bursty peaked at 43.01 GiB. This load is 24,481 requests (bursty) and 22,422 (short spikes), against 218,238 in that run |

## Translation of the triggers

Both ScaledObjects, both arms. One trigger.

| Trigger | Query | blis terms | Fidelity |
|---|---|---|---|
| `queued` | `sum(llm_d_epp_flow_control_queue_size)` | `waiting`, `sum`, `role` of the ScaledObject | approximated |

`llm_d_epp_flow_control_queue_size` is not in the [§3.4 translation table](../../3-blis-evaluation.md).
The issue states that blis holds flow-control requests only at zero pods, so a
literal series would stay at 0 through a spike and the scale loop would not
see the queue. `waiting` is `vllm:num_requests_waiting`, summed across Ready
pods of that role. It diverges in two places: it is the engine queue, and it
is per role, where the EPP queue is one fleet series. Both runs 8 and 9 use
it, so the comparison is about the scale loop's reaction to an engine queue
during Loading, not about flow-control admission or the prefix cache.

`ready_pods` (`kube_deployment_status_replicas_ready`) is exact in that table.
No row translates a count of pods that exist (Pending, Loading, WarmingUp, and
Ready). The formula `queued + replicas - ready` was therefore not written.
Arm B does not set `scalingModifiers`. The summary of #1640's ready-pod term
is below.

## What Arm B does not include

The HPA compares its desired count with `current`, which includes pods that
are not Ready. The reused plant's bursty log shows `current` 3 while `ready`
is still 2, reason "within range". A formula of `queued` alone would treat
those pods as capacity. The intended formula, target 1, `AverageValue`, was
`queued + replicas - ready`, with `ready` = `ready_pods`.

The lab checkout that would name the pods-that-exist gauge returned repository
not found. The translation table, which is the recorder's metric list at
`25f2dfb`, has no such gauge. Arm B ships the queue trigger and the 120 s
scale-up window. The ready-pod term is not in the policy.

WarmingUp's own seconds were not read. The protocol's lifecycle is Pending,
then Loading (`loading_delay`), then WarmingUp, then Ready, and this repo sets
only `loading_delay`. Upstream `inference-sim` treats WarmingUp as a
request-count phase after `LoadingDelay`, and skips it when no warm-up is
configured. The window is 120 s, the cold start the run set uses as "requested
to Ready". If the lab's WarmingUp is extra time after Loading, 120 s is short
of Loading + WarmingUp.

## Simulator gaps that apply

From 3-blis-evaluation.md §3.2, the same ones as the reused plant, plus the
substitution above:

- **No flow control.** The trigger does not read the EPP queue.
- **Requests past the client timeout keep running** (inference-sim#2291).
- **A draining pod finishes its work.** `requests_errored_at_end` is 0 by
  construction in runs 8 and 9.
- **Scrapes and syncs on the same instants.**
- **Random prompts.** The prefix cache does not hit. KV warm-up is not priced.
- **`blis_run.py` counts `WarmingUp` as ready** when it builds the stage
  series (`READY = ("Active", "WarmingUp")`). "Ready only after the spike"
  is the HPA log's `ready` column. The two were not compared; no log exists.

## Lengths and the shared schedule

Quiet 7.753 req/s (0.2 × C), spike 27.136 req/s (0.7 × C).

`need` for a later table, `ceil(q / μ)`, ignoring `minReplicaCount`:

- Decode, μ = 6.461: spike `ceil(27.136 / 6.461) = 5`, quiet `ceil(7.753 / 6.461) = 2`.
- Prefill, μ = 15.328: spike `ceil(27.136 / 15.328) = 2`, quiet `ceil(7.753 / 15.328) = 1`.

Scale-down is the queue guide's 300 s window and 100% per 15 s, so Q can
shrink the pool. Scale-up is 100% per 15 s. From 2 pods that is +2 per period
until the cap (prefill 4, decode 6). Arm A's window is 0, so a deep queue can
ask for those pods inside the spike. Arm B's window keeps the lowest
recommendation of the last 120 s.

## Runs

| # | Run | Arm | Status | Outcome | A | Errors | GPU-seconds | Report |
|---|---|---|---|---|---|---|---|---|
| 1–7, 10 | the rest of the run set | — | not run | out of scope for #1640 | | | | |
| 8 | bursty | A | not run | lab checkout unavailable | | | | [report](warmup-queue-step3/arm-a/bursty/report.md) |
| 8 | bursty | B | not run | lab checkout unavailable | | | | [report](warmup-queue-step3/arm-b/bursty/report.md) |
| 9 | short spikes | A | not run | lab checkout unavailable | | | | [report](warmup-queue-step3/arm-a/short-spikes/report.md) |
| 9 | short spikes | B | not run | lab checkout unavailable | | | | [report](warmup-queue-step3/arm-b/short-spikes/report.md) |

## How the two arms sit on one spike

The schedule is the same for both arms. The times below are the load clock of one bursty spike, repeated three times. They are the policy's windows, not a measured replica trace. Attainment and replica-seconds were not measured.

```
spike start          +120 s              spike end +135 s          quiet continues
|---- 27.136 req/s ----|                     |-------- 7.753 req/s --------|
Arm A  window 0: a sync during the spike can request pods immediately
       loading_delay 120 s: a pod requested at the start is Ready near the spike's end
Arm B  holds the lowest recommendation for 120 s, so the request waits out most of the spike
       then loading_delay 120 s: that pod is Ready after the spike, in the quiet phase
```

```mermaid
flowchart LR
  spike["Spike 135 s at 27.136 req/s"] --> armA["Arm A: scale-up window 0"]
  spike --> armB["Arm B: scale-up hold 120 s"]
  armA --> now["Can request on the next sync"]
  armB --> hold["Keeps the lowest recommendation for 120 s"]
  now --> delay["Ready 120 s after the request"]
  hold --> delay
  delay --> unread["Replica-seconds and attainment: not measured"]
```

## Arm A against Arm B

Same schedule (`load/index.json`). GPU-seconds would be requested
replica-seconds × 1 GPU. Attainment lost in the spike is Arm A's spike A
minus Arm B's. Replica-seconds saved are Arm A's minus Arm B's. Quiet-phase
A for Arm B is compared with X = 0.95 and is not folded into the spike cost.
"Ready only after the spike" would be read from `signals-hpa-<role>.csv`
column `ready`, against each spike's end.

| Run | Phase | A, Arm A | A, Arm B | A lost in the spike | GPU-s, Arm A | GPU-s, Arm B | Replica-s saved |
|---|---|---|---|---|---|---|---|
| 8 | spikes (stages 2, 4, 6) | not measured | not measured | not measured | not measured | not measured | not measured |
| 8 | quiet (stages 1, 3, 5, 7) | not measured | not measured | | not measured | not measured | not measured |
| 9 | spikes (stages 2, 4, 6, 8, 10, 12) | not measured | not measured | not measured | not measured | not measured | not measured |
| 9 | gaps and final quiet | not measured | not measured | | not measured | not measured | not measured |

Predictions from #1640, unchecked: Arm A adds more replicas per spike than
the need, some Ready only after the spike, higher replica-seconds. Arm B adds
fewer. Spike attainment is equal or lower. Quiet-phase attainment stays at or
above 0.95.

## Discarded attempts

| Attempt | Reason |
|---|---|
| Clone `vishakha-ramani/blis-signal-lab` and check out `25f2dfb` | GitHub: `Repository not found`. The public repo list for that account has no `blis-signal-lab`. `inference-sim/inference-sim` has no commit `25f2dfb` and its autoscaler is not this lab's KEDA loop |

To run the four simulations once a checkout at `25f2dfb` exists, apply
[`uncached-concurrency-step3/overload-under/lab-patch.diff`](uncached-concurrency-step3/overload-under/lab-patch.diff),
build `blis`, and run one `blis_run.py` at a time. `--scenarios` is the
reused plant directory. `--load` is `warmup-queue-step3/load`. `--policy` is
`arm-a/policy.json` or `arm-b/policy.json`, with `--active`, for `--run
bursty` and `--run short-spikes`. If the lab's recorder has a pods-that-exist
gauge, put it in `terms.json` as `replicas` and set Arm B's
`scalingModifiers` to `queued + replicas - ready` before translating again.
If WarmingUp is a delay after `loading_delay`, raise Arm B's
`stabilizationWindowSeconds` to Loading + WarmingUp and translate again. Do
not recompute R from Arm B.

## Conclusions

2026-12-13. No attainment, no replica-seconds, no ready-after-spike count.

**Verdict.** The two policies and the shared runs 8 and 9 load are written.
The comparison #1640 asks for was not measured, because blis-signal-lab at
`25f2dfb` could not be checked out. Arm B's ready-pod formula was not
expressed: the metric table has `ready_pods` and no pods-that-exist gauge.

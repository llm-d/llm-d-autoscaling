# GPU evaluation: coord-disaggregation/uncached-concurrency (step 5)

Step 5 of the [evaluation protocol](../../README.md)
([`5-gpu-evaluation.md`](../../5-gpu-evaluation.md)) for the scenario of
[`uncached-concurrency.md`](uncached-concurrency.md) (steps 1 and 3), on the
same plant, model and loads as
[`coordinator-kv-step5.md`](coordinator-kv-step5.md), so each run compares with
coordinator-kv's same run.

**Result.** Over runs 2, 3, 4a, 5, 8, 9 and 10, mean attainment 0.900 against
coordinator-kv's 0.832, for 6.3 % more GPU-seconds over the load window. Better
on overload under the cap (+0.218 for 7 % fewer GPU-seconds), bursty (+0.225),
short spikes (+0.099) and mix-shift (+0.048 for 2 % fewer), equal on the
staircase and agentic, and worse on scale-down (−0.116 for 8 % more). By the
decision rule fixed before the runs the scenario **does not pass**: two of its
three clauses hold (mean attainment, GPU-seconds within 10 %), and the third, no
run losing more than 0.05 at equal or higher cost, fails on scale-down alone.
That loss is in the run's opening hold, where this scenario's replica decisions
were equal to or earlier than coordinator-kv's (below); n = 1.

## Plant

| | |
|---|---|
| Namespace | `step5-coord-uncached-concurrency-20261203` (protocol naming) |
| Guide | llm-d/llm-d#3111 at `5433661c` (PD-only overlays), as coordinator-kv step 5; llm-d-benchmark at the same commit |
| Overlay | [`coordinator-kv-step5/plant-overlay`](coordinator-kv-step5/plant-overlay/kustomization.yaml): RDMA (multi-NIC annotation, `rdma/roce_gdr`, `UCX_MAX_RMA_RAILS=1`, `UCX_NET_DEVICES`) and the model cache |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per role, H100 80GB HBM3 (2 GPUs per replica) |
| ScaledObjects | as rendered from the scenario, decode formula patched after the knee (below) |
| Node exclusions | a node anti-affinity on the prefill and decode roles excludes three nodes, each found faulty during this step (below); it changes only where pods schedule |
| Cold start | about 340 to 370 s from the model cache (prefill 4 Ready after 339 s; decode 2 after 305 s) |

### Plant faults and discarded attempts

| When (UTC) | Fault | Effect | Action |
|---|---|---|---|
| 2026-12-03 21:57 | a GPU lost on one node (device plugin: "failed to get nvlink state: GPU is lost") | the second decode pod failed admission there in a loop | node excluded (anti-affinity), revision `8a593e95` to `9eaba51c` |
| 2026-12-04 02:15 to 03:25, run 2 | one node's RDMA path broken: a decode pod scheduled there during the run pulled KV at 0.52 GB/s (2.06 s per transfer, 978 transfers) against 8.3 to 8.9 GB/s on the others | 20 % of 8192-token prompts missed TTFT; A 0.944 | run discarded; node excluded (revision `52ddaa4b`); a per-run transport gate added (every decode pod with transfers in the run at 2 GB/s or more) |
| 2026-12-04 04:06 to 12:20, runs 2, 8, 9, 4a, 10, 5 | a decode floor pod's GPU stuck at 495 MHz (SM clock; max 1,980), on a node the rollout chose | that pod's mean inter-token latency 47 to 62 ms against 20 to 28 ms on the others, in every run | six runs discarded ([`uncached-concurrency-step5/discarded/slow-gpu/`](uncached-concurrency-step5/discarded/slow-gpu/)); node excluded (revision `7493b25c`); a per-run GPU gate added (every serving GPU at 1,000 MHz or more, every decode pod's mean ITL within 1.5 x of the median) |

The transport gate before the first run (KV transfer across racks: 5.2 GB/s per
transfer, 0 failed) and the GPU clock check passed; the faults were on nodes
that pods reached later, by scale-up or rollout. Every reported run passed both
per-run gates. Run 3 and knee 1d ran before the second and third faults, on
pods whose transfers (8.7 to 9.0 GB/s) and ITL (20 to 21.5 ms) were checked.

## Calibration (knee 1d)

Decode blend knee, decode pinned at 1 and prefill at 4: μ_SLO(B) 1.313 req/s
(coordinator-kv step 5: 1.260). Running + waiting on the decode pod at that
rate: 88.2 (stage means over each stage's last 120 s, interpolated). By the
scenario's rules the decode constants became concurrency 0.7 × 88.2 = **62**
(the scenario's blis placeholder was 72) and completions 0.7 × 1.313 = **0.919**
(the scenario had 0.882 from coordinator-kv's knee), patched into the live
`ScaledObject` before the runs. The prefill divisor stays 5549 (0.7 × the GPU
8192:256 knee's 7,927 uncached tok/s).

## Runs

GPU-seconds over the load window (requested replica-seconds × 2 GPUs, both
pools), against [coordinator-kv step 5](coordinator-kv-step5.md)'s same run on
the same load:

| # | Run | coordinator-kv A / GPU-s | this scenario A / GPU-s | Δ A | Δ GPU-s | Report |
|---|---|---|---|---|---|---|
| 2 | staircase | 0.988 / 30,937 | 0.992 / 33,546 | +0.003 | +8.4 % | [report](uncached-concurrency-step5/stair/report.md) |
| 3 | mix-shift | 0.857 / 42,935 | 0.905 / 42,250 | +0.048 | −1.6 % | [report](uncached-concurrency-step5/mixshift/report.md) |
| 4a | overload under the cap | 0.640 / 28,271 | 0.857 / 26,311 | +0.218 | −6.9 % | [report](uncached-concurrency-step5/overload-under/report.md) |
| 5 | agentic | 0.993 / 16,560 | 0.991 / 24,840 | −0.002 | +50.0 % | [report](uncached-concurrency-step5/agentic/report.md) |
| 8 | bursty | 0.628 / 38,651 | 0.853 / 40,300 | +0.225 | +4.3 % | [report](uncached-concurrency-step5/bursty/report.md) |
| 9 | short spikes | 0.895 / 30,741 | 0.994 / 32,243 | +0.099 | +4.9 % | [report](uncached-concurrency-step5/short-spikes/report.md) |
| 10 | scale-down | 0.822 / 40,060 | 0.706 / 43,110 | −0.116 | +7.6 % | [report](uncached-concurrency-step5/scale-down/report.md) |
| | mean / total | 0.832 / 228,155 | **0.900 / 242,600** | +0.068 | +6.3 % | |

Run 6 (static baseline) and runs 4b and 7 were not run: the cost reference is
coordinator-kv step 5's run 6 (same load), 4b cannot be served, and 7 needs a
floor of 0.

## The decision rule (fixed before the runs)

| Clause | Result |
|---|---|
| mean A over runs 2, 3, 4a, 5, 8, 9, 10 at least coordinator-kv's (0.832) | holds: 0.900 |
| GPU-seconds over the load window at most 10 % more | holds: +6.3 % |
| no run losing more than 0.05 at equal or higher cost (agentic exempt) | **fails: scale-down, −0.116 at +7.6 %** |

**Scale-down.** All of the loss is in the opening hold at 0.9 × C (A 0.423
against 0.634); the three steps down hold 0.961, 0.985 and 0.996. The replica
decisions in the hold are equal to or earlier than coordinator-kv's: prefill 2
and decode 4 Ready at 382 s (coordinator-kv: 414 s), prefill 3 at 562 s (594 s).
The misses are TTFT in every prompt class (2,500 of the 4,535 requests that completed in the hold missed, spread over 256-token prompts that never reach prefill, 2048-token and 8192-token ones; 274 more errored):
a decode backlog from the opening, while both pools are below the need. The
backlog plays out differently: coordinator-kv starts at one decode pod and 1,219
queued requests fail at the Coordinator's 60 s timeout, which drains its queue;
this scenario starts at two, 219 fail, and the surviving backlog is served late
(TTFT p90 71 s against 5.9 s). The difference is in how a shared opening backlog
resolves, not in what the triggers asked for; with one run per scenario it is
not separable from run-to-run variation.

## Predictions of step 1, on the GPU

1. **Prefill does not scale on a drained backlog: holds.** In scale-down, prefill
   returns to 2 at 1,342 s after the load drops and adds no pod after it.
2. **Decode floor removes the second-phase opening: holds.** Mix-shift phase 2
   holds A 0.999 (coordinator-kv's opening: 0.446).
3. **Decode sizing at moderate load: holds.** In scale-down's 0.6 × C step decode
   holds 4 pods, `ceil(2.99 / (0.7 × 1.313)) = 4` against `ceil(q / μ_SLO) = 3`.
4. **`lam` reads the client rate: holds in 27 of 34 settled stages.** The
   corrected `lam` reads 0.88 to 1.06 × the client rate (0.95 to 1.05 in 27 of 34
   stages; the outliers are short spikes' 150 to 192 s stages, too short for the
   1 m rate windows to settle). The raw counter reads 0.98 to 1.98 × and moves
   with the mix: in the mix-shift, 1.98 × in the 8192:256 phase (every request
   prefill-routed) and 0.98 × in the 256:4096 phase (none), while the corrected
   one holds 0.98 to 1.01 across all three.
5. **Overall: holds on attainment and cost** (0.900 against 0.832, +6.3 %), with
   the scale-down exception above.

## Conclusions

- The variant is better than coordinator-kv on five of seven runs and equal on
  one, at 6.3 % more GPU-seconds, and its largest gains are where coordinator-kv
  was weakest: overload under the cap and bursty (+0.22 each), from the decode
  floor and from decode holding pods between spikes.
- The pre-registered rule fails on one run, scale-down, whose loss is in an
  opening where both scenarios made the same replica decisions. A second
  scale-down run of each scenario would show whether it repeats.
- The corrected `lam` works on the GPU and the raw counter does not: under the
  Coordinator the raw counter's headroom swings with the mix from 1 × to 2 ×.
- The plant needed three node exclusions in two days (a lost GPU, a broken RDMA
  path, a GPU stuck at 495 MHz), each reached by pods after the standup gates.
  Step 5 runs should gate every run, not only the standup, on KV transport and
  GPU health; the gates used here are the local `transport_gate_uc.py` and
  `gpu_gate_uc.py` (to be added to the gpu-evaluation skill).

## Log

- 2026-12-03 21:44 to 21:57 UTC: standup (rc 0).
- 2026-12-03 21:57 UTC: lost GPU on one node; 23:55 node excluded; 00:08 rollout done (`9eaba51c`).
- 2026-12-04 00:10 to 00:20 UTC: gates 4a to 4g pass.
- 2026-12-04 00:19 to 00:44 UTC: knee 1d; decode formula patched (62, 0.919).
- 2026-12-04 00:47 to 02:14 UTC: run 3 (mix-shift), A 0.905.
- 2026-12-04 02:15 to 03:25 UTC: run 2 (staircase), discarded (broken RDMA path on one node); node excluded, transport gate added.
- 2026-12-04 04:06 to 12:20 UTC: runs 2, 8, 9, 4a, 10, 5, discarded (GPU at 495 MHz on a floor pod); node excluded, GPU gate added; KEDA's bearer token re-minted.
- 2026-12-04 13:09 to 22:01 UTC: runs 2, 8, 9, 4a, 10, 5 rerun, every transport and GPU gate passed.

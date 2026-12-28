# blis evaluation: optimized-baseline/npd-fcon (Qwen3-14B variant)

Step 3 of the [evaluation protocol](../../README.md)
([`3-blis-evaluation.md`](../../3-blis-evaluation.md)), produced with the
`blis-evaluation` skill, for the flow-control-on work-rate law
`npd-fcon.yaml` with the trigger fixes of 2026-12-22 (arrival as
`clamp_min(D2 + delta(queue_size[1m]) / 60, 0)`, vLLM series pinned by pod
regex, `> 0` denominators with `or vector(DEF)`, length means capped at
32,768, the EPP `up` guard, `ignoreNullValues: "false"`, a `currentReplicas`
fallback, `defaultRequestTTL` 30 s; "Fixes applied" in the step 1 verdict
[`npd-fcon.md`](npd-fcon.md)). There is no step 2 or step 5 verdict for
npd-fcon; the FC-off twin's step 5 is
[`npd-fcoff-step5.md`](npd-fcoff-step5.md) (Qwen3-8B). The FC-off
counterpart was evaluated on the same plant: [`npd-fcoff-step3.md`](npd-fcoff-step3.md).

**Model change.** The scenario serves `Qwen/Qwen3-8B`, which blis's catalog
(blis-substrate `v0.14.0`) does not hold: `blis catalog resolve --model
Qwen/Qwen3-8B` gives no identity. By decision of the evaluation's owner, step 3
runs `npd-fcon-qwen3-14b.yaml`, the same law serving `Qwen/Qwen3-14B`
(identity `qwen3-14b`). Every number here is for Qwen3-14B and does not
carry over to the Qwen3-8B plant.

Every number here is a simulator number, for the plant blis priced. None is a
GPU measurement, and none is given to step 5.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb` (branch `signals-hpa`), the built binary in the evaluation pod (Linux, Go 1.27); no patch |
| Catalog | blis-substrate `v0.14.0`: `Qwen/Qwen3-14B` resolves to `qwen3-14b` ("the entry's model.yaml names this source repository"); `Qwen/Qwen3-8B` resolves to none |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](npd-fcon-step3/qwen3-14b-h100-bf16-vllm-tp1.yaml), written for the evaluation (no vendored aisimulate scenario serves qwen3-14b) from the vendored `llama-3.1-70b-instruct-h100-fp8-vllm-tp2.yaml`: H100, TP1 (the overlay's 1 GPU per replica), bf16, `max_num_seqs` 128, `gpu_memory_utilization` 0.90, `max_model_len` 32768 (the overlay and scenario); `block_size` 16 stated because blis's oracle resolves no default for qwen3-14b on H100 (blis-vllm#68). The overlay runs vLLM 0.31.0; blis models 0.32.0 with v0.31.0's engine behaviour (its warning). One 8-GPU node, above `maxReplicaCount` 6 |
| Router | [`router/npd-fcon-plugins.yaml`](npd-fcon-step3/router/npd-fcon-plugins.yaml): the rendered EndpointPickerConfig verbatim (default plugins, `flowControl` gate, `defaultRequestTTL` 30 s, `noEndpointRequestTTL` 60 s). blis's embedded router runs it: requests queue in flow control and expire as `gateway_expired` |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon-qwen3-14b.yaml` (differs from `npd-fcon.yaml` in the model block, model PVC size and `workDir`), rendered with `llmdbenchmark standup --dry-run` against `benchmark/config/cluster-configs/ocp/vllm-npd.yaml`: [`scaledobjects-rendered.yaml`](npd-fcon-step3/scaledobjects-rendered.yaml) |
| ScaledObject | [`scaledobjects.json`](npd-fcon-step3/scaledobjects.json): `qwen-qwe-0ea5a190-wen3-14b-npd-fcon` → `qwen-qwe-0ea5a190-wen3-14b-decode`, `minReplicaCount` 1, `maxReplicaCount` 6, scale-up 1 pod / 180 s, scale-down 1 pod / 300 s after 300 s, `pollingInterval` unset (30 s), fallback `{failureThreshold 3, replicas 1, currentReplicas}`. Policy [`policy.json`](npd-fcon-step3/policy.json) (threshold 6,358) and [`policy-knees.json`](npd-fcon-step3/policy-knees.json) (rendered 14,938, used by the pinned knees), from [`terms.json`](npd-fcon-step3/terms.json). `so_to_policy.py` noted: "written as helper triggers ['d', 'lout', 'lp', 's'] and the composite metric; the HPA log's composite_value is the trigger's value" |
| Model | `Qwen/Qwen3-14B` (step 3 substitute, above), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s (llm-d-benchmark's `random_*` profiles); X = 0.95 |
| Mix set M | 8192:256, 2048:2048, 256:4096; blend B draws each request's mix from M with equal weight |
| Threshold rule | `thresholdWork = 0.70 × ν_max`. The rule's knee mix 8192:128 is not in M; as in step 5, the 8192:256 knee sets it before run 2 |
| Cold start | 128 s (`loading_delay`): the step 5 GPU measurement of this overlay (Qwen3-8B, [`npd-fcoff-step5.md`](npd-fcoff-step5.md)); none exists for Qwen3-14B |
| Metrics pipeline | scrape 5 s (the rendered `18_podmonitor.yaml`; the EPP ServiceMonitor is 5 s too), `metrics_delay_s` 0 (raw series), HPA sync 15 s, `pollingInterval` 30 s |
| Seed | blis's default (no `--seed`); each load's seed is in [`index.json`](npd-fcon-step3/index.json) and the knees' `knee-*.json` |
| Loads | `gen_load.py --target blis`: knees from the estimates in the run reports; runs 2 to 10 from the knees, [`index.json`](npd-fcon-step3/index.json). Client timeout 311 s (60 s for the knees) |
| Lengths | T = 640 s (ΔR 2 × 180 + 128 + 30 + 120 = 638 s); phases 1,280 s; R = 30 + 0 + 128 = 158 s; Q = 300 + 300 + 120 = 720 s; G = min(316, 150) = 150 s; H = (6 − 1) × 180 + 158 + 120 = 1,178 s; D = 1,020 s, as step 5 used (`ΔR↓ × 300 + 300 + 120` gives 720 s for ΔR↓ = 1; the steps shed 2, 2 and 1 pods, which would give 1,020 s). The scale-up and scale-down policies take one pod per period, so T and D bound the slowest step |
| Where it ran | every blis run in a Kubernetes pod (48 GiB memory limit), one at a time, with `blis_run.py --max-rss 40 --reserve 4` (the pod's `/proc/meminfo` shows the node's memory, not its limit) |
| Memory | peak RSS 0.41 to 5.81 GiB (`memory` in each `blis-run.json`) against a 40 GiB budget; no run killed |
| Raw results | `benchmark/results/step3-npd-fcon-qwen3-14b-20261222/` (not committed); superseded attempts in `benchmark/results/old-law/` |

## Flow control in blis: what is modelled

blis-signal-lab's router is llm-d's EPP embedded in the event loop. It hosts
the `flowControl` feature gate and the plugins this config names
(`sim/llmd/support.go`): requests are enqueued in flow control, dispatched when
the saturation detector allows, and rejected after their TTL
(`gateway_expired`, `sim/llmd/gateway.go`). The knees show it: a held queue of
up to 43 requests at 1.875 req/s of 8192:256 on one pod, and `gateway_expired`
drops past the knee.

What blis does not record is the router's flow-control **metrics**: the signal
recorder's counters are `arrivals`, `dispatched`, `completions`, `rejections`,
the token counters and the pod gauges (`sim/signals_config.go`), and the kit
README lists "router-side flow-control queue metrics" as not supported. So
`llm_d_epp_flow_control_requests_total` (D2, counted at exit) and
`llm_d_epp_flow_control_queue_size` have no blis series, and the trigger's λ
term cannot be translated term by term. By conservation it is the arrival rate
at the router (D2 + growth of the queue = arrivals), which blis's `arrivals`
counter gives. The evaluation therefore runs the npd-fcon **plant** faithfully
(router queue, TTL shedding) with an **approximated** trigger: λ is read as
what the fixed query is designed to compute, not as Prometheus would compute
it from D2 and `delta(queue_size)` (window edges, the 1 m delta's
extrapolation, scrape timing).

## Translation of the trigger

| Part of the query | blis | Fidelity |
|---|---|---|
| `clamp_min(sum(rate(llm_d_epp_flow_control_requests_total[1m])) + sum(delta(llm_d_epp_flow_control_queue_size[1m])) / 60, 0)` | `max(d, 0)`, `d` = `arrivals`, `rate`, 60 s | approximated: blis records neither series; by conservation the sum is the arrival rate. Prometheus's `delta` extrapolates to the window edges and counts the queue over one EPP replica's scrapes; this reads the exact arrivals. Where they diverge: a load step (the `delta` term follows the queue's growth over 60 s) and a queue that drains (the clamp at 0) |
| `L_p = rate(vllm:prefix_cache_queries_total{pod=~...}) / (rate(vllm:request_success_total{pod=~...}) > 0) or vector(8192)`, `clamp_max(…, 32768)` | `min(s > 0 ? lp / s : 8192, 32768)`, `lp` = `completed_prompt_tokens`, `s` = `completions`, `rate`, 60 s | approximated: counted at completion (vLLM counts at admission). The pod regex selects the decode pods, which is every blis pod |
| `L_out = rate(vllm:generation_tokens_total{pod=~...}) / (…  > 0) or vector(128)`, `clamp_max(…, 32768)` | `min(s > 0 ? lout / s : 128, 32768)`, `lout` = `generated_tokens` | approximated: blis counts a request's tokens at completion, vLLM at each step |
| `and on() (max(up{job="<idLabel>-router-epp"}) == 1)` | dropped | always true in blis: blis models no EPP outage (only whole metrics outages, `metrics_outages`, which no run schedules). The guard's effect, the trigger failing while the EPP is down, is not exercised |
| `ignoreNullValues: "false"` | not represented | blis's queries never return null; with no outage scheduled, a query never fails |
| `fallback` `{3, 1, currentReplicas}` | `fallback` `{failure_threshold 3, replicas 1, behavior currentReplicas}` (mechanical) | exact, but not exercised: no run schedules a metrics outage |

The expression is the policy's `scaling_modifiers` formula over four helper
triggers, so the HPA reads the composite value with the trigger's target
(6,358 AverageValue) and activation (0). The translation gate (§3.5 step 5)
passed on run 1a: every helper left 0 while load was sent; `d` read 0.76, 1.07
and 1.24 req/s against set rates of 0.66 to 1.375 req/s (the 60 s window lags
each step), and the composite read 6,901 to 11,173 work tok/s. Repeatability
(§3.7): run 1a rerun with `blis_run.py --rerun` gave the same decision-log
sha256 (`22f3a4c0…`).

## Simulator gaps that apply

From 3-blis-evaluation.md §3.2:

- **The flow-control metrics** are not recorded (above): the λ term is the
  arrival rate.
- **The EPP `up` guard and the fallback** are not exercised (no outage).
- **A draining pod finishes all its work.** No request can fail at a
  scale-down: `requests_errored_at_end` is 0 by construction in runs 8 to 10.
- **Requests past the client timeout keep running** (inference-sim#2291).
  With flow control on, overload is shed in the router after 30 s, so few
  requests reach the 311 s client timeout here (0 in every active run).
- **Scrapes and syncs on the same instants**: the dead time after a load
  change is the shortest the phases allow.
- **A single pool has unlimited GPUs**; `maxReplicaCount` 6 is the only cap.
- **Rejections at 0 pods** do not apply (`minReplicaCount` 1).

## μ_SLO

Knee estimates (inputs to run 1): 8192:256 1.1 req/s, 2048:2048 1.1 req/s,
256:4096 0.8 req/s (from short probes), blend 0.827 req/s (from the three).
Each knee pins the pool at 1.

| Mix | μ_SLO (req/s) | Source |
|---|---|---|
| 8192:256 | 1.005 | [run 1a](npd-fcon-step3/knees/8192x256/report.md): A 1.000 at 0.88 req/s, 0.912 at 1.10 req/s; 0 shed |
| 2048:2048 | 0.897 | [run 1b](npd-fcon-step3/knees/2048x2048/report.md): A 0.992 at 0.88 req/s, 0.436 at 1.10 req/s; 10 and 104 shed in stages 3 and 4 |
| 256:4096 | 0.659 | [run 1c](npd-fcon-step3/knees/256x4096/report.md): A 1.000 at 0.64 req/s, 0.583 at 0.80 req/s; 38 and 96 shed in stages 3 and 4; an upper bound (300 s stages, requests up to 205 s at the TPOT limit) |
| blend | 0.849 | [run 1d](npd-fcon-step3/knees/blend/report.md): A 1.000 at 0.827 req/s, 0.436 at 1.034 req/s; 0 shed; **C = 6 × 0.849 = 5.094 req/s** |

**Threshold** (before run 2): ν at μ_SLO(8192:256) = `1.005 × (8192 + 3.3 ×
256) = 9,082` work tok/s, so `thresholdWork = 0.70 × 9,082 = 6,358`. Applied
with `so_to_policy.py --threshold epp-offered-work-rate=6358`; it stayed fixed.
The rendered default, 14,938, is the Qwen3-8B reference plant's.

**The 30 s TTL and the knees.** The knees were rerun under the fixed config's
30 s `defaultRequestTTL`. Under the earlier 60 s TTL they gave 1.005, 0.896,
0.659 and 0.849 req/s (superseded attempts); under 30 s, 1.005, 0.897, 0.659
and 0.849. The only `gateway_expired` drops are in stages past each crossing,
so the TTL does not move μ_SLO. The threshold and the loads are unchanged.

## Runs

GPU-seconds are requested replica-seconds × 1 GPU. Every run passed the gate
(run-set.md §4, §3.7): per-request records, replica and HPA series and the
trigger series present; placement ok; 0 `level=error`/`fatal` lines; fates
sum to `generated`; no context overflow; not killed. Each run's `gate.txt`
holds the checks.

| # | Run | Status | Outcome | A | Errors | GPU-s | Report |
|---|---|---|---|---|---|---|---|
| 1a–1d | knees | done | as expected; μ_SLO above | 0.845, 0.501, 0.680, 0.807 (whole runs) | 1b: 114 `gateway_expired`; 1c: 134 `gateway_expired`, all past the crossing | 1,200 each | [1a](npd-fcon-step3/knees/8192x256/report.md), [1b](npd-fcon-step3/knees/2048x2048/report.md), [1c](npd-fcon-step3/knees/256x4096/report.md), [1d](npd-fcon-step3/knees/blend/report.md) |
| 2 | SO-active staircase | done | as expected: Ready 1 → 6 with the stages, each stage at or one above its need; A 1.000 in every stage | 1.000 | 0 | 13,560 | [report](npd-fcon-step3/stair/report.md) |
| 3 | mix-shift | done | as expected: settled at 3, 3, 5 against headroom needs 3, 4, 5; A ≥ 0.952 once settled | 0.923 | 97 `gateway_expired` | 13,860 | [report](npd-fcon-step3/mixshift/report.md) |
| 4a | overload under the cap | done | as expected: 6 Ready 680 s after the step, A 1.000 after | 0.702 | 341 `gateway_expired` | 9,105 | [report](npd-fcon-step3/overload-under/report.md) |
| 4b | overload over the cap | done | as expected: trigger held (12.4 pods), replicas at the cap; flow control shed the excess | 0.124 | 3,867 `gateway_expired` | 9,105 | [report](npd-fcon-step3/overload-over/report.md) |
| 5 | agentic | done | as expected: A 1.000, 0 errors, no context overflow | 1.000 | 0 | 6,165 | [report](npd-fcon-step3/agentic/report.md) |
| 8 | bursty | done | as expected on its criteria (quiet phases A ≥ 0.962, 0 scale-down failures); spikes A 0.374, 0.383, 0.842 | 0.815 | 168 `gateway_expired` | 10,422 | [report](npd-fcon-step3/bursty/report.md) |
| 9 | short spikes | done | problem shown: A 0.497 in gap 1; ratcheted to the cap (6 against 2) for 625 s | 0.951 | 0 | 10,146 | [report](npd-fcon-step3/short-spikes/report.md) |
| 10 | scale-down | done | problem shown: no step ended at its need (6/4, 3/2, 2/1); A 1.000 after each step; opening hold from 1 pod at A 0.380 | 0.684 | 1,248 `gateway_expired` (all in the hold) | 18,421 | [report](npd-fcon-step3/scale-down/report.md) |
| 6 | static-replica baseline | done | cost reference: 5 pinned (run 3's peak), A 1.000 | 1.000 | 0 | 19,200 | [report](npd-fcon-step3/mixshift-static/report.md) |
| 7 | scale from zero | not run | `minReplicaCount` is 1 (run-set.md §2: only with `minReplicaCount: 0`) | | | | |

## Discarded and superseded attempts

| Attempt | Reason | Replaced by |
|---|---|---|
| Probe knee 8192:256 at 1.5 req/s, first try | blis refused the scenario: `deployment block_size is not stated, and qwen3-14b on compute capability 9.0 with KV dtype "auto" is not a combination the oracle resolves` (blis-vllm#68). An input error | the scenario with `block_size: 16` |
| Knees 1a–1d and runs 2–6, 8–10 on the earlier law (`clamp_min(deriv(queue_size), 0)` added to D2, unpinned vLLM selectors, no guard or fallback, `defaultRequestTTL` 60 s) | superseded by the trigger fixes; all passed the gate. Their λ was translated as `max(arrivals, dispatched + rejections)`. Kept in `benchmark/results/old-law/step3-npd-fcon-qwen3-14b-20261222/` | the runs above |

## Run 3 against run 6

The same schedule (`mixshift`, seed 103): autoscaled from 1 pod (run 3), and
pinned at run 3's peak of 5 (run 6).

| Phase | Mix | A, run 3 | A after settling, run 3 | A, run 6 | GPU-s, run 3 | GPU-s, run 6 | Run 3 / run 6 |
|---|---|---|---|---|---|---|---|
| 1 | 8192:256 | 0.872 | 1.000 (from 520 s) | 1.000 | 3,630 | 6,400 | 0.57 |
| 2 | 2048:2048 | 1.000 | 1.000 | 1.000 | 4,230 | 6,400 | 0.66 |
| 3 | 256:4096 | 0.898 | 0.952 (from 2,980 s) | 1.000 | 6,000 | 6,400 | 0.94 |
| all | | 0.923 | | 1.000 | 13,860 | 19,200 | 0.72 |

Run 3 used 28 % fewer GPU-seconds (13,860 against 19,200). It lost attainment
in the 520 s from 1 pod at the start and the 420 s after the shift to
256:4096 (97 requests shed); once settled, A was ≥ 0.952.

## Conclusions

2026-12-22 21:40 UTC, final: covering every run; run 7 not run
(`minReplicaCount` is 1).

**Verdict.** In blis, on Qwen3-14B with one H100 per replica, the fixed
npd-fcon law sizes the pool to the load and to the mix, with the trigger read
as the arrival rate at the router (the flow-control metrics are not
simulated). With the threshold recalibrated from this plant's knee (6,358 work
tok/s), the pool settles at `ceil(ν / 6,358)`, which is the knee need plus
the law's headroom.

- **Knee staircase (run 2).** Tracked: Ready 1–2, 2–3, 3–5, 5–6, 6 against a
  need of 1, 2, 4, 5, 6; A 1.000 throughout.
- **Mix-shift (run 3).** The law sees the mix at a constant request rate: the
  trigger moved 2.78 → 2.65 → 4.15 pods and the pool settled at 3, 3 and 5,
  the headroom needs 3, 4 (one under) and 5. The shift to 256:4096 cost 420 s
  at A 0.797 while two pods were added, one per 180 s.
- **Overload (runs 4a, 4b).** At 0.8 × C the pool reached the cap 680 s after
  the step and then held A 1.000. At 1.5 × C the trigger held at 12.4 pods
  and the pool at 6; flow control shed 3,867 requests after 30 s, and the
  rest missed TTFT. The cap is the limit, as designed.
- **Scale from zero (run 7).** Not applicable: `minReplicaCount` is 1.
- **Two properties cost attainment or GPU-seconds:**
  1. **A load step from a small pool costs minutes.** One pod per 180 s plus
     the 128 s cold start: 680 s from 2 to 6 pods in run 4a (phase A 0.627),
     865 s from 1 to 6 in run 10's hold (A 0.380), 420 s in run 3's last
     phase. Runs 8 and 9 show the same in spikes and in gap 1.
  2. **Capacity is released slowly.** One pod per 300 s after a 300 s
     window: no scale-down step reached its need (run 10), and 79 s spikes
     150 s apart ratchet the pool to the cap (run 9).

**Against step 1** ([`npd-fcon.md`](npd-fcon.md)):

- *P1, P2*: consistent. The λ term is the arrival rate and did not move with R
  (runs 2, 3). blis cannot test P2's transient (a drained backlog raising D2
  above λ), because it reads arrivals directly.
- *P3, the shipped threshold is the reference plant's*: shown. This plant's
  rule gives 6,358, 43 % of the rendered 14,938.
- *P5, the 30 s TTL under the 60 s client timeout*: consistent. Every shed
  request expired in the router (`gateway_expired`), with 0 client timeouts in
  the active runs.
- *P9, the fixed `clamp_min(D2 + delta(Q)/60, 0)`*, and *P7, P10*: not
  testable in blis (no flow-control series, no EPP outage, one pool); they
  remain for step 2 or step 5.

**For the protocol and the lab** (not about the configuration):

- blis-signal-lab runs flow control but does not export its metrics; a
  trigger on `llm_d_epp_flow_control_*` is approximated through arrivals. An
  upstream recorder counter for flow-control exits and a queue-size gauge
  would make it exact.
- blis's oracle needs `block_size` stated for qwen3-14b on H100 (blis-vllm#68).

## Log

- 2026-12-22: lab `25f2dfb` checked in the pod; Qwen/Qwen3-8B absent from the
  catalog; `npd-fcon-qwen3-14b.yaml` written; plant, router and translation
  written; knees and runs on the earlier law (superseded).
- 2026-12-22: trigger fixes applied to the scenario; re-rendered;
  `terms.json` and `policy.json` rewritten; router TTL set to 30 s; knees
  rerun (μ_SLO unchanged within 0.001 req/s); translation and repeatability
  gates passed on run 1a; threshold 6,358 applied.
- 2026-12-22: runs 2–5 and 8–10 run on the fixed law; run 6 pinned at run 3's
  peak of 5; reports and this summary written.

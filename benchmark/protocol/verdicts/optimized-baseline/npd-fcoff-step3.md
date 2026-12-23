# blis evaluation: optimized-baseline/npd-fcoff (Qwen3-14B variant)

Step 3 of the [evaluation protocol](../../README.md)
([`3-blis-evaluation.md`](../../3-blis-evaluation.md)), produced with the
`blis-evaluation` skill, for the flow-control-off work-rate law
`npd-fcoff.yaml` with the trigger fixes of 2026-12-22 (vLLM series pinned by
pod regex, `> 0` denominators with `or vector(DEF)`, the EPP `up` guard,
`ignoreNullValues: "false"`, a `currentReplicas` fallback). The step 1 verdict
is [`npd-fcoff.md`](npd-fcoff.md) and the step 5 GPU evaluation (Qwen3-8B)
is [`npd-fcoff-step5.md`](npd-fcoff-step5.md). It was run next to the
flow-control-on law on the same plant,
[`npd-fcon-step3.md`](npd-fcon-step3.md), which this summary compares it with.

**Model change.** The scenario serves `Qwen/Qwen3-8B`, which blis's catalog
(blis-substrate `v0.14.0`) does not hold. By decision of the evaluation's
owner, step 3 runs `npd-fcoff-qwen3-14b.yaml`, the same law serving
`Qwen/Qwen3-14B` (identity `qwen3-14b`). Every number here is for Qwen3-14B and
none carries over to step 5's Qwen3-8B plant.

Every number here is a simulator number, for the plant blis priced. None is a
GPU measurement, and none is given to step 5.

| | |
|---|---|
| Plant | blis-signal-lab `25f2dfb` (branch `signals-hpa`), the built binary in the evaluation pod; no patch |
| Catalog | blis-substrate `v0.14.0`: `Qwen/Qwen3-14B` → `qwen3-14b`; `Qwen/Qwen3-8B` → none |
| BLIS scenario | [`qwen3-14b-h100-bf16-vllm-tp1.yaml`](npd-fcoff-step3/qwen3-14b-h100-bf16-vllm-tp1.yaml): the npd-fcon evaluation's plant (H100, TP1, bf16, `max_num_seqs` 128, `gpu_memory_utilization` 0.90, `max_model_len` 32768, `block_size` 16 for blis-vllm#68), with its own router |
| Router | [`router/default-plugins.yaml`](npd-fcoff-step3/router/default-plugins.yaml): the chart's default plugins the scenario renders (`pluginsConfigFile: default-plugins.yaml`); no `flowControl`. Overload queues in vLLM |
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcoff-qwen3-14b.yaml` (differs from `npd-fcoff.yaml` in the model block, model PVC size and `workDir`), rendered with `llmdbenchmark standup --dry-run` against `ocp/vllm-npd.yaml`: [`scaledobjects-rendered.yaml`](npd-fcoff-step3/scaledobjects-rendered.yaml) |
| ScaledObject | [`scaledobjects.json`](npd-fcoff-step3/scaledobjects.json): `qwen-qwe-0ea5a190-wen3-14b-npd-fcoff` → `qwen-qwe-0ea5a190-wen3-14b-decode`, 1 to 6, the same behavior and fallback as npd-fcon. Policy [`policy.json`](npd-fcoff-step3/policy.json) (threshold 6,358) and [`policy-knees.json`](npd-fcoff-step3/policy-knees.json) (rendered 14,619), from [`terms.json`](npd-fcoff-step3/terms.json); `so_to_policy.py`'s note as for npd-fcon (helper triggers and the composite metric) |
| Model | `Qwen/Qwen3-14B` (step 3 substitute), 1 H100 per replica |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Mix set M | 8192:256, 2048:2048, 256:4096; blend B with equal weights |
| Threshold rule | `thresholdWork = 0.70 × ν_max`, from the 8192:256 knee (step 5's choice) |
| Cold start | 128 s, the step 5 GPU measurement of this overlay (Qwen3-8B) |
| Metrics pipeline | scrape 5 s (rendered PodMonitor), `metrics_delay_s` 0, HPA sync 15 s, `pollingInterval` 30 s |
| Seed | blis's default; each load's seed in [`index.json`](npd-fcoff-step3/index.json) and `knee-*.json` |
| Loads | `gen_load.py --target blis` from this law's own knees ([`index.json`](npd-fcoff-step3/index.json)); client timeout 311 s (60 s for the knees) |
| Lengths | as npd-fcon: T 640 s, phases 1,280 s, R 158 s, Q 720 s, G 150 s, H 1,178 s, D 1,020 s |
| Where it ran | in a Kubernetes pod (48 GiB limit), one run at a time, `blis_run.py --max-rss 40 --reserve 4` |
| Memory | peak RSS 0.45 to 8.06 GiB against a 40 GiB budget; no run killed |
| Raw results | `benchmark/results/step3-npd-fcoff-qwen3-14b-20261222/` (not committed); superseded attempts in `benchmark/results/old-law/` |

## Translation of the trigger

| Part of the query | blis | Fidelity |
|---|---|---|
| `sum(rate(llm_d_epp_request_total[1m])) + sum(rate(llm_d_epp_request_error_total{error_code="ServiceUnavailable"}[1m]))` (D1 + D15) | `d` = `arrivals`, `rate`, 60 s | exact (3-blis-evaluation.md §3.4: EPP requests plus the shed ones) |
| `L_p = rate(vllm:prefix_cache_queries_total{pod=~...}) / (rate(vllm:request_success_total{pod=~...}) > 0) or vector(8192)` | `s > 0 ? lp / s : 8192`, `lp` = `completed_prompt_tokens`, `s` = `completions`, 60 s | approximated: counted at completion, not at admission |
| `L_out = rate(vllm:generation_tokens_total{pod=~...}) / (… > 0) or vector(128)` | `s > 0 ? lout / s : 128`, `lout` = `generated_tokens` | approximated: blis counts tokens at completion |
| `and on() (max(up{job="<idLabel>-router-epp"}) == 1)` | dropped | always true: blis models no EPP outage; not exercised |
| `ignoreNullValues: "false"`, `fallback` `{3, 1, currentReplicas}` | not represented / mechanical | the fallback translates exactly but no run schedules an outage, so neither is exercised |

Formula: `d * ((s > 0 ? lp / s : 8192) + 3.3 * (s > 0 ? lout / s : 128))`,
target 6,358 AverageValue. The translation gate passed on run 1a (`d` 0.76,
1.07, 1.24 req/s; composite 6,901 to 11,173 work tok/s), and run 1a's rerun
gave the same decision-log sha256 (`f0467ff9…`).

## Simulator gaps that apply

- **Requests past the client timeout keep running** (inference-sim#2291).
  Without flow control the overload queues in vLLM; blis keeps serving the
  requests past 311 s that a cluster's client would cancel, so recovery after
  overload (runs 4a, 4b, 10) is slower than on a cluster. The timeouts are
  counted as the client would (`blis_run.py`), so A means what it means in
  step 5.
- **A draining pod finishes all its work**: no request can fail at a
  scale-down in runs 8 to 10 (step 5 saw 18, 11 and 25 cut streams there).
- **The `up` guard and the fallback** are not exercised.
- **Scrapes and syncs on the same instants; unlimited GPUs.**

## μ_SLO

Estimates: 8192:256 1.1, 2048:2048 1.1, 256:4096 0.8, blend 0.854 req/s.

| Mix | μ_SLO (req/s) | Source |
|---|---|---|
| 8192:256 | 1.005 | [run 1a](npd-fcoff-step3/knees/8192x256/report.md): A 1.000 at 0.88, 0.912 at 1.10 req/s |
| 2048:2048 | 0.917 | [run 1b](npd-fcoff-step3/knees/2048x2048/report.md): A 1.000 at 0.88, 0.700 at 1.10 req/s |
| 256:4096 | 0.700 | [run 1c](npd-fcoff-step3/knees/256x4096/report.md): A 1.000 at 0.64, 0.867 at 0.80 req/s; an upper bound (300 s stages) |
| blend | 0.889 | [run 1d](npd-fcoff-step3/knees/blend/report.md): A 1.000 at 0.854, 0.639 at 1.067 req/s; **C = 6 × 0.889 = 5.334 req/s** |

**Threshold:** `0.70 × 1.005 × (8192 + 3.3 × 256) = 6,358` work tok/s, the
same as npd-fcon's (both 8192:256 knees cross at 1.005 req/s: the mix is
TPOT-bound before the router's queue fills). It is 43 % of the rendered
14,619 (the Qwen3-8B reference plant's), and 57 % of step 5's 11,086
(Qwen3-8B on GPUs).

## Runs

Every run passed the gate (run-set.md §4, §3.7; each run's `gate.txt`).

| # | Run | Status | Outcome | A | Errors | GPU-s | Report |
|---|---|---|---|---|---|---|---|
| 1a–1d | knees | done | as expected; μ_SLO above | 0.848, 0.575, 0.624, 0.877 (whole runs) | 1b: 216 timeout; 1c: 35 timeout | 1,200 each | [1a](npd-fcoff-step3/knees/8192x256/report.md), [1b](npd-fcoff-step3/knees/2048x2048/report.md), [1c](npd-fcoff-step3/knees/256x4096/report.md), [1d](npd-fcoff-step3/knees/blend/report.md) |
| 2 | SO-active staircase | done | as expected: Ready 1 → 6 with the stages; A 1.000 | 1.000 | 0 | 13,620 | [report](npd-fcoff-step3/stair/report.md) |
| 3 | mix-shift | done | problem shown (one pod): phase 1 held 4 against a headroom need of 3 for 760 s; phase 3 reached 6 against 5; A 1.000 once settled | 0.956 | 0 | 16,560 | [report](npd-fcoff-step3/mixshift/report.md) |
| 4a | overload under the cap | done | as expected: 6 Ready 680 s after the step, A 0.969 after | 0.628 | 104 timeout | 9,105 | [report](npd-fcoff-step3/overload-under/report.md) |
| 4b | overload over the cap | done | as expected: trigger held (13.1 pods), replicas at the cap | 0.140 | 8,221 timeout | 9,105 | [report](npd-fcoff-step3/overload-over/report.md) |
| 5 | agentic | done | as expected: A 1.000, 0 errors, no context overflow | 1.000 | 0 | 6,165 | [report](npd-fcoff-step3/agentic/report.md) |
| 8 | bursty | done | as expected: quiet phases A 1.000, spikes ≥ 0.970 | 0.996 | 0 | 11,202 | [report](npd-fcoff-step3/bursty/report.md) |
| 9 | short spikes | done | problem shown: A 0.685 in gap 1; ratcheted to the cap for 655 s | 0.980 | 0 | 10,191 | [report](npd-fcoff-step3/short-spikes/report.md) |
| 10 | scale-down | done | problem shown: no step ended at its need (6/4, 4/2, 2/1); A 0.781 in the first step after the hold's backlog | 0.461 | 2,204 timeout | 18,616 | [report](npd-fcoff-step3/scale-down/report.md) |
| 6 | static-replica baseline | done | cost reference: 6 pinned (run 3's peak), A 1.000 | 1.000 | 0 | 23,040 | [report](npd-fcoff-step3/mixshift-static/report.md) |
| 7 | scale from zero | not run | `minReplicaCount` is 1 | | | | |

## Discarded and superseded attempts

| Attempt | Reason | Replaced by |
|---|---|---|
| Knees 1a–1d and runs 2–6, 8–10 on the law before the fixes (no pod regex, `clamp_min(…, 0.001)` denominators, no guard or fallback) | superseded by the trigger fixes; all passed the gate. In blis the only fix that changes this law's trigger is the denominator: with no completion in the 60 s window the mean lengths now fall back to 8192 and 128 instead of dividing by 0.001. Runs 1a and 2 gave byte-identical decision logs before and after (`f0467ff9…`, `87716ee9…`); runs 3 and 10 did not, as their windows with no completions read differently. Kept in `benchmark/results/old-law/step3-npd-fcoff-qwen3-14b-20261222/` | the runs above |

## Run 3 against run 6

The same schedule (`mixshift`, seed 103): autoscaled (run 3) and pinned at its
peak of 6 (run 6).

| Phase | Mix | A, run 3 | A after settling, run 3 | A, run 6 | GPU-s, run 3 | GPU-s, run 6 | Run 3 / run 6 |
|---|---|---|---|---|---|---|---|
| 1 | 8192:256 | 0.869 | 1.000 (from 520 s) | 1.000 | 4,520 | 7,680 | 0.59 |
| 2 | 2048:2048 | 1.000 | 1.000 | 1.000 | 5,120 | 7,680 | 0.67 |
| 3 | 256:4096 | 1.000 | 1.000 | 1.000 | 6,920 | 7,680 | 0.90 |
| all | | 0.956 | | 1.000 | 16,560 | 23,040 | 0.72 |

Run 3 used 28 % fewer GPU-seconds (16,560 against 23,040); its only loss was
the first 520 s from one pod.

## The two laws compared (fixed triggers, same plant)

Both laws compute `ν = λ × (L_p + 3.3 L_out)` with the same threshold, so in
blis they differ in what λ reads and in the router: npd-fcoff reads D1 + D15
(exact) and queues overload in vLLM; npd-fcon reads the arrival sum at flow
control (approximated as arrivals) and sheds overload after 30 s. Their
triggers read the same while the router does not hold requests (run 2's
composite second-half means: 1.33 to 7.70 pods for npd-fcon, 1.40 to 8.05 for
npd-fcoff, with npd-fcoff's loads 4.7 % higher because its μ_SLO(B) is).
n = 1 each; C differs (5.094 against 5.334 req/s), so each law's loads are its
own.

| Run | npd-fcon A | npd-fcoff A | npd-fcon GPU-s | npd-fcoff GPU-s | What differs |
|---|---|---|---|---|---|
| 2 staircase | 1.000 | 1.000 | 13,560 | 13,620 | nothing measurable |
| 3 mix-shift | 0.923 | 0.956 | 13,860 | 16,560 | npd-fcoff held 4 from 520 s in phase 1 (its trigger peaked at 3.61 pods; npd-fcon's at 3.34), so it entered 256:4096 with 4 pods and lost nothing; npd-fcon entered with 3 and lost 420 s (A 0.797, 97 shed). npd-fcoff paid 2,700 more GPU-s |
| 4a overload < cap | 0.702 | 0.628 | 9,105 | 9,105 | same scale events; during the 680 s ramp flow control shed 341 requests and kept the rest's TTFT bounded (phase 2 A 0.627 against 0.535); after 6 Ready, A 1.000 against 0.969 (vLLM's backlog drained by 2,040 s) |
| 4b overload > cap | 0.124 | 0.140 | 9,105 | 9,105 | both triggers held and both pools at the cap. FC-on: 3,867 shed after 30 s, p90 TTFT 39.9 s; FC-off: 8,221 timeouts, p90 TTFT 213.7 s |
| 5 agentic | 1.000 | 1.000 | 6,165 | 6,165 | none |
| 8 bursty | 0.815 | 0.996 | 10,422 | 11,202 | npd-fcon's pool fell to 2 before spike 2 (window max 1.997 pods); npd-fcoff's stayed at 3 (2.09 pods) and served every spike at A ≥ 0.970. A threshold-boundary difference: both laws' quiet-phase trigger sits at about 1.6 to 2.1 pods |
| 9 short spikes | 0.951 | 0.980 | 10,146 | 10,191 | both ratchet to the cap; gap 1 A 0.497 against 0.685 |
| 10 scale-down | 0.684 | 0.461 | 18,421 | 18,616 | both ramp 1 → 6 by 865 s. FC-on recovered at 6 pods (A 1.000 from 865 s, 1,248 shed before); FC-off's vLLM backlog held A at 0.010 to 1,320 s and 0.781 in the next step (blis serving requests past their timeout, §3.2, lengthens this) |
| 6 static | 1.000 (5 pods) | 1.000 (6 pods) | 19,200 | 23,040 | run 3's peak |

**Reading.** On this plant both laws track the staircase and the mix and
hold the cap under overload. The differences come from where overload sits:
with flow control on, a backlog is shed after 30 s and the pool recovers as
soon as it has the replicas (runs 4a, 10). With it off, the backlog stays in
vLLM and costs minutes more (in blis, more than on a cluster, because blis
serves timed-out requests). The bursty and mix-shift differences come from
the trigger sitting near a 2 ↔ 3 or 3 ↔ 4 boundary at the 0.2 × C and mix-1
loads. Whether npd-fcon's approximated λ matters cannot be read from these runs:
in blis it is the arrival rate by construction, the same quantity as
npd-fcoff's `D1 + D15`. On a cluster it is computed from D2 and the queue's
`delta`, which step 5 must check.

## Conclusions

2026-12-22 21:40 UTC, final: covering every run; run 7 not run
(`minReplicaCount` is 1).

**Verdict.** In blis, on Qwen3-14B with one H100 per replica, the fixed
npd-fcoff law sizes the pool to the load and the mix with an exact λ and the
plant's own threshold (6,358 work tok/s). Once settled it held A ≥ 0.969 in
every phase under the cap. The cap holds under overload. It shares
npd-fcon's two costs:

1. **A load step from a small pool costs minutes** (one pod per 180 s plus
   the 128 s cold start): 680 s to the cap in run 4a, and in run 10 a backlog
   that kept A under X for 455 s after 6 pods were Ready.
2. **Capacity is released slowly** (one pod per 300 s after 300 s): no
   step of run 10 reached its need, and short spikes ratchet to the cap
   (run 9).

**Against step 1** ([`npd-fcoff.md`](npd-fcoff.md)):

- *P2, not coupled to actuation*: shown; the trigger reads `D1 + D15` and
  the mean lengths, neither of which moved with R (runs 2, 3).
- *P3, the shipped threshold is the reference plant's*: shown. On this plant
  the rule gives 6,358 against the rendered 14,619; with 14,619 the pool would
  run each pod at 2.3 × the work rate the rule allows.
- *P3, one target for every mix (`V ≈ 1` if 3.3 is right)*: at each mix's
  knee, ν per pod is `1.005 × 9,037 = 9,082` (8192:256), `0.917 × 8,806 =
  8,075` (2048:2048) and `0.700 × 13,773 = 9,641` (256:4096) work tok/s, V =
  9,641 / 8,075 = 1.19 on this plant. The work rate is close to mix-invariant. Run 3's
  settled counts are within one pod of the headroom need in each phase.

**Against step 5** ([`npd-fcoff-step5.md`](npd-fcoff-step5.md); a different
model, so only shapes compare): step 5 also saw the mix-shift overshoot by one
pod (phase 3), the short-spike ratchet to the cap, and no scale-down step at
its need. Its failures at scale-downs (cut streams), Envoy throttling and EPP
OOM are outside blis's model.

## Log

- 2026-12-22: lab `25f2dfb` checked in the pod; Qwen/Qwen3-8B absent;
  `npd-fcoff-qwen3-14b.yaml` written; knees and runs on the earlier law
  (superseded).
- 2026-12-22: trigger fixes applied; re-rendered; `terms.json` and
  `policy.json` rewritten; knees rerun (μ_SLO unchanged); gates passed on run
  1a; threshold 6,358 applied; runs 2–5, 8–10 and 6 run; reports and this
  summary written.

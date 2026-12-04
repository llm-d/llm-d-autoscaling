# Static signal analysis: coord-disaggregation/uncached-concurrency

Step 1 of the [evaluation protocol](../../README.md). Properties P1 to P11 are
defined in [step 1](../../1-static-signal-analysis.md) §1.2. The scenario is
uncached-concurrency's signals
([`staging/pd-disaggregation/uncached-concurrency.yaml`](../../../config/scenarios/staging/pd-disaggregation/uncached-concurrency.yaml),
step 1 [`uncached-concurrency.md`](../pd-disaggregation/uncached-concurrency.md))
on the coord-disaggregation guide's DisaggregatedSet, deployed as coordinator-kv
is ([`coordinator-kv.md`](coordinator-kv.md)). Where a trigger reads the same
quantity as on the pd-disaggregation stack, this verdict cites that analysis and
records only what the Coordinator stack changes.

Source references:

- **C** = `llm-d/llm-d-router@b9393d1a` (`v1.0.0`): the Coordinator release the
  guide deploys, and the EPP request counter.
- **E** = `llm-d/llm-d-router@b9393d1a` (`v1.0.0`), prefix metrics
  (`pkg/epp/framework/plugins/requestcontrol/dataproducer/prefixmetrics/metrics.go`).
  The guide's EPP image floats on `main` (see coordinator-kv's deployed versions);
  the series read here have the same names and labels on `main` (checked
  2026-12-03).
- **V** = `vllm-project/vllm` tag `v0.31.0`, the guide's model-server image.
- **W** = `kubernetes-sigs/lws@588881ca` (`v1.0.0`).
- **sim** = blis numbers from [`coord-signal-comparison-step3.md`](coord-signal-comparison-step3.md)
  (llm-d/llm-d-autoscaling#1656), not GPU measurements.
- **GPU** = coordinator-kv's step 5 on this guide's stack
  ([`coordinator-kv-step5.md`](coordinator-kv-step5.md)): Qwen3-VL-32B-Instruct,
  TP2 per role, H100.

| | |
|---|---|
| Scenario | `benchmark/config/scenarios/staging/coord-disaggregation/uncached-concurrency.yaml`, two ScaledObjects, `coord-pd-prefill` and `coord-pd-decode` (control: `baseline.yaml`) |
| Rendered with | `llmdbenchmark standup --dry-run -t kustomize` (llm-d-benchmark `main`) against an llm-d checkout with llm-d/llm-d#3111; every rendered file except `27_keda-scaledobjects.yaml` and the KEDA block of `config.yaml` is byte-identical to coordinator-kv's render, apart from decode starting at 2 replicas |
| Date | 2026-12-03 |
| Verdict | **Accepted with conditions** |

**Accepted with conditions.** Both pools keep uncached-concurrency's drivers:
offered uncached prompt tokens on prefill, and decode concurrency backed by
offered output demand, with the KV and ITL guards. On the Coordinator stack
five things change, each from evidence below: the selectors (P10, P11), the
decode constants at 0.7 × the knee instead of 1.3 × (P3), `lam` corrected for
the Coordinator's double scheduling of prefill-routed requests (P9), no `comp`
floor in the prefill formula (P9), and coordinator-kv's behavior blocks with a
decode floor of 2. Conditions:

- Two constants are not measured on the GPU: decode's concurrency per pod (72,
  from blis) and the prefill divisor's link to the blend knee (5549, from the
  8192:256 knee). Step 5 measures both.
- Decode's formula does not see the prompt tokens decode computes itself under
  conditional decode (74 % of the prompt work in coordinator-kv's GPU agentic
  run), nor requests still queued on prefill. Neither cost attainment in the
  runs so far.
- The combination as written (no `comp` floor, decode floor 2, GPU constants)
  has not run; blis ran its parts separately.

**Predicted:** below the knee decode sizes on offered demand at 0.7 × the
knee, so it holds about one pod above `ceil(q / μ_SLO)` at 0.6 to 0.7 × C, as
coordinator-kv does by its own rule; the decode floor of 2 removes the openings
on one pod; prefill tracks the uncached prompt tokens sent to it and no longer
scales up on a drained backlog.

## What differs from pd-disaggregation/uncached-concurrency

| Item | pd-disaggregation | Here | Evidence |
|---|---|---|---|
| Scale targets | Deployments `<idLabel>-prefill` / `-decode` (modelservice) | `DisaggregatedSetRoleScaler` `pd-disagg-coord-prefill` / `-decode` | the guide ships only a DisaggregatedSet (coordinator-kv, scale targets) |
| vLLM selectors | `role=` label and `<idLabel>-<role>-.*` | pod names `pd-disagg-coord-<slice>-<rev8>-<role>-(<group>[-<worker>] or <hash>-<5>)`, `max by (pod, engine)` | the guide's PodMonitors stamp no `role` label; the Deployment-form suffix matched 0 pods in coordinator-kv's first decode regex (GPU, amended) |
| EPP selectors | `job="<idLabel>-router-epp"`, `approx-prefix-cache-producer` | `job="coord-disaggregation-epp"`, `plugin_name="decode-prefix-producer"` | coordinator-kv P10, P11: both producers record on every call, so one is pinned |
| Prefill formula | `max(done > 0 ? offered × comp / done : offered, comp) / 37540` | `(done > 0 ? offered × comp / done : offered) / 5549` | below, trigger `comp` and the driver term |
| Decode constants | `conc / 510`, `/ (8.4 × 2133)`: 1.3 × the knee | `conc / 72`, `/ (0.882 × 2133)`: 0.7 × the knee | below, P3; sim: at 1.3 × the arm under-provisions, at 0.7 × it holds mean A 0.807 against coordinator-kv's 0.784 |
| `lam` | `llm_d_epp_request_total` (+ 503 errors) | the same minus the EPP's prefill-role scheduling calls | below, trigger `lam` |
| Behavior | prefill up after 900 s, down after 3,600 s; decode up 4 pods / 15 s, down 1 pod / 120 s after 300 s | coordinator-kv's: prefill 1 pod / 180 s up; decode 4 pods / 60 s up; both 1 pod / 300 s down after 300 s | sim (arm U' against U as shipped); step 6 of uncached-concurrency ([`uncached-concurrency-step6.md`](https://github.com/lionelvillard/llm-d-autoscaling/blob/f110460b82efb3fe7c2de1feeaf51013d9035f1c/benchmark/protocol/verdicts/pd-disaggregation/uncached-concurrency-step6.md#summary-and-next-steps), next steps 1 and 3) |
| Floors | prefill 2, decode 2 | prefill 1, decode 2 | below, Combination |

## ScaledObject `coord-pd-prefill`

`max(1, ceil(formula))` replicas, `AverageValue`, target 1 (P4 pass: a replica
count from `scalingModifiers`).

### Triggers `offered`, `comp`, `done`

As on the pd-disaggregation stack (that verdict's P1 to P9), with two changes.

- **P9, `offered` counts engine tokens here.** On the pd-disaggregation stack the
  EPP's prompt count is a 4-bytes-per-token estimate, 1.55 to 1.64 × the engine's
  (its PF3). Under the Coordinator the EPP reads the token IDs the Coordinator's
  `render` step produced: the prefill trigger read 0.95 to 1.03 × the offered
  prompt tokens per stage on the GPU (coordinator-kv step 5, run 1e, once its 2 m
  window filled). No correction factor is needed.
- **P10, P11.** One producer (`plugin_name="decode-prefix-producer"`), one EPP job
  (`coord-disaggregation-epp`), and the pod regex of coordinator-kv for `comp` and
  `done`; `max by (pod, engine)` drops a second scrape of an engine.
- **P2 / P5 for `comp`, the reason it leaves the formula.** `comp` is served-side:
  it is what the prefill pods computed. Under the Coordinator, prefill can be
  blocked by decode: a prefill pod holds a request's KV until decode pulls it (as
  NIXL does; blis models the hold). In sim's scale-down run a saturated decode
  stopped pulling, the prefill pods sat at KV 0.98 with nothing running and 250 to
  380 requests waiting, computing 0.3k to 7k tok/s while 7k to 14k were sent; when
  decode caught up they drained the queue at 18k to 32k tok/s, and
  `max(…, comp)` read the drain as demand, adding a third prefill pod after the
  load had dropped (sim). A served-side floor reads low while its pool is blocked
  and high while it catches up, so it is not a demand signal here. `comp / done`
  stays in the formula as the uncached share: both counters move together in a
  stall and a drain, so the ratio is unaffected.

### The driver term, `(done > 0 ? offered × comp / done : offered) / 5549`

- **P1, P2, P5.** Offered uncached work, counted at scheduling, so it keeps rising
  when prefill saturates (integrating, P5 pass) and does not change with the
  replica count (P2 pass).
- **P3.** Under the prefix decider at 8,192 uncached tokens only long prompts
  reach prefill, so one pod's prefill knee is the same work on every mix that
  sends it prefill load: 7,927 uncached tok/s on the GPU at the 8192:256 knee
  (coordinator-kv step 5 run 1e), and 5549 = 0.7 × that, coordinator-kv's own
  threshold. The rule in uncached-concurrency.md (0.7 × the formula's reading at
  the blend knee) gives the same quantity here; the GPU blend prefill knee (run
  1f, 2.551 req/s) is a lower bound limited by decode, so it is not used.
  CALIBRATE on the step 5 plant.
- **P8.** `offered` uses a 1 m window, as uncached-concurrency does: at 0.7 × the
  divisor on one pod (about 0.47 long prompts per second) the Poisson estimate is
  about 19 % per 1 m window, above the HPA's 10 % tolerance; coordinator-kv's 2 m
  window gives about 13 %. The 180 s scale-up period and 300 s scale-down window absorb
  it; no scale event on noise is expected, but this is unverified on the GPU.

## ScaledObject `coord-pd-decode`

`max(conc / 72, (ok > 0 ? lam × gen / ok : lam × 2133) / (0.882 × 2133), pods × kv / 0.8, pods × itl / 0.05)`,
`AverageValue`, target 1 (P4 pass).

### Trigger `conc`

As on the pd-disaggregation stack (P1 to P8), except:

- **P3, the constant.** 72 = 0.7 × 103.5, the running + waiting one decode pod
  holds at the blend knee in blis (sim). uncached-concurrency's 1.3 × puts the
  target past the knee (its P3); at 0.7 × the target is the same busyness
  coordinator-kv's KV threshold sets. coordinator-kv's GPU step 5 did not export
  decode running, so the GPU value is CALIBRATE.
- **P9, what it does not count.** Decode's own queue counts a request once it
  reaches the decode pods. Under the Coordinator a request still on prefill is
  assigned to no decode pod at all (the decode leg is scheduled after prefill), so
  `conc` misses it: sim's scale-down run had 650 to 740 requests waiting on prefill
  against 130 to 490 on decode. Adding prefill's running and waiting requests to
  `conc` changed no replica decision in seven blis runs (decode was already at its
  cap whenever that queue was large), so it is not added.

### Trigger `lam`

- **P9, the Coordinator counts prefill-routed requests twice.** The EPP increments
  `llm_d_epp_request_total` once per routed scheduling call (C
  `pkg/epp/handlers/server.go:651`, after scheduling). Under the Coordinator a
  request served by decode alone is one call (its conditional-decode probe); a
  request routed to prefill is a prefill call and a decode-leg call (its probe
  ends in `412` before the counter). So the counter reads (1 + prefill share) ×
  the client rate: 1.28 to 1.38 × on the GPU (coordinator-kv step 5 run 10,
  settled windows), with the share set by the mix. With 0.7 × constants that is
  extra, mix-dependent headroom on top of the 70 % rule (sim arm U' 0.7 ×,
  Coordinator count: mean A 0.856 for 1.5 % more GPU-seconds than coordinator-kv,
  and the most over-provisioned in principle).
- **The correction.** The prefix producer records one histogram observation per
  scheduling call, labelled by role (E `prefixmetrics/metrics.go:78-88`, `llm_d_epp_prefix_prompt_tokens` with `endpoint_role`), so
  `rate(llm_d_epp_prefix_prompt_tokens_count{endpoint_role="prefill",plugin_name="decode-prefix-producer"})`
  is the rate of prefill calls. The query subtracts it. On the GPU run 10 export,
  EPP calls minus prefill completions (the stand-in for prefill calls, which run
  10 did not export) was 0.98 to 1.04 × the client rate over four steps.
  Needs measurement: the prefill-call count on the step 5 plant.
- **Alternatives rejected.** The Coordinator's own `llm_d_coordinator_request_total`
  counts each client request once (C `pkg/coordinator/metrics/llm_d_coordinator_metrics.go:30-37`),
  but it is incremented in a deferred call when the request finishes (C
  `pkg/coordinator/server/handlers.go:76-84`): a completion counter, which lags by
  the request's duration and caps at throughput under overload (P2, P5 fail as an
  offered-load term). The EPP request counter has no label separating probe,
  prefill and decode-leg calls (C `pkg/epp/metrics/llm_d_router_metrics.go:41-47`: model, fairness and priority labels only).
  vLLM decode completions (`ok`) are served-side, the same objection.
- **P5.** Both terms of the corrected `lam` are counted at scheduling, so it keeps
  rising when the pools saturate (flow control off), as on the pd stack.

### Triggers `gen`, `ok`, `pods`, `kv`, `itl`

As on the pd-disaggregation stack, with the coord selectors and `max by (pod,
engine)`. Two notes for this stack:

- **The offered-demand term at 0.7 ×.** `lam × gen / ok` over `0.882 × 2133`
  asks for `ceil(q / (0.7 × μ_SLO(B)))` pods on the blend, the same sizing as
  coordinator-kv's KV term below 0.7 × C (coordinator-kv step 5: the KV term read
  q / (0.7 × μ_SLO(B)) within a few % at 0.1 to 0.6 × C). 0.882 = 0.7 × 1.260
  req/s, the GPU decode blend knee (run 1d).
- **The ITL guard holds pods after a spike.** `pods × itl / 0.05` keeps the current
  size while ITL p90 stays near half its SLO: in sim's bursty run it held 3 to 4
  decode pods through a quiet phase (largest term, 1.9 to 2.5) and served the next
  spike (A 1.00 against coordinator-kv's 0.34). It is self-referential (`pods ×`),
  so it holds capacity after load leaves; it is kept as uncached-concurrency has
  it.

### What neither decode formula sees (coord-specific)

Under conditional decode, requests whose uncached part is under 8,192 tokens are
prefilled on the decode pod. coordinator-kv's GPU agentic run: decode computed
74 % of the prompt tokens (2.47M against 0.863M on prefill). `conc` counts those
requests but not their prefill cost; `gen / ok` and `kv` do not weigh it. It cost
no attainment at that load (A 0.993); whether it does at a heavier agentic load
is open for both configurations.

## Combination

- **Floors.** Decode 2: every loss below the objective before overload in
  coordinator-kv's GPU step 5 was a phase, step or spike opening on the pods
  already running, and in sim the 2 + 2 floor of uncached-concurrency as shipped
  served the mix-shift's second phase (A 1.00 against 0.70 to 0.71 at a floor of
  1). Prefill 1: short prompts never reach prefill, so at light and decode-heavy
  load one prefill pod idles; uncached-concurrency's step 6 (next step 5) lowers
  its prefill floor to 1 for its cost, and in sim the 2 + 2 floor doubled the
  agentic run's GPU-seconds. A prefill floor of 2 would lift coordinator-kv's GPU
  mix-shift at most to A 0.930 (if a second prefill pod served every miss of the
  prefill-bound phase 1) for about 9 % more GPU-seconds; that is left to the
  step 5 result.
- **Scale-up.** Decode up to 4 pods per 60 s; prefill one pod per 180 s. A step
  from one decode pod reaches 4 pods at about 90 s in sim because the decode terms
  grow with the backlog (coordinator-kv's waiting alarm, 42 waiting / 5, reached 4
  at 60 s); the floor of 2 starts that ramp one pod higher.
- **Scale-down.** One pod per 300 s after 300 s on both pools; the decode drain
  (vLLM `--shutdown-timeout` against the longest request) is a guide setting, not
  the ScaledObject's (coordinator-kv step 5: 4 streams cut at decode scale-downs).
- **Fallback.** `currentReplicasIfHigher` at the floors: an EPP or Prometheus
  outage holds the current size.

## Simulator evidence (`sim`)

From [`coord-signal-comparison-step3.md`](coord-signal-comparison-step3.md)
(blis-signal-lab `signals-hpa` `febc025f` with the counters of blis-signal-lab#9,
reproducible from `ce063ffc`; no Coordinator in blis; n = 1 per arm):

| Arm | mean A over 7 runs | GPU-seconds vs coordinator-kv | mean η_capped (6 runs) |
|---|---|---|---|
| coordinator-kv | 0.784 | – | 0.536 |
| uncached-concurrency signals, 1.3 × (its rule) | 0.749 | −4.2 % | 0.556 |
| same signals, 0.7 ×, arrivals lam | 0.807 | −0.3 % | 0.559 |
| same signals, 0.7 ×, Coordinator count | 0.856 | +1.5 % | 0.595 |
| uncached-concurrency as shipped (1.3 ×, its behavior, 2 + 2) | 0.815 | +11.3 % | 0.536 |

This scenario is closest to the 0.7 × arm with the arrivals lam (its corrected
`lam` reads the client rate), plus a decode floor of 2, minus the `comp` floor.
That combination is run below (step 3).

## Step 3: this scenario in blis

The scenario's rules on the same blis plant as the comparison, rebuilt at
blis-signal-lab `signals-hpa` `ce063ffc` (blis-signal-lab#9: the counters) plus
a generator fix (blis-signal-lab#10) that changes none of these loads (no load
here has a windowed client with a prefix group); it reproduces the comparison's
runs byte for byte (both HPA decision logs of the 0.7 × arm's staircase are
identical). blis-signal-lab is not public. Constants calibrated on that plant by the scenario's rules:
decode concurrency 72 (0.7 × 103.5 at the blend knee), completions
0.813 (0.7 × μ_SLO(B) 1.162), prefill divisor 7,690 (0.7 × the 8192:256 knee,
1.341 × 8,192 uncached tok/s); `lam` as arrivals, which is what the corrected
query reads; decode floor 2, prefill 1; coordinator-kv's behavior blocks;
370 s cold start; the comparison's loads and knees
([`uncached-concurrency-step3/`](uncached-concurrency-step3/): policy, loads,
per-run stage tables, HPA series and η).

| Run | coordinator-kv | 0.7 × arm (no floor change, `comp` floor) | this scenario |
|---|---|---|---|
| staircase | 0.999 / 31,440 / 0.790 | 0.991 / 31,440 / 0.790 | 1.000 / 33,240 / 0.747 |
| mix-shift | 0.900 / 34,140 / 0.689 | 0.897 / 32,760 / 0.716 | 0.996 / 32,760 / 0.758 |
| overload under the cap | 0.508 / 27,900 / 0.424 | 0.593 / 26,220 / 0.526 | 0.603 / 24,660 / 0.568 |
| agentic | 0.998 / 16,560 / – | 0.998 / 16,560 / – | 0.998 / 24,840 / – |
| bursty | 0.725 / 38,940 / 0.407 | 0.872 / 39,240 / 0.484 | 0.874 / 39,780 / 0.479 |
| short spikes | 0.837 / 31,032 / 0.463 | 0.832 / 30,432 / 0.469 | 0.936 / 31,092 / 0.517 |
| scale-down | 0.521 / 38,380 / 0.442 | 0.467 / 41,140 / 0.370 | 0.505 / 40,050 / 0.410 |
| mean | 0.784 / 218,392 / 0.536 | 0.807 / −0.3 % / 0.559 | **0.845 / +3.7 % / 0.580** |

Each cell: A over the run / GPU-seconds over the load window (both pools) /
η_capped (step 6; agentic is closed loop and not scored). Every run completed
all its requests.

Against coordinator-kv by the #1653 rule: better on mix-shift (+0.096 for 4.0 %
fewer GPU-seconds), overload under the cap (+0.095 for 11.6 % fewer), bursty
(+0.149 for 2.2 % more) and short spikes (+0.099 for 0.2 % more); equivalent on
the staircase (+0.001 for 5.7 % more) and scale-down (−0.016 for 4.4 % more);
coordinator-kv better on agentic (the same A for a third fewer GPU-seconds: the
decode floor of 2 on a light load).

The predictions above, in blis:

1. **Prefill does not scale on a drained backlog: holds.** Prefill stays at 2
   pods through the scale-down's 0.6 × C step (the arm with the `comp` floor added
   a third at 1,590 s).
2. **Decode floor removes the second-phase opening: holds.** Mix-shift phase 2
   holds A 1.00 (0.70 at a floor of 1).
3. **Decode sizing at moderate load: holds.** In the last 300 s of the
   scale-down's 0.6 × C step the HPA asks for 4 decode pods at 18 of 20 syncs and
   3 at 2, `ceil(2.79 / (0.7 × 1.162)) = 4` against `ceil(q / μ_SLO) = 3`.
4. **`lam` reads the client rate:** not testable in blis (no Coordinator; the
   translation reads arrivals); step 5.
5. **Overall: holds.** Mean A 0.845 against coordinator-kv's 0.784 for 3.7 % more
   GPU-seconds (the bound is 10 %).

Limits: as the comparison's (simulator only, n = 1, no Coordinator), and the
constants are this plant's, not the GPU's (the scenario's 0.882, 72 and 5549 are
GPU or placeholder values; needs measurement 1 and 2).

## Predictions for step 3 and step 5 (falsifiable)

1. **Prefill does not scale on a drained backlog.** In the scale-down run, prefill
   stays at 2 pods through the 0.6 × C step (sim with the `comp` floor: a third pod
   at 1,590 s). Fails if prefill adds a pod after the load drops.
2. **Decode floor removes the second-phase opening.** Mix-shift phase 2 holds A ≥
   0.95 (sim at a floor of 1: 0.70). Fails below 0.95.
3. **Decode sizing at moderate load.** At 0.6 × C, decode settles at
   `ceil(0.6 × C / (0.7 × μ_SLO(B)))` pods, one above `ceil(q / μ_SLO)`, as
   coordinator-kv does. Fails if it settles at `ceil(q / μ_SLO)` or below (the
   1.3 × behavior).
4. **`lam` reads the client rate.** On the GPU, the corrected `lam` reads 0.95 to
   1.05 × the client's request rate in every settled stage; the raw counter reads
   1.25 to 1.4 ×. Fails outside that band.
5. **Overall.** On the run set the scenario holds mean attainment at least
   coordinator-kv's (sim: 0.807 against 0.784 without the floor change) for no
   more than 10 % more GPU-seconds. Fails otherwise; then the variant does not
   replace coordinator-kv.

## Needs measurement

1. Decode running + waiting at one pod's blend knee on the GPU (the 72).
2. The prefill knee per pod on the step 5 plant, in uncached tokens/s (the 5549).
3. The rate of prefill-role scheduling calls (`llm_d_epp_prefix_prompt_tokens_count`)
   against the client rate (prediction 4).
4. Whether the prefill stall under decode backpressure happens on the GPU (prefill
   pods holding KV with nothing running while decode is saturated), and whether
   `comp / done` stays near 1 through it.
5. Decode's local prefill at a heavier agentic load (open for both
   configurations).

## Fixes and open decisions

| Item | Decision | Open for |
|---|---|---|
| Decode constants | 0.7 × the knee | whether uncached-concurrency's own rule changes to 0.7 × on the pd-disaggregation stack too (its step 1 lists 1.3 × as past the knee) |
| `lam` | subtract prefill-role calls | whether the guide should use this form or keep the raw counter and accept mix-dependent headroom |
| `comp` floor | removed on this stack | whether the stall happens on the pd-disaggregation stack too (the same `max(…, comp)` would read the drain there) |
| Floors | decode 2, prefill 1 | the step 5 result on mix-shift phase 1 (prefill-bound) |
| Behavior | coordinator-kv's | uncached-concurrency's step 6 next steps 1 and 3 point the same way for its own stack |
| Next | step 3 in blis with this exact scenario (the 7 runs of #1656), then step 5 on the guide's DisaggregatedSet | |

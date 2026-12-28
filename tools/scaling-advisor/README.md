# scaling-advisor

`scaling-advisor` watches one llm-d model and says how many replicas each role needs, and why.
The model is the workloads that serve it, by role, and the InferencePools, EPPs and
Coordinators in front of them (see [Discovery](#discovery)). The tool reads a
KEDA scaling template and replays what KEDA and the HPA would do with it over Prometheus
history. It prints a short explanation in plain English for each role. It changes nothing
on the cluster.

```text
2026-12-04 11:22:22  llm-d/DeepSeek-V2-Lite  template uncached-concurrency

  prefill   keep 2 replicas  (ds-lite-prefill, 2 ready)
    Prefill needs 4 replicas for the uncached prompt work the router sends it, more than the
    current 2.
    The other signals ask for 2 or fewer.
    The signals have asked for more than 2 for only 6 minutes, and this configuration adds
    replicas only after 15 minutes of sustained demand.

  decode    ⚠ add 4 replicas: 2 → 6, the maximum; the signals ask for 8 replicas  (ds-lite-decode, 2 ready)
    Decode needs 8 replicas for the requests in progress but is capped at 6.
    The other signals ask for 1 or fewer.
    Only its maximum of 6 replicas holds it: without it, this configuration would scale decode up
    to 8 now.
```

It needs only Python 3.9 or later and `kubectl`. It has no other dependencies.
`scaling-advisor dashboard` serves the same recommendations as a local web page, with charts,
SLO attainment and predictions.

## Install

```bash
tools/scaling-advisor/bin/scaling-advisor --help        # from a checkout
uv tool install ./tools/scaling-advisor             # or put `scaling-advisor` on PATH
```

## Use

```bash
scaling-advisor templates                           # the built-in templates
scaling-advisor discover -n llm-d                   # models, their pools, workloads by role, the values found
scaling-advisor show uncached-concurrency -n llm-d  # the template filled in: bounds, formulas, queries
scaling-advisor check inflight -n llm-d             # is the model compatible with the template?
scaling-advisor run uncached-concurrency -n llm-d   # a recommendation every pollingInterval
scaling-advisor run uncached-concurrency -n llm-d --interval 1m --set decode.concurrency=274
scaling-advisor run uncached-concurrency -n llm-d --once --show-signals
scaling-advisor context save dev -n llm-d -t uncached-concurrency   # save a context "dev"
scaling-advisor --use dev run --once                # its kube context, model, Prometheus and template
```

| Flag | Meaning |
|---|---|
| `TEMPLATE` | A built-in template name or a template file |
| `-n`, `--namespace` / `--model` | The model's namespace and name (its pods' `llm-d.ai/model` label). You can omit them when only one model is visible |
| `--pool NAME` | Name the model by an InferencePool or a Coordinator in front of it, instead of `--model` |
| `--set NAME=VALUE` | Override a template parameter, a discovered or a deployed value. Repeatable |
| `--no-deployed` | Use the template's defaults, not the values the deployed ScaledObjects set |
| `-i`, `--interval` | Time between recommendations. Defaults to the template's `pollingInterval` |
| `--once`, `--count N` | Stop after one, or after N, recommendations |
| `--show-signals` | Also print each trigger's latest value |
| `--use CONTEXT` | A saved [context](#contexts): its kube context, namespace, model, Prometheus and template. A flag given with it wins, except a different `--context` |
| `--context`, `--kubeconfig` | Passed to kubectl |
| `--prom URL`, `--prom-token`, `--insecure` | Use this Prometheus instead of the saved or discovered one |
| `--prom-tenant TENANT` | The Grafana Mimir (or Cortex) tenant to read, sent as the `X-Scope-OrgID` header. See [Prometheus](#prometheus) |

### Check

`scaling-advisor check TEMPLATE` tells, without replaying anything, whether a model is
compatible with a template. It reads the cluster and Prometheus as they are now and marks
each result ✓ (passes), ! (warns) or ✗ (fails), with a fix:

| Area | Checks |
|---|---|
| template | It loads, and every placeholder gets a value |
| model | The model's workloads, one per role, its InferencePools and their EPP Services, its Coordinators, and `*/gpu` limits on the pods. Warns when no InferencePool or EPP picks its pods, and when the model has workloads for roles the template does not scale |
| epp | The configuration of each EPP a scaler reads emits each EPP metric the template's signals use. A role reads the EPPs that place its requests (see Discovery). It follows each InferencePool's EPP Service to the Deployment, its `epp` container's `--config-file` (or `--config-text`) and `--feature-gates`, and the ConfigMap key mounted at that path; without either flag, the EPP's built-in default. `flow_control_*` needs the `flowControl` feature gate; `inflight_*` an `inflight-load-producer`, listed or created for `token-load-scorer`, `active-request-scorer` or `concurrency-detector`, named as `producer_name` selects; `prefix_prompt_tokens` a prefix cache producer, named as `plugin_name` selects, and a scheduling profile named `prefill` for `endpoint_role="prefill"`; `flow_control_detector_capacity` the gate and a `concurrency-detector` that Flow Control evaluates (the `flowControl.saturationDetector`, or a child of its `max-saturation-detector`), named as `detector` selects. It checks the image version of every EPP metric against the catalog's `since` (in-flight v0.10.0, prefix v1.0.0, `fairness_id_resolved_total`, `request_outcome_total`, `request_body_budget_rejections_total` and `flow_control_detector_capacity` v1.1.0), except for an image tag that is not `vX.Y.Z` (`main`, a digest), which it does not judge on version, and warns about in-flight series that go below zero on v1.0.0 and earlier (fixed in v1.1.0). A missing metric fails for a KEDA trigger and warns for an observed signal |
| coordinator | When an llm-d-router Coordinator fronts the model: the Deployment whose pipeline discovery reads (see The Coordinator), its image and pipeline, read from the ConfigMap mounted at its `--config`. Warns when the pipeline has no step for a role the template scales, and for each signal that reads `llm_d_epp_request_total`, `_running` or `_error_total`, which count each phase the Coordinator sends through the EPP (up to one per `conditional-decode`, `encode`, `prefill` and `decode` step), not client requests. A signal that reads one role's EPP (`${<role>.epp.selector}`) counts client requests when that role's step runs once for every request: a `prefill` or `decode` step, with no `conditional-decode`. `llm_d_coordinator_request_total` is no substitute: the Coordinator counts a request when it finishes, so its rate is the departure rate |
| prometheus | Reachable |
| signals | Each trigger's query returns the one series KEDA needs. No series fails when `ignoreNullValues` is false (KEDA errors, then falls back) and warns otherwise (it reads zero); several series, or a value below zero, fails. For each metric a query uses, it says whether the metric is missing or only lacks the query's labels. Most EPP series appear only after the first request (and Flow Control's go again after 5 idle minutes), so an EPP metric the configuration emits but Prometheus does not have yet passes; one it does not emit is explained in `epp`. For other metrics it gives a hint: a ServiceMonitor, a PodMonitor or kube-state-metrics. Observed signals warn instead of failing |
| slos | The latency histograms have buckets |
| history | `kube_deployment_spec_replicas` exists for each role |
| keda | The ScaledObjects that target the role workloads (for a DisaggregatedSet role, its DisaggregatedSetRoleScaler `<set>-<role>`), against the template: bounds, polling interval, cooldown, trigger names, thresholds, activation thresholds, metric types, `ignoreNullValues`, formula (compared by value, so `0.7 * 53628` matches `37540`) and its targets, fallback, and scaling behavior with its tolerance. Queries are not compared, since discovery fills their selectors, and neither are the values `--set` overrides, which are meant to differ. Fails when two scale one Deployment |
| keda status | KEDA reports each ScaledObject Ready and out of fallback. A failure here is KEDA's, not the template's, for example a TriggerAuthentication that cannot reach Prometheus: the verdict reads "compatible, but KEDA is not working" |

It exits 1 when a check fails, 0 otherwise, so a script can gate on it. The dashboard
runs the same check each time a template, model or cluster is selected, and shows it at
the top of the page: folded when compatible, open on the failures when not.

### Dashboard

```bash
scaling-advisor dashboard --open                    # http://127.0.0.1:8787/
```

`scaling-advisor dashboard` serves a local web page backed by the same replay. It runs on
127.0.0.1 only and reads the cluster with your kubectl credentials. It is read-only, as the
badge in its context bar says: it changes nothing on the cluster. It loads nothing from the
internet: the llm-d icon and fonts (Geist, Geist Mono and Bricolage Grotesque, as on
prism.llm-d.ai) ship with it, under the SIL Open Font License
([`FONTS-LICENSE.txt`](scaling_advisor/web/FONTS-LICENSE.txt)). The page lets you:

- pick a context, and create, edit or delete them (see [Contexts](#contexts));
- read the template filled in for the model the page shows, with the button next to the
  template selector. A list on top picks the template (the page's by default). The top of
  the page names the model and the InferencePools it is behind, and says whether KEDA runs a
  ScaledObject for the model's roles and, if so, whether
  it is in sync with the filled-in template, listing each difference by role, and naming the
  built-in template the ScaledObjects match instead, when one does. Below come the scalers
  with the model's names and the selection's values filled in (bounds, formula, behavior,
  fallback, each signal and its query), every metric they read (the component that produces
  it, vLLM or the llm-d-router EPP, the first release with it under that name, what it
  measures and what must be configured for it), the SLOs, whether the template must be
  calibrated (which constants were measured for which model, their values now and how to
  measure them again), and each parameter with its value, where the value comes from, and,
  where a ScaledObject sets it, whether the deployed value is the same. The values are
  editable: each parameter; under each scaler its KEDA and HPA settings (bounds, polling,
  cooldown, fallback, the formula's targets, and per direction the stabilization window,
  policy choice, tolerance and each policy); and beside each trigger's query its threshold,
  activation threshold and what a missing value reads. A setting the template writes as a parameter edits that parameter; any other is
  set as `keda.<scaler>.<field>` (see [Templates](#templates)). **Apply** checks the values
  with the server and keeps them as overrides, with the context or in the browser; **Reset**
  drops one. Without a model it shows the template as written. An index on the right lists the sections, each scaler
  under Scalers and each of its triggers under it, marks the one in view, and carries the KEDA status as a dot and the count
  of parameters that differ from the deployed values;
- pick the cluster (a kube context), the namespace to search (all of them, one of the namespaces or
  OpenShift projects you may list, or any other by name), the **Model** (listed by its
  `llm-d.ai/model` value, with its namespace only when two models share a name, and what
  fronts it in the tooltip) and the template, and
  the Prometheus when the cluster has none saved. An icon next to the model says whether the
  template fits it: green when its constants were calibrated for this model, a warning when
  for another, plain when the template names no model (its tooltip says which);
- view a live range (the last 15 minutes to 24 hours, refreshed every few seconds) or a
  historical one. A refresh updates the page in place: it changes only the text and
  attributes that differ, each chart redraws where it is, and focus, open sections, the
  zoomed chart and the hovered time stay;
- with `uncached-concurrency` or `uncached-concurrency-fc`, see per role a Throughput chart: the
  live demand, and what the Ready replicas can carry, now and with one replica more or fewer
  (Ready replicas × `prefill.target` × `prefill.knee`, or × `decode.concurrency`);
- see, per role, the requested, Ready and recommended replicas and GPUs, and in a GPUs
  tile, the GPUs of all the roles now and at the recommended size: how many the
  recommendation saves or needs, in total and per role; the replicas each
  signal asks for, and each trigger's raw value, on SVG charts with a shared time axis.
  Clicking the ⓘ by a chart's title opens a side panel with the Prometheus queries behind
  it, or the formula for the replicas each signal asks for, and each metric those queries
  read: the component that produces it, its kind, since which release, what it measures
  and what must be configured for it to exist. Esc or Close closes the panel. Each raw signal says what it measures and how
  KEDA uses it, with a foldable snippet of
  its KEDA trigger, and each role shows its ScaledObject's bounds, fallback and formula;
- move and resize the panels: the tiles, the charts and the raw signals. Drag a panel by
  its grip (top corner, on hover) to another place in its own row or grid, or focus the grip
  and use the arrow keys. Drag its bottom-right corner to resize it, or focus the corner and
  use the arrow keys; double-click the corner to restore its size. A chart redraws to the
  size it is given. The layout is kept in the browser, and **Reset layout** in the settings
  puts every panel back;
- read how each attainment tile is computed, by the ⓘ next to its label: the share of
  requests at or under the threshold over the rate window, from the histogram's buckets,
  interpolated inside the bucket that holds the threshold;
- compare the model's **incoming** and **outgoing** prompt-token rates, whatever the
  template, as two tiles and two charts in the service level. Incoming is the prompt
  tokens per second reaching the model, read at the EPP that sees each request once (the
  prefill EPP behind a Coordinator with an EPP per role). With Flow Control off it is the
  prompt tokens the EPP's prefix cache producer records, since the EPP dispatches a request
  when it arrives. With Flow Control on the EPP records them only at dispatch, so it is the
  requests Flow Control finalizes (dispatched, rejected or evicted) plus its queue's growth,
  times the mean prompt length. Flow Control is read from the EPP's configuration, or, when
  that cannot be read, from the series Prometheus holds. Outgoing is the prompt tokens the
  prefill pods (in P/D, else the decode pods) finish, from `vllm:prompt_tokens_total`. Both
  are over 1 minute, and the ⓘ of each shows its query and how it is computed. Without a
  prefix cache producer the EPP counts no prompt tokens before serving a request, and the
  incoming rate has no value;
- see whether the ScaledObjects KEDA runs on the cluster match the template, by the
  template selector: an icon (two stacked cards with a green tick) when they match, or "Deployed KEDA differs" with the
  differences per role. Where a role's ScaledObject differs, the advisor replays it too,
  and the replicas chart draws it as "Deployed KEDA would set" beside the template's
  recommendation;
- see what the signals ask for next to what the configuration sets. When a replica bound
  holds the role, the page says which one and what the configuration would do without it.
  At the maximum, or when a signal is missing, the result is a warning, never "keep";
- get recommendations for tuning the KEDA configuration from what it does now (see below),
  each with a **Try it** button that applies the change as an override. An override lives
  in the dashboard only, in your browser: the cluster and the ScaledObject KEDA runs are
  unchanged, so apply a change you keep to the ScaledObject yourself;
- read the latest recommendation's explanation, and predictions such as "The requests per
  second reaching the router (5) exceed the requests decode finishes (3), so the surplus
  builds up. At this pace, decode needs more than its current 2 replicas in about 4
  minutes, and more than its maximum of 6 replicas in about 20 minutes. From then on, the
  SLO is likely to be violated.";
- see ITL and queueing attainment against the target, and the distribution of TTFT next to
  the prompts'; set the thresholds, the target share and any other template value. They
  are template parameters, so the recommendations follow.

Each point on a chart is the decision KEDA and the HPA would make then, from the history
before it and the Deployment's size at that time. GPUs are replicas times the pod
template's `*/gpu` limits (for a LeaderWorkerSet, the whole group's). They are the GPUs the
pods request: a saving frees them for other work only when nothing else holds their nodes.
The GPUs tile shows no total when a role's pods request no GPUs.

**Attainment** is the share of requests under the threshold over the last 2 minutes. It is
read from the histogram named under the template's `slos`, interpolated inside the
threshold's bucket as `histogram_quantile` does. The templates measure two:

- inter-token latency on the decode pods, under `slo.itl`;
- queueing, the time a request waits before it runs, under `slo.queue`: at each role's
  vLLM pods (`vllm:request_queue_time_seconds`) and, when Flow Control is on, in the EPP
  (`llm_d_epp_flow_control_request_queue_duration_seconds`, from enqueue to dispatch or
  rejection). Queueing is the part of TTFT that more replicas shorten. A metric marked
  `optional`, as the Flow Control one, is left out when it has no series at all.

**The service-level panel shows time to first token as a distribution.** TTFT grows
with prompt length. A Prometheus histogram cannot pair each request with its prompt,
so a single threshold could flag long prompts as misses and hide short ones that waited.
The panel shows TTFT p50, p90 and p99 over time alongside the same quantiles for prompt
length (`vllm:request_prompt_tokens`). Each quantile is interpolated as `histogram_quantile` does.
In P/D the prefill pods' TTFT leaves out the KV transfer and the decode step.

**Predictions** read no history. They compare two rates now, from the latest reads of the
triggers a scaler's `flow` names: the work arriving at the role and the work it finishes.
When work arrives faster than it leaves, the surplus builds up at that pace, over the
horizon (30 minutes by default):

- Decode's requests in progress grow from their current count. The prediction says when
  they pass what the current replicas, then the maximum, are sized for (`decode.concurrency`
  each). Past the maximum, the SLO is likely to be violated.
- Prefill's surplus prompt tokens queue from empty. The prediction says when that queue
  takes longer than the queueing SLO, `slo.queue`, to clear at the rate prefill finishes
  prompt tokens.

Each says when the scale-up stabilization window delays the new replicas. Rates within 2
percent of each other count as equal. The prediction assumes both rates hold, so it says
nothing about a load that turns. The two rates are read over different windows (the
router's over 1 minute, vLLM's over 5), so during a fast ramp the arriving rate runs ahead
of the leaving one even without a queue. Attainment is shown as it is now, against the
target.

Predictions are text, in each role's Outlook; no chart draws them. Only the **Need by
signal** chart has a forecast, and only for the terms of the formula that read nothing but
rates: triggers whose query takes `rate()`, `irate()` or `increase()`, and no
`histogram_quantile()`. Each such rate is extended along a straight line, the
least-squares fit of its reads over the last 10 minutes, from its latest read and never
below 0, and the term is recomputed with the formula. A term that reads a level (requests
in progress, KV cache use, a queue) or a latency has no forecast, and neither has the need
itself, the largest term. The chart's ⓘ shows this method, each forecast term's rates
with their latest read and trend per minute, and why each other term has none.

**Why attainment is below the target.** When a role's attainment misses the target in the
range, the Service level card says why and what should change. Each point below the
target gets the first cause that holds there; the causes are added up, the one now first:

| Cause at that point | What should change |
|---|---|
| A trigger had no value | Fix the trigger query or KEDA's access to Prometheus |
| Replicas were requested but not Ready | Nothing in the KEDA configuration: improve cold start (model cache, pre-pulled image). It reports how long new pods took to start |
| The configuration would set more replicas than the Deployment had | Check that KEDA acts on it: the ScaledObject is Ready, not in fallback, and can read Prometheus |
| The signals asked for more than the maximum | Raise the maximum |
| The scale-up window held back replicas the signals asked for | Shorten the window |
| The rate policy held them back | Allow larger steps |
| None of these: the configuration found the replicas enough | The pods hold less than the configuration assumes, or a signal misses part of the load. It names the capacity parameter (`tuning.capacity`) to lower and a value: where the range's calibration shows the misses begin, else the tuning advice's bound, else below the median load per replica at the misses. Then calibrate it with a knee run |

Settings that are template parameters come with **Try it**.

**Calibration.** A scaler whose `tuning.capacity` names a calibrated parameter, such as
`prefill.knee` or `decode.concurrency`, gets a Calibration panel judging that value.

`prefill.knee` is the computed prompt token rate per pod or LeaderWorkerSet group
calibrated under a TTFT objective. The panel compares it with the highest one-minute
rate over `prefill.peakLookback` (24h by default, ending with the range).

| Verdict | When | Try it |
|---|---|---|
| Low | Peak more than 5% above the knee and queue-time attainment met the target | Peak rate as a candidate to validate with a knee run |
| Agrees | Observed peak within 5% of the configured knee | |
| Unproven | Peak more than 5% below the knee, or above tolerance with missed or unknown queue-time attainment | |

The gate checks whether the share of prefill requests with queue time ≤ `slo.queue`
(0.5 s in both uncached templates) reaches `slos.attainment` over the two minutes
ending at the peak. With Flow Control on, a saturated role's requests wait in the EPP, not
in the engines, so the wait in Flow Control must meet the same target; a request it rejects
is a miss. This check is skipped when its histogram has no series at the peak. It does not
tell the stages apart: a wait for decode also blocks a raise.
Missing or unknown queue-time attainment means no raise.
This role-wide result cannot establish what one pod or group can sustain.
TTFT remains distribution-only.

An operating point such as `decode.concurrency` is judged against the chosen range
instead. Each moment of the range is a point: the load each Ready replica (or
LeaderWorkerSet group) carried, from the capacity's `load` trigger, against the attainment
of the SLO it protects (`slo`: ITL for `decode.concurrency`). Sorted by load into 12 bins, the lowest bin whose median attainment
is below the target is where misses begin, the knee this data shows. The panel draws the
points with the parameter, the load each replica is sized to (the parameter times
`scale`) and that knee, and says which holds:

| Verdict | When | Try it |
|---|---|---|
| Too high | Misses begin below the load each replica is sized to | The load where they begin |
| A little high | They begin between that load and the parameter | The same |
| Agrees | They begin at or above the parameter | |
| May be conservative | No misses, at loads above the parameter | The highest load seen |
| Consistent so far | No misses, past the sized load but short of the parameter | |
| Not loaded enough | No misses, and never loaded to the sized load | |

The verdict is only as good as the SLO thresholds, and it counts every miss, whatever its
cause: a cold start or a long prompt that waits counts against the load at that moment.
Pick a range that loads the pods steadily, such as a knee run, and set the thresholds for
the model first.

**Tuning recommendations** read only what the configuration does now and attainment now,
never a pattern over the range, and appear in live mode only:

| Setting | Recommended when, now |
|---|---|
| Lower the minimum | The signals ask for fewer replicas than the minimum. It says how many GPUs that frees, and never goes below 1 |
| Raise the maximum | The signals ask for more than the maximum |
| Shorter scale-up window | The window holds back replicas the signals ask for, and the role's attainment is below the target |
| Larger scale-up steps | The `Pods` rate policy holds them back, and attainment is below the target |
| Shorter scale-down window | The window keeps replicas the signals no longer ask for, and attainment meets the target |
| Lower a capacity parameter | Attainment is below the target although the signals ask for no more than the current size, all of it Ready. It gives the load each pod carries now as the ceiling for the parameter. Operating points only, excluding peak comparisons such as `prefill.knee` |

The capacity check reads the template's `tuning.capacity` for the scaler: the parameter
(`decode.concurrency`), the trigger that measures the load in its unit, and the SLO it
protects. The advisor skips this lowering advice for `prefill.knee` because a missed
SLO alone cannot locate the knee. A suggested value is a starting point. Even with
passing role-level attainment, a capacity value still needs a knee run (step 3 or 5 of the
[evaluation protocol](../../benchmark/protocol/)).

`scaling_advisor/web/mock.js` serves synthetic data: open `/index.html?mock` to see the page without a
cluster.

### Prometheus

On first use the
tool looks for a query endpoint: Prometheus Operator CRs, Prometheus, Thanos,
VictoriaMetrics or Grafana Mimir Services, and OpenShift Routes. If it finds more than one, it asks which to
use, then saves the choice per kube context in `~/.config/llm-d-scaling-advisor/config.json`.
It queries through the API server's service proxy, so it uses kubectl's credentials. A
plain URL works too, with the kubeconfig bearer token behind an auth proxy.
`scaling-advisor prom list|select|show|set|forget` manages the choice.

**Grafana Mimir.** Mimir stores the samples that Prometheus (or Grafana Alloy, or an
OpenTelemetry collector) sends with `remote_write`, and serves the Prometheus query API under
`/prometheus`. Discovery finds its `mimir-query-frontend`, `mimir-gateway` or `mimir-nginx`
Service and reads that prefix; for a URL, include the prefix:
`--prom https://mimir.example.com/prometheus`. With multi-tenancy on (Mimir's default) it
answers only a query that names the tenant in the `X-Scope-OrgID` header, and otherwise
says `no org id`. `--prom-tenant TENANT` names it: with `prom select` or `prom set` it is
saved with the choice, and with any other command it replaces the saved tenant for that run.
`kubectl get --raw` cannot send headers, so a query to a Service with a tenant goes through
a `kubectl proxy` that the advisor starts on a free local port and stops when it exits; it
still uses kubectl's credentials. In the dashboard, both Prometheus forms take a **Mimir
tenant**. Give the tenant KEDA's `prometheus` trigger reads (its `customHeaders`), so the
advisor replays the same series. The context manager's **Metrics** toggle picks **Mimir**
(the default) or **Prometheus** (also Thanos and VictoriaMetrics), and lists only that
backend's endpoints. A Mimir URL is read under `/prometheus` whether or not it ends with it.
A saved context that reads a plain Prometheus, its own or the cluster's default, opens on
Prometheus.

```bash
scaling-advisor prom select --prom-tenant team-a          # pick the Mimir Service found
scaling-advisor prom set https://mimir.example.com/prometheus --prom-tenant team-a --token
```

### Contexts

A **model** is the workloads in one namespace that serve one model, as their pods'
`llm-d.ai/model` label names it: its roles (prefill, decode, ...), run as Deployments or
LeaderWorkerSets that a DisaggregatedSet may own, and everything in front of them: every
InferencePool whose selector picks its pods, those pools' EPPs, and the Coordinators.
[Discovery](#discovery) says how each part is found.

A **context** names one model and how to watch it: the kube context (the dashboard calls
it the cluster), the model's namespace and name, the Prometheus to read, optionally a
template, and the parameter values set for it, per template. Contexts are saved in the
same `config.json` as the Prometheus choice, so the CLI and the dashboard share them. A
model is what runs on the cluster; a context is the saved way to come back to one.

```bash
scaling-advisor context save dev -n llm-d --model DeepSeek-V2-Lite -t uncached-concurrency
scaling-advisor context save prod --context prod-us-east --prom https://thanos.example.com --prom-token
scaling-advisor context list                        # the saved contexts
scaling-advisor context show dev
scaling-advisor --use prod check                    # any command takes --use
scaling-advisor --use dev dashboard --open          # the page opens on it
scaling-advisor context remove dev
scaling-advisor context reset --yes                 # forget every context and Prometheus choice
```

`--use` picks a saved context; `--context` stays kubectl's. `context save` checks that the
model exists (`--pool` names it by a pool in front of it) and saves its name. It records
the Prometheus in use: `--prom`, else the one the context already has, else the kube
context's (found and saved as for any command). Saving under an existing name replaces that context, but keeps its template and Prometheus unless `-t` or `--prom`
names new ones, and keeps its parameter values. The dashboard saves those: while the page
shows a saved context, a value set in **SLO and settings** or by **Try it** is stored with
the context, for that template; on an unsaved selection it stays in the browser, and saving
the selection as a new context takes it along. `--use` applies a context's values for its
template, and `--set` overrides them. A context's Prometheus applies to that context only: two contexts on one
cluster may read different ones, such as the platform's and a user-workload Prometheus.

A context saved before models (when the advisor's unit was an InferencePool, or a
Coordinator's pools joined into a "stack") names a `pool`. The first time it is used, by
`--use` or by the dashboard listing the models of its cluster and namespace, it is
rewritten with the model that pool serves, and the CLI says so. Until then `context list`
shows the pool. When no single model is behind the pool, the context stays as it is and
the command goes on with the pool.

In the dashboard, picking one in the **Context** list sets the cluster, namespace, model,
template and Prometheus. The button next to the list opens the context manager, which you can
resize from its corner: the saved contexts on one side, and a form to create, edit, rename or
delete one on the other. A new context starts from what the page shows. The form looks for
models only once both a cluster and a namespace are picked, one namespace at a time. Picking its cluster
checks that the cluster accepts the kube context's credentials, and the form shows an error
when they have expired: a static token that is a JWT by its `exp` claim, any other (an
OpenShift token, an exec plugin, a client certificate) by a 401 from the API server's `/api`,
which only an authenticated user may read. Its Prometheus is the
cluster's default, one that discovery finds or a URL, probed before it is saved.

When a model is picked, the form says what it is, read from the cluster: whether it is
prefill/decode disaggregated, and if so whether its roles run as Deployments,
LeaderWorkerSets or a DisaggregatedSet's; its InferencePools, with the role each serves, and
their EPPs; whether Flow Control is on (the `flowControl` feature gate of each EPP's
configuration: on when any EPP that places prefill's requests runs it, decode's without a
prefill role); what sends prefill its work: a Coordinator, or the routing sidecar
(`routing-proxy`) on the decode pods; and the recommended template. Each built-in template
is checked against the model, as `check` judges the EPPs: its roles must be the model's, and
the configuration of each EPP a role reads must emit every EPP metric its triggers read
(Flow Control for the queue and saturation series, an in-flight producer of the name it
selects, a prefix cache producer and a prefill scheduling profile). The context's
parameter values count, and a template with `epp.prefixProducer` is checked with the EPP's one
prefix producer, which the form then says to set. The template list marks those whose
requirements fail, with what is missing in the tooltip and under the list, and recommends the
first that meets them, in this order: with Flow Control on, `uncached-concurrency-fc` then
`token-aware-pd` for P/D, `work-rate-fc`, `queue`, `saturation`, `inflight` then `token-aware`
otherwise; with it off, `uncached-concurrency` then `token-aware-pd`, and `work-rate`,
`inflight` then `token-aware`. For one pool the work-rate templates come first: the offered
work rate was the flattest demand signal across request mixes in GPU measurements, at the price of
a knee measured on the plant. A
caveat follows when an EPP's configuration cannot be read, or its request counts are not
client requests, as behind a Coordinator that sends every phase through one EPP. Changing the
cluster, namespace or model by hand leaves the context, and the page reads the cluster's
Prometheus again. The Context list's tooltip shows the context, or the unsaved selection, one
setting a row: cluster, namespace, model (for the selection, what is in front of it too),
Prometheus and template. `#context=NAME` in the page URL opens a context. The URL names the
model as `model=NAMESPACE/NAME`; a link from before models, with `pool=`, opens the model
that pool serves.

**Reset to factory**, after a warning, deletes every saved context, the Prometheus chosen for
each cluster, and the namespaces the page remembers; the command line shares the first two,
as `context reset --yes` does. Templates, SLO settings and overrides stay. It also leaves
every selector in the context bar blank. Each selector has a blank choice (No context, No
cluster, No model, No template); while one is blank the page asks for it instead of picking
one. On a first visit, the page picks the current cluster, its first model and the first
template.

### Discovery

Discovery finds the models in every namespace, or in the one `-n` names. If you may not
list InferencePools across namespaces, it searches the kube context's namespace and says
so; pass `-n` to search another.

In each namespace it takes the role workloads, the Deployments and LeaderWorkerSets with a
role: a role label (`llm-d.ai/role`, `llm-d.ai/llm-d-role` or
`disaggregatedset.x-k8s.io/role`), or else an `-encode`, `-prefill` or `-decode` name
suffix. It groups them by their pods' `llm-d.ai/model` label, and the label names the
model. A workload without the label joins its DisaggregatedSet's model when a sibling
carries it. The other unlabelled role workloads that a pool picks form a model named after
that pool, and a note says so. Then each InferencePool goes to every model whose pods its
selector picks, so a model may sit behind several pools: one per role behind a
Coordinator, or several pool and EPP pairs. A model no pool picks is listed too, with a
note: its EPP signals read nothing. A selector is matched against the labels of the pods
the workload's template makes; for a LeaderWorkerSet, those of its leader pods, which also
carry the labels the controller adds to every leader (`leaderworkerset.sigs.k8s.io/name`, and
`worker-index: "0"`) but not the per-group ones (`group-index`, `group-key`).

`scaling-advisor discover` prints one block per model: `Model <name>  in <namespace>,` and
its workloads (`Deployments`, `LeaderWorkerSets` or `DisaggregatedSet <name>`), a `pool` line
per InferencePool with the role it serves and its EPP, then its Coordinators, its roles,
the values a template can use, and the notes. `--model` and `--pool` narrow the list.

If you may not read InferencePools, or there are none, discovery lists the pods instead
and finds the EPPs among them (a container named `epp`, or one with `--pool-name` or
`--endpoint-selector`). The pool is the EPP's `--pool-name`, else the EPP Deployment's
name, and the EPP Service is the one that selects the EPP pod, if Services can be listed.
The pool's selector is `--endpoint-selector`'s `key=value` terms when the EPP has one.
Otherwise it is the pod labels the namespace's role workloads share, but the role. Such a
pool goes to the namespace's only model, or to each model it matches, with a note when it
matches several, since which one it serves is a guess. `discover` and `check` say when a
pool was found this way. When several EPP Deployments
name one pool (an older generation left running, say), discovery uses the one traffic
reaches: first the one whose Service a proxy's ConfigMap names, when a Service routes to
that proxy; then one a Service selects; then the one with the most Ready pods; then the
newest. Its note says which rule decided.

A role's workload is a Deployment or a LeaderWorkerSet, which a DisaggregatedSet may own.
For a LeaderWorkerSet a replica is a group: its size, Ready count and GPUs are the group's,
its pods are `<name>-<group>` and `<name>-<group>-<worker>`, and its replica history is its
leader StatefulSet's (`kube_statefulset_replicas`). A LeaderWorkerSet with
`groupIdentity: Hash` (LeaderWorkerSet v0.11 and later) manages its leaders through a
Deployment of its own name instead: the advisor counts it once, its pods are that Deployment's
(`<name>-<pod-template-hash>-<5 characters>`) and their workers (`<leader pod>-<worker>`),
and its replica history is `kube_deployment_spec_replicas`. A DisaggregatedSet that is rolling out
runs one LeaderWorkerSet per revision; the advisor follows the largest and says so. Any
other role with several workloads needs `--set <role>.deployment=NAME`.

#### The Coordinator

llm-d-router's Coordinator is the other way to run P/D. Instead of a routing sidecar on each
decode pod, a Deployment behind the Gateway's client routes runs each request through a
pipeline (for example `conditional-decode → prefill → decode`). It sends each phase back
through the Gateway with an `x-llm-d-epp-profile` header, and the EPP places it. Its
configuration names the Gateway's address but no pod, pool or selector, so discovery finds
it by its container image (`llm-d-router-coordinator`, or any image named `*coordinator*`).
It reads the pipeline from the ConfigMap mounted at the container's `--config` (default
`/config/coordinator/coordinator.yaml`).

The Coordinators in front of a model are all of the namespace's when it runs one model.
Otherwise they are those whose pods carry the model's `llm-d.ai/model` label, else those
named `<stem>-...` after one of its pools `<stem>-<role>`. The advisor reads one pipeline:
the only Coordinator's, the one `--set coordinator.deployment=NAME` names, or else the
first's, with a note.

A Coordinator may front one EPP and InferencePool with a scheduling profile per phase, or
one EPP and InferencePool per role (the "3 EPPs" variant of llm-d's coord-disaggregation
guide). Either way the pools are in front of one model: every pool whose selector picks the
model's pods is one of its pools. A pool's role is its selector's role label, or a
`-prefill`, `-decode` or `-encode` name suffix; a pool with neither serves every role. This
works from InferencePools, and from EPP pods when InferencePools cannot be read: each
role's EPP then names its pool with `--pool-name` or picks its pods with
`--endpoint-selector`.

From the model, discovery finds:

- `namespace`, and `model`, the model's name.
- `pools`, a regular expression of the names of the pools in front of the model (`a|b`),
  for a query that selects by `inference_pool`.
- `pool` when the model has exactly one pool, and `epp.service` (the pool's
  `endpointPickerRef`) and `epp.job` when it has exactly one EPP.
- One workload per role, `<role>.deployment`: the model's workload with that role. A role
  scaled to zero is found too. On a model that does not run prefill apart, a workload whose
  role is no phase (`llm-d.ai/role=both`, say) serves every phase: a single-role template
  scales it as `decode`.
- The Prometheus `job` of each EPP's metrics. It is the Service name when Prometheus has
  that job, otherwise the job its own pods' series carry (as with a PodMonitor), otherwise,
  with one EPP, the only EPP job in the namespace, or else the job named like the Service.
  With one EPP, `--set epp.job=NAME` pins it.
- `<role>.selector`, the matchers for one role's vLLM series:
  `namespace`, `pod=~"<deployment>-[0-9a-z]+-[0-9a-z]{5}"` (anchored on the ReplicaSet hash,
  so `x-decode` does not match `x-decode-canary`; a Deployment name of 47 characters or more
  also matches the 63-character pod names Kubernetes cuts; near 57 characters the cut removes what
  tells a sibling apart, so `<deployment>-canary` can match too) and, when the series carry one,
  the role label (`role`, as the benchmark PodMonitors stamp it, or `llm_d_ai_role`).
- `<role>.size`, the pods per replica: a LeaderWorkerSet's group size, otherwise 1.
- `<role>.ready` and `<role>.requested`, PromQL queries for the role's Ready and spec
  replicas from kube-state-metrics (`max(kube_deployment_status_replicas_ready{...})`, or the
  leader StatefulSet's for a LeaderWorkerSet, which counts groups).
- `epp.selector`, which is `namespace` and `job`: every EPP's job, so a query sums them all
  (`job=~"a|b"` with several).
- `<role>.epp.selector`, the EPPs that place that role's requests: those whose pool serves
  only that role, else those whose pool serves every role, else all of them.
- `coordinator.deployment` and `coordinator.selector` (`namespace` and the Coordinator's
  pods), when a Coordinator fronts the model, for its `llm_d_coordinator_*` metrics. They
  name the Coordinator whose pipeline is read.

`scaling-advisor discover` prints these values. `--set` replaces any of them, for example
`--set decode.deployment=my-decode`.

## Templates

A template is a KEDA ScaledObject written once for any model. Each entry under `scalers`
uses ScaledObject field names: `minReplicaCount`, `maxReplicaCount`, `pollingInterval`,
`cooldownPeriod`, `fallback`, `advanced.horizontalPodAutoscalerConfig.behavior`,
`advanced.scalingModifiers` and `triggers` with `metadata.query`, `threshold`,
`activationThreshold` and `ignoreNullValues`. Each entry also has a `role`, which names the
Deployment it scales. Two fields feed the explanations:

- `says` on a trigger: what the trigger measures, for example "the prompt tokens the
  router sends to prefill".
- `terms` under `scalingModifiers`: one phrase per argument of the formula's outer `max()`.
  Each reads as "\<role\> needs N replicas for \<term\>", for example "the requests in
  progress".

A scaler may list under `observe` signals the advisor reads and KEDA does not (`name`,
`says`, `explain`, `query`): inputs to predictions and advice that must not become HPA
metrics. A trigger may also carry `explain`, a sentence or two on what the signal measures and why
it is there, which the dashboard shows under its chart. A trigger with `hold: true` is a
scale-in veto: it reads no value unless the pool is stressed, and then at most the Ready
replicas, so it holds the pool and never grows it. It must set `ignoreNullValues` true, since
its empty read is the normal one; `check` reports that read as expected, and
`describe` says so. A scaler may carry `flow`, the triggers
predictions compare: `incoming` and `outgoing`, the work arriving and leaving in the same
unit per second, and either `backlog` and `perReplica` (the work in the role now, and how
much of it one replica is sized to) or `wait` (the seconds a queue must clear within). A
scaler may also carry `tuning.capacity` (`parameter`, `load`, `slo`, and an optional
`scale` and `unit`) for the capacity recommendation and the calibration panel. A knee comparison
names `peak` instead of `load` and `slo`: a query with one series per pod, whose highest
value over `lookback` (a Prometheus duration, 24h by default) the panel reports. A top-level `calibration` list names the
parameters measured for one model and hardware (`parameter`, and `how` to measure it again),
for the Templates page; a template without one needs no calibration. A top-level `slos` section
lists the histograms the dashboard reads, each with a `role`, `histogram` and `selector`,
and the target share as `attainment`. A metric's `kind` is `attainment` (the default),
which needs a `threshold`, or `distribution`, shown as quantiles; `unit` is `s` (the
default) or `tokens`, and `optional: true` leaves out a metric with no series.

**Deployed values.** When a ScaledObject on the cluster scales a role's Deployment, each
template field that is a lone placeholder (`minReplicaCount: ${minReplicas}`, a trigger's
`threshold: ${inflight.target}`, a window or policy value) takes the deployed value.
Triggers pair by name and policies by type; a field the ScaledObject leaves out has KEDA's
default. A parameter two ScaledObjects disagree on keeps the template's default, with a
note. Values come, last wins, from the template's defaults, discovery, the deployed
ScaledObjects and `--set`; `--no-deployed` skips the deployed ones. A parameter inside a
formula, such as `(${prefill.target} * ${prefill.knee})`, cannot be read back from one
deployed number and keeps its default; the formulas are compared by value instead.

`${name}` placeholders can appear anywhere, such as a query, a formula or a replica bound.
The `parameters` section gives defaults. Discovery fills the model's names, and `--set`
overrides both. A placeholder with no value is an error that names it. `${name|seconds}`
gives a duration parameter (`90s`, `5m`, `1m30s`) in seconds, for a query that divides by the
window it reads over.

**KEDA and HPA settings.** A field the template writes as a literal, or leaves to KEDA's
or the HPA's default, is set with `--set keda.<scaler>.<field>=VALUE`, applied after the
placeholders are filled in, so it also wins over a parameter in that field. `<field>` is
`minReplicaCount`, `maxReplicaCount`, `pollingInterval`, `cooldownPeriod`,
`fallback.failureThreshold`, `fallback.replicas`, `fallback.behavior` (when the scaler has
a fallback), `target` or `activationTarget` (when it has scalingModifiers),
`trigger.<name>.threshold`, `.activationThreshold` or `.ignoreNullValues`, and
`scaleUp` or `scaleDown` followed by `.stabilizationWindowSeconds`, `.selectPolicy`,
`.tolerance`, or `.Pods` or `.Percent` and `.value` or `.periodSeconds` (for a policy the
behavior has). Without a behavior in the template, the HPA's defaults are written out
first. For example `--set keda.decode.fallback.failureThreshold=5`.

### Built-in templates

| Template | From | Scales |
|---|---|---|
| [`inflight`](scaling_advisor/templates/inflight.yaml) | llm-d's [workload-autoscaling](https://github.com/llm-d/llm-d/tree/main/guides/workload-autoscaling) guide, In-flight, Queue, and Saturation Autoscaling, default overlay | The model servers on EPP in-flight requests, 16 per replica. No Flow Control |
| [`queue`](scaling_advisor/templates/queue.yaml) | The same guide, queue overlay | The model servers on the EPP's Flow Control queue (1 per replica) and running requests (16 per replica). Needs Flow Control |
| [`saturation`](scaling_advisor/templates/saturation.yaml) | The same guide, saturation overlay | The model servers to keep the pool's saturation level at 0.7 (a `Value` target; with several pools in front of the model, `pools` selects them all and the most saturated decides), and on running requests (16 per replica). Needs Flow Control |
| [`token-aware`](scaling_advisor/templates/token-aware.yaml) | llm-d's Token-Aware Autoscaling guide, P+D co-located overlay | The model servers on seconds of prefill backlog (in-flight tokens over a calibrated 15,928 tokens/s, 1.5 s per replica) and pods' worth of KV cache (0.8 per replica) |
| [`token-aware-pd`](scaling_advisor/templates/token-aware-pd.yaml) | The same guide, P/D overlay | Prefill on seconds of prefill backlog (33,821 tokens/s, 1.5 s per replica); decode on pods' worth of KV cache (0.8 per replica) |
| [`work-rate`](scaling_advisor/templates/work-rate.yaml) | This repo's `optimized-baseline/npd-fcoff` scenario | The model servers on the offered work rate (requests per second the EPP resolves a fairness ID for, times the mean prompt tokens not cached plus 3.3 times the mean output tokens, both from the EPP's token histograms) at 0.7 of one replica's knee, with a scale-in hold while the pool is stressed. Reads only the EPP's series, so llm-d-router v1.1.0 or later. Flow Control off |
| [`work-rate-fc`](scaling_advisor/templates/work-rate-fc.yaml) | `work-rate`, and the `optimized-baseline/npd-fcon` scenario | The same work rate, with the same arrival counter (it counts a request while Flow Control holds it), and a scale-in hold on Flow Control's queue and the pool saturation. Needs Flow Control |
| [`uncached-concurrency`](scaling_advisor/templates/uncached-concurrency.yaml) | This repo's `pd-disaggregation/uncached-concurrency` scenario | Prefill on uncached prompt work; decode on requests in progress, guarded by output demand, KV cache and ITL. Flow Control off |
| [`uncached-concurrency-fc`](scaling_advisor/templates/uncached-concurrency-fc.yaml) | `uncached-concurrency`, with Flow Control on | The same signals, plus the requests Flow Control holds back, counted toward the most saturated stage. Needs Flow Control |

Each guide template keeps the guide's constants, bounds and behavior as parameter
defaults. Where a guide pins a query to `namespace` (or to the EPP's `service` and
`model_name`), the template pins it to the model's EPPs and pods as discovery finds them,
so a second model in the namespace is not summed in. The optimized-baseline model servers
are the model's `decode` role. The token-aware P/D guide scales `DisaggregatedSetRoleScaler`
targets; the advisor reads Deployments, so it replays that template against a model whose
roles are Deployments. The guide templates' SLOs are ITL 50 ms and queueing 0.5 s at 90
percent; they drive only the dashboard's attainment. Their predictions compare the requests
reaching the router with those the model servers finish, both over 1 minute, from two
signals the advisor reads and KEDA does not (`observe`). Token-aware decode has no
prediction: it scales on KV cache only.

[`uncached-concurrency`](scaling_advisor/templates/uncached-concurrency.yaml) is the
ScaledObject pair of
[`benchmark/config/scenarios/staging/pd-disaggregation/uncached-concurrency.yaml`](../../benchmark/config/scenarios/staging/pd-disaggregation/uncached-concurrency.yaml).
Its defaults are the scenario's DeepSeek-V2-Lite H100 constants. Its parameters are:

| Parameter | Default | Meaning |
|---|---|---|
| `prefill.minReplicas`, `prefill.maxReplicas` | 2, 4 | Prefill bounds |
| `prefill.knee` | 53628 | Computed prompt tokens/s one prefill pod serves at its knee |
| `prefill.target` | 0.7 | Share of the knee each prefill pod is sized to |
| `prefill.peakLookback` | 24h | How far back the calibration panel looks for the most a prefill pod computed |
| `prefill.scaleUpWindow`, `prefill.scaleDownWindow` | 900, 3600 | Stabilization windows, seconds |
| `prefill.scaleUpPods`/`Period`, `prefill.scaleDownPods`/`Period` | 1/300, 1/600 | Rate policies |
| `decode.minReplicas`, `decode.maxReplicas` | 2, 6 | Decode bounds |
| `decode.concurrency` | 510 | Requests (running + waiting) one decode pod holds at its target |
| `decode.completions` | 8.4 | Completions/s one decode pod serves at that point |
| `decode.outputLength` | 2133 | Mean output tokens, used before the first completion |
| `decode.kvLimit` | 0.8 | Mean KV cache use a decode pod is sized to |
| `slo.itl` | 0.05 | Inter-token latency SLO, seconds |
| `slo.queue` | 0.5 | Queueing SLO, seconds: the time a request may wait, at the model servers or in Flow Control. The dashboard's attainment and the prefill backlog prediction read it |
| `slo.attainment` | 0.9 | Share of requests that must meet each SLO. The ITL trigger reads this quantile (p90 in the scenario) |
| `decode.scaleUp*`, `decode.scaleDown*` | 0, 4 pods or 100 % / 15 s; 300, 1 / 120 s | Decode behavior |
| `prefill.fallbackReplicas`, `decode.fallbackReplicas` | 2, 2 | Fallback size |
| `epp.prefixProducer` | approx-prefix-cache-producer | EPP plugin that records `llm_d_epp_prefix_prompt_tokens` |
| `decode.size` | 1 | Pods per decode replica. Discovery replaces it with a LeaderWorkerSet's group size |
| `pollingInterval` | 15 | KEDA polling interval, seconds |

It assumes Flow Control is off, so that the EPP dispatches each request when it arrives.
Its EPP signals read `prefill.epp.selector`. That is the model's one EPP, or, behind a
Coordinator with an EPP per role, the prefill EPP, which places each request once.
`epp.selector` would match every role's EPP there and count each request once per phase.

[`uncached-concurrency-fc`](scaling_advisor/templates/uncached-concurrency-fc.yaml) is
`uncached-concurrency` for an EPP with the `flowControl` feature gate on. The EPP then
holds requests while a stage is saturated, and three signals stop seeing the load: it
records prompt tokens and requests at dispatch, so `offered` and `lam` flatten; a
`concurrency-detector` caps the requests on each engine, so `conc` stops at the cap; and
the excess waits in `llm_d_epp_flow_control_queue_size`. Each scaler adds that queue to its
need when its stage's `llm_d_epp_flow_control_pool_saturation` is the higher one and at
least `flowControl.minCeiling`: as requests for decode, and as prompt work over
`prefill.drain` seconds for prefill. It reads `prefill.epp.selector`, whose pool must hold
both roles: a single P/D EPP, or a Coordinator's prefill EPP.

Its defaults are for GLM-5.3 on H100 behind the Coordinator, in 4-pod groups of 8 GPUs per
pod, with `epp.prefixProducer` `prefill-prefix-producer`. `prefill.knee` (63,500 computed
tokens/s per group) comes from the router's prefill cost model, not a measurement; its
Calibration panel sums each group's pods before taking the most computed.
`decode.concurrency` (64 per group) is 0.8 of the router's cap of 20 per engine. `slo.itl`
(0.1 s) is a placeholder. Calibrate them before using the bounds.

[`work-rate`](scaling_advisor/templates/work-rate.yaml) and
[`work-rate-fc`](scaling_advisor/templates/work-rate-fc.yaml) scale one pool on
nu = lambda x (L_p + c x L_out), work tokens/s, with `AverageValue` and a threshold of
`work.target` x `work.knee`, and add a scale-in hold (below). The behavior is one pod per
180 s up with no window, one per 300 s down after 300 s. They read only series the
llm-d-router EPP exports, so no vLLM pod selector reaches them; the two differ in the hold,
and in the knee, which is measured with Flow Control as it will run.

**Requirements.**

- **llm-d-router v1.1.0 or later**, for `llm_d_epp_fairness_id_resolved_total`. `check` reports an
  older EPP: "needs llm-d-router v1.1.0 or later".
- **Usage in every response.** The EPP records the token histograms when a response ends, from
  its `usage`, and a response without usage adds *no* observation (it is not counted as a zero),
  so the means cover only the requests that report it; they are biased if streaming and
  non-streaming requests differ. vLLM sends usage in a stream only when the client sets
  `stream_options.include_usage` or the server runs with `--enable-force-include-usage`. Set
  `requestHandler.requestStreamUsage: true` in the EPP's configuration (v1.1.0 or later) to add it
  for the clients that do not; `check` warns when it is not set.
- **vLLM `--enable-prompt-tokens-details`**, for the cached tokens. Without it
  `llm_d_epp_request_cached_tokens` has no series, and every prompt token counts as computed: the
  signal over-states the work wherever prompts hit the cache. `check` warns when the input-token
  histogram has series and the cached one has none.

**Arrivals.** lambda is `rate(llm_d_epp_fairness_id_resolved_total)` over `rate.window`, summed
over the EPP replicas. The EPP counts it when it resolves a request's fairness ID, before
admission and before Flow Control, so with Flow Control on or off it already includes a request
that waits in the queue and one the EPP then sheds (no endpoint, capacity, TTL), and it does not
flatten at what the pool serves. Two things to know. A series is created by its fairness ID's
first request, at 1, and `rate()` skips that first sample: a cold start sees its first request
one scrape late. And it counts HTTP requests: a client retry counts again, and behind a
Coordinator each phase does. It misses a request the EPP rejects before this point: a body over
the size limit (413), one not received in time (408), a request-body-budget 429 and a body it
cannot parse (trap T21).

**What the work term counts.** L_p is the mean prompt tokens the model server *computed*:
`(sum input - (1 - work.cachedWeight) x sum cached) / count`, and L_out the mean output tokens,
over `lengths.window`, from `llm_d_epp_request_input_tokens`, `request_cached_tokens` and
`request_output_tokens`. The numerator and the denominator are observed together, once per
completed request, so a request the client aborted adds to neither and no mean can pass
`--max-model-len`: there is no clamp, and no `maxModelLen` parameter. With no completed request in
the window the ratio is empty, and the means are `prompt.default` and `output.default`.
`work.cachedWeight` 1 gives the whole prompt, the formula the scenarios `npd-fcon*` and
`npd-fcoff*` carry. vLLM's `cached_tokens` is its local prefix-cache hits plus the tokens a KV
connector or an offload tier supplied, so `cachedWeight` prices both at one weight.

| Parameter | Default | Meaning |
|---|---|---|
| `work.knee` | 20884 (`work-rate`), 21339 (`work-rate-fc`) | Work tokens/s one replica serves at its knee. **One plant's number** (Qwen3-8B, one H100, mix 8192:128, every prompt computed): measure it again on the model and hardware, with the `work.cachedWeight`, `work.decodeWeight` and `lengths.window` you deploy, and with Flow Control as it will run |
| `work.target` | 0.7 | Share of the knee each replica is sized to |
| `work.decodeWeight` | 3.3 | Weight c of an output token against a computed prompt token. Per model and hardware (about 10 fitted a long-context model on other hardware); fit it as the c that makes the knee's work rate equal across workloads of different output length |
| `work.cachedWeight` | 0 | Weight of a prompt token the server did not compute (a prefix-cache hit, or a token a KV connector supplied). 0 counts computed tokens only; 1 counts the whole prompt |
| `rate.window` | 1m | Window of the arrival rate |
| `lengths.window` | 1m | Window of the mean prompt, cached and output lengths. A workload with long requests, few of which finish per minute, needs 5m to 15m, or the mean spikes when a few finish. A request enters the mean when it ends |
| `prompt.default`, `output.default` | 8192, 128 | Mean prompt tokens that count as work, and mean output tokens, used while the EPP has no completed request with usage in `lengths.window` |
| `guard.enabled` | 1 | 1 turns the scale-in hold on, 0 off |
| `guard.waiting`, `guard.kv` (`work-rate`) | 5, 0.8 | Mean requests waiting (`llm_d_epp_average_queue_size`), and mean KV-cache usage (`llm_d_epp_average_kv_cache_utilization`), per model server, at which the pool is stressed. They are the router's own filter limits (trap T19) |
| `guard.queue`, `guard.saturation` (`work-rate-fc`) | 5, 1 | Requests in Flow Control's queue above which, and EPP pool saturation (stage `effective`) at or above which, the pool is stressed |
| `minReplicas`, `maxReplicas` | 1, 6 | Bounds |
| `scaleUp*`, `scaleDown*`, `pollingInterval` | 0, 1 pod / 180 s; 300, 1 pod / 300 s; 30 | Behavior |
| `slo.ttft`, `slo.queue`, `slo.itl`, `slo.attainment` | 1, 0.5, 0.05, 0.95 | Dashboard attainment; they do not drive scaling |

`work.cachedSources` and `maxModelLen` no longer exist: the template no longer reads
`vllm:prompt_tokens_by_source_total` (whose `source` split they selected) or a model length.
Each tunable has a `calibration:` entry saying how to fit it. A window is a Prometheus
duration of one or more units (`90s`, `5m`, `1m30s`).

**The scale-in hold.** `hold` is a second trigger that never drives. While the pool is
stressed it asks for the endpoints the EPP sees Ready, so the HPA's scale-down waits until the
stress clears; otherwise its query is empty, which KEDA reads as 0 (`ignoreNullValues` true),
below the work rate. Stressed means, with Flow Control off, the EPP's mean requests waiting per
model server (`llm_d_epp_average_queue_size`) at `guard.waiting` or its mean KV-cache usage
(`llm_d_epp_average_kv_cache_utilization`) at `guard.kv` (the router levels both across the
pods, so each mean reaches those values only once every pod is full: traps T19 and T20); with it
on, Flow Control's queue above `guard.queue` or the pool saturation at `guard.saturation`
(`stage="effective"`, which the EPP always writes, trap T5). Its value is
`clamp_max(max(llm_d_epp_ready_endpoints), spec)`, the spec's replicas from kube-state-metrics,
under `AverageValue` with threshold 1. `ready_endpoints` counts the Ready pods the InferencePool
selects (a LeaderWorkerSet's leaders, so groups) whose metrics are under 2 s old, times the
target ports and data-parallel ranks, so a pool of several ports or ranks reads high and the
spec's cap bounds it; a pod that is not yet Ready is not counted, and a rollout surge cannot make
the hold grow the pool. The EPP writes the pool gauges every 5 s. With two or more all-active EPP
replicas, each reports the whole pool, so the hold takes `max` of the Ready count, `avg` of the
two means and `max` of the saturation; the queue is a per-replica stock and is summed.

*The stale-mean trap.* Through v1.1.0 the EPP stops updating the pool means when no endpoint has
fresh metrics, and they keep their last value, while `ready_endpoints` drops to 0 (the fix,
llm-d-router#5404, is after v1.1.0). A frozen high mean would otherwise pin the Flow-Control-off
hold. Each mean is kept only for the EPP replicas whose own `ready_endpoints` is above 0, so a
replica with no fresh endpoint leaves the average, and a pool with none holds nothing. With Flow
Control on there is no such trap: the saturation is computed every dispatch cycle, and the
detector scores a stale endpoint as saturated, which holds the pool and never grows it.

Against `benchmark/protocol/1-static-signal-analysis.md` §1.3, it is a scale-in veto:

| Property | The hold |
|---|---|
| P1-P3 proportional | Not applicable: it holds, it does not size |
| P4 type | `AverageValue`, threshold 1: the HPA computes `ceil(Ready / 1)` and the tolerance keeps it there |
| P5 bounded | Never above the EPP's Ready endpoints, never above the spec's. It cannot be a driver |
| P6 zero replicas | Empty at zero Ready endpoints, so it reads 0; the driver's `fallback` and `minReplicas` decide |
| P7 fails visibly | No value (a missing series, no EPP, or no kube-state-metrics) reads 0, harmless while the driver runs; the driver keeps `ignoreNullValues` false and its `fallback` |
| P8 lag and noise | It follows two instantaneous gauges, polled every 30 s; the scale-down window already smooths a flicker |
| P9 measures what it claims | Waiting and KV are the EPP's means of per-pod gauges, and the router keeps them level; the Flow Control queue and saturation are the router's own. Ready is the EPP's, which counts endpoints (ports and ranks), not Deployment replicas, and is capped at the spec's |
| P10 own pool | Pinned to the model's EPP job and its workload (the spec) |
| P11 router configuration | llm-d-router v1.1.0 or later; `work-rate-fc` needs the `flowControl` gate, as its knee does; usage in every response and `--enable-prompt-tokens-details` feed the work term, not the hold |

A pod that stays unready leaves the hold asking for fewer than the pool's size, and the
work rate decides as it would without it.

## What it replays

Each recommendation starts from scratch. The tool reads enough history to cover the longest
stabilization window, policy period and cooldown, with one point per HPA sync (15 s).
Range queries return every trigger and `kube_deployment_spec_replicas` at those points. The
tool then steps through the history the way the controllers do:

| Feature | Behavior |
|---|---|
| `prometheus` triggers | Read one value per point. An empty, NaN or ±Inf result is 0 when `ignoreNullValues` is true (the default) and an error when false. A query returning several series is an error |
| Several triggers without `scalingModifiers` | One HPA metric each, `ceil(value / threshold)` for `AverageValue` and `ceil(current × value / threshold)` for `Value`, and the largest wins. While a trigger fails, the HPA still scales up on the others but does not scale down |
| `scalingModifiers` | `formula` with expr-lang's arithmetic, comparisons, `&& \|\| !`, `?:`, `max min abs ceil floor round`. Then `target`, `AverageValue` and `activationTarget`. A failed trigger, or a formula without a finite value, holds the size |
| `fallback` | Applies once one trigger has failed more than `failureThreshold` reads in a row (each trigger counts its own), with `behavior` `static`, `currentReplicas`, `currentReplicasIfHigher` or `currentReplicasIfLower`. The fallback size goes through the HPA's tolerance |
| Activation, `cooldownPeriod` | When `minReplicaCount` is 0, the HPA's floor is 1 and the role goes to zero only when a successful read confirms inactivity and `cooldownPeriod` has elapsed since the last activity. A failed read holds the current size, even at zero, unless another signal calls for growth or fallback applies. The HPA still enforces replica bounds on running roles. |
| HPA tolerance | A change within the tolerance is skipped. It is set per direction, `behavior.scaleUp.tolerance` and `behavior.scaleDown.tolerance`, and defaults to 10 % |
| Stabilization windows | Scaling up uses the lowest recommendation in its window, scaling down the highest |
| Rate policies | `Pods` and `Percent` per `periodSeconds`, with `selectPolicy` `Max`, `Min` or `Disabled`. Changes the Deployment really made in the period count against the limit |
| Bounds | The result stays between `minReplicaCount` and `maxReplicaCount`. A count outside the bounds is brought back first. A need above the maximum reads "needs X but is capped at Y" |
| HPA defaults | Without `behavior`, scaling up waits 0 s and allows 4 pods or 100 % per 15 s. Scaling down waits 300 s and allows 100 % per 15 s |

These are not replayed: other trigger types, the `Utilization` metric type,
`useCachedMetrics`, `idleReplicaCount`, `initialCooldownPeriod`, paused ScaledObjects,
fallback `behavior: scalingModifiers`, and the HPA's handling of unready pods.

The replay differs from the controllers in three places:

- Scale events come from the Deployment's replica history, not from an HPA's own records.
  Without `kube_deployment_spec_replicas`, the tool assumes today's size for the whole window
  and says so.
- The HPA measures tolerance against the Deployment's status replicas. The tool uses spec
  replicas, which differ while pods are being added or removed.
- Formulas: `%` is refused, as expr-lang refuses it on KEDA's float variables. expr-lang wants
  booleans around `&& || !` and in a condition; the tool takes any number there (0 is false).

## Tests

```bash
make test-scaling-advisor     # or: cd tools/scaling-advisor && python3 -m unittest discover -s tests
```

`tests/fake_kubectl.py` stands in for kubectl. It serves one prefill/decode model and a
Prometheus behind the service proxy, which lets the CLI run end to end without a cluster.

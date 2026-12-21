# Scaling advisor: dashboard

Task 0601, second part. `scaling-advisor dashboard` serves a local web page backed by the
scaling advisor. It shows a model's scaling signals, actual and recommended replicas and GPUs,
SLO attainment and predictions, over a live or historical time range.

## Decisions

| Question | Decision |
|---|---|
| Serving | `scaling-advisor dashboard` runs a standard-library HTTP server on 127.0.0.1 with a JSON API. It serves one page of plain HTML, CSS and JavaScript with hand-drawn SVG charts. There is no build step and no CDN |
| SLOs | Inter-token latency and queueing (at the vLLM pods, and in Flow Control when it is on). Attainment is the share of requests under the threshold, read from the histograms. Time to first token has no threshold, since its target grows with the prompt: it is shown as p50, p90 and p99, next to the prompt length's |
| SLO settings | The dashboard sets each threshold and the target share. They are template parameters (`slo.queue`, `slo.itl`, `slo.attainment`), so the recommendation follows them |
| Predictions | No history. Each scaler's `flow` names the triggers for the work arriving and leaving; only their latest reads count. A surplus builds up at their difference: the prediction reports when the backlog passes what the current replicas, then the maximum, are sized for, or when a queue takes longer than the SLO to clear. Attainment is reported as it is now |

## API

All responses are JSON. An error is `{"error": "<sentence>"}` with HTTP 400 (bad input),
409 with `"needProm": true` (the cluster has no Prometheus chosen yet: `GET /api/prom`
lists the candidates) or 502 (cluster or Prometheus failure). Times are Unix seconds.

The server reads the cluster with the user's kubectl credentials. It listens on 127.0.0.1
only. It answers an `/api` call only when the call carries `X-Scaling-Advisor: 1`, its `Host` is
`127.0.0.1` or `localhost`, and its `Origin`, if any, is one of those. A POST body must be
`application/json`. Another site cannot send that header without a CORS preflight, which
the server never answers.

### `GET /api/clusters`

The kube contexts, which the page calls clusters.

```json
{"clusters": ["ctx-a", "ctx-b"], "current": "ctx-a"}
```

### `GET /api/models?cluster=C&namespace=N`

The models on the cluster (`discover.models`), in namespace `N`, or in every namespace the
user may list without it. `namespace` is where the search looked: `N`, the kube context's
namespace when the user may not list every namespace, or "" for all of them. A model is
`namespace/name`: `name` is its pods' `llm-d.ai/model` label (`label: true`), or the name
of the pool that picks its unlabelled workloads (`label: false`). `roles` names each role's
workloads, `workloads` says what runs them (`Deployments`, `LeaderWorkerSets` or
`DisaggregatedSet <name>`), and `pools` lists the InferencePools in front of it, each with
its EPP Service, the EPP Deployment when the pool came from an EPP pod, and the one role it
serves ("" for every role). `notes` says how discovery guessed.

```json
{"models": [{"namespace": "llm-d", "name": "DeepSeek-V2-Lite", "label": true,
             "roles": {"decode": ["ds-lite-decode"], "prefill": ["ds-lite-prefill"]},
             "workloads": "Deployments",
             "pools": [{"name": "ds-lite", "epp": "ds-lite-router-epp", "epp_deployment": "",
                        "role": ""}],
             "coordinators": [], "notes": []}],
 "namespace": "llm-d", "migrated": []}
```

`migrated` names the saved contexts this call rewrote: a context of this cluster and
namespace saved with an InferencePool (`pool`) now names the one model behind that pool,
its Coordinators or its name. The page reads `/api/contexts` again when it is not empty.

### `GET /api/topology?cluster=C&namespace=N&model=M`

What the model is, for the contexts dialog, and the built-in template that fits it
(`topology.py`). `workloads` is `Deployments`, `LeaderWorkerSets` or `DisaggregatedSet <name>`.
`pools` is the model's InferencePools, as `/api/models` lists them. `flowControl` is on
when any EPP that places prefill's requests runs it (decode's, without a prefill role),
null when none of their configurations can be read; `flowControlByEpp` gives each EPP's.
`routing` is `coordinator`, `proxy` (the decode pods run the routing
sidecar), `direct` (not P/D, neither of those) or `unknown` (P/D, neither of those);
`coordinators` lists the Coordinators in front of the model, `coordinator` the first, and
`eppPerRole` (with a Coordinator) whether a pool serves one role. `templates` checks each
built-in template against the
model: its roles, and the EPP metrics its triggers read against the configuration of each
EPP its roles read (`eppconfig.requirement`). `met` is null when an EPP's configuration
cannot be read; `set`
holds the parameters the check assumed (`epp.prefixProducer`, set to the EPP's one prefix
producer). `recommended` is the first template of `topology.PREFER` that meets them, "" when
none does. `use=NAME` applies a saved context's parameter values. 404 for a model the
namespace does not have.

```json
{"disaggregated": true, "workloads": "DisaggregatedSet ds-lite",
 "roles": {"prefill": [{"kind": "LeaderWorkerSet", "name": "ds-lite-5a369303-prefill",
                        "owner": "ds-lite", "size": 4, "proxy": ""}], "decode": ["..."]},
 "pools": [{"name": "ds-lite", "epp": "ds-lite-router-epp", "epp_deployment": "", "role": ""}],
 "flowControl": true, "flowControlByEpp": {"ds-lite-router-epp": true}, "flowControlNote": "...",
 "routing": "proxy", "coordinator": "", "coordinators": [], "routingNote": "...",
 "templates": {"uncached-concurrency-fc": {"met": true, "problems": [],
                                           "set": {"epp.prefixProducer": "approx-prefix-cache-producer"}},
               "queue": {"met": false, "problems": ["it scales one role, and ..."], "set": {}}},
 "recommended": "uncached-concurrency-fc", "why": "...", "caveat": "Set epp.prefixProducer=..."}
```

### `GET /api/templates`

```json
{"templates": [{"name": "uncached-concurrency", "description": "...", "source": "...",
                "model": "DeepSeek-V2-Lite", "calibrate": true,
                "parameters": {"decode.maxReplicas": "6", "slo.itl": "0.05", "...": "..."}}]}
```

### `GET /api/template?name=T`

One built-in template as written, for the Templates page without a model: placeholders stay
`${name}`. 404 for a name that is no built-in template (the page reads no file).

```json
{"name": "uncached-concurrency", "description": "...", "source": "...", "model": "DeepSeek-V2-Lite",
 "builtin": true, "roles": ["prefill", "decode"], "discovered": ["decode.selector", "..."],
 "calibration": {"required": true,
                 "parameters": [{"parameter": "prefill.knee", "default": "53628", "how": "..."}]},
 "parameters": [{"name": "prefill.knee", "default": "53628", "doc": "...", "calibrate": true}],
 "scalers": [{"name": "prefill", "role": "prefill", "min": "${prefill.minReplicas}", "max": "...",
              "formula": "...", "terms": ["..."],
              "signals": [{"name": "offered", "kind": "trigger", "says": "...", "explain": "...",
                           "query": "...", "threshold": "1",
                           "metrics": ["llm_d_epp_prefix_prompt_tokens"]}]}],
 "slos": [{"name": "itl", "says": "...", "kind": "attainment", "role": "decode",
           "histogram": "vllm:inter_token_latency_seconds", "threshold": "${slo.itl}", "optional": false}],
 "metrics": [{"name": "llm_d_epp_prefix_prompt_tokens", "component": "llm-d-router EPP",
              "kind": "histogram", "since": "v1.0.0", "means": "...", "needs": "...",
              "used": ["prefill offered"]}]}
```

A signal's `kind` is `trigger` (KEDA reads it) or `observed` (the advisor only). A metric's
`since` is the component's first release with it under that name, and `used` names each
signal (`<scaler> <signal>`), calibration query (`<scaler> calibration`) and SLO (`SLO <name>`)
that reads it.

### `POST /api/template`

The template filled in for a model, as the Templates page shows it. Body `{"cluster",
"namespace", "model", "template", "set", "use"}`, as for `/api/timeline`. It returns the `GET`
shape with the values filled in (`min`, `max`, thresholds and queries are the scalers'
own), plus:

```json
{"filled": true, "modelMismatch": false, "notes": ["..."],
 "selection": {"cluster": "kind", "namespace": "llm-d", "name": "DeepSeek-V2-Lite",
               "label": "DeepSeek-V2-Lite", "pools": ["ds-lite"],
               "epps": [{"service": "ds-lite-router-epp", "pool": "ds-lite", "role": "",
                         "job": "ds-lite-router-epp"}],
               "coordinators": [], "coordinator": ""},
 "keda": {"listed": true, "deployed": true, "inSync": false, "instanceOf": null,
          "roles": [{"scaler": "decode", "role": "decode", "workload": "Deployment ds-lite-decode",
                     "scaledobject": "ds-lite-decode", "inSync": false,
                     "diffs": ["maxReplicaCount 8 (the template says 6)"]}]},
 "scalers": [{"name": "decode", "workload": "Deployment ds-lite-decode", "replicas": 2, "ready": 2,
              "min": 2, "max": 6, "polling": 15, "cooldown": 300, "target": 1.0,
              "scaleUp": "window 0 s, Max of Pods 4 per 15 s, Percent 100 per 15 s",
              "scaleDown": "...", "fallback": {"failures": 3, "replicas": 2,
                                               "behavior": "currentReplicasIfHigher"}, "...": "..."}],
 "calibration": {"required": true, "parameters": [{"parameter": "decode.concurrency",
                 "default": "510", "value": "274", "source": "set", "how": "..."}]},
 "parameters": [{"name": "decode.maxReplicas", "value": "6", "source": "default", "default": "6",
                 "deployed": "8", "sync": "differs", "doc": "...", "calibrate": false}]}
```

`selection` is the model as `Model.summary()` describes it: `name`, `label` (its pods'
`llm-d.ai/model` label, "" when they carry none), `pools`, `epps` (each EPP's Service,
pool, the one role that pool serves, and job), `coordinators`, and `coordinator`, the one
whose pipeline is read. `modelMismatch` is true when the template was calibrated for
another model than `label`.

Each scaler also lists its KEDA and HPA `settings`, the fields the page edits:

```json
{"group": "HPA scaling up", "key": "keda.decode.scaleUp.Pods.value", "label": "Pods policy: at most, pods",
 "value": "4", "parameter": "decode.scaleUpPods", "kind": "int", "source": "default"}
```

A trigger's own fields (threshold, activation threshold, ignoreNullValues) are not in the
scaler's list: each signal carries them as its `settings`, in the same shape, with `trigger`
naming it, and the page shows them beside the query.

`parameter` names the template parameter when the field is a lone placeholder: the page sets
that parameter. Otherwise it sets `key`, a `keda.<scaler>.<field>` value (README, Templates).
`kind` is `int`, `number` or `enum:<a>,<b>,...`. `source` is a parameter's (`set`,
`deployed`, `discovered`, `default`), or `set`, `template` (written in it), `KEDA default` or
`HPA default`. Apply sends the edited values as `set`; a 400 names a value the template
refuses, and the page keeps the edits.

`keda.listed` is false when the ScaledObjects cannot be listed. `deployed` says whether one
scales any of the template's roles, and `inSync` whether every role has one and each matches
its filled-in scaler, as `check`'s keda area compares them. Out of sync, `instanceOf` names
another built-in template the ScaledObjects match, if one does. A parameter's `deployed` is
the value the ScaledObjects set where it is a lone placeholder, and `sync` is `in-sync`,
`differs` or `not-deployed` (no ScaledObject sets it on its own: no ScaledObject scales its
role, or it sits inside a formula, which `keda` compares as a whole).

### Contexts

A context names a model, its cluster and Prometheus, and a template.
`GET /api/contexts` lists the saved contexts, sorted by name. `prometheus` is the endpoint's
description, or null when the context reads its cluster's.

```json
{"contexts": [{"name": "dev", "cluster": "C", "namespace": "llm-d", "model": "DeepSeek-V2-Lite",
             "template": "uncached-concurrency", "parameters": null,
             "prometheus": "svc/monitoring/prometheus-k8s:9090"}]}
```

A context saved before models has no `model`, and the listing adds the `pool` it was
saved with, until `GET /api/models` (or the CLI's `--use`) rewrites it with the model that
pool serves.

A context also holds `parameters`, the values set for it by template (`{"uncached-concurrency":
{"decode.concurrency": "274"}}`, or null). `POST /api/contexts/parameters` with `{"name",
"template", "parameters"}` replaces one template's values (`{}` forgets them) and returns the
list; 404 when there is no context by that name. While the page shows a saved context, it
sends the context's values for the template as `set`.

`POST /api/contexts` creates or edits one: body `{"name",
"previous", "cluster", "namespace", "model", "template", "prometheus", "parameters"}`; a
context needs a cluster, a namespace and a model.
`previous` names the one being edited, so a different `name` renames it, keeping its
`parameters`; without it, a `name` that exists is a 409, and `parameters` gives a new
context its values. `prometheus` is `"default"` (the cluster's, the default), `"keep"` (the one
`previous` has, on the same cluster), a discovered candidate's `{"index"}`, or `{"url",
"token", "insecure"}`; a candidate or a URL is probed first, 502 when it does not answer.
Returns the list and `"saved": "<name>"`. `POST /api/contexts/remove` with `{"name"}` forgets one and
returns the list; 404 when there is none by that name. `POST /api/contexts/reset` restores the
factory settings: no saved context and no Prometheus chosen per cluster (a `--prom` given to
the dashboard still applies). It returns the empty list and what it forgot, as
`"removed": {"contexts": 2, "prometheus": 1}`.

`GET /api/prom`, `POST /api/prom`, `POST /api/check` and `POST /api/timeline` take an
optional `use`, a saved context's name (a query parameter for the GET, a body field
otherwise): its Prometheus, when it has one, replaces the cluster's, and `POST /api/prom`
saves the choice with the context. A `use` that does not exist is a 404; one on another
cluster, a 400.

### `GET /api/prom?cluster=C`

```json
{"selected": {"describe": "service monitoring/prometheus-k8s:9090", "source": "Prometheus CR"} ,
 "candidates": [{"index": 1, "describe": "...", "source": "..."}]}
```

`selected` is null when the cluster has no saved choice. With `&use=S`, `selected.own`
is true when the Prometheus is the context's own. With `&find=1`, `candidates` lists what
discovery finds whether or not one is selected. `candidates` is only filled when
`selected` is null (discovery is slow).

### `POST /api/prom`

Body `{"cluster": "C", "index": 2}` picks a discovered candidate, or
`{"cluster": "C", "url": "https://...", "token": true, "insecure": false}` sets a URL.
Returns the `GET` shape.

### `POST /api/check`

`scaling-advisor check` for the page. Body `{"cluster", "namespace", "model", "template",
"set"}`. Returns:

```json
{"template": "inflight", "failed": true, "warned": true, "verdict": "not compatible",
 "results": [{"area": "signals: pool", "status": "fail",
              "text": "inflight: the requests in flight across the pool reads -940, below zero: ...",
              "fix": "Find which series are negative, ..."}]}
```

`status` is `ok`, `warn` or `fail`. The page calls it once per cluster, model and
template, when one of them changes, not on each refresh; Re-check calls it again.

### `POST /api/timeline`

The dashboard's main call. Body:

```json
{"cluster": "C", "namespace": "llm-d", "model": "DeepSeek-V2-Lite", "template": "uncached-concurrency",
 "set": {"slo.itl": "0.04", "slo.queue": "0.5", "slo.attainment": "0.95"},
 "start": 1765000000, "end": null,
 "predict": {"horizon": 1800}}
```

`end: null` means now (live). `start` may be negative: seconds before `end`
(`-3600` is the last hour). The range is at most 24 hours.

Response:

```json
{
  "now": 1765003600, "start": 1765000000, "end": 1765003600, "step": 15, "live": true,
  "times": [1765000000, 1765000015, "..."],
  "model": {"cluster": "C", "namespace": "llm-d", "name": "DeepSeek-V2-Lite",
            "label": "DeepSeek-V2-Lite", "pools": ["ds-lite"],
            "epps": [{"service": "ds-lite-router-epp", "pool": "ds-lite", "role": "",
                      "job": "ds-lite-router-epp"}],
            "coordinators": [], "coordinator": "",
            "prometheus": "service monitoring/prometheus-k8s:9090"},
  "template": {"name": "uncached-concurrency", "description": "...", "model": "DeepSeek-V2-Lite"},
  "values": [{"name": "decode.concurrency", "value": "510", "source": "default", "default": "510"},
             {"name": "decode.maxReplicas", "value": "8", "source": "deployed", "default": "6"},
             {"name": "decode.selector", "value": "namespace=\"llm-d\",...", "source": "discovered", "default": null},
             {"name": "slo.itl", "value": "0.04", "source": "set", "default": "0.05"}],
  "notes": ["decode: some pods have more than one vllm series ..."],
  "slo": {
    "target": 0.95,
    "metrics": [
      {"name": "queue-prefill", "says": "prefill queueing", "threshold": 0.5, "unit": "s",
       "role": "prefill", "query": "sum by (le) (rate(vllm:request_queue_time_seconds_bucket{...}[2m]))",
       "values": [0.99, null, "..."],
       "latest": 0.97}
    ],
    "distributions": [
      {"name": "ttft", "says": "time to first token", "unit": "s", "role": "prefill",
       "query": "...",
       "quantiles": [{"q": 0.5, "values": [0.4, null, "..."], "latest": 0.5},
                     {"q": 0.9, "values": ["..."], "latest": 1.6},
                     {"q": 0.99, "values": ["..."], "latest": 4.0}]}
    ],
    "prediction": ["Inter-token latency attainment is 93 percent, below the 95 percent target."]
  },
  "roles": [
    {
      "name": "decode", "deployment": "ds-lite-decode", "min": 2, "max": 6,
      "gpusPerPod": 1, "replicas": 2, "ready": 2,
      "actual": [2, 2, "..."],
      "ready_series": [2, 2, "..."],
      "recommended": [2, 3, null, "..."],
      "need": [1.8, 2.4, null, "..."],
      "terms": [{"label": "the requests in progress", "values": [1.2, 1.4, "..."]}],
      "signals": [{"name": "conc", "says": "the requests running and waiting on decode",
                   "explain": "The requests on the decode pods, running or waiting. ...",
                   "usage": ["KEDA reads it every 15 seconds and the formula uses it for the requests in progress.", "..."],
                   "yaml": "- type: prometheus\n  name: conc\n  metadata:\n    query: |\n ...",
                   "values": [600, 610, "..."]}],
      "scaling": "minReplicaCount: 2\nmaxReplicaCount: 6\n...\n    formula: \"max(...)\"",
      "latest": {"headline": "add 1 replica: 2 → 3", "current": 2, "final": 3,
                 "reasons": ["Decode needs 3 replicas for the requests in progress, more than the current 2."]},
      "prediction": {
        "sentences": ["The requests per second reaching the router (5) exceed the requests decode finishes (3), so the surplus builds up.", "At this pace, decode needs more than its current 2 replicas in about 4 minutes, and more than its maximum of 6 replicas in about 12 minutes. From then on, the SLO is likely to be violated."],
        "times": [1765003600, 1765003660, "..."],
        "need": [2.4, 2.6, "..."],
        "terms": [{"label": "the requests in progress", "values": ["..."]}],
        "exceedsCurrentIn": 240, "exceedsMaxIn": 720, "violatesIn": 720
      }
    }
  ]
}
```

- `model` is the model as `Model.summary()` describes it (see `POST /api/template`), with
  the cluster and the Prometheus read. An icon next to the Model selector compares
  `model.label` with `template.model`, the model the template was calibrated for: green
  when they match, a warning when they differ, plain when either is empty.
- `values` lists every template value: `source` is `set`, `deployed` (read from the
  ScaledObject KEDA runs, where the template field is a lone parameter), `discovered` or
  `default`, and `default` is the template's own value, or null for a discovered one.
- `times` is the display grid: at most 720 points, all roles on the same grid, at a step that is a multiple of 15 s.
  Every per-point array has the same length as `times`. `null` is a gap.
- `actual` is the Deployment's requested replicas (`kube_deployment_spec_replicas`).
  `ready_series` is its Ready replicas.
- `recommended` is what KEDA and the HPA would set at that point, given the Deployment's
  size at that point.
- `asked` is what the signals ask for at each point, in whole replicas, before the bounds
  and the scaling behavior; `null` while a trigger is in fallback. `latest.asked` is the
  same now. `latest.bound` is `"min"` or `"max"` when that bound holds the role against the
  signals, and `latest.unbounded` what the configuration would set now without it.
  `latest.severity` is `"warning"` when the maximum leaves the role short of what the
  signals ask for, or when a missing signal leaves it unsized; null otherwise.
- Each `slo.metrics[]` entry has `diagnosis`: null when attainment met the target over the
  range, else `{"seconds", "now", "summary", "causes": [{"cause", "seconds", "now",
  "title", "text", "set", "last"}]}`. `last` is when the cause last held; the summary
  and each past cause give that time, and the summary says so when no work arrives at
  the role now. `cause` is `signals`, `cold-start`, `not-applied`, `capped`,
  `window`, `rate` or `capacity`; causes are ranked with the one now first, then by time.
- `deployed` is the role's ScaledObject on the cluster against the template, or null when
  the page cannot list ScaledObjects: `{"name", "matches", "diffs"}`, with `name` null when
  none targets the role's Deployment. When it differs and the advisor can replay it, it
  adds `recommended` and `asked` on the same grid, its `min` and `max`, and `latest`
  (`headline`, `reasons`, `final`, `severity`).
- `advice` lists tuning recommendations from the decision and attainment now (empty in a
  historical range), each
  `{"kind", "category", "title", "text", "set"}`. `kind` is `lower-min`, `raise-max`,
  `scale-up-window`, `scale-up-step`, `scale-down-window` or `capacity`; `category` is
  `Bounds`, `Scaling up`, `Scaling down` or `Capacity`. `set` is the override that tries
  it, or null when the setting is not a lone template parameter. The README lists when
  each applies.
- `need` is what the signals ask for, in replicas, before bounds and behavior: the
  formula's value over its target. `terms` gives each argument of the formula's outer
  `max()` in the same unit. Without `scalingModifiers`, each trigger is a term.
- `queries` gives the kube-state-metrics queries behind `actual` (`requested`) and
  `ready_series` (`ready`); `formula` is the scaler's `scalingModifiers` formula, empty
  without one. Each signal's `query` and each SLO metric's `query` are the PromQL behind
  them. The page shows them by each chart's title.
- `signals` are the raw trigger reads, in their own units. `explain` is the template's
  description of the signal (empty when it has none), `usage` says how KEDA uses it (the
  formula terms it feeds, what a missing value does, whether predictions hold it), and
  `yaml` is the trigger as a ScaledObject spells it, with the model's values filled in.
  `scaling` is the ScaledObject's bounds, fallback and `scalingModifiers`, as YAML.
- `prediction` is present only in live mode. Its `times` start at `now`; `need` is the
  backlog's projection in replicas when the flow has one, and `terms` is empty.
  `violatesIn` is when the SLO is likely to be violated: past the maximum, or when the
  queue takes longer than the flow's `wait` to clear. `exceedsCurrentIn` and
  `exceedsMaxIn` are seconds from now, or null when the projection stays under them
  within the horizon.
- GPUs are replicas × `gpusPerPod` (the sum of the pod template's `*/gpu` resource limits).

The server keeps each model's discovery in memory for 10 minutes, keyed by cluster,
namespace, model, the template's roles, any `<role>.deployment` in `set` and the
Prometheus. The Deployments' replicas
are re-read on each call. The client sends `slo.*` entries only when the template has
those parameters, because the server refuses a `set` entry the template does not use.

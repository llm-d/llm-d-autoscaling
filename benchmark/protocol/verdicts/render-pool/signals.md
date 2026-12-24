# Static signal analysis: render pool

Step 1 of the [evaluation protocol](../../README.md) for
[#1560](https://github.com/llm-d/llm-d-autoscaling/issues/1560): which metric of
a `vllm launch render` pod can size the pool that tokenizes prompts for the
router? The pool has no ScaledObject yet, so this page judges candidate signals,
not a configuration. The properties P1-P11 are defined in
[step 1](../../1-static-signal-analysis.md) §1.2.

| | |
|---|---|
| Pool | the tokenizer pool of llm-d's precise-prefix-cache-routing guide, `guides/precise-prefix-cache-routing/tokenizer` at `llm-d/llm-d@5780cdf2`: 2 pods with 4 render workers each, 2 CPUs requested, limit 4 |
| vLLM | `v0.35.0` (`4cc0dd4`) for the source and the ramp. The guide deploys `v0.34.0` |
| Candidates | the two metrics of #1560, and the sum of the second one |
| Date | 2026-12-24 |

- **Cores used** (`process_cpu_seconds_total`) can size the pool. The target has
  to be a share of what the render workers can use. A share of the CPU limit may
  be out of reach: with one worker the process stopped at 1.2 cores.
- **A latency quantile** (`http_request_duration_seconds_bucket`) cannot size
  it. The quantile is flat until the workers are busy, and it cannot read more
  than 1 s.
- **Renders in progress** (`http_request_duration_seconds_sum`) shows what cores
  used cannot: how many renders wait. It has no upper bound under overload, so
  it is an alarm next to the first signal.

## Candidates

```promql
# Cores used (AverageValue)
sum(rate(process_cpu_seconds_total{namespace="<NAMESPACE>",pod=~"<POOL>-.*"}[2m]))

# Latency quantile (Value)
histogram_quantile(0.99, sum by (le) (rate(http_request_duration_seconds_bucket{namespace="<NAMESPACE>",pod=~"<POOL>-.*",handler=~"/v1/.+/render"}[2m])))

# Renders in progress (AverageValue)
sum(rate(http_request_duration_seconds_sum{namespace="<NAMESPACE>",pod=~"<POOL>-.*",handler=~"/v1/.+/render"}[2m]))
```

What they count (source: `vllm-project/vllm@4cc0dd4`):

- `process_cpu_seconds_total` is the CPU time of the whole process:
  tokenization and chat templates on the worker threads, HTTP and JSON on the
  event loop. This is work done, not work offered. Kind: capped saturation.
- `http_request_duration_seconds` comes from prometheus-fastapi-instrumentator
  with its default buckets, 0.1, 0.5 and 1 s
  (`vllm/entrypoints/serve/instrumentator/metrics.py#L64`). The time starts when
  the request reaches the server and ends with the last byte of the response,
  when all series are written. It includes the wait for one of the
  `--renderer-num-workers` threads (`vllm/renderers/base.py#L179`). The quantile
  is a latency outcome.
- `rate()` of the sum is renders finished per second × their mean time in the
  server. By Little's law that is the mean number of renders in progress,
  waiting ones included.

## Ramp

[`ramp.py`](signals/ramp.py) against `vllm launch render Qwen/Qwen3-0.6B`, with
prompts of about 20,800 tokens. Each client sends its next request when the last
one ends. 12 s and one run per row. The clients ran on the same 2 cores as the
server, so only the differences between rows mean something. One run is rough: a
full server with one worker did 39.9 to 50.3 renders/s.

| Workers | Clients | Renders/s | p50 ms | p99 ms | Cores used | Renders in progress |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 34.9 | 28 | 40 | 0.97 | 1.0 |
| 1 | 2 | 37.4 | 60 | 68 | 1.19 | 2.0 |
| 1 | 8 | 50.3 | 146 | 244 | 1.24 | 7.9 |
| 1 | 16 | 39.9 | 432 | 562 | 1.19 | 15.8 |
| 1 | 32 | 47.7 | 610 | 1062 | 1.23 | 31.2 |
| 2 | 1 | 36.4 | 26 | 40 | 0.97 | 1.0 |
| 2 | 2 | 55.5 | 34 | 59 | 1.58 | 1.9 |
| 2 | 8 | 68.5 | 114 | 164 | 1.86 | 7.7 |
| 2 | 16 | 70.7 | 225 | 283 | 1.88 | 15.6 |
| 2 | 32 | 74.0 | 421 | 537 | 1.87 | 31.2 |

- A render took 25 to 32 ms of CPU in every row, however many others waited.
- One worker kept the process at 1.2 cores: the worker thread and the event
  loop. Two workers filled the machine.
- A second worker brought what a second core did not in #1560: with 32 clients,
  74.0 renders/s instead of 47.7, and half the p99. vLLM's default was one worker
  up to `v0.34.0` and is four in `v0.35.0`.
- The ramp does not explain why the pod of #1560 stayed at 0.6 cores.

## Properties

| Property | Cores used | Latency quantile | Renders in progress | Tag |
|---|---|---|---|---|
| P1 proportional | pass: the CPU time of a render depends on its prompt, not on the queue. With two workers, from 1 to 8 clients, renders/s rose 1.88 times and cores 1.92 times (`ε` = 1.03) | fail: flat, then as steep as the queue. With one worker p99 rose from 40 to 1,062 ms while renders/s rose 1.4 times | fail: it includes the wait. For one worker the M/D/1 example of the [how-to](../../1-per-trigger-how-to.md) applies, `ε` = 1.31, 2.47 and 8.29 | source, ramp. Below half load: needs measurement |
| P2 coupled to actuation | pass: the same work, spread over more pods | fail: a quantile does not fall in proportion to the pods | fail past saturation: a new pod drains the queue, and the total falls | source |
| P3 fixed busyness | pass for text: a render of any length keeps one worker busy. Fail for images: vLLM preprocesses them one at a time on a thread of their own (`base.py#L184`), so a pod can be full while its workers are idle | fail: render time grows with the prompt | as cores used: a pod is full when it has as many renders as workers | source |
| P4 metric type | pass: `sum` under `AverageValue` | pass: quantile under `Value` | pass: `sum` under `AverageValue` | config |
| P5 bounds | capped by the workers, or by the CPU limit if that is lower. Pass if the target is below ceiling / 1.1 | capped at 1 s, the last finite bucket, and coarse below it: if every render takes 0.1 to 0.5 s, the 0.99 quantile reads 0.496 s. With 8 clients and one worker the real p99 was 244 ms | no upper bound: 31.2 with 32 clients. `maxReplicaCount` and `behavior` have to limit it | source, ramp |
| P6 zero replicas | fail: the pods write the series. No effect while `minReplicaCount` is at least 1 | the same | the same | source |
| P7 fails visibly | pass with `ignoreNullValues: "false"` and a `fallback`: every running pod writes the series | fail: the `handler` series start with the first render, so with that setting a new pool without traffic looks like an outage | as the quantile | source |
| P8 lag | open: no PodMonitor of the guide selects these pods, so there is no scrape interval yet | the same | the same | config |
| P9 measures what it claims | pass below the ceiling. Above it, supply and not demand | pass as an outcome | pass as an alarm | source |
| P10 own pool | needs the `pod` pin: the Go and Python clients export this metric for every process | needs the `pod` pin, and every render path (below) | as the quantile | source |
| P11 router configuration | the pool gets renders only if the `token-producer` uses it (`vllm.url`). Its default backend estimates tokens (trap T18) | the same | the same | config |

**Failure case (P5, cores used):** ten pods with one worker each, a CPU limit of
2 and a target of 70 % of that limit, 1.4 cores. A full pod reads 1.24, so ten
full pods ask for `ceil(10 × 1.24 / 1.4) = 9`. The pool shrinks while renders
wait.

**Failure case (P10, the handler):** #1560 selects
`handler="/v1/completions/render"`. The router renders chat, messages and
responses requests on other paths
(`llm-d/llm-d-router@16d145f3:pkg/epp/framework/plugins/requesthandling/dataproducer/tokenizer/vllm_http.go#L56-L59`),
so with chat traffic the query is empty, and KEDA reads 0 (trap T7).

## Combination

For the KEDA variant of #1560, not run yet:

- **Driver:** cores used, target 0.7 × the ceiling of one pod. That is 2.8 cores
  for the guide's pod, if its four workers do reach the limit of 4. §1.3 calls a
  capped signal a guard. This one passes P1 to P4 up to its ceiling, and a pool on
  target runs below it. A full pool asks for at most 1.43 times its pods, so a
  large step takes several rounds.
- **Alarm:** renders in progress, target = the workers per pod. A full pool
  without a queue then asks for the pods it has, so the alarm decides only when
  more than 1.43 renders per worker are in progress.
- **If that is too slow:** arrivals at the router × CPU time per render are the
  cores that the load needs, without a ceiling. The ramp supports the second
  factor. With flow control on, arrivals overstate the load while requests
  queue: the router renders after admission
  (`llm-d/llm-d-router@16d145f3:pkg/epp/requestcontrol/director.go#L392-L438`).

```promql
sum(rate(llm_d_epp_fairness_id_resolved_total{namespace="<NAMESPACE>",inference_pool="<INFERENCEPOOL>"}[2m]))
  * sum(rate(process_cpu_seconds_total{namespace="<NAMESPACE>",pod=~"<POOL>-.*"}[2m]))
  / (sum(rate(http_requests_total{namespace="<NAMESPACE>",pod=~"<POOL>-.*",handler=~"/v1/.+/render"}[2m])) > 0)
```

A new pod may stay idle at first, whatever the trigger: the router keeps its
connections to the pool's Service open, and a pod gets renders only from new
ones (`tokenizer/service.yaml#L6-L8` in the guide).

## Needs measurement

1. A ramp with a fixed arrival rate at 20, 50, 80 and 95 % of a pod's capacity,
   with the clients on other cores. One client without think time keeps a worker
   busy, so the ramp above has no row below half load. Needed by P1.
2. The cores that a pod of the guide reaches with four workers. Needed by P5, for
   the target.
3. Chat requests with a long history, and short prompts. The chat template is
   Python code that holds the interpreter lock, so more workers may not use more
   cores there. Needed by P3 and P5.
4. The cold start of a pod, and how long it gets no renders after that. Needed by
   P2 and P8.

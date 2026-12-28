# Static signal analysis: optimized-baseline/npd-fcon

Step 1 of the [evaluation protocol](../../README.md), produced with the
`static-signal-analysis` skill. The properties P1-P11 are defined in
[step 1](../../1-static-signal-analysis.md) §1.2. Router paths are at
`llm-d/llm-d-router@b9393d1a` (`v1.0.0`); vLLM paths at
`vllm-project/vllm@v0.31.0`. Findings that are the same as in
[`npd-fcoff.md`](npd-fcoff.md) are cited, not repeated.

| | |
|---|---|
| Scenario | `benchmark/config/scenarios/staging/optimized-baseline/npd-fcon.yaml` |
| Backend overlay | `benchmark/config/cluster-configs/ocp/vllm-npd.yaml` |
| Rendered with | `llmdbenchmark standup --dry-run`, session `villardl-20261222-133156-925` (`plan/optimized-baseline/27_keda-scaledobjects.yaml`, `12_router-values.yaml`); the llm-d-benchmark commit is not recorded in the plan (`tool_version: 1.0.0`) |
| Load | The npd-fcoff workloads (scenario `:340-342`): `stair.yaml.in` replaying `gpu-stair`, open loop, Poisson, `q` = 0.8 to 4.0 req/s in 300 s stages, ISL 8192, OSL 128, no prefix reuse, client `request_timeout: 60` (`stair.yaml.in:22`). `λ_in` = 6,554 to 32,768 tokens/s, `λ_out` = 102 to 512 tokens/s. Also read against `gpu-overload-hard` and bursts |
| Date | 2026-12-22 |
| Verdict | **Accepted with conditions** |

Accepted with conditions. The trigger is an offered work rate. With flow
control on, the EPP holds no request outside `EnqueueAndWait`, so the arrival
count is exactly "exits + growth of the queue". The query uses that identity,
which makes it proportional and lets it scale from zero (P1, P4, P6 pass from
the source). The `clamp_min(…, 0)` on the queue term breaks the identity: a
request that queues in one window and leaves in a later one is counted twice,
so after every backlog the trigger reads high (P9 fails). The conditions
carried over from npd-fcoff still hold: an unmeasured threshold (P3), no
visible failure (P7), the idle-edge ratio blow-up (P8), and vLLM selectors
that pin only the namespace (P10). Two conditions are specific to flow
control. First, the FC TTL and the client timeout are both 60 s, so under
heavy overload vLLM serves requests that the client then aborts, and `L̄_p`
explodes; the reference run measured 72,000 against 8,192 (P5, P9). Second,
the knee behind 14,938 was measured on a different EPP version and context
length (P3). Predicted behavior: replicas step at `ceil(ν / 14,938)` on the
staircase, scale-from-zero would work, and a pod is added after a burst
that the pool already absorbed.

## Deployed versions

| Component | Version | Source of the version |
|---|---|---|
| EPP | `ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0` (`b9393d1a`) | `12_router-values.yaml:16-20` |
| Router chart | `llm-d-router-standalone` `v1.0.0`, release `qwen-qwe-bff593d3-qwen3-8b-router` | `10_helmfile-main.yaml:26-29` |
| EPP configuration | `npd-fcon-plugins.yaml`: `featureGates: [flowControl]`, `defaultRequestTTL: 60s`, `noEndpointRequestTTL: 60s`; queue, kv-cache-utilization and prefix-cache scorers (2/2/3), `metrics-data-source`, `core-metrics-extractor`. No `saturationDetector`, no band limits, `epp.replicas: 1` | `12_router-values.yaml:21-50` |
| Loader additions (T18) | `utilization-detector` (defaults: queue 5, KV 0.8, headroom 0, staleness 200 ms, `stalenessPolicy: saturated`), appended as a filter to profile `default`; `approx-prefix-cache-producer` (required by `prefix-cache-scorer`); `token-producer` (required by that producer); static usage-limit policy (ceiling 1.0). No `inflight-load-producer` (the detector only declares it `Optional`, so it is not created), no `concurrency-detector` | `pkg/epp/config/loader/defaults.go#L281-L310`, `#L234-L235`; `prefix/plugin.go#L128-L131`; `approximateprefix/plugin.go#L136-L139`; `utilization/detector.go#L131-L135`; `pkg/epp/datalayer/data_graph.go#L98-L105` (only `Required` keys get default producers) |
| vLLM | `docker.io/vllm/vllm-openai:v0.31.0@sha256:a4a4c043…`, `--max-model-len 32768`, `--max-num-seqs 128` | `13_ms-values.yaml:151`, `:112-113`, `:168-170` |
| KEDA | 2.20 or later, not pinned | `benchmark/README.md`; T7 *unverified* |
| Prometheus | Thanos Querier, bearer auth; EPP ServiceMonitor and vLLM PodMonitor at 5 s | `27_keda-scaledobjects.yaml:24-25`; `12_router-values.yaml:77-78`; `18_podmonitor.yaml:15` |

## ScaledObject `qwen-qwe-bff593d3-qwen3-8b-npd-fcon`

- `minReplicaCount: 1`, `maxReplicaCount: 6` (`27_keda-scaledobjects.yaml:15-16`).
- `pollingInterval`: not rendered, KEDA default 30 s.
- `behavior`: scale-up window 0 s, +1 pod per 180 s; scale-down window 300 s, -1 pod per 300 s (`:45-59`).
- No `fallback`, no `ignoreNullValues` (default `true`, T7).

### Trigger `epp-offered-work-rate`

```promql
(
  (sum(rate(llm_d_epp_flow_control_requests_total{namespace="bench",
                                                   inference_pool="qwen-qwe-bff593d3-qwen3-8b-router"}[1m])) or vector(0))
  + (clamp_min(sum(deriv(llm_d_epp_flow_control_queue_size{namespace="bench",
                                                            inference_pool="qwen-qwe-bff593d3-qwen3-8b-router"}[1m])), 0) or vector(0))
)
*
(
  ((sum(rate(vllm:prefix_cache_queries_total{namespace="bench"}[1m]))
    / clamp_min(sum(rate(vllm:request_success_total{namespace="bench"}[1m])), 0.001)
   ) or vector(8192))
  + 3.3 *
  ((sum(rate(vllm:generation_tokens_total{namespace="bench"}[1m]))
    / clamp_min(sum(rate(vllm:request_success_total{namespace="bench"}[1m])), 0.001)
   ) or vector(128))
)
```

`metricType: AverageValue`, `threshold: "14938"`, `activationThreshold: "0"`
(`27_keda-scaledobjects.yaml:20`, `:26-44`).

The query is `ν = (E' + max(Q', 0)) × (L̄_p + 3.3 × L̄_out)`, where `E'` is the exit rate and `Q'` the queue's slope.

- **What it counts:**
  - `E`, `llm_d_epp_flow_control_requests_total{outcome, priority, inference_pool}`: a counter, incremented once per request as `EnqueueAndWait` returns, for every outcome: `Dispatched`, `Rejected{Capacity,NoEndpoints,Other}`, `Evicted{TTL,NoEndpoints,ContextCancelled,Other}` (`pkg/epp/flowcontrol/controller/controller.go#L319`; outcomes `pkg/epp/flowcontrol/types/outcomes.go#L38-L95`). `Admit` calls `EnqueueAndWait` only when the gate is on (`cmd/epp/runner/runner.go#L1092-L1095`, `#L1128-L1130`; `pkg/epp/requestcontrol/admission.go#L203`). It runs after model rewrite, objective lookup and request-header processors (`director.go#L213-L264`), so requests that fail those steps are not counted (as in T8). `source`.
  - `Q`, `llm_d_epp_flow_control_queue_size{fairness_id, priority, inference_pool, model_name, target_model_name}`: a gauge, `Inc` on entry to `EnqueueAndWait` and `Dec` in its `defer` (`controller.go#L254-L262`), so the decrement follows the counter's increment in the same call. `Q` is the number of requests inside `EnqueueAndWait`: in distribution, queued, or being dispatched. It does not include requests already sent to vLLM, which return at dispatch (`admission.go#L203-L206`). Series are never deleted, except by `Reset()` in tests (`pkg/epp/metrics/metrics.go#L137`). `source`.
  - **Conservation.** Both are written by the same process on the same call, so for each EPP replica `arrivals(t) = E(t) + Q(t)` holds exactly. With `epp.replicas: 1` there is one writer. With more replicas each sees its own requests, and `sum` over replicas still conserves. An EPP restart resets both: `rate` handles the counter reset, and the gauge's drop to 0 makes the slope negative once. `source` / `config`.
  - **`inference_pool` value.** It is `opts.PoolName` (`runner.go#L1128-L1130`), the `--pool-name {{ .Release.Name }}` flag (`config/charts/routerlib/templates/_deployment.yaml#L114-L115`), used because `inferencePool.create` defaults to `true` (`routerlib/values.yaml#L220-L221`; not overridden in `12_router-values.yaml:69-70`). The release is `qwen-qwe-bff593d3-qwen3-8b-router` (`10_helmfile-main.yaml:26`), which equals the rendered selector. `source` / `config`.
  - `L̄_p`, `L̄_out`: as in `npd-fcoff.md` (What it counts). They are completion-side means: `prefix_cache_queries` counts at engine admission (`vllm/v1/metrics/loggers.py#L1052-L1054`), `generation_tokens` per step (`#L1134-L1136`), and `request_success` per finished request (`#L1153-L1156`). Aborts are not counted in `request_success`. With flow control on, requests that are evicted or rejected in the EPP never reach vLLM, so they do not appear in any of the three. `source`.
- **Kind:** offered work rate, counted at the router before its queue (§1.3). **Role it can play:** driver. **Role it plays here:** driver, the only trigger.

| Property | Result | Evidence | Tag |
|---|---|---|---|
| P1 proportional | pass | By conservation, `E' + Q'` is the arrival rate at any load, including past capacity: below saturation a request leaves `EnqueueAndWait` within a dispatch cycle (1 ms ticker, `processor.go#L236`), so `Q ≈ 0` and `E'` is the arrival rate. While the queue grows, `E' = μ` and `Q' = λ − μ`. At steady overload, TTL evictions are exits and `Q' = 0`. At a fixed mix, `ν = q × 8,614.4`. Staircase: 6,892 / 13,783 / 20,675 / 27,566 / 34,458 → desired 1 / 1 / 2 / 2 / 3 | source |
| P2 coupled to actuation | pass at steady state; transient noted under P9 | Arrivals do not depend on `R` (open loop). A scale-up that drains a backlog raises `E'` above `λ` for the drain, and the clamp keeps it there (P9). In the cold-start case (1 pod at 3.2 req/s, backlog ≈ 43, drained by the second pod in `43 / (4.96 − 3.2) = 24 s`) that reading falls inside the 180 s scale-up period, so the policy masks it | source / config |
| P3 target means a fixed busyness | fail as shipped; pass with a threshold measured on this plant | `14,938 = 0.70 × 21,339`. The reference FC-on knee was measured on EPP **v0.11.0**, `--max-model-len 16384` and `noEndpointRequestTTL 240s`. The deployed plant has v1.0.0, 32768 and 60 s, and the scenario's header (`:57-58`) says 32768, which is wrong for that knee. On this overlay the FC-off knee came out at 18,331, `18,331 / 20,884 = 0.878` of the reference value (`workloads/npd-fcoff/README.md:238`). If the FC-on knee scales the same way, `21,339 × 0.878 = 18,730` and `14,938 / 18,730 = 0.80`, leaving 25 % spare, not 43 %. Under flow control the knee is where the detector stops dispatch (mean over pods of `max(waiting / 5, kv / 0.8) ≥ 1.0`, `utilization/detector.go#L216-L220`, ceiling 1.0, `processor.go#L513-L538`) or where vLLM's TTFT crosses the SLO, whichever comes first. On pd-fcon the gate came first (42k vs 49k tok/s). On npd, the FC-on knee was 2 % above FC-off, so there the gate did not bind first. The knee must use client-side TTFT, or `llm_d_epp_request_ttft_seconds`, not vLLM's (T10). Mix and hit-rate caveats as in npd-fcoff P3 | config / measure |
| P4 metric type matches aggregation | pass | `sum(rate)` + `sum(deriv)` are extensive, and the ratios are intensive constants. `AverageValue` (`:20`) | config |
| P5 bounded the right way | pass, with overshoot noted | Not capped, not integrating: `Q'` returns to 0 once TTL evictions balance the growth. **Ratio explosion:** the FC TTL (60 s) equals the client timeout (60 s, `stair.yaml.in:22`, `overload.yaml.in:23`). A request whose queue wait approaches 60 s is dispatched, admitted by vLLM (counted in `prefix_cache_queries`), then aborted by the client (not counted in `request_success`). Queue wait is `Q / μ`. It reaches 60 s only past `2 × μ_R` for over a minute: at overload `λ = 2μ` the queue grows at `μ`, so the wait is `t`. Measured: `L̄_p ≈ 72,000`, trigger 1.8 × 10⁹, at 5.5 × knee. At `gpu-overload-hard` (16 req/s on 3 pods, `16 / 7.44 = 2.15×`) it pins at 6, where need is 10: harmless. A 2× burst lasting over 60 s at 2 pods, where the need is 4, asks for 6 | source / config |
| P6 defined at zero replicas | pass (`minReplicaCount: 1`), and it would pass at 0 | At `R = 0` requests queue under `noEndpointRequestTTL` (`processor.go#L320-L322`, `#L784-L790`). `Q` grows at `λ`, so `Q' = λ` within one or two scrapes and the vLLM ratios fall back to 8192/128: `ν = λ × 8,614.4 > 0`. After 60 s the TTL evictions (`EvictedNoEndpoints`) are exits, `Q'` falls to 0 and `E' = λ`, continuously. The reference's D2-only law stayed at 0 for 255 s (cold start); the `Q'` term removes that deadlock | source |
| P7 fails visibly | fail | Same as npd-fcoff P7: `or vector(0)` on both EPP terms, no `fallback`, `ignoreNullValues` default. An EPP scrape outage reads `ν = 0`, and the pool drains one pod per 300 s | config |
| P8 bounded lag and noise | lag marginal; noise fail at 1-2 replicas; fail at the idle edge | **Lag** `5 + 30 + 30 = 65 s`, as in npd-fcoff. **Poisson noise** at one pod on the threshold: `q = 14,938 / 8,614.4 = 1.73 req/s`, 104 per window, `1 / √104 = 9.8 %`, equal to the tolerance. **`deriv` noise**: below saturation `Q ≈ 0` at every scrape, so there is none. Near the gate, with 12 samples 5 s apart, `σ_slope = σ_Q / √(25 × 143) = σ_Q / 59.8`. For `σ_Q = 5` requests that is 0.084 req/s, and the clamp's bias `0.4 σ = 0.033 req/s` adds `0.033 × 8,614 = 288` work tok/s, 1.9 % of the threshold. **Idle edge:** the `clamp_min(…, 0.001)` denominators, as in npd-fcoff P8 (three requests after a minute idle read ≈ 20,480, desired 2) | config / source / measure |
| P9 measures what it claims | **fail** | The scenario claims `arrivals = exits + growth` and that "a draining queue (negative slope) is already counted as exits, hence the clamp" (`npd-fcon.yaml:43-45`). The identity is exact, so a draining queue's negative slope is exactly what cancels the drained requests' second count in `E'`. Clamped, every request that enters the queue in one window and leaves in a later one is counted twice: by `Q' > 0` on entry and by `E'` on exit. The reading exceeds arrivals by `(backlog drained in the window) / 60 s`. Traps: **T8** worked around (the dispatch-side `request_total` is not read). **T4/T20**: no vLLM queue series are read. **T10**: matters for P3's knee, not for the query. **T15**: the EPP terms pin `inference_pool`. **T7** unverified. Also the FC-specific abort bias under P5, and npd-fcoff's P9 (a) prefix caching and (c) abort bias | source |
| P10 selects its own pool | fail on N1 (vLLM terms) | EPP terms pin `namespace` and `inference_pool="<idLabel>-router"`: pass on N1 and N2. N3 does not apply (no prefill). N4: one PodMonitor at 5 s (`18_podmonitor.yaml`, and the chart's is off, scenario `:231-233`), and a duplicate would cancel in the ratios anyway. The four vLLM selectors pin `namespace` only (`:35-41`), so a second model in `bench` mixes its lengths into `L̄`. This pool at 2 req/s of 8192:128, a neighbour at 20 req/s of 128:512: `L̄_p = (2 × 8,192 + 20 × 128) / 22 = 861`, `L̄_out = (2 × 128 + 20 × 512) / 22 = 477`, `ν = 2 × (861 + 3.3 × 477) = 4,870`, desired 1. The true `ν = 17,229` needs 2 | config |
| P11 matches the router's configuration | pass | The `flowControl` gate is on (`12_router-values.yaml:26-27`), so `flow_control_*` is written (T18), by one EPP, with one writer per series. Effective set as in Deployed versions: `utilization-detector` (filter plus gate), no `concurrency-detector` (T20 does not apply), no `inflight-load-producer` (so the detector has no scrape-lag compensation and dispatch can overshoot the gate between 50 ms metric refreshes). The query reads no series a plugin parameter changes. Under `stalenessPolicy: saturated` (T9), stale vLLM metrics make saturation 1.0 and stop dispatch (`detector.go#L203-L211`). The excess then queues and is still counted, so the trigger stays honest, though stale pods slow the drain | source / config |

**Failure cases:**

- **P9, burst absorbed without scaling.** 2 pods (`μ = 2 × 2.48 = 4.96` req/s at the reference knee), base `λ = 2.6` (`ν = 22,397`, desired 2), a 20 s burst at 8 req/s. The backlog is `(8 − 4.96) × 20 = 61`, drained at `4.96 − 2.6 = 2.36 /s` in 26 s. In the minute after the burst, true arrivals are 2.6 req/s. The query reads `E' = (2.6 × 60 + 61) / 60 = 3.61`, `Q'` clamped to 0, `ν = 3.61 × 8,614.4 = 31,120`, desired `ceil(2.08) = 3`. The burst itself was counted once already by `Q' > 0`. With scale-up window 0 and no recent scale event, a third pod is added and held at least 600 s.
- **P10, neighbour in the namespace.** See the row: desired 1 where 2 are needed.
- **P5/P9, FC-specific abort inflation.** `gpu-overload-hard`, or any 2× overload over 60 s: `L̄_p` rises toward the reference's 72,000, and the trigger pins at `maxReplicaCount`. It is harmless when the need is above the cap, and over-provisions otherwise.
- **P7, P8 (idle edge), P3:** as in [`npd-fcoff.md`](npd-fcoff.md) (Failure cases), with threshold 14,938.

## Combination

- **Driver in normal operation:** `epp-offered-work-rate`, the only trigger.
- **Who decides where:** the one trigger, everywhere. No KV guard. Flow control's gate keeps vLLM below `waiting = 5` / `KV = 0.8` on average, so overload shows in `Q`, and the trigger counts it.
- **Scale-in:** driven by `ν` falling. A drained backlog holds `ν` high for up to one window, which delays scale-in by ≤ 60 s; the 300 s window dwarfs that. It goes below need on an EPP outage (P7) or a neighbour's short-request traffic (P10).
- **behavior and bounds:** as in npd-fcoff. +1 pod per 180 s masks the P9 over-read that follows a scale-up, but not one after a burst at a fixed size. `maxReplicaCount: 6` bounds the P5 explosion.
- **Router configuration:** one EPP, one ScaledObject. No plugin was added for this trigger, so nothing changes another trigger's series.
- **Isolation:** the name and target carry `${model.idLabel}` (`:5`, `:14`): pass T17. The EPP terms select this stack's pool. The vLLM terms do not (N1, P10).

**Predicted behavior:** at low load, one replica. On the staircase, `ceil(ν / 14,938)` about 65 s plus a cold start after each step, with sub-knee requests dispatched at once (`Q ≈ 0`). Past capacity, the excess waits up to 60 s in the router and is counted on arrival. After heavy overload `L̄_p` inflates, and the pool pins at 6. At constant load it is stable from 3 pods up. At 1-2 pods, Poisson noise and every absorbed burst can add a pod.

## Needs measurement

1. This plant's FC-on knee in work tok/s (client-side or `llm_d_epp_request_ttft_seconds` TTFT ≤ 1 s, A = 0.95, EPP v1.0.0, `--max-model-len 32768`), and whether the detector's gate (`flow_control_pool_saturation{stage="effective"} ≥ 1`) binds before vLLM's TTFT crossing; needed by P3.
2. `count by (job, inference_pool) (llm_d_epp_flow_control_queue_size{namespace="bench"})` and the same for `_requests_total`: one EPP, `inference_pool="qwen-qwe-bff593d3-qwen3-8b-router"`; needed by P10, P11.
3. `rate(E) + deriv(Q)` against client-sent req/s across a 20 s 2× burst, clamped and unclamped, and the same with `delta(Q[1m]) / 60`; needed by P9 and the fix choice.
4. `σ_Q` of `flow_control_queue_size` at constant load at 0.9 × and 1.1 × the gate; needed by P8 (`deriv` noise).
5. `L̄_p` during `gpu-overload-hard` with the FC TTL at 60 s and at 30 s (below the client's 60 s timeout); needed by P5/P9.
6. As in npd-fcoff: knee for two mixes and hit rates, Poisson swing at 1-2 pods, the idle-edge reading, cold start; needed by P3, P8.

## Fixes

| Fails | Fix | Effect |
|---|---|---|
| trigger, P9 (clamp double-counts) | Clamp the sum, not the slope, and take the growth as `delta()` so both terms extrapolate over the same samples: <pre>clamp_min(&#10;  (sum(rate(llm_d_epp_flow_control_requests_total{namespace="${namespace.name}",inference_pool="${model.idLabel}-router"}[1m])) or vector(0))&#10;  + ((sum(delta(llm_d_epp_flow_control_queue_size{namespace="${namespace.name}",inference_pool="${model.idLabel}-router"}[1m])) / 60) or vector(0)),&#10;0)</pre> (the advisor's `flowrate.arrivals()` form, plus the outer clamp) | Reads arrivals during a drain: in the burst case, `(156 + 61 − 61) / 60 = 2.6` req/s, desired 2. The outer clamp only guards rounding and an EPP restart's gauge drop |
| trigger, P10 (N1) | Pin the vLLM pods in all four selectors: `{namespace="${namespace.name}",pod=~"${model.idLabel}-decode-[0-9a-z]+-[0-9a-z]{5}"}` | A neighbour in the namespace no longer changes `L̄` |
| trigger, P5/P9 (abort inflation under FC) | Set `flowControl.defaultRequestTTL` below the client timeout minus one request's service time (for example `30s` with the 60 s client), and bound the means: `clamp_max(<L̄_p ratio>, ${model.maxModelLen})`, `clamp_max(<L̄_out ratio>, ${model.maxModelLen})` | The router sheds before the client gives up, so vLLM does not serve abandoned requests, and the explosion is capped at `λ × 32,768 × 4.3` |
| trigger, P3 | Fail standup until `npdFcon.thresholdWork` is set from a knee measured on this overlay with FC on (measurement 1), and correct the header's `--max-model-len 32768` for the reference FC-on knee to 16384 | The target becomes 0.70 of this plant's capacity under the gate |
| trigger, P7 | As npd-fcoff: `and on() (max(up{namespace="${namespace.name}",job="${model.idLabel}-router-epp"}) == 1)`, `ignoreNullValues: false`, `fallback: {failureThreshold: 3, replicas: 1, behavior: currentReplicas}` | An EPP outage holds the pool's size |
| trigger, P8 (idle edge) | As npd-fcoff: `/ (sum(rate(vllm:request_success_total{…}[1m])) > 0)` instead of `clamp_min(…, 0.001)` | No completions → the defaults apply |
| trigger, P8 (noise) | As npd-fcoff: scale-up `stabilizationWindowSeconds: 60`, or `[2m]` windows | One noisy sample no longer adds a pod |

## Scaling advisor templates `work-rate` and `work-rate-fc`

`tools/scaling-advisor/scaling_advisor/templates/work-rate.yaml` (FC off, the
npd-fcoff law) and `work-rate-fc.yaml` (FC on, this law), compared with the
scenarios.

| Difference | Scenario | Template | Changes a property result? |
|---|---|---|---|
| EPP selector | `namespace` (+ `inference_pool` in npd-fcon) | `${epp.selector}` = `namespace="<ns>",job="<release>-epp"` for every EPP of the model (`discover.py#L176-L180`, `#L231`) | No for npd-fcon: `job` identifies the stack as `inference_pool` does. **Yes for work-rate vs npd-fcoff**: it fixes npd-fcoff's P9 (b) / P10 on `request_total`, which has no pool label (T15) |
| vLLM selector | `namespace` only | `${decode.selector}` = `namespace`, `pod=~"<deployment>-[0-9a-z]+-[0-9a-z]{5}"` (`discover.py#L47-L58`, `#L894-L895`) | **Yes**: both templates pass P10 N1, where both scenarios fail |
| Threshold | `"14938"` / `"14619"` | `0.7 × 21339 = 14,937.3` / `0.7 × 20884 = 14,618.8` | No (< 0.01 %); P3 is still the reference plant's knee |
| Queue growth | `clamp_min(sum(deriv(Q[1m])), 0)` | the same (`work-rate-fc.yaml:98`); the header (`:16-18`) notes that `flowrate.py` uses `delta()` | No: the template has the same P9 failure. The dashboard's `flowrate.arrivals()` (`flowrate.py#L45-L51`, `sum(delta(Q[1m])) / 60`, unclamped) is the conservation-exact form, so the dashboard's "incoming" and the trigger disagree after every backlog |
| `pollingInterval` | default 30 s | explicit `30` | No |
| `fallback` / `ignoreNullValues` | absent | absent, though the template format supports `fallback` (`uncached-concurrency.yaml:99-102`) | No: P7 fails the same. The fix can be applied in the template |
| Idle-edge denominators | `clamp_min(…, 0.001)` | the same | No: P8 (idle edge) fails the same |
| SLO `ttft` (dashboard only) | n/a | `vllm:time_to_first_token_seconds` in `work-rate-fc` | No scaling property. With FC on it excludes the router queue (T10), so the dashboard's attainment overstates the knee's criterion. Use `llm_d_epp_request_ttft_seconds{${epp.selector}}` in `work-rate-fc` |

Fixes for the templates: the P9 fix above with `${epp.selector}`, and the P7,
P8 and P5 fixes, in both `work-rate*.yaml`; the `slos.ttft` histogram in
`work-rate-fc.yaml`. With those, the templates differ from the fixed scenarios
only by `job` instead of `inference_pool`, and that changes no result.

## Fixes applied (2026-12-22)

Applied to `npd-fcon.yaml` and `npd-fcon-qwen3-14b.yaml`: P9 (the sum clamped, the
growth as `sum(delta(Q[1m])) / 60`), P10 (the four vLLM selectors pinned to
`pod=~"<idLabel>-decode-[0-9a-z]+-[0-9a-z]{5}"`), P5 (`defaultRequestTTL: 30s`
against the harness's 60 s `request_timeout`; both length means in
`clamp_max(…, ${model.maxModelLen})`), P7 (the `up{namespace, job="<idLabel>-router-epp"}`
guard, `ignoreNullValues: "false"`, `fallback {failureThreshold: 3, replicas: 1,
behavior: currentReplicas}`), P8 idle edge (`/ (sum(rate(request_success)) > 0)`), and
P3 as a header warning and a corrected header (the reference knee's 16384 against the
deployed 32768); there is no hard standup failure. In `npd-fcoff.yaml` and
`npd-fcoff-qwen3-14b.yaml`: P10, P7, P8 idle edge, and T17 (the ScaledObject is now
`<idLabel>-npd-fcoff`). In the advisor templates `work-rate.yaml` and
`work-rate-fc.yaml`: the same trigger fixes, and `work-rate-fc`'s `ttft` SLO on
`llm_d_epp_request_ttft_seconds` (`${epp.selector}`).

Not applied: the P8 noise fix (scale-up `stabilizationWindowSeconds: 60` or `[2m]`),
pending measurement 4, and the P3 threshold, which still needs measurement 1.

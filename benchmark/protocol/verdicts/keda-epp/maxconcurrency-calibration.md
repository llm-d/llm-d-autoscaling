# Calibrating maxConcurrency for keda-epp

Follow-up to [#1668](https://github.com/llm-d/llm-d-autoscaling/issues/1668) for
[trap T20](../../traps.md), [step 1 P11](../../1-static-signal-analysis.md),
and the [per-trigger guide](../../1-per-trigger-how-to.md). It compares three
values of `maxConcurrency` in `concurrency-detector` (with the `flowControl`
gate enabled) against a measured KV-limited serving width plateau `P = 17`.
Priority classes are premium, standard, and best-effort (`P/S/B`). Latency and
queue-delay figures cover HTTP 200 responses only.

## Summary

In `requests` mode the detector compares `(EPP in-flight requests + pending
dispatches) / sum of eligible per-endpoint request capacities` with each band
ceiling (`0.95` premium, `0.70` standard, `0.30` best-effort) and gates a band
when the ratio is at or above its ceiling. At 128, saturation peaked at 0.234,
below the 0.30 best-effort ceiling, while up to 13 requests waited in vLLM. At
17, best-effort queued in EPP and premium TTFT p50 was 2.75 s versus 14.83 s.
At 6, best-effort TTFT p50 was 148.65 s, active width was 5 (28.8% KV
utilization), throughput was 0.214 req/s, and one best-effort request hit its
TTL (HTTP 429).

## Setup

| Component | Value |
|---|---|
| GPU | 1x NVIDIA Tesla T4 (15360 MiB), driver 580.82.07, CUDA 13.0 |
| Model | `Qwen/Qwen2.5-1.5B-Instruct`, `--dtype float16` |
| vLLM | `0.35.0` |
| Envoy | `1.33.0` (`b0f43d67aa25c1b03c97186a200cc187f4c22db3`), `ext_proc` plaintext to EPP `:9002`, admin `127.0.0.1:19000` (harness config); the listener port is not recorded in the archived results (harness default `8080`) |
| EPP | `llm-d/llm-d-router` tag `v1.1.0` (`16d145f3078621f2ed4a7b795259be4692c58505`), standalone `file-discovery`, `--metrics-endpoint-auth=false --secure-serving=false --tracing=false` |
| vLLM flags | `--block-size 16 --num-gpu-blocks-override 4160 --max-model-len 4096 --max-num-seqs 128 --max-num-batched-tokens 2048 --gpu-memory-utilization 0.85 --no-enable-prefix-caching` |
| KV pool | vLLM logged `num_gpu_blocks_override=4160` (66,560 KV tokens; `block_size=16`, `enable_prefix_caching=False`) |
| Workload | Open-loop 3-class streaming `/v1/completions`, `prompt_words=3072`, `max_tokens=256`, `temperature=0.0`, `ignore_eos=true`, `stream_options.include_usage=true`. Mean prompt tokens for HTTP 200 responses were 3,659.8 in calibration, 3,660.8 in Arm A, and 3,660.6 in Arms B and C. |
| Priority bands | `priority-holdback-policy` (`domain: explicit`) with `100` (`premium`, ceiling `0.95`), `50` (`standard`, ceiling `0.70`), `10` (`best-effort`, ceiling `0.30`); explicit `flowControl.maxRequests: "1500"`, `maxBytes: "2Gi"`, per-band `maxRequests: "500"`, `maxBytes: "1Gi"`, `defaultRequestTTL: "180s"` |
| Detector config | `concurrency-detector`, `concurrencyMode: requests`, `headroom: 0.0`, `failOpen: true`; only `maxConcurrency` changed across arms |
| Arm timing | 180 s arrival window; drain timeout 180 s per `runs/run-notes.md` (harness default 60 s); observed last completion after last send: Arm A 121.5 s, Arm B 51.1 s, Arm C 72.8 s; 240 s client timeout, 600 s Envoy timeout; `drain_incomplete=0` in all arms; EPP restarted and vLLM drained to 0 running / 0 waiting between arms |

All arms used the same warm vLLM process.
The run drove Envoy, EPP, and vLLM directly; KEDA was not part of the experiment.

## Step 0 calibration

An open-gate calibration run submitted closed-loop `concurrency=64` requests
directly to vLLM over a 90 s window (`send_span=89.69 s`) and drained the
remaining backlog (~189 s after last send, `278.62 s` total from first send to
last completion across 75 HTTP 200 requests). It measured the saturated
`vllm:num_requests_running` plateau over 227 saturated 1 s ticks (`waiting > 0`
and `kv_cache_usage_perc >= 0.80`, `elapsed 40-266 s`, `dt=226.00 s`):

- Measured mean prompt length: 3,659.8 tokens (`completion_tokens`: 256.0).
- A representative 3,660-token prompt needs 229 blocks after prefill and 245 at
  full length. That allows `floor(4160 / 245) = 16` concurrent sequences at
  full length and `floor(4160 / 237) = 17` at the mid-decode average (237
  blocks), matching the steady-state plateau `P = 17`.
- At 52, 113, 176, and 237 s, preemptions rose by one as running requests
  fell from 18 to 17 (`vllm:num_preemptions_total: 0 -> 4`).
- Measured plateau `P`: `17` (median `17.0`, `running_max=18`,
  `waiting_max=62`, `kv_cache_max=0.9998`, gate `[12, 28]` passed).
- Saturated completion rate `r_sat`: `0.2566 req/s` (`58` completions across the
  `226.00 s` saturated window).
- Arm overload arrival rate: `lambda_total = 1.4 * r_sat = 0.3593 req/s`
  (65 scheduled requests per arm: 22 premium, 22 standard, 21 best-effort;
  seed 1668).
- Derived detector caps: Arm A `6` (`max(4, floor(0.4 * 17))`), Arm B `128`
  (`--max-num-seqs`), Arm C `17` (`P`).

## Three-arm comparison

All 65 scheduled requests completed or were explicitly rejected in every arm
(`drain_incomplete=0`). Open-loop pacing stayed tight (`schedule_delay` p99
2.5-3.8 ms). Arms A, B, and C each had 0 KV preemptions (`delta = 0`) and 0
Prometheus scrape errors. Throughput counts HTTP 200 completions from first
send to last completion, including drain; the Step 0 steady-state rate above
uses saturated ticks only.

| Arm | `maxConcurrency` | Sat min/max | EPP Q max (P/S/B) | vLLM run max | vLLM wait max | KV max | Throughput (req/s) | TTFT p50 P/S/B (s) | Sched p99 (ms) | 200/429/err |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Arm A | 6 | 0.00/0.83 | 0/1/21 | 5 | 0 | 0.288 | 0.214 | 2.73/3.28/148.65 | 2.5 | 64/1/0 |
| Arm B | 128 | 0.00/0.23 | 0/0/0 | 17 | 13 | 0.986 | 0.284 | 14.83/19.64/14.87 | 3.8 | 65/0/0 |
| Arm C | 17 | 0.00/0.71 | 0/0/16 | 12 | 0 | 0.693 | 0.259 | 2.75/2.74/97.90 | 3.2 | 65/0/0 |

Per-class latency and flow-control queue breakdown:

| Arm | Class (priority) | Ok/Total | TTFT p50/p95 (s) | E2E p50/p95 (s) | Queue delay p50/max (ms) |
|---|---|---:|---:|---:|---:|
| Arm A | premium (100) | 22/22 | 2.73/2.77 | 20.08/20.23 | 0/0 |
| Arm A | standard (50) | 22/22 | 3.28/3.46 | 20.61/20.85 | 591/761 |
| Arm A | best-effort (10) | 20/21 | 148.65/171.28 | 157.16/179.73 | 145940/173320 |
| Arm B | premium (100) | 22/22 | 14.83/38.67 | 70.83/83.44 | 0/0 |
| Arm B | standard (50) | 22/22 | 19.64/38.73 | 71.00/83.27 | 0/0 |
| Arm B | best-effort (10) | 21/21 | 14.87/38.53 | 71.34/83.36 | 0/0 |
| Arm C | premium (100) | 22/22 | 2.75/5.11 | 31.59/34.39 | 0/0 |
| Arm C | standard (50) | 22/22 | 2.74/4.96 | 28.96/35.98 | 0/2 |
| Arm C | best-effort (10) | 21/21 | 97.90/133.31 | 116.21/154.19 | 95181/136215 |

## Findings

1. **High `maxConcurrency` fails silently (Arm B).** Both
   `llm_d_epp_request_running` and `llm_d_epp_inflight_requests` reached 30
   (17 running plus 13 waiting in vLLM). Divided by `maxConcurrency: 128`,
   saturation peaked at `30 / 128 = 0.234`, below the `0.30` best-effort
   ceiling. All 65 requests passed through EPP with less than 1 ms of queue
   time each and returned HTTP 200: `processor.go:282-283` always enqueues,
   `response.go:584` truncates sub-millisecond headers, and
   `arm_b/metrics.jsonl:232` recorded 65 dispatches totaling `4.87 ms`. Premium
   and best-effort had similar TTFT medians (14.83 s and 14.87 s; standard was
   19.64 s). E2E p50 was 70.83 s, 71.00 s, and 71.34 s for premium, standard,
   and best-effort.
2. **Arm C (`maxConcurrency = P`) kept priority separation with higher active
   width than Arm A in this run.** Arm C held `vllm:num_requests_waiting`
   at 0 while reaching `vllm:num_requests_running` max 12 (KV max 0.693 vs
   Arm A's 0.288) and throughput 0.259 req/s, versus Arm A's 0.214 req/s and
   Step 0's `r_sat = 0.257 req/s`. The arms had unequal observation windows
   (first send to last completion: Arm A 299.62 s, Arm B 229.26 s, Arm C
   250.88 s), so throughput differences describe these runs rather than a
   controlled comparison. Arm C's best-effort TTFT p50 was 97.90 s versus
   148.65 s in Arm A, with 0 TTL evictions (Arm A had 1 best-effort 429,
   `rejected-ttl-expired`, `EvictedTTL`). In Arm C,
   `vllm:num_requests_running` reached 12 during a 5 s initial transient
   (`t=37-41 s`: running reached 12 while 2 to 3 best-effort requests were
   queued in EPP).
   From 42 to 180 s, 6 to 10 requests ran concurrently (median 8 during
   sustained load; 7 including drain), consistent with the combined arrival
   rate of premium and standard (`2/3 * 0.3593 = 0.2395 req/s`) staying below
   `r_sat` (`0.257 req/s`). After the initial `12 / 17` (`0.71`) transient,
   the best-effort band was gated at the `0.30` ceiling and the settled pool
   stayed below the `0.70` standard ceiling, with negligible queueing for
   premium and standard (0 ms p50, 2 ms max queue delay). Premium and standard
   TTFT medians differed by 16 ms. These results are from one run on one pod
   with this workload, not a general optimality result.
3. **`SetLiveRequestCapacity` across router versions.** In `llm-d-router`
   `v1.1.0` (`16d145f30`), the measured version, `SetLiveRequestCapacity` is
   absent. On `main` since PR `#5564` (`eeb0d6bd2`, 2026-12-20), it dynamically
   couples implicit queue capacity to live intake capacity; this run did not
   measure that behavior. This experiment set explicit
   `flowControl.maxRequests: "1500"` and per-band `maxRequests: "500"` so queue
   capacity did not confound the comparison, and future reproductions on
   post-`v1.1.0` builds should do the same.
4. **Consequence for metric traps and Step 1 analysis.** Under
   `concurrency-detector`, `vllm:num_requests_waiting` (T4) and priority
   enforcement (T20) depend on the saturation ratio reaching each band's
   ceiling. In `requests` mode that ratio is `(EPP in-flight requests + pending
   dispatches) / sum of eligible per-endpoint request capacities` (an endpoint
   override or the pool-level `maxConcurrency`), and the processor gates a band
   when the ratio is at or above its ceiling (pinned `v1.1.0` `16d145f30`:
   `detector.go:145-155,256-288,333-372`, `processor.go:538-586`); `hybrid`
   mode takes the maximum of the per-endpoint mean, the aggregate request ratio
   including pending dispatches, and the aggregate token ratio. Use the
   measured running plateau `P` under representative sequence lengths as the
   starting point for `maxConcurrency`, not `--max-num-seqs` or the default
   `100`, and verify both EPP and vLLM queues under sustained load.

# Calibration study: concurrency-detector maxConcurrency vs serving plateau

Empirical follow-up to `llm-d/llm-d-autoscaling#1668` for
[trap T20](../../traps.md), [step 1 P11](../../1-static-signal-analysis.md),
and the [per-trigger guide](../../1-per-trigger-how-to.md). It isolates a
single parameter (`maxConcurrency` in `concurrency-detector` with the
`flowControl` gate enabled) across three values relative to a measured
KV-limited serving width plateau `P`.

## Summary

Setting `maxConcurrency` equal to vLLM's `--max-num-seqs` (128) when the live
serving width plateau is 17 silently disables priority flow control with zero
errors: peak saturation stops at 0.23 (below the 0.30 best-effort ceiling), EPP
queues stay at 0, backlog shifts into vLLM's FCFS waiting queue (max 13), and
premium TTFT p50 degrades 5.4x (from 2.73-2.75 s to 14.83 s), matching
best-effort (14.87 s). Setting `maxConcurrency` below the plateau (`6 = floor(0.4 * P)`)
restores strict priority ordering (2.73 / 3.28 / 148.65 s) and keeps
`vllm:num_requests_waiting` at 0, but caps active batch width at 5 (28.8% KV
utilization), lowers throughput to 0.214 req/s, and triggers 1 best-effort TTL
eviction (HTTP 429). Matching `maxConcurrency` to the measured plateau (`17 = P`)
keeps `vllm:num_requests_waiting` at 0, raises active width to 12 (69.3% KV
utilization) and throughput to 0.259 req/s with 0 drops, and preserves priority
separation (2.75 / 2.74 / 97.90 s).

## Setup

| Component | Value |
|---|---|
| GPU | 1x NVIDIA Tesla T4 (15360 MiB), driver 580.82.07, CUDA 13.0 |
| Model | `Qwen/Qwen2.5-1.5B-Instruct`, `--dtype float16` |
| vLLM | `0.35.0` |
| Envoy | `1.33.0` (`b0f43d67aa25c1b03c97186a200cc187f4c22db3`), `ext_proc` plaintext to EPP `:9002`, listener `127.0.0.1:18080`, admin `127.0.0.1:19000` |
| EPP | `llm-d/llm-d-router` tag `v1.1.0` (`16d145f3078621f2ed4a7b795259be4692c58505`), standalone `file-discovery`, `--metrics-endpoint-auth=false --secure-serving=false --tracing=false` |
| vLLM flags | `--block-size 16 --num-gpu-blocks-override 4160 --max-model-len 4096 --max-num-seqs 128 --max-num-batched-tokens 2048 --gpu-memory-utilization 0.85 --no-enable-prefix-caching` |
| KV pool | 4,160 blocks x 16 tokens = 66,560 tokens (verified from `vllm` startup logs: `num_gpu_blocks=4160`, `block_size=16`, `enable_prefix_caching=False`, `GPU KV cache size: 66,560 tokens`) |
| Workload | Open-loop 3-class streaming `/v1/completions`, `prompt_words=3072` (measured mean 3,659.8 prompt tokens), `max_tokens=256`, `temperature=0.0`, `ignore_eos=true`, `stream_options.include_usage=true` |
| Priority bands | `priority-holdback-policy` (`domain: explicit`) with `100` (`premium`, ceiling `0.95`), `50` (`standard`, ceiling `0.70`), `10` (`best-effort`, ceiling `0.30`); explicit `flowControl.maxRequests: "1500"`, `maxBytes: "2Gi"`, per-band `maxRequests: "500"`, `maxBytes: "1Gi"`, `defaultRequestTTL: "180s"` |
| Detector config | `concurrency-detector`, `concurrencyMode: requests`, `headroom: 0.0`, `failOpen: true`; only `maxConcurrency` changed across arms |
| Arm timing | 180 s arrival window + 180 s drain timeout (240 s client timeout, 600 s Envoy timeout); EPP restarted and vLLM drained to 0 running / 0 waiting between arms |

Note on hardware and dtype: the run executed on 1x NVIDIA Tesla T4 (15360 MiB)
with `--dtype float16` (T4 has no native bfloat16). All three arms shared the
same warm vLLM process.

## Step 0 calibration

An open-gate calibration run submitted closed-loop `concurrency=64` requests
directly to vLLM over a 90 s window (`send_span=89.69 s`) and drained the
remaining backlog (~189 s after last send, `278.62 s` total from first send to
last completion across 75 HTTP 200 requests). It measured the saturated
`vllm:num_requests_running` plateau over 227 saturated 1 s ticks (`waiting > 0`
and `kv_cache_usage_perc >= 0.80`, `elapsed 40-266 s`, `dt=226.00 s`):

- Measured mean prompt length: 3,659.8 tokens (`completion_tokens`: 256.0).
- Block math check: each sequence occupies `ceil(3660 / 16) = 229` blocks at
  prompt start and `ceil((3660 + 256) / 16) = ceil(3916 / 16) = 245` blocks at
  completion. That allows `floor(4160 / 245) = 16` concurrent sequences at full
  length and `floor(4160 / 237) = 17` at the mid-decode average (`237` blocks),
  matching the steady-state plateau `P = 17` and explaining why Step 0 hit 4 KV
  preemptions (`vllm:num_preemptions_total: 0 -> 4`) when 17 concurrent
  sequences approached completion together.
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
Prometheus scrape errors.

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
   (`17` running plus `13` waiting in vLLM). Divided by `maxConcurrency: 128`,
   saturation peaked at `30 / 128 = 0.234`, below even the `0.30` best-effort
   ceiling. Every request bypassed EPP queues (`x-llm-d-flow-queue-duration-ms`
   was `0` on all 65 responses) and entered vLLM's FCFS queue. Premium,
   standard, and best-effort shared indistinguishable E2E p50 (70.83 / 71.00 /
   71.34 s) and TTFT p50 (14.83 / 19.64 / 14.87 s) with HTTP 200 on every
   request. The standard linear-interpolated p50 (`19.64 s`, `n=22`) straddles
   `[14.78 s, 24.49 s]` (nearest-rank p50 is `14.78 s`, matching premium
   `14.83 s` and best-effort `14.87 s`).
2. **Matching `maxConcurrency` to the plateau `P` preserves priority without
   over-throttling (Arm C vs Arm A).** Arm C held `vllm:num_requests_waiting`
   at 0 while reaching `vllm:num_requests_running` max 12 (KV max 0.693 vs
   Arm A's 0.288) and throughput 0.259 req/s (21% higher than Arm A's 0.214
   req/s and matching Step 0's `r_sat = 0.257 req/s`). Arm C's best-effort
   TTFT p50 dropped from 148.65 s to 97.90 s with 0 TTL evictions (Arm A had 1
   best-effort 429, `rejected-ttl-expired`, `EvictedTTL`). In Arm C,
   `vllm:num_requests_running` reached 12 during a 5 s initial transient
   (`t=37-41 s`: 2 pre-gate best-effort plus 10 premium/standard requests)
   before settling in 6-10 (median 7), because the combined arrival rate of
   premium and standard (`2/3 * 0.359 = 0.240 req/s`) stayed below `r_sat`
   (`0.257 req/s`). Gating best-effort above `0.30` saturation kept the
   settled pool (6 to 10 running, median 7) below the `0.70` standard ceiling
   after the initial `12 / 17` (`0.71`) transient, with negligible queueing for
   premium and standard (0 ms p50, 2 ms max queue delay); their TTFT p50
   difference (`2.75 s` vs `2.74 s`, `0.016 s` unrounded) is unqueued noise.
3. **`SetLiveRequestCapacity` across router versions.** In `llm-d-router`
   `v1.1.0` (`16d145f30`), `SetLiveRequestCapacity` is absent. On `main` since
   PR `#5564` (`eeb0d6bd2`, 2026-12-20), it dynamically couples implicit queue
   capacity to live intake capacity. This experiment set explicit
   `flowControl.maxRequests: "1500"` and per-band `maxRequests: "500"` so queue
   capacity did not confound the comparison, and future reproductions on
   post-`v1.1.0` builds should do the same.
4. **Consequence for metric traps and Step 1 analysis.** Under
   `concurrency-detector`, both `vllm:num_requests_waiting` (T4) and priority
   enforcement (T20) depend on `maxConcurrency` being calibrated against the
   engine's measured KV-limited serving width plateau `P` for the target traffic
   mix, not `--max-num-seqs` or the default `100`.

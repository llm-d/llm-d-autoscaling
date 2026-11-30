# Step 5, run 5: agentic (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `agentic.yaml` (Poisson stages, `conversation_replay`, seed 106; `index.json` entry `agentic`: 0.969 then 2.908 req/s = 0.1 and 0.3 × C × mean ISL of B / an estimated mean prompt of 14,364 tokens), client timeout 311 s; no trace (the per-stage table aligns the schedule at the first request); schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed |
| Session | `villardl-20261125-214017-501` |
| Start / end (UTC) | 2026-11-26 02:41:57 / 2026-11-26 03:02:17 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261125-214017-501/results/inference-perf-1795660848-jpck9w_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

Multi-turn sessions (inference-perf `conversation_replay`: shared 4,096-token
system prompt, growing context, tool pauses) at 0.97 req/s for 1,260 s, then
2.91 req/s for 2,520 s. Both pools stay at their floor of 2; every trigger reads
under 0.4 of a pod. A is 0.907 and 0.893, with no failed request; the misses
are TPOT on short answers. The prefill pool's figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 0.969 | 1.073 | 14,160 | 556 | 1,352 | 0 | 90.7 % | 0.26/0.52/1.22 | 9.4/46.3/154.7 | 2–2 | – | 2,520 | 2,520 |
| 2 | 2520 | 2.908 | 2.856 | 43,083 | 1,503 | 7,196 | 0 | 89.3 % | 0.28/0.52/1.98 | 10.9/49.5/181.4 | 2–2 | – | 5,040 | 5,040 |

- run: 8,548 sent, A 89.5 %, errors 0, requested 7,560 replica-s = 7,560 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last (session rounds); stages more than 3 sd off their set rate: [1]: FAIL

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 0.969 | 1.073 | 14,160 | 556 | 1,352 | 0 | 90.7 % | 0.26/0.52/1.22 | 9.4/46.3/154.7 | 2–2 | – | 2,520 | 2,520 |
| 2 | 2520 | 2.908 | 2.856 | 43,083 | 1,503 | 7,196 | 0 | 89.3 % | 0.28/0.52/1.98 | 10.9/49.5/181.4 | 2–2 | – | 5,040 | 5,040 |

- run: 8,548 sent, A 89.5 %, errors 0, requested 7,560 replica-s = 7,560 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last (session rounds); stages more than 3 sd off their set rate: [1]: FAIL

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 1.056 s, p99 0.173 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 0.969 | 2.5 | 0.00992 | 0.00903 | 1.19 | 379 | 0.0049 | 0.0251 | 0.0248 | 0.361 | 0.361 | 22,894 | 2,887 | 14,627 | 0.121 |
| 2 | 2.91 | 6.75 | 0.0265 | 0.00903 | 2.78 | 385 | 0.0132 | 0.0597 | 0.0664 | 0.361 | 0.361 | 58,503 | 6,098 | 40,764 | 0.239 |

## What the run shows

The run shows a problem when A < X once settled, or on any context-overflow
error. **Problem shown**: A 0.893 to 0.907 with both pools at their floor; no
context overflow (0 errors; the longest prompt was 32,506 tokens, under the
32,768 `--max-model-len`).

- **The misses are TPOT on short answers.** Of 976 requests with under 64
  output tokens, 376 have TPOT above 50 ms; of 3,565 with 64 to 255, 441; of
  4,007 with 256 or more, 8. TTFT holds: p90 0.21 to 0.85 s in every prompt
  bucket (under 4k, 4–8k, 8–16k, 16k and more tokens: 0.21, 0.28, 0.42,
  0.85 s). Per request, TPOT is (end − first token) / (tokens − 1), so a fixed
  delay between the first token (from the prefill pod) and the second (from
  the decode pod) weighs most on short answers; that delay was not measured.
- **The triggers cannot see these misses.** The decode composite reads 0.36
  (the `itl` term at its lowest bucket, 0.009 s per pod), `conc` 2.5 to 6.75;
  the pools never leave 2 pods.
- **The uncached share works on shared prompts.** `comp` / `done` (prefill
  prompt tokens computed over all prompt tokens, 5 m rates) reads 2,887 /
  14,627 = 0.20 and 6,098 / 40,764 = 0.15: most of each prompt is a prefix-
  cache hit, and the prefill driver discounts it. The EPP's `offered` reads
  22,894 and 58,503 tok/s against the client's 14,160 and 43,083 (1.62 and
  1.36).
- The sessions lack subagent fan-out, and inference-perf drains in-flight
  requests at the phase boundary (5-gpu-evaluation.md §5.2).
- Gate: phase 1 sent 1,352 requests against 1,221 set (more than 3 sd);
  conversation rounds keep their turns' pace, so the count is not a Poisson
  draw at the set rate, and phase 2 is within it. The schedule delay check
  does not apply to Poisson stages.

**Outcome: problem shown** (A 0.893 to 0.907, all misses TPOT, 84 % of them on
answers under 256 tokens; the pools held their floor, and no trigger read it).

## Amendments

None.

# Step 5, run 2, second attempt (discarded): SO-active staircase (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `stair.csv` (64,108 requests, seed 102; `index.json` entry `stair`), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed |
| Session | `villardl-20261125-071613-408` |
| Start / end (UTC) | 2026-11-25 12:16:57 / 2026-11-25 13:18:20 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261125-071613-408/results/inference-perf-1795609006-q6tnrn_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

Run 2's second attempt, with the router's Envoy at 16 CPU. The five stages of
the blend at 0.15 to 0.9 × C were sent on time through stage 4; in stage 5 the
load generator sent 22.3 of the scheduled 35.8 req/s, and 8,712 requests went
out after the schedule's end. The prefill pool's figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 630 | 5.969 | 5.829 | 19,986 | 12,548 | 3,672 | 0 | 99.7 % | 0.27/0.49/1.06 | 16.3/17.1/23.0 | 2–2 | 1 | 1,260 | 1,260 |
| 2 | 630 | 11.938 | 11.737 | 41,182 | 25,189 | 7,394 | 0 | 99.6 % | 0.33/0.57/1.31 | 24.6/25.4/32.4 | 2–2 | 2 | 1,260 | 1,260 |
| 3 | 630 | 19.896 | 20.144 | 69,760 | 43,650 | 12,691 | 0 | 42.0 % | 19.75/70.86/115.19 | 32.0/37.7/54.1 | 2–6 | 4 | 2,866 | 2,368 |
| 4 | 630 | 27.854 | 27.927 | 95,414 | 57,703 | 17,594 | 526 error | 77.2 % | 0.59/5.75/18.48 | 22.6/34.2/52.5 | 4–6 | 5 | 3,321 | 3,221 |
| 5 | 630 | 35.813 | 22.294 | 77,402 | 47,152 | 14,045 | 164 error | 78.4 % | 0.44/15.02/27.55 | 17.9/35.0/39.1 | 5–6 | 6 | 3,690 | 3,573 |

- run: 55,396 sent, A 73.9 %, errors {'error': 690}, requested 12,397 replica-s = 12,397 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 8712 after the last; stages more than 3 sd off their set rate: [5]: FAIL

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 630 | 5.969 | 5.829 | 19,986 | 12,548 | 3,672 | 0 | 99.7 % | 0.27/0.49/1.06 | 16.3/17.1/23.0 | 2–2 | 1 | 1,260 | 1,260 |
| 2 | 630 | 11.938 | 11.737 | 41,182 | 25,189 | 7,394 | 0 | 99.6 % | 0.33/0.57/1.31 | 24.6/25.4/32.4 | 2–2 | 1 | 1,260 | 1,260 |
| 3 | 630 | 19.896 | 20.144 | 69,760 | 43,650 | 12,691 | 0 | 42.0 % | 19.75/70.86/115.19 | 32.0/37.7/54.1 | 2–2 | 2 | 1,260 | 1,260 |
| 4 | 630 | 27.854 | 27.927 | 95,414 | 57,703 | 17,594 | 526 error | 77.2 % | 0.59/5.75/18.48 | 22.6/34.2/52.5 | 2–3 | 2 | 1,602 | 1,469 |
| 5 | 630 | 35.813 | 22.294 | 77,402 | 47,152 | 14,045 | 164 error | 78.4 % | 0.44/15.02/27.55 | 17.9/35.0/39.1 | 3–3 | 3 | 1,890 | 1,890 |

- run: 55,396 sent, A 73.9 %, errors {'error': 690}, requested 7,272 replica-s = 7,272 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 8712 after the last; stages more than 3 sd off their set rate: [5]: FAIL

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 456.610 s, p99 439.437 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 5.97 | 198 | 0.21 | 0.0235 | 5.78 | 2,144 | 0.387 | 0.691 | 0.524 | 0.941 | 0.941 | 32,303 | 20,384 | 20,384 | 0.86 |
| 2 | 11.9 | 621 | 0.668 | 0.0412 | 11.9 | 2,127 | 1.22 | 1.41 | 1.67 | 1.65 | 1.7 | 68,710 | 41,112 | 41,112 | 1.83 |
| 3 | 19.9 | 1,246 | 0.498 | 0.0457 | 20.1 | 2,188 | 2.44 | 2.46 | 3.58 | 5.25 | 5.26 | 113,167 | 75,947 | 75,947 | 3.01 |
| 4 | 27.9 | 1,967 | 0.974 | 0.0478 | 27.5 | 2,231 | 3.86 | 3.42 | 4.87 | 3.82 | 4.87 | 153,807 | 96,767 | 96,767 | 4.1 |
| 5 | 35.8 | 767 | 0.298 | 0.0235 | 20.4 | 2,151 | 1.5 | 2.45 | 2.05 | 2.59 | 2.64 | 110,380 | 72,387 | 72,387 | 2.94 |

## What the run shows

**Discarded: the run was not open loop in stage 5** (run-set.md §4, "placed in
time"; §5.5, "the generator kept up"). The harness ran inference-perf with 4
worker processes; at 0.9 × C (35.8 req/s of the blend, about 77,000 streamed
output tokens/s) they did not keep up. A tool limit, outside the
configuration. Rerun with 16 workers and a 32-CPU harness.

What the valid stages show, for the record (n = 1, not a report of run 2):

- Envoy used at most 3.94 CPU of its new 16 and the EPP at most 2.85 of 4:
  the router no longer refused connections (0 `ClientConnectorError`).
- Stage 3 (0.5 × C, need 4 decode pods) again started on 2 decode pods: the
  first decode scale-up came 75 s into the stage, each pod was Ready 120 s
  after its request, and A was 0.420 (TTFT p50 19.8 s).
- In stage 4 (need 5) decode went 6 → 5 → 4 at 2,175 and 2,295 s and back to
  6 by 2,715 s; 524 streams were cut (`ClientPayloadError`) in stage 4.
- Prefill went 2 → 3 at 2,235 s, 900 s after its composite first asked for 3.

## Amendments

None.

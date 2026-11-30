# Step 5, run 10: scale-down (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `scale-down.csv` (234,732 requests, seed 110; `index.json` entry `scale-down`: 1,755 s at 0.9 × C = 35.813 req/s, then 4,320 s steps at 0.6, 0.3 and 0.1 × C), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed; harness 32 CPU / 512 Gi |
| Session | `villardl-20261126-151055-377` |
| Start / end (UTC) | 2026-11-26 20:11:42 / 2026-11-27 00:17:36 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261126-151055-377/results/inference-perf-1795723886-bvitg0_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

The blend at 0.9 × C (35.8 req/s) for 1,755 s, then steps of 4,320 s at 0.6,
0.3 and 0.1 × C. Decode reaches 6 pods by 657 s, but the hold is lost to the
backlog built on 2 pods (A 0.018). After the steps decode sheds pods to the new
need within 522 to 882 s, then flaps by one pod; prefill keeps 4 pods for
7,962 s after load left. A after the first 600 s of each step is 0.992 to
0.995. The prefill pool's figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1755 | 35.813 | 35.748 | 117,642 | 51,036 | 62,738 | 13232 error | 1.8 % | 122.06/236.78/282.96 | 35.6/38.8/61.4 | 2–6 | 6 | 9,895 | 9,318 |
| 2 | 4320 | 23.875 | 23.847 | 83,337 | 50,881 | 103,018 | 370 error | 93.7 % | 0.33/0.55/76.64 | 25.8/30.5/39.1 | 4–6 | 4 | 19,186 | 19,053 |
| 3 | 4320 | 11.938 | 11.992 | 41,686 | 25,426 | 51,807 | 505 error | 98.6 % | 0.28/0.43/0.91 | 27.5/30.3/31.8 | 2–5 | 2 | 10,667 | 10,434 |
| 4 | 4320 | 3.979 | 3.974 | 13,907 | 8,477 | 17,169 | 48 error | 99.5 % | 0.17/0.34/0.81 | 14.2/14.9/20.7 | 2–3 | 1 | 8,716 | 8,716 |

- run: 234,732 sent, A 70.6 %, errors {'error': 14155}, requested 48,463 replica-s = 48,463 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1755 | 35.813 | 35.748 | 117,642 | 51,036 | 62,738 | 13232 error | 1.8 % | 122.06/236.78/282.96 | 35.6/38.8/61.4 | 2–4 | 3 | 4,852 | 4,620 |
| 2 | 4320 | 23.875 | 23.847 | 83,337 | 50,881 | 103,018 | 370 error | 93.7 % | 0.33/0.55/76.64 | 25.8/30.5/39.1 | 4–4 | 2 | 17,280 | 17,280 |
| 3 | 4320 | 11.938 | 11.992 | 41,686 | 25,426 | 51,807 | 505 error | 98.6 % | 0.28/0.43/0.91 | 27.5/30.3/31.8 | 3–4 | 1 | 16,590 | 16,590 |
| 4 | 4320 | 3.979 | 3.974 | 13,907 | 8,477 | 17,169 | 48 error | 99.5 % | 0.17/0.34/0.81 | 14.2/14.9/20.7 | 2–3 | 1 | 11,251 | 11,251 |

- run: 234,732 sent, A 70.6 %, errors {'error': 14155}, requested 49,972 replica-s = 49,972 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 57.831 s, p99 9.787 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 35.8 | 4,279 | 0.997 | 0.0496 | 35.5 | 2,140 | 8.39 | 4.24 | 7.48 | 5.96 | 8.39 | 203,568 | 127,191 | 127,191 | 5.42 |
| 2 | 23.9 | 1,165 | 0.501 | 0.0302 | 24.2 | 2,104 | 2.28 | 2.84 | 3.13 | 3.02 | 3.48 | 136,745 | 84,787 | 84,787 | 3.64 |
| 3 | 11.9 | 478 | 0.339 | 0.0236 | 12.1 | 2,071 | 0.938 | 1.4 | 1.27 | 1.41 | 1.42 | 66,716 | 41,514 | 41,514 | 1.78 |
| 4 | 3.98 | 129 | 0.137 | 0.0236 | 4.17 | 2,067 | 0.252 | 0.481 | 0.343 | 0.943 | 0.943 | 23,336 | 15,015 | 15,015 | 0.622 |

## What the run shows

The run shows a problem when A < X after a step down, requests fail at a
scale-down, or replicas have not reached the new need at the end of a step.
**Problem shown**, all three.

| Step | Load | Need decode / prefill (floor 2) | Decode reached the need | Prefill at the step's end | A, first 600 s / rest | Streams cut |
|---|---|---|---|---|---|---|
| hold | 0.9 × C | 6 / 3 | 6 Ready at 657 s | 4 (3rd pod requested at 957 s) | 0.018 (whole hold) | 0 |
| 1 | 0.6 × C | 4 / 2 | 882 s after the step (6 → 4) | 4 (need 2) | 0.589 / 0.992 | 369 |
| 2 | 0.3 × C | 2 / 2 | 522 s after (4 → 2), then 2 → 3 → 2 at 8,097–8,637 s | 3 (need 2) | 0.947 / 0.992 | 503 |
| 3 | 0.1 × C | 1 (2) / 1 (2) | at the floor; 2 → 3 → 2 at 9,957–10,497 s | 2 | 0.995 (whole step) | 47 |

(From [`scale-events.json`](scale-events.json) and the per-request records.)

- **The hold is lost on the way up.** Decode asks for 4 at 57 s, 5 at 117 s,
  6 at 477 s (Ready 237 and 657 s); prefill (need 3) waits out its 900 s
  window and adds a pod at 957 s (PF6). The 13,232 timeouts fall in the first
  1,200 s; TTFT p50 in the hold is 122 s.
- **Decode releases at the HPA's pace.** Its 300 s window plus 1 pod per 120 s
  reach the new need 522 to 882 s after each step. Replica-seconds above the
  need, decode: about 3,700 in step 1 and 1,600 in step 2 (from the per-stage
  table, 19,186 − 4 × 4,320 and 10,667 − 2 × 4,320 requested replica-s).
  In steps 2 and 3 decode adds and removes a pod twice (2 → 3 → 2), each time
  cutting streams.
- **Prefill releases very late.** Its 3,600 s window and 1 pod per 600 s keep
  4 pods until 9,717 s (7,962 s after the hold ended) and 3 until 13,017 s:
  17,280 prefill replica-seconds in step 1 against 8,640 at its floor, and
  16,590 in step 2.
- **Every scale-down under load cuts streams (PF9).** 919 `ClientPayloadError`
  and 4 HTTP 503, all at decode scale-downs or flaps (2,400–2,700 s,
  6,000–6,600 s, 8,400–8,700 s, 10,200–10,500 s).
- The generator kept up: send delay at most 15.9 s (median −0.7 s) in the
  hold, under 7 s afterwards.
- Cost: 48,463 decode and 49,972 prefill replica-seconds (98,435 GPU-s).

**Outcome: problem shown** (A 0.018 in the hold and 0.589 in the 600 s after
the first step; 923 requests failed at scale-downs; prefill 2 pods above its
need at the end of step 1 and 1 above at the end of step 2).

## Amendments

None.

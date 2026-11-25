# Step 5, run 4a: overload under the cap (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `overload-under.csv` (50,251 requests, seed 104; `index.json` entry `overload-under`: 1,260 s at 1.2 × μ_SLO(B) = 7.958 req/s, then 1,260 s at 0.8 × C = 31.834 req/s), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed |
| Session | `villardl-20261125-161925-187` |
| Start / end (UTC) | 2026-11-25 21:20:12 / 2026-11-25 22:07:29 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261125-161925-187/results/inference-perf-1795641596-jj3s9h_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

The blend at 1.2 × μ_SLO(B) (7.96 req/s) for 1,260 s, then at 0.8 × C
(31.83 req/s) for 1,260 s. Phase 1 holds A 0.997 on 2 + 2 pods. In phase 2
decode climbs to 6 over 1,166 s while prefill stays at 2 pods (need 3) for the
whole phase; A is 0.022 and 19,027 requests time out. From 1,680 s the load
generator falls behind (median send delay up to 58 s). The prefill pool's
figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 7.958 | 8.018 | 27,732 | 17,438 | 10,103 | 0 | 99.7 % | 0.26/0.51/1.15 | 18.6/19.6/28.2 | 2–2 | 2 | 2,520 | 2,520 |
| 2 | 1260 | 31.834 | 31.842 | 75,601 | 27,600 | 40,121 | 19027 error | 2.2 % | 189.62/283.22/330.99 | 27.3/39.5/175.6 | 2–4 | 5 | 4,930 | 4,564 |

- run: 50,224 sent, A 21.8 %, errors {'error': 19027}, requested 7,450 replica-s = 7,450 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 27 after the last; stages more than 3 sd off their set rate: none: FAIL

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 7.958 | 8.018 | 27,732 | 17,438 | 10,103 | 0 | 99.7 % | 0.26/0.51/1.15 | 18.6/19.6/28.2 | 2–2 | 1 | 2,520 | 2,520 |
| 2 | 1260 | 31.834 | 31.842 | 75,601 | 27,600 | 40,121 | 19027 error | 2.2 % | 189.62/283.22/330.99 | 27.3/39.5/175.6 | 2–2 | 3 | 2,520 | 2,520 |

- run: 50,224 sent, A 21.8 %, errors {'error': 19027}, requested 5,040 replica-s = 5,040 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 27 after the last; stages more than 3 sd off their set rate: none: FAIL

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 199.614 s, p99 129.303 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 7.96 | 299 | 0.323 | 0.0235 | 7.88 | 2,086 | 0.587 | 0.917 | 0.808 | 0.941 | 0.945 | 46,122 | 28,361 | 28,361 | 1.23 |
| 2 | 31.8 | 2,276 | 0.73 | 0.0462 | 31.8 | 2,362 | 4.46 | 4.2 | 5.47 | 5.54 | 5.57 | 183,360 | 109,693 | 109,693 | 4.88 |

## What the run shows

The run shows a problem when A < X after Ready replicas stop rising.
**Problem shown** in the part of phase 2 the gate keeps; the rest of phase 2
is inconclusive (generator behind).

- **Gate: the generator fell behind in phase 2.** Matching each request to its
  trace row, the send delay is under 0.2 s until 1,680 s, then its median
  reaches 38.7 to 57.7 s from 1,800 to 2,160 s and falls back below 1 s by
  2,280 s (`schedule_delay_seconds` max 199.6 s, p99 129.3 s). It starts about
  110 s after the first 311 s timeouts (1,571 s); the harness used 2 to 5 of
  its 32 CPU then (`container_cpu_usage_seconds_total`). Phase 2's request
  count is within 3 sd of its set rate, but from 1,680 to 2,280 s the run is
  not open loop. By the conservative rule this run is reported, not rerun:
  the stall comes with the mass timeouts the overload itself creates, so a
  rerun of the same load and plant is expected to show it again. Only
  0 to 1,680 s is read below.
- **Prefill is the bottleneck, held by its 900 s window (PF6).** Phase 2 needs
  3 prefill pods (31.83 / 15.205 = 2.09) and gets 2 until after the phase.
  The prefill composite first reads more than 2.2 at 1,286 s; the third pod
  is requested at 2,846 s. The 900 s window was reset at 1,841 to 1,931 s,
  when `offered` fell from about 180,000 to 38,860 tok/s and the composite to
  1.48: the generator's stall, not the offered load, dropped it.
- **Decode reacts within 71 s.** 2 → 4 requested at 1,331 s (Ready 1,571 s),
  5 at 1,991 s, 6 at 2,231 s (Ready 2,426 s); need 5.
- **A in the valid part.** 0.997 in both halves of phase 1; 0.126 from 1,260
  to 1,470 s and 0.000 from 1,470 to 1,680 s. Every error is a
  `TimeoutError` (311 s); TTFT p50 in phase 2 is 190 s. The router held:
  Envoy at most 2.52 CPU, the EPP 2.35.

**Outcome: problem shown** (A 0.064 from 1,260 to 1,680 s with prefill held at 2
pods against a need of 3 by its 900 s window; decode reached 4 pods against a
need of 5 by 1,571 s), **with 1,680 to 2,520 s inconclusive** (the generator
behind, gate failed).

## Amendments

None.

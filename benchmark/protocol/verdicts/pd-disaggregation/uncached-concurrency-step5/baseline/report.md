# Step 5, run 6: static-replica baseline (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `mixshift.csv` (43,725 requests, seed 103; `index.json` entry `mixshift`, run 3's trace), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | pinned (`paused-replicas`) at run 3's peak Ready: prefill 4, decode 6 |
| Session | `villardl-20261127-091441-834` |
| Start / end (UTC) | 2026-11-27 14:15:27 / 2026-11-27 15:19:26 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261127-091441-834/results/inference-perf-1795788912-d1w56h_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

Run 3's trace (11.48 req/s through 8192:256, 2048:2048 and 256:4096 phases),
replayed against a fixed fleet at run 3's peak Ready: 4 prefill and 6 decode
pods, both ScaledObjects paused. A is 0.993, 0.999 and 0.999 per phase, with 1
failed request. The prefill pool's figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 11.478 | 11.494 | 94,146 | 3,407 | 14,482 | 0 | 99.3 % | 0.25/0.39/0.75 | 5.1/5.8/9.8 | 6–6 | 1 | 7,560 | 7,560 |
| 2 | 1260 | 11.478 | 11.638 | 23,835 | 23,860 | 14,664 | 0 | 99.9 % | 0.15/0.18/0.25 | 12.6/12.9/13.5 | 6–6 | 2 | 7,560 | 7,560 |
| 3 | 1260 | 11.478 | 11.571 | 2,962 | 47,321 | 14,579 | 1 error | 99.9 % | 0.13/0.14/0.17 | 16.6/17.0/17.2 | 6–6 | 3 | 7,560 | 7,560 |

- run: 43,725 sent, A 99.7 %, errors {'error': 1}, requested 22,680 replica-s = 22,680 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 11.478 | 11.494 | 94,146 | 3,407 | 14,482 | 0 | 99.3 % | 0.25/0.39/0.75 | 5.1/5.8/9.8 | 4–4 | 2 | 5,040 | 5,040 |
| 2 | 1260 | 11.478 | 11.638 | 23,835 | 23,860 | 14,664 | 0 | 99.9 % | 0.15/0.18/0.25 | 12.6/12.9/13.5 | 4–4 | 1 | 5,040 | 5,040 |
| 3 | 1260 | 11.478 | 11.571 | 2,962 | 47,321 | 14,579 | 1 error | 99.9 % | 0.13/0.14/0.17 | 16.6/17.0/17.2 | 4–4 | 1 | 5,040 | 5,040 |

- run: 43,725 sent, A 99.7 %, errors {'error': 1}, requested 15,120 replica-s = 15,120 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 0.198 s, p99 0.070 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 11.5 | 14.6 | 0.0153 | 0.00902 | 11.5 | 256 | 0.0287 | 0.164 | 0.115 | 1.08 | 1.08 | 152,840 | 94,632 | 94,632 | 4.07 |
| 2 | 11.5 | 298 | 0.116 | 0.0235 | 11.5 | 2,054 | 0.584 | 1.32 | 0.872 | 2.82 | 2.82 | 38,164 | 23,380 | 23,380 | 1.02 |
| 3 | 11.5 | 774 | 0.229 | 0.0235 | 11.4 | 4,081 | 1.52 | 2.59 | 1.72 | 2.82 | 2.82 | 4,723 | 2,992 | 2,992 | 0.126 |

## What the run shows

Not a pass/fail run: it is the cost reference for run 3.

| Phase | Mix | A, run 3 (autoscaled) | A, run 6 (static) | GPU-s, run 3 (prefill + decode) | GPU-s, run 6 |
|---|---|---|---|---|---|
| 1 | 8192:256 | 0.922 | 0.993 | 5,402 (2,882 + 2,520) | 12,600 (5,040 + 7,560) |
| 2 | 2048:2048 | 0.999 | 0.999 | 7,560 (5,040 + 2,520) | 12,600 |
| 3 | 256:4096 | 0.723 | 0.999 | 11,393 (5,040 + 6,353) | 12,600 |
| all | | 0.881 | 0.997 | 24,355 | 37,800 |

(GPU-seconds are requested replica-seconds × 1 GPU, from each run's
per-stage tables; the trace is byte-identical, `mixshift.csv`.)

- Run 3 used 36 % fewer GPU-seconds (24,355 against 37,800) and lost A in
  phases 1 and 3: 0.922 against 0.993, and 0.723 against 0.999.
- In phase 1 the static fleet's 4 prefill pods hold A 0.993 where run 3's 2
  (its need) gave 0.922 with the router splitting their load about 2:1 (run 3
  report). TTFT p99 is 0.75 s here against 7.1 s in run 3.
- With 6 decode pods the decode composite reads 1.08, 2.82 and 2.82 over the
  three phases' last 120 s, the `itl` term at its lowest bucket times 6 pods:
  a paused fleet at its cap would be scaled down to 2 or 3 pods by this
  formula.
- The one error is an HTTP 503 ("upstream connect error") in phase 3.

**Outcome: cost reference** (37,800 GPU-s at 4 + 6 pods, A 0.997).

## Amendments

None.

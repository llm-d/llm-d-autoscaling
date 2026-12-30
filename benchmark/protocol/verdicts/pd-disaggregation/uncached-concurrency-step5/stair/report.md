# Step 5, run 2: SO-active staircase (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `stair.csv` (64,108 requests, seed 102; `index.json` entry `stair`: five 630 s stages at 0.15, 0.3, 0.5, 0.7, 0.9 × C = 39.79 req/s), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed. Fourth attempt (summary, "Discarded attempts"); router Envoy at 16 CPU, 16 inference-perf workers |
| Session | `villardl-20261125-141740-742` |
| Start / end (UTC) | 2026-11-25 19:18:29 / 2026-11-25 20:12:20 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261125-141740-742/results/inference-perf-1795634292-em4zbd_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

Five 630 s stages of the blend at 0.15 to 0.9 × C (6.0 to 35.8 req/s), from 2
decode and 2 prefill pods with both ScaledObjects active and the router's Envoy
at 16 CPU. Decode reaches 5 pods 551 s into stage 3, drops to 4 in stage 4,
and holds 6 in stage 5; prefill adds its third pod 945 s after its trigger
asked. A is 0.997 and 0.996 in stages 1 and 2, 0.361 in stage 3, 0.820 in
stage 4 and 0.970 at 0.9 × C. The prefill pool's figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 630 | 5.969 | 5.829 | 19,986 | 12,638 | 3,672 | 0 | 99.7 % | 0.27/0.52/1.07 | 16.3/17.0/22.4 | 2–2 | 1 | 1,260 | 1,260 |
| 2 | 630 | 11.938 | 11.741 | 41,211 | 25,134 | 7,397 | 0 | 99.6 % | 0.31/0.52/1.26 | 24.6/25.4/34.4 | 2–2 | 2 | 1,260 | 1,260 |
| 3 | 630 | 19.896 | 20.143 | 69,747 | 43,584 | 12,690 | 0 | 36.1 % | 11.45/63.46/91.62 | 35.2/39.1/51.8 | 2–5 | 3 | 2,717 | 2,214 |
| 4 | 630 | 27.854 | 27.930 | 95,798 | 58,936 | 17,596 | 301 error | 82.0 % | 0.41/10.48/18.02 | 29.7/34.9/44.4 | 4–5 | 5 | 3,124 | 2,917 |
| 5 | 630 | 35.813 | 36.116 | 125,411 | 77,944 | 22,753 | 0 | 97.0 % | 0.41/0.81/14.71 | 30.7/31.8/44.9 | 5–6 | 6 | 3,780 | 3,703 |

- run: 64,108 sent, A 81.3 %, errors {'error': 301}, requested 12,141 replica-s = 12,141 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 630 | 5.969 | 5.829 | 19,986 | 12,638 | 3,672 | 0 | 99.7 % | 0.27/0.52/1.07 | 16.3/17.0/22.4 | 2–2 | 1 | 1,260 | 1,260 |
| 2 | 630 | 11.938 | 11.741 | 41,211 | 25,134 | 7,397 | 0 | 99.6 % | 0.31/0.52/1.26 | 24.6/25.4/34.4 | 2–2 | 1 | 1,260 | 1,260 |
| 3 | 630 | 19.896 | 20.143 | 69,747 | 43,584 | 12,690 | 0 | 36.1 % | 11.45/63.46/91.62 | 35.2/39.1/51.8 | 2–2 | 2 | 1,260 | 1,260 |
| 4 | 630 | 27.854 | 27.930 | 95,798 | 58,936 | 17,596 | 301 error | 82.0 % | 0.41/10.48/18.02 | 29.7/34.9/44.4 | 2–3 | 2 | 1,600 | 1,450 |
| 5 | 630 | 35.813 | 36.116 | 125,411 | 77,944 | 22,753 | 0 | 97.0 % | 0.41/0.81/14.71 | 30.7/31.8/44.9 | 3–4 | 3 | 2,243 | 2,126 |

- run: 64,108 sent, A 81.3 %, errors {'error': 301}, requested 7,623 replica-s = 7,623 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 15.100 s, p99 0.090 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 5.97 | 195 | 0.208 | 0.0235 | 5.78 | 2,144 | 0.383 | 0.691 | 0.52 | 0.941 | 0.941 | 32,336 | 20,373 | 20,373 | 0.861 |
| 2 | 11.9 | 620 | 0.667 | 0.0415 | 11.8 | 2,128 | 1.22 | 1.41 | 1.67 | 1.66 | 1.71 | 68,379 | 41,133 | 41,133 | 1.82 |
| 3 | 19.9 | 1,174 | 0.521 | 0.0421 | 20 | 2,163 | 2.3 | 2.42 | 3.26 | 4.21 | 4.23 | 113,693 | 70,723 | 70,723 | 3.03 |
| 4 | 27.9 | 2,149 | 0.903 | 0.0486 | 27.4 | 2,227 | 4.21 | 3.41 | 5.65 | 4.86 | 5.65 | 153,401 | 96,975 | 96,975 | 4.09 |
| 5 | 35.8 | 2,413 | 0.868 | 0.0476 | 36.3 | 2,173 | 4.73 | 4.4 | 6.51 | 5.71 | 6.51 | 204,509 | 123,381 | 123,381 | 5.45 |

## What the run shows

The run shows a problem when replicas do not rise with the stages, or A < X
once the pool settled. **Problem shown**: replicas rise with the stages, but A
stays below X in stage 4 after decode settled, because decode sheds a pod it
needs.

- **Decode reacts within about 70 s; each pod is Ready 120 to 300 s later.**
  Stage 3 (need 3) starts at 1,260 s on 2 decode pods. Requested replicas go
  2 → 3 at 1,331 s, → 4 at 1,451 s, → 5 at 1,511 s; Ready reaches 4 at 1,571 s
  and 5 at 1,811 s ([`scale-events.json`](scale-events.json)). Until then 2 to 3
  pods serve 20.1 req/s (3.0 × μ_SLO(B)); A in stage 3 is 0.361 and TTFT p90
  63.5 s. No request failed in stage 3: the 311 s timeout outlasted the queue.
- **In stage 4 the drivers ask for one pod fewer than the need (PF5).**
  Stage 4 (27.9 req/s, need 5) opens with 5 pods; once stage 3's backlog
  drained, the composite read 2.54 to 3.91 from 1,871 to 2,171 s: the
  offered-output term reads 3.07 to 3.45, `kv` 2.52 to 3.70, `itl` 2.35 to
  3.70, `conc` 1.82 to 2.75. Decode goes 5 → 4 at 2,171 s, and back to 5 at
  2,291 s and 6 at 2,471 s as `kv` and `itl` rise again. The offered-output
  term reads `q / 8.4` per pod, and 8.4 is 1.27 × μ_SLO(B) = 6.632 req/s: at
  27.9 req/s it asks for 3.3 pods where the need is 4.2. A in stage 4 is 0.820.
- **The scale-down cuts streams (PF9).** 299 `ClientPayloadError` (stream cut)
  and 2 HTTP 503, all in stage 4, around the 5 → 4 scale-down.
- **At 0.9 × C the pool holds its cap and A is 0.970.** Stage 5 has 5 to 6
  decode pods (need 6, the cap); the composite reads 6.51, `kv` the largest
  term. Prefill has 3 to 4 (need 3).
- **Prefill waits out its 900 s window (PF6).** The prefill composite first
  reads more than 2.2 at 1,286 s; the third pod is requested at 2,231 s (945 s
  later) and Ready at 2,351 s; the fourth at 2,831 s. The prefill composite
  reads 5.45 in stage 5 (cap 4, need 3): the EPP's 1.6 × token count (PF3).
- **The router held**: Envoy at most 3.94 CPU of 16, the EPP 2.89 of 4; 0
  `ClientConnectorError`.
- After the load, decode returns to 2 pods by 3,971 s (1 pod per 120 s after
  its 300 s window); prefill keeps 4 for its 3,600 s window.
- The generator's schedule delay reached a maximum of 15.1 s once (p99
  0.09 s); every stage's request count is within 3 sd of its set rate.

**Outcome: problem shown** (A 0.820 in stage 4 with decode one pod under the
need for 120 s and 299 streams cut; A 0.361 in stage 3 while decode caught up).

## Amendments

- 2026-12-01: decode stage 3's need is 3, not 4 (per-stage table and the first bullet of
  "What the run shows"). Its set rate, 19.896 req/s, is 3 × μ_SLO(B) = 3 × 6.632, but
  `stage_table.py` computed `ceil(19.896 / 6.632)` in floating point as `ceil(3.0000000000000004)`.
  The script now treats a ratio within 10⁻⁴ of an integer as that integer (`gen_load.py` rounds
  rates to 4 decimals). Corrected by hand in `stages-decode.json` and `stages-decode.txt`, since
  the raw results are gone. Found by step 6. The outcome does not change.

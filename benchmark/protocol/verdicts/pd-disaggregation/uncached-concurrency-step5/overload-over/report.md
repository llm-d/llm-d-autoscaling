# Step 5, run 4b: overload over the cap (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `overload-over.csv` (85,164 requests, seed 105; `index.json` entry `overload-over`: 1,260 s at 1.2 × μ_SLO(B) = 7.958 req/s, then 1,260 s at 1.5 × C = 59.688 req/s), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed |
| Session | `villardl-20261125-173819-429` |
| Start / end (UTC) | 2026-11-25 22:39:06 / 2026-11-26 00:19:05 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261125-173819-429/results/inference-perf-1795646333-lipvju_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

The blend at 1.2 × μ_SLO(B) (7.96 req/s) for 1,260 s, then at 1.5 × C
(59.69 req/s) for 1,260 s. Decode asks for its cap 72 s into phase 2 and has
5 pods Ready within 210 s; prefill stays at 2 pods throughout. From about
1,440 s the load generator falls behind (send delay up to 1,345 s), and the
router's Envoy restarts at its 8 GiB memory limit. A is 0.997 in phase 1 and
0.004 in phase 2. The prefill pool's figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 7.958 | 7.752 | 26,763 | 16,869 | 9,767 | 0 | 99.7 % | 0.27/0.51/1.16 | 18.2/19.1/28.1 | 2–2 | 2 | 2,520 | 2,520 |
| 2 | 1260 | 59.688 | 32.535 | 15,386 | 6,071 | 40,994 | 36579 error | 0.4 % | 113.52/265.29/334.39 | 35.8/39.7/116.7 | 2–6 | 9 | 7,302 | 5,978 |

- run: 50,761 sent, A 19.5 %, errors {'error': 36579}, requested 9,822 replica-s = 9,822 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 34403 after the last; stages more than 3 sd off their set rate: [2]: FAIL

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 7.958 | 7.752 | 26,763 | 16,869 | 9,767 | 0 | 99.7 % | 0.27/0.51/1.16 | 18.2/19.1/28.1 | 2–2 | 1 | 2,520 | 2,520 |
| 2 | 1260 | 59.688 | 32.535 | 15,386 | 6,071 | 40,994 | 36579 error | 0.4 % | 113.52/265.29/334.39 | 35.8/39.7/116.7 | 2–2 | 4 | 2,520 | 2,520 |

- run: 50,761 sent, A 19.5 %, errors {'error': 36579}, requested 5,040 replica-s = 5,040 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 34403 after the last; stages more than 3 sd off their set rate: [2]: FAIL

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 1450.930 s, p99 1335.844 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 7.96 | 297 | 0.314 | 0.0235 | 7.53 | 2,184 | 0.582 | 0.917 | 0.784 | 0.941 | 0.949 | 40,795 | 25,656 | 25,656 | 1.09 |
| 2 | 59.7 | 0 | 0 | 0.0121 | 0 | 2,307 | 0 | 0 | 0 | 1.45 | 1.45 | 0 | 56,687 | 56,687 | 1.51 |

## What the run shows

The run shows a problem when the trigger reads 0 or falls while the load
holds, or replicas stop below `maxReplicaCount`. **Problem shown**; most of
phase 2 is inconclusive.

- **Gate: the generator fell behind** from about 1,440 s: the median send
  delay is 226 s at 1,680 to 1,920 s and 1,076 s at 2,400 to 2,520 s; phase 2
  sent 32.5 of the scheduled 59.7 req/s, and 34,403 requests went out after the
  schedule's end. As in run 4a the stall comes with the overload's mass
  timeouts (36,579 `TimeoutError`); by the same conservative rule the run is
  reported, not rerun, and only the first 180 s of phase 2 are read as open
  loop.
- **Decode reaches the cap's ask at once.** The decode composite reads up to
  7.95; requested replicas go 2 → 6 at 1,332 s (72 s into phase 2), 5 are Ready
  at 1,542 s, the sixth at 2,412 s.
- **Prefill never scales.** The prefill composite reads more than 2.2 from
  1,287 s and up to 9.67, but its 900 s window outlasts the open-loop part of
  the phase and the generator's stall resets it: prefill stays at 2 pods (need
  4 at 1.5 × C, the cap) for the whole run (PF6).
- **The router fails under the backlog.** Envoy's working set reached 7.89 GiB
  of its 8 GiB limit and the container restarted at 23:17:45 UTC ("Error",
  about 2,380 s into the run); the EPP's reached 7.62 GiB of 8 GiB. From
  2,442 s the decode composite reads under 0.5 with requests still queued at
  the client: the trigger falls while the (late) load holds, because the router
  passes nothing (P7). Decode then sheds pods from 2,772 s. 2,742
  `ClientConnectorError` follow the restart.
- Envoy's CPU stayed at or below 1.32 of its 16 CPU.

**Outcome: problem shown** (prefill held at 2 pods against a need of 4 by its
900 s window; at 1.5 × C the router's Envoy restarted at its memory limit and
the decode trigger fell to 0 with requests outstanding), **with the generator
behind from about 1,440 s** (gate failed; the rest is inconclusive).

## Amendments

None.

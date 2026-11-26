# Step 5, run 8: bursty (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `bursty.csv` (223,750 requests, seed 108; `index.json` entry `bursty`: 4,320 s at 0.2 × C, then 3 × (1,035 s at 0.7 × C = 27.854 req/s, 4,320 s at 0.2 × C = 7.958 req/s)), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed; harness 32 CPU / 512 Gi |
| Session | `villardl-20261125-225351-559` |
| Start / end (UTC) | 2026-11-26 03:54:44 / 2026-11-26 09:35:23 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261125-225351-559/results/inference-perf-1795665260-nxer3a_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

The blend at 0.2 × C (7.96 req/s), with three 1,035 s spikes at 0.7 × C
(27.85 req/s), each followed by 4,320 s at 0.2 × C. In each spike decode
climbs from 2 to 6 pods, but A is 0.037 to 0.042: the backlog built on 2 pods
in the spike's first minutes does not clear before it ends. Prefill adds a third
pod only at the spike's end. Quiet phases hold A 0.950 to 0.985. Every decode
scale-down cuts streams. The prefill pool's figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 4320 | 7.958 | 7.945 | 27,792 | 17,096 | 34,323 | 0 | 99.7 % | 0.26/0.52/1.17 | 18.4/19.3/27.4 | 2–2 | 2 | 8,640 | 8,640 |
| 2 | 1035 | 27.854 | 27.774 | 96,998 | 55,993 | 28,746 | 907 error | 3.7 % | 119.12/158.52/198.17 | 35.8/38.7/54.4 | 2–6 | 5 | 5,086 | 4,520 |
| 3 | 4320 | 7.958 | 7.976 | 27,671 | 16,990 | 34,455 | 240 error | 97.6 % | 0.22/0.41/10.56 | 18.4/19.3/32.1 | 2–6 | 2 | 11,441 | 11,441 |
| 4 | 1035 | 27.854 | 27.495 | 96,272 | 57,969 | 28,457 | 252 error | 4.2 % | 97.90/154.47/190.78 | 35.2/38.2/53.8 | 2–6 | 5 | 5,194 | 4,677 |
| 5 | 4320 | 7.958 | 7.964 | 27,286 | 17,138 | 34,404 | 223 error | 98.5 % | 0.22/0.39/1.11 | 18.4/19.6/28.7 | 2–6 | 2 | 11,280 | 11,280 |
| 6 | 1035 | 27.854 | 27.798 | 96,054 | 41,286 | 28,771 | 4682 error | 3.7 % | 157.22/189.72/209.84 | 36.2/38.7/53.9 | 2–5 | 5 | 4,719 | 3,879 |
| 7 | 4320 | 7.958 | 8.008 | 28,154 | 16,889 | 34,594 | 227 error | 95.0 % | 0.22/0.48/117.47 | 18.3/19.5/37.9 | 2–6 | 2 | 11,515 | 11,209 |

- run: 223,750 sent, A 61.7 %, errors {'error': 6531}, requested 57,875 replica-s = 57,875 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 4320 | 7.958 | 7.945 | 27,792 | 17,096 | 34,323 | 0 | 99.7 % | 0.26/0.52/1.17 | 18.4/19.3/27.4 | 2–2 | 1 | 8,640 | 8,640 |
| 2 | 1035 | 27.854 | 27.774 | 96,998 | 55,993 | 28,746 | 907 error | 3.7 % | 119.12/158.52/198.17 | 35.8/38.7/54.4 | 2–3 | 2 | 2,187 | 2,070 |
| 3 | 4320 | 7.958 | 7.976 | 27,671 | 16,990 | 34,455 | 240 error | 97.6 % | 0.22/0.41/10.56 | 18.4/19.3/32.1 | 2–3 | 1 | 12,443 | 12,443 |
| 4 | 1035 | 27.854 | 27.495 | 96,272 | 57,969 | 28,457 | 252 error | 4.2 % | 97.90/154.47/190.78 | 35.2/38.2/53.8 | 2–2 | 2 | 2,183 | 2,070 |
| 5 | 4320 | 7.958 | 7.964 | 27,286 | 17,138 | 34,404 | 223 error | 98.5 % | 0.22/0.39/1.11 | 18.4/19.6/28.7 | 2–3 | 1 | 12,395 | 12,373 |
| 6 | 1035 | 27.854 | 27.798 | 96,054 | 41,286 | 28,771 | 4682 error | 3.7 % | 157.22/189.72/209.84 | 36.2/38.7/53.9 | 2–2 | 2 | 2,179 | 2,070 |
| 7 | 4320 | 7.958 | 8.008 | 28,154 | 16,889 | 34,594 | 227 error | 95.0 % | 0.22/0.48/117.47 | 18.3/19.5/37.9 | 2–3 | 1 | 12,573 | 12,476 |

- run: 223,750 sent, A 61.7 %, errors {'error': 6531}, requested 52,600 replica-s = 52,600 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 3.963 s, p99 0.152 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 7.96 | 322 | 0.347 | 0.0235 | 8.1 | 2,184 | 0.631 | 0.987 | 0.866 | 0.941 | 0.987 | 47,055 | 27,447 | 27,447 | 1.25 |
| 2 | 27.9 | 3,498 | 0.995 | 0.0495 | 27.8 | 2,274 | 6.86 | 3.52 | 7.46 | 5.94 | 7.46 | 156,265 | 116,859 | 116,859 | 4.16 |
| 3 | 7.96 | 340 | 0.36 | 0.0236 | 8.1 | 2,164 | 0.667 | 0.977 | 0.901 | 0.942 | 0.978 | 43,739 | 27,811 | 27,811 | 1.17 |
| 4 | 27.9 | 3,430 | 0.996 | 0.0492 | 28 | 2,170 | 6.73 | 3.39 | 7.47 | 5.91 | 7.47 | 154,766 | 120,886 | 120,886 | 4.12 |
| 5 | 7.96 | 304 | 0.329 | 0.0235 | 7.8 | 2,177 | 0.595 | 0.948 | 0.822 | 0.941 | 0.954 | 43,880 | 27,073 | 27,073 | 1.17 |
| 6 | 27.9 | 2,691 | 0.797 | 0.0497 | 28.1 | 2,570 | 5.28 | 4.03 | 4.98 | 4.97 | 5.28 | 160,698 | 91,624 | 91,624 | 4.28 |
| 7 | 7.96 | 302 | 0.327 | 0.0235 | 7.6 | 2,098 | 0.591 | 0.89 | 0.818 | 0.941 | 0.953 | 42,197 | 28,439 | 28,439 | 1.12 |

## What the run shows

The run shows a problem when A < X in a quiet phase, or requests fail at a
scale-down. **Problem shown**: 689 streams were cut at decode scale-downs in
the quiet phases (PF9); the quiet phases' A stays at or above X (0.976, 0.985,
0.950), and the spikes are lost (A 0.037 to 0.042).

| Cycle | Spike (s) | Decode: first request after spike start / 6th pod Ready | Prefill 3rd pod requested / Ready | A spike (1st half / 2nd half) | Requests failed | A quiet | Cut at scale-down (quiet) |
|---|---|---|---|---|---|---|---|
| 1 | 4,320–5,355 | 52 s / 5,152 s | 5,272 / 5,392 s (after the spike) | 0.073 / 0.000 | 907 timeouts | 0.976 | 240 |
| 2 | 9,675–10,710 | 97 s / 10,432 s | 10,612 / 10,732 s (after) | 0.085 / 0.000 | 252 timeouts | 0.985 | 223 |
| 3 | 15,030–16,065 | 82 s / 16,492 s (after; the 5th took 600 s) | 15,952 / 16,192 s (after) | 0.074 / 0.000 | 4,682 timeouts | 0.950 | 226 |

(From [`scale-events.json`](scale-events.json), the per-stage tables and the
per-request records.)

- **Decode reacts within 52 to 97 s and reaches the cap; the spike still
  fails.** The spike needs 5 decode pods (27.85 / 6.632) and 2 prefill pods.
  For the first 100 to 300 s 2 to 4 decode pods face 2.1 to 4.2 × their
  capacity; the queue that builds there (TTFT p50 98 to 157 s) outlasts the
  spike. A in the spikes' second halves is 0.000 although decode then has 5 to
  6 pods: the requests are the backlog's. Prefill runs at 0.92 of 2 pods' knee
  (27.85 / 30.41) throughout each spike, and its third pod comes 937 to 952 s
  in (PF6), Ready after the spike.
- **Releasing capacity.** Decode returns from 6 to 2 pods 517 to 937 s after
  each spike (300 s window, 1 pod per 120 s); prefill holds its third pod 3,817
  to 3,967 s after each spike (3,600 s window).
- **Scale-downs cut streams (PF9).** All 689 `ClientPayloadError` fall in the
  quiet phases, at the decode scale-downs after each spike (240, 223, 226).
- Cost: 110,475 GPU-s (52,600 prefill + 57,875 decode replica-seconds), with
  2 + 2 pods held through the 4,320 s quiet phases that need 1 decode and 1
  prefill pod (floor 2 each).
- The router held: Envoy at most 3.60 CPU and 0.74 GiB, the EPP 2.89 CPU and 3.53 GiB, no restart (`kube_pod_container_status_restarts_total`); no
  `ClientConnectorError`. The generator kept up (every phase within 3 sd).

**Outcome: problem shown** (689 streams cut at scale-downs; every spike lost to
the backlog built while decode scaled and prefill waited out its window).

## Amendments

None.

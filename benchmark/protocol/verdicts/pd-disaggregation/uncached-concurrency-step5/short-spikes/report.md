# Step 5, run 9: short spikes (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `short-spikes.csv` (195,186 requests, seed 109; `index.json` entry `short-spikes`: 300 s at 0.2 × C, then 6 × (517 s at 0.7 × C = 27.854 req/s, 1,800 s at 0.2 × C), the last gap 4,320 s), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed; harness 32 CPU / 512 Gi |
| Session | `villardl-20261126-075121-914` |
| Start / end (UTC) | 2026-11-26 12:52:17 / 2026-11-26 17:31:57 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261126-075121-914/results/inference-perf-1795697513-zwv8q9_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

The blend at 0.2 × C, with six 517 s spikes at 0.7 × C separated by 1,800 s
gaps at 0.2 × C, then 4,320 s at 0.2 × C. Each spike sends decode from 2 to
6 pods, the sixth Ready after the spike ended, and decode is back at 2 before
the next spike; prefill never leaves 2. Spikes hold A 0.065 to 0.081; gaps
0.867 to 0.891, the misses in each gap's first 10 minutes. The prefill pool's
figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 7.958 | 7.703 | 27,006 | 16,468 | 2,311 | 0 | 99.6 % | 0.29/0.59/1.18 | 17.9/19.9/29.4 | 2–2 | 2 | 600 | 600 |
| 2 | 517 | 27.854 | 28.159 | 96,933 | 49,280 | 14,558 | 1551 error | 7.3 % | 138.77/215.67/275.52 | 34.2/36.9/48.5 | 2–4 | 5 | 2,037 | 1,638 |
| 3 | 1800 | 7.958 | 7.923 | 28,067 | 16,242 | 14,262 | 254 error | 87.0 % | 0.28/10.53/184.43 | 18.1/25.8/35.3 | 2–6 | 2 | 6,780 | 6,567 |
| 4 | 517 | 27.854 | 27.747 | 95,323 | 54,629 | 14,345 | 720 error | 7.6 % | 137.51/174.85/201.22 | 35.9/38.9/53.9 | 2–6 | 5 | 2,267 | 1,704 |
| 5 | 1800 | 7.958 | 8.133 | 28,413 | 16,984 | 14,640 | 226 error | 88.7 % | 0.27/1.26/121.61 | 18.2/26.3/40.8 | 2–6 | 2 | 6,854 | 6,854 |
| 6 | 517 | 27.854 | 28.124 | 96,469 | 52,213 | 14,540 | 1205 error | 6.5 % | 139.19/181.11/239.81 | 35.6/38.9/53.2 | 2–5 | 5 | 2,122 | 1,707 |
| 7 | 1800 | 7.958 | 8.002 | 27,737 | 16,804 | 14,404 | 225 error | 87.3 % | 0.28/16.80/144.20 | 18.2/25.9/32.3 | 2–6 | 2 | 6,815 | 6,682 |
| 8 | 517 | 27.854 | 27.654 | 96,104 | 49,846 | 14,297 | 1205 error | 8.0 % | 141.23/183.22/215.58 | 35.7/38.6/53.3 | 2–4 | 5 | 2,073 | 1,651 |
| 9 | 1800 | 7.958 | 7.881 | 27,242 | 16,648 | 14,185 | 212 error | 86.7 % | 0.28/19.37/136.29 | 18.0/29.1/42.2 | 2–6 | 2 | 6,850 | 6,705 |
| 10 | 517 | 27.854 | 27.764 | 97,348 | 57,457 | 14,354 | 276 error | 6.8 % | 128.71/161.91/197.21 | 35.6/38.9/53.9 | 2–5 | 5 | 2,164 | 1,739 |
| 11 | 1800 | 7.958 | 7.906 | 26,801 | 16,814 | 14,230 | 195 error | 89.1 % | 0.27/1.18/99.56 | 18.0/26.8/37.8 | 2–6 | 2 | 6,765 | 6,631 |
| 12 | 517 | 27.854 | 28.294 | 96,347 | 49,493 | 14,628 | 1581 error | 8.1 % | 142.65/189.86/234.57 | 35.7/38.7/53.5 | 2–5 | 5 | 2,093 | 1,724 |
| 13 | 4320 | 7.958 | 7.970 | 27,828 | 16,906 | 34,432 | 264 error | 94.3 % | 0.27/0.77/130.89 | 18.3/19.8/29.9 | 2–6 | 2 | 11,799 | 11,682 |

- run: 195,186 sent, A 53.3 %, errors {'error': 7914}, requested 59,219 replica-s = 59,219 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 7.958 | 7.703 | 27,006 | 16,468 | 2,311 | 0 | 99.6 % | 0.29/0.59/1.18 | 17.9/19.9/29.4 | 2–2 | 1 | 600 | 600 |
| 2 | 517 | 27.854 | 28.159 | 96,933 | 49,280 | 14,558 | 1551 error | 7.3 % | 138.77/215.67/275.52 | 34.2/36.9/48.5 | 2–2 | 2 | 1,034 | 1,034 |
| 3 | 1800 | 7.958 | 7.923 | 28,067 | 16,242 | 14,262 | 254 error | 87.0 % | 0.28/10.53/184.43 | 18.1/25.8/35.3 | 2–2 | 1 | 3,600 | 3,600 |
| 4 | 517 | 27.854 | 27.747 | 95,323 | 54,629 | 14,345 | 720 error | 7.6 % | 137.51/174.85/201.22 | 35.9/38.9/53.9 | 2–2 | 2 | 1,034 | 1,034 |
| 5 | 1800 | 7.958 | 8.133 | 28,413 | 16,984 | 14,640 | 226 error | 88.7 % | 0.27/1.26/121.61 | 18.2/26.3/40.8 | 2–2 | 1 | 3,600 | 3,600 |
| 6 | 517 | 27.854 | 28.124 | 96,469 | 52,213 | 14,540 | 1205 error | 6.5 % | 139.19/181.11/239.81 | 35.6/38.9/53.2 | 2–2 | 2 | 1,034 | 1,034 |
| 7 | 1800 | 7.958 | 8.002 | 27,737 | 16,804 | 14,404 | 225 error | 87.3 % | 0.28/16.80/144.20 | 18.2/25.9/32.3 | 2–2 | 1 | 3,600 | 3,600 |
| 8 | 517 | 27.854 | 27.654 | 96,104 | 49,846 | 14,297 | 1205 error | 8.0 % | 141.23/183.22/215.58 | 35.7/38.6/53.3 | 2–2 | 2 | 1,034 | 1,034 |
| 9 | 1800 | 7.958 | 7.881 | 27,242 | 16,648 | 14,185 | 212 error | 86.7 % | 0.28/19.37/136.29 | 18.0/29.1/42.2 | 2–2 | 1 | 3,600 | 3,600 |
| 10 | 517 | 27.854 | 27.764 | 97,348 | 57,457 | 14,354 | 276 error | 6.8 % | 128.71/161.91/197.21 | 35.6/38.9/53.9 | 2–2 | 2 | 1,034 | 1,034 |
| 11 | 1800 | 7.958 | 7.906 | 26,801 | 16,814 | 14,230 | 195 error | 89.1 % | 0.27/1.18/99.56 | 18.0/26.8/37.8 | 2–2 | 1 | 3,600 | 3,600 |
| 12 | 517 | 27.854 | 28.294 | 96,347 | 49,493 | 14,628 | 1581 error | 8.1 % | 142.65/189.86/234.57 | 35.7/38.7/53.5 | 2–2 | 2 | 1,034 | 1,034 |
| 13 | 4320 | 7.958 | 7.970 | 27,828 | 16,906 | 34,432 | 264 error | 94.3 % | 0.27/0.77/130.89 | 18.3/19.8/29.9 | 2–2 | 1 | 8,640 | 8,640 |

- run: 195,186 sent, A 53.3 %, errors {'error': 7914}, requested 33,444 replica-s = 33,444 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 3.183 s, p99 0.141 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 7.96 | 304 | 0.328 | 0.0235 | 7.69 | 2,220 | 0.597 | 0.953 | 0.821 | 0.941 | 0.965 | 42,671 | 21,678 | 21,678 | 1.14 |
| 2 | 27.9 | 2,449 | 0.963 | 0.0485 | 28.6 | 2,224 | 4.8 | 3.55 | 4.81 | 3.88 | 4.88 | 163,358 | 64,382 | 64,382 | 4.35 |
| 3 | 7.96 | 325 | 0.35 | 0.0235 | 8.26 | 2,145 | 0.637 | 0.989 | 0.876 | 0.941 | 0.989 | 47,409 | 27,559 | 27,559 | 1.26 |
| 4 | 27.9 | 2,627 | 0.889 | 0.0498 | 27.3 | 2,281 | 5.15 | 3.48 | 5.14 | 4.61 | 5.35 | 154,061 | 69,428 | 69,428 | 4.1 |
| 5 | 7.96 | 315 | 0.343 | 0.0235 | 7.91 | 2,129 | 0.618 | 0.939 | 0.858 | 0.941 | 0.967 | 44,093 | 28,293 | 28,293 | 1.17 |
| 6 | 27.9 | 2,579 | 0.92 | 0.0498 | 27.9 | 2,283 | 5.06 | 3.55 | 5.03 | 4.36 | 5.09 | 155,124 | 69,577 | 69,577 | 4.13 |
| 7 | 7.96 | 313 | 0.342 | 0.0235 | 7.96 | 2,147 | 0.613 | 0.954 | 0.855 | 0.941 | 0.967 | 47,203 | 27,830 | 27,830 | 1.26 |
| 8 | 27.9 | 2,640 | 0.992 | 0.0495 | 27.7 | 2,211 | 5.18 | 3.41 | 4.96 | 3.96 | 5.18 | 156,275 | 67,381 | 67,381 | 4.16 |
| 9 | 7.96 | 312 | 0.332 | 0.0235 | 7.72 | 2,167 | 0.611 | 0.933 | 0.829 | 0.941 | 0.952 | 41,232 | 26,692 | 26,692 | 1.1 |
| 10 | 27.9 | 2,595 | 0.897 | 0.0496 | 28.1 | 2,232 | 5.09 | 3.49 | 5.04 | 4.47 | 5.1 | 161,622 | 76,022 | 76,022 | 4.31 |
| 11 | 7.96 | 313 | 0.338 | 0.0235 | 8.04 | 2,188 | 0.614 | 0.982 | 0.845 | 0.941 | 0.984 | 46,283 | 25,912 | 25,912 | 1.23 |
| 12 | 27.9 | 2,617 | 0.921 | 0.0494 | 28.4 | 2,262 | 5.13 | 3.58 | 5.04 | 4.32 | 5.14 | 157,331 | 68,907 | 68,907 | 4.19 |
| 13 | 7.96 | 345 | 0.363 | 0.0235 | 8.33 | 2,096 | 0.676 | 0.974 | 0.908 | 0.941 | 0.976 | 43,635 | 28,977 | 28,977 | 1.16 |

## What the run shows

The run shows a problem when A < X in a gap, or requests fail at a scale-down.
**Problem shown**, both: A is 0.867 to 0.891 in every gap, and 1,322 streams
were cut at decode scale-downs, all in gaps (PF9).

- **Every spike causes a scale-up; none is caught.** Decode asks for a third
  or fourth pod 64 to 254 s into each spike (spike starts at 300, 2,617, 4,934,
  7,251, 9,568, 11,885 s; first requests at 364, 2,704, 4,999, 7,339, 9,619,
  11,959 s) and for the sixth 207 to 724 s after the spike ended; only 4 to 5
  pods are Ready inside any spike ([`scale-events.json`](scale-events.json)).
  The spikes' A is 0.065 to 0.081, with 6,539 timeouts. A spike needs 5 decode
  pods and 2 prefill pods.
- **Decode does not ratchet.** After each spike it sheds one pod per 120 s
  after its 300 s window and is back at 2 pods 1,000 to 1,300 s after the
  spike's start, before the next one (the gap is 1,800 s). Prefill's 900 s
  window outlasts every 517 s spike: prefill holds 2 pods for the whole run,
  its need in a spike (PF6, here harmless).
- **The gaps pay for the spikes.** In the first 600 s after a spike, A is
  0.660 (after spike 1), 0.711 (spike 2) and 0.599 (spike 6): the spike's
  backlog drains into the gap (TTFT p99 99.6 to 184 s in the gaps); in the
  rest of each gap, 0.974 to 0.989. The 1,322 `ClientPayloadError` fall at the
  decode scale-downs in the gaps; 52 timeouts and 1 HTTP 502 also fall in
  gaps.
- After the last spike, decode is back at 2 pods at 13,459 s (1,057 s after the spike ended) and stays there
  (see the figure); prefill never left 2.
- Cost: 59,219 decode and 33,444 prefill replica-seconds (92,663 GPU-s).
- The generator kept up (every phase within 3 sd of its rate).

**Outcome: problem shown** (A 0.867 to 0.891 in every gap, from the spikes'
backlog; 1,322 streams cut at scale-downs; spikes at A 0.065 to 0.081).

## Amendments

None.

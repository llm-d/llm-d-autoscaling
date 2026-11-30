# Step 5, run 3: mix-shift at constant rate (pd-disaggregation/uncached-concurrency)

Part of the [step 5 summary](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Namespace | `step5-uncached-concurrency-20261125`, Kubernetes v1.32.9 (OpenShift) |
| Scenario / overlay | `staging/pd-disaggregation/uncached-concurrency.yaml` at `2e607e4a` / `ocp/vllm-rdma.yaml` (the `--set` flags are in the summary) |
| Model / GPU | deepseek-ai/DeepSeek-V2-Lite bf16 / 1 × NVIDIA H100 80GB HBM3 per replica, both roles |
| Images, KEDA | as in the summary header |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Profile / load | [`profile.yaml`](profile.yaml); `mixshift.csv` (43,725 requests, seed 103; `index.json` entry `mixshift`: 11.478 req/s = 0.5 × 6 × min μ_SLO(m), one 1,260 s phase per mix), client timeout 311 s; schedule in [`load.json`](load.json) |
| Arm | active: both ScaledObjects pinned at `minReplicaCount` (2) for 300 s, then resumed |
| Session | `villardl-20261125-092716-440` |
| Start / end (UTC) | 2026-11-25 14:28:07 / 2026-11-25 15:32:40 (inference-perf stage 0, with the drain) |
| Raw results | `benchmark/results/villardl-20261125-092716-440/results/inference-perf-1795616868-h8tgnm_1/` (not committed); its `per_request_lifecycle_metrics.json` is slimmed: `chunk_times` and `output_token_times` cut to their first and last entries, which is all TTFT and TPOT need (the full file was too large to copy) |

![load vs supply, decode pool](load-vs-supply-decode.svg)

One request rate, 11.48 req/s, through three 1,260 s phases: 8192:256,
2048:2048, then 256:4096. Decode holds its floor of 2 for the first two phases
and climbs to 6 in the third (need 3), then sheds pods before the phase ends.
Prefill climbs to its cap of 4 in phase 1 (need 2) and holds it into phase 3.
A is 0.922, 0.999 and 0.723. The prefill pool's figure is the second one.

![load vs supply, prefill pool](load-vs-supply-prefill.svg)

## Per stage, decode pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 11.478 | 11.494 | 94,146 | 3,503 | 14,482 | 0 | 92.2 % | 0.44/1.59/7.12 | 8.7/10.8/14.9 | 2–2 | 1 | 2,520 | 2,520 |
| 2 | 1260 | 11.478 | 11.638 | 23,835 | 23,864 | 14,664 | 0 | 99.9 % | 0.24/0.32/0.42 | 23.5/24.5/26.3 | 2–2 | 2 | 2,520 | 2,520 |
| 3 | 1260 | 11.478 | 11.571 | 2,875 | 45,938 | 14,579 | 427 error | 72.3 % | 0.17/51.97/77.76 | 26.8/48.7/61.0 | 2–6 | 3 | 6,353 | 5,328 |

- run: 43,725 sent, A 88.1 %, errors {'error': 427}, requested 11,393 replica-s = 11,393 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

## Per stage, prefill pool

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1260 | 11.478 | 11.494 | 94,146 | 3,503 | 14,482 | 0 | 92.2 % | 0.44/1.59/7.12 | 8.7/10.8/14.9 | 2–3 | 2 | 2,882 | 2,601 |
| 2 | 1260 | 11.478 | 11.638 | 23,835 | 23,864 | 14,664 | 0 | 99.9 % | 0.24/0.32/0.42 | 23.5/24.5/26.3 | 3–4 | 1 | 5,040 | 4,907 |
| 3 | 1260 | 11.478 | 11.571 | 2,875 | 45,938 | 14,579 | 427 error | 72.3 % | 0.17/51.97/77.76 | 26.8/48.7/61.0 | 4–4 | 1 | 5,040 | 5,040 |

- run: 43,725 sent, A 88.1 %, errors {'error': 427}, requested 12,962 replica-s = 12,962 GPU-s at 1 GPU per replica
- placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

- GPU clocks: the lowest SM clock of any GPU the namespace held during the run was 1,980 MHz (DCGM, [`gpu-clocks.txt`](gpu-clocks.txt); a throttled GPU reads 495 MHz).
- the generator kept up: `schedule_delay_seconds` max 7.844 s, p99 0.089 s.
- no eviction, OOM kill or image pull failure of a serving pod during the run ([`events.txt`](events.txt)).

## Triggers per stage

Means over the last 120 s of each stage or phase ([`terms.json`](terms.json), from `triggers/`). `term_*` are the decode formula's four terms; `composite` is each formula evaluated on the exported series (`triggers/<pool>/composite.json`).

| phase | req/s | decode.conc | decode.kv | decode.itl | decode.lam | decode.gen_over_ok | decode.term_conc | decode.term_lam | decode.term_kv | decode.term_itl | decode.composite | prefill.offered | prefill.comp | prefill.done | prefill.composite |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 11.5 | 28.9 | 0.0907 | 0.0169 | 11.5 | 256 | 0.0566 | 0.164 | 0.227 | 0.675 | 0.675 | 152,563 | 95,055 | 95,055 | 4.06 |
| 2 | 11.5 | 544 | 0.639 | 0.0236 | 11.5 | 2,057 | 1.07 | 1.32 | 1.6 | 0.944 | 1.6 | 38,035 | 23,349 | 23,349 | 1.01 |
| 3 | 11.5 | 767 | 0.294 | 0.0235 | 11.3 | 4,158 | 1.5 | 2.61 | 1.7 | 2.17 | 2.61 | 4,683 | 2,995 | 2,995 | 0.125 |

## What the run shows

The run shows a problem when A < X once settled, or settled replicas differ from
the need by more than the configuration's headroom. **Problem shown**, in all
three phases.

| Phase | Mix | Decode need / settled Ready | Prefill need / settled Ready | A, first half | A, second half |
|---|---|---|---|---|---|
| 1 | 8192:256 | 1 (floor 2) / 2 | 2 / 2, then 3 from 1,208 s | 0.923 | 0.921 |
| 2 | 2048:2048 | 2 / 2 | 1 (floor 2) / 3 to 4 | 0.999 | 0.999 |
| 3 | 256:4096 | 3 / 6, then 5 and 4 | 1 (floor 2) / 4 | 0.501 | 0.946 |

(Needs: `ceil(q / μ_SLO)` with each pool's knees, `index.json` and
`index-prefill.json`; halves of 630 s, from the per-request records.)

- **Phase 1 misses X with prefill at its need.** Two prefill pods serve
  94,146 client prompt tokens/s (0.72 × two pods' knee), yet A is 0.92 and
  TTFT p99 7.1 s. The router splits the load about 2:1: at 600 s and 1,150 s
  one prefill pod computes 61,239 and 64,366 tok/s (its knee is 65,356), the
  other 31,042 and 29,490 (`vllm:prompt_tokens_total`, 2 m rates). The cause of
  the imbalance is not measured. The prefill ScaledObject asks for 4 (composite
  4.06, with the EPP's 1.6 × token count, PF3) and gets a third pod at 968 s,
  Ready at 1,208 s, after phase 1's misses.
- **Decode reads the mix change but lands one phase late, then over- and
  under-shoots in phase 3.** At the switch to 256:4096 (2,520 s) decode asks
  for 3 at 2,648 s, for 5 at 2,768 s and 6 at 2,948 s; the extra pods are Ready
  180 to 420 s later (3,188 and 3,248 s). The composite then reads 2.61 over
  the last 120 s (need 3) and decode sheds pods at 3,608, 3,728 and 3,848 s.
  The decode triggers at the switch (exported series, 15 s samples): at
  2,528 s and 2,588 s `gen / ok` still reads 2,069 and 2,223 tokens (phase
  2's completions fill the 5 m windows), so the offered-output term reads
  1.46 and 1.47 against the phase's need of 3. From 2,648 s `conc` (2.54 to
  4.92) and `itl` (1.81 to 4.84 on 3 pods) take over and ask for 5 to 6, and
  `gen / ok` overshoots to 5,621 tokens at 2,888 s (above the 4,096 maximum),
  since the 5 m `gen` window counts tokens of requests that `ok` has not yet
  counted (P8, step 1).
- **Prefill does not release (by design).** Its 3,600 s scale-down window
  holds 4 pods from 1,388 s to 4,928 s, through phases 2 and 3 where the need
  is the floor of 2: 2,520 prefill replica-seconds above the floor in phase 2
  and 2,520 in phase 3.
- **Scale-downs cut streams (PF9).** All 361 `ClientPayloadError` are in phase
  3, while decode sheds pods 6 → 5 → 4; 66 requests time out in phase 3's
  first half.
- The router held: Envoy at most 3.43 CPU (of 16), EPP 2.89 (of 4).

**Outcome: problem shown** (A 0.92 in phase 1 with prefill at its need and a
2:1 router split; A 0.50 in the first half of phase 3 while decode catches up;
prefill at 4 where 2 suffice in phases 2 and 3).

## Amendments

None.

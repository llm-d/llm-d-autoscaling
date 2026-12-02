# Run decode-blend: knee, decode blend (step 5)

Part of the [coordinator-kv step 5 evaluation](../../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-decode-blend` (`gen_load.py knee --mix blend --estimate 1.411`): four 300 s stages at 0.8466, 1.1288, 1.411, 1.7637 req/s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | decode pinned at 1, prefill pinned at 4 (`autoscaling.keda.sh/paused-replicas`) |
| Session | `moabdi-20261130-224517-924` (03:45 to 04:13 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply](load-vs-supply.svg)

One decode pod received blend requests at four rising rates with the other role
pinned large. Attainment per stage: 99.2, 99.7, 89.3, 0.5 %. The KEDA panels show
what the paused ScaledObject read; it did not act.

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 0.847 | 0.827 | 2,848 | 1,768 | 248 | 0 | 99.2 % | 0.22/1.04/1.91 | 21.2/21.7/22.8 | 1.0–1.0 | – | – | 300 |
| 2 | 300 | 1.129 | 1.093 | 3,688 | 2,396 | 328 | 0 | 99.7 % | 0.23/1.06/1.13 | 25.6/26.3/27.3 | 1.0–1.0 | – | – | 300 |
| 3 | 300 | 1.411 | 1.463 | 4,732 | 3,350 | 439 | 0 | 89.3 % | 0.26/2.28/7.01 | 29.9/35.3/40.5 | 1.0–1.0 | – | – | 300 |
| 4 | 300 | 1.764 | 1.860 | 6,948 | 3,779 | 558 | 0 | 0.5 % | 64.42/104.08/108.45 | 35.3/38.4/50.2 | 1.0–1.0 | – | – | 300 |

Decode KV usage (`decode-kv-usage-2m`, mean over each stage after its first 60 s): 0.284, 0.538, 0.774, 0.986. Interpolated at 0.7 × μ_SLO (0.882 req/s) **0.337**, at μ_SLO **0.645**.

**Outcome: as expected.** μ_SLO = **1.260 req/s** (A crosses 0.95 between stages 2 and 3), 1.08 × blis's 1.165. 1,573 sent, 0 errors. Latency is
derived from each record's token times with the server's
`usage.completion_tokens` as the output length (summary, "Decisions"). The estimate is the protocol's blend rule over the measured per-mix knees, 1 / mean(1/3.291, 1/1.169, 1/1.034) = 1.411 req/s. This knee sets C = maxReplicaCount × μ_SLO(B) = 4 × 1.260 = 5.04 req/s for the run set.

Files: [`stages.json`](stages.json), [`load-vs-supply.csv`](load-vs-supply.csv),
[`scaledobject.json`](scaledobject.json), `triggers/` (each trigger, and the
Ready replicas of both roles summed over revisions), the llm-d-benchmark report.

## Amendments

None.

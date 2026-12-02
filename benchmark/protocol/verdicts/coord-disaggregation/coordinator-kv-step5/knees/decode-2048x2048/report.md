# Run decode-2048x2048: knee, decode 2048:2048 (step 5)

Part of the [coordinator-kv step 5 evaluation](../../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-decode-2048x2048` (`gen_load.py knee --mix 2048:2048 --estimate 1.4`): four 300 s stages at 0.84, 1.12, 1.4, 1.75 req/s, client timeout 157 s, [`profile.yaml`](profile.yaml) |
| Arm | decode pinned at 1, prefill pinned at 4 (`autoscaling.keda.sh/paused-replicas`) |
| Session | `moabdi-20261130-214253-618` (02:42 to 03:09 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply](load-vs-supply.svg)

One decode pod received 2048:2048 requests at four rising rates with the other role
pinned large. Attainment per stage: 100.0, 100.0, 86.3, 13.8 %. The KEDA panels show
what the paused ScaledObject read; it did not act.

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 0.840 | 0.860 | 1,761 | 1,761 | 258 | 0 | 100.0 % | 0.22/0.31/0.48 | 22.1/24.6/25.2 | 1.0–1.0 | – | – | 300 |
| 2 | 300 | 1.120 | 1.100 | 2,253 | 2,253 | 330 | 0 | 100.0 % | 0.23/0.31/0.41 | 26.3/28.0/29.5 | 1.0–1.0 | – | – | 300 |
| 3 | 300 | 1.400 | 1.290 | 2,642 | 2,642 | 387 | 0 | 86.3 % | 0.27/3.74/6.78 | 32.9/36.1/36.8 | 1.0–1.0 | – | – | 300 |
| 4 | 300 | 1.750 | 1.743 | 2,963 | 2,963 | 523 | 89 error | 13.8 % | 46.41/86.07/91.19 | 37.4/39.6/57.8 | 1.0–1.0 | – | – | 300 |

Decode KV usage (`decode-kv-usage-2m`, mean over each stage after its first 60 s): 0.393, 0.588, 0.896, 0.960. At μ_SLO **0.700** (interpolated between stages 2 and 3); at 0.7 × μ_SLO (0.819 req/s, just below stage 1) **0.359**, extrapolated linearly from stages 1 and 2.

**Outcome: as expected.** μ_SLO = **1.169 req/s** (A crosses 0.95 between stages 2 and 3), 1.17 × blis's 1.000. 1,498 sent, 89 errors. Latency is
derived from each record's token times with the server's
`usage.completion_tokens` as the output length (summary, "Decisions"). Second attempt: the first, at the blis estimate (1.0 req/s), passed every stage (A 1.000 up to 1.18 req/s) and is listed under the summary's discarded attempts.

Files: [`stages.json`](stages.json), [`load-vs-supply.csv`](load-vs-supply.csv),
[`scaledobject.json`](scaledobject.json), `triggers/` (each trigger, and the
Ready replicas of both roles summed over revisions), the llm-d-benchmark report.

## Amendments

None.

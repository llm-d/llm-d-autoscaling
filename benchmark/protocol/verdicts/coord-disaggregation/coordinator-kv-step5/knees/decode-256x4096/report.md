# Run decode-256x4096: knee, decode 256:4096 (step 5)

Part of the [coordinator-kv step 5 evaluation](../../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-decode-256x4096` (`gen_load.py knee --mix 256:4096 --estimate 0.95`): four 300 s stages at 0.57, 0.76, 0.95, 1.1875 req/s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | decode pinned at 1, prefill pinned at 4 (`autoscaling.keda.sh/paused-replicas`) |
| Session | `moabdi-20261130-221128-985` (03:11 to 03:44 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply](load-vs-supply.svg)

One decode pod received 256:4096 requests at four rising rates with the other role
pinned large. Attainment per stage: 99.5, 100.0, 100.0, 94.9 %. The KEDA panels show
what the paused ScaledObject read; it did not act.

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 0.570 | 0.610 | 156 | 2,499 | 183 | 0 | 99.5 % | 0.10/0.13/0.15 | 20.2/21.7/21.8 | 1.0–1.0 | – | – | 300 |
| 2 | 300 | 0.760 | 0.753 | 193 | 3,086 | 226 | 0 | 100.0 % | 0.11/0.14/0.16 | 22.1/23.7/24.1 | 1.0–1.0 | – | – | 300 |
| 3 | 300 | 0.950 | 0.937 | 240 | 3,837 | 281 | 0 | 100.0 % | 0.12/0.15/0.18 | 25.6/27.3/28.1 | 1.0–1.0 | – | – | 300 |
| 4 | 300 | 1.188 | 1.037 | 265 | 4,246 | 311 | 0 | 94.9 % | 0.13/1.07/3.43 | 29.8/30.7/31.5 | 1.0–1.0 | – | – | 300 |

Decode KV usage (`decode-kv-usage-2m`, mean over each stage after its first 60 s): 0.287, 0.477, 0.685, 0.921. Interpolated at 0.7 × μ_SLO (0.724 req/s) **0.438**, at μ_SLO **0.914**.

**Outcome: as expected.** μ_SLO = **1.034 req/s** (A crosses 0.95 between stages 3 and 4), 1.52 × blis's 0.678. 1,001 sent, 0 errors. Latency is
derived from each record's token times with the server's
`usage.completion_tokens` as the output length (summary, "Decisions"). An upper bound, as in step 3: a request runs about 2 min at the stage rates, a large share of a 300 s stage, so a stage does not reach steady state. The estimate (0.95 req/s) was moved from blis's 0.678 by a KV-capacity bound (about 130 sequences of ~2,304 tokens in 301,312 tokens, each ~120 s). Stage 4 offered 1.04 req/s of its set 1.19 (inside the placement check).

Files: [`stages.json`](stages.json), [`load-vs-supply.csv`](load-vs-supply.csv),
[`scaledobject.json`](scaledobject.json), `triggers/` (each trigger, and the
Ready replicas of both roles summed over revisions), the llm-d-benchmark report.

## Amendments

None.

# Run prefill-blend: knee, prefill blend (step 5)

Part of the [coordinator-kv step 5 evaluation](../../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-prefill-blend` (`gen_load.py knee --mix blend --estimate 2.9`): four 300 s stages at 1.74, 2.32, 2.9, 3.625 req/s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | prefill pinned at 1, decode pinned at 4 (`autoscaling.keda.sh/paused-replicas`) |
| Session | `moabdi-20261201-000556-045` (05:05 to 05:37 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply](load-vs-supply.svg)

One prefill pod received blend requests at four rising rates with the other role
pinned large. Attainment per stage: 100.0, 97.9, 86.6, 84.7 %. The KEDA panels show
what the paused ScaledObject read; it did not act.

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 1.740 | 1.733 | 5,757 | 3,816 | 520 | 0 | 100.0 % | 0.21/1.04/1.53 | 18.3/37.2/43.2 | 1.0–1.0 | – | – | 300 |
| 2 | 300 | 2.320 | 2.390 | 8,076 | 5,268 | 717 | 0 | 97.9 % | 0.21/1.25/2.16 | 20.6/45.4/48.7 | 1.0–1.0 | – | – | 300 |
| 3 | 300 | 2.900 | 3.013 | 10,633 | 6,441 | 904 | 0 | 86.6 % | 0.24/1.54/2.78 | 21.6/48.7/55.7 | 1.0–1.0 | – | – | 300 |
| 4 | 300 | 3.625 | 3.663 | 12,994 | 7,625 | 1,099 | 0 | 84.7 % | 0.25/1.59/2.59 | 23.4/54.1/61.6 | 1.0–1.0 | – | – | 300 |

The prefill trigger (`prefill-uncached-prompt-tokens`, EPP uncached prompt tokens/s, mean per stage after 60 s): 4,115, 6,246, 8,374, 9,937. At μ_SLO it reads **6,794** tokens/s; 0.7 × that is **4,756**.

**Outcome: as expected.** μ_SLO = **2.551 req/s** (A crosses 0.95 between stages 2 and 3), 0.58 × blis's 4.369. 3,240 sent, 0 errors. Latency is
derived from each record's token times with the server's
`usage.completion_tokens` as the output length (summary, "Decisions"). A lower bound for prefill's blend capacity: TPOT p90 rises from 37 to 54 ms across the stages, so part of the misses come from decode (pinned at its cap of 4), not from prefill's TTFT. Only the 8192:256 third of the blend reaches prefill (the decider's nonCachedTokens 8192), so the estimate was 3 × 0.966. blis's 4.369 is the protocol rule over all requests (step 3).

Files: [`stages.json`](stages.json), [`load-vs-supply.csv`](load-vs-supply.csv),
[`scaledobject.json`](scaledobject.json), `triggers/` (each trigger, and the
Ready replicas of both roles summed over revisions), the llm-d-benchmark report.

## Amendments

None.

# Run prefill-8192x256: knee, prefill 8192:256 (step 5)

Part of the [coordinator-kv step 5 evaluation](../../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-prefill-8192x256` (`gen_load.py knee --mix 8192:256 --estimate 0.85`): four 300 s stages at 0.51, 0.68, 0.85, 1.0625 req/s, client timeout 60 s, [`profile.yaml`](profile.yaml) |
| Arm | prefill pinned at 1, decode pinned at 4 (`autoscaling.keda.sh/paused-replicas`) |
| Session | `moabdi-20261130-234310-018` (04:43 to 05:04 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply](load-vs-supply.svg)

One prefill pod received 8192:256 requests at four rising rates with the other role
pinned large. Attainment per stage: 98.8, 97.9, 98.8, 94.6 %. The KEDA panels show
what the paused ScaledObject read; it did not act.

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 0.510 | 0.567 | 4,642 | 145 | 170 | 0 | 98.8 % | 0.92/1.40/2.13 | 14.4/22.3/25.7 | 1.0–1.0 | – | – | 300 |
| 2 | 300 | 0.680 | 0.623 | 5,079 | 159 | 187 | 1 error | 97.9 % | 0.92/1.46/2.12 | 14.4/24.2/28.1 | 1.0–1.0 | – | – | 300 |
| 3 | 300 | 0.850 | 0.843 | 6,909 | 216 | 253 | 0 | 98.8 % | 0.94/1.45/2.07 | 14.5/24.8/27.3 | 1.0–1.0 | – | – | 300 |
| 4 | 300 | 1.062 | 0.980 | 8,028 | 251 | 294 | 0 | 94.6 % | 1.01/1.82/2.58 | 14.6/26.2/29.6 | 1.0–1.0 | – | – | 300 |

The prefill trigger (`prefill-uncached-prompt-tokens`, EPP uncached prompt tokens/s, mean per stage after 60 s): 4,245, 5,148, 6,721, 8,066. At μ_SLO it reads **7,927** tokens/s; 0.7 × that is **5,549**.

**Outcome: as expected.** μ_SLO = **0.966 req/s** (A crosses 0.95 between stages 3 and 4), 0.72 × blis's 1.341. 904 sent, 1 errors. Latency is
derived from each record's token times with the server's
`usage.completion_tokens` as the output length (summary, "Decisions"). Second attempt: the first, at 1.7 req/s (from a closed-loop sweep, not an open-loop measurement), failed stage 1 (A 0.889 at 1.02 req/s) and is listed as discarded. TTFT p50 is about 0.92 s at every load and p99 about 2.1 s even at 0.57 req/s: prefill compute, the KV transfer and the Coordinator's conditional-decode probe leave little margin under the 2 s limit. One HTTP 503 (upstream connect error) in stage 2.

Files: [`stages.json`](stages.json), [`load-vs-supply.csv`](load-vs-supply.csv),
[`scaledobject.json`](scaledobject.json), `triggers/` (each trigger, and the
Ready replicas of both roles summed over revisions), the llm-d-benchmark report.

## Amendments

None.

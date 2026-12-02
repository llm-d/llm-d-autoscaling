# Run 1a: knee, decode 8192:256 (step 5)

Part of the [coordinator-kv step 5 evaluation](../../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header; pods on revision `8a593e95` (`UCX_NET_DEVICES` set), decode pod and 3 of 4 prefill pods in different racks |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `knee-decode-8192x256` (`gen_load.py knee --mix 8192:256 --estimate 3.078`, the step 3 μ_SLO): four 300 s stages at 0.6, 0.8, 1.0 and 1.25 × 3.078 req/s, client timeout 60 s, [`profile.yaml`](profile.yaml) |
| Arm | decode pinned at 1, prefill pinned at 4 (`autoscaling.keda.sh/paused-replicas`), so prefill cannot be the bottleneck |
| Session | `moabdi-20261130-205049-502` (01:50 to 02:14 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |
| Attempt | second; the first ran over the cross-rack TCP fallback and is discarded (summary, "Discarded attempts") |

![load vs supply](load-vs-supply.svg)

One decode pod received 8192:256 requests at four rising rates while four
prefill pods computed the prompts. Attainment holds at 99.5 to 100 % through
stage 3 and falls to 69 % in stage 4, where decode's KV usage reaches about 0.77 and
requests queue (`decode-waiting-alarm` non-zero). The KEDA panels show what
the paused ScaledObject would have read; it did not act.

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 1.847 | 1.837 | 15,046 | 470 | 551 | 0 | 100.0 % | 0.99/1.10/1.30 | 20.4/23.3/25.4 | 1.0–1.0 | – | – | 300 |
| 2 | 300 | 2.462 | 2.373 | 19,442 | 608 | 712 | 0 | 100.0 % | 1.01/1.10/1.42 | 22.9/25.5/26.4 | 1.0–1.0 | – | – | 300 |
| 3 | 300 | 3.078 | 3.197 | 26,187 | 818 | 959 | 0 | 99.5 % | 1.03/1.21/1.84 | 25.9/29.5/31.9 | 1.0–1.0 | – | – | 300 |
| 4 | 300 | 3.848 | 3.833 | 31,403 | 981 | 1,150 | 0 | 69.3 % | 1.14/4.71/6.05 | 29.8/33.6/35.2 | 1.0–1.0 | – | – | 300 |

Decode KV usage (`decode-kv-usage-2m`, mean over each stage after its first
60 s): 0.240, 0.402, 0.595, 0.773; interpolated at 0.7 × μ_SLO (2.242 req/s)
**0.362**, at μ_SLO **0.597** (blis, step 3: 0.677 at its knee).

**Outcome: as expected.** μ_SLO = **3.291 req/s** (A crosses 0.95 between
stages 3 and 4), 1.07 × blis's 3.078. 3,372 sent, 0 errors. Every stage held
its set rate. Latency is derived from each record's token times; the output
length is the server's `usage.completion_tokens` (256 for every request), not
inference-perf's client-side `output_tokens`, which undercounts (see
Amendments).

Files: [`stages.json`](stages.json), [`load-vs-supply.csv`](load-vs-supply.csv),
[`scaledobject.json`](scaledobject.json) (the live decode ScaledObject),
`triggers/` (each trigger and the Ready replicas of both roles, summed over
revisions), `benchmark_report_v0.2,_stage_0_lifecycle_metrics.json.yaml`.

## Amendments

- 2026-12-01 02:40 UTC: TPOT and A recomputed with the server's output token
  count. inference-perf's client-side `output_tokens` disagreed with the
  server's `usage.completion_tokens` (256) in 1,054 of 3,372 records, as low
  as 3, which inflated the derived TPOT of 141 requests past the limit. Per
  stage A changed from 96.2, 96.1, 95.3, 65.9 % to 100.0, 100.0, 99.5, 69.3 %,
  TPOT p99 from 0.59 to 0.73 s to 25 to 35 ms, and μ_SLO from 3.203 to 3.291
  req/s. Found by tracing the TPOT misses below the knee. The figure and
  `stages.json` are regenerated with a local copy of the load-vs-supply
  adapter that reads `server_usage.completion_tokens`.

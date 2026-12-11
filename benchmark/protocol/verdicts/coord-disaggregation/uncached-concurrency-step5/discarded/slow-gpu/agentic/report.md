# Run 5: agentic (step 5)

Part of the [uncached-concurrency step 5 evaluation](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `staging/coord-disaggregation/uncached-concurrency.yaml` (#1658) with the run-only settings of the summary; formulas as live (see `scaledobject-<so>.json`) |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `agentic` in `gen_load.py runs`' index: agentic: 0.123 then 0.368 req/s = 0.1 and 0.3 x C x mean ISL of the blend (17633 prompt tok/s) / estimated mean prompt 14364; sessions over 4,140 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount (prefill 1, decode 2; pinned 150 s, resumed) |
| Session | `moabdi-20261204-061038-669` (11:10 to 12:20 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

CAPTION

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 0.123 | 0.146 | 1,144 | 51 | 201 | 0 | 100.0 % | 0.33/0.81/1.64 | 14.5/29.7/32.0 | 2.0–2.0 | – | – | 2,760 |
| 2 | 2760 | 0.368 | 0.356 | 1,940 | 136 | 983 | 0 | 99.8 % | 0.24/0.81/1.60 | 15.1/30.3/35.1 | 2.0–2.0 | – | – | 5,520 |

run: 1,184 sent, A 99.8 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last (session rounds); stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 8,370, decode 16,740, total **25,110**. Replicas over the run: prefill 1 to 1, decode 2 to 2. Errors: none.

Shows a problem when (run-set.md §2): A < X at the floor, or the triggers not following the sessions

OUTCOME


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

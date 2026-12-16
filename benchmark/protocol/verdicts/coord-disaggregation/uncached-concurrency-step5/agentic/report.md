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
| Session | `moabdi-20261204-154727-181` (20:47 to 22:00 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

agentic: 0.123 then 0.368 req/s = 0.1 and 0.3 x C x mean ISL of the blend (17633 prompt tok/s) / estimated mean prompt 14364. Per stage A 0.985, 0.992; decode Ready 2-2, 2-2.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 0.123 | 0.146 | 1,145 | 51 | 201 | 0 | 98.5 % | 0.26/0.53/2.06 | 14.4/15.0/16.0 | 2.0–2.0 | – | – | 2,760 |
| 2 | 2760 | 0.368 | 0.349 | 1,862 | 133 | 964 | 0 | 99.2 % | 0.17/0.50/1.50 | 14.4/15.3/16.6 | 2.0–2.0 | – | – | 5,520 |

run: 1,165 sent, A 99.1 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 19 after the last (session rounds); stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 8,760, decode 17,520, total **26,280**. Replicas over the run: prefill 1 to 1, decode 2 to 2. Errors: none.

Shows a problem when (run-set.md §2): A < X at the floor, or the triggers not following the sessions

**Outcome.** Equal to coordinator-kv (0.991 against 0.993) for 50 % more GPU-seconds: the decode floor of 2 on a light closed-loop load (its known cost; the decision rule exempts this run). Over the load window: A 0.991 / 24,840 GPU-s here, 0.993 / 16,560 for coordinator-kv step 5's same run (`../../coordinator-kv-step5/agentic/`). Transport and GPU gates passed (`transport.json`, `gpu.json` in the run's local record).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

# Run 2: SO-active staircase (step 5)

Part of the [uncached-concurrency step 5 evaluation](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `staging/coord-disaggregation/uncached-concurrency.yaml` (#1658) with the run-only settings of the summary; formulas as live (see `scaledobject-<so>.json`) |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `stair` in `gen_load.py runs`' index: SO-active staircase, blend, stages at (0.15, 0.3, 0.5, 0.7, 0.9) x C (C = 5.040 req/s); 8,715 requests over 3,450 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount (prefill 1, decode 2; pinned 150 s, resumed) |
| Session | `moabdi-20261203-211735-447` (02:17 to 03:25 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

CAPTION

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 690 | 0.756 | 0.725 | 2,543 | 1,562 | 500 | 0 | 100.0 % | 0.20/0.96/1.28 | 17.1/17.8/19.0 | 2.0–2.0 | 1 | – | 1,380 |
| 2 | 690 | 1.512 | 1.455 | 5,082 | 3,079 | 1,004 | 0 | 99.7 % | 0.21/1.04/1.67 | 20.6/21.5/23.1 | 2.0–2.0 | 2 | – | 1,380 |
| 3 | 690 | 2.520 | 2.551 | 8,606 | 5,520 | 1,760 | 0 | 94.5 % | 0.23/1.18/7.42 | 24.7/28.2/30.8 | 2.0–4.0 | 2 | – | 1,805 |
| 4 | 690 | 3.528 | 3.477 | 12,159 | 7,426 | 2,399 | 0 | 92.7 % | 0.22/1.10/7.08 | 22.3/27.5/30.4 | 4.0–4.0 | 3 | – | 2,760 |
| 5 | 690 | 4.536 | 4.423 | 15,499 | 9,406 | 3,052 | 0 | 93.1 % | 0.24/1.18/7.49 | 25.5/30.7/34.4 | 4.0–4.0 | 4 | – | 2,760 |

run: 8,715 sent, A 94.4 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 15,180, decode 26,430, total **41,610**. Replicas over the run: prefill 1 to 3, decode 2 to 4. Errors: none.

Shows a problem when (run-set.md §2): A < X once a stage has settled, or a pool not reaching the stage's need

OUTCOME


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

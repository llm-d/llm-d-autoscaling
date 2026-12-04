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
| Session | `moabdi-20261204-082410-216` (13:24 to 14:44 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

SO-active staircase, blend, stages at (0.15, 0.3, 0.5, 0.7, 0.9) x C (C = 5.040 req/s). Per stage A 1.000, 0.994, 0.978, 1.000, 0.991; decode Ready 2-2, 2-2, 2-4, 4-4, 4-4.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 690 | 0.756 | 0.725 | 2,543 | 1,562 | 500 | 0 | 100.0 % | 0.20/1.01/1.32 | 17.1/17.9/19.3 | 2.0–2.0 | 1 | – | 1,380 |
| 2 | 690 | 1.512 | 1.455 | 5,082 | 3,079 | 1,004 | 0 | 99.4 % | 0.21/1.06/1.85 | 20.7/21.5/23.0 | 2.0–2.0 | 2 | – | 1,380 |
| 3 | 690 | 2.520 | 2.551 | 8,606 | 5,520 | 1,760 | 0 | 97.8 % | 0.23/1.10/2.82 | 24.4/28.2/30.4 | 2.0–4.0 | 2 | – | 1,743 |
| 4 | 690 | 3.528 | 3.477 | 12,159 | 7,426 | 2,399 | 0 | 100.0 % | 0.22/1.06/1.28 | 21.3/22.7/23.5 | 4.0–4.0 | 3 | – | 2,760 |
| 5 | 690 | 4.536 | 4.423 | 15,499 | 9,406 | 3,052 | 0 | 99.1 % | 0.23/1.12/1.99 | 24.5/25.6/26.6 | 4.0–4.0 | 4 | – | 2,760 |

run: 8,715 sent, A 99.2 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 16,710, decode 29,340, total **46,050**. Replicas over the run: prefill 1 to 3, decode 2 to 4. Errors: none.

Shows a problem when (run-set.md §2): A < X once a stage has settled, or a pool not reaching the stage's need

**Outcome.** Equal to coordinator-kv (0.992 against 0.988) for 8 % more GPU-seconds over the load window: the decode floor of 2 holds the first stages at one pod above their need. The staircase first run on this plant (with a decode pod on a GPU stuck at 495 MHz) read 0.924; it is discarded. Over the load window: A 0.992 / 33,546 GPU-s here, 0.988 / 30,937 for coordinator-kv step 5's same run (`../../coordinator-kv-step5/stair/`). Transport and GPU gates passed (`transport.json`, `gpu.json` in the run's local record).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

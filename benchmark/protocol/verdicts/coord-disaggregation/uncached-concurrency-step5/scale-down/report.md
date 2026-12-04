# Run 10: scale-down (step 5)

Part of the [uncached-concurrency step 5 evaluation](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `staging/coord-disaggregation/uncached-concurrency.yaml` (#1658) with the run-only settings of the summary; formulas as live (see `scaledobject-<so>.json`) |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `scale-down` in `gen_load.py runs`' index: scale-down, blend: 1045 s at 0.9 x C = 4.536 req/s, then 1020 s steps at 0.6, 0.3, 0.1 x C; needs 4, 3, 2, 1 replicas; 9,936 requests over 4,105 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount (prefill 1, decode 2; pinned 150 s, resumed) |
| Session | `moabdi-20261204-140037-689` (19:00 to 20:44 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

scale-down, blend: 1045 s at 0.9 x C = 4.536 req/s, then 1020 s steps at 0.6, 0.3, 0.1 x C; needs 4, 3, 2, 1 replicas. Per stage A 0.423, 0.961, 0.985, 0.996; decode Ready 2-4, 4-4, 3-4, 2-3.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1045 | 4.536 | 4.600 | 14,463 | 9,737 | 4,807 | 219 error | 42.3 % | 4.83/71.20/157.95 | 33.2/37.5/51.0 | 2.0–4.0 | 4 | – | 3,415 |
| 2 | 1020 | 3.024 | 2.992 | 9,895 | 6,617 | 3,052 | 0 | 96.1 % | 0.21/1.05/1.22 | 20.8/21.3/23.2 | 4.0–4.0 | 3 | – | 4,080 |
| 3 | 1020 | 1.512 | 1.533 | 5,082 | 3,347 | 1,564 | 0 | 98.5 % | 0.20/1.05/1.59 | 18.3/19.7/20.5 | 3.0–4.0 | 2 | – | 3,477 |
| 4 | 1020 | 0.504 | 0.503 | 1,789 | 1,075 | 513 | 0 | 99.6 % | 0.20/1.00/1.56 | 16.4/17.0/17.4 | 2.0–3.0 | 1 | – | 2,457 |

run: 9,936 sent, A 70.6 %, errors {'error': 219}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 19,260, decode 36,480, total **55,740**. Replicas over the run: prefill 1 to 3, decode 2 to 4. Errors: {'error_type: HTTP Error 502, error_msg: error:message:interna': 208, 'error_type: ClientPayloadError, error_msg: Response payload ': 11}.

Shows a problem when (run-set.md §2): A < X after a step down, requests fail at a scale-down, or replicas have not reached the new need at the end of a step

**Outcome.** Worse than coordinator-kv (0.706 against 0.822) for 8 % more GPU-seconds, all of it in the opening hold (0.423 against 0.634; the steps down hold 0.961 to 0.996). The replica decisions are equal or earlier than coordinator-kv's (prefill 2 and decode 4 at 382 s against 414 s, prefill 3 at 562 s against 594 s), so the loss is not the triggers: both start under-provisioned at 0.9 x C, and the backlog plays out differently. coordinator-kv starts at one decode pod and 1,219 queued requests fail fast at the Coordinator's 60 s timeout, which drains its queue; this scenario starts at two, only 219 fail, and the surviving backlog is served late (TTFT p90 71 s; misses in every prompt class, so a decode backlog). n = 1. Over the load window: A 0.706 / 43,110 GPU-s here, 0.822 / 40,060 for coordinator-kv step 5's same run (`../../coordinator-kv-step5/scale-down/`). Transport and GPU gates passed (`transport.json`, `gpu.json` in the run's local record).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

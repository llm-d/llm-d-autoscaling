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
| Session | `moabdi-20261204-043130-381` (09:31 to 11:07 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

CAPTION

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1045 | 4.536 | 4.600 | 13,799 | 7,910 | 4,807 | 789 error | 9.7 % | 37.46/83.80/217.28 | 36.8/75.8/108.3 | 2.0–4.0 | 4 | – | 3,434 |
| 2 | 1020 | 3.024 | 2.992 | 9,895 | 6,647 | 3,052 | 0 | 91.9 % | 0.25/1.19/27.36 | 22.1/43.0/59.9 | 4.0–4.0 | 3 | – | 4,080 |
| 3 | 1020 | 1.512 | 1.533 | 5,074 | 3,351 | 1,564 | 1 error | 99.9 % | 0.21/1.06/1.56 | 17.6/35.7/37.8 | 4.0–4.0 | 2 | – | 4,080 |
| 4 | 1020 | 0.504 | 0.503 | 1,789 | 1,075 | 513 | 0 | 100.0 % | 0.20/1.02/1.40 | 15.0/29.4/30.0 | 4.0–4.0 | 1 | – | 4,080 |

run: 9,936 sent, A 53.8 %, errors {'error': 790}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 18,540, decode 42,000, total **60,540**. Replicas over the run: prefill 1 to 3, decode 2 to 4. Errors: {'error_type: HTTP Error 502, error_msg: error:message:interna': 255, 'error_type: ClientPayloadError, error_msg: Response payload ': 535}.

Shows a problem when (run-set.md §2): A < X after a step down, requests fail at a scale-down, or replicas have not reached the new need at the end of a step

OUTCOME


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

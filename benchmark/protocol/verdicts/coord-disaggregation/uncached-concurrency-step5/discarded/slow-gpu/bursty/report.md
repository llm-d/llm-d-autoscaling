# Run 8: bursty spikes (step 5)

Part of the [uncached-concurrency step 5 evaluation](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `staging/coord-disaggregation/uncached-concurrency.yaml` (#1658) with the run-only settings of the summary; formulas as live (see `scaledobject-<so>.json`) |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `bursty` in `gen_load.py runs`' index: bursty, blend: 720 s at 0.2 x C = 1.008 req/s, then 3 x (385 s at 0.7 x C = 3.528 req/s, 720 s quiet); 6,963 requests over 4,035 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount (prefill 1, decode 2; pinned 150 s, resumed) |
| Session | `moabdi-20261204-003332-192` (05:33 to 07:00 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

CAPTION

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 720 | 1.008 | 1.051 | 3,515 | 2,326 | 757 | 0 | 98.4 % | 0.22/1.12/1.63 | 20.8/42.2/46.8 | 2.0–2.0 | 1 | – | 1,440 |
| 2 | 385 | 3.528 | 3.519 | 10,103 | 5,567 | 1,355 | 297 error | 19.6 % | 35.61/141.23/211.22 | 35.9/75.7/112.8 | 2.0–3.0 | 3 | – | 785 |
| 3 | 720 | 1.008 | 1.067 | 3,774 | 2,278 | 768 | 0 | 99.7 % | 0.21/1.07/1.59 | 17.1/32.6/35.1 | 3.0–4.0 | 1 | – | 2,835 |
| 4 | 385 | 3.528 | 3.571 | 12,760 | 7,518 | 1,375 | 1 error | 90.7 % | 0.26/1.85/3.09 | 23.7/45.1/50.0 | 4.0–4.0 | 3 | – | 1,540 |
| 5 | 720 | 1.008 | 1.004 | 3,519 | 2,122 | 723 | 0 | 99.3 % | 0.21/1.07/1.61 | 16.9/32.3/38.1 | 4.0–4.0 | 1 | – | 2,880 |
| 6 | 385 | 3.528 | 3.387 | 11,664 | 7,226 | 1,304 | 0 | 96.9 % | 0.24/1.49/2.50 | 23.1/46.1/49.8 | 4.0–4.0 | 3 | – | 1,540 |
| 7 | 720 | 1.008 | 0.946 | 3,298 | 2,059 | 681 | 0 | 99.7 % | 0.20/1.03/1.52 | 16.8/32.0/34.9 | 4.0–4.0 | 1 | – | 2,880 |

run: 6,963 sent, A 81.6 %, errors {'error': 298}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 15,180, decode 36,600, total **51,780**. Replicas over the run: prefill 1 to 3, decode 2 to 4. Errors: {'error_type: HTTP Error 502, error_msg: error:message:interna': 90, 'error_type: ClientPayloadError, error_msg: Response payload ': 208}.

Shows a problem when (run-set.md §2): A spike that is not served once the pool has reacted (R), or the pool not shrinking in the quiet phase (Q)

OUTCOME


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

# Run 4a: overload under the cap (step 5)

Part of the [uncached-concurrency step 5 evaluation](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `staging/coord-disaggregation/uncached-concurrency.yaml` (#1658) with the run-only settings of the summary; formulas as live (see `scaledobject-<so>.json`) |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `overload-under` in `gen_load.py runs`' index: overload under the cap, blend: 1.512 then 0.8 x C = 4.032 req/s; 7,709 requests over 2,760 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount (prefill 1, decode 2; pinned 150 s, resumed) |
| Session | `moabdi-20261204-031118-344` (08:11 to 09:28 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

CAPTION

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 1.512 | 1.512 | 5,212 | 3,300 | 2,087 | 1 error | 94.2 % | 0.23/1.14/1.68 | 20.8/45.8/52.3 | 2.0–3.0 | 2 | – | 3,572 |
| 2 | 1380 | 4.032 | 4.074 | 13,971 | 8,672 | 5,622 | 55 error | 76.9 % | 0.27/2.33/40.23 | 26.6/53.1/74.3 | 3.0–4.0 | 4 | – | 5,132 |

run: 7,709 sent, A 81.6 %, errors {'error': 56}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 15,600, decode 28,920, total **44,520**. Replicas over the run: prefill 1 to 3, decode 2 to 4. Errors: {'error_type: HTTP Error 502, error_msg: error:message:interna': 1, 'error_type: ClientPayloadError, error_msg: Response payload ': 55}.

Shows a problem when (run-set.md §2): A < X once the pool has reached the cap's need, or the pool not reaching it

OUTCOME


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

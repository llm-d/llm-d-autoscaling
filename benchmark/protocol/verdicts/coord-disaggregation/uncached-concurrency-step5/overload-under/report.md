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
| Session | `moabdi-20261204-124554-072` (17:45 to 18:57 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

overload under the cap, blend: 1.512 then 0.8 x C = 4.032 req/s. Per stage A 0.999, 0.805; decode Ready 2-2, 2-4.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 1.512 | 1.512 | 5,218 | 3,300 | 2,087 | 0 | 99.9 % | 0.20/1.06/1.59 | 20.7/21.2/23.0 | 2.0–2.0 | 2 | – | 2,760 |
| 2 | 1380 | 4.032 | 4.074 | 13,605 | 8,823 | 5,622 | 64 error | 80.5 % | 0.26/42.00/105.05 | 24.3/35.5/42.5 | 2.0–4.0 | 4 | – | 4,775 |

run: 7,709 sent, A 85.7 %, errors {'error': 64}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 14,940, decode 24,720, total **39,660**. Replicas over the run: prefill 1 to 3, decode 2 to 4. Errors: {'error_type: HTTP Error 503, error_msg: upstream connect erro': 1, 'error_type: HTTP Error 502, error_msg: error:message:interna': 63}.

Shows a problem when (run-set.md §2): A < X once the pool has reached the cap's need, or the pool not reaching it

**Outcome.** Better than coordinator-kv (0.857 against 0.640) for 7 % fewer GPU-seconds: the pools reach their need under the 0.8 x C step without the Coordinator timeouts that cost coordinator-kv most of its step. Over the load window: A 0.857 / 26,311 GPU-s here, 0.640 / 28,271 for coordinator-kv step 5's same run (`../../coordinator-kv-step5/overload-under/`). Transport and GPU gates passed (`transport.json`, `gpu.json` in the run's local record).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

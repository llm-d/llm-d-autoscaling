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
| Session | `moabdi-20261204-094735-505` (14:47 to 16:25 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

bursty, blend: 720 s at 0.2 x C = 1.008 req/s, then 3 x (385 s at 0.7 x C = 3.528 req/s, 720 s quiet). Per stage A 0.999, 0.352, 0.997, 0.926, 0.993, 0.973, 0.996; decode Ready 2-2, 2-3, 3-4, 3-4, 3-4, 3-4, 3-4.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 720 | 1.008 | 1.051 | 3,515 | 2,326 | 757 | 0 | 99.9 % | 0.20/1.04/1.55 | 18.8/20.0/21.3 | 2.0–2.0 | 1 | – | 1,440 |
| 2 | 385 | 3.528 | 3.519 | 12,405 | 7,530 | 1,355 | 0 | 35.2 % | 17.14/65.11/100.00 | 33.7/36.8/44.3 | 2.0–3.0 | 3 | – | 786 |
| 3 | 720 | 1.008 | 1.067 | 3,774 | 2,278 | 768 | 0 | 99.7 % | 0.19/1.02/1.55 | 16.9/18.5/21.2 | 3.0–4.0 | 1 | – | 2,640 |
| 4 | 385 | 3.528 | 3.571 | 12,781 | 7,518 | 1,375 | 0 | 92.6 % | 0.24/1.83/3.08 | 24.7/26.3/27.2 | 3.0–4.0 | 3 | – | 1,196 |
| 5 | 720 | 1.008 | 1.004 | 3,519 | 2,122 | 723 | 0 | 99.3 % | 0.20/1.03/1.55 | 16.9/18.1/20.3 | 3.0–4.0 | 1 | – | 2,599 |
| 6 | 385 | 3.528 | 3.387 | 11,664 | 7,226 | 1,304 | 0 | 97.3 % | 0.23/1.47/2.32 | 24.5/25.8/26.7 | 3.0–4.0 | 3 | – | 1,161 |
| 7 | 720 | 1.008 | 0.946 | 3,298 | 2,059 | 681 | 0 | 99.6 % | 0.19/1.02/1.62 | 16.8/17.3/19.8 | 3.0–4.0 | 1 | – | 2,574 |

run: 6,963 sent, A 85.3 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 16,800, decode 35,400, total **52,200**. Replicas over the run: prefill 1 to 3, decode 2 to 4. Errors: none.

Shows a problem when (run-set.md §2): A spike that is not served once the pool has reacted (R), or the pool not shrinking in the quiet phase (Q)

**Outcome.** Better than coordinator-kv (0.853 against 0.628) for 4 % more GPU-seconds: the floor and the held pods (the ITL guard keeps decode near its spike size through the quiet phases) serve the spikes that coordinator-kv met with the pods it had shrunk to. Over the load window: A 0.853 / 40,300 GPU-s here, 0.628 / 38,651 for coordinator-kv step 5's same run (`../../coordinator-kv-step5/bursty/`). Transport and GPU gates passed (`transport.json`, `gpu.json` in the run's local record).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

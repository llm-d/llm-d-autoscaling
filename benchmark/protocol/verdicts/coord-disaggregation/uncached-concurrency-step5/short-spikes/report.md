# Run 9: short spikes (step 5)

Part of the [uncached-concurrency step 5 evaluation](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `staging/coord-disaggregation/uncached-concurrency.yaml` (#1658) with the run-only settings of the summary; formulas as live (see `scaledobject-<so>.json`) |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `short-spikes` in `gen_load.py runs`' index: short spikes, blend: 300 s at 0.2 x C, then 6 x (192 s at 0.7 x C = 3.528 req/s, 150 s gap at 1.008 req/s), last gap 720 s; 5,733 requests over 2,922 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount (prefill 1, decode 2; pinned 150 s, resumed) |
| Session | `moabdi-20261204-112850-244` (16:28 to 17:42 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

short spikes, blend: 300 s at 0.2 x C, then 6 x (192 s at 0.7 x C = 3.528 req/s, 150 s gap at 1.008 req/s), last gap 720 s. Per stage A 0.996, 0.961, 1.000, 0.992, 1.000, 1.000, 0.994, 1.000, 1.000, 0.999, 1.000, 1.000, 1.000; decode Ready 2-2, 2-3, 3-3, 3-4, 4-4, 4-4, 4-4, 4-4, 4-4, 4-4, 4-4, 4-4, 3-4.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 1.008 | 0.903 | 3,234 | 1,924 | 271 | 0 | 99.6 % | 0.20/1.08/1.63 | 17.6/19.1/20.6 | 2.0–2.0 | 1 | – | 600 |
| 2 | 192 | 3.528 | 3.375 | 12,036 | 6,967 | 648 | 0 | 96.1 % | 0.23/1.61/2.71 | 23.3/24.8/26.3 | 2.0–3.0 | 3 | – | 510 |
| 3 | 150 | 1.008 | 0.987 | 3,219 | 2,220 | 148 | 0 | 100.0 % | 0.20/1.01/1.44 | 17.9/20.1/21.7 | 3.0–3.0 | 1 | – | 450 |
| 4 | 192 | 3.528 | 3.370 | 11,696 | 7,251 | 647 | 0 | 99.2 % | 0.21/1.06/1.92 | 20.8/21.3/22.3 | 3.0–4.0 | 3 | – | 744 |
| 5 | 150 | 1.008 | 0.967 | 3,154 | 2,207 | 145 | 0 | 100.0 % | 0.20/1.04/1.10 | 17.1/19.4/20.3 | 4.0–4.0 | 1 | – | 600 |
| 6 | 192 | 3.528 | 3.557 | 13,044 | 7,187 | 683 | 0 | 100.0 % | 0.22/1.06/1.38 | 20.9/21.5/22.6 | 4.0–4.0 | 3 | – | 768 |
| 7 | 150 | 1.008 | 1.087 | 3,780 | 2,331 | 163 | 0 | 99.4 % | 0.20/1.01/1.11 | 17.1/18.9/20.4 | 4.0–4.0 | 1 | – | 600 |
| 8 | 192 | 3.528 | 3.443 | 12,315 | 7,136 | 661 | 0 | 100.0 % | 0.21/1.05/1.24 | 20.8/21.4/22.2 | 4.0–4.0 | 3 | – | 768 |
| 9 | 150 | 1.008 | 1.027 | 3,490 | 2,156 | 154 | 0 | 100.0 % | 0.20/1.00/1.16 | 17.1/19.7/20.7 | 4.0–4.0 | 1 | – | 600 |
| 10 | 192 | 3.528 | 3.615 | 13,240 | 7,432 | 694 | 0 | 99.9 % | 0.21/1.06/1.40 | 21.0/21.9/22.8 | 4.0–4.0 | 3 | – | 768 |
| 11 | 150 | 1.008 | 1.080 | 3,702 | 2,357 | 162 | 0 | 100.0 % | 0.19/1.02/1.07 | 17.1/19.8/20.5 | 4.0–4.0 | 1 | – | 600 |
| 12 | 192 | 3.528 | 3.536 | 12,519 | 7,396 | 679 | 0 | 100.0 % | 0.21/1.06/1.38 | 20.8/21.4/22.6 | 4.0–4.0 | 3 | – | 768 |
| 13 | 720 | 1.008 | 0.942 | 3,186 | 2,053 | 678 | 0 | 100.0 % | 0.19/1.00/1.30 | 16.8/17.3/20.1 | 3.0–4.0 | 1 | – | 2,604 |

run: 5,733 sent, A 99.4 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 13,260, decode 28,320, total **41,580**. Replicas over the run: prefill 1 to 2, decode 2 to 4. Errors: none.

Shows a problem when (run-set.md §2): A spike chased with replicas Ready only after it ended, a pool that cannot shrink in the gaps (G), or A < X in a gap

**Outcome.** Better than coordinator-kv (0.994 against 0.895) for 5 % more GPU-seconds: no spike is lost; decode holds through the gaps. Over the load window: A 0.994 / 32,243 GPU-s here, 0.895 / 30,741 for coordinator-kv step 5's same run (`../../coordinator-kv-step5/short-spikes/`). Transport and GPU gates passed (`transport.json`, `gpu.json` in the run's local record).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

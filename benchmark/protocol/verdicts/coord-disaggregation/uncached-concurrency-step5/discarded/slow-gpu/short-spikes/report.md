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
| Session | `moabdi-20261204-020312-288` (07:03 to 08:08 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

CAPTION

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 1.008 | 0.903 | 3,234 | 1,924 | 271 | 0 | 98.2 % | 0.24/1.13/1.73 | 20.4/39.8/57.5 | 2.0–2.0 | 1 | – | 600 |
| 2 | 192 | 3.528 | 3.375 | 11,964 | 5,815 | 648 | 54 error | 30.9 % | 1.78/46.10/127.14 | 35.0/75.7/90.5 | 2.0–2.0 | 3 | – | 384 |
| 3 | 150 | 1.008 | 0.987 | 3,215 | 2,166 | 148 | 2 error | 28.4 % | 28.47/48.63/114.53 | 26.7/48.5/87.0 | 2.0–3.0 | 1 | – | 317 |
| 4 | 192 | 3.528 | 3.370 | 11,696 | 7,251 | 647 | 0 | 98.1 % | 0.23/1.10/1.54 | 21.9/43.2/53.9 | 3.0–4.0 | 3 | – | 725 |
| 5 | 150 | 1.008 | 0.967 | 3,154 | 2,207 | 145 | 0 | 100.0 % | 0.20/1.05/1.35 | 18.0/21.0/42.9 | 4.0–4.0 | 1 | – | 600 |
| 6 | 192 | 3.528 | 3.557 | 13,044 | 7,187 | 683 | 0 | 99.7 % | 0.25/1.11/1.51 | 22.5/43.2/49.2 | 4.0–4.0 | 3 | – | 768 |
| 7 | 150 | 1.008 | 1.087 | 3,780 | 2,331 | 163 | 0 | 100.0 % | 0.20/1.04/1.15 | 17.8/34.5/41.9 | 4.0–4.0 | 1 | – | 600 |
| 8 | 192 | 3.528 | 3.443 | 12,315 | 7,136 | 661 | 0 | 99.5 % | 0.23/1.07/1.34 | 21.9/42.3/48.1 | 4.0–4.0 | 3 | – | 768 |
| 9 | 150 | 1.008 | 1.027 | 3,490 | 2,156 | 154 | 0 | 100.0 % | 0.21/1.04/1.20 | 18.2/22.3/43.5 | 4.0–4.0 | 1 | – | 600 |
| 10 | 192 | 3.528 | 3.615 | 13,240 | 7,432 | 694 | 0 | 99.7 % | 0.24/1.11/1.48 | 22.3/42.5/47.8 | 4.0–4.0 | 3 | – | 768 |
| 11 | 150 | 1.008 | 1.080 | 3,702 | 2,357 | 162 | 0 | 100.0 % | 0.21/1.03/1.11 | 17.9/21.1/42.7 | 4.0–4.0 | 1 | – | 600 |
| 12 | 192 | 3.528 | 3.536 | 12,519 | 7,396 | 679 | 0 | 100.0 % | 0.23/1.10/1.41 | 22.1/44.0/48.1 | 4.0–4.0 | 3 | – | 768 |
| 13 | 720 | 1.008 | 0.942 | 3,186 | 2,053 | 678 | 0 | 100.0 % | 0.20/1.04/1.33 | 16.8/31.9/35.1 | 4.0–4.0 | 1 | – | 2,880 |

run: 5,733 sent, A 89.9 %, errors {'error': 56}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 12,240, decode 28,560, total **40,800**. Replicas over the run: prefill 1 to 2, decode 2 to 4. Errors: {'error_type: ClientPayloadError, error_msg: Response payload ': 56}.

Shows a problem when (run-set.md §2): A spike chased with replicas Ready only after it ended, a pool that cannot shrink in the gaps (G), or A < X in a gap

OUTCOME


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

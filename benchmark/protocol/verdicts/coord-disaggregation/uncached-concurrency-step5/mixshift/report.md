# Run 3: mix-shift (step 5)

Part of the [uncached-concurrency step 5 evaluation](../../uncached-concurrency-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `staging/coord-disaggregation/uncached-concurrency.yaml` (#1658) with the run-only settings of the summary; formulas as live (see `scaledobject-<so>.json`) |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `mixshift` in `gen_load.py runs`' index: mix-shift at 2.068 req/s, one phase per mix: 8192:256 needs 1, 2048:2048 needs 2, 256:4096 needs 2 replicas; 8,533 requests over 4,140 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount (prefill 1, decode 2; pinned 150 s, resumed) |
| Session | `moabdi-20261203-195436-031` (00:54 to 02:14 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

mix-shift at 2.068 req/s, one phase per mix: 8192:256 needs 1, 2048:2048 needs 2, 256:4096 needs 2 replicas. Per stage A 0.711, 0.999, 1.000; decode Ready 2-2, 2-3, 3-4.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 2.068 | 2.030 | 16,633 | 520 | 2,802 | 0 | 71.1 % | 1.01/8.77/18.04 | 17.4/19.4/22.0 | 2.0–2.0 | 1 | – | 2,760 |
| 2 | 1380 | 2.068 | 2.072 | 4,244 | 4,244 | 2,860 | 0 | 99.9 % | 0.21/0.27/0.37 | 21.7/26.6/28.0 | 2.0–3.0 | 2 | – | 3,512 |
| 3 | 1380 | 2.068 | 2.080 | 533 | 8,521 | 2,871 | 0 | 100.0 % | 0.09/0.13/0.15 | 20.1/21.6/21.9 | 3.0–4.0 | 2 | – | 4,952 |

run: 8,533 sent, A 90.5 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 19,590, decode 28,290, total **47,880**. Replicas over the run: prefill 1 to 4, decode 2 to 4. Errors: none.

Shows a problem when (run-set.md §2): A < X once a phase has settled, or a pool not following the mix

**Outcome.** Better than coordinator-kv (0.905 against 0.857) for 2 % fewer GPU-seconds. Phase 2 (2048:2048) holds 0.999 from its opening, where coordinator-kv's opening fell to 0.446: the decode floor of 2 (prediction 2). Phase 1's 0.711 is prefill-bound: one prefill pod faces 8192-token prompts while the second cold-starts (the prefill floor of 1). Over the load window: A 0.905 / 42,250 GPU-s here, 0.857 / 42,935 for coordinator-kv step 5's same run (`../../coordinator-kv-step5/mixshift/`). Transport and GPU gates passed (`transport.json`, `gpu.json` in the run's local record).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

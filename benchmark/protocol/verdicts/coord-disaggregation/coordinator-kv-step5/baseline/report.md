# Run 6: static-replica baseline (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `mixshift` in `gen_load.py runs`' index: mix-shift at 2.068 req/s, one phase per mix: 8192:256 needs 1, 2048:2048 needs 2, 256:4096 needs 2 replicas; 8,533 requests over 4,140 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects paused at 4 (prefill 4, decode 4: run 3's peaks), the mix-shift load replayed |
| Session | `moabdi-20261201-141951-749` (19:19 to 20:54 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

Run 3's trace (`mixshift.csv`, the same file) with both ScaledObjects paused at
run 3's peaks, prefill 4 and decode 4, for the whole run: three phases of
1,380 s at 2.068 req/s, 8192:256, then 2048:2048, then 256:4096.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 2.068 | 2.030 | 16,633 | 520 | 2,802 | 0 | 99.5 % | 0.95/1.04/1.39 | 15.5/16.8/17.6 | 4.0–4.0 | 1 | – | 5,520 |
| 2 | 1380 | 2.068 | 2.072 | 4,244 | 4,244 | 2,860 | 0 | 100.0 % | 0.20/0.24/0.33 | 18.8/20.2/20.9 | 4.0–4.0 | 2 | – | 5,520 |
| 3 | 1380 | 2.068 | 2.080 | 533 | 8,521 | 2,871 | 0 | 99.9 % | 0.09/0.13/0.16 | 20.0/20.1/20.2 | 4.0–4.0 | 2 | – | 5,520 |

run: 8,533 sent, A 99.8 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 45,360, decode 45,360, total **90,720**. Replicas over the run: prefill 4 to 4, decode 4 to 4. Errors: none.

Shows a problem when (run-set.md §2): the reference for run 3: GPU-seconds and A at fixed peak replicas

**Outcome: as expected (the cost reference).** At 4 + 4 pods every phase
holds A 0.995 to 1.000 with no errors (A 0.998 over the run), TTFT p90 at
most 1.04 s and TPOT p90 at most 20.2 ms.

Over the load window (0 to 4,140 s, requested replicas × 2 GPUs) the pools
use 66,240 GPU-s, 22,080 per phase; run 3 used 42,935 over the same window
(see the summary's *Run 3 against run 6*). The GPU-seconds line above counts
the whole session, from the launch to the end of result collection (5,681 s),
and is not the comparison figure.


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

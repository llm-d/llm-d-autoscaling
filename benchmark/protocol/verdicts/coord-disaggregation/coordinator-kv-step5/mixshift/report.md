# Run 3: mix-shift (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `mixshift` in `gen_load.py runs`' index: mix-shift at 2.068 req/s, one phase per mix: 8192:256 needs 1, 2048:2048 needs 2, 256:4096 needs 2 replicas; 8,533 requests over 4,140 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount 1 (pinned at 1, 150 s, resumed) |
| Session | `moabdi-20261201-033537-939` (08:35 to 10:12 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

2.068 req/s throughout, one 1,380 s phase per mix: 8192:256, then 2048:2048,
then 256:4096, both pools starting at 1. Prefill scaled 1 → 4 in phase 1 and
back to 1 in phase 2 (2048- and 256-token prompts do not reach prefill);
decode shrank to 1 in phase 1, then rose to 4 in phase 2 and held 3 to 4 in
phase 3. Attainment drops at the two openings, while new pods start, and is
near 1 once each phase's last new pod is Ready.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 2.068 | 2.030 | 16,633 | 519 | 2,802 | 0 | 77.2 % | 1.05/5.24/15.92 | 21.0/24.7/28.5 | 1.0–2.0 | 1 | – | 1,500 |
| 2 | 1380 | 2.068 | 2.072 | 4,243 | 4,243 | 2,859 | 0 | 79.7 % | 0.22/91.66/183.42 | 21.3/38.1/49.7 | 1.0–4.0 | 2 | – | 3,790 |
| 3 | 1380 | 2.068 | 2.080 | 533 | 8,521 | 2,871 | 0 | 99.9 % | 0.10/0.15/0.24 | 20.8/22.0/43.1 | 3.0–4.0 | 2 | – | 4,955 |

run: 8,532 sent, A 85.7 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 21,960, decode 32,160, total **54,120**. Replicas over the run: prefill 1 to 4, decode 1 to 4. Errors: none.

Shows a problem when (run-set.md §2): A phase whose settled A stays below X, or the pool held at the previous phase's size after the mix changes (a signal blind to the mix)

**Outcome: as expected** against this run's column: each phase's settled A is
above X (0.996, 1.000, 0.999, from the last new pod Ready + 120 s in phase 1,
+ 300 s in phase 2, and all of phase 3), and neither pool is held at the
previous phase's size: both follow the mix. The cost is in the openings, from
the cold start (~370 s): phase 1 opens at 2.07 req/s of 8192-token prompts,
2.1 × one prefill pod's μ_SLO, and A is 0.647 over 0 to 864 s until the
fourth prefill pod is Ready; phase 2 opens with decode at 1 (correct for
8192:256) and A is 0.446 over 1,380 to 1,884 s, with TTFT p99 183 s from the
backlog, until decode's fourth pod is Ready 504 s into the phase. Decode holds
3 to 4 in phase 3 where the need is 2, at the 256:4096 knee boundary
(2.068 / 1.034 = 2.0 per pod). Run 6 (the static fleet at this run's peaks) is
the cost reference.


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

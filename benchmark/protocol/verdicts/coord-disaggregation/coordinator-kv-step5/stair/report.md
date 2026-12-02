# Run 2: SO-active staircase (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `stair` in `gen_load.py runs`' index: SO-active staircase, blend, stages at (0.15, 0.3, 0.5, 0.7, 0.9) x C (C = 5.040 req/s); 8,715 requests over 3,450 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount 1 (pinned at 1, 150 s for the trigger windows to empty, resumed) |
| Session | `moabdi-20261201-021115-231` (07:11 to 08:30 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

Five 690 s stages of the blend at 0.15, 0.3, 0.5, 0.7 and 0.9 × C (C = 5.04
req/s), both pools starting at 1. Decode scaled 1 → 2 → 3 → 4 and prefill 1 → 2 → 3,
then both shrank to 1 after the load. Attainment dips only while a new pod is
starting: one decode pod carries stage 2 past its blend knee until the second
is Ready, and one prefill pod carries stage 3's prompts near its knee until the
second is Ready.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 690 | 0.756 | 0.725 | 2,543 | 1,562 | 500 | 0 | 100.0 % | 0.21/1.02/1.33 | 20.6/21.6/22.7 | 1.0–1.0 | 1 | – | 690 |
| 2 | 690 | 1.512 | 1.455 | 5,082 | 3,079 | 1,004 | 0 | 93.5 % | 0.25/1.47/5.67 | 23.5/32.4/36.0 | 1.0–3.0 | 2 | – | 1,059 |
| 3 | 690 | 2.520 | 2.551 | 8,606 | 5,520 | 1,760 | 0 | 98.9 % | 0.21/1.06/2.07 | 21.3/22.3/23.3 | 3.0–3.0 | 2 | – | 2,070 |
| 4 | 690 | 3.528 | 3.477 | 12,159 | 7,426 | 2,399 | 0 | 99.8 % | 0.22/1.04/1.30 | 22.9/25.9/26.8 | 3.0–4.0 | 3 | – | 2,344 |
| 5 | 690 | 4.536 | 4.423 | 15,496 | 9,403 | 3,052 | 1 error | 99.6 % | 0.23/1.07/1.46 | 24.3/25.4/26.7 | 4.0–4.0 | 4 | – | 2,760 |

run: 8,715 sent, A 98.8 %, errors {'error': 1}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 16,080, decode 26,760, total **42,840**. Replicas over the run: prefill 1 to 3, decode 1 to 4. Errors: {'error_type: HTTP Error 503, error_msg: upstream connect erro': 1}.

Shows a problem when (run-set.md §2): A stage that holds below X once the pool has had T to react, or the pool settling above the stage's need

**Outcome: problem shown (cold start).** Stage 2 holds at A 0.935, below X:
the stage starts at 690 s, A falls to 0.39 to 0.70 per 30 s bin at 915 to
975 s, and decode's second pod is Ready at 1,106 s, 416 s into the stage (the
reaction plus a ~370 s cold start from the model cache), while one decode pod
carries 1.46 req/s against its blend μ_SLO of 1.26. In stage 3, A dips to 0.89
to 0.94 at 1,575 to 1,695 s while one prefill pod carries ~0.85 req/s of
8192-token prompts (its μ_SLO 0.966); the second prefill pod is Ready at 1,886
s, about 500 s into the stage. Stages 3 to 5 end at 0.989, 0.998 and 0.996.
Decode settles one pod above the stage's need in stage 3 (3 against 2): the
spare the threshold's 70 %-of-knee rule builds in (see Amendments). The ScaledObjects follow the load
and are not the cause; the cold start is (run-set.md §2: R = 385 s).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

- 2026-12-01: stage 3's pod above the need was attributed to KV convexity; it is the 70 %-of-knee rule's spare (the KV term reads about q / (0.7 × μ_SLO(B)) below 0.7 × C, run 10).

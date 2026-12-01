# Run 4a: overload under the cap (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `overload-under` in `gen_load.py runs`' index: overload under the cap, blend: 1.512 then 0.8 x C = 4.032 req/s; 7,709 requests over 2,760 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount 1 (pinned at 1, 150 s, resumed) |
| Session | `moabdi-20261201-051712-476` (10:17 to 11:24 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

The blend at 1.512 req/s (0.3 × C) for 1,380 s, then 4.032 req/s (0.8 × C),
both pools starting at 1. Decode rose to 4 in phase 1, shrank to 2, and rose
to 4 again 437 s into phase 2; prefill stayed at 1 until 437 s into phase 2
and reached 3 only 1,277 s into it. Attainment falls at each opening and does
not recover to X in phase 2.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 1.512 | 1.512 | 5,218 | 3,297 | 2,087 | 1 error | 82.6 % | 0.31/16.87/50.20 | 22.7/38.0/63.6 | 1.0–4.0 | 2 | – | 3,222 |
| 2 | 1380 | 4.032 | 4.074 | 12,902 | 8,244 | 5,622 | 376 error | 57.0 % | 0.98/56.43/136.10 | 31.1/53.3/91.0 | 2.0–4.0 | 4 | – | 4,824 |

run: 7,709 sent, A 64.0 %, errors {'error': 377}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 13,440, decode 26,160, total **39,600**. Replicas over the run: prefill 1 to 3, decode 1 to 4. Errors: {'error_type: ClientPayloadError, error_msg: Response payload ': 211, 'error_type: HTTP Error 502, error_msg: error:message:interna': 166}.

Shows a problem when (run-set.md §2): The pool does not reach the replicas 0.8 × C needs, or A after the reaction stays below X with every replica Ready

**Outcome: problem shown (slow scale-up, backlog).** Phase 1 opens with decode
at 1: A falls to 0 to 0.06 at 225 to 375 s until decode's second pod is Ready
at 437 s (cold start). Phase 2 asks for decode 4 and prefill 2 (1.34 req/s of
8192-token prompts against one prefill pod's μ_SLO of 0.966): decode's fourth
pod is Ready at 1,817 s (437 s into the phase), prefill's second at 1,817 s
and its third at 2,657 s, so for about 7 min one prefill pod carries 1.4 × its
capacity. Prefill requests queue past the Coordinator's 60 s gateway timeout
(`llm-d-coordinator-config` `timeout: 60s`, "timeout awaiting response
headers"): 166 HTTP 502 at 1,560 to 1,680 s, one per Coordinator `prefill`
step failure. 211 `ClientPayloadError` (streams cut mid-response) follow at
1,680 to 2,160 s, during decode's ramp: 210 of them end at 300 to 301 s, the
Coordinator's `write_timeout: 300s` (amended, see below); not at a decode
scale-down, unlike #1644. With every replica Ready, phase 2's last
600 s still hold A 0.874 while the backlog drains (TTFT p99 136 s over the
phase). Against this run's column: the pool reaches the replicas 0.8 × C needs,
but A after the reaction stays below X. The EPP's 1,842 `PreconditionFailed -
no decode worker has the requested KV cache` are the Coordinator's
conditional-decode probe declining, as designed, not errors.


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

- 2026-12-01 12:45 UTC: the cause of the 211 `ClientPayloadError`, untraced
  in the first version, is the Coordinator's `write_timeout: 300s`: 210 of
  them end at 300 to 301 s (found with run 4b, where 2,929 of 2,930 do).

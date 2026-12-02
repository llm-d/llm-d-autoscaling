# Run 5: agentic sessions (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `agentic` in `gen_load.py runs`' index: agentic: 0.123 then 0.368 req/s = 0.1 and 0.3 x C x mean ISL of the blend (17633 prompt tok/s) / estimated mean prompt 14364; sessions over 4,140 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount 1 (pinned at 1, 150 s, resumed) |
| Session | `moabdi-20261201-074446-410` (12:44 to 13:58 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

64 multi-turn conversations (inference-perf `conversation_replay`: system
prompts up to 8,192 tokens, about 10 turns, tool-call gaps), Poisson session
starts at 0.123 then 0.368 req/s, both pools starting at 1. Neither pool
scaled: decode's KV trigger peaked at 0.123 (threshold 0.38) and prefill's at
1,361 uncached tokens/s (threshold 5,549). Attainment is 1.000 and 0.992 by
phase. The schedule is aligned to the run's
clock origin (no trace); 64 requests after the last stage are the sessions'
final rounds.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 0.123 | 0.111 | 991 | 38 | 153 | 0 | 100.0 % | 0.35/0.67/1.41 | 14.4/16.1/21.8 | 1.0–1.0 | – | – | 1,380 |
| 2 | 2760 | 0.368 | 0.350 | 1,768 | 134 | 967 | 0 | 99.2 % | 0.19/0.73/1.71 | 15.0/17.4/21.3 | 1.0–1.0 | – | – | 2,760 |

run: 1,120 sent, A 87.4 %, errors 0, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 64 after the last (session rounds); stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 8,880, decode 8,880, total **17,760**. Replicas over the run: prefill 1 to 1, decode 1 to 1. Errors: none.

Shows a problem when (run-set.md §2): A phase whose settled A stays below X, or a pool sized for the prompt tokens sent rather than the uncached tokens computed (prefix reuse ignored)

**Outcome: as expected.** A 1.000 and 0.992 by phase (0.993 over the run)
with both pools at 1 and every trigger far below its threshold: one pod per
role serves this load. TTFT p99 1.4 to 1.7 s, TPOT p99 about 21 ms.

Observation for the configuration (not a failure here): under the
Coordinator's conditional-decode step, every turn with fewer than 8,192
uncached tokens is prefilled on the decode pod. Over the run the decode pod
computed **2,490,073** prompt tokens itself
(`vllm:prompt_tokens_by_source_total{source="local_compute"}`), against
867,933 on the prefill pod: 74 % of the prompt computation ran on decode. (live queries; re-exported from Thanos on 2026-12-02 at a 30 s step in [`decode-share/`](decode-share/summary.txt): 2.47M on decode, 0.863M on prefill, 0.741; the EPP's decode-role uncached series reads 1.48 × decode's own work)
Decode's triggers read KV usage and waiting requests, which this work barely
moves (KV mean 0.030), so at a higher agentic load decode would have no signal
for most of its prompt work. This run's load did not reach that point.

**#1645 item 8, the prefill trigger's prediction against vLLM's measurement**
([`cache-share/summary.txt`](cache-share/summary.txt), per phase after the
2 m window's first 120 s):

| phase | EPP prompt tok/s | EPP predicted uncached | vLLM prefill prompt | vLLM prefill local_compute | EPP uncached ÷ vLLM local_compute | predicted uncached share | measured uncached share |
|---|---|---|---|---|---|---|---|
| 1 | 72 | 37 | 73 | 37 | 1.017 | 0.517 | 0.505 |
| 2 | 503 | 234 | 509 | 241 | 0.972 | 0.465 | 0.473 |

The EPP's predicted uncached work matches vLLM's within 1.7 to 2.8 %, with
about half of each prefilled prompt cached. The prediction holds on this
plant. Item 9's stress (a prefix cache squeezed near prefill's knee) was not
reached: prefill's load stayed far below its knee, because most turns are
prefilled on decode.


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), `cache-share/` (prefill side, #1645 item 8), `decode-share/` (decode side), the llm-d-benchmark report.

## Amendments

- 2026-12-01 15:55 UTC: TPOT recomputed from the first to the **last** token.
  The first version took TPOT up to each record's `end_time`, which for this
  profile (`conversation_replay`) falls a median 1.0 s (p90 5.0 s, p99 13 s)
  after the last token; short outputs then read past the TPOT limit (73 % of
  outputs of 32 tokens or fewer). A changed from 0.876 and 0.874 to 1.000 and
  0.992 per phase (0.874 to 0.993 over the run), TPOT p99 from 165 to 217 ms
  to about 21 ms, and the outcome from "problem shown" to "as expected". Found
  by checking the misses: they were short outputs with smaller inter-token gaps
  than the requests that met the limit. Every other run was recomputed the same
  way and did not change (their tails are milliseconds).

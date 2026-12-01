# Run 4b: overload over the cap (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `overload-over` in `gen_load.py runs`' index: overload over the cap, blend: 1.512 then 1.5 x C = 7.560 req/s; 12,267 requests over 2,760 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount 1 (pinned at 1, 150 s, resumed) |
| Session | `moabdi-20261201-063105-940` (11:31 to 12:39 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

The blend at 1.512 req/s for 1,380 s, then 7.56 req/s (1.5 × C), past what the
caps serve (6 replicas per role needed, 4 allowed), both pools starting at 1.
Both pools reached their cap of 4 (decode at 1,796 s, prefill at 2,096 s) and
held it to the end of the load without oscillating, then shrank to 1.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1380 | 1.512 | 1.487 | 5,382 | 3,081 | 2,052 | 1 error | 98.5 % | 0.23/1.14/2.28 | 20.8/30.8/33.6 | 1.0–3.0 | 2 | – | 2,464 |
| 2 | 1380 | 7.560 | 7.402 | 11,128 | 7,699 | 10,215 | 5126 error | 4.1 % | 160.49/224.96/270.54 | 37.6/48.6/78.8 | 2.0–4.0 | 6 | – | 4,688 |

run: 12,267 sent, A 19.9 %, errors {'error': 5127}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 19,050, decode 25,290, total **44,340**. Replicas over the run: prefill 1 to 4, decode 1 to 4. Errors: {'error_type: ClientPayloadError, error_msg: Response payload ': 2930, 'error_type: HTTP Error 502, error_msg: error:message:interna': 2197}.

Shows a problem when (run-set.md §2): The pool does not reach maxReplicaCount, or it oscillates at the cap, or errors other than the overload's own timeouts appear

**Outcome: problem shown (errors other than the overload's timeouts).** The
pools reach `maxReplicaCount` and do not oscillate at it. Phase 1 holds A
0.985. In phase 2 A is 0.041, as an overload past the cap must give, but the
overload surfaces as server errors from the Coordinator's own timeouts, not as
client timeouts (311 s): 2,197 HTTP 502 that end at 60.0 to 60.4 s, the
Coordinator's gateway client `timeout: 60s` on prefills queued behind the
backlog ("timeout awaiting response headers"), and 2,930 `ClientPayloadError`
of which 2,929 end at 300 to 301 s, the Coordinator's `write_timeout: 300s`
cutting a streamed response at 300 s. TTFT p50 160 s over phase 2.


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

- 2026-12-01: 1 of the 2,930 `ClientPayloadError` is likely a scale-down cut, not a timeout: a request sent at 810 s was cut at 891 s, 55 s after decode went from 3 to 2 at 836 s. Found when matching every run's cut streams to its scale-downs.

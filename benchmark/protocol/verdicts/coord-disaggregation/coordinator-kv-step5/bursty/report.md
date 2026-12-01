# Run 8: bursty spikes (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `bursty` in `gen_load.py runs`' index: bursty, blend: 720 s at 0.2 x C = 1.008 req/s, then 3 x (385 s at 0.7 x C = 3.528 req/s, 720 s quiet); 6,963 requests over 4,035 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount 1 (pinned at 1, 150 s, resumed) |
| Session | `moabdi-20261201-090455-767` (14:04 to 16:02 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

720 s of the blend at 0.2 × C, then three spikes of R = 385 s at 0.7 × C
(3.53 req/s), each followed by Q = 720 s at 0.2 × C, both pools starting at 1.
Decode rose to 3 to 4 after each spike and shrank in the quiet phases; prefill
moved between 1 and 2. A spike lasts about one reaction (R), so a pod
requested at its start is Ready only as it ends: each spike is served by the
pods already running when it arrives.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 720 | 1.008 | 1.051 | 3,515 | 2,326 | 757 | 0 | 98.0 % | 0.23/1.08/1.62 | 23.5/39.2/55.5 | 1.0–2.0 | 1 | – | 904 |
| 2 | 385 | 3.528 | 3.519 | 9,944 | 5,503 | 1,355 | 309 error | 19.0 % | 39.52/147.27/214.84 | 36.0/76.8/115.2 | 2.0–2.0 | 3 | – | 770 |
| 3 | 720 | 1.008 | 1.067 | 3,774 | 2,278 | 768 | 0 | 94.8 % | 0.21/1.11/8.53 | 17.3/32.8/38.8 | 2.0–4.0 | 1 | – | 2,609 |
| 4 | 385 | 3.528 | 3.571 | 12,781 | 7,518 | 1,375 | 0 | 74.4 % | 0.29/1.88/3.36 | 30.6/60.6/68.2 | 3.0–3.0 | 3 | – | 1,155 |
| 5 | 720 | 1.008 | 1.003 | 3,507 | 2,121 | 722 | 0 | 98.9 % | 0.21/1.03/1.54 | 17.2/33.7/49.5 | 3.0–4.0 | 1 | – | 2,460 |
| 6 | 385 | 3.528 | 3.390 | 9,396 | 5,367 | 1,305 | 283 error | 17.8 % | 48.88/136.87/198.66 | 36.9/78.7/103.9 | 2.0–3.0 | 3 | – | 836 |
| 7 | 720 | 1.008 | 0.946 | 3,298 | 2,059 | 681 | 0 | 99.0 % | 0.20/1.02/2.76 | 17.1/31.4/35.6 | 2.0–4.0 | 1 | – | 2,599 |

run: 6,963 sent, A 62.8 %, errors {'error': 592}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 18,090, decode 33,930, total **52,020**. Replicas over the run: prefill 1 to 2, decode 1 to 4. Errors: {'error_type: HTTP Error 502, error_msg: error:message:interna': 189, 'error_type: ClientPayloadError, error_msg: Response payload ': 403}.

Shows a problem when (run-set.md §2): A spike that is not served once the pool has reacted (R), or the pool not shrinking in the quiet phase (Q)

**Outcome: problem shown (no standing capacity for a spike).** Each spike's A
follows the decode pods already Ready when it starts: spike 1 opens with
decode 2 (one added at 537 s for the base phase) and holds A 0.190; spike 2
opens with decode 3 (left from the previous scale-up) and holds 0.744 with no
errors; spike 3 opens as decode shrinks from 3 to 2 (2,997 s, the quiet
phase's scale-down) and holds 0.178. Spikes 1 and 3 surface as Coordinator
timeouts: 189 HTTP 502 (60 s gateway client timeout on queued prefills) and
403 `ClientPayloadError` (300 s `write_timeout`). After each spike decode
reaches 3 to 4 (Ready 1,137 to 1,197 s, 2,397 s, 3,357 to 3,417 s), too late
for the spike by design (R = 385 s), and the pools shrink in the quiet phases
(A 0.948 to 0.990). Against this run's column: the pool does shrink in Q; a
spike is not served once the pool has reacted only because the reaction
ends with the spike. Serving these spikes needs standing headroom (e.g.
`minReplicaCount: 3` for decode at 0.7 × C) or a faster cold start, not a
different trigger.


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

- 2026-12-01: 2 of the 403 `ClientPayloadError` were not Coordinator timeouts: two requests sent at 2,957 and 2,963 s were cut at 3,044 s, 47 s after decode went from 3 to 2 at 2,997 s (inside the 45 s shutdown timeout plus the 15 s sample step). Found when matching every run's cut streams to its scale-downs.

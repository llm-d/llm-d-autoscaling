# Run 10: scale-down (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `scale-down` in `gen_load.py runs`' index: scale-down, blend: 1045 s at 0.9 x C = 4.536 req/s, then 1020 s steps at 0.6, 0.3, 0.1 x C; needs 4, 3, 2, 1 replicas; 9,936 requests over 4,105 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount 1 (pinned at 1, 150 s, resumed) |
| Session | `moabdi-20261201-123609-162` (17:36 to 19:13 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

H = 1,045 s of the blend at 0.9 × C (4.54 req/s), then steps of D = 1,020 s
at 0.6, 0.3 and 0.1 × C, both pools starting at 1. Decode reached 4 and
prefill 3 in the hold, then both stepped down one pod at a time: decode
4, 3, 2, 1 and prefill 3, 2, 1.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1045 | 4.536 | 4.600 | 11,976 | 7,292 | 4,807 | 1219 error | 63.4 % | 0.28/5.93/202.94 | 26.3/35.5/49.0 | 1.0–4.0 | 4 | – | 2,937 |
| 2 | 1020 | 3.024 | 2.992 | 9,895 | 6,647 | 3,052 | 0 | 100.0 % | 0.21/1.04/1.23 | 20.8/21.4/23.3 | 4.0–4.0 | 3 | – | 4,080 |
| 3 | 1020 | 1.512 | 1.533 | 5,082 | 3,348 | 1,564 | 1 error | 99.9 % | 0.20/1.01/1.48 | 19.0/21.0/21.6 | 2.0–4.0 | 2 | – | 3,119 |
| 4 | 1020 | 0.504 | 0.503 | 1,789 | 1,075 | 513 | 0 | 99.8 % | 0.20/1.00/1.32 | 17.8/19.5/20.7 | 1.0–2.0 | 1 | – | 1,469 |

run: 9,936 sent, A 82.2 %, errors {'error': 1220}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 18,540, decode 28,500, total **47,040**. Replicas over the run: prefill 1 to 3, decode 1 to 4. Errors: {'error_type: HTTP Error 502, error_msg: error:message:interna': 397, 'error_type: ClientPayloadError, error_msg: Response payload ': 823}.

Shows a problem when (run-set.md §2): A < X after a step down, requests fail at a scale-down, or replicas have not reached the new need at the end of a step

**Outcome: problem shown, mildly: decode stays one pod above the need in the
0.6 × C step, and one request is cut at a scale-down.**

The hold (stage 1) opens at one pod per role on 0.9 × C: decode was requested
at 4 at 115 s (waiting alarm, up to 771 waiting) and Ready at 415 s, prefill 3
Ready at 595 s. Before 415 s A is 0.155 per 30 s bin, and all 1,219 errors are
requests sent between 75 and 370 s (397 HTTP 502, 60 s gateway client timeout; 822
`ClientPayloadError`, 300 s `write_timeout`); from 600 s to the end of the hold
A is 0.975. The hold's A 0.634 is the start-at-minimum cost already shown by
runs 4a, 8 and 9, not part of the scale-down.

Per step down (decode; need `ceil(q / μ_SLO(B))`, μ_SLO(B) 1.260 req/s):

| step | load | need | decode Ready reached need | Ready replica-s above need | A |
|---|---|---|---|---|---|
| 2 | 0.6 × C | 3 | no: 4 for the whole step, 3 at 1,410 s after it began | 1,020 | 1.000 |
| 3 | 0.3 × C | 2 | 690 s after it began (4 to 3 at 390 s, 3 to 2 at 690 s) | 1,079 | 0.999 |
| 4 | 0.1 × C | 1 | 450 s after it began | 449 | 0.998 |

Decode does not reach 3 in step 2 because its KV term still asks for 4: the
summed 2 m KV mean over 0.38 averages 3.49 in the step's last 300 s. That is
the same sizing as run 9's spikes (3.8 to 3.9 for 0.7 × C against a need of 3):
the 0.38 threshold keeps decode about one pod above the need at 0.6 to 0.7 × C.
At 0.3 and 0.1 × C the KV term falls below the need, and decode reaches it
within 450 to 690 s: the 300 s scale-down stabilization, then one pod per 300 s.
Prefill follows its trigger (prefill uncached tokens over 5,549: 1.38 and 0.61
in the last 300 s of steps 2 and 3): 3 to 2 at 330 s into step 2, 2 to 1 at
390 s into step 3. In total decode holds 2,548 replica-s (5,096 GPU-s) above the
need over the three steps, 40 % of it in step 2.

One request fails at a scale-down (`ClientPayloadError`, step 3): it started
at 2,714 s and was cut at 2,792 s, 37 s after decode went from 3 to 2 at
2,755 s (15 s sample step), inside the plant's `--shutdown-timeout 45`. It had
run 77 s: a long-output request (up to 4,096 tokens at about 20 ms per token,
about 80 s) that outlived the 45 s drain. No other request failed in steps
2 to 4.

Against this run's column: A ≥ X after every step down; replicas have not
reached the new need at the end of step 2 (the KV threshold, as in run 9);
one request fails at a scale-down (the drain is shorter than the longest
request in the blend).


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

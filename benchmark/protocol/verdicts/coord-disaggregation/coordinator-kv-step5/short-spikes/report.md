# Run 9: short spikes (step 5)

Part of the [coordinator-kv step 5 evaluation](../../coordinator-kv-step5.md).

| | |
|---|---|
| Plant | as the summary's header (revision `8a593e95`, `UCX_NET_DEVICES` set) |
| Scenario | `coordinator-kv.yaml` with the run-only settings of the summary; thresholds patched from the GPU knees: prefill {'prefill-uncached-prompt-tokens': '5549'}, decode {'decode-kv-usage-2m': '0.38', 'decode-waiting-alarm': '5'} |
| Model, GPU | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per replica, H100 80GB HBM3 (2 GPUs per replica) |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 |
| Load | `short-spikes` in `gen_load.py runs`' index: short spikes, blend: 300 s at 0.2 x C, then 6 x (192 s at 0.7 x C = 3.528 req/s, 150 s gap at 1.008 req/s), last gap 720 s; 5,733 requests over 2,922 s, client timeout 311 s, [`profile.yaml`](profile.yaml) |
| Arm | both ScaledObjects active, starting at minReplicaCount 1 (pinned at 1, 150 s, resumed) |
| Session | `moabdi-20261201-110704-231` (16:07 to 17:29 UTC, 2026-12-01), raw results under `benchmark/results/` (not committed) |

![load vs supply, decode](load-vs-supply-decode.svg)

![load vs supply, prefill](load-vs-supply-prefill.svg)

300 s of the blend at 0.2 × C, then six spikes of R/2 = 192 s at 0.7 × C
(3.53 req/s) separated by gaps of G = 150 s at 0.2 × C, then 720 s at 0.2 × C,
both pools starting at 1. Decode went to 4 during spike 1 and held 4 until
427 s after the last spike; prefill held 2 over the same span.

Per stage (Ready is decode's; prefill's replicas are in its figure and `triggers/`):

| stage | s | set req/s | offered req/s | λ_in tok/s | λ_out tok/s | sent | errors | A | TTFT p50/p90/p99 s | TPOT p50/p90/p99 ms | Ready | need | requested replica-s | Ready replica-s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 1.008 | 0.903 | 3,234 | 1,924 | 271 | 0 | 100.0 % | 0.22/1.05/1.61 | 22.4/24.7/31.0 | 1.0–1.0 | 1 | – | 300 |
| 2 | 192 | 3.528 | 3.375 | 9,755 | 5,895 | 648 | 99 error | 15.0 % | 80.83/174.43/241.44 | 36.5/42.2/55.5 | 1.0–1.0 | 3 | – | 192 |
| 3 | 150 | 1.008 | 0.987 | 3,203 | 1,975 | 148 | 9 error | 72.3 % | 0.23/198.10/215.40 | 21.6/24.8/27.5 | 1.0–2.0 | 1 | – | 204 |
| 4 | 192 | 3.528 | 3.370 | 11,696 | 7,251 | 647 | 0 | 98.9 % | 0.23/1.04/2.01 | 22.4/23.8/25.5 | 2.0–4.0 | 3 | – | 696 |
| 5 | 150 | 1.008 | 0.967 | 3,154 | 2,207 | 145 | 0 | 100.0 % | 0.20/1.02/1.16 | 17.0/19.5/20.6 | 4.0–4.0 | 1 | – | 600 |
| 6 | 192 | 3.528 | 3.562 | 13,055 | 7,197 | 684 | 0 | 100.0 % | 0.22/1.04/1.41 | 20.9/21.6/23.3 | 4.0–4.0 | 3 | – | 768 |
| 7 | 150 | 1.008 | 1.087 | 3,780 | 2,331 | 163 | 0 | 100.0 % | 0.21/0.98/1.02 | 17.2/18.8/20.5 | 4.0–4.0 | 1 | – | 600 |
| 8 | 192 | 3.528 | 3.438 | 12,304 | 7,125 | 660 | 0 | 100.0 % | 0.21/1.02/1.23 | 20.7/21.4/22.7 | 4.0–4.0 | 3 | – | 768 |
| 9 | 150 | 1.008 | 1.027 | 3,490 | 2,156 | 154 | 0 | 100.0 % | 0.20/1.00/1.07 | 17.0/19.6/20.3 | 4.0–4.0 | 1 | – | 600 |
| 10 | 192 | 3.528 | 3.615 | 13,240 | 7,432 | 694 | 0 | 99.7 % | 0.21/1.07/1.39 | 20.9/21.8/23.2 | 4.0–4.0 | 3 | – | 768 |
| 11 | 150 | 1.008 | 1.080 | 3,702 | 2,357 | 162 | 0 | 100.0 % | 0.20/0.99/1.07 | 17.1/19.7/20.4 | 4.0–4.0 | 1 | – | 600 |
| 12 | 192 | 3.528 | 3.536 | 12,519 | 7,396 | 679 | 0 | 100.0 % | 0.21/1.04/1.39 | 20.9/21.4/22.6 | 4.0–4.0 | 3 | – | 768 |
| 13 | 720 | 1.008 | 0.942 | 3,186 | 2,053 | 678 | 0 | 100.0 % | 0.19/0.99/1.34 | 16.7/17.2/20.2 | 3.0–4.0 | 1 | – | 2,586 |

run: 5,733 sent, A 89.5 %, errors {'error': 108}, requested 0 replica-s = 0 GPU-s at 2 GPU per replica
placement: 0 request(s) before the first stage, 0 after the last; stages more than 3 sd off their set rate: none: ok

GPU-seconds (requested replica-seconds × 2 GPUs, from each role's `kube_deployment_spec_replicas`, summed over revisions): prefill 14,130, decode 25,170, total **39,300**. Replicas over the run: prefill 1 to 2, decode 1 to 4. Errors: {'error_type: HTTP Error 502, error_msg: error:message:interna': 52, 'error_type: ClientPayloadError, error_msg: Response payload ': 56}.

Shows a problem when (run-set.md §2): A spike chased with replicas Ready only after it ended, a pool that cannot shrink in the gaps (G), or A < X in a gap

**Outcome: problem shown in spike 1 and the gap after it only; no spike
chasing.** Spike 1 (300 to 492 s) is served by one decode and one prefill pod:
decode was requested at 2 at 289 s (the KV term: summed KV 0.44 at the
0.2 × C base load, above 0.38, as in run 8's base phase) and at 4 at 409 s (the
waiting alarm: 126 waiting, up to 242 at 514 s), prefill at 2 at 409 s, and none was Ready before the
spike ended (decode 2, 3, 4 Ready at 589, 649, 709 s; prefill 2 at 709 s; 300 s
from request to Ready, at the 15 s sample step). Spike 1 holds A 0.150 with 99 errors, and its backlog
carries into gap 1 (A 0.723, TTFT p90 198 s, 9 errors): 52 HTTP 502 (60 s
gateway client timeout) and 56 `ClientPayloadError` (300 s `write_timeout`),
as in runs 4a and 8. From spike 2 on, every spike and gap holds A ≥ 0.989 with
no errors.

The pool does not chase the spikes: one scale-up, then decode holds 4 through
all five gaps. The KV term (summed 2 m KV mean over 0.38) falls to 1.2 to 1.6
by the end of each gap, but the 300 s scale-down stabilization keeps the
highest recommendation of the last 300 s, which always covers the previous
spike: the gap (150 s) is shorter than the window, as the run set intends. In
spikes 3 to 6 the KV term peaks at 3.8 to 3.9, so 4 pods, against a need of 3 at
μ_SLO(B) (5.8 in spike 2, still clearing spike 1's backlog): the KV threshold
sizes this load one pod above the need. Decode Ready replica-seconds above the need from spike 2 on: 4,554
(9,108 GPU-s): 1,800 in the gaps (the hold), 888 in the spikes (the extra pod)
and 1,866 in the final 720 s (scale-down at one pod per 300 s). The gap part is
counted against a need that no pool with a 300 s cold start can follow in
150 s gaps. After the last spike
decode steps down 4, 3, 2, 1 at 2,629, 2,929 and 3,229 s (one pod per 300 s,
the last two after the load ended) with no failed requests; prefill returns to
1 at 2,569 s.

Against this run's column: A < X in gap 1, caused by spike 1's backlog on
one pod (the start-at-minimum cost already shown by run 8), not by a
scale-down; no requests fail at a scale-down. Serving the first spike needs
standing headroom or a shorter cold start, as in run 8.


Files: `stages.json`, `load-vs-supply-<role>.svg` and `.csv`, `scaledobject-<so>.json` (the live objects), `triggers/` (each trigger, and each role's Ready and requested replicas summed over revisions), the llm-d-benchmark report.

## Amendments

None.

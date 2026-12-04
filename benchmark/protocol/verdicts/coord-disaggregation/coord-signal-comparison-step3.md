# blis comparison: coordinator-kv and uncached-concurrency on the Coordinator stack

For [#1653](https://github.com/llm-d/llm-d-autoscaling/issues/1653): do
uncached-concurrency's signals (the P/D guide llm-d/llm-d#3169) size the
coord-disaggregation stack's pools as well as coordinator-kv's, at similar
GPU-seconds? The answer decides whether the Coordinator stack gets a
`coord-disaggregation/` variant of the uncached-concurrency guide or its own
guide. Every number here is a simulator number (step 3 of the
[protocol](../../README.md), [`3-blis-evaluation.md`](../../3-blis-evaluation.md));
none is a GPU measurement.

**Result.** The calibration rule matters more than the choice of signals.

- **Pre-registered arms (#1653):** at uncached-concurrency's own calibration
  rule (decode constants at 1.3 × the knee), its signals with coordinator-kv's
  settings (arm U') hold attainment 0.05 to 0.12 lower than coordinator-kv
  (arm K) on three runs, saving at most 9 % of the GPU-seconds (12 % more on
  scale-down), and 0.035 higher on one. By the rule: **coordinator-kv better**.
  Fewer GPU-seconds there are bought with SLO misses: the 1.3 × constants add
  decode pods later and fewer of them.
- **Exploratory arms (added after review of the first result, not
  pre-registered):** the same signals calibrated with headroom, 0.7 × the knee
  (K's own rule family), on the arrival rate blis counts, hold mean attainment
  0.807 against K's 0.784 for 0.3 % fewer GPU-seconds: equivalent on four runs,
  better on overload under the cap (+0.084) and bursty (+0.147), worse on
  scale-down (−0.054). Calibrated at the knee itself they read 0.781 for
  2.3 % fewer, but only with the Coordinator's over-count of the EPP's request
  counter (below); on the true arrival rate they fall to 0.664 on the staircase.
- **As shipped** (its floor of 2 + 2 pods, its behavior blocks),
  uncached-concurrency wins three runs from the standing floor, not the
  signals, and doubles the GPU-seconds of the light agentic load.

So uncached-concurrency's signals are not worse on this stack; its 1.3 ×
calibration is. A `coord-disaggregation/` variant of the uncached-concurrency
guide is viable if its constants carry explicit headroom (0.7 × the knee) rather
than relying on the Coordinator's counting. The floor finding goes to both guides.

## Plant

| | |
|---|---|
| Lab | blis-signal-lab `signals-hpa` at `febc025f` (inference-sim v0.19.0), Go 1.27.2, with three local changes not in that commit, applied as #1644's step 3 did: (1) the prefill recorder counters that step used (`prefill_computed_tokens`, `prefill_done_prompt_tokens`, `decode_computed_tokens`, `prefill_cache_query_tokens`, `prefill_cache_hit_tokens`); (2) a `prefill_dispatches` counter, counted where blis already counts `prefill_prompt_tokens`; (3) the time-varying workload generator prepending a client group's shared prefix to each prompt, as the non-time-varying path does (blis-signal-lab#10). (3) changes none of these runs: only a windowed client with a prefix group uses it, and no load here has one (the agentic run's sessions take another path; rerun without it, its HPA logs and counters are byte-identical). (1) and (2) are in blis-signal-lab `signals-hpa` at `ce063ffc` (blis-signal-lab#9), so the runs reproduce from that commit. `lab_commit` in each `blis-run.json` is the base commit only |
| Catalog | the lab's embedded catalog does not have `Qwen/Qwen3-VL-32B-Instruct` (added in inference-sim v0.20.0, inference-sim/inference-sim#2744); the runs set `BLIS_CATALOG` to a copy of the lab's catalog plus that entry from inference-sim `394af620` |
| BLIS scenario | coordinator-kv step 3's [`coord-pd-qwen3-vl-32b-h100-bf16-tp2.yaml`](coord-signal-comparison-step3/coord-pd-qwen3-vl-32b-h100-bf16-tp2.yaml), ported to the lab's current schema (`engine: {kind: vllm}` instead of `engine_version: "0.32.0"`, the only change); router: step 3's prefix decider at 8,192 uncached tokens. 4 prefill and 4 decode H100 replicas, bf16, TP2 per role |
| Coordinator | not modelled (inference-sim/inference-sim#1959): the EPP's P/D flow with the prefix decider stands in, as in [`coordinator-kv-step3.md`](coordinator-kv-step3.md) |
| Cold start | 370 s, coordinator-kv step 5's GPU measurement with the model cache ([`coordinator-kv-step5.md`](coordinator-kv-step5.md)), not the protocol's 120 s default |
| Metrics pipeline | scrape 30 s, `metrics_delay_s` 0, HPA sync 15 s, `pollingInterval` 15 s (as step 3) |
| Runs | `blis_run.py` (skill `blis-evaluation`), one at a time under its memory guard (`--max-rss 8` where the default budget was too low); blis's default seed |

Check against the previous lab: step 3's run 1a reruns on this plant with
identical final replica decisions in every row (decode KV readings 0.5 to 5.4 %
higher), and the knees below land within 0.7 % of step 3's except 2048:2048
(−7 %) and the prefill blend (−1.9 %).
A rerun of the first knee reproduced both decision logs' sha256.

## Knees and calibration

Knees: step 3's knee loads, pinned (`--pin`), read with `stage_table.py --knee 0.95`.

| Pool | Mix | μ_SLO (req/s), this plant | step 3 |
|---|---|---|---|
| decode | 8192:256 | 3.077 | 3.078 |
| decode | 2048:2048 | 0.930 | 1.000 (stage 3 reads A 0.923 here, 0.950 there: the crossing sits on that stage) |
| decode | 256:4096 | 0.673 | 0.678 |
| decode | blend | 1.162 | 1.165 |
| prefill | 8192:256 | 1.341 | 1.341 |
| prefill | blend | 4.284 | 4.369 |

C = 4 × 1.162 = 4.648 req/s. Each arm is calibrated by its own rules on this plant ([`calibration-inputs.json`](coord-signal-comparison-step3/knees/calibration-inputs.json)):

| Arm | Constant | Value | Rule |
|---|---|---|---|
| K (coordinator-kv) | prefill uncached tok/s | 7,690 | 0.7 × 1.341 × 8,192 |
| K | decode KV usage | 0.38 | the KV that puts a pod at 70 % of each single mix's knee load, read from the decode trigger's mean over each knee stage's last 180 s ([`coordinator-kv.md`](coordinator-kv.md)): 0.38 gives 65, 69 and 76 %. On this lab the long-output mixes read more KV per req/s than on step 3's (0.45 would give 72, 80 and 83 % here, 75, 72 and 66 % there); the GPU gave 0.38 too |
| K | waiting alarm | 5 | unchanged |
| U (uncached-concurrency) | decode concurrency per pod | 135 | 1.3 × the running + waiting one decode pod holds at the blend knee, 103.5 (mean over each stage's last 120 s, interpolated at μ_SLO(B)) ([`uncached-concurrency-step3.md`](../pd-disaggregation/uncached-concurrency-step3.md)) |
| U | decode completions per pod | 1.511 | 1.3 × μ_SLO(B, decode) = 1.3 × 1.162 |
| U | output length before the first completion | 2,133 | the blend's mean OSL |
| U | prefill divisor | 8,397 | 0.7 × what the formula reads at one prefill pod's blend knee: 11,996 computed tok/s. #1644's literal rule, 0.7 × μ_SLO(B, prefill) × the blend's mean ISL (10,492), counts every blend request because its plant prefilled every request; here only the 8,192-token prompts reach prefill, so the literal rule counts tokens the formula never reads. blis's `prefill_computed_tokens` reads 2.5 to 6.5 % above offered × 8,192 at the prefill knees (not explained); U's rule is defined on it |
| U | KV guard, ITL SLO | 0.8, 0.05 s | unchanged |

Two of U's constants were first set wrong (μ as μ_SLO(B) instead of 1.3 ×, and
n over each stage after its first 120 s instead of its last 120 s); both were
caught against #1644's calibration table before any result was read, and every
U and U' run was rerun with the values above.

## Arms

| Arm | Triggers and formula | Settings (min/max, HPA behavior) |
|---|---|---|
| K | coordinator-kv: prefill EPP uncached prompt tokens; decode summed KV usage and the waiting alarm ([`k.yaml`](coord-signal-comparison-step3/policies/k.yaml), from the guide's rendered `ScaledObject`s) | 1 to 4 each; prefill 1 pod / 180 s up; decode 4 pods / 60 s up; both 1 pod / 300 s down after 300 s |
| U | uncached-concurrency's, with the constants above ([`u.yaml`](coord-signal-comparison-step3/policies/u.yaml), #1644's step 3 objects) | as shipped: 2 to 4 each (decode's max 6 capped at the plant's 4), its own behavior blocks (prefill 900 s up window) |
| U' | U's triggers and formulas ([`u-prime.yaml`](coord-signal-comparison-step3/policies/u-prime.yaml)) | K's |
| U' knee (exploratory) | U' with its decode constants at the knee: concurrency 104 (1.0 × 103.5), completions 1.162 ([`u-prime-knee.yaml`](coord-signal-comparison-step3/policies/u-prime-knee.yaml)) | K's |
| U' 0.7 × (exploratory) | U' with its decode constants at 0.7 × the knee: concurrency 72, completions 0.813 ([`u-prime-07.yaml`](coord-signal-comparison-step3/policies/u-prime-07.yaml)); prefill divisor unchanged (already 0.7 ×) | K's |

U and U' each run with two translations of `lam` (`llm_d_epp_request_total`).
On the GPU, under the Coordinator, that counter reads 1.28 to 1.38 × the
client's request rate (step 5 run 10, settled windows: one count per decode
call plus one per prefill-routed request); blis's stand-in counts each arrival
once. "Coordinator lam" = arrivals + `prefill_dispatches` (what the GPU would
show); "arrivals lam" = arrivals (#1644's translation). On the blend knee the
Coordinator lam reads 1.333 × arrivals.

Translation gate: every trigger of U leaves 0 on the blend knee, and only
`lam` differs between the two translations.

## Results

Loads: `gen_load.py runs --target blis` from these knees, the same for every
arm ([`index.json`](coord-signal-comparison-step3/loads/index.json)), with K's
lengths: T 690, R 385, Q 720, G 150, H 1,045, D 1,020 s (the same as GPU step 5).
Each cell: A over the run / GPU-seconds over the load window (requested
replica-seconds × 2 GPUs, both pools). Every run completed all its requests
(no timeouts or drops).

| Run | K | U' (Coordinator lam) | U (Coordinator lam) | U' (arrivals lam) | U (arrivals lam) |
|---|---|---|---|---|---|
| 2 staircase | 0.999 / 31,440 | 0.951 / 28,560 | 1.000 / 34,140 | 0.634 / 27,420 | 0.697 / 32,640 |
| 3 mix-shift | 0.900 / 34,140 | 0.874 / 28,320 | 0.974 / 34,680 | 0.874 / 28,320 | 0.974 / 34,680 |
| 4a overload under the cap | 0.508 / 27,900 | 0.543 / 25,680 | 0.564 / 27,480 | 0.382 / 25,440 | 0.459 / 27,120 |
| 5 agentic | 0.998 / 16,560 | 0.998 / 16,560 | 0.998 / 33,120 | 0.998 / 16,560 | 0.998 / 33,120 |
| 8 bursty | 0.725 / 38,940 | 0.610 / 37,710 | 0.736 / 41,430 | 0.599 / 37,020 | 0.597 / 42,180 |
| 9 short spikes | 0.837 / 31,032 | 0.832 / 29,472 | 0.938 / 30,996 | 0.780 / 27,732 | 0.903 / 27,996 |
| 10 scale-down | 0.521 / 38,380 | 0.435 / 42,940 | 0.492 / 41,300 | 0.435 / 42,940 | 0.492 / 41,300 |

Static baseline (run 6): the mix-shift pinned at K's peaks (prefill 2, decode 4),
A 1.000 / 49,680. Against it: K 31 % fewer GPU-seconds at A 0.900, U' 43 % at
0.874, U 30 % at 0.974. Runs 4b and 7 were not run (#1653).

Exploratory calibrations of U' (same loads, same plant):

| Run | K | U' 1.3 × (Coordinator lam) | U' knee (Coordinator lam) | U' knee (arrivals lam) | U' 0.7 × (arrivals lam) | U' 0.7 × (Coordinator lam) |
|---|---|---|---|---|---|---|
| 2 staircase | 0.999 / 31,440 | 0.951 / 28,560 | 0.997 / 30,480 | 0.664 / 27,960 | 0.991 / 31,440 | 0.999 / 32,760 |
| 3 mix-shift | 0.900 / 34,140 | 0.874 / 28,320 | 0.877 / 28,980 | 0.877 / 28,980 | 0.897 / 32,760 | 0.897 / 32,760 |
| 4a overload under the cap | 0.508 / 27,900 | 0.543 / 25,680 | 0.548 / 25,800 | 0.548 / 25,800 | 0.593 / 26,220 | 0.891 / 26,580 |
| 5 agentic | 0.998 / 16,560 | 0.998 / 16,560 | 0.998 / 16,560 | 0.998 / 16,560 | 0.998 / 16,560 | 0.998 / 16,560 |
| 8 bursty | 0.725 / 38,940 | 0.610 / 37,710 | 0.736 / 38,580 | 0.606 / 38,100 | 0.872 / 39,240 | 0.873 / 39,600 |
| 9 short spikes | 0.837 / 31,032 | 0.832 / 29,472 | 0.832 / 30,432 | 0.832 / 29,112 | 0.832 / 30,432 | 0.868 / 30,912 |
| 10 scale-down | 0.521 / 38,380 | 0.435 / 42,940 | 0.480 / 42,520 | 0.480 / 42,520 | 0.467 / 41,140 | 0.467 / 42,570 |
| mean A / total GPU-s | 0.784 / 218,392 | 0.749 / −4.2 % | 0.781 / −2.3 % | 0.715 / −4.3 % | 0.807 / −0.3 % | 0.856 / +1.5 % |

### The decision rule

Against K, per run (Δ attainment, Δ GPU-seconds), with the Coordinator lam:

| Run | U' − K | U − K |
|---|---|---|
| staircase | −0.048, −9.2 % | +0.001, +8.6 % |
| mix-shift | −0.026, −17.0 % | +0.075, +1.6 % |
| overload under the cap | +0.035, −8.0 % | +0.056, −1.5 % |
| agentic | 0.000, 0.0 % | 0.000, +100 % |
| bursty | −0.115, −3.2 % | +0.012, +6.4 % |
| short spikes | −0.005, −5.0 % | +0.101, −0.1 % |
| scale-down | −0.086, +11.9 % | −0.029, +7.6 % |

- **Signals (U' against K):** K holds attainment more than 0.02 higher on
  bursty (+0.115 for 3.3 % more GPU-seconds) and scale-down (+0.086 for 10.6 %
  fewer), and on the staircase (+0.048 for 10.1 % more, at the rule's edge);
  U' holds more on overload under the cap (+0.035 for 8 % fewer). The
  mix-shift is a trade (U' 0.026 lower for 17 % fewer). By the rule:
  **coordinator-kv better**.
- **As shipped (U against K):** U is better on mix-shift, overload under the cap
  and short spikes, K on agentic (same attainment for half the GPU-seconds) and
  scale-down. Mixed.
- **U' 0.7 × (arrivals lam) against K** (exploratory): equivalent on staircase,
  mix-shift, agentic and short spikes; U' better on overload under the cap
  (+0.084 for 6.0 % fewer GPU-seconds) and bursty (+0.147 for 0.8 % more);
  K better on scale-down (+0.054 for 7.2 % fewer). By the rule's terms:
  **uncached-concurrency better**, with this calibration.
- **U against U':** the same signals with different settings differ by 0.10 to
  0.13 in attainment (mix-shift, bursty, short spikes), as much as U' differs
  from K: the settings matter as much as the signals here.

### Efficiency against the oracle (η, step 6)

η as in step 6 ([`6-efficiency.md`](https://github.com/lionelvillard/llm-d-autoscaling/blob/f110460b82efb3fe7c2de1feeaf51013d9035f1c/benchmark/protocol/6-efficiency.md), not yet on main): the oracle holds
max(1, ceil(q / μ_SLO)) replicas per pool in each stage, μ_SLO per mix from the
knees above (decode from `index.json`; prefill from
[`index-prefill.json`](coord-signal-comparison-step3/loads/index-prefill.json):
8192:256 at 1.341 req/s, the blend at 3.962 = 3 × 1.321, the rate of 8,192-token
requests where their A crosses 0.95 in the prefill blend knee, the others no
prefill load); Cost = max(requested, Ready) GPU-seconds, both pools;
η_capped = min(1, A / 0.95) × Cost* / max(Cost, Cost*). Computed with
[`efficiency.py score`](https://github.com/lionelvillard/llm-d-autoscaling/blob/f110460b82efb3fe7c2de1feeaf51013d9035f1c/benchmark/protocol/scripts/efficiency.py) (step 6's script, at that commit) for each run
([`efficiency/`](coord-signal-comparison-step3/efficiency/)); the agentic run
is closed loop and not scored.

| Run | K | U' 1.3 × | U' knee (Coordinator lam) | U' 0.7 × (arrivals lam) | U' 0.7 × (Coordinator lam) | U as shipped |
|---|---|---|---|---|---|---|
| staircase | 0.790 | 0.870 | 0.815 | 0.790 | 0.758 | 0.728 |
| mix-shift | 0.689 | 0.805 | 0.791 | 0.716 | 0.716 | 0.716 |
| overload under the cap | 0.424 | 0.492 | 0.494 | 0.526 | 0.780 | 0.477 |
| bursty | 0.407 | 0.353 | 0.415 | 0.484 | 0.480 | 0.388 |
| short spikes | 0.463 | 0.484 | 0.469 | 0.469 | 0.482 | 0.519 |
| scale-down | 0.442 | 0.329 | 0.366 | 0.370 | 0.357 | 0.387 |
| mean | 0.536 | 0.556 | 0.558 | 0.559 | 0.595 | 0.536 |
| mean at μ_SLO ± 10 % | 0.502 to 0.590 | 0.519 to 0.615 | 0.522 to 0.617 | 0.523 to 0.618 | 0.555 to 0.659 | 0.502 to 0.592 |

Static baseline (mix-shift at prefill 2 + decode 4): 0.500.

- **By η every U' calibration scores at least K's 0.536**, and U as shipped
  equals it. The spread (0.536 to 0.595) is about the size of the ±10 %
  sensitivity, so η does not separate the arms firmly; the 0.7 × arm with the
  Coordinator count is highest everywhere in its range.
- **η and the attainment-first rule disagree on U' 1.3 ×.** η caps the
  attainment factor at the objective, so meeting 0.95 for fewer GPU-seconds
  scores higher than holding 0.999 for more: U' 1.3 × wins the staircase
  (0.951 for 9 % fewer GPU-seconds) and the mix-shift on η, and loses bursty
  and scale-down, where its attainment falls well below the objective. The
  #1653 rule weighs attainment first and calls K better on the same runs.
- Waste: K's Cost exceeds the oracle's mostly by surplus Ready pods (48,060
  GPU-s over the six runs) and starting pods (15,676); U as shipped carries the
  most surplus (66,210) and the least cold-start lag (5,000 GPU-s Ready below
  the need, against K's 9,284).

### Why

From the per-stage tables ([`runs/`](coord-signal-comparison-step3/runs/)):

- **U's decode terms target past the knee.** Its concurrency and offered-demand
  constants are 1.3 × the blend knee (the rule; #1644's step 1 lists this as
  its P3 failure), so with K's settings it asks for fewer and later decode pods:
  in the staircase's second stage decode reaches 2 where K's KV term reaches 3
  (A 0.68 against 1.00); at bursty's first spike decode is still 1 (A 0.06
  against 0.37: K's KV term had added a pod in the quiet phase); the mix-shift's
  last phase peaks at 3 decode pods against 4 (A 0.94 against 1.00).
- **U's wins as shipped come from its floor.** With 2 + 2 pods standing, the
  mix-shift's second phase (need 2) holds A 1.00 against K's 0.71 while K's
  second decode pod starts, and the overload's first stage holds 1.00 against
  0.79. On the light agentic load the same floor doubles the GPU-seconds.
  coordinator-kv's v2 already proposes a decode floor of 2 for this reason
  ([`coordinator-kv-step5.md`](coordinator-kv-step5.md): every loss below X
  before overload is an opening while a pod starts).
- **With headroom, U holds pods across a spike.** U' 0.7 × keeps 3 to 4 decode
  pods through bursty's last quiet phase, where K drops to 3 and then 2, and holds
  A 1.00 in the third spike against K's 0.34. The term that holds them is the
  ITL guard, `pods × ITL p90 / 0.05`, the largest term there (1.9 to 2.5) while
  K's KV term falls to about 1.0: the guard keeps the current size while ITL
  stays near half its SLO. It serves the next spike here; in general it is
  capacity held after load leaves.
- **Where K wins, the scale-down run's opening.** Both pools start at one pod
  under 0.9 × C. U''s decode terms grow with the backlog (`conc / 72` reads
  1.3, 2.6, 3.9 at 30, 60, 90 s), so decode reaches 4 pods at 90 s; K's
  waiting alarm (42 waiting / 5 = 9, capped at 4) reaches 4 at 60 s. With a
  370 s cold start the 30 s cost A 0.19 against 0.24 in the hold and 0.53
  against 0.63 in the first step. U' also adds a third prefill pod at 1,590 s,
  after the load has dropped: during the opening, decode is saturated (KV about
  1.0, up to 637 waiting) and does not pull the KV the prefill pods hold for it
  (blis models this hold, as NIXL keeps prefill blocks until decode reads them),
  so the prefill pods sit at KV 0.98 with nothing running and 250 to 380 waiting,
  computing 0.3k to 7k tok/s while 7k to 14k are sent. When decode catches up
  (about 1,400 s) they drain that queue at 18k to 32k tok/s, and U's prefill
  term, which reads computed tokens (`max(offered × comp / done, comp)`), takes
  the drain for demand. K's prefill trigger reads offered tokens and does not.
  Decode's own signals in both arms do not see the requests queued on prefill
  (650 to 740 there at 1,080 to 1,380 s against 130 to 490 on decode); adding
  prefill's running and waiting requests to U''s `conc` changed no replica
  decision in any run (decode was already at its cap of 4 whenever that queue
  was large).
- **The Coordinator's double count props U up.** With arrivals lam, U' holds
  0.634 on the staircase and U 0.697: sized at 1.3 × the knee, decode
  under-provisions. The Coordinator's 1.28 to 1.38 × over-count of
  `llm_d_epp_request_total` roughly cancels the 1.3 ×. On the coord stack U's
  decode sizing works partly because of a counting artifact whose size depends
  on the mix (the prefill-routed share).

## Limits

- No Coordinator (probe and its latency, inference-sim#1959); `lam`'s
  Coordinator behavior is modelled from one GPU measurement.
- Cold start is a constant 370 s; n = 1 per arm (blis is deterministic per seed);
  one model and one plant.
- The runs reproduce from blis-signal-lab `signals-hpa` at `ce063ffc` (the
  counters, blis-signal-lab#9); the third local change, the generator fix
  (blis-signal-lab#10), affects none of them. blis-signal-lab is not a public
  repository.
- U's prefill divisor follows the rule's intent, not its literal formula (above).
- The knee and 0.7 × arms were added after reading the first result (prompted by
  review); they are exploratory, not part of the decision rule fixed in #1653.
  A 0.7 × rule for uncached-concurrency would need its own step 1 and a test on
  the pd-disaggregation stack, where #1644's step 1 already lists the 1.3 ×
  target as past the knee (P3).
- The loads use K's lengths (T, R, Q, G, H, D), so U's slower prefill scale-up
  (900 s window) gets no longer stages than K's.

## Files

`policies/` (the three arms' `ScaledObject`s, terms and translated policies),
`loads/index.json`, `knees/` (each knee's stage tables, HPA series and
schedule), `runs/<arm>/<run>/` (stage tables per pool, HPA series,
`blis-run.json` with `<lab>` for the lab checkout), `comparison.json` (the
table above), and the ported BLIS scenario. Raw blis output is not committed.

## Log

- 2026-12-02: smoke test, knees, calibration, matrix (35 runs), baseline. K's
  staircase first exceeded the memory guard's default budget (2.6 GiB) and was
  rerun with `--max-rss 8` (4.67 GiB). The first U and U' runs used two
  miscalibrated constants (above) and are not reported.
- 2026-12-02: exploratory arms U' knee and U' 0.7 × (both lam translations of
  the knee arm, both of the 0.7 × arm), 28 runs, all clean.
- 2026-12-02: η (step 6) for every arm and run except agentic; the scale-down and
  bursty mechanisms re-read from the HPA logs and pod series (the earlier
  attribution to the 5 m rate windows was wrong: the ramp is the proportional
  `conc` term, the held pods the ITL guard, the late prefill pod the `comp` term
  reading a backlog drain); a prefill + decode `conc` variant (14 runs) changed
  no decision.
- 2026-12-04: the generator fix checked: the agentic run is byte-identical without it, and no other load has a prefix group; the runs reproduce from `ce063ffc`.

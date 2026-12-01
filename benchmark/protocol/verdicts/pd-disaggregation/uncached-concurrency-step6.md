# Efficiency against the oracle: pd-disaggregation/uncached-concurrency

Step 6 of the [evaluation protocol](../../README.md)
([`6-efficiency.md`](../../6-efficiency.md)), produced with the
`efficiency-evaluation` skill. It scores the runs of the step 3 evaluation
([`uncached-concurrency-step3.md`](uncached-concurrency-step3.md)) and the
step 5 evaluation ([`uncached-concurrency-step5.md`](uncached-concurrency-step5.md)).

| | |
|---|---|
| Step 3 | [`uncached-concurrency-step3.md`](uncached-concurrency-step3.md) at `34a1259c`: blis-signal-lab `25f2dfb` plus task 0545's patch, DeepSeek-V2-Lite on H100 |
| Step 5 | [`uncached-concurrency-step5.md`](uncached-concurrency-step5.md) at `34a1259c`, with run 2 amended on 2026-12-01 (decode stage 3 need 3, not 4; see Amendments). Namespace `step5-uncached-concurrency-20261125` |
| Configuration | runs 2 to 10 of both steps ran the scenario at `2e607e4a`: prefill divisor 37,540; decode 510, 8.4, 2,133, 0.05. Step 3 ran its knees on the earlier GLM-5.3 constants, which do not act under pinning |
| Inputs | the same in both: TTFT ≤ 2 s, TPOT ≤ 0.05 s, X = 0.95; mix set 8192:256, 2048:2048, 256:4096 and their blend |
| Differences | stage length T 600 s (step 3) against 630 s (step 5), and phases 1,200 s against 1,260 s. Runs 8 to 10 have the same lengths in both. Step 5's router ran with 16 CPU for Envoy from run 2 on |
| Pools | prefill 2 to 4, decode 2 to 6; 1 GPU per replica in both roles |
| Oracle | §6.2: `R* = max(1, ceil(q / μ_SLO))` per stage and pool, from [`index.json`](uncached-concurrency-step3/index.json) and [`index-prefill.json`](uncached-concurrency-step3/index-prefill.json) of each step. `efficiency.py` was added in the same commit as this summary |

μ_SLO (req/s), from each step's knees:

| Pool | Mix | Step 3 | Step 5 |
|---|---|---|---|
| decode | 8192:256 | 20.267 | 18.402 |
| decode | 2048:2048 | 5.647 | 6.525 |
| decode | 256:4096 | 4.002 | 3.826 |
| decode | blend | 6.461 | 6.632 |
| prefill | 8192:256 | 6.095 | 7.978 |
| prefill | blend | 15.328 | 15.205 |
| prefill | 2048:2048, 256:4096 | not reached: need 1 | not measured: need 1 |

## Reading the tables

Each row is one run in one plant, scored over its schedule's stages. "The
need" of a pool in a stage is `max(1, ceil(q / μ_SLO))`, with q the stage's
set rate and μ_SLO the plant's for the stage's mix ([`6-efficiency.md`](../../6-efficiency.md) §6.2).
GPU-seconds are replica-seconds × GPUs per replica, summed over both pools.

**What η means.** η compares the run with a perfect autoscaler, the oracle.
The oracle knows the load in advance and, in every stage, holds exactly the
replicas the stage needs, with no cold start and no delay. η is a score from
0 to 1. A run scores 1 when it met the attainment objective (A ≥ 0.95) while
holding no more GPU time than the oracle. It loses score in two ways, and the
two multiply:

- **It missed the objective.** Meeting the SLO for half of 95 % of the
  requests halves the score.
- **It held more GPU time than the oracle.** Holding twice the oracle's GPU
  time halves the score.

So η = 0.5 can mean "met the objective at twice the oracle's cost" or "cost
what the oracle cost and served half the objective". The two factors and the
waste columns say which. Three runs of step 5:

- **The static baseline**, 0.333: it met the objective (A 0.997) but held
  3 × the oracle's GPU time (37,800 against 12,600 GPU-s).
- **Run 4a**, 0.230: it held less GPU time than the oracle and met the SLO
  for 21.8 % of the requests. The whole loss is attainment.
- **The staircase**, 0.709: it lost on both, 0.856 for attainment and 0.829
  for cost.

| Label | Definition |
|---|---|
| Status | *scored*; *inconclusive* (scored, but the run failed part of its gate; the reason follows); *flagged: the cap* (the need exceeds `maxReplicaCount` in some stage, so η measures the cap); *not scored* or *not run* (the reason follows) |
| A | attainment: requests sent that completed and met TTFT ≤ 2 s and TPOT ≤ 0.05 s, over requests sent. Errors and timeouts are misses |
| min(1, A/X) | the attainment factor, with X = 0.95: 1 when A meets the objective |
| Cost GPU-s | GPU time held: `max(requested, Ready)` replicas, integrated over the schedule |
| Cost* GPU-s | the oracle's GPU time: the need, integrated over the schedule |
| Cost*/Cost | the cost factor: 1 when the run held exactly the oracle's GPU time; above 1 when it held less |
| η | min(1, A/X) × Cost*/Cost: the attainment factor times the cost factor. Above η_capped when the run held less than the oracle, because the cost factor then rewards the replicas it did not hold |
| η_capped | min(1, A/X) × Cost* / max(Cost, Cost*): η with the cost factor capped at 1, so holding less than the oracle earns nothing. It equals η unless the run held less than the oracle. It is the score: the runs are ranked and the plants compared by it, and it is in bold |
| η_capped if A ≥ 0.95 | for a fleet that was not run: the score it would get if it met the objective, Cost* / its Cost |
| μ ±10 % | η_capped with every μ_SLO multiplied by 0.9 and by 1.1: the score's range if the knees are off by 10 % |
| surplus (floor) | Ready replicas above the need, as a share of Cost*. In parentheses, the part `minReplicaCount` holds: Ready replicas up to the floor, above the need |
| starting | replicas held but not Ready, above the need, as a share of Cost* (pods paid for while they start) |
| cold-start lag | replicas requested but not yet Ready, below the need, as a share of Cost* |
| not requested (cap) | need the policy did not ask for, as a share of Cost*. In parentheses, the part above `maxReplicaCount` |
| Output | `efficiency.py score`'s output for the run: the totals and a per-stage, per-pool table of the same quantities in GPU-seconds |
| Δ (step 5 − step 3) | η_capped in step 5 minus η_capped in step 3 |
| μ ±10 % ranges | *overlap*: the two plants' ranges share a value, so the difference is within the knees' error; *apart*: they do not |

Every share is of the run's own Cost*. Surplus and starting cost GPU time;
cold-start lag and not requested cost attainment, which A charges for.
`Cost − Cost* = surplus + starting − not requested`, in GPU-seconds.

## Step 3 (blis-signal-lab)

| # | Run | Status | A | min(1, A/X) | Cost GPU-s | Cost* GPU-s | Cost*/Cost | η | **η_capped** (μ ±10 %) | surplus (floor) | starting | cold-start lag | not requested (cap) | Output |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | stair | scored | 0.929 | 0.978 | 17,445 | 15,600 | 0.894 | 0.874 | **0.874** (0.807–0.908) | 15 % (12 %) | 2 % | 3 % | 5 % (0 %) | [txt](uncached-concurrency-step6/step3/stair.txt) |
| 3 | mixshift | scored | 0.947 | 0.996 | 19,995 | 13,200 | 0.660 | 0.658 | **0.658** (0.598–0.777) | 58 % (27 %) | 4 % | 1 % | 10 % (0 %) | [txt](uncached-concurrency-step6/step3/mixshift.txt) |
| 4a | overload-under | scored | 0.231 | 0.243 | 13,110 | 13,200 | 1.007 | 0.245 | **0.243** (0.222–0.243) | 9 % (9 %) | 1 % | 4 % | 10 % (0 %) | [txt](uncached-concurrency-step6/step3/overload-under.txt) |
| 4b | overload-over | scored, flagged: the cap | 0.120 | 0.127 | 14,580 | 19,200 | 1.317 | 0.167 | **0.127** (0.127–0.127) | 6 % (6 %) | 0 % | 3 % | 30 % (19 %) | [txt](uncached-concurrency-step6/step3/overload-over.txt) |
| 5 | agentic | not scored: no μ_SLO for its load | 1.000 | | 14,400 | | | | | | | | | |
| 6 | baseline | scored | 1.000 | 1.000 | 32,400 | 13,200 | 0.407 | 0.407 | **0.407** (0.370–0.481) | 145 % (27 %) | 0 % | 0 % | 0 % (0 %) | [txt](uncached-concurrency-step6/step3/baseline.txt) |
| 7 | bootstrap | not run (`minReplicaCount` 2) | | | | | | | | | | | | |
| 8 | bursty | scored | 0.630 | 0.663 | 111,660 | 73,575 | 0.659 | 0.437 | **0.437** (0.418–0.437) | 52 % (23 %) | 1 % | 1 % | 2 % (0 %) | [txt](uncached-concurrency-step6/step3/bursty.txt) |
| 9 | short-spikes | scored | 0.553 | 0.582 | 88,158 | 62,574 | 0.710 | 0.413 | **0.413** (0.393–0.413) | 44 % (22 %) | 1 % | 3 % | 4 % (0 %) | [txt](uncached-concurrency-step6/step3/short-spikes.txt) |
| 10 | scale-down | scored | 0.067 | 0.070 | 106,425 | 63,315 | 0.595 | 0.042 | **0.042** (0.041–0.042) | 71 % (20 %) | 1 % | 1 % | 4 % (0 %) | [txt](uncached-concurrency-step6/step3/scale-down.txt) |

Flags: runs 4a and 4b held less than the oracle (Cost < Cost*). In run 4b the
decode need of stage 2, 9 replicas, exceeds the cap of 6. Every Cost is within
0.4 % of the step 3 summary's GPU-seconds. Every identity residual is 0.

## Step 5 (GPU)

| # | Run | Status | A | min(1, A/X) | Cost GPU-s | Cost* GPU-s | Cost*/Cost | η | **η_capped** (μ ±10 %) | surplus (floor) | starting | cold-start lag | not requested (cap) | Output |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | stair | scored | 0.813 | 0.856 | 19,764 | 16,380 | 0.829 | 0.709 | **0.709** (0.655–0.764) | 17 % (12 %) | 4 % | 2 % | 1 % (0 %) | [txt](uncached-concurrency-step6/step5/stair.txt) |
| 3 | mixshift | scored | 0.881 | 0.928 | 24,357 | 12,600 | 0.517 | 0.480 | **0.480** (0.480–0.528) | 84 % (30 %) | 10 % | 1 % | 1 % (0 %) | [txt](uncached-concurrency-step6/step5/mixshift.txt) |
| 4a | overload-under | inconclusive: gate failed from 1,680 s (generator behind) | 0.218 | 0.230 | 12,492 | 13,860 | 1.110 | 0.255 | **0.230** (0.230–0.230) | 9 % (9 %) | 0 % | 3 % | 19 % (0 %) | [txt](uncached-concurrency-step6/step5/overload-under.txt) |
| 4b | overload-over | inconclusive: gate failed from about 1,440 s; flagged: the cap | 0.195 | 0.205 | 14,864 | 20,160 | 1.356 | 0.279 | **0.205** (0.205–0.205) | 6 % (6 %) | 0 % | 7 % | 33 % (19 %) | [txt](uncached-concurrency-step6/step5/overload-over.txt) |
| 5 | agentic | not scored: no μ_SLO for its load | 0.895 | | 7,560 | | | | | | | | | |
| 6 | baseline | scored | 0.997 | 1.000 | 37,800 | 12,600 | 0.333 | 0.333 | **0.333** (0.333–0.367) | 200 % (30 %) | 0 % | 0 % | 0 % (0 %) | [txt](uncached-concurrency-step6/step5/baseline.txt) |
| 7 | bootstrap | not run (`minReplicaCount` 2) | | | | | | | | | | | | |
| 8 | bursty | scored | 0.617 | 0.649 | 110,475 | 73,575 | 0.666 | 0.432 | **0.432** (0.414–0.450) | 51 % (23 %) | 1 % | 2 % | 2 % (0 %) | [txt](uncached-concurrency-step6/step5/bursty.txt) |
| 9 | short-spikes | scored | 0.533 | 0.561 | 92,663 | 62,574 | 0.675 | 0.379 | **0.379** (0.360–0.398) | 51 % (22 %) | 1 % | 4 % | 5 % (0 %) | [txt](uncached-concurrency-step6/step5/short-spikes.txt) |
| 10 | scale-down | scored | 0.706 | 0.743 | 98,435 | 63,315 | 0.643 | 0.478 | **0.478** (0.465–0.478) | 57 % (20 %) | 1 % | 1 % | 2 % (0 %) | [txt](uncached-concurrency-step6/step5/scale-down.txt) |

Flags as in step 3: runs 4a and 4b held less than the oracle; run 4b's decode
need of 9 exceeds the cap of 6. Every Cost is within 0.02 % of the step 5
summary's GPU-seconds. Every identity residual is 0. The schedule's alignment
is assumed (the traces are gone): the first request's offset was 0.027 s in
run 2 (`stages-decode.txt`), well under one second.

## Step 3 against step 5

[`compare.txt`](uncached-concurrency-step6/compare.txt):

| Run | **η_capped** step 3 | **η_capped** step 5 | Δ (step 5 − step 3) | μ ±10 % ranges |
|---|---|---|---|---|
| stair | **0.874** | **0.709** | −0.165 | apart |
| mixshift | **0.658** | **0.480** | −0.178 | apart |
| overload-under | **0.243** | **0.230** | −0.013 | overlap (step 5 inconclusive) |
| overload-over | **0.127** | **0.205** | +0.079 | apart (both the cap; step 5 inconclusive) |
| bursty | **0.437** | **0.432** | −0.005 | overlap |
| short-spikes | **0.413** | **0.379** | −0.034 | overlap |
| scale-down | **0.042** | **0.478** | +0.436 | apart |
| baseline | **0.407** | **0.333** | −0.074 | apart |

**Step 3 predicted runs 8 and 9.** Their η_capped ranges overlap, and so do
their waste splits: bursty surplus 52 % against 51 % of Cost*, floor 23 % in
both. Run 4a also overlaps, but step 5's run is inconclusive.

**Stair (run 2), −0.165.** Both factors fell: min(1, A/X) from 0.978 to 0.856,
Cost*/Cost from 0.894 to 0.829.

- Attainment. Stage 3 has A 0.697 in step 3 against 0.361 in step 5; stage 4
  has A 1.000 against 0.820. In stage 4, step 5 lost 299 streams at a decode
  scale-down and step 3 lost none. That is the drain gap: a draining blis pod
  finishes all its work. The 299 requests are 1.7 points of stage 4's 18-point
  miss. The rest of stage 4, and stage 3, are unexplained. Both plants started
  stage 3 on 2 decode pods against a need of 3, with cold-start lag 120 s
  against 133 s and not requested 45 s against 50 s of replica time.
- Cost. Prefill surplus went from 1,200 to 1,686 GPU-s, and prefill starting
  from 0 to 267. Step 5's prefill reached 3 pods in stage 4 and 4 in stage 5
  (need 2 and 3), with its composite reading 5.45 in stage 5 from the EPP's
  1.6 × token count (PF3, in step 5's run 2 report). Step 3's prefill stayed
  at 2 until stage 5. Step 3's translation reads the prompt's own tokens, so
  this is an approximated trigger.

**Mix-shift (run 3), −0.178.** Cost*/Cost moved more (0.660 to 0.517) than
min(1, A/X) (0.996 to 0.928).

- Cost. Surplus went from 58 % to 84 % of Cost*, mostly prefill: 4,980
  against 7,510 GPU-s. Step 5's prefill held 3 to 4 pods in phase 2 and 4 in
  phase 3, where the need is 1; step 3's held 3. Step 5's run 3 report puts
  the prefill composite at 4.06 in phase 1 with the EPP's 1.6 × token count
  (PF3): the same approximated trigger as in run 2. Decode starting went from
  360 to 870 GPU-s, all in phase 3. That is unexplained: step 3's cold start is
  120 s, and step 5's decode pods were Ready 121 to 125 s after their request
  at this plant's later scale-ups (step 5 summary).
- Attainment. Step 5 lost 361 streams at decode scale-downs (the drain gap)
  and had A 0.922 in phase 1 with prefill at its need. Step 5's report leaves
  that phase-1 miss unexplained (a 2:1 router split).
- Not requested. It is 10 % of Cost* in step 3 against 1 % in step 5: phase 2
  decode held 2 pods in both plants, but step 3's μ_SLO(2048:2048) of 5.647
  makes the need 3 there (12.006 / 5.647 = 2.13), and step 5's 6.525 makes it
  2. Step 3 still had A 1.000 in that phase.

**Scale-down (run 10), +0.436.** min(1, A/X) is 0.070 against 0.743, while
Cost*/Cost is 0.595 against 0.643. Step 3 has A 0.000 in stages 2 and 3, 8,640 s
at 0.6 and 0.3 × C, while step 5 has 0.937 and 0.986. Step 3's run 10 report
counts a prefill backlog of 13,606 requests per pod and 205,000 timeouts, and
leaves unexplained that prefill served 42 to 47 % of its knee capacity while
the backlog stood. The difference is unexplained. It goes the way the timeout
gap predicts: a timed-out blis request keeps its engine capacity, so recovery
after a backlog is slower than on a cluster. Neither run measured the capacity
the timed-out requests held. The backlog also raised step 3's cost: decode held
3 to 6 pods in stage 3 (need 2), against 2 to 5 in step 5.

**Overload over the cap (run 4b), +0.079.** Both plants are flagged for the
cap, and step 5's gate failed from about 1,440 s, so the difference is not
interpreted.

**Static baseline (run 6), −0.074.** Run 6 pins run 3's peak, which was 3 + 6
pods in step 3 and 4 + 6 in step 5. The extra prefill pod is the run 3
prefill difference above, carried into the static fleet.

**Ranking.** Leaving out runs 4a and 4b (inconclusive in step 5, the cap in
4b), step 5 orders the runs stair 0.709, mixshift 0.480, scale-down 0.478,
bursty 0.432, short-spikes 0.379, baseline 0.333. Step 3 gives the same order,
except that it puts scale-down last (0.042) instead of third.

## Run 3 against run 6

| Plant | Run | A | Cost GPU-s | Cost* GPU-s | **η_capped** |
|---|---|---|---|---|---|
| step 3 | 3, autoscaled | 0.947 | 19,995 | 13,200 | **0.658** |
| step 3 | 6, static 3 + 6 | 1.000 | 32,400 | 13,200 | **0.407** |
| step 5 | 3, autoscaled | 0.881 | 24,357 | 12,600 | **0.480** |
| step 5 | 6, static 4 + 6 | 0.997 | 37,800 | 12,600 | **0.333** |

In both plants run 3 scored above run 6 on this load. Run 3 used 38 % fewer
GPU-seconds than run 6 in step 3 (19,995 against 32,400) and 36 % fewer in
step 5 (24,357 against 37,800). Its attainment factor was 0.996 and 0.928. The
static fleet's surplus is 145 % and 200 % of Cost*.

**Run 6's fleet is larger than the load needs.** It is run 3's peak, so it
carries run 3's over-scaling. Prefill peaked at 3 pods in step 3 and 4 in
step 5, where the largest need of any phase is 2. A static fleet at each
pool's largest need over the three phases is 3 decode + 2 prefill pods in
both plants. Neither plant ran it:

| Plant | Static fleet | Cost GPU-s | Cost* GPU-s | **η_capped** if A ≥ 0.95 | Run 3, autoscaled |
|---|---|---|---|---|---|
| step 3 | 3 + 2, not run | 18,000 (5 × 3,600 s) | 13,200 | **0.733** | **0.658** |
| step 5 | 3 + 2, not run | 18,900 (5 × 3,780 s) | 12,600 | **0.667** | **0.480** |

If that fleet met the objective, it would score above run 3 in both plants.
Whether it would is not measured: each pool would sit at its need in its
heaviest phase, with no headroom. So these runs show autoscaling beating a
static fleet sized for its own peak. They do not show it beating the smallest
static fleet that meets the objective.

## Conclusions

2026-12-01, covering every scored run of both steps. n = 1 per run and plant.

**On the GPU plant (step 5):**

- **Surplus Ready is the largest cost** in every time-varying run: 51 to 57 %
  of Cost* in runs 8 to 10, 84 % in run 3. The prefill pool holds most of it:
  28,652 of 37,180 GPU-s in run 8, 28,245 of 36,205 in run 10, and 7,510 of
  10,588 in run 3. The floor of 2 prefill pods, where the oracle needs 1, is
  8,640 to 17,280 GPU-s of it in runs 8 to 10. Step 5 measured two causes: in
  run 10, prefill held 4 pods for 7,962 s after the load left (its 3,600 s
  scale-down window), and in runs 2 and 3, the prefill composite over-reads by
  the EPP's 1.6 × token count (PF3). §6.3's usual fixes: a shorter prefill
  scale-down window, and a prefill divisor in the EPP's token units.
- **Attainment is the larger loss** in runs 8 to 10: min(1, A/X) is 0.649,
  0.561 and 0.743, against Cost*/Cost of 0.666, 0.675 and 0.643. Below-need
  replica time (cold-start lag plus not requested) is only 3 to 9 % of Cost*
  in those runs, but it falls in the spikes and the 0.9 × C hold, where A is
  0.018 to 0.081 (step 5 reports). Run 9's spikes last R/2, and no reactive
  policy catches them (§6.4). Runs 8 and 10 lose the backlog built while
  decode scaled and prefill waited out its 900 s scale-up window (PF6,
  measured in step 5).
- **Run 2 is the most efficient run** (0.709). Its loss is attainment in
  stages 3 and 4: the backlog of the step into stage 3, and the decode
  scale-down in stage 4 that cut 299 streams (PF5, PF9).

**Step 3 as a rehearsal:** it predicted runs 8 and 9, ranked the runs as step 5
did except for run 10, and found the same largest cost (prefill surplus). It
overestimated η_capped by 0.165 and 0.178 in runs 2 and 3. The gaps that
explain part of this are the drain gap (stream cuts at scale-down) and the
EPP token count its translation does not reproduce. It underestimated run 10
by 0.436, in the direction of the timeout gap, but the mechanism was not
measured. The remaining differences in runs 2 and 3 (stage 3 attainment,
phase 3 decode starting time) are unexplained.

## Amendments

None.

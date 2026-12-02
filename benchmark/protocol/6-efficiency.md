# Step 6: Efficiency against the oracle

Part of the [evaluation protocol](README.md).

Steps 3 and 5 report, per run, what the pool did and what it cost. Step 6 puts a
price on that cost. It scores each run against an **oracle**: an autoscaler with
perfect foresight that holds, at every moment, the fewest replicas the offered
load needs, with no lag, no cold start and no shutdown delay. The score, η,
says how much of the run's GPU time bought SLO attainment the oracle would
have bought. The **waste split** says where the rest went: replicas above the
need, replicas paid for while starting, or replicas missing below the need.

Step 6 has two uses:

- **The configuration.** η and its waste split for each run of each plant say
  what to fix first. The answer for the target plant comes from step 5. Step 3
  gives the simulator's answer, before any GPU is held.
- **The rehearsal.** Each plant is scored against its own oracle, so η can be
  compared between plants where GPU-seconds cannot. Where step 3's η and
  waste split match step 5's, step 3 predicted the configuration's efficiency.
  Where they differ, the difference points at a gap in the simulator
  ([§3.2](3-blis-evaluation.md#32-what-the-simulator-models)) or in the plant.

Step 6 needs no cluster and no simulator. It reads the run directories that
steps 3 and 5 commit, and takes minutes. It can score one plant alone, if only
one of the two steps exists.

The oracle reads the run's schedule and μ_SLO, and the cost reads the
replica series the harness records (§6.2).

## 6.1 Inputs

| What | Where | Why |
|---|---|---|
| the step 3 and step 5 summaries | `verdicts/<guide>/<scenario>-step3.md`, `-step5.md` | which runs are *done*, their gate notes, μ_SLO, GPUs per replica, X |
| per run and pool: the per-stage table | `<run>/stages[-<role>].json` (`stage_table.py`) | requests sent and A per stage, requested replica-seconds as a check |
| per run and pool: the figure's table view | `<run>/load-vs-supply[-<role>].csv` | the `ready` and `requested` replica series on the run's clock |
| per pool: the schedules and capacities | `index.json` (and `index-<role>.json` for a P/D role with its own μ_SLO) | each stage's rate and mix, μ_SLO per mix and for the blend, `minReplicaCount`, `maxReplicaCount` |

The raw results under `benchmark/results/` are not needed. An evaluation older
than `stage_table.py` (its runs hold no `stages.json`) can be scored only after
`stage_table.py` is run on its raw results. If those are gone, its runs are
*not scored*.

**Before comparing plants**, check that runs 2 to 10 of both steps ran the
same configuration (the scenario commit and every threshold in the live or
translated ScaledObjects) with the same run-set inputs (SLO, X, mix set). A
capacity-derived threshold set from each plant's own knee counts as the same
configuration. Stage lengths may differ, since each plant derives them from
its own cold start. State any difference in the summary's header.

## 6.2 The oracle and η

For each scaled pool r, with g_r GPUs per replica:

```text
R*_r(t) = max(1, ceil(q_k / μ_SLO,r(m_k)))        t in stage k, with set rate q_k and mix m_k
Cost*   = Σ_r g_r ∫ R*_r(t) dt                    over the schedule's stages
Cost    = Σ_r g_r ∫ max(requested_r(t), Ready_r(t)) dt
A       = requests sent that met every SLO limit / requests sent
η        = min(1, A/X) · Cost* / Cost
η_capped = min(1, A/X) · Cost* / max(Cost, Cost*)
```

- **The oracle is the run set's need.** `R*` is the `need` column of the
  per-stage table (run-set.md §2), floored at one replica. μ_SLO is the blend's
  for a blend stage and the mix's for a single-mix stage (run 3). It is the
  pool's own μ_SLO for a P/D role, from `index-<role>.json`. A mix never
  measured on a pool because it never binds there (an index value of 10⁹)
  needs one replica.
- **Why the schedule, not the arrivals.** Every run is open loop, so the
  schedule is the offered load, and it does not depend on the policy. A
  policy that sheds, times out or delays requests cannot shrink its own
  oracle. With an oracle built from each run's admitted requests, it could:
  every rejected request would lower the oracle's need along with the
  policy's cost. μ_SLO was measured over 300 s stages of Poisson arrivals at a
  set rate, so it already absorbs Poisson noise, and sizing to a 60 s window
  of the realized arrivals would count that noise twice.
- **The cost** is the GPU time held: a pod holds its GPU from scheduling, so
  requested replicas count, and a Ready pod above `requested` (being removed)
  counts too. This matches the run set's GPU-seconds. Two limits:
  - A pod that has left Ready and is terminating is not in either series, so
    the **termination tail is not counted** in either plant. Requests a
    scale-down failed are counted in A.
  - A Pending pod that cannot get a GPU is counted, though it holds none. A
    run where that happened says so.
- **A** is the run set's attainment: errors and timeouts are misses, and the
  denominator is every request sent in the schedule.
- **Rank by η_capped.** When a run held less than the oracle (Cost < Cost*),
  η rewards the missing replicas through the cost ratio while A already pays
  for them. η_capped does not. Both are reported, and the run is flagged.
- **μ_SLO is the oracle's ruler.** The knee interpolates A between stages 25 to
  33 % apart, and a knee for a KV-bound mix is an upper bound (run-set.md §2).
  Every η_capped comes with its range when μ_SLO is scaled by 0.9 and 1.1. A
  difference between two η_capped whose ranges overlap is within the ruler's
  error.

## 6.3 Where the cost goes

On a one-second grid over the schedule, per pool, with `H = max(requested,
Ready)`:

| Component | Per second | What it is | Usual cause | Usual fix |
|---|---|---|---|---|
| surplus Ready | `max(0, Ready − R*)` | Ready replicas above the need | slow scale-down (stabilization window, one pod per period), a target utilization below 1, a trigger that over-reads | shorter scale-down window or larger steps, once removal is safe; a threshold re-derived from the knee |
| of which the floor | `max(0, min(Ready, minReplicaCount) − R*)` | the part of the surplus `minReplicaCount` holds | a standing floor | a design choice: it buys the stages and spikes the floor serves without a cold start |
| starting | `max(0, H − max(Ready, R*))` | replicas paid for, not Ready, above the need | cold start, or a scale-up that overshoots | faster start (model on local storage), a trigger that reads offered load |
| cold-start lag | `max(0, min(R*, H) − Ready)` | replicas requested but not yet Ready, below the need | cold start | faster start, a standing floor for loads that rise faster than a pod starts |
| not requested | `max(0, R* − H)` | replicas the policy did not ask for | a slow or dead-band trigger, a long scale-up window, a threshold set too high | a trigger that reads offered load, a shorter scale-up window, a threshold re-derived from the knee |
| of which above the cap | `max(0, R* − max(H, maxReplicaCount))` | need beyond `maxReplicaCount` | the cap | raise the cap, or accept it: run 4b is built to exceed it |

`Cost − Cost* = surplus Ready + starting − not requested`. The script prints
the residual of this identity, which must be 0 up to rounding. The first two
components cost GPU time. The last two cost attainment, which A then charges
for. Two runs with the same η can have different problems, and the split
tells them apart. Each component is reported in GPU-seconds and as a share of
the run's own Cost*.

The table names the usual causes. A cause is stated for a run only when the
run measured it (run-set.md §3, writing rules). The run's step 3 or step 5
report usually has the evidence: the HPA's reading, scale events, the trigger
series.

## 6.4 The runs

| # | Run | Scored | What η says there |
|---|---|---|---|
| 1 | Knees | no | they measure μ_SLO, the oracle's ruler, at one pinned replica |
| 2 | SO-active staircase | yes | how closely the pool follows a load that rises in steps longer than its reaction |
| 3 | Mix-shift | yes | whether the triggers see a change of need at a constant request rate |
| 4a | Overload under the cap | yes | how fast the pool reaches most of its cap |
| 4b | Overload over the cap | yes, flagged | the need exceeds `maxReplicaCount` by design (1.5 × C), so η measures the cap. Read "above the cap" and A, not η |
| 5 | Agentic | no | its load has no μ_SLO (the run set does not judge its sizing). Report A and GPU-seconds only |
| 6 | Static-replica baseline | yes | the static fleet's η on run 3's load, the reference for run 3 (§6.6) |
| 7 | Scale from zero | yes | the oracle holds 1 replica from the first request; the cold start shows as cold-start lag and in A |
| 8 | Bursty | yes | each spike lasts about the pool's reaction time R. Below-need time inside a spike is mostly the reaction, and surplus in the quiet phases is the time to shrink |
| 9 | Short spikes | yes | no reactive policy catches a spike of R/2: a replica requested at its start is Ready only after it ends (run-set.md §2), so only standing capacity serves it. Below-need time in the spikes is the price of holding no standing capacity, not a trigger fault. Surplus in the gaps is the pool chasing spikes |
| 10 | Scale-down | yes | surplus after each step down is how fast capacity is released |

A run whose gate failed for part of its window (for example "generator
behind from 1,680 s") is scored over the whole schedule, and its η is
marked *inconclusive* with the reason. A *discarded* or *superseded* run is
not scored.

## 6.5 Comparing step 3 with step 5

Each plant has its own μ_SLO, so its own oracle. GPU-seconds of the two plants
are not compared. η_capped, its two factors (`min(1, A/X)` and
`Cost*/Cost`) and the waste shares are. For the pool that sets C, a run whose
rates are multiples of C or of μ_SLO(B) (runs 2, 4a, 4b, 7 to 10) has the same
need in both plants. Its Cost* differs only through stage lengths.

For each run scored in both plants:

1. **The difference.** Δη_capped = step 5 − step 3, and whether the μ_SLO
   ranges of §6.2 overlap. Overlapping ranges: step 3 **predicted** this run.
2. **The factor that moved.** A difference comes from attainment, from the
   cost ratio, or from both. Say which, with both plants' numbers.
3. **The component that moved.** Name the waste share that differs most
   between the plants, and the stages it sits in (the per-stage tables).
4. **Gap or plant.** Check the difference against step 3's gaps:

   | Gap of step 3 ([§3.2](3-blis-evaluation.md#32-what-the-simulator-models)) | Moves | In runs |
   |---|---|---|
   | a draining pod finishes all its work; scale-down fails no request | A higher in step 3 when step 5 lost requests at scale-downs (`ClientPayloadError`, `requests_errored_at_end`) | 2, 3, 8 to 10 |
   | a timed-out request keeps running and holds engine capacity | A lower in step 3 after an overload or a backlog, and recovery slower | 4a, 4b, 8, 10 |
   | the cold start is a parameter (`loading_delay`), measured or the default 120 s | cold-start lag and starting | 2, 4a, 7, 8 to 10 |
   | scrapes and syncs fall on the same instants; no metrics jitter | not requested, cold-start lag | 2, 4a, 8, 9 |
   | at 0 pods the router rejects every request | A in run 7 | 7 |
   | an approximated trigger (the summary's translation table) | not requested, surplus Ready | wherever the trigger sizes the pool |
   | the plant's own capacity: μ_SLO, latencies and router are BLIS's | A at a given replica count, so the attainment factor | any |

   A difference is **explained by a gap** when the two runs' data show the
   gap's mechanism (for example step 5 counts requests failed at scale-downs,
   and step 3 counts none). A difference that only goes the way a gap predicts
   is **unexplained**, with its numbers and the gap it is consistent with. A difference in A with every replica at or above the need is a
   difference in the plant, not in the configuration.
5. **The ranking.** List the runs in order of η_capped in each plant, and say
   whether step 3 put the same runs at the bottom.

## 6.6 Steady state, load changes and the static fleet

**Why a run's η is not the long-run efficiency.** A stage lasts just long
enough to outlast one reaction of the pool (run-set.md §2), so much of it is
the pool reacting to the load change at its start. A service whose load changes
less often spends more of its time settled, so a run's η weighs load changes
more than such a service would. Step 6 therefore splits each stage at its
**settling time**: the last change of requested or Ready replicas in any pool
within the stage, plus 60 s (one trigger window).

- **The load change**, from the stage's start to the settling time: its
  length, the GPU-seconds held above the need, the GPU-seconds of Ready
  replicas below the need, and A. These are what one change of load costs.
- **The settled window**, from the settling time to the stage's end: the GPUs
  held against the need, A, and
  `settled η = min(1, A/X) × need / max(held, need)`, in GPUs summed over the
  pools. At one load level held long, this is the configuration's efficiency
  at that level: how close it settles to the need.

A settled window shorter than 120 s is **not settled**: the stage was too short
to show the steady state. A settled window with A < X kept its replicas but
not its service: the backlog of the load change may still be draining, and
only a longer stage would show whether it clears. Neither gives a steady-state
number. A per window is the mean of the figure's 30 s attainment bins inside
it, by send time. The stage's rate is constant, so each bin holds about the
same number of requests.

The settled η per load level and the cost per load change are measurements.
Combining them for a load profile the run set did not send (hours at each
level, changes per day) is a projection. Do it only for a profile the
evaluation's owner states, and label it as a projection.

**Against a static fleet.** At one load level, the oracle holds the need, and so
does a static fleet sized to it. Over a profile, a static fleet that meets X
scores the profile's mean need over its peak need. That depends only on the
profile, not on stage lengths.

- **Run 6** is the one measured static fleet. Runs 3 and 6 send the same load;
  in each plant, compare their η_capped and their two factors. Run 6 usually
  has the higher A, so the comparison says whether the GPU time saved
  outweighs the attainment lost.
- **The peak-need static fleet.** Run 6 is pinned at run 3's peak Ready count,
  so it carries any over-scaling of run 3. Next to run 6, report the static
  fleet at each pool's largest need over run 3's phases: its Cost (the fleet's
  GPUs × the schedule's length) and the η_capped it would score if it met X
  (Cost* / its Cost). It is not run, so say so. If that η_capped is above
  run 3's, the runs show autoscaling beating a fleet sized for its own peak,
  not the smallest static fleet that meets X.

## 6.7 Reports

```text
verdicts/<guide>/<scenario>-step6.md            # the summary
verdicts/<guide>/<scenario>-step6/
    step3/<run>.json, step3/<run>.txt           # efficiency.py's output per run (step 3's plant)
    step5/<run>.json, step5/<run>.txt           # the same for step 5's plant (with the
                                                #   load-change and settled-window table)
    compare.txt                                 # efficiency.py compare
```

The summary holds, in this order:

1. **A header table**: the step 3 and step 5 summaries it scores, and the
   commit of each (the evaluation can be amended later); the scenario commit
   of runs 2 to 10 in each plant; X; μ_SLO per pool and mix in each plant;
   GPUs per replica per pool; the oracle (§6.2) and the commit of
   `efficiency.py`; and any difference the inputs check of §6.1 found.
2. **Reading the tables**: the definition of every column label the tables
   use, the need, and what the shares are of.
3. **One table per plant**, one row per run: status (scored, inconclusive with
   the reason, not scored with the reason), A, `min(1, A/X)`, Cost, Cost*,
   Cost*/Cost, η, η_capped with its μ_SLO range, each waste component as a
   share of Cost*, the flags, and a link to the run's `.txt`. η_capped is in
   bold, here and in every table that shows it.
4. **The comparison** (§6.5), when both plants are scored: `compare.txt`'s
   table, then one paragraph per run that differs, with steps 1 to 4. Then the
   ranking (step 5).
5. **Steady state and load changes** (§6.6), per plant: the settled η by load
   level, from the settled windows with A ≥ X; the settled windows with A < X
   and the stages that did not settle; and the cost of each kind of load
   change.
6. **Against a static fleet** (§6.6), per plant: run 3 against run 6, and the
   peak-need static fleet.
7. **Conclusions**: per plant, the runs with the lowest η_capped and, for each,
   the factor and the component that cost the most, with the usual fix from
   §6.3 when the run's report measured the cause. Then whether step 3
   predicted step 5, run by run.
8. **Summary and next steps**: the findings in a few bullets, then the ten most
   important next steps, most important first. Each names what to change or
   run, and the finding and numbers that call for it.

The writing rules of run-set.md §3 apply. Each run is one sample (n = 1), so
η_capped carries the μ_SLO range, not a confidence interval. Every number
comes from a file in the step 6 tree or in the scored run's directory.

**Amendments.** If a step 3 or step 5 report is amended after step 6 (a
changed number, a superseded run), rerun step 6 for the affected run, update
the summary, and add a dated entry to its **Amendments** section.

## 6.8 Procedure

The [`efficiency-evaluation` skill](../../.claude/skills/efficiency-evaluation/SKILL.md)
runs these steps in this order, with the commands.

1. **Read** the step 3 and step 5 summaries. List the *done* runs and their
   gate notes. Check §6.1: the files per run, the same configuration, the same
   inputs.
2. **Score** each run of §6.4 in each plant, with one `--pool` per scaled pool:

   ```bash
   S=benchmark/protocol/scripts
   python3 -I $S/efficiency.py score <step N run dir> --run <run> --plant stepN --objective <X> \
     --pool index=<step N dir>/index.json,gpus=<G> \
     --json <step6 dir>/stepN/<run>.json > <step6 dir>/stepN/<run>.txt
   ```

   For P/D, give each role its index and GPUs:
   `--pool index=<dir>/index.json,gpus=<G>,role=decode --pool index=<dir>/index-prefill.json,gpus=<G>,role=prefill`.
   `--run` is the index's name (`stair`, `mixshift`, `baseline`, ...),
   whatever the directory is called. `baseline` uses `mixshift`'s schedule.
   Read the notes: an alignment it had to assume, a requested series
   missing, requested GPU-seconds that disagree with `stages.json` by more
   than 1 % (then give `--trace`, if the run's trace still exists).
3. **Compare**:
   `python3 -I $S/efficiency.py compare <step6 dir>/step3/*.json <step6 dir>/step5/*.json > <step6 dir>/compare.txt`.
4. **Write the summary** (§6.7). Read each diverging run's per-stage tables in
   both `.txt` files and in the step 3 and step 5 reports before writing why it
   diverges.
5. **Check**: the identity residual is 0 in every run; each plant's GPU-seconds
   are within 1 % of its summary's; reread the summary against the writing
   rules; run `pre-commit` on the files; commit.

## 6.9 What step 6 does not settle

- **Variance.** Each run is one sample. A difference inside the μ_SLO range
  is not resolved, and one outside it is still n = 1.
- **The work measure.** The oracle sizes by request rate per mix at μ_SLO, the
  unit the run set measures. A configuration that keeps headroom on purpose (a
  target utilization U < 1) shows that headroom as surplus Ready. The run set's
  mix-shift check already allows for it.
- **The termination tail and unschedulable Pending pods** (§6.2).
- **The long-run steady state.** The settled windows come from stages a few
  minutes long. A stage that never settled, or settled with a backlog, has no
  steady-state number, and a KV-bound mix can still tip after several minutes
  (run-set.md §2). Only a longer hold measures it.
- **Any load profile but the run set's**, except as a labeled projection
  (§6.6).
- **The agentic run**, which has no oracle.
- **Cost beyond the GPU**: the router, the EPP and the KEDA stack are not
  priced.
- **Other plants and loads.** η holds for the plant and the run set that
  produced it.

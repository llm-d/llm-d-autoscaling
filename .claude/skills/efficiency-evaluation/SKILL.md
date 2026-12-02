---
name: efficiency-evaluation
description: Run step 6 of this repo's autoscaling evaluation protocol (benchmark/protocol/) — score the runs of a scenario's step 3 (blis-signal-lab) and step 5 (GPU) evaluations against a perfect-foresight oracle built from the run set's schedule and each plant's own μ_SLO; report η, η_capped and the waste split (surplus Ready, the minReplicaCount floor, starting pods, cold-start lag, replicas not requested, need above the cap) per run; compare the two plants run by run; and compare autoscaling with the static fleet. Works from the committed run directories, with no cluster or simulator. Use when asked for the efficiency of a scaling configuration, its η or waste breakdown, how far it is from the oracle, whether step 3 predicted step 5, or whether autoscaling beat the static baseline. Invoke with /efficiency-evaluation <guide>/<scenario> [--objective X].
---

# Efficiency evaluation

**Arguments:** `$ARGUMENTS`: a scenario evaluated by step 3, step 5 or both,
named `<guide>/<scenario>` as its verdicts are
(`benchmark/protocol/verdicts/<guide>/<scenario>-step3.md`, `-step5.md`).
`--objective X` overrides the X the summaries state (they must agree).

The rules live in the protocol. This skill adds the order, the checks and the
commands. Read first:

- [`benchmark/protocol/6-efficiency.md`](../../../benchmark/protocol/6-efficiency.md):
  the inputs (§6.1), the oracle and η (§6.2), the waste split (§6.3), which
  runs are scored (§6.4), the comparison between plants (§6.5), steady state,
  load changes and the static fleet (§6.6), the report (§6.7);
- [`benchmark/protocol/run-set.md`](../../../benchmark/protocol/run-set.md):
  the runs (§2) and the writing rules (§3);
- the step 3 and step 5 summaries of the scenario, and §3.2 of
  [`3-blis-evaluation.md`](../../../benchmark/protocol/3-blis-evaluation.md)
  for the simulator's gaps.

The script is `benchmark/protocol/scripts/efficiency.py` (standard library
Python). `score` scores one run, and `compare` tabulates the two plants.

## Step 1: Inventory

From each summary, write down:

- the runs and their status: *done*, *done* with a gate note (a partial
  window, for example "generator behind from 1,680 s"), *discarded*,
  *superseded*, *not run*;
- X, the SLO, the mix set, μ_SLO per pool and mix, GPUs per replica per pool,
  `minReplicaCount` and `maxReplicaCount` per pool;
- the scenario commit and the thresholds of runs 2 to 10. Step 3 can recalibrate
  its constants after its knees, so read its calibration section;
- the index files: `index.json`, and `index-<role>.json` for a P/D role with
  its own μ_SLO;
- the directory of each run. Run 6 can be named `baseline` or
  `mixshift-static`; its index name is `baseline`.

Check §6.1 for each run that §6.4 scores: `stages[-<role>].json` and
`load-vs-supply[-<role>].csv` with `ready` and `requested` series. A run
without `stages.json` predates `stage_table.py`. Run that script on the raw
results if they are still under `benchmark/results/`, and mark the run *not
scored* if they are not. If the plants ran different configurations or
inputs, stop the comparison and score each plant alone. Say so in the header.

## Step 2: Score

`O=benchmark/protocol/verdicts/<guide>/<scenario>-step6`, `S=benchmark/protocol/scripts`.
For each plant N in 3 and 5, and each scored run:

```bash
E=benchmark/protocol/verdicts/<guide>/<scenario>-stepN
python3 -I $S/efficiency.py score $E/<run dir> --run <index name> --plant stepN --objective <X> \
  --pool index=$E/index.json,gpus=<G> \
  --json $O/stepN/<index name>.json > $O/stepN/<index name>.txt
```

For P/D, use one `--pool` per scaled role:
`--pool index=$E/index.json,gpus=<G>,role=decode --pool index=$E/index-prefill.json,gpus=<G>,role=prefill`.
A role that no ScaledObject scales is not a pool here. Name its fixed
GPU-seconds in the summary.

After each run, read the `.txt`:

- `identity residual` must be 0.0;
- `Cost` must be within 1 % of the run's GPU-seconds in its summary;
- `note:` lines: an assumed alignment is fine (the error is under one
  inter-arrival gap). A requested-GPU-seconds disagreement with `stages.json`
  needs `--trace <run>.csv` if the trace still exists, and a note in the
  summary if it does not. A missing `requested` series means starting pods
  are not seen;
- `flag:` lines go into the summary's table.

## Step 3: Compare

```bash
python3 -I $S/efficiency.py compare $O/step3/*.json $O/step5/*.json > $O/compare.txt
```

For each run with ranges apart, or where the largest waste share differs
between the plants, work through §6.5 steps 2 to 4. Open both `.txt` files'
per-stage tables, find the stages where the component moved, and read those
stages in the step 3 and step 5 run reports. A gap from the §6.5 table explains
a difference only when the two runs' data show its mechanism (step 5's errors
at scale-downs against step 3's zero). A difference that only goes the way a
gap predicts is *unexplained*: give the numbers and name the gap.

## Step 4: Write the summary

`benchmark/protocol/verdicts/<guide>/<scenario>-step6.md`, per §6.7: the
header, the definitions of the table labels, one table per plant, the
comparison and ranking, steady state and load changes, the static fleet (run 3
against run 6, and §6.6's peak-need static fleet, read off run 3's per-stage
needs), the conclusions, the summary with the ten most important next steps,
and an empty **Amendments** section. Link each row to its `.txt`. Shares are of
the run's own Cost*. Name the factor (`min(1, A/X)` or `Cost*/Cost`) that is
smaller in each run, before the waste split.

For steady state, read the load-change and settled-window table at the end of
each `.txt`. Group the settled windows with A ≥ X by load level (the stage's
need in GPUs, and its mix). List the windows with A < X (backlog) and the
stages that did not settle apart, without a steady-state number. For load
changes, group the stages by kind (a spike up, a spike down, a step down) and
give the range of their length, GPU-seconds above and below the need, and A.

Each next step names what to change or run, and the finding that calls for it,
with its numbers. Order them by what they would recover: GPU-seconds of
surplus, attainment lost, or a result that is missing or inconclusive.

Conclusions follow the writing rules: arithmetic between measured numbers,
n = 1, a cause only where a run measured it. A fix from the §6.3 table is a
suggestion tied to the component, not a finding.

## Step 5: Check and commit

Reread the summary against run-set.md §3's writing rules. Then run
`pre-commit run --files <the new files>` and commit the summary and the
step 6 tree. If a step 3 or step 5 report is amended later, rerun Step 2 for
that run, then update the summary and its Amendments.

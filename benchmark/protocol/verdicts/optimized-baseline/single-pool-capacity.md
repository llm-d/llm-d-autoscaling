# Sequence-capacity sensitivity

<!-- markdownlint-disable MD013 -->

The retained 1,957-trial archive contains 1,925 runs at 64 scheduler slots and
32 shared-prefix sensitivity runs at 32 slots. It contains no 128-slot runs.
The native deployment configuration, rather than the scaling target or live
backend overlay, establishes each capacity. All archive checksums passed;
reconstruction matched three frozen inputs and five reports byte for byte.

This extension adds 762 unique public-substitute simulations and reuses 384
trials: 216 calibration and 144 evaluation trials at 64 slots, plus 24 shared-prefix
trials at 32 slots. The extension comparison contains 666 calibration and 480
unique held-out trials; the complete retained study contains 2,719 unique trials.
Every reported evaluation cell uses eight paired held-out seeds.

## Independently selected targets

| Scheduler max_num_seqs | KV | Engine running | Router in-flight |
| ---: | ---: | ---: | ---: |
| 32 | 0.15 | 24 | 32 |
| 64 | 0.15 | 24 | 24 |
| 128 | 0.15 | 24 | 24 |

The fixed comparison uses 0.15, 24, and 24 at every capacity. Calibration
independently selects the same targets at 64 and 128 slots. At 128 slots, count
target 24 exceeds target 48 by only 0.0086 percentage points of mean calibration
attainment. This is a coarse-grid, three-seed selection under the stated rule,
not an optimal or portable production threshold. Complete candidate scores are
in [frozen configurations](single-pool-signals/capacity-frozen.json).

## Primary results at 120-second startup

Each signal cell gives joint SLO attainment (%), mean sampled Ready+Loading
replica-seconds, and failed requests, in that order. Offers are summed over
the eight seeds. Targets in this table are fixed.

| Slots | Workload | Offers | KV: SLO / replica-s / failures | Running: SLO / replica-s / failures | In-flight: SLO / replica-s / failures |
| ---: | --- | ---: | ---: | ---: | ---: |
| 32 | shared | 6232 | 12.32 / 900.000 / 0 | 30.34 / 2308.125 / 0 | 64.79 / 2426.250 / 0 |
| 32 | memory | 3184 | 56.82 / 2617.500 / 0 | 8.86 / 1976.250 / 0 | 37.44 / 2403.750 / 0 |
| 32 | overload | 15240 | 4.90 / 1419.375 / 9226 | 9.38 / 2745.000 / 4396 | 11.87 / 3140.625 / 2241 |
| 64 | shared | 6232 | 19.58 / 900.000 / 0 | 72.21 / 2420.625 / 0 | 72.21 / 2401.875 / 0 |
| 64 | memory | 3184 | 56.91 / 2617.500 / 0 | 8.86 / 1976.250 / 0 | 37.41 / 2403.750 / 0 |
| 64 | overload | 15240 | 21.06 / 2863.125 / 697 | 22.26 / 3009.375 / 670 | 34.57 / 3091.875 / 668 |
| 128 | shared | 6232 | 42.46 / 1393.125 / 0 | 67.86 / 2401.875 / 0 | 67.86 / 2401.875 / 0 |
| 128 | memory | 3184 | 56.85 / 2617.500 / 0 | 8.86 / 1976.250 / 0 | 37.44 / 2403.750 / 0 |
| 128 | overload | 15240 | 71.92 / 2902.500 / 0 | 71.92 / 2968.125 / 0 | 71.92 / 2968.125 / 0 |

The calibrated comparison changes only 32-slot in-flight to target 32:

| Workload | Offers | Joint SLO % | Replica-s | Failures |
| --- | ---: | ---: | ---: | ---: |
| shared | 6232 | 56.90 | 2368.125 | 0 |
| memory | 3184 | 23.90 | 2370.000 | 0 |
| overload | 15240 | 11.73 | 3133.125 | 2241 |

The [complete matrix](single-pool-signals/capacity-results.csv) includes both
threshold comparisons, both startup delays, failures, joint attainment, and
mean within-seed p95 TTFT/TPOT among successful requests.
The [paired results](single-pool-signals/capacity-paired.json) include seed-level
differences and 95% intervals for candidate-minus-KV, in-flight-minus-running,
and the change in candidate-minus-KV gaps relative to 64 slots.

## Interpretation

At fixed targets and 120-second startup, shared-prefix running-minus-KV joint
attainment is 18.02, 52.63, and 25.40 percentage points at 32, 64, and 128
slots. The corresponding in-flight gaps are 52.47, 52.63, and 25.40 points.
Lowering capacity to 32 weakens running's advantage and separates it from
in-flight. Relative to 64 slots, running's gap changes by -34.61 points at 32
slots (95% paired interval [-36.06, -33.18]) and by -27.23 at 128 slots
([-34.29, -21.28]). In-flight's fixed-target change at 32 slots is -0.16 points
[-0.42, 0.18]; the interval includes zero. Raising capacity to 128 weakens both
count signals' advantages as KV begins scaling. For running, increasing capacity
from 64 to 128 improves mean within-seed p95 TTFT from 31,219 to 3,839 ms but
worsens p95 TPOT from 40.19 to 66.97 ms; joint attainment falls from 72.21% to
67.86%. Higher sequence capacity changes the latency tradeoff. Every
shared-prefix request finishes within the deadline, so these are latency-SLO
differences.

KV retains the cold-memory joint-SLO lead at all three capacities. Fixed-target
gaps change little with capacity. At 32 slots, separately calibrated in-flight
target 32 spends less than target 24 but has lower joint attainment on shared
prefix and cold memory. Capacity-aware calibration does not remove the workload
dependence.

At 32 slots, sustained-overload failures are 9,226 for KV, 4,396 for running and
2,241 for in-flight per 15,240 offers. The count signals' failure advantages are
larger than at 64 slots, where failures are 697, 670 and 668. Running's SLO gap
over KV strengthens at 32 slots, while in-flight's weakens. Absolute attainment
is lower and spending differs substantially: 1,419.375 KV, 2,745 running and
3,140.625 in-flight replica-seconds. At 128 slots all three have zero failures
and 71.92% attainment; KV uses 2,902.5 replica-seconds versus 2,968.125 for
either count signal. The overload advantage disappears at this capacity, and KV
has lower cost for the tied reported outcomes.

No primary joint-attainment ranking reverses: counts lead shared-prefix, KV
leads cold memory, and counts lead overload at 32/64 before tying at 128. The
30-second startup cells preserve these workload rankings. At 128 slots, all
three overload arms attain 95.16% with zero failures; KV uses 2,878.125
replica-seconds versus 2,934.375 for either count signal. These supplemental
cells use the same frozen 120-second calibration.

At 30-second startup on cold memory, calibrated in-flight target 32 at capacity
32 attains 51.07% versus 52.17% for running target 24. This is a point-estimate
reversal of their 64-slot ordering, but the paired interval for in-flight minus
running is -1.10 points [-12.97, 7.98]. The interval includes zero, so the
reversal is inconclusive.

## Experimental controls

The intervention changes the simulated vLLM scheduler `max_num_seqs` to 32,
64, or 128. It is distinct from the KEDA/HPA per-replica signal target.
The fixed-target comparison holds KV=0.15 and running=in-flight=24.
The capacity-aware comparison independently selects a target for each signal
and capacity using calibration seeds 113, 127, and 131 across the original six
workload classes. KV candidates are 0.02, 0.055, 0.15, 0.4. Count candidates are
4, 12, 24, 48 multiplied by capacity/64. The initial candidates preserve the original
fractions of sequence capacity, while the KV denominator is unchanged. At 32
slots all initial in-flight candidates exceeded the 2,100 replica-second ceiling
(the cheapest averaged 2,133.333), so a target of 32 was added for that signal
using 18 calibration-only runs before new held-out evaluation. The budget and
selection objective were unchanged; initial infeasible scores are retained.

The original selection objective minimizes mean failure fraction, then maximizes
mean joint SLO attainment, then minimizes mean cost, then prefers the larger
target. Candidates must have mean calibration cost at most 2,100 replica-seconds.
This common ceiling does not match evaluation costs. The complete calibration
is frozen before new held-out evaluation. Evaluation seeds are 149, 163, 179,
191, 199, 223, 239, and 257. No held-out outcomes select thresholds.

The shared-prefix, cold-memory, and sustained-overload evaluation phases and
arrival streams are frozen from the 64-slot study. Load is not rescaled to a new
capacity-specific knee. Every arm and capacity sees the same request identities,
arrival times and token shapes for a seed. Startup is 120 seconds for the primary
comparison and 30 seconds for supplemental sensitivity. Each trial starts with
one Ready replica; bounds are one to four. Qwen3-14B, H100, TP2/DP1, eight-GPU
node budget, 16-token KV blocks, 8,192 batched tokens, 32,768 model length,
90% GPU memory utilization and enabled prefix caching remain fixed. Native
reports retain 736,736 KV tokens per replica across capacities.

The substitute controller samples every 15 seconds with a 7.5-second actuation
delay and a 300-second scale-down window, and credits Loading replicas.
A request succeeds only when completed within the 311-second deadline.
Joint attainment additionally requires TTFT <= 2 seconds and mean TPOT <=
50 milliseconds. Every offered request is in its denominator. TTFT and TPOT
columns average each seed's p95 among successful requests; failed requests
are excluded from latency summaries and remain SLO misses. Replica-seconds
sample Ready plus Loading for 900 seconds and exclude drain tails.

Uncertainty uses paired seed bootstrap with 5,000 draws and random seed 1595.
The eight seeds are the sampling units. Intervals are exploratory, pointwise,
and have no multiple-comparison adjustment. Capacity-change contrasts compare
the candidate-minus-KV gap with the same gap at 64 slots, using paired seeds.
Signal rankings depend on the outcome and realized cost; these runs do not
establish equal-spend dominance or a portable production threshold.

This is a public substitute simulation pinned to inference-sim e7597a8c with
the existing research patch. It is not the official BLIS signal-lab plant,
live Kubernetes signal verification, or a live GPU benchmark. The actual engine
and controller signals, model timing, gauge semantics and scale-down behavior
require validation in the target deployment. Production defaults stay unchanged.

## Reproduction and validation

Build the pinned substitute with the [existing instructions](single-pool-signals.md#reproduce-representative-substitute-trials).
Set `simulator_checkout` to the pinned checkout and choose new `report_output`
and `replay_output` directories. The audit checks frozen calibration and seed coverage;
the report command regenerates the CSV and paired JSON without simulator runs.

```bash
fixtures="$PWD/benchmark/protocol/verdicts/optimized-baseline/single-pool-signals"
python3 -B "$fixtures/capacity_replay.py" audit
python3 -B "$fixtures/capacity_replay.py" report --output "$report_output"
cmp "$fixtures/capacity-results.csv" "$report_output/capacity-results.csv"
cmp "$fixtures/capacity-paired.json" "$report_output/capacity-paired.json"
```

A filtered replay executes the exact stored workload and policy, changes only
the scenario sequence capacity, and verifies full request/controller digests
and the derived summary:

```bash
GOMAXPROCS=2 python3 -B "$fixtures/capacity_replay.py" replay \
  --binary "$simulator_checkout/colocated-blis" --output "$replay_output" \
  --capacity 128 --stage eval --workload overload --startup 120 --seed 149
```

Omit filters to reproduce all 1,146 unique trials in this comparison. This
follow-up executed only missing trials; equivalent retained trials were reused.
Validation rederived all native request and controller summaries, verified actual
capacity and KV geometry, independently checked calibration and pairing, and
regenerated the portable reports byte for byte. No additional duplicate
simulation replays were run for validation. The existing nine representative
64-slot replay digests remain available in the original packet.

Independent review found no unresolved blocking design, implementation, or
numerical findings. Official BLIS, live signal verification and GPU validation
remain pending. Production defaults and staging manifests are unchanged.

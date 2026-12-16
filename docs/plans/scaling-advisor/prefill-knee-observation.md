# Observing prefill.knee from a live range

How the scaling advisor's Calibration panel observes `prefill.knee` today, where that
observation drifts from the knee the evaluation protocol measures, and what to change.

## What the advisor does now

`prefill.knee` is a `tuning.capacity` parameter of the `uncached-concurrency` template:

```yaml
tuning:
  capacity:
    parameter: prefill.knee     # 53,628 computed prompt tokens/s per pod
    load: comp                  # sum(rate(vllm:prompt_tokens_by_source_total{source="local_compute"}[5m]))
    scale: ${prefill.target}    # 0.7: each pod is sized to 37,540
    slo: queue-prefill          # vllm:request_queue_time_seconds <= slo.queue (0.5 s), 2m rate
```

`timeline.py` gives `calibrate.assess` one point per 15 s grid step. Each point pairs
`comp / Ready replicas` with the fleet's queue-time attainment at that moment. `assess`
puts the points into 12 equal-width load bins, from 0 to the highest load seen, and drops
bins with fewer than 3 points. The knee is the lowest load in the first bin whose median
attainment is below the target (0.9). The verdict (too-high, tight, agrees, and so on)
compares that knee with `prefill.knee × prefill.target` and with `prefill.knee`.

The protocol defines the same knee differently (run-set.md §2, run 1). μ_SLO is measured
on **one replica** with autoscaling paused, over four 300 s stages at 0.6, 0.8, 1.0 and
1.25 × an estimate. **Client-side** attainment A of the run's SLO is interpolated linearly
to where it crosses X. For the blend, 15.328 req/s × 3,498.7 tokens gives 53,628 tokens/s.

## Where the two disagree

Measured by replaying synthetic data through `calibrate.assess` with a true knee of
50,000 tokens/s per pod:

| # | Cause | Effect | Size |
|---|---|---|---|
| 1 | **Imbalance across pods.** The load is the fleet's mean per Ready replica, and attainment is pooled over every pod. The hottest pod misses first, which drags the pooled attainment down while the mean load is still below the knee | The knee reads low, so the verdict leans to "tight" or "too-high" | 2 pods, 55/45 split: 46,667 ("tight"). 60/40: 40,833 ("tight"). 50/50: 52,500 ("agrees") |
| 2 | **Bin quantization.** The knee is the first missing bin's lowest point, so it lands up to one bin width (top/12) away from the crossing. The protocol interpolates | ± one bin width | 52,500 for a true 50,000 (+5 %) on a 0 to 70,000 range |
| 3 | **Window mismatch.** `comp` is a 5m rate and attainment a 2m one. When load steps up, attainment drops before `comp` catches up, so misses are charged to a lower load | Reads slightly low. Small for 300 s stages, but it can flip a verdict at the boundary | protocol knee run: 49,500 ("tight"). With `comp` at 2m: 50,000 ("agrees") |
| 4 | **A different SLO.** Queue-time ≤ 0.5 s at the vLLM prefill pod is only part of the client-side SLO the protocol's A measures (TTFT and TPOT, including the KV transfer and the EPP) | The two knees agree only if `slo.queue` matches the share of TTFT the protocol allows for queueing | not measured. It depends on the run's SLO |
| 5 | **The x-axis saturates.** `comp` is work done, so per-pod load cannot exceed the pod's capacity. Past the knee every point piles up at about capacity | Harmless when the knee sits just below capacity (the knee is a cliff, traps/run-set §"Knee stages"). It hides how far past the knee a range went | — |
| 6 | **Noisy sparse bins.** A bin of 3 points (45 s) at low load, for example one cold-start episode, can be the "first miss" | A knee far too low. It did not happen in the tested ranges: with hundreds of points, the median absorbs one episode | 12 bad points among 222: no effect |

Discovery already guards against double-scraped vLLM series (trap T14; `discover.py`
pins the role label when some series carry it, and notes the duplicates otherwise).

## Proposals, in order of value

1. **Per-pod points (fixes 1).** Read the load and the attainment per pod:
   `sum by (pod) (rate(vllm:prompt_tokens_by_source_total{…,source="local_compute"}[2m]))`
   and `sum by (pod, le) (rate(vllm:request_queue_time_seconds_bucket{…}[2m]))`. Then
   emit one point per pod per grid step. Ready-replica division goes away, a pod that has
   just turned Ready shows as its own low-load point, and imbalance spreads the points
   instead of biasing them. This needs `tuning.capacity` to say how to split the load
   query by pod. The simplest form: when the load trigger is a plain `sum(...)` over the
   role's selector, rewrite it as `sum by (pod)(...)` (the formula's other triggers are not
   involved). Otherwise fall back to today's fleet mean. The cost is N× more points and
   per-pod histogram queries.
2. **Interpolate the crossing (fixes 2, matches the protocol).** Take the last bin that
   holds and the first that misses, and interpolate the load linearly between their
   medians at the target. This is the protocol's rule applied to bins. Keep "or lower"
   when no bin holds.
3. **One window for both axes (fixes 3).** Read the load for calibration with the SLO's
   rate window (`2m` by default) rather than the trigger's own `[5m]`. The panel already
   shows its own load query (`loadQuery`), so it can show the rewritten one. Rewriting
   `[5m]` inside a template's query is fragile. A cleaner option is an optional
   `tuning.capacity.query`: a calibration-only load query in the template, which
   proposal 1 needs anyway.
4. **Say which SLO the knee is judged on (makes 4 visible).** The panel text should name
   the threshold ("prefill queueing ≤ 0.5 s at 90 %") and note that the protocol's
   μ_SLO uses client-side TTFT/TPOT. A "too-high" on queue time is not a "too-high" on
   μ_SLO unless `slo.queue` was derived from the protocol's TTFT budget.
5. **A second, SLO-free estimate: the saturated throughput (helps 4 and 5).** When a
   prefill pod has `vllm:num_requests_waiting > 0` for a whole window, its `comp` rate is
   its capacity. The median of per-pod `comp` over saturated windows is an upper bound on
   the knee that does not depend on any threshold. Show it next to the knee. If the knee
   reads far below it, the SLO threshold, not the hardware, sets the knee. If
   `prefill.knee` is above it, the parameter is impossible on this plant.
6. **Require the miss to persist (guards 6).** Make the knee the first missing bin with
   no holding bin above it (or with most of the bins above it missing), so one bad
   episode at low load cannot set it. This is cheap, but it did not trigger in testing,
   so it comes last.

## Next step

Proposals 1 and 3 share a change: an optional per-pod calibration load query in
`tuning.capacity`. Decide whether templates spell it out (`tuning.capacity.query`,
explicit and testable) or the advisor derives it from the trigger's `sum(...)` (no
template change, but query rewriting). Proposal 2 is a self-contained change to
`calibrate.py` and its tests and can land first.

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

## The knee in llm-d-autoscaling-research

The research repo (`llm-d-extensions/llm-d-autoscaling-research` at `09153d3`) defines the
knee as μ_SLO, the largest stationary rate one replica sustains for a length mix M:

```
μ_SLO(M) = sup { λ : P90 TTFT(λ, M) ≤ T_ttft  and  P90 ITL(λ, M) ≤ T_itl }
```

(`findings/derived/system/model/demand-supply-model.md` §2.5). Each P90 is per metric, from
vLLM's histograms, rather than a joint per-request test. That section notes the two
differ: joint per-request attainment at μ_SLO is 0.96 to 1.00. The protocol's A is the
joint form, measured at the client.

For P/D (`findings/derived/system/pd/pd-knee-blis.md`), the pool's knee is the smaller of
the two roles' discounted capacities:

```
λ* ≈ min( P · μ_P(I_uncached) · ρ_P ,  D · μ_D(I, O) · ρ_D )
```

- **μ_P** is the prefill pod's drain rate: prompt tokens/s with a deep queue (≥ 5
  waiting), so the SLO plays no part. On a GPU it is 38,428 to 38,875 tokens/s for
  gpt-oss-120b TP1 on H100 (§10, measurement A).
- **ρ_P** is the share of μ_P the TTFT SLO lets the pool use. It depends on
  T_SLO / TTFT₀, the SLO over the unloaded TTFT: about 0.15 to 0.20 at a ratio of 1.4,
  0.64 to 0.93 at 3, and at least 0.95 at 6 or more. More prefill pods raise it by 10 to
  20 points, through pooling (§3). The closed form is
  `ρ_P* = 1 − f₉₀·s_P / (T_ttft − t_x − W_D − t_D)`
  (`findings/derived/system/pd/pd-autoscaling.md` §3.2).
- **The knee is a cliff.** Attainment falls from at least 0.99 to under 0.4 within 2 % of
  the knee (§1), and `num_requests_waiting` stays near 0 until the SLO is already broken
  (`findings/derived/vllm/c1-gpu-calibration.md` §2).

Three consequences for the advisor:

1. **`prefill.knee` is μ_P·ρ_P, not a plant constant.** It moves with the prompt length
   (through TTFT₀) and with the number of prefill pods. A fleet of several pods should
   hold more per pod than the one-pod knee run, by the pooling term. A "may be
   conservative" verdict on a multi-pod range can be right.
2. **The SLO axis should be TTFT, or a queue budget derived from it.** The prefill
   sojourn is queue wait plus service. Queue time ≤ `slo.queue` matches TTFT ≤ T_ttft
   only when `slo.queue` ≈ T_ttft − TTFT₀ (less the KV transfer and decode step in P/D).
   A fixed 0.5 s fits one prompt length. The templates skip a TTFT threshold because
   "it grows with the prompt", but that growth is exactly what sets ρ_P.
3. **μ_P is observable on its own, and ρ_P follows.** The research measures μ_P where
   prefill has a deep queue (≥ 5 waiting). The advisor can read it from any range that
   saturated a pod, and report the observed knee as ρ_P = knee / μ_P next to the
   research's table for the same T_SLO / TTFT₀.

## Where the two disagree

Measured by replaying synthetic data through `calibrate.assess` with a true knee of
50,000 tokens/s per pod:

| # | Cause | Effect | Size |
|---|---|---|---|
| 1 | **Imbalance across pods.** The load is the fleet's mean per Ready replica, and attainment is pooled over every pod. The hottest pod misses first, which drags the pooled attainment down while the mean load is still below the knee. Pooling pushes the other way: with a shared queue, several pods hold more per pod than one (research §3: ρ_P +10 to 20 points) | The knee reads low under imbalance and high under pooling. Neither matches the one-pod knee run | 2 pods, 55/45 split: 46,667 ("tight"). 60/40: 40,833 ("tight"). 50/50: 52,500 ("agrees"). The synthetic replay has no pooling term |
| 2 | **Bin quantization.** The knee is the first missing bin's lowest point, so it lands up to one bin width (top/12) away from the crossing. The protocol interpolates | ± one bin width | 52,500 for a true 50,000 (+5 %) on a 0 to 70,000 range |
| 3 | **Window mismatch.** `comp` is a 5m rate and attainment a 2m one. When load steps up, attainment drops before `comp` catches up, so misses are charged to a lower load | Reads slightly low. Small for 300 s stages, but it can flip a verdict at the boundary | protocol knee run: 49,500 ("tight"). With `comp` at 2m: 50,000 ("agrees") |
| 4 | **A different SLO.** Queue time ≤ 0.5 s at the vLLM prefill pod is only part of the TTFT the knee is defined on (research §2.5; the protocol's A adds TPOT and the client side) | The two knees agree only when `slo.queue` ≈ T_ttft − TTFT₀, which depends on the prompt length | not measured. In the research's BLIS sweep (E7), 8k prompts have a TTFT₀ of 0.35 s and 16k prompts 0.68 s, so the same 0.5 s queue budget stands for TTFT SLOs of about 0.85 s and 1.2 s, and ρ_P differs between the two |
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
4. **Judge the knee on TTFT, as the research defines it (fixes 4).** Give the prefill
   capacity a TTFT SLO (`slo.ttft`, P90 of `vllm:time_to_first_token_seconds`) and use it
   as the calibration's SLO. If a template keeps the queue axis, the panel should name the
   threshold ("prefill queueing ≤ 0.5 s at 90 %") and say it stands for TTFT ≤ 0.5 s +
   TTFT₀. The advisor can estimate TTFT₀ from the range's own TTFT p50 at its lowest-load
   bins. In P/D, the prefill pods' TTFT leaves out the KV transfer and the decode step
   (the template already says so), so `slo.ttft` should be the prefill's share of the
   end-to-end budget.
5. **Split the knee into μ_P and ρ_P (helps 1, 4 and 5).** Estimate μ_P as the median
   per-pod `comp` over the windows where that pod had at least 5 requests waiting, the
   research's definition. It needs no SLO threshold. Report ρ_P = knee / μ_P next to the
   research's ρ_P for the range's T_SLO / TTFT₀ and prefill pod count. That tells the
   reader whether a low knee comes from the hardware (μ_P low) or from a tight SLO
   (ρ_P low), and so whether to lower `prefill.knee` or rethink the SLO. A `prefill.knee`
   above μ_P is impossible on this plant. Expect few saturated windows on a well-scaled
   range: the knee is a cliff, so `waiting` stays near 0 until the SLO is already broken.
6. **Require the miss to persist (guards 6).** Make the knee the first missing bin with
   no holding bin above it (or with most of the bins above it missing), so one bad
   episode at low load cannot set it. This is cheap, but it did not trigger in testing,
   so it comes last.

## Next step

The research's definition changes the order. Proposal 4 decides what "the knee" means in
the panel, so it comes before tuning how it is found. It needs one decision: judge
`prefill.knee` on the prefill pods' TTFT (`slo.ttft`, matching research §2.5), or keep
queue time with a budget derived from TTFT. The research also leaves open whether μ_SLO
uses per-metric P90s (its §2.5) or the protocol's joint A, and the panel should follow
whichever is chosen.

Proposals 1 and 3 share a change: an optional per-pod calibration load query in
`tuning.capacity`. Decide whether templates spell it out (`tuning.capacity.query`,
explicit and testable) or the advisor derives it from the trigger's `sum(...)` (no
template change, but query rewriting). Proposal 2 is a self-contained change to
`calibrate.py` and its tests and can land first.

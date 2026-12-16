# Observing prefill.knee

`prefill.knee` is the most prompt tokens per second one prefill pod can **compute**: tokens
its own GPU prefills, not tokens it finds in its prefix cache or receives from another
pod. It is a property of the pod (model, GPU, parallelism, engine settings). It does not
depend on the SLO, the prompt length or the number of prefill pods. It is calibrated with
a separate tool (a knee run, step 3 or 5 of the evaluation protocol). The scaling advisor
does not compute it. It observes how many tokens each prefill pod computes and reports the
highest rate seen, over a much longer period than the dashboard's range.

## What the advisor does now, and why it is wrong for this parameter

The `uncached-concurrency` template ties `prefill.knee` to an SLO:

```yaml
tuning:
  capacity:
    parameter: prefill.knee     # 53,628 computed prompt tokens/s per pod
    load: comp                  # sum(rate(vllm:prompt_tokens_by_source_total{source="local_compute"}[5m]))
    scale: ${prefill.target}    # 0.7
    slo: queue-prefill          # vllm:request_queue_time_seconds <= 0.5 s
```

`calibrate.assess` pairs `comp / Ready replicas` with queue-time attainment at each 15 s
step of the dashboard's range. It puts the points into 12 load bins and calls the lowest
bin whose median attainment misses 90 % "the knee this data shows". That answers a
different question, where queueing starts to miss, and it inherits that question's
biases. Replayed on synthetic data with a true value of 50,000 tokens/s per pod:

- Pooled attainment under uneven load read 46,667 at a 55/45 split and 40,833 at 60/40.
- Bin rounding read 52,500 with even load.
- The 5m rate against a 2m attainment window read 49,500.

None of this measures how much a pod can compute. Dividing the fleet's total by Ready
replicas also hides the one pod that was pushed hardest.

## What it should do

Report, for each prefill pod and for the role, the **highest computed prompt tokens/s**
over a long lookback, and compare it with `prefill.knee`.

Per pod, at the end of the range:

```promql
max_over_time(
  sum by (pod) (
    max by (pod, engine) (
      rate(vllm:prompt_tokens_by_source_total{<prefill.selector>,source="local_compute"}[1m])
    )
  )[<lookback>:1m]
)
```

- `sum by (pod)` adds the data-parallel ranks (`engine`, trap T16). The inner
  `max by (pod, engine)` keeps a second scrape of the same pod from counting it twice
  (trap T14), which discovery only warns about when no role label tells the scrapes apart.
- The rate window is short (1m) so that a saturated minute shows as one. It is still long
  enough to average over many prompts: at about 50,000 tokens/s, a minute holds hundreds
  of 8k prompts.
- The lookback is days, not the dashboard's minutes to hours. The pods reach their
  ceiling only when they were saturated, which a short range rarely shows. The default
  should be Prometheus's retention or a fixed 7 days, overridable on the command line. The
  subquery costs one point per minute per pod (10,080 for 7 days), which Prometheus
  handles as one instant query.
- The role's figure is the max over its pods, with the pod and time it came from. The time
  needs a range query at a coarse step, or a second instant query with `timestamp()`.

The verdict compares the observed max with `prefill.knee`:

| Observed max | Says |
|---|---|
| above `prefill.knee` | A pod computed more than the parameter claims: `prefill.knee` is too low. Try the observed max |
| near it (within a few percent) | The pods reached the calibrated ceiling: the value holds |
| below it | Not proven. The pods were never pushed to their ceiling in the lookback, or the value is too high. The advisor cannot tell which from the max alone |

The "below" case is the common one on a well-scaled fleet, which sizes each pod to
`prefill.target × prefill.knee` and rarely saturates it. Showing the per-pod
`prefill.target × prefill.knee` line alongside tells the reader whether the pods ever
went past the load they are sized to.

## What stays

The SLO-based calibration in `calibrate.py` stays for parameters that are an operating
point rather than a ceiling, such as `decode.concurrency`. Its per-pod and binning
problems still apply there and are tracked separately.

## Open questions

1. The lookback default: Prometheus's retention, or a fixed 7 days?
2. Whether the "below" verdict should check saturation: report the max over the minutes
   where the pod had requests waiting (`vllm:num_requests_waiting > 0`) separately. A
   saturated minute's rate is the ceiling, so a saturated max below `prefill.knee` would
   say the value is too high, not just unproven.
3. How the template says a capacity is a ceiling to observe rather than an SLO to judge.
   One option: `tuning.capacity.observe: max` with a per-pod query, in place of `slo`.

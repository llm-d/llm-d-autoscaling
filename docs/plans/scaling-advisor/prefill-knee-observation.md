# Observing prefill.knee

`prefill.knee` is the computed prompt token rate per prefill pod or group calibrated
under a TTFT objective. Only local computation counts. Cached and transferred tokens
are excluded. A knee run measures sustainable throughput under controlled conditions.
The advisor compares the configured knee with observed peaks.

## Why the earlier queue-time approach was insufficient

The original proposal used this configuration.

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

## Peak observation

Report, for each prefill pod and for the role, the **highest computed prompt tokens/s**
over a long lookback, and compare it with `prefill.knee`.

Per pod, at the end of the range:

```promql
(
  sum by (pod) (
    max by (pod, engine) (
      rate(vllm:prompt_tokens_by_source_total{<prefill.selector>,source="local_compute"}[1m])
    )
  )
)[<lookback>:1m]
```

- `sum by (pod)` adds the data-parallel ranks (`engine`, trap T16). The inner
  `max by (pod, engine)` keeps a second scrape of the same pod from counting it twice
  (trap T14), which discovery only warns about when no role label tells the scrapes apart.
- The rate window is short (1m) so that a saturated minute shows as one. It is still long
  enough to average over many prompts: at about 50,000 tokens/s, a minute holds hundreds
  of 8k prompts.
- Keep one sample per minute per pod (1,440 for 24 hours). For equal peaks prefer
  the latest timestamp, then the first name in ascending order.
- At a peak above tolerance, check the prefill role's queue-time histogram over the
  two minutes ending at that sample. The limit is `slo.queue` (0.5 s by default).
  Compare the share meeting that limit with `slos.attainment`. This aggregate
  cannot establish the sustainable rate of the individual pod or group.
  TTFT remains distribution-only.
- With Flow Control on, the EPP holds requests while a stage is saturated, so engine
  queues stay short exactly when prefill cannot keep up. Require the Flow Control
  queue-time histogram (`llm_d_epp_flow_control_request_queue_duration_seconds`) to meet
  the same limit and target over the same two minutes.
  - No series there means Flow Control was off: skip the check. A failed read, or series
    with no request in the window, is unknown.
  - The EPP records a request it rejects with almost no wait. Count it as a miss, or heavy
    shedding would pass the gate.
  - The histogram does not say which stage a request waited for, so a wait for decode
    also blocks a raise.

| Observed max | Verdict |
|---|---|
| More than 5% above the knee, queue-time target met | Low. Validate the peak as a candidate with a knee run |
| More than 5% above, queue-time target missed or unknown | Unproven. No raise |
| Within 5% | Agrees. The observed peak is near the configured knee |
| More than 5% below | Unproven. The peak alone cannot establish the knee |

The "below" case is the common one on a well-scaled fleet, which sizes each pod to
`prefill.target × prefill.knee` and rarely saturates it. Showing the per-pod
`prefill.target × prefill.knee` line alongside tells the reader whether the pods ever
went past the load they are sized to.

## What stays

The SLO-based calibration in `calibrate.py` stays for parameters that are an operating
point, such as `decode.concurrency`. Its per-pod and binning
problems still apply there and are tracked separately.

## Decisions

1. The lookback is 24 hours by default, the template parameter `prefill.peakLookback`,
   overridable with `--set` or the dashboard's settings.
2. The template supplies `tuning.capacity.peak` and `lookback` in place of `load` and
   `slo`. The advisor runs `(<peak>)[<lookback>:1m]` once at the end of the range.
   The separate advice to lower an operating point skips peak comparisons.

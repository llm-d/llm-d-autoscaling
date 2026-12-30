# Closed-loop sessions: failure rate against TTFT

Part of [step 3](../../3-blis-evaluation.md). This is not run 5. Run 5 still
starts sessions on a Poisson rate. This load holds a fixed number of sessions;
each waits for the reply, pauses 15 s, and sends the next request. Context
does not accumulate: BLIS will not mix a concurrency client with `multi_turn`.

The numbers below are the simulator's, for the plant it prices. They are not
the H100 table in [llm-d-autoscaling#1606](https://github.com/llm-d/llm-d-autoscaling/issues/1606).

## Plant

| | |
|---|---|
| Lab pin `25f2dfb` | `github.com/vishakha-ramani/blis-signal-lab` is not available (`git ls-remote` returns repository not found, over HTTPS and SSH). The protocol pin is not moved: upstream inference-sim does not run that commit's KEDA loop |
| Concurrency client | present on inference-sim `ba28645b4782be5186ab192bff5fdea159001294` (`ClientSpec.Concurrency`, `think_time_us`). That commit has no `scaling_modifiers` and its autoscaler snapshot leaves TTFT at 0, so it cannot execute the SLO formula |
| Model | `deepseek-v2-lite` (catalog entry; Hugging Face `deepseek-ai/DeepSeek-V2-Lite`). No vendored one-H100 scenario ships in that tree, so the plant file is [deepseek-v2-lite-h100.yaml](deepseek-v2-lite-h100.yaml): one colocated pool, TP 1, H100 |
| Cold start in the ScaledObject policy | 120 s. The pin runs below hold the replica count fixed, so they do not pay it |
| Load | `gen_load.py closed-loop`: ISL 256, OSL 128, think 15 s. Timeout, `N_low` and `N_high` are filled from the pin-1 probe before the scored runs |

`pending` in the SLO formula is `pending_pods` in [slo-error/terms.json](slo-error/terms.json).
[3-blis-evaluation.md](../../3-blis-evaluation.md) §3.4 lists `ready_pods` and
not a pending count, so that term is approximated until the lab's recorder
confirms the series. The cluster query is still replicas minus ready. Scale-up
uses `ready + 1`, which does not ask for a second extra pod while the first
is not Ready. The pending term is what stops a scale-down during that wait.

The saturation arm translates `llm_d_epp_request_running` as
`inflight_requests` (exact, per §3.4). Its pool-saturation trigger is not
copied: this plant leaves flow control off.

## Decision rule

Written before the scored runs. The probe may set the timeout and the two
session counts. It may move the 1 s / 0.5 s pair only if one pod at `N_low`
is already over 1 s, and only so the target sits between that p50 and the
one-pod `N_high` p50. The timeout is about twice the slow probe's e2e p99.
It is not tightened after a scored run.

- Both high-N pins: timeout fraction under 2 percent, and the small pin's
  TTFT p50 is several times the large pin's. Replica-seconds are the cost of
  closing that gap. Timeout fraction counts completed requests whose e2e
  passed the timeout, and requests the client timed out. A request still in
  flight at the horizon is unfinished, not a failure: a closed-loop client
  is still inside a request when the horizon arrives.
- Saturation window, high N: what the 300 s running-requests guide does. Pods
  staying near the small pin while TTFT stays high and timeouts stay rare is
  the interesting result. If it scales and TTFT recovers, that is the result.
  The threshold is not retuned to force the guide to look blind.
- SLO, low N: Ready pods stay at 1.
- SLO, high N: TTFT p50 comes down toward the target, and the pool ends
  larger than the saturation arm.

## Runs

The pin-1 probe and the scored runs were not executed.

`github.com/vishakha-ramani/blis-signal-lab` at `25f2dfb` cannot be cloned.
Upstream inference-sim `ba28645` has the concurrency client and was checked
out to run the probe. The first `go build` stopped with `no space left on
device` while writing package archives. After that cache was removed, a
second build (`go build -p 1`) was started with about 14 GB free. It was
stopped while compiling `github.com/google/cel-go/ext`, before a binary
existed, because free space had fallen to about 3.6 GB. The checkout and
both build caches were removed. No TTFT, timeout fraction, or replica-seconds
are reported, because none were measured. Upstream inference-sim also does
not run the KEDA formula in `slo-error.yaml`: its autoscaler snapshot leaves
TTFT at 0, so a finished binary would still not score the scaler.

The decision rule above still stands for the run that machine can host.

# KV and concurrency signals in a single serving pool

[#1595](https://github.com/llm-d/llm-d-autoscaling/issues/1595) asks whether
concurrency can improve scaling in a single colocated pool. The three staging
specifications use one vLLM Deployment behind one EPP and Envoy. Each arm uses
the same routing plugins, DP1 topology, 1–4 replica bounds, and HPA behavior.
Flow control is disabled. Select one specification per isolated namespace.

## Step 1 signal analysis

<!-- markdownlint-disable MD013 -->

| Arm | Pool signal | Starting target | Predicted failure mode |
| --- | --- | ---: | --- |
| KV only | Sum of per-pod KV occupancy fractions | 0.15 | Shared prefixes reuse physical blocks and can leave occupancy low while sequence slots are full. |
| Engine running only | Sum of per-pod vLLM running requests | 24 | Running caps at the sequence limit. Early KV or token pressure can hold running below target while the queue grows. |
| Router in-flight only | Sum of EPP dispatch-to-terminal requests over tracked endpoints | 24 | Includes engine waiting and grows with residence time. During overload, backlog can push the recommendation to the cap while new pods load. |

<!-- markdownlint-enable MD013 -->

Each trigger returns an extensive scalar for `AverageValue`, so the nominal
recommendation is `ceil(total / target)` before HPA tolerance, behavior and
replica bounds. KV and running select the serving Deployment's pods in the
benchmark namespace and deduplicate scrapes by pod. The in-flight arm scopes
scrapes to the router ServiceMonitor job and serving pods. It keeps separate
fairness and priority series, clips negative residues, and joins to the router's
tracked endpoint set to handle endpoint removal on older releases. See
[metric traps T3b, T14 and T15](../../traps.md).

<!-- markdownlint-disable MD013 -->

| Property | Assessment | Evidence |
| --- | --- | --- |
| P1 Proportionality | Expect failures near slot and KV limits for KV and running, and near queue growth for in-flight. | Source predicts these cases. Measure elasticity over the knee runs. |
| P2 Actuation | Expect different totals after adding replicas. Prefix placement can change KV occupancy, and new capacity can move work from waiting to running and shorten in-flight residence. | Source. Measure each settled stage before and after scale-out. |
| P3 Fixed busyness | Expect failure across mixes for each target. Shared prefixes change the KV price per request. Running and in-flight counts depend on output length and step capacity. | Source and substitute. Measure knee values on each deployment. |
| P4 Aggregation | Pass. All three signals sum across the pool and use a per-replica target with `AverageValue`. | Rendered config. |
| P5 Bounds | KV saturates by capacity and running by slots. In-flight can grow as offered work queues. The four-replica cap bounds actuation. | Config and source. Measure overshoot during startup. |
| P6 Zero replicas | Pass with floor 1. Both vLLM terms need a serving engine, and in-flight needs a dispatch. All can be absent while no engines are Ready. | Config and source. |
| P7 Visible errors | Empty queries error because `ignoreNullValues: false`. There is no fallback. If only some expected series disappear, KEDA can still receive an undercount. | Config and query fixtures. Measure coverage and fail-open traffic. |
| P8 Lag and noise | Nominal signal delay is up to 5 s scrape plus 15 s HPA sync, before pod startup. Measure variation against the HPA tolerance and record real scrape and actuation timestamps. | Config and measurement pending. |
| P9 Meaning | KV reads normalized block occupancy, running reads engine scheduler requests, and router in-flight includes dispatched engine waiting. | Source and query fixtures. Verify counters on the deployed versions. |
| P10 Pool selection | Pass the rendered selector and synthetic isolation checks. Check one serving pod series per expected exporter and the router job through scaling. | Config, fixtures and live measurement pending. |
| P11 EPP configuration | The in-flight arm needs the declared producer and the built-in per-endpoint queue series. Flow control stays disabled, with one EPP for all arms. | Rendered config. Confirm effective plugin set at startup. |

<!-- markdownlint-enable MD013 -->

The controller holds a one-replica floor, uses immediate scale-up
recommendations and has a 300 s scale-down window. The thresholds are
substitute-study inputs. Its 64-slot Qwen3-14B plant differs from the Qwen3-8B CPU
overlay (1,024 slots) and GPU overlay (128 slots). Measure the target plant's
knee and calibrate each trigger before evaluating it. Each signal is rejected as
a portable driver across mixes. The three arms remain useful for a staging
comparison under the [evaluation protocol](../../README.md).

## Public BLIS substitute results

The study used Qwen3-14B on simulated H100s, TP2, DP1, 64 sequence slots, prefix
caching and one pool. The controller sampled every 15 s, used a 7.5 s actuation
delay and credited Loading replicas. All adaptive arms started with one Ready
replica and shared a four-replica cap. Targets were selected on separate
calibration seeds under mean cost ceilings. All paired evaluation arms used the
same open-loop arrival realization per seed. The 1,957-trial evidence packet
contains 1,584 held-out runs, 216 calibration runs, 93 knees and 64 sensitivity
runs. Review recomputed the trial ledger and matched eight clean-checkout
replays. [Frozen inputs](single-pool-signals/frozen.json)

At 120 s startup, eight held-out seeds per arm and workload give the following
joint attainment and mean Ready+Loading replica-seconds. Attainment requires
TTFT ≤ 2 s and mean TPOT ≤ 50 ms for every offered request. Timeouts, drops and
unfinished requests miss the objective. Mean replica-seconds cover the 900 s
simulation horizon.

<!-- markdownlint-disable MD013 -->

| Open-loop case | KV | Engine running | Router in-flight | Fixed 2 | Fixed 4 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shared prefix | 19.58% / 900 | 72.21% / 2,421 | 72.21% / 2,402 | 99.21% / 1,800 | 99.21% / 3,600 |
| Cold memory-heavy | 56.91% / 2,618 | 8.86% / 1,976 | 37.41% / 2,404 | 56.47% / 1,800 | 96.95% / 3,600 |
| Sustained overload | 21.06% / 2,863 | 22.26% / 3,009 | 34.57% / 3,092 | 13.25% / 1,800 | 100.00% / 3,600 |

<!-- markdownlint-enable MD013 -->

The shared-prefix fixed-one control reached 64 running slots near 9% KV
occupancy. KV detected pressure earlier on the cold-memory workload. The
overload produced 697 KV, 670 running and 668 in-flight deadline failures per
15,240 offers. The paired 95% bootstrap interval for running minus KV was
−0.354 to −0.046 percentage points. Running used 3,009.375 replica-s against
KV's 2,863.125. The symmetric difference under the study's
`abs(A-B)/max(A,B)` rule was **4.860%**. Spending relative to KV increased
**5.108%**. Running at target 48 tied the KV failure count with 2,737.500
replica-s. The higher-tier finding is sensitive to calibration and to how the
5% cost band is defined. [Latency, throughput, scale-out timing and cost](single-pool-signals/results.csv)

The substitute models running as scheduled batch items and in-flight over Ready
engines. Its gauge timing, HPA-like controller, scale-down condition, workload
generator, router fork, and GPU timing model differ from the Kubernetes plant.
Replica-seconds exclude drain tails and measure simulated Ready plus Loading
occupancy. Official Step 3, live Step 2, and GPU Step 5 are pending. The official
[`blis-signal-lab` pin](../../3-blis-evaluation.md) `25f2dfb` returned HTTP 404
through the GitHub API on 2026-12-06.

## Sequence-capacity sensitivity

The [32, 64 and 128-slot comparison](single-pool-capacity.md) reuses the retained
trials and adds missing shared-prefix, cold-memory and overload cells. It
separates scheduler capacity from scaling targets, uses independent calibration
and paired held-out seeds, and reports latency, failures, cost and uncertainty.

## Reproduce representative substitute trials

Build public [inference-sim](https://github.com/inference-sim/inference-sim)
with Go 1.27.3 in a separate checkout and apply the frozen study patch. The
replay uses seed 149 and checks the complete request and controller series
against the original ledger's digests. The subset checks the three adaptive
arms across the three workloads above.

```bash
fixtures="$PWD/benchmark/protocol/verdicts/optimized-baseline/single-pool-signals"
git -C "$simulator_checkout" checkout --detach e7597a8c9510f876653d7d87bd8baf195c37c5c7
git -C "$simulator_checkout" apply --unidiff-zero "$fixtures/colocated-blis.patch"
(
  cd "$simulator_checkout" &&
  GOENV=off GOWORK=off GOTOOLCHAIN=go1.27.3 CGO_ENABLED=1 go build -o colocated-blis .
)
for workload in shared memory overload; do
  for arm in kv running inflight; do
    GOMAXPROCS=2 python3 "$fixtures/replay.py" \
      "$simulator_checkout/colocated-blis" "$output" "$workload/$arm" || exit 1
  done
done
```

## Render and run the staging benchmark

Use the sibling [llm-d-benchmark](https://github.com/llm-d/llm-d-benchmark/tree/b3ce174fbae5a4d19a67d050733c9c3a1823c920)
checkout and activate its CLI. Use the same backend, workload and startup
measurement for all three arms. The following command previews deployment
without applying a plan.

```bash
spec=benchmark/config/specification/staging/optimized-baseline
backend=benchmark/config/cluster-configs/k8s/model-sim-qwen3-8b-npd.yaml
for arm in kv-only engine-running-only router-inflight-only; do
  llmdbenchmark standup --base-dir "$PWD" --spec "$spec/$arm.yaml.j2" \
    --cluster-config "$backend" --workspace "$workspace" -p "bench-$arm" \
    --monitoring --dry-run
done
```

After [Step 2 prerequisites](../../2-simulator-verification.md), use the same
standup command without `--dry-run` on the CPU backend to check signal coverage
and live scaling. For GPU evaluation choose `ocp/vllm-npd.yaml` and use the
[run-set generator](../../run-set.md#5-commands-shared-by-steps-3-and-5) to measure
knees and build the common overload trace. Run every arm with the same frozen
trace, using `--dataset` with the generated CSV as specified in the run set.
The two supplemental profiles
([shared prefix](../../../config/workloads/single-pool-signals/shared-prefix.yaml),
[cold memory](../../../config/workloads/single-pool-signals/cold-memory.yaml))
exercise the two occupancy limits. Set their rates from measured knees on the
deployed plant and freeze those profiles before comparing policies. Size the
load generators so their total active request limit exceeds peak offered rate
times the client timeout.

```bash
llmdbenchmark run --base-dir "$PWD" --spec "$spec/$arm.yaml.j2" \
  --cluster-config "$backend" --workspace "$workspace" -p "bench-$arm" \
  -l inference-perf --workload-file-path "$profile"
```

Record offered request fates, per-stage joint attainment, trigger samples and
replica counts for each arm. Evaluate targets using separate calibration traces.
For the fixed fleet comparison, start the same arm in a fresh namespace, pause
its ScaledObject with `autoscaling.keda.sh/paused-replicas=<count>`, and wait
for that count to be Ready before replay. Use counts 2 and 4. Reuse the same
backend and profile and report spending with both denominators above. Use the
same namespace and workspace for teardown.

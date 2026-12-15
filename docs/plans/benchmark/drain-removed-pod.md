# Plan: follow up on draining a removed pod (#1671)

## What #1671 changed

llm-d/llm-d-autoscaling#1671 (merged 2026-12-14 as `386018b6`, fixes #1602)
drains in-flight requests when a pod is removed:

```
t=0s   Terminating, pod leaves the InferencePool; preStop sleep 15
t=15s  SIGTERM; vLLM --shutdown-timeout=45 finishes in-flight requests
t=60s  vLLM aborts what is still running
t=75s  SIGKILL (terminationGracePeriodSeconds 75)
```

The preStop sleep and the grace period are set per role in the scenario
(`terminationGracePeriodSeconds`, `extraContainerConfig.lifecycle`). The
`--shutdown-timeout` flag is set on the cluster config's `customCommand`.

Coverage on `upstream/main` after the merge:

| File | Drain |
|---|---|
| `scenarios/guides/pd-disaggregation.yaml` | both roles |
| `scenarios/staging/pd-disaggregation/*.yaml` (5) | both roles |
| `scenarios/staging/lws-pd-disaggregation.yaml` | both roles |
| `scenarios/staging/optimized-baseline/{baseline,npd-fcoff}.yaml` | decode (the only role) |
| `scenarios/staging/coord-disaggregation/*.yaml` | from the guide: its `graceful-shutdown` component sets preStop and grace on prefill and decode, and both roles' args pass `--shutdown-timeout=45`. The scenario patches only replicas and `scaling`, so nothing is overridden |
| `cluster-configs/ocp/{vllm,vllm-rdma}.yaml`, `ocp/model-sim-qwen3-32b.yaml` | `--shutdown-timeout=45`, both roles |
| `cluster-configs/ocp/vllm-npd.yaml`, `k8s/model-sim-qwen3-8b-npd.yaml` | `--shutdown-timeout=45`, decode |
| `cluster-configs/k8s/inference-sim.yaml` | none (the image handles its own argv) |

The modelservice routing proxy needs no change. The chart injects it as a
native sidecar (`restartPolicy: Always` init container), so Kubernetes stops it
only after vLLM exits, and it keeps proxying through the drain.

Every scenario that removes pods now has the drain. The work left is to check
that 45 s is long enough, to make the evaluation protocol measure the drain,
and to re-measure the verdicts that recorded cut streams.

## Status (2026-12-15)

| Step | Status |
|---|---|
| 1 | done: `386018b6` cherry-picked onto this branch |
| 2 | done: dry-runs of `guides/pd-disaggregation` (`ocp/vllm`), `npd-fcoff` (`ocp/vllm-npd`), `lws-pd-disaggregation` (`ocp/vllm-rdma`) and `uncached-concurrency` (`ocp/model-sim-qwen3-32b`) render the drain on every role, the preStop on the `vllm` container only |
| 3 | done: one value fits every overlay, because the run set uses the same mixes and SLO everywhere: `--shutdown-timeout=210` (2 s + 4,096 × 50 ms, rounded up), grace 240 s. coord-disaggregation patches the guide's 45 s (checked with a `kustomize build` of the guide) |
| 4 | done: `benchmark/README.md`, step 1 §1.4, the `static-signal-analysis` skill. `traps.md` holds metric traps only, so the check is not there. The `autoscaling:scaling-signals` skill lives in another repository and is not changed |
| 5 | not done (out of scope for this task) |
| 6 | done: `vllm-model-sim` drains (step 7.1). `llm-d-inference-sim` drains for a fixed 30 s with no flag, recorded in step 2 §2.1 |
| 7 | 7.1 done: PF9 rerun on the simulator, 0 failed requests at 3 decode scale-ins (amended in `uncached-concurrency-step2.md`). 7.2 waits for step 5. 7.3 not run (GPU re-runs deferred); the three step 5 summaries note that they were measured without a drain |

## Steps

### 1. Start from upstream/main

This branch (`cc/task/0625`) predates `386018b6`. The implementing task must
start from a base that contains it. #1655 also edits
`staging/pd-disaggregation/uncached-concurrency.yaml` and may conflict.

### 2. Confirm the render (#1671's open test plan)

Dry-run `guides/pd-disaggregation.yaml` with `cluster-configs/ocp/vllm.yaml`
(`/run-benchmark ... --dry-run`). Check that both roles render
`terminationGracePeriodSeconds: 75`, `preStop: ["/bin/sleep", "15"]` on the
vLLM container (not the routing proxy), and `--shutdown-timeout=45`. Repeat for
`optimized-baseline/npd-fcoff.yaml` with `ocp/vllm-npd.yaml`, and for
`lws-pd-disaggregation.yaml`, whose LWS worker template goes through a
different template path.

### 3. Size the drain against each workload's longest request

45 s is too short for some of the run set's requests. The coordinator-kv
step 5 verdict ran with exactly this drain and still lost 4 streams, each cut
37 to 55 s after a decode pod was removed. The blend's longest requests take
about 80 s at 4,096 output tokens
(`verdicts/coord-disaggregation/coordinator-kv-step5.md`).

For each scenario, take the longest request its run-set workloads send:
`T_max = TTFT_SLO + max OSL × ITL_SLO`. Then set:

- `--shutdown-timeout ≥ T_max` in the cluster config;
- `terminationGracePeriodSeconds = 15 + shutdown-timeout + 15` in the scenario
  (the rule in llm-d's `graceful-shutdown` component).

Decision needed: one value for every scenario (llm-d's
`docs/operations/lifecycle/graceful-shutdown.md` example is 90 s with a 120 s
grace), or a value per cluster config. Per cluster config is the better fit,
because `--shutdown-timeout` already lives there and `T_max` depends on the
model and the plant. Either way, a removed pod keeps its GPU up to the grace
period. That is cheap next to the scale-down periods here (one pod per 120 to
600 s).

### 4. Write the convention down

- `benchmark/README.md`, where it describes adding a staging variant: a role
  that KEDA can scale down needs the preStop, the grace period and the flag,
  sized as in step 3. Copy them from `baseline.yaml`.
- Step 1 (`protocol/1-static-signal-analysis.md`, the `static-signal-analysis`
  and `autoscaling:scaling-signals` skills): flag a scaled role with no
  preStop, no `--shutdown-timeout`, or a drain shorter than the workload's
  `T_max` as a predicted failure, like PF9 in
  `verdicts/pd-disaggregation/uncached-concurrency.md`. Add it to
  `protocol/traps.md`.

### 5. Make the protocol measure the drain

- **Cost.** `gpu-evaluation/scripts/arm.sh` counts Ready pods only when they
  are not terminating. That is right for supply, but the replica-seconds and
  GPU-seconds in reports then miss up to 75 s per removal. Count terminating
  pods as cost, either as a separate series in the load-vs-supply figure or as
  the termination term in `autoscaling:autoscaling-efficiency`.
- **Runs 8 to 10** (`protocol/run-set.md`). The fail criterion stays
  "requests fail at a scale-down". The report should also list the cut streams
  against `T_max`, so a cut longer than the drain reads as a sizing problem
  (step 3), not a missing drain.
- **Step 3 (BLIS).** `3-blis-evaluation.md` says a draining pod finishes all
  its work, with no deadline, so `requests_errored_at_end` is 0 by
  construction. Give the lab's drain a deadline equal to `--shutdown-timeout`
  so step 3 predicts the cuts that remain.

### 6. Check the simulators

- `model-sim-*` configs run `vllm serve` and got the flag. Run
  `/scenario-sanity-check` on one P/D staging scenario with
  `k8s/model-sim-qwen3-8b-npd.yaml`, with requests in flight during the
  scale-down. Expect no client 503s (step 2 of uncached-concurrency saw 25 at
  5 scale-ins without the drain).
- `k8s/inference-sim.yaml` (llm-d-inference-sim) gets the preStop and the grace
  period from the scenario but has no drain flag. Check whether its fasthttp
  server finishes open streams on SIGTERM. If it does not, record it as a
  simulator limit in `2-simulator-verification.md`.

### 7. Re-measure the verdicts that recorded cut streams

These were measured without the drain:

| Verdict | Recorded |
|---|---|
| `pd-disaggregation/uncached-concurrency-step2.md` | PF9 shown: 25 client 503s at 5 decode scale-ins |
| `pd-disaggregation/uncached-concurrency-step5.md` | PF9: 299 to 1,322 streams cut per run (runs 2, 3, 8, 9, 10) |
| `optimized-baseline/npd-fcoff-step5.md` | 80 streams cut at 11 scale-downs (runs 4a, 4b, 8, 9, 10) |

Order, cheapest first:

1. Step 2 for uncached-concurrency on the simulator (PF9 only). Amend the
   verdict's PF9 row.
2. Step 3 for the same scenario, once the lab's drain has a deadline (step 5).
3. Step 5 runs 8, 9 and 10 on GPUs for uncached-concurrency and npd-fcoff, after
   step 3 has sized the drain. Amend each verdict (its `## Amendments` section)
   with the cut-stream counts before and after.

Decision needed: whether the GPU re-runs (about 6 runs, several hours of plant
time each) are worth it now or should wait for the next scheduled step 5 of
these scenarios.

## Out of scope

- `legacy/` (frozen).
- The llm-d guides themselves: coord-disaggregation already drains, and the
  other guides are deployed through the modelservice scenarios above.

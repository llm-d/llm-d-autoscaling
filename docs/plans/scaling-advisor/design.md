# Scaling advisor: design

Task 0601. The tool is in [`tools/scaling-advisor/`](../../../tools/scaling-advisor/README.md).

## Goal

The advisor watches one llm-d stack: a gateway, one EPP and one InferencePool. It says
how many replicas each role needs to meet the SLOs a scaling configuration encodes. Each
recommendation explains in plain English, without math, why the role keeps its size,
grows or shrinks.

## Decisions

These were settled with the task owner.

| Question | Decision |
|---|---|
| Which configuration comes first | `uncached-concurrency`, the KEDA ScaledObject pair in `benchmark/config/scenarios/staging/pd-disaggregation/`. `legacy/config` holds WVA's saturation ConfigMap and has no uncached variant |
| Input format | A new template file, not the scenario itself. It is a KEDA ScaledObject-like YAML with `${name}` placeholders, and the scenario's hard-coded names and constants become parameters |
| Where values come from | Discovery fills the stack's names. Template defaults hold capacity constants, SLOs, replica bounds and behavior. `--set` overrides either |
| Replica bounds | They are parameters. A need above the maximum reads "needs X but is capped at Y" |
| Behavior | Report both what the signals ask for and what KEDA and the HPA would set, with the rule that holds the change back |
| Access | kubectl and cv's Prometheus discovery and service-proxy access (llm-d-autoscaling-research `tools/cv`) |
| Language and place | Python standard library, in `tools/scaling-advisor/`, like cv and the repo's other scripts |
| Output | Plain text |

## Design

```
template ──┐
--set ─────┼─► instantiate ─► scalers ─┐
discovery ─┘                           ├─► replay (KEDA, then HPA) ─► decision ─► explanation
Prometheus history (range queries) ────┘
```

- **Stateless replay.** Each recommendation re-reads the history it needs, up to the longest
  window, period or cooldown, at the HPA sync step (15 s). It does not depend on how long
  the tool has run, and the first recommendation is as good as later ones. The Deployment's
  replica history (`kube_deployment_spec_replicas`) supplies the scale events that the rate
  policies count.
- **Explanations come from the formula's structure.** The arguments of the outer `max()`
  are evaluated one by one, carried through any outer scaling (`max(a, b) / k`). The largest
  names what sized the role, and the template's `terms` give each argument a phrase.
  Without `scalingModifiers`, each trigger is a term. The engine records which rule set the
  final count: bounds, tolerance, a stabilization window, a rate policy, a missing signal or
  the fallback. The explanation names that rule in replicas and durations only.
- **Discovery uses Prometheus to confirm labels.** The EPP's `job` and the vLLM role label
  are read from the series that exist. This keeps the selectors on one stack's pool
  (P10 in the [evaluation protocol](../../../benchmark/protocol/)).

## KEDA and HPA features

The table in the [README](../../../tools/scaling-advisor/README.md#what-it-replays) lists what
the tool replays. The benchmark scenarios use prometheus triggers, `AverageValue`,
`activationThreshold`, `ignoreNullValues`, `scalingModifiers` with `max` and `?:`,
`fallback` with `currentReplicasIfHigher` and `currentReplicas`, `pollingInterval`, and
behavior with `Pods`, `Percent` and `selectPolicy: Max`. All of these are replayed.
`cooldownPeriod` and activation to zero are implemented, but no scenario uses them yet.

## Next steps

1. Run it against a live `uncached-concurrency` stack (the step 5 plant) and compare its
   recommendations with the replicas KEDA set during a run.
2. Add templates for this repo's other scenarios: `pd-disaggregation/baseline` (several
   triggers, no `scalingModifiers`), `coord-disaggregation`, and
   `optimized-baseline/npd-fcoff` (one product-law trigger). The llm-d guides' in-flight,
   queue, saturation and token-aware configurations are templates already.
3. Evaluate the step 1 fixes for decode as `--set` overrides. These are `decode.concurrency=274`,
   `decode.completions=4.52`, and capping the ITL guard. The ITL cap needs a template change.
4. Consider a `--json` output if scripts need it. It was left out by decision.

# Benchmark Specs

This directory is an **autoscaling test bed** built on top of
[llm-d-benchmark](https://github.com/llm-d/llm-d-benchmark). It holds
`llm-d-benchmark` specifications and scenarios for exercising this repository's
autoscaler, organized by guide and scaling strategy, and runnable across several
inference backends.

## Relationship to `llm-d-benchmark`

Upstream `llm-d-benchmark/config/` is the source of **curated, recommended**
general benchmark configs and of the shared machinery (Jinja templates and the
base `defaults.yaml`). This directory:

- **Reuses upstream by reference.** Each specification points `template_dir` and
  `values_file` at a sibling `../llm-d-benchmark` clone — nothing is vendored, so
  there is no drift.
- **Extends it with autoscaling.** Scenarios layer recommended KEDA scaling
  strategies on top of the upstream deployment topologies.
- **Stages work in progress.** Unlike upstream (recommended only), this repo
  keeps both recommended configs (`guides/`) **and** experimental ones
  (`staging/`).

## Directory layout

```
benchmark/
└── config/
    ├── specification/        # thin .j2 entrypoints — point llmdbenchmark at these
    │   ├── guides/           #   recommended
    │   └── staging/          #   WIP / test bed
    ├── scenarios/            # BACKEND-AGNOSTIC deployment + scaling strategy
    │   ├── guides/           #   recommended (one file per guide)
    │   └── staging/          #   WIP + KEDA experiments (one dir per guide)
    │       ├── pd-disaggregation/
    │       │   ├── baseline.yaml         # control = recommended strategy
    │       │   ├── queue-aggressive.yaml # variant (<strategy>.yaml)
    │       │   ├── kv-early.yaml          # variant
    │       │   └── token-aware.yaml       # variant
    │       ├── optimized-baseline/        # single Deployment, no P/D
    │       │   ├── baseline.yaml         # control = static fleet
    │       │   └── npd-fcoff.yaml        # variant: EPP work-rate law
    │       └── precise-prefix-cache-routing/ # tokenizer pool, simulated servers
    │           ├── baseline.yaml         # control = the guide's two render pods
    │           └── render-cpu.yaml       # variant: cores used + renders in progress
    ├── workloads/            # repo-local harness profiles (--workload-file-path)
    │   ├── npd-fcoff/        #   research GPU benchmark port + README
    │   └── render-pool/      #   staircase of long prompts for the tokenizer pool
    └── cluster-configs/      # swappable backend overlays (--cluster-config), grouped by platform
        ├── k8s/
        │   ├── inference-sim.yaml          #   llm-d-inference-sim
        │   └── model-sim-qwen3-8b-npd.yaml #   real vLLM (CPU) + sim plugin, no P/D, kind
        └── ocp/
            ├── vllm.yaml                #   real vLLM, GPU
            ├── vllm-npd.yaml            #   real vLLM, GPU, no P/D
            └── model-sim-qwen3-32b.yaml # real vLLM (CPU) + latency-simulation plugin (per-model)
```

- **Scenarios are backend-agnostic.** A scenario describes the deployment
  topology and the scaling strategy (KEDA min/max, behavior, metric triggers),
  but not the inference backend.
- **Backend is a swappable overlay** applied with `--cluster-config`. Because the
  harness deep-merges dicts but **replaces lists wholesale**, each overlay carries
  the *complete* backend-specific lists (image, resources, init containers, env,
  volumes, vLLM command). Overlays never set `keda` (the scaling strategy stays
  with the scenario, whose `scaleTargetRef.kind` is topology-specific).

### Backend matrix

| Backend (`--cluster-config`)                | Runtime                              | GPU | Metrics source        | Priority |
|----------------------------------------------|--------------------------------------|-----|-----------------------|----------|
| `cluster-configs/ocp/vllm.yaml`               | real vLLM                             | yes | native `vllm:` metrics | high     |
| `cluster-configs/ocp/model-sim-qwen3-32b.yaml`| real vLLM (CPU) + simulation plugin  | no  | native `vllm:` metrics | high     |
| `cluster-configs/k8s/inference-sim.yaml`      | llm-d-inference-sim (fake server)   | no  | native `vllm:` metrics | low      |

`vllm` and `model-sim-*` are the priority pair (the `model-sim` overlay is
per-model, e.g. `model-sim-qwen3-32b.yaml`). All three expose native `vllm:`
metrics, so the scenario's scaling strategy applies unchanged across backends.

> Note: `--cluster-config` is a single-use flag that upstream documents for
> user-local cluster constants (storageClassName/serviceAccount/runAsUser). Here
> it doubles as the backend selector. If you also need per-cluster constants,
> fold them into the chosen backend overlay or pass them with repeatable `--set`.

## KEDA experiments (naming convention)

To try alternative KEDA scaling strategies for a guide, add scenarios under a
per-guide directory in `staging/`. The topology stays fixed; only the `keda:`
block varies between siblings, so results isolate the scaling strategy.
Before running a variant, assess its triggers with the
[evaluation protocol](protocol/README.md).

```
scenarios/staging/<guide>/<strategy>.yaml
specification/staging/<guide>/<strategy>.yaml.j2   # thin mirror, points at the scenario
```

Rules:

- **`baseline.yaml`** is the control — a verbatim copy of the recommended
  strategy in `scenarios/guides/<guide>.yaml`. Every variant is compared against
  it.
- **Each variant is `<strategy>.yaml`**, a short kebab-case name describing what
  the strategy does — e.g. `queue-aggressive.yaml`, `kv-early.yaml`. The file's
  header comment records the exact delta from `baseline.yaml`.
- **Change only the `keda:` block** in a variant; keep everything else identical
  to `baseline.yaml`. The one admissible exception is a trigger whose *metric
  does not exist* under baseline — then add the minimum needed to publish it and
  say so in the header. `token-aware.yaml` does this: its prefill trigger reads
  `llm_d_epp_inflight_tokens`, so it adds the EPP `inflight-load-producer`
  plugin (a producer, referenced from no scheduling profile, so routing is
  unchanged).
- **Promote a winner** by copying its `keda:` block back into
  `scenarios/guides/<guide>.yaml`; retire the losing variants.
- A guide with no recommended strategy in this repo yet (e.g.
  `optimized-baseline`) uses a **static fleet** as `baseline.yaml`, still
  differing from its variants only in `keda:`.
- Workloads that upstream profiles cannot express go under
  `workloads/<experiment>/` and are passed with `--workload-file-path`
  (and `--dataset` for replayed traces).

Run an experiment exactly like a guide, pointing `--spec` at its `.j2`:

```bash
llmdbenchmark standup \
  --spec benchmark/config/specification/staging/pd-disaggregation/queue-aggressive.yaml.j2 \
  --cluster-config benchmark/config/cluster-configs/ocp/model-sim-qwen3-32b.yaml \
  --workspace benchmark/results \
  -p <namespace>
```

## Prerequisites

### Install the `llm-d-benchmark` CLI

Clone `llm-d-benchmark` as a sibling of this repo and install the CLI:

```bash
git clone https://github.com/llm-d/llm-d-benchmark.git ../llm-d-benchmark
cd ../llm-d-benchmark && ./install.sh
```

Then activate the virtual environment so `llmdbenchmark` is on your PATH:

```bash
source ../llm-d-benchmark/.venv/bin/activate
```

If you cloned `llm-d-benchmark` somewhere other than the default sibling
location, activate its venv accordingly and pass `--base-dir` so the specs can
resolve the sibling paths.

**Git worktrees:** the specs read `<repo-root>/../llm-d-benchmark`, and a
worktree has no sibling clone. Symlink your clone next to the worktree root:

```bash
ln -s /path/to/llm-d-benchmark "$(git rev-parse --show-toplevel)/../llm-d-benchmark"
```

### Prepare a Kubernetes cluster (local Kind, CPU backends)

1. Create the cluster:

   ```bash
   make create-kind-cluster
   ```

2. Install Prometheus (required for autoscaler metrics):

   ```bash
   helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
   helm upgrade --install prometheus prometheus-community/kube-prometheus-stack \
     --namespace monitoring --create-namespace \
     --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false \
     --set-json 'prometheus.prometheusSpec.serviceMonitorSelector={}' \
     --set prometheus.prometheusSpec.podMonitorSelectorNilUsesHelmValues=false \
     --set-json 'prometheus.prometheusSpec.podMonitorSelector={}'
   ```

   This exposes Prometheus at
   `http://prometheus-operated.monitoring.svc.cluster.local:9090`, which the
   scenarios are pre-configured to use. If you install into a different namespace
   or release name, update `keda.prometheus.baseUrl` in the scenario file.

3. Install KEDA 2.20 or later (required for autoscaler triggers):

   ```bash
   helm repo add kedacore https://kedacore.github.io/charts
   helm install keda kedacore/keda -n keda --create-namespace
   ```

## Running a benchmark

Pick a specification (`guides/` or `staging/`) and a backend overlay. Run
`llmdbenchmark` from the repo root after activating the venv:

```bash
# Standup — vLLM-CPU-sim backend (no GPU)
llmdbenchmark standup \
  --spec benchmark/config/specification/guides/pd-disaggregation.yaml.j2 \
  --cluster-config benchmark/config/cluster-configs/ocp/model-sim-qwen3-32b.yaml \
  --workspace benchmark/results \
  -p <namespace>

# Run
llmdbenchmark run \
  --spec benchmark/config/specification/guides/pd-disaggregation.yaml.j2 \
  --cluster-config benchmark/config/cluster-configs/ocp/model-sim-qwen3-32b.yaml \
  --workspace benchmark/results \
  -p <namespace> -l inference-perf -w guide_pd-disaggregation_1.yaml

# Teardown
llmdbenchmark teardown \
  --spec benchmark/config/specification/guides/pd-disaggregation.yaml.j2 \
  --cluster-config benchmark/config/cluster-configs/ocp/model-sim-qwen3-32b.yaml \
  --workspace benchmark/results \
  -p <namespace>
```

Swap the `--cluster-config` value to target a different backend (e.g.
`.../cluster-configs/k8s/inference-sim.yaml` or, on a GPU cluster,
`.../cluster-configs/ocp/vllm.yaml`). Use `--dry-run` / `-n` to preview what would be
applied without touching the cluster.

`--workspace benchmark/results` keeps every session under a single repo-local
directory (`benchmark/results/<user>-<timestamp>/`) instead of scattering
them across the filesystem in temp dirs. Pass the same value to every command
in a lifecycle (standup/smoketest/run/teardown).

### Verifying composition without a cluster

`--dry-run` renders the merged config and manifests locally, so you can confirm a
spec + backend overlay compose as intended before touching a cluster:

```bash
llmdbenchmark standup \
  --spec benchmark/config/specification/guides/pd-disaggregation.yaml.j2 \
  --cluster-config benchmark/config/cluster-configs/ocp/model-sim-qwen3-32b.yaml \
  --workspace benchmark/results \
  -p bench --dry-run
```

Inspect the rendered `plan/pd-disaggregation/config.yaml` under the session directory
and check the backend-specific values match the chosen overlay — image,
`accelerator.count`, resources, `initContainers`, the vLLM command, and any
`extraObjects`. Because the harness deep-merges dicts but replaces lists wholesale,
each overlay's lists should appear in full and the scenario's `keda` block should
be unchanged.

### Per-band benchmark runs (flow control)

When a scenario enables EPP flow control, `llmdbenchmark run --per-band-traffic`
launches one inference-perf instance per priority band instead of one instance
with a single hand-written class profile. The harness discovers the bands from
the stack's EPP plugins config and the targetable class names from the
InferenceObjective CRs in the namespace, then runs the instances concurrently —
one pod and one result set per class, each sending the
`x-llm-d-inference-objective` header that selects its band:

```bash
llmdbenchmark run \
  --spec <spec> --workspace benchmark/results -p <namespace> \
  -l inference-perf --workload-file-path <base profile> \
  --per-band-traffic
```

This is the natural shape for evaluating how a KEDA scaling strategy reacts to
mixed-priority load (e.g. queue-based vs rate-based triggers under a
supply-side degradation): every class contributes load at the same time, and
per-class signals — `llm_d_epp_flow_control_queue_size` by priority, TTFT
attainment by class — separate cleanly in the report. Use
`--per-band-overrides <yaml>` to split the offered rate across classes. See the
[llm-d-benchmark run docs](https://github.com/llm-d/llm-d-benchmark/blob/main/docs/run.md#per-band-traffic-flow-control)
for the discovery semantics and warnings.

## Status

| Spec | Maturity | Verified |
|------|----------|----------|
| `guides/pd-disaggregation` | recommended | dry-run render across all three backends |
| `staging/pd-disaggregation/baseline` | experiment (control) | dry-run render |
| `staging/pd-disaggregation/queue-aggressive` | experiment | not yet run |
| `staging/pd-disaggregation/kv-early` | experiment | not yet run |
| `staging/lws-pd-disaggregation` | WIP / test bed | dry-run render only |
| `staging/optimized-baseline/npd-fcoff` | experiment | live on kind (`k8s/model-sim-qwen3-8b-npd`): standup → staircase / mix-shift / overload runs; dry-run on `ocp/vllm-npd` |
| `staging/optimized-baseline/baseline` | experiment (control) | dry-run on kind; live knee run on `ocp/vllm-npd` (pokprod001, 1× H100) |
| `staging/precise-prefix-cache-routing/baseline` | experiment (control) | dry-run render |
| `staging/precise-prefix-cache-routing/render-cpu` | experiment | dry-run render |

Dry-run composition is confirmed for the three P/D backend overlays. A live
end-to-end run on a cluster has been exercised only for
`staging/optimized-baseline/npd-fcoff` on kind; see
[`config/workloads/npd-fcoff/README.md`](config/workloads/npd-fcoff/README.md).

## Observability

`benchmark/hack/benchmark_report.py serve` runs an interactive dashboard,
organized spec-first: a landing page listing every spec under
`benchmark/config/specification/`, drilling into each spec's historical and
in-progress sessions (with per-session stage/log status and per-experiment
latency/goodput charts) plus a form to standup/run/teardown that spec with a
chosen cluster-config + harness/workload, without leaving the browser. See
[`docs/interactive-dashboard.md`](docs/interactive-dashboard.md).

Each session can also get a standalone HTML summary (`report.html`) with
links to Grafana panels for that session's benchmark-run time window --
vLLM engine metrics, llm-d EPP (router) metrics, and the replica counts the
scaling strategy is judged on -- including a permanent snapshot that survives
Prometheus data retention. See [`docs/benchmark-report.md`](docs/benchmark-report.md).

# GPU evaluation: coord-disaggregation/coordinator-kv

Step 5 of the [evaluation protocol](../../README.md)
([`5-gpu-evaluation.md`](../../5-gpu-evaluation.md)), produced with the
`gpu-evaluation` skill. The plan, reviewed before the run, is #1645. The step 1
verdict is [`coordinator-kv.md`](coordinator-kv.md), step 2
[`coordinator-kv-step2.md`](coordinator-kv-step2.md), step 3 (blis)
[`coordinator-kv-step3.md`](coordinator-kv-step3.md).

Status: **done** (2026-12-01): the knees (1a to 1f) and runs 2 to 6 and 8 to
10; run 7 not run. The thresholds are re-derived from the knees. The plant is
torn down. See [Conclusions](#conclusions).

| | |
|---|---|
| Namespace | `step5-coordinator-kv-20261130` (protocol naming) |
| Cluster | OpenShift, H100 80GB HBM3 nodes, Multus RDMA network (RoCE) |
| Scenario | `benchmark/config/scenarios/staging/coord-disaggregation/coordinator-kv.yaml` at `a6f6d695`, through `benchmark/config/specification/staging/coord-disaggregation/coordinator-kv.yaml.j2` |
| Run-only settings | `kustomize.overlayPath` = [`coordinator-kv-step5/plant-overlay/`](coordinator-kv-step5/plant-overlay/) (RDMA for the KV transfer, and a shared model cache); `kustomize.extraHelmSets` `router.epp.image.digest` (the EPP pin below); `keda.prometheus` = the OpenShift Thanos querier (9091, `bearer-secret`, `unsafeSsl: true`, `secretName: prometheus-auth`) |
| Guide | llm-d/llm-d#3111 at `5433661c` (PD-only overlays, not merged), deployed from a local checkout with `--llmd-repo-path` (the harness log prints `ref 'main'`; the checkout is the source) |
| llm-d-benchmark | `main` `b3ce174` with llm-d/llm-d-benchmark#2205, #2206 and #2207 merged locally (`2ee4d2c`), `standup -t kustomize` |
| Prerequisites applied by hand | the namespace; `guides/recipes/gateway/istio` (Gateway `llm-d-inference-gateway`); the RWX PVC `model-pvc` from `guides/recipes/modelserver/components/model-cache/model-cache-pvc.yaml` (200Gi, default StorageClass); the prefill PodMonitor from `guides/recipes/modelserver/components/monitoring-pd`; a ClusterRoleBinding of the cluster's `allow-thanos-querier-api-access` ClusterRole to the `keda-prometheus-auth` ServiceAccount (llm-d-benchmark creates the ServiceAccount but no Thanos access, so every KEDA query returned 403 and both ScaledObjects held in fallback); removed at teardown: `-t kustomize` skips the namespace step, and the guide makes the Gateway a prerequisite. `--full-infra` was not used: it would also create a model PVC and a 40 min download job the guide does not use, and its dry-run lists a cluster-wide LWS install (standup skips that when the LWS CRDs already match the expected version, which a dry-run cannot see; not checked here) |
| Model | `Qwen/Qwen3-VL-32B-Instruct`, bf16, TP2 per role, `--block-size 128`, `--max-model-len 32000`, `--kv-transfer-config {"kv_connector":"NixlConnector","kv_role":"kv_both"}`, `--no-disable-hybrid-kv-cache-manager`, `--shutdown-timeout 45`; GPU KV cache 301,312 tokens per pod, both roles (vLLM's log) |
| GPU | NVIDIA H100 80GB HBM3, 2 per replica, both roles |
| Replica | one pod of the DisaggregatedSet's prefill or decode role (`DisaggregatedSetRoleScaler` `pd-disagg-coord-prefill` / `-decode`, 1 to 4 each) |
| vLLM | `docker.io/vllm/vllm-openai@sha256:a4a4c0437bf7240089da5f08aa370c4aee17ae5290f7a3b468825ee26c4c3a6b` (`v0.31.0`) |
| EPP | `ghcr.io/llm-d/llm-d-router-endpoint-picker@sha256:301057164a0d564f5b6436a2c2cb0fd9c05d18c47222948167cdf8e7de740d71` (`main` of 2026-11-30, pinned: the chart's default is a floating `:main` with `imagePullPolicy: Always`); chart `llm-d-router-gateway` `v0` (`sha256:1e2023ba4c2703571f86e51f326ff040ae19123ea6b095e75d02857a3128de7d`); requests 4 CPU / 8Gi, limit 16Gi |
| Coordinator | `ghcr.io/llm-d/llm-d-router-coordinator@sha256:090c928ecb4a7b7e577a50f2bf4e6f69c3ddc4ebdb236c6da6ebefb78cfcacfb` (`v1.0.0`), `coordinator/pd-only` |
| Gateway | Istio, `docker.io/istio/proxyv2@sha256:3397bd419ff2eb3d34c6e5500230961742b29dc715b5f1449f0e06620110e8b3`; proxy 2 CPU / 4Gi requested, 8 CPU / 16Gi limits |
| KEDA | OpenShift Custom Metrics Autoscaler 2.19.0: CSV `v2.19.0-1` (marked replaced since 2026-07-13) with `v2.19.0-2` stuck installing; KEDA pods not restarted for 10 days. Every run's gate checks KEDA restarts |
| LWS | `lws:v1.0.0` (cluster's) |
| Prometheus | OpenShift Thanos Querier, bearer auth; the `prometheus-auth` Secret's token is minted for 24 h by llm-d-benchmark and must be re-minted before it expires |
| SLO | TTFT ≤ 2 s, TPOT ≤ 0.05 s; X = 0.95 (as step 3) |
| Mix set M | 8192:256, 2048:2048, 256:4096; blend B draws each request's mix from M with equal weight |
| Profiles | as `gen_load.py` writes them, except `report.request_lifecycle.summary: false` and `per_request_fields.computed_metrics: false` (inference-perf re-tokenizes every streamed chunk once per report); TTFT and TPOT are derived from each record's token times (`lvs_adapters.inference_perf_latency`) |
| Cold start | with the model cache: 367 to 370 s (prefill, 1 to 4). Without it (standup 2): 811 s (decode) and 871 s (prefill) from pod creation to `Ready` at standup: about 555 s of model loading with no local copy of the weights (downloaded from Hugging Face; the guide has no model cache), 22 s reading the weights, 150 to 172 s engine init (compile 56 to 64 s) |

## Gates before load (2026-11-30, about 19:25 UTC)

| Gate | Result | Evidence |
|---|---|---|
| Model servers, EPP, Coordinator, Gateway Ready | pass | all `Running`, 0 restarts |
| RDMA attached | pass | both pods: mlx5 devices under `/sys/class/infiniband`, `uverbs` devices, 16 secondary interfaces `net1-0` to `net1-15`, `UCX_MAX_RMA_RAILS=1`, memlock unlimited |
| KV transfer on RDMA | **pass** | 11 sequential requests of 9,999 uncached prompt tokens through the Gateway: on the decode pod 22 NIXL transfers (2 per request, one per TP rank), 29.16 GB in 2.87 s, so **10.2 GB/s per transfer**, 0 failed (`vllm:nixl_bytes_transferred`, `vllm:nixl_xfer_time_seconds`, `vllm:nixl_num_failed_transfers`). Over TCP on the pod network about 0.3 GB/s is expected. 2.65 GB per request = 265 KB per token, as the model's shape predicts (64 layers × 8 KV heads × 128 × K and V × bf16 = 256 KiB). End to end 1.30 to 1.47 s per request with 16 output tokens. All 11 reached prefill (prefill `vllm:prompt_tokens_total` 109,989) |
| GPU clocks under load | pass | 4 concurrent streams of 9,999:256: decode 1,980 MHz at 91 %, prefill 1,545 and 1,650 MHz at 100 % (of 1,980); HW slowdown, HW thermal, power brake and SW thermal slowdown all `Not Active`, 47 to 51 °C |
| Prefill selector (P10) | pass | `llm_d_epp_prefix_prompt_tokens` series: one job, `coord-disaggregation-epp`; producers `decode-prefix-producer` and `approx-prefix-cache-producer`, each with `endpoint_role` `prefill` and `decode`; the trigger's query (pinned to `decode-prefix-producer`, `prefill`) read 2,909 uncached tokens/s after the load |
| Decode selector (P10) | **fail** | the scenario's regex `pd-disagg-coord-[0-9]+-[0-9a-f]{8}-decode-[0-9]+(-[0-9]+)?` matches 0 series. The decode pod is a Deployment pod, `pd-disagg-coord-0-cc2fcb67-decode-<pod-template-hash>-<suffix>`, not a LeaderWorkerSet group pod: the regex (#1637) was derived from LWS's group naming and was not checked on a cluster |
| ScaledObjects | not applied | standup's KEDA step failed: `keda.prometheus.secretName` defaults to `""` in llm-d-benchmark, which the bearer-secret path does not replace with its own default; rerun with `secretName: prometheus-auth` (render checked) |
| Prefill vLLM series | missing | the harness applies only the decode PodMonitor (`recipes/modelserver/components/monitoring`) for every guide; the prefill pod is not scraped. The triggers do not need it; the measured uncached share (#1645 item 8) does |

## Gates after the fixes (standup 3, 2026-11-30 20:01 to 20:40 UTC)

Standup 3 rolled prefill and decode once to revision `f36e9f9a` (the model cache): 393 s (prefill) and 606 s (decode) to `Ready`, filling the empty cache, so the cached cold start is measured at the first scale-up.

| Gate | Result | Evidence |
|---|---|---|
| Pods | pass | 1 prefill, 1 decode on `f36e9f9a`; EPP, Coordinator, Gateway, model servers and KEDA 0 restarts |
| KV transfer on RDMA | pass | 10 requests of 9,999 tokens: 20 transfers, **8.3 GB/s** per transfer (the first, after the rollout, includes the NIXL handshake: 3.06 s end to end, the rest 1.30 to 1.38 s), 0 failed |
| GPU clocks under load | pass | decode 1,980 MHz at 90 %; prefill 1,530 and 1,695 MHz at 100 % with only `sw_power_cap` active (power-limit capping); no HW, thermal or power-brake slowdown |
| Decode selector (P10) | pass | the amended regex matches exactly the decode pod (`count by (pod)`) |
| Prefill vLLM series | pass | both roles scraped; on prefill `local_compute` and `prompt_tokens` 1,568 and 1,570 tokens/s (5 m rate), a measured uncached share of 1.0 on random prompts |
| ScaledObjects | pass | after the Thanos binding: `FALLBACK=False`, every trigger `Happy` with 0 failures; the HPAs read 0 at idle against 7,782, 0.45 and 5 |
| Smoke load moves every trigger | pass | 60 s of 6 streams of 9,999:256 (`trigger_series.py`): `prefill-uncached-prompt-tokens` 8 of 9 points non-zero, `decode-kv-usage-2m` 7 of 9; `decode-waiting-alarm` present and 0 throughout, the alarm's baseline (decode did not queue), as in step 2 (S2) |
| Replica series | workaround | `trigger_series.py` queries a Deployment named after the `scaleTargetRef` (`pd-disagg-coord-decode`), which does not exist: the role's Deployments are named per revision. Each report's replica series is exported with `sum(kube_deployment_status_replicas_ready{deployment=~"pd-disagg-coord-[0-9]+-[0-9a-f]{8}-<role>"})` (and `kube_deployment_spec_replicas`), summed over revisions so a rollout counts both, and passed with `--replicas-json` |

## The plant's KV transfer

The transport gate passed on one prefill and one decode pod (8.3 to 10.2 GB/s
per transfer). Knee 1a then pinned prefill at 4, and the transfer collapsed.
Measured on the decode pod (`vllm:nixl_xfer_time_seconds`,
`vllm:nixl_bytes_transferred`) with sequential and concurrent 9,999-token
requests through the Gateway, 60 s per level (`xfer_sweep`):

| prefill pods | concurrency 1 | 2 | 4 | 8 |
|---|---|---|---|---|
| 4 (2 in the decode pod's rack, 2 in two other racks) | 2.07 s, 0.64 GB/s | 2.56 s, 0.52 GB/s | 4.53 s, 0.29 GB/s | 7.06 s, 0.19 GB/s |
| 1 (in the decode pod's rack) | 0.13 s, 10.4 GB/s | 0.12 s, 11.0 GB/s | 0.11 s, 11.6 GB/s | 0.12 s, 11.5 GB/s |

Average time and bandwidth per transfer; 0 failed transfers in every cell.
With 4 prefill pods at concurrency 1, the 2.07 s average fits two pods at
0.13 s and two at about 4 s (about 0.3 GB/s, the pod-network TCP rate). So
transfers within the decode pod's rack run on RDMA, and the others most likely
fall back to TCP. That last part is inferred, not measured per pod. During knee
1a, vLLM's own transfer log shows the average pull rising from 14 s to 72 s
(P90 up to 200 s), with no failed transfers and no expired requests; decode's
KV filled (0.99) with 0 to 6 requests running and 100 to 140 waiting, and
3,303 of 3,372 requests hit the 60 s client timeout.

A likely cause, from the pod: 90 RDMA adapters are visible, and only 16
(`mlx5_0` to `mlx5_5`, `mlx5_8` to `mlx5_17`) back the pod's `net1-*`
interfaces, each with a RoCE v2 IPv4 GID at index 7. The overlay leaves
`UCX_NET_DEVICES` unset, so UCX may use adapters that do not route between
racks. llm-d-benchmark's `preprocess` init container (used by the
`pd-disaggregation/ocp` overlay and by #1644) discovers the right adapters per
pod and exports `UCX_NET_DEVICES`; the plant overlay does not run it. The
same 16-adapter mapping was read on two nodes of one rack. Not yet tested: a
fix, and cross-rack pairs measured one at a time.

The transport gate tested one pod pair. A gate that holds for the evaluation
must test every pair the run will use, across racks.

**Fix (2026-12-01, owner's decision):** the plant overlay sets `UCX_NET_DEVICES`
to the 16 adapters (`65960b50`); the pods rolled to revision `8a593e95`. With
prefill pinned at 4, every pod's node shows the same 16-adapter mapping, and
the decode pod and 3 of the 4 prefill pods are in different racks. Re-gate,
same sweep:

| prefill pods | concurrency 1 | 2 | 4 | 8 |
|---|---|---|---|---|
| 4 (3 in other racks than decode), `UCX_NET_DEVICES` set | 0.16 s, 8.4 GB/s | 0.14 s, 9.3 GB/s | 0.17 s, 7.8 GB/s | 0.17 s, 7.8 GB/s |

0 failed transfers; aggregate 1.8, 3.8, 7.0 and 13.5 GB/s; end to end 1.33 to
1.51 s per 9,999-token request at every level. GPU clocks under load on all 10
GPUs: no slowdown reason active.

## Before the knees

Decided 2026-11-30 (owner): fix the decode selector (both scenarios and the step 1 verdict), add the prefill PodMonitor, rerun standup with `secretName`, and add a shared model cache to the plant overlay. The cold start without it was about 6 times what step 3 assumed (120 s) and what the #1644 plant measured with the model on a volume (121 to 186 s), and it would depend on download speed. The standup-2 cold start (811 s, 871 s) is kept above as the guide-as-shipped value; the plant's cold start is re-measured with the cache.

## Decisions

Taken by the owner before the run (#1645 and its review) and during it:

- Decode scale-up policy kept at 4 pods / 60 s (#1645).
- The plant overlay adds RDMA, a shared model cache and `UCX_NET_DEVICES`; the decode selector is amended (step 1 verdict).
- 2026-12-01 ~02:05 UTC, for the rest of the evaluation: thresholds are re-derived from the GPU knees by the scenario's rules (prefill 0.7 × one pod's computed tokens/s at μ_SLO; decode KV at 70 % of the knee load) and applied with `kubectl patch` before run 2, both values recorded; decode keeps the guide's `--shutdown-timeout 45`; where a decision is fair, the evaluation continues with the best option and records it here.
- `--no-prism` on every run (the persistent in-cluster dashboard is not part of the plant).
- From run 8 on, the local load-vs-supply adapter is the version proposed in llm-d/llm-d-autoscaling#1649 (also TPOT None with fewer than two distinct token times).
- TPOT spans each request's first to last token (not its record's `end_time`, which in `conversation_replay` falls up to ~13 s after the last token). Run 5 amended.
- Latency and A use the server's `usage.completion_tokens` as each request's output length: inference-perf's client-side `output_tokens` undercounts in about a third of streamed records (profiles run with `computed_metrics: false`). Applied with a local copy of the load-vs-supply adapter; run 1a amended.

## μ_SLO

| Pool | Mix | μ_SLO (req/s) | blis (step 3) | Source |
|---|---|---|---|---|
| decode | 2048:2048 | 1.169 | 1.000 | [run 1b](coordinator-kv-step5/knees/decode-2048x2048/report.md): A 1.000 at 1.10 req/s, 0.863 at 1.29 req/s |
| decode | 256:4096 | 1.034 (upper bound) | 0.678 | [run 1c](coordinator-kv-step5/knees/decode-256x4096/report.md): A 1.000 at 0.94 req/s, 0.949 at 1.04 req/s |
| prefill | 8192:256 | 0.966 | 1.341 | [run 1e](coordinator-kv-step5/knees/prefill-8192x256/report.md): A 0.988 at 0.84 req/s, 0.946 at 0.98 req/s; 7,927 uncached prompt tokens/s at μ_SLO |
| prefill | blend | 2.551 (lower bound) | 4.369 | [run 1f](coordinator-kv-step5/knees/prefill-blend/report.md): A 0.979 at 2.39 req/s, 0.866 at 3.01 req/s; part decode-bound |
| decode | blend | 1.260 | 1.165 | [run 1d](coordinator-kv-step5/knees/decode-blend/report.md): A 0.997 at 1.09 req/s, 0.893 at 1.46 req/s; C = 4 × 1.260 = **5.04 req/s** |
| decode | 8192:256 | 3.291 | 3.078 | [run 1a](coordinator-kv-step5/knees/decode-8192x256/report.md): A 0.995 at 3.20 req/s, 0.693 at 3.83 req/s |

## Thresholds from the GPU knees

Applied with `kubectl patch` at 05:38 UTC on 2026-12-01, before run 2, by the
scenario's rules (step 1 verdict). Every report from run 2 on reads the
patched values from its `scaledobject.json`; the rendered manifest in the plan
still holds the blis values.

| Trigger | blis (scenario) | GPU | Rule and evidence |
|---|---|---|---|
| prefill `prefill-uncached-prompt-tokens` | 7782 | **5549** | 0.7 × the trigger's reading at one prefill pod's μ_SLO (7,927 uncached tokens/s, run 1e) |
| decode `decode-kv-usage-2m` | 0.45 | **0.38** | KV usage at 70 % of each mix's knee load: 0.38 puts a pod at 70 % (8192:256), 72 % (2048:2048), 66 % (256:4096) and 74 % (blend) of its knee load (runs 1a to 1d); 0.45 would put it at 71 to 80 % |
| decode `decode-waiting-alarm` | 5 | 5 | an alarm, not capacity-derived |

Run timing (run-set.md §2), from the cold start with the model cache (370 s,
the slowest measured) and the ScaledObjects' behavior (prefill up 1 pod / 180
s; both down after 300 s, 1 pod / 300 s; polling 15 s): T = 690 s, phases
1,380 s, R = 385 s, Q = 720 s, G = 150 s, H = 1,045 s, D = 1,020 s. The loads
are `gen_load.py runs` with decode's knees (`--mu 8192:256=3.291,2048:2048=1.169,256:4096=1.034 --mu-blend 1.260`, C = 5.04 req/s; decode sets C).

## Runs

| # | Run | Status | Outcome | A | Errors | GPU-s (prefill + decode) | Report |
|---|---|---|---|---|---|---|---|
| 1a | knee decode 8192:256 | done (second attempt) | as expected; μ_SLO 3.291 req/s; decode KV 0.36 at 0.7 × μ_SLO, 0.60 at μ_SLO | 0.894 (whole run) | 0 | 12,000 (9,600 + 2,400) | [report](coordinator-kv-step5/knees/decode-8192x256/report.md) |
| 1b | knee decode 2048:2048 | done (second attempt) | as expected; μ_SLO 1.169 req/s; decode KV 0.36 at 0.7 × μ_SLO, 0.70 at μ_SLO | 0.664 (whole run) | 89 timeout (stage 4) | 12,000 (9,600 + 2,400) | [report](coordinator-kv-step5/knees/decode-2048x2048/report.md) |
| 1c | knee decode 256:4096 | done | as expected; μ_SLO 1.034 req/s (upper bound); decode KV 0.44 at 0.7 × μ_SLO, 0.91 at μ_SLO | 0.983 (whole run) | 0 | 12,000 (9,600 + 2,400) | [report](coordinator-kv-step5/knees/decode-256x4096/report.md) |
| 1d | knee decode blend | done | as expected; μ_SLO(B) 1.260 req/s, so C = 4 × 1.260 = 5.04 req/s (decode); decode KV 0.34 at 0.7 × μ_SLO, 0.65 at μ_SLO | 0.615 (whole run) | 0 | 12,000 (9,600 + 2,400) | [report](coordinator-kv-step5/knees/decode-blend/report.md) |
| 1e | knee prefill 8192:256 | done (second attempt) | as expected; μ_SLO 0.966 req/s (0.72 × blis); the prefill trigger reads 7,927 uncached tokens/s interpolated at μ_SLO (0.966 × 8,192 = 7,912); per stage 0.95 to 1.03 of the offered prompt tokens | 0.972 (whole run) | 1 HTTP 503 | 12,000 (2,400 + 9,600) | [report](coordinator-kv-step5/knees/prefill-8192x256/report.md) |
| 1f | knee prefill blend | done | μ_SLO 2.551 req/s, a lower bound: decode at 4 adds TPOT misses (p90 37 to 54 ms) | 0.906 (whole run) | 0 | 12,000 (2,400 + 9,600) | [report](coordinator-kv-step5/knees/prefill-blend/report.md) |
| 2 | SO-active staircase | done (second attempt) | problem shown (cold start): stage 2 A 0.935 while decode's second pod starts (Ready 416 s into the stage); stages 3 to 5 0.989 to 0.998; decode 1 pod above need in stage 3 | 0.988 | 1 HTTP 503 | 42,840 (16,080 + 26,760) | [report](coordinator-kv-step5/stair/report.md) |
| 3 | mix-shift | done | as expected: settled A 0.996, 1.000, 0.999 per phase; the openings cost A 0.647 (phase 1) and 0.446 (phase 2) while new pods start | 0.857 | 0 | 54,120 (21,960 + 32,160) | [report](coordinator-kv-step5/mixshift/report.md) |
| 4a | overload under the cap | done | problem shown: decode reaches 4 and prefill 2 437 s into the 0.8 × C step; one prefill pod at 1.4 × capacity meanwhile; 166 HTTP 502 (Coordinator's 60 s gateway timeout on queued prefills), 211 cut streams (the Coordinator's 300 s `write_timeout`); A 0.874 in the step's last 600 s | 0.640 | 166 HTTP 502, 211 ClientPayloadError | 39,600 (13,440 + 26,160) | [report](coordinator-kv-step5/overload-under/report.md) |
| 4b | overload over the cap | done | problem shown: the pools reach the cap without oscillating (A 0.041 in the 1.5 × C phase, as expected), but the overload surfaces as Coordinator timeouts: 2,197 HTTP 502 at 60 s (gateway client timeout) and 2,930 cut streams at 300 s (`write_timeout`) | 0.199 | 2,197 HTTP 502, 2,930 ClientPayloadError | 44,340 (19,050 + 25,290) | [report](coordinator-kv-step5/overload-over/report.md) |
| 5 | agentic | done (amended) | as expected: A 1.000 and 0.992 with both pools at 1. Observation: decode computed 74 % of the prompt tokens itself (conditional decode), work its triggers do not see (no harm at this load). Item 8: EPP-predicted uncached work within 1.7 to 2.8 % of vLLM's | 0.993 | 0 | 17,760 (8,880 + 8,880) | [report](coordinator-kv-step5/agentic/report.md) |
| 8 | bursty | done | problem shown: each 385 s spike at 0.7 × C is served by the pods already running (A 0.190, 0.744, 0.178 with decode at 2, 3, 2 when it starts); the pools react after it and shrink in the quiet phases (A 0.948 to 0.990); 189 HTTP 502, 403 cut streams (Coordinator timeouts) | 0.628 | 189 HTTP 502, 403 ClientPayloadError | 52,020 (18,090 + 33,930) | [report](coordinator-kv-step5/bursty/report.md) |
| 9 | short spikes | done | problem shown in spike 1 only: it is served at 1 decode and 1 prefill pod (A 0.150, 99 errors) and its backlog carries into gap 1 (A 0.723); from spike 2 on A ≥ 0.989 with decode held at 4 through every gap (300 s stabilization > 150 s gap), no spike chasing, one pod above need in the spikes (KV term 3.8 to 3.9) | 0.895 | 52 HTTP 502, 56 ClientPayloadError | 39,300 (14,130 + 25,170) | [report](coordinator-kv-step5/short-spikes/report.md) |
| 10 | scale-down | done | problem shown, mildly: after the hold's ramp (A 0.155 until decode 4 is Ready at 415 s, then 0.975), every step down holds A ≥ 0.998; decode stays at 4 for the whole 0.6 × C step (need 3; KV term 3.49), reaches the need 690 s and 450 s into the 0.3 and 0.1 × C steps; one long-output request cut 37 s after a decode scale-down (45 s shutdown timeout) | 0.822 | 397 HTTP 502, 823 ClientPayloadError (1 at a scale-down) | 47,040 (18,540 + 28,500) | [report](coordinator-kv-step5/scale-down/report.md) |
| 6 | static-replica baseline | done | cost reference: 66,240 GPU-s over the load window at 4 + 4 pods, A 0.995 to 1.000 per phase (the column to the right counts the whole session) | 0.998 | 0 | 90,720 (45,360 + 45,360) | [report](coordinator-kv-step5/baseline/report.md) |
| 7 | scale from zero | not run | `minReplicaCount` is 1 for both roles (run-set.md §2: only with `minReplicaCount: 0`) | | | | |

## Discarded attempts

| Attempt | Session | Reason | Rerun |
|---|---|---|---|
| standup 1 | `moabdi-20261130-140223-086` | failed before any deploy: the namespace did not exist (`-t kustomize` skips it); nothing created | standup 2 |
| standup 2 | `moabdi-20261130-140838-880` | deployed the plant; failed at the KEDA step (empty `secretName`) | standup 3 |
| standup 3 | `moabdi-20261130-145003-767` | succeeded; ScaledObjects in fallback until the Thanos ClusterRoleBinding (403) | (kept: the plant) |
| 2, SO-active staircase (first attempt) | `moabdi-20261201-004303-191` | infrastructure fault: the harness pod's node went NotReady at 06:32 UTC, 48 min into the load, and the pod was evicted at 06:37; no per-request records were written. The serving pods were on other nodes (0 restarts) | second attempt |
| 1e, knee prefill 8192:256, estimate 1.7 req/s (a closed-loop sweep) | `moabdi-20261130-231953-243` | the crossing is below the stages: A 0.889 at 1.02 req/s in stage 1 | estimate 0.85 req/s (run 1e) |
| 1b, knee decode 2048:2048, estimate 1.0 req/s (blis) | `moabdi-20261130-211709-286` | the crossing is above the stages: A 1.000 in every stage up to 1.18 req/s | estimate 1.4 req/s (run 1b) |
| 1a, knee decode 8192:256, estimate 3.078 req/s | `moabdi-20261130-170234-853` | plant fault: KV transfers to the decode pod slowed to 14 to 72 s on average (P90 up to 200 s) with prefill at 4 across racks; 3,303 of 3,372 requests timed out (60 s), A 0.0 in every stage | after the transfer fix |
| 10, scale-down (first launch) | `moabdi-20261201-123159-994` | operator error: the run's profile was not staged in the load directory, so the harness failed at `render_profiles` 26 s in, before any request | second launch |

## Run 3 against run 6

The same trace (`mixshift.csv`), autoscaled from 1 + 1 pods (run 3) and pinned
at run 3's peaks of 4 prefill + 4 decode (run 6). GPU-seconds here are
requested replica-seconds × 2 GPUs over the load window (0 to 4,140 s), both
pools; the Runs table's GPU-s column counts each whole session (launch to the
end of result collection), which is not comparable between an autoscaled and
a pinned run.

| Phase | Mix | A, run 3 | A, run 6 | GPU-s, run 3 (prefill + decode) | GPU-s, run 6 | Run 3 / run 6 |
|---|---|---|---|---|---|---|
| 1 | 8192:256 | 0.772 | 0.995 | 13,535 (9,335 + 4,200) | 22,080 | 0.61 |
| 2 | 2048:2048 | 0.797 | 1.000 | 16,128 (6,505 + 9,623) | 22,080 | 0.73 |
| 3 | 256:4096 | 0.999 | 0.999 | 13,272 (2,760 + 10,512) | 22,080 | 0.60 |
| all | | 0.857 | 0.998 | 42,935 (18,600 + 24,335) | 66,240 | 0.65 |

Run 3 used 35 % fewer GPU-seconds (35 % with the 311 s drain included:
46,045 against 71,216). It lost attainment only at the openings of phases 1
and 2, while new pods started; settled, each phase held 0.996 to 1.000.
n = 1 each.

## Conclusions

2026-12-01 21:15 UTC, final: covers the knees and runs 2 to 6 and 8 to 10;
run 7 not run (`minReplicaCount` is 1).

**Verdict.** On Qwen3-VL-32B with two H100s per pod and RDMA KV transfer, with
the thresholds re-derived from the GPU knees (prefill 5549, decode KV 0.38),
both ScaledObjects follow the load, settle at or one pod above the need, and
release capacity one pod at a time (4 streams cut at scale-downs over all runs). Against static capacity at the same trace's peaks
they use 35 % fewer GPU-seconds (A 0.857 against 0.998). They do not hold the
SLO while a pod starts: every loss below X before overload is a phase, step or
spike opening that the pods already running cannot serve.

- **The pools follow the load and settle at the right size.** The staircase
  ends each stage at A 0.989 to 1.000 (run 2), the mix-shift settles at 0.996 to
  1.000 in every phase (run 3), and both pools follow the mix (prefill 1 → 4 →
  1, decode 1 → 4).
- **Decode sits one pod above the need at 0.6 to 0.7 × C, by design.** The
  threshold puts a pod at 70 % of its knee load, so below 0.7 × C the KV term
  reads about q / (0.7 × μ_SLO(B)) at the offered rate q: averaged once each
  step has settled (after its first 300 s, or its last 300 s), 3.36 to 3.49
  against 3.39 at 0.6 × C, 1.67 to 1.75 against 1.74 at 0.3 × C, 0.50 to 0.52
  against 0.57 at 0.1 × C (run 10), and 3.8 to 3.9 against 4.0 at the peaks of
  run 9's spikes. That is `ceil(q / μ_SLO)` plus the 43 % spare the 70 % rule
  builds in: 2,548 (run 10) and 4,554 (run 9) decode replica-seconds above the
  need (also run 2 stage 3 and run 3 phase 3). Above 0.7 × C the term reads
  high, the KV convexity: 6.7 against 5.2 in run 10's hold at 0.9 × C.
- **The cold start sets the floor.** About 300 to 370 s from request to Ready
  (model cache). Openings cost A: run 2 stage 2 (0.935), run 3's phases 1 and 2,
  run 4a, run 8's spikes (0.190, 0.744, 0.178), run 9's first spike (0.150) and
  run 10's hold until decode was Ready (0.155 per bin). Standing headroom or a
  faster cold start would change these; a different trigger would not.
- **No spike chasing; scale-down is clean and gradual.** Short spikes (run 9)
  cause one scale-up, then decode holds through every gap (300 s
  stabilization). Load leaving the pool (run 10) is released one pod per 300 s,
  reaching each lower need 450 to 690 s after the step, with A ≥ 0.998.
- **Scale-downs cut 4 streams in all runs.** Each was a long request cut 37 to
  55 s after a decode pod was removed (run 4b: 1, run 8: 2, run 10: 1; found by
  matching each cut stream's end to the scale-downs, 2026-12-01): the plant's
  `--shutdown-timeout 45` is shorter than the blend's longest requests (about
  80 s at 4,096 tokens). Runs 2, 3, 4a and 9 had none at a scale-down.
  Since 2026-12-15 the scenarios patch the guide's drain to
  `--shutdown-timeout=210` and a 240 s grace; not rerun on GPUs.
- **Overload surfaces as Coordinator timeouts.** Past the pools' capacity, or
  while a step outruns the scale-up, queued requests fail at the Coordinator's
  60 s gateway client timeout (HTTP 502) and 300 s `write_timeout` (cut
  streams) instead of the client's 311 s timeout (runs 4a, 4b, 8, 9, 10). The
  pools reach the cap and hold it without oscillating (run 4b).
- **The prefill signal is accurate.** The EPP's uncached-token count reads
  0.95 to 1.03 of the offered prompt tokens per stage in run 1e once its 2 m
  window has filled (7,927 interpolated at prefill's μ_SLO against
  0.966 × 8,192 = 7,912), and its
  predicted uncached work matches vLLM's measured `local_compute` within 1.7 to
  2.8 % under multi-turn prefix reuse (run 5, #1645 item 8).
- **Observation for the configuration:** under the Coordinator's
  conditional-decode step, decode computed 74 % of the prompt tokens in the
  agentic run, work its triggers do not see. It cost nothing at that load
  (A 0.993); whether it does at a heavier agentic load is open.

**Against #1644** (uncached-concurrency, DeepSeek-V2-Lite, one H100 per pod):
the same saving against static capacity (36 % there, 35 % here) at a similar
attainment (0.881 and 0.857). The difference is in the failure modes: there,
prefill's 900 s scale-up window held every prefill scale-up for about 15 min
and decode scale-downs cut 299 to 1,322 streams per run; here prefill scales up
one pod per 180 s and scale-downs cut 4 streams over all runs, but decode
carries one extra pod at moderate load.

## Against step 1

| Step 1 item ([`coordinator-kv.md`](coordinator-kv.md)) | Shown on the GPU? |
|---|---|
| prefill P3: capacity constant 11,117 tokens/s (blis) | **no, lower**: 7,927 tokens/s at one pod's μ_SLO (0.966 req/s, 0.72 × blis); threshold re-derived to 5549 |
| prefill P8: lag below the cold start (blis 120 s) | the lag holds, but the GPU cold start is ~370 s (model cache) and dominates every prefill scale-up (runs 2, 3, 4a) |
| decode P1 / P2: KV convex, mild | not separable at moderate load: below 0.7 × C the KV term reads q / (0.7 × μ_SLO(B)) within a few % (run 10), so the pod above the need there is the 70 % rule's spare (runs 2, 3, 9, 10), not convexity |
| decode P3: KV at the knee mix-robust (blis 0.68 to 0.84) | yes, lower on GPU: 0.60 to 0.91 at μ_SLO, 0.34 to 0.44 at 0.7 × μ_SLO; threshold re-derived to 0.38 |
| decode P8: lag on long outputs | covered by the cold start in every run so far |
| alarm P9: waiting counts KV pulls on vLLM < v0.32 (needs measurement 4) | baseline 0 under steady load once RDMA was fixed (pulls ~0.13 s); 100 to 140 "waiting" only with pulls over TCP (discarded attempt) |
| P10 selectors (needs measurement 7) | prefill: pass. decode: **failed** on the cluster (Deployment-named pods), selector amended and re-checked |
| needs measurement 1, 2, 3, 6 | measured: μ_prefill (1e), decode KV at the knee (1a to 1d), cold start (811 to 871 s without a cache, ~300 to 370 s with it), EPP digest pinned |
| needs measurement 5: `indexCompletions` on multi-turn traffic | not isolated; run 5's prefix-reuse predictions held within 3 % |

## Log

- 2026-11-30 19:02 UTC: standup 1 failed (namespace).
- 2026-11-30 19:08 UTC: namespace and Istio Gateway applied; standup 2 started.
- 2026-11-30 19:23 UTC: model servers Ready (811 s, 871 s); standup 2 failed at the KEDA step.
- 2026-11-30 19:25 UTC: first gates (above).
- 2026-11-30 19:50 UTC: decode selector fixed, model cache added, prefill PodMonitor applied; standup 3 (revision `f36e9f9a`).
- 2026-11-30 20:32 UTC: Thanos ClusterRoleBinding for `keda-prometheus-auth`; ScaledObjects out of fallback.
- 2026-11-30 20:40 UTC: gates after the fixes pass.
- 2026-11-30 21:19 UTC: knee 1a arming: `arm.sh` waits on `.status.readyReplicas`, which a `DisaggregatedSetRoleScaler` does not have; armed with a RoleScaler-aware variant instead (prefill 1 to 4: 367 to 370 s per pod from the model cache).
- 2026-11-30 22:02 to 22:24 UTC: knee 1a; every stage failed (timeouts).
- 2026-11-30 22:28 to 22:39 UTC: transfer sweeps with prefill at 4, then 1; prefill held at 1.
- 2026-12-01 01:50 to 02:14 UTC: knee 1a, second attempt: done.
- 2026-12-01 02:16 to 02:41 UTC: knee 1b at the blis estimate: crossing above the stages (discarded).
- 2026-12-01 02:43 to 03:10 UTC: knee 1b at 1.4 req/s: done.
- 2026-12-01 03:11 to 03:44 UTC: knee 1c at 0.95 req/s (moved from blis by a KV-capacity bound): done.
- 2026-12-01 03:45 to 04:13 UTC: knee 1d (blend, estimate 1.411 req/s from the per-mix knees): done; C = 5.04 req/s.
- 2026-12-01 04:14 to 04:19 UTC: re-armed for the prefill knees: prefill 1, decode 4 (300 to 306 s per decode pod).
- 2026-12-01 04:19 to 04:41 UTC: knee 1e at 1.7 req/s: crossing below the stages (discarded).
- 2026-12-01 04:43 to 05:04 UTC: knee 1e at 0.85 req/s: done.
- 2026-12-01 05:05 to 05:37 UTC: knee 1f (prefill blend, estimate 2.9 req/s): done.
- 2026-12-01 05:38 UTC: thresholds patched (prefill 5549, decode KV 0.38).
- 2026-12-01 05:39 to 07:06 UTC: run 2, first attempt: the harness pod's node failed (NotReady 06:32, evicted 06:37); discarded. 07:11: run 2 rerun.
- 2026-12-01 07:11 to 08:31 UTC: run 2 (second attempt): done, A 0.988.
- 2026-12-01 08:35 to 10:12 UTC: run 3 (mix-shift): done, A 0.857, settled 0.996 to 1.000.
- 2026-12-01 10:17 to 11:24 UTC: run 4a (overload under the cap): done, A 0.640.
- 2026-12-01 11:31 to 12:40 UTC: run 4b (overload over the cap): done, A 0.199. Run 4a amended: its cut streams are the Coordinator's 300 s `write_timeout`.
- 2026-12-01 12:45 to 14:00 UTC: run 5 (agentic): done, A 0.874; item 8 measured.
- 2026-12-01 15:55 UTC: run 5 amended (TPOT to the last token): A 0.874 to 0.993, outcome as expected. Every other run recomputed: A unchanged to the third decimal (the fourth moves in runs 4a and 1f), TPOT percentiles within 0.8 %; the committed tables of runs 1a to 1f, 2, 3, 4a and 4b predate this fix by those amounts (found by an independent re-run, 2026-12-02).
- 2026-12-01 14:05 to 16:03 UTC: run 8 (bursty): done, A 0.628; the harness started its load 29 min after the run began (14:34 UTC).
- 2026-12-01 16:35 UTC: plant record corrected: `--full-infra`'s LWS install is conditional on the CRDs (a dry-run artifact), not a certain reinstall.
- 2026-12-01 02:40 UTC: run 1a amended (server token count): μ_SLO 3.203 to 3.291 req/s.
- 2026-12-01 01:21 UTC: `UCX_NET_DEVICES` applied (model-server overlay only; revision `8a593e95`, 392 s); 01:33 prefill pinned at 4 (310 s); 01:36 re-gate passes across racks.
- 2026-12-01 16:07 to 17:29 UTC: run 9 (short spikes): done, A 0.895.
- 2026-12-01 17:32 UTC: run 10 first launch failed before any request (profile not staged); relaunched 17:33 UTC.
- 2026-12-01 17:45 UTC: `stages.json` files: the `aligned_by` field held the absolute local path of the load file; now the file name only (no other change).
- 2026-12-01 17:36 to 19:13 UTC: run 10 (scale-down): done, A 0.822.
- 2026-12-01 19:13 to 19:19 UTC: both roles pinned at 4 (316 s, 346 s); 19:20 to 20:54 UTC: run 6 (static baseline): done, A 0.998.
- 2026-12-01 20:00 UTC: KEDA's Thanos bearer token (24 h, minted at standup) expired during run 6; both ScaledObjects were paused, so no effect. No autoscaled run follows.
- 2026-12-01 20:55 UTC: both roles pinned at 1 (plant kept for a possible rerun; teardown after review).
- 2026-12-01 21:20 UTC: cut streams matched to scale-downs in every run: 1 in run 4b, 2 in run 8, 1 in run 10 (the rest are Coordinator timeouts); runs 4b and 8 amended.
- 2026-12-01 23:45 UTC: plant torn down (llm-d-benchmark teardown, namespace and its Thanos ClusterRoleBinding deleted).
- 2026-12-01 23:55 UTC: decode's pod above the need at 0.6 to 0.7 × C re-attributed to the 70 %-of-knee rule (the KV term reads q / (0.7 × μ_SLO(B)) within a few %), not KV convexity; conclusions, Against step 1 and run 2 amended.
- 2026-12-02 00:40 UTC: review corrections: the KV-term comparison states its window and the offered rate, and the convexity above 0.7 × C; the prefill trigger's agreement is per stage (0.95 to 1.03), not the 0.2 % of one interpolated point.
- 2026-12-02 00:55 UTC: run 5 decode-side series re-exported from Thanos into `agentic/decode-share/` (74.1 % on decode; EPP decode-role 1.48 x), so the agentic numbers rest on committed data.

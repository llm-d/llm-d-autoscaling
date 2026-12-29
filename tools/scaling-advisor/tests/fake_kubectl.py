#!/usr/bin/env python3
"""A stand-in for kubectl: one P/D stack and a Prometheus behind the API server's service proxy.

FAKE_EPP_CONFIG (text) replaces the EPP's EndpointPickerConfig, and FAKE_EPP_ARGS (JSON
list) its container args; FAKE_EPP_IMAGE (JSON string) its image (v1.1.0 by default). FAKE_MISSING (JSON list) names metrics Prometheus has no series of; FAKE_SCALEDOBJECTS (JSON
list) replaces the ScaledObjects in the namespace. FAKE_PROM_VALUES (JSON) sets the value
each trigger reads, by name (offered, comp, done, conc,
lam, gen, ok, pods, kv, itl); a value of null makes that query return nothing, and
{"from": a, "to": b, "over": s} ramps it from a to b over the last s seconds. A
peak subquery returns two prefill pods' series, carrying 60 % and 40 % of the
value. FAKE_REPLICAS
(JSON) sets each Deployment's replicas, by role. FAKE_KUBECTL_LOG records each call.
FAKE_NO_CLUSTER_SCOPE=1 forbids listing across namespaces and listing namespaces, as for a
user with namespace-scoped RBAC, who still sees their OpenShift projects; FAKE_NAMESPACE
sets the context's namespace. FAKE_NO_POOL_ACCESS=1 forbids reading InferencePools.
FAKE_LWS=1 runs the roles as LeaderWorkerSets of 4-pod groups that a DisaggregatedSet owns
("rollout": decode runs two revisions; "hash": groupIdentity Hash, each LeaderWorkerSet
managing its leaders through a Deployment of its own name). FAKE_EPPS=1 adds a second EPP for the same pool
behind its own Service, and a proxy, behind Service ds-lite-gw, whose config names the
first EPP's Service. FAKE_COORDINATOR=1 puts an llm-d-router Coordinator (PD-only pipeline)
in front of the stack; FAKE_COORDINATOR=3epp also gives each role its own InferencePool and
EPP (ds-lite-prefill, ds-lite-decode). FAKE_COORDINATOR_CONFIG (text) replaces its
configuration. FAKE_AUTH=expired makes the API server reject the credentials (401);
FAKE_TOKEN sets the kubeconfig user's static token. FAKE_PROXY=1 runs the routing sidecar
(routing-proxy, an init container) in the decode pods. FAKE_MODEL sets the model the role
workloads' llm-d.ai/model label names (DeepSeek-V2-Lite by default), FAKE_MODELS (JSON,
by role) gives each role its own. FAKE_MIMIR=TENANT puts a Grafana Mimir query-frontend
(Service mimir/mimir-query-frontend) on the cluster, which answers under /prometheus only a
query whose X-Scope-OrgID names TENANT; `kubectl proxy` serves it.
The latency histograms put 60 % of ITL observations under 50 ms, 97 % of TTFT observations
under 2 s and 92 % of queue times under 0.5 s; half the prompts are under about 420 tokens.
There are no Flow Control series.
"""
import contextlib
import io
import json
import os
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

NS = "llm-d"
STACK = "ds-lite"
# The model the role workloads' pods run (their llm-d.ai/model label); FAKE_MODEL replaces
# it (an empty value removes the label), FAKE_MODELS (JSON, by role) gives each role its
# own.
MODEL = os.environ.get("FAKE_MODEL", "DeepSeek-V2-Lite")
MODELS = {**{r: MODEL for r in ("prefill", "decode")},
          **json.loads(os.environ.get("FAKE_MODELS") or "{}")}
DEFAULT = {"offered": 30000, "comp": 30000, "done": 30000, "conc": 600, "lam": 3,
           "gen": 6000, "ok": 3, "pods": 2, "kv": 0.3, "itl": 0.02}
values = {**DEFAULT, **json.loads(os.environ.get("FAKE_PROM_VALUES") or "{}")}
replicas = {"prefill": 2, "decode": 2, **json.loads(os.environ.get("FAKE_REPLICAS") or "{}")}
missing = json.loads(os.environ.get("FAKE_MISSING") or "[]")
# Decode's deployed ScaledObject differs from uncached-concurrency: one trigger, a lower
# threshold, a higher maximum. Prefill has none.
DEFAULT_SO = [{"metadata": {"name": f"{STACK}-decode"},
               "spec": {"scaleTargetRef": {"name": f"{STACK}-decode"},
                        "minReplicaCount": 2, "maxReplicaCount": 8,
                        "triggers": [{"type": "prometheus", "name": "conc", "metadata": {
                            "query": 'sum(vllm:num_requests_running{namespace="llm-d"}) + '
                                     'sum(vllm:num_requests_waiting{namespace="llm-d"})',
                            "threshold": "250"}}]},
               "status": {"conditions": [{"type": "Ready", "status": "True"},
                                         {"type": "Fallback", "status": "False"}]}}]
scaledobjects = json.loads(os.environ.get("FAKE_SCALEDOBJECTS") or "null") or DEFAULT_SO


BUCKETS = {"inter_token_latency": [(0.01, 5), (0.025, 30), (0.05, 60), (0.1, 90),
                                   (0.25, 99), ("+Inf", 100)],
           "time_to_first_token": [(0.5, 50), (1, 80), (2, 97), (5, 100), ("+Inf", 100)],
           "request_queue_time": [(0.1, 70), (0.5, 92), (1, 98), (5, 100), ("+Inf", 100)],
           "request_prompt_tokens": [(128, 20), (512, 60), (2048, 90), (8192, 100),
                                     ("+Inf", 100)]}


def at(v, t):
    if isinstance(v, dict):
        start = time.time() - v["over"]
        frac = min(1.0, max(0.0, (t - start) / v["over"]))
        return v["from"] + (v["to"] - v["from"]) * frac
    return v


EPP_CONFIG = """apiVersion: llm-d.ai/v1
kind: EndpointPickerConfig
plugins:
- type: approx-prefix-cache-producer
- type: prefix-cache-scorer
- type: active-request-scorer
schedulingProfiles:
- name: prefill
- name: decode
"""
epp_config = json.loads(os.environ.get("FAKE_EPP_CONFIG") or "null") or EPP_CONFIG
epp_image = json.loads(os.environ.get("FAKE_EPP_IMAGE") or "null") or \
    "ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.1.0"
epp_args = json.loads(os.environ.get("FAKE_EPP_ARGS") or "null") or [
    "--pool-name", STACK, "--config-file", "/config/epp.yaml"]


def epp_deployment():
    return {"metadata": {"name": f"{STACK}-router-epp", "namespace": NS},
            "spec": {"replicas": 1, "template": {
                "metadata": {"labels": {"app": f"{STACK}-router-epp"}},
                "spec": {"containers": [{"name": "epp", "args": epp_args,
                                         "image": epp_image,
                                         "volumeMounts": [{"name": "plugins", "mountPath": "/config"}]}],
                         "volumes": [{"name": "plugins",
                                      "configMap": {"name": f"{STACK}-router-epp"}}]}}},
            "status": {"readyReplicas": 1}}


LWS_MODE = os.environ.get("FAKE_LWS", "")
EPPS = os.environ.get("FAKE_EPPS") == "1"
COORD = os.environ.get("FAKE_COORDINATOR", "")
COORD_CONFIG = os.environ.get("FAKE_COORDINATOR_CONFIG") or """log_level: 2
gateway:
  address: "http://llm-d-inference-gateway-istio.llm-d.svc:80"
pipeline:
  kv_connector: kv-nixl
  steps:
    - type: conditional-decode
    - type: prefill
    - type: decode
"""


def coordinator():
    return {"metadata": {"name": "llm-d-coordinator", "namespace": NS},
            "spec": {"replicas": 1, "template": {
                "metadata": {"labels": {"app": "llm-d-coordinator"}},
                "spec": {"containers": [{
                    "name": "coordinator",
                    "image": "ghcr.io/llm-d/llm-d-router-coordinator:v1.0.0",
                    "args": ["--config", "/etc/coordinator/coordinator.yaml"],
                    "volumeMounts": [{"name": "config", "mountPath": "/etc/coordinator"}]}],
                    "volumes": [{"name": "config",
                                 "configMap": {"name": "llm-d-coordinator-config"}}]}}},
            "status": {"readyReplicas": 1}}


def role_epp(role):
    """The EPP of one role's own InferencePool, in the 3-EPP Coordinator topology."""
    d = epp_deployment()
    name = f"{STACK}-{role}-epp"
    c = {**d["spec"]["template"]["spec"]["containers"][0],
         "args": ["--pool-name", f"{STACK}-{role}", "--config-file", "/config/epp.yaml"]}
    return {"metadata": {"name": name, "namespace": NS},
            "spec": {"replicas": 1, "template": {
                "metadata": {"labels": {"app": name}},
                "spec": {**d["spec"]["template"]["spec"], "containers": [c]}}},
            "status": {"readyReplicas": 1}}


def epps():
    """The EPP Deployments: one, or one per role behind a 3-EPP Coordinator."""
    if COORD == "3epp":
        return [role_epp(r) for r in ("prefill", "decode")]
    return [epp_deployment()]


def role_labels(role):
    """The labels a role workload's pods carry: the stack's, its role, and its model."""
    out = {"llm-d.ai/inference-serving": "true", "llm-d.ai/role": role,
           "disaggregatedset.x-k8s.io/role": role}
    if MODELS[role]:
        out["llm-d.ai/model"] = MODELS[role]
    return out


def lws(role, rev="5a369303", n=None):
    """A LeaderWorkerSet of 4-pod groups, 8 GPUs a pod, owned by DisaggregatedSet ds-lite."""
    n = replicas[role] if n is None else n
    tpl = {"metadata": {"labels": role_labels(role)},
           "spec": {"containers": [{"name": "vllm", "resources": {
               "limits": {"nvidia.com/gpu": "8"}}}]}}
    spec = {"replicas": n, "leaderWorkerTemplate": {"size": 4, "workerTemplate": tpl}}
    if LWS_MODE == "hash":
        spec["groupIdentity"] = "Hash"
    return {"metadata": {"name": f"{STACK}-{rev}-{role}", "namespace": NS,
                         "ownerReferences": [{"kind": "DisaggregatedSet", "name": STACK}]},
            "spec": spec, "status": {"readyReplicas": n}}


def lws_deployment(w):
    """The leader Deployment of a LeaderWorkerSet with groupIdentity Hash: same name."""
    tpl = w["spec"]["leaderWorkerTemplate"]["workerTemplate"]
    return {"metadata": {"name": w["metadata"]["name"], "namespace": NS,
                         "ownerReferences": [{"kind": "LeaderWorkerSet",
                                              "name": w["metadata"]["name"]}]},
            "spec": {"replicas": w["spec"]["replicas"], "template": tpl},
            "status": {"readyReplicas": w["status"]["readyReplicas"]}}


def all_lws():
    out = [lws(r) for r in ("prefill", "decode")]
    if LWS_MODE == "rollout":
        out.append(lws("decode", "9c1e2f00", 1))
    return out


def plain(name, labels, volumes=(), containers=None):
    return {"metadata": {"name": name, "namespace": NS},
            "spec": {"replicas": 1, "template": {
                "metadata": {"labels": labels},
                "spec": {"containers": containers or [{"name": "main"}],
                         "volumes": list(volumes)}}},
            "status": {"readyReplicas": 1}}


def old_epp():
    return plain(f"{STACK}-epp-old", {"app": f"{STACK}-epp-old"}, containers=[
        {"name": "epp", "args": ["--pool-name", STACK],
         "image": "ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0"}])


def proxy():
    return plain(f"{STACK}-proxy", {"app": f"{STACK}-proxy"},
                 [{"name": "cfg", "configMap": {"name": f"{STACK}-proxy"}}])


def services():
    def svc(name, app, metrics=True):
        return {"metadata": {"name": name}, "spec": {"selector": {"app": app}, "ports": [
            {"name": "grpc", "port": 9002}] + ([{"name": "metrics", "port": 9090}]
                                               if metrics else [])}}
    if not EPPS:
        return []
    return [svc(f"{STACK}-router-epp", f"{STACK}-router-epp"),
            svc(f"{STACK}-router-epp-headless", f"{STACK}-router-epp", False),
            svc(f"{STACK}-epp-old", f"{STACK}-epp-old"),
            svc(f"{STACK}-gw", f"{STACK}-proxy", False)]


def pod(dep, h, created="2026-11-01T00:00:00Z"):
    """A pod of Deployment `dep`, as its ReplicaSet with template hash `h` creates it."""
    tpl = dep["spec"]["template"]
    return {"metadata": {"name": f"{dep['metadata']['name']}-{h}-x7k2p", "namespace": NS,
                         "labels": {**tpl["metadata"]["labels"], "pod-template-hash": h},
                         "ownerReferences": [{"kind": "ReplicaSet",
                                              "name": f"{dep['metadata']['name']}-{h}"}],
                         "creationTimestamp": created},
            "spec": tpl["spec"], "status": {"conditions": [{"type": "Ready", "status": "True"}]}}


def out(obj):
    sys.stdout.write(json.dumps(obj))
    sys.exit(0)


def deployment(role):
    spec = {"containers": [{"name": "vllm", "resources": {
        "limits": {"nvidia.com/gpu": "1", "cpu": "8"}},
        "args": ["--max-num-seqs", "64", "--max-num-batched-tokens", "8192", "--port", "8000"]}]}
    if role == "decode" and os.environ.get("FAKE_PROXY") == "1":
        spec["initContainers"] = [{"name": "routing-proxy", "restartPolicy": "Always",
                                   "image": "ghcr.io/llm-d/llm-d-routing-sidecar:v1.0.0"}]
    return {"metadata": {"name": f"{STACK}-{role}", "namespace": NS},
            "spec": {"replicas": replicas[role], "template": {
                "metadata": {"labels": role_labels(role)}, "spec": spec}},
            "status": {"readyReplicas": replicas[role]}}


def trigger(expr):
    order = [("kube_deployment_spec_replicas", "replicas"),
             ("kube_deployment_status_replicas_ready", "replicas"),
             ("kube_statefulset_replicas", "replicas"),
             ("kube_statefulset_status_replicas_ready", "replicas"), ("count(count by (pod)", "pods"),
             ("prefix_prompt_tokens_sum", "offered"), ("prefix_prompt_tokens_count", "offered"),
             ("local_compute", "comp"),
             ("prompt_tokens_total", "done"), ("num_requests_waiting", "conc"),
             ("llm_d_epp_request_total", "lam"), ("flow_control_requests_total", "lam"),
             ("generation_tokens_total", "gen"),
             ("request_success_total", "ok"), ("kv_cache_usage_perc", "kv"),
             ("inter_token_latency", "itl")]
    for needle, name in order:
        if needle in expr:
            return name
    return None


def prom(api, qs):
    p = urllib.parse.parse_qs(qs)
    expr = p["query"][0]
    if api == "query":
        if "__name__" in expr and "llm_d_epp_" in expr and COORD == "3epp":
            res = [{"metric": {"job": f"{STACK}-{r}-epp"}, "value": [0, "1"]}
                   for r in ("prefill", "decode") if "pod=~" not in expr or f"-{r}-" in expr]
        elif "__name__" in expr and "llm_d_epp_" in expr:
            res = [{"metric": {"job": f"{STACK}-router-epp"}, "value": [0, "1"]}]
        elif expr.startswith("vllm:num_requests_running{"):
            role = "prefill" if "prefill" in expr else "decode"
            # Two scrapes per pod: the role-relabelled PodMonitor and a second one (T14).
            res = [{"metric": {"pod": f"{STACK}-{role}-7d9f-{i}abcd", **extra},
                    "value": [0, "1"]} for i in range(2) for extra in ({"role": role}, {})]
        elif expr.endswith(":1m]"):
            # A peak over the lookback, one series per pod: the first pod carried 60 %.
            name = trigger(expr)
            v = values.get(name) if name else None
            role = "prefill" if "prefill" in expr else "decode"
            res = [] if v is None else [
                {"metric": {"pod": f"{STACK}-{role}-7d9f-{i}abcd"},
                 "values": [[0, str(at(v, 0) * share)]]} for i, share in enumerate((0.6, 0.4))]
        elif expr.startswith("count(llm_d_epp_request_total)"):
            res = [{"metric": {}, "value": [0, "1"]}]
        elif expr.startswith("count("):
            # A metric exists unless FAKE_MISSING names it.
            gone = any(m in expr for m in missing)
            res = [] if gone else [{"metric": {}, "value": [0, "2"]}]
        else:
            name = trigger(expr)
            v = values.get(name) if name else None
            if name == "replicas":
                v = replicas["prefill" if "prefill" in expr else "decode"]
            gone = any(m in expr for m in missing)
            res = [] if v is None or gone else [{"metric": {}, "value": [0, str(at(v, 0))]}]
        out({"status": "success", "data": {"resultType": "vector", "result": res}})
    start, end, step = (float(p[k][0]) for k in ("start", "end", "step"))
    n = int(round((end - start) / step)) + 1
    if expr.startswith(("sum by (pod) ", "avg by (pod) ", "count by (pod) (count by (pod, engine)",
                        "sum by (endpoint_name) ")):
        # capacity's per-pod readings: decode's one pod runs full, with requests waiting.
        pod = f"{STACK}-decode-5f6d7c8b9-x7k2p"
        per_pod = {"vllm:num_requests_running": 64, "vllm:num_requests_waiting{": 3,
                   "vllm:kv_cache_usage_perc": 0.5, "generation_tokens_total": 2000}
        if expr.startswith("count by (pod) (count by (pod, engine)"):
            v = 1
        else:
            v = next((x for k, x in per_pod.items() if k in expr), None)
        if "inflight_requests" in expr:
            m, v = {"endpoint_name": f"{pod}-rank-0"}, 64
        else:
            m = {"pod": pod}
        res = [] if v is None or "by (pod, le)" in expr else [
            {"metric": m, "values": [[start + i * step, str(v)] for i in range(n)]}]
        out({"status": "success", "data": {"resultType": "matrix", "result": res}})
    if expr.startswith("sum by (le)"):
        hist = next((v for k, v in BUCKETS.items() if k in expr), [])
        if any(m in expr for m in missing):
            hist = []
        res = [{"metric": {"le": str(le)}, "values": [[start + i * step, str(c)]
                                                      for i in range(n)]} for le, c in hist]
        out({"status": "success", "data": {"resultType": "matrix", "result": res}})
    name = trigger(expr)
    if name == "replicas":
        v = replicas["prefill" if "prefill" in expr else "decode"]
    else:
        v = values.get(name)
    res = []
    if v is not None:
        res = [{"metric": {}, "values": [[start + i * step, str(at(v, start + i * step))]
                                         for i in range(n)]}]
    out({"status": "success", "data": {"resultType": "matrix", "result": res}})


MIMIR = os.environ.get("FAKE_MIMIR", "")
MIMIR_PATH = "/api/v1/namespaces/mimir/services/mimir-query-frontend:http-metrics/proxy/prometheus/api/v1/"


def serve_proxy():
    """`kubectl proxy --port=0`: the service proxy, with request headers passed on."""
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path, _, qs = self.path.partition("?")
            if not MIMIR or not path.startswith(MIMIR_PATH):
                code, body = 404, "404 page not found"
            elif self.headers.get("X-Scope-OrgID") != MIMIR:
                code, body = 401, "no org id"
            else:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    try:
                        prom(path.rsplit("/", 1)[1], qs)
                    except SystemExit:
                        pass
                code, body = 200, buf.getvalue()
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body.encode())

    httpd = HTTPServer(("127.0.0.1", 0), H)
    print(f"Starting to serve on 127.0.0.1:{httpd.server_address[1]}", flush=True)
    httpd.serve_forever()


def pod_metrics(path):
    """A pod's /metrics through the pod proxy: decode pods run full, with requests waiting;
    the counters grow with the clock, so two scrapes give rates."""
    pod = path.split("/pods/")[1].split(":")[0]
    t = time.time()
    if "-decode-" in pod:
        running, waiting = 64, 3
    else:
        running, waiting = 4, 0
    sys.stdout.write(
        f'vllm:num_requests_running{{engine="0",model_name="m"}} {running}\n'
        f'vllm:num_requests_waiting{{engine="0",model_name="m"}} {waiting}\n'
        f'vllm:kv_cache_usage_perc{{engine="0",model_name="m"}} 0.5\n'
        f'vllm:generation_tokens_total{{engine="0",model_name="m"}} {t * 1000:.3f}\n'
        f'vllm:request_success_total{{engine="0",model_name="m"}} {t:.3f}\n')
    sys.exit(0)


def main(argv):
    if os.environ.get("FAKE_KUBECTL_LOG"):
        with open(os.environ["FAKE_KUBECTL_LOG"], "a") as f:
            f.write(" ".join(argv) + "\n")
    while argv and argv[0] in ("--context", "--kubeconfig"):
        argv = argv[2:]
    if argv[:2] == ["config", "current-context"]:
        print("fake")
        return
    if argv[:2] == ["config", "get-contexts"]:
        print("fake\nother")
        return
    if argv[:2] == ["config", "view"] and any("context.namespace" in a for a in argv):
        print(os.environ.get("FAKE_NAMESPACE", ""))
        return
    if argv[:2] == ["config", "view"] and any("user.token" in a for a in argv):
        print(os.environ.get("FAKE_TOKEN", ""))
        return
    if argv[:1] in (["config"], ["api-resources"]):
        return
    if argv[:1] == ["proxy"]:
        serve_proxy()
    if argv[:1] == ["get"] and os.environ.get("FAKE_AUTH") == "expired":
        sys.stderr.write("error: You must be logged in to the server (Unauthorized)")
        sys.exit(1)
    if argv[:3] == ["get", "--raw", "/api"]:
        out({"kind": "APIVersions", "versions": ["v1"]})
    scoped = os.environ.get("FAKE_NO_CLUSTER_SCOPE") == "1"
    if argv[:1] == ["get"] and scoped and ("-A" in argv or argv[1] == "namespaces"):
        sys.stderr.write(f'Error from server (Forbidden): {argv[1]} is forbidden: User "u" '
                         f'cannot list resource "{argv[1]}" at the cluster scope')
        sys.exit(1)
    ns_arg = argv[argv.index("-n") + 1] if "-n" in argv else None
    if argv[:2] == ["get", "--raw"]:
        path, _, qs = argv[2].partition("?")
        if "/pods/" in path and path.endswith("/proxy/metrics"):
            pod_metrics(path)
        if MIMIR and path.startswith(MIMIR_PATH):
            sys.stderr.write("Error from server (Unauthorized): no org id")
            sys.exit(1)
        if "/proxy/api/v1/" not in path:
            sys.exit("not found")
        prom(path.rsplit("/", 1)[1], qs)
    if argv[:1] == ["get"]:
        what = argv[1]
        if what.startswith("inferencepools") and os.environ.get("FAKE_NO_POOL_ACCESS") == "1":
            sys.stderr.write(f'Error from server (Forbidden): {what} is forbidden: User "u" '
                             f'cannot list resource "inferencepools"')
            sys.exit(1)
        if what == "pods":
            if ns_arg not in (None, NS):
                out({"items": []})
            out({"items": [pod(e, "7d9f8c6b5") for e in epps()]
                 + [pod(deployment(r), "5f6d7c8b9") for r in ("prefill", "decode")]
                 + ([pod(coordinator(), "8b7a6c5d4")] if COORD else [])
                 + ([pod(old_epp(), "6c5b4a398", "2026-12-01T00:00:00Z"),
                     pod(old_epp(), "6c5b4a398", "2026-12-01T00:00:00Z")] if EPPS else [])})
        if what == "namespaces":
            out({"items": [{"metadata": {"name": n}} for n in ("default", NS)]})
        if what == "projects.project.openshift.io":
            out({"items": [{"metadata": {"name": NS}}]})
        if what.startswith("inferencepools.inference.networking.k8s.io"):
            if ns_arg not in (None, NS):
                out({"items": []})
            if COORD == "3epp":
                out({"items": [{"metadata": {"name": f"{STACK}-{r}", "namespace": NS},
                                "spec": {"selector": {"matchLabels": {
                                    "llm-d.ai/inference-serving": "true", "llm-d.ai/role": r}},
                                    "endpointPickerRef": {"name": f"{STACK}-{r}-epp"}}}
                               for r in ("prefill", "decode")]})
            out({"items": [{"metadata": {"name": STACK, "namespace": NS},
                            "spec": {"selector": {"matchLabels":
                                                  {"llm-d.ai/inference-serving": "true"}},
                                     "endpointPickerRef": {"name": f"{STACK}-router-epp"}}}]})
        if what.startswith("inferencepools"):
            sys.stderr.write('error: the server doesn\'t have a resource type "inferencepools"')
            sys.exit(1)
        if what == "prometheuses.monitoring.coreos.com":
            out({"items": [{"metadata": {"name": "k8s", "namespace": "monitoring"}}]})
        if what == "deployments":
            roles = [] if LWS_MODE else [deployment(r) for r in ("prefill", "decode")]
            if LWS_MODE == "hash":
                roles = [lws_deployment(w) for w in all_lws()]
            extra = [old_epp(), proxy()] if EPPS else []
            extra += [coordinator()] if COORD else []
            out({"items": roles + epps() + extra + [
                {"metadata": {"name": "unrelated"}, "spec": {"replicas": 1, "template": {
                    "metadata": {"labels": {"app": "other"}}}}}]})
        if what == "deployment":
            role = "prefill" if "prefill" in argv[2] else "decode"
            out(deployment(role))
        if what.startswith("leaderworkersets"):
            if not LWS_MODE:
                sys.stderr.write('error: the server doesn\'t have a resource type '
                                 '"leaderworkersets"')
                sys.exit(1)
            if len(argv) > 2 and not argv[2].startswith("-"):
                out(next(w for w in all_lws() if w["metadata"]["name"] == argv[2]))
            out({"items": all_lws()})
        if what == "services":
            mimir = [{"metadata": {"name": "mimir-query-frontend", "namespace": "mimir",
                                   "labels": {"app.kubernetes.io/name": "mimir"}},
                      "spec": {"ports": [{"name": "http-metrics", "port": 8080},
                                         {"name": "grpc", "port": 9095}]}},
                     {"metadata": {"name": "mimir-query-frontend-headless",
                                   "namespace": "mimir"},
                      "spec": {"ports": [{"name": "http-metrics", "port": 8080}]}},
                     {"metadata": {"name": "mimir-distributor", "namespace": "mimir"},
                      "spec": {"ports": [{"name": "http-metrics", "port": 8080}]}}]
            items = services() if ns_arg in (None, NS) else []
            if MIMIR and ns_arg in (None, "mimir"):
                items += mimir
            out({"items": items})
        if what == "routes.route.openshift.io":
            out({"items": []})
        if what == "service":
            out({"metadata": {"name": argv[2]},
                 "spec": {"selector": {"app": argv[2] if COORD == "3epp"
                                       else f"{STACK}-router-epp"}}})
        if what == "configmap" and argv[2] == f"{STACK}-proxy":
            out({"metadata": {"name": argv[2]}, "data": {"envoy.yaml": (
                f"clusters:\n- name: ext_proc\n  address: {STACK}-router-epp-headless.{NS}.svc\n"
                f"  port_value: 9002\n")}})
        if what == "configmap" and argv[2] == "llm-d-coordinator-config":
            out({"metadata": {"name": argv[2]}, "data": {"coordinator.yaml": COORD_CONFIG}})
        if what == "configmap":
            out({"metadata": {"name": argv[2]}, "data": {"epp.yaml": epp_config}})
        if what == "scaledobjects.keda.sh":
            out({"items": scaledobjects})
    sys.stderr.write(f"fake kubectl: unsupported: {' '.join(argv)}")
    sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])

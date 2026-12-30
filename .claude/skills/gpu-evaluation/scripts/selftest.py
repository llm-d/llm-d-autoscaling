#!/usr/bin/env python3
"""Self-check with no cluster: drive arm.sh through a stub kubectl,
trigger_series.py through a stub Prometheus, and stage_table.py on a mock
llm-d-benchmark run, for a Deployment target and a DisaggregatedSetRoleScaler
target; and the per-run gates, transport_gate.py and gpu_gate.py, through a
stub Prometheus and a stub kubectl. Exit 0 on success.

    python3 -I selftest.py
"""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))

# A stub kubectl: answers the reads arm.sh makes from a JSON state file, and
# records annotate calls.
KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
st = json.load(open(os.environ["STUB_STATE"]))
a = sys.argv[1:]
jp = next((x[len("jsonpath="):] for x in a if x.startswith("jsonpath=")), None)
if jp is None and "-o" in a:
    jp = a[a.index("-o") + 1][len("jsonpath="):]
if "annotate" in a:
    open(os.environ["STUB_LOG"], "a").write(" ".join(a) + "\n")
    sys.exit(0)
obj = a[a.index("get") + 1]
if obj == "scaledobject":
    out = {"{.spec.scaleTargetRef.kind}/{.spec.scaleTargetRef.name}": st["target"],
           "{.spec.minReplicaCount}": "1"}.get(jp, "")
elif obj == "pods":
    out = "".join(f"{p.get('deleting', '')}|{p['ready']}\n" for p in st["pods"])
else:
    out = st["fields"].get(jp, "")
sys.stdout.write(str(out))
'''


def arm(state, *args):
    d = tempfile.mkdtemp()
    k = os.path.join(d, "kubectl")
    with open(k, "w") as f:
        f.write(KUBECTL)
    os.chmod(k, 0o755)
    sf, log = os.path.join(d, "state.json"), os.path.join(d, "log")
    json.dump(state, open(sf, "w"))
    env = dict(os.environ, KUBECTL=k, STUB_STATE=sf, STUB_LOG=log)
    r = subprocess.run(["bash", os.path.join(HERE, "arm.sh"), "ns", "so", *args],
                       capture_output=True, text=True, env=env, timeout=60)
    return r, (open(log).read() if os.path.exists(log) else "")


def check_arm():
    dep = {"target": "Deployment/vllm", "pods": [],
           "fields": {"{.status.readyReplicas}": "2", "{.spec.replicas}": "2"}}
    r, log = arm(dep, "pin", "2")
    assert r.returncode == 0 and "Deployment/vllm: 2 Ready" in r.stdout, r.stdout + r.stderr
    assert "autoscaling.keda.sh/paused-replicas=2" in log, log

    rs = {"target": "DisaggregatedSetRoleScaler/pd-decode",
          "pods": [{"ready": "True"}, {"ready": "True"}, {"ready": "False"},
                   {"ready": "True", "deleting": "2026-01-01T00:00:00Z"}],
          "fields": {"{.status.selector}": "disaggregatedset.x-k8s.io/name=pd,"
                                           "disaggregatedset.x-k8s.io/role=decode",
                     "{.spec.replicas}": "2", "{.status.replicas}": "2"}}
    r, _ = arm(rs, "pin", "2")
    assert r.returncode == 0 and "pd-decode: 2 Ready" in r.stdout, r.stdout + r.stderr
    r, _ = arm(rs, "status")
    assert "spec 2, Ready 2" in r.stdout, r.stdout  # the not-Ready and the terminating pod don't count


class Prom(http.server.BaseHTTPRequestHandler):
    queries = []

    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
        Prom.queries.append(q)
        body = {"status": "success", "data": {"resultType": "matrix",
                                              "result": [{"metric": {}, "values": [[0, "1"]]}]}}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def trigger_series(prom, so, *extra, ok=True):
    d = tempfile.mkdtemp()
    p = os.path.join(d, "so.json")
    json.dump(so, open(p, "w"))
    Prom.queries.clear()
    r = subprocess.run([sys.executable, "-B", "-I", os.path.join(HERE, "trigger_series.py"),
                        "--scaledobject", p, "--prom", prom, "--start", "0", "--end", "60",
                        "--out", os.path.join(d, "out"), *extra], capture_output=True, text=True)
    assert (r.returncode == 0) == ok, f"rc={r.returncode}\n{r.stderr}"
    return r, d


def check_trigger_series():
    srv = http.server.HTTPServer(("127.0.0.1", 0), Prom)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    prom = f"http://127.0.0.1:{srv.server_port}"
    trig = [{"type": "prometheus", "name": "kv", "metadata": {"query": "sum(kv)"}}]

    so = {"metadata": {"namespace": "ns"},
          "spec": {"scaleTargetRef": {"name": "vllm"}, "triggers": trig}}
    trigger_series(prom, so)
    assert Prom.queries == ["sum(kv)", 'kube_deployment_status_replicas_ready{namespace="ns",deployment="vllm"}',
                            'kube_deployment_spec_replicas{namespace="ns",deployment="vllm"}'], Prom.queries

    so["spec"]["scaleTargetRef"] = {"apiVersion": "disaggregatedset.x-k8s.io/v1",
                                    "kind": "DisaggregatedSetRoleScaler", "name": "pd-decode"}
    r, _ = trigger_series(prom, so, ok=False)
    assert "needs --target" in r.stderr, r.stderr
    t = os.path.join(tempfile.mkdtemp(), "target.json")
    json.dump({"status": {"selector": "disaggregatedset.x-k8s.io/name=pd,disaggregatedset.x-k8s.io/role=decode,"
                                      "leaderworkerset.sigs.k8s.io/worker-index=0"}}, open(t, "w"))
    _, d = trigger_series(prom, so, "--target", t)
    sel = 'namespace="ns",deployment=~"pd-[0-9]+-[0-9a-f]{8}-decode"'
    assert Prom.queries[1:] == [f"sum(max by (deployment) (kube_deployment_status_replicas_ready{{{sel}}}))",
                                f"sum(max by (deployment) (kube_deployment_spec_replicas{{{sel}}}))"], Prom.queries
    # the role is in the file names, so a DisaggregatedSet's roles share one --out
    assert sorted(os.listdir(os.path.join(d, "out"))) == ["kv.json", "replicas-ready-decode.json",
                                                         "replicas-spec-decode.json"]
    # a sub-role's scaler is refused, not summed with its parent role
    json.dump({"status": {"selector": "disaggregatedset.x-k8s.io/name=pd,disaggregatedset.x-k8s.io/role=decode,"
                                      "disaggregatedset.x-k8s.io/subrole=a"}}, open(t, "w"))
    r, _ = trigger_series(prom, so, "--target", t, ok=False)
    assert "sub-role" in r.stderr, r.stderr
    srv.shutdown()


def stage_table(mock, *extra, ok=True):
    r = subprocess.run([sys.executable, "-B", "-I", os.path.join(ROOT, "benchmark", "protocol", "scripts",
                                                                 "stage_table.py"),
                        mock, "--index", os.path.join(mock, "index.json"), "--run", "mock",
                        "--slo", "ttft=10,tpot=1", *extra], capture_output=True, text=True)
    assert (r.returncode == 0) == ok, f"{extra}: rc={r.returncode}\n{r.stdout}\n{r.stderr}"
    return r


def check_stage_table():
    with tempfile.TemporaryDirectory() as d:
        mock = os.path.join(d, "mock")
        subprocess.run([sys.executable, "-B", "-I", os.path.join(
            ROOT, ".claude", "skills", "load-vs-supply", "scripts", "make_mock_llmd_benchmark_run.py"), mock],
            check=True, capture_output=True)
        # one phase of sessions (no mix), so no trace is needed
        json.dump({"mock": {"phases": [{"seconds": 600, "rate": 1}]}}, open(os.path.join(mock, "index.json"), "w"))
        # the harness recorded no serving controller, as for DisaggregatedSet pods
        ts = os.path.join(mock, "metrics", "processed", "replica_status_timeseries.json")
        data = json.load(open(ts))
        for snap in data["snapshots"]:
            snap["controllers"] = []
        json.dump(data, open(ts, "w"))
        assert "without serving controllers" in stage_table(mock, ok=False).stderr
        e0 = datetime(2026, 11, 4, 13, 46, 40, tzinfo=timezone.utc).timestamp()  # the mock's stage-0 start

        def series(name, values):
            p = os.path.join(d, name)
            json.dump({"status": "success", "data": {"result": [{"metric": {}, "values": values}] if values else []}},
                      open(p, "w"))
            return p
        ready = series("ready.json", [[e0 - 60, "2"], [e0 + 1000, "2"]])
        spec = series("spec.json", [[e0 - 60, "3"], [e0 + 1000, "3"]])
        out = os.path.join(d, "stages.json")
        r = stage_table(mock, "--replicas-json", ready, "--spec-json", spec, "--json", out)
        row = json.load(open(out))["rows"][0]
        assert row["ready"] == [2.0, 2.0] and abs(row["ready_replica_s"] - 1200) < 1, row
        assert abs(row["requested_replica_s"] - 1800) < 1, row
        # the given series wins over a harness series too
        data["snapshots"][0]["controllers"] = [{"name": "x", "role": "decode", "ready_replicas": 7,
                                                "desired_replicas": 7}]
        json.dump(data, open(ts, "w"))
        stage_table(mock, "--replicas-json", ready, "--json", out)
        assert json.load(open(out))["rows"][0]["ready"] == [2.0, 2.0]
        # --spec-json alone is ignored, and says so; an empty Ready series stops the table
        assert "WARN --spec-json ignored" in stage_table(mock, "--spec-json", spec).stderr
        empty = series("empty.json", [])
        assert "empty Ready series" in stage_table(mock, "--replicas-json", empty, ok=False).stderr


class GateProm(http.server.BaseHTTPRequestHandler):
    """Answers instant queries: the first metric name of `vectors` found in the query."""
    vectors = {}
    queries = []

    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
        GateProm.queries.append(q)
        hit = next((v for m, v in GateProm.vectors.items() if m + "{" in q), {})
        body = {"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": {"pod": pod}, "value": [0, str(v)]} for pod, v in hit.items()]}}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


# A stub kubectl for gpu_gate.py --clock: lists pods and answers nvidia-smi from a state file.
GPU_KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
st = json.load(open(os.environ["STUB_STATE"]))
a = sys.argv[1:]
if "exec" in a:
    pod = next(p for p in st["pods"] if p["name"] == a[a.index("exec") + 1])
    sys.stdout.write("".join(f"{i}, {mhz}\n" for i, mhz in enumerate(pod["mhz"])))
    sys.exit(0)
items = [{"metadata": {"name": p["name"]},
          "status": {"conditions": [{"type": "Ready", "status": p.get("ready", "True")}]}} for p in st["pods"]]
sys.stdout.write(json.dumps({"items": items}))
'''


def gate(prom, script, vectors, *extra, rc=0, pods=None):
    GateProm.vectors, GateProm.queries[:] = vectors, []
    d = tempfile.mkdtemp()
    out, env = os.path.join(d, "gate.json"), dict(os.environ)
    if pods is not None:
        k = os.path.join(d, "kubectl")
        with open(k, "w") as f:
            f.write(GPU_KUBECTL)
        os.chmod(k, 0o755)
        json.dump({"pods": pods}, open(os.path.join(d, "state.json"), "w"))
        env.update(KUBECTL=k, STUB_STATE=os.path.join(d, "state.json"))
    r = subprocess.run([sys.executable, "-B", "-I", os.path.join(HERE, script), "--namespace", "ns",
                        "--prom", prom, "--start", "1000", "--end", "4600", "--json", out, *extra],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == rc, f"{script} {extra}: rc={r.returncode}, want {rc}\n{r.stdout}\n{r.stderr}"
    return json.load(open(out))


def transfers(pods):
    """{pod: (transfers, GB/s per transfer)} -> the four series transport_gate.py reads."""
    return {"vllm:nixl_xfer_time_seconds_count": {p: n for p, (n, _) in pods.items()},
            "vllm:nixl_xfer_time_seconds_sum": {p: n * 0.1 for p, (n, _) in pods.items()},
            "vllm:nixl_bytes_transferred_sum": {p: n * 0.1 * g * 1e9 for p, (n, g) in pods.items()},
            "vllm:nixl_num_failed_transfers_total": {p: 0 for p in pods}}


def itl(pods):
    """{pod: (tokens, mean ITL in ms)} -> the two series gpu_gate.py reads."""
    return {"vllm:inter_token_latency_seconds_count": {p: n for p, (n, _) in pods.items()},
            "vllm:inter_token_latency_seconds_sum": {p: n * ms / 1000 for p, (n, ms) in pods.items()}}


def check_gates():
    srv = http.server.HTTPServer(("127.0.0.1", 0), GateProm)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    prom = f"http://127.0.0.1:{srv.server_port}"
    T = "transport_gate.py"

    healthy = {"d-a": (1000, 8.6), "d-b": (1800, 8.9), "d-c": (1900, 8.3)}
    res = gate(prom, T, transfers(healthy))
    assert res["verdict"] == "PASS" and [p["gbps"] for p in res["pods"]] == [8.6, 8.9, 8.3], res
    # the run's window, the namespace and the decode-pod selector are in every query
    assert all('namespace="ns",pod=~".*-decode-.*"' in q and "[3600s]" in q for q in GateProm.queries), \
        GateProm.queries
    # one pod on a broken path fails the run
    res = gate(prom, T, transfers(dict(healthy, **{"d-c": (978, 0.52)})), rc=1)
    assert res["verdict"] == "FAIL" and res["fail"] == ["d-c"], res
    assert gate(prom, T, transfers(dict(healthy, **{"d-c": (978, 2.5)})), "--min-gbps", "3", rc=1)["fail"] == ["d-c"]
    # too few transfers: skipped, not failed; no pod judged is no verdict, not a pass
    res = gate(prom, T, transfers(dict(healthy, **{"d-c": (3, 0.1)})))
    assert res["verdict"] == "PASS" and "skipped" in res["pods"][2], res
    assert gate(prom, T, transfers({"d-a": (3, 0.1)}), rc=3)["verdict"] == "NO VERDICT"
    assert gate(prom, T, {}, rc=3)["pods"] == []
    # failed transfers are reported, not gated
    v = transfers(healthy)
    v["vllm:nixl_num_failed_transfers_total"]["d-b"] = 4
    res = gate(prom, T, v)
    assert res["verdict"] == "PASS" and res["pods"][1]["failed"] == 4, res

    G = "gpu_gate.py"
    pool = {"d-a": (50000, 22.5), "d-b": (50000, 23.0), "d-c": (50000, 22.6), "d-d": (50000, 22.8)}
    res = gate(prom, G, itl(pool))
    assert res["verdict"] == "PASS" and res["itl_judged"] and not res["clock_checked"], res
    assert all('namespace="ns",pod=~".*-decode-.*"' in q and "[3600s]" in q for q in GateProm.queries)
    # a pod at 2 x the others' median fails
    res = gate(prom, G, itl(dict(pool, **{"d-a": (50000, 47.4)})), rc=1)
    assert res["fail"] == ["itl:d-a"] and res["itl"][0]["ratio"] == 2.08, res
    # a pool of two still shows the slow pod (against the other pod, not the pool's median)
    res = gate(prom, G, itl({"d-a": (50000, 29.8), "d-b": (50000, 14.8)}), rc=1)
    assert res["fail"] == ["itl:d-a"], res
    # too few tokens: skipped, not failed; fewer than two judged pods is no verdict
    res = gate(prom, G, itl(dict(pool, **{"d-a": (500, 47.4)})))
    assert res["verdict"] == "PASS" and "skipped" in res["itl"][0], res
    assert gate(prom, G, itl({"d-a": (50000, 22.0), "d-b": (500, 47.4)}), rc=3)["verdict"] == "NO VERDICT"

    # --clock: a GPU under the floor fails; a pod that is not Ready is not read
    ok = [{"name": "pd-prefill-0", "mhz": [1980, 1980]}, {"name": "pd-decode-0", "mhz": [1980, 1980]},
          {"name": "epp-0", "mhz": [300]}, {"name": "pd-decode-1", "ready": "False", "mhz": [495, 1980]}]
    res = gate(prom, G, itl(pool), "--clock", pods=ok)
    assert res["verdict"] == "PASS" and len(res["clocks"]) == 4, res
    slow = ok + [{"name": "pd-decode-2", "mhz": [1980, 495]}]
    res = gate(prom, G, itl(pool), "--clock", pods=slow, rc=1)
    assert res["fail"] == ["clock:pd-decode-2:gpu1=495"], res
    # the clock check alone gives a verdict when the ITL check cannot
    assert gate(prom, G, {}, "--clock", pods=ok)["verdict"] == "PASS"
    srv.shutdown()


if __name__ == "__main__":
    check_arm()
    check_trigger_series()
    check_stage_table()
    check_gates()
    print("ok")

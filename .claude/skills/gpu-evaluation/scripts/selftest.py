#!/usr/bin/env python3
"""Self-check with no cluster: drive arm.sh through a stub kubectl,
trigger_series.py through a stub Prometheus, and stage_table.py on a mock
llm-d-benchmark run, for a Deployment target and a DisaggregatedSetRoleScaler
target. Exit 0 on success.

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


if __name__ == "__main__":
    check_arm()
    check_trigger_series()
    check_stage_table()
    print("ok")

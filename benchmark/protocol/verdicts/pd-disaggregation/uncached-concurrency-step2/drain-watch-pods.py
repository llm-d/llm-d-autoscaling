"""Poll the namespace's model-server pods every 2 s; one CSV line per pod per change.

    watch_pods.py CONTEXT NAMESPACE OUT.csv
Columns: t_epoch,pod,role,phase,ready,deleting,containers (name=state;...). A pod's last line is
followed by a 'gone' line when it disappears.
"""
import csv, json, subprocess, sys, time
ctx, ns, out = sys.argv[1:4]
last, seen = {}, set()
f = open(out, "w", buffering=1); w = csv.writer(f)
w.writerow(["t_epoch", "pod", "role", "phase", "ready", "deleting", "containers"])
while True:
    try:
        r = subprocess.run(["kubectl", "--context", ctx, "-n", ns, "get", "pods", "-l", "llm-d.ai/role", "-o", "json"],
                           capture_output=True, text=True, timeout=20)
        items = json.loads(r.stdout)["items"]
    except Exception:  # noqa: BLE001
        time.sleep(2); continue
    now, cur = time.time(), set()
    for p in items:
        n = p["metadata"]["name"]; cur.add(n)
        ready = any(c["type"] == "Ready" and c["status"] == "True" for c in p.get("status", {}).get("conditions", []))
        cs = ";".join(f'{c["name"]}={next(iter(c.get("state", {"?": 0})))}' for c in
                      p.get("status", {}).get("initContainerStatuses", []) + p.get("status", {}).get("containerStatuses", []))
        row = (p["metadata"]["labels"].get("llm-d.ai/role", ""), p["status"].get("phase", ""), ready,
               p["metadata"].get("deletionTimestamp", ""), cs)
        if last.get(n) != row:
            w.writerow([f"{now:.1f}", n, *row]); last[n] = row
    for n in seen - cur:
        w.writerow([f"{now:.1f}", n, "", "gone", "", "", ""]); last.pop(n, None)
    seen = cur
    time.sleep(2)

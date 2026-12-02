#!/usr/bin/env python3
"""Export what the autoscaler read during a run, from Prometheus.

Range-queries each Prometheus trigger of a ScaledObject, exactly as the live
object states it, over a run's window, plus the Ready and requested replicas of
its target from kube-state-metrics. Writes one Prometheus API response body per
series, the format the load-vs-supply skill takes with --trigger and
--replicas-json.

    trigger_series.py --scaledobject scaledobject.json --prom URL \
        --start EPOCH --end EPOCH --out DIR [--step 15] [--insecure] [--target target.json]

scaledobject.json is `kubectl get scaledobject <name> -o json`. The bearer
token, when Prometheus needs one, is read from $PROM_TOKEN. Standard library only.

A DisaggregatedSetRoleScaler target has no kube-state-metrics series of its
own. Give --target, `kubectl get disaggregatedsetrolescaler <name> -o json`:
its .status.selector names the DisaggregatedSet and the role. Each revision of
the role is a LeaderWorkerSet named <set>-<index>-<revision>-<role>; with
groupIdentity: Hash its leaders run under a Deployment of that name at any
group size (with workers, a leader is Ready only once its group is), so the
replica series are summed over those Deployments, and a rollout's revisions
count as one pool. The files are named replicas-ready-<role>.json and
replicas-spec-<role>.json, so the roles of one DisaggregatedSet share --out.
With groupIdentity: Ordinal (the LeaderWorkerSet default) the leaders run
under a StatefulSet instead, which this does not query: the series come out
empty, and this says so. A sub-role's scaler is refused.
"""

import argparse
import json
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request


def range_query(prom, query, start, end, step, insecure):
    url = prom.rstrip("/") + "/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": query, "start": start, "end": end, "step": step})
    req = urllib.request.Request(url)
    token = os.environ.get("PROM_TOKEN")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    ctx = ssl._create_unverified_context() if insecure else None
    with urllib.request.urlopen(req, context=ctx, timeout=120) as resp:
        body = json.load(resp)
    if body.get("status") != "success":
        raise RuntimeError(f"query failed: {body.get('error')}: {query}")
    return body


def safe_name(name):
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "trigger"


def role_deployments(target_json):
    """A DisaggregatedSetRoleScaler -> (role, PromQL regex of the role's Deployment names)."""
    with open(target_json) as f:
        sel = dict(kv.split("=", 1) for kv in
                   (json.load(f).get("status") or {}).get("selector", "").split(",") if "=" in kv)
    ds, role = sel.get("disaggregatedset.x-k8s.io/name"), sel.get("disaggregatedset.x-k8s.io/role")
    if not ds or not role:
        sys.exit(f"{target_json}: no disaggregatedset.x-k8s.io/name and /role in .status.selector")
    if any(k.endswith("/subrole") for k in sel):
        sys.exit(f"{target_json}: a sub-role's scaler; its pods are not a Deployment of their own "
                 "and summing the parent role's would count the other sub-roles too")
    esc = [x.replace(".", "\\\\.") for x in (ds, role)]  # DNS names: only "." is special in RE2
    return role, f"{esc[0]}-[0-9]+-[0-9a-f]{{8}}-{esc[1]}"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scaledobject", required=True)
    ap.add_argument("--prom", required=True, help="Prometheus or Thanos Querier base URL")
    ap.add_argument("--start", required=True, type=float, help="run start, epoch seconds")
    ap.add_argument("--end", required=True, type=float, help="run end, epoch seconds")
    ap.add_argument("--step", default=15, type=int, help="seconds (default 15)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification")
    ap.add_argument("--target", help="the scale target as JSON (a DisaggregatedSetRoleScaler)")
    a = ap.parse_args()

    with open(a.scaledobject) as f:
        so = json.load(f)
    ns = so["metadata"]["namespace"]
    target = so["spec"]["scaleTargetRef"]
    kind = target.get("kind", "Deployment")
    os.makedirs(a.out, exist_ok=True)

    series = []
    for i, trig in enumerate(so["spec"].get("triggers", [])):
        name = trig.get("name") or f"s{i}-{trig.get('type')}"
        if trig.get("type") != "prometheus":
            print(f"skip {name}: type {trig.get('type')} is not a Prometheus trigger",
                  file=sys.stderr)
            continue
        series.append((safe_name(name), trig["metadata"]["query"]))

    if kind == "DisaggregatedSetRoleScaler":
        if not a.target:
            sys.exit("a DisaggregatedSetRoleScaler target needs --target "
                     f"(kubectl get disaggregatedsetrolescaler {target['name']} -o json)")
        role, names = role_deployments(a.target)
        sel = f'namespace="{ns}",deployment=~"{names}"'
        # max by deployment: one value per Deployment even if two kube-state-metrics replicas export it
        for name, metric in ((f"replicas-ready-{role}", "kube_deployment_status_replicas_ready"),
                             (f"replicas-spec-{role}", "kube_deployment_spec_replicas")):
            series.append((name, f"sum(max by (deployment) ({metric}{{{sel}}}))"))
    else:
        obj = "statefulset" if kind == "StatefulSet" else "deployment"
        sel = f'namespace="{ns}",{obj}="{target["name"]}"'
        series.append(("replicas-ready", f"kube_{obj}_status_replicas_ready{{{sel}}}"))
        series.append(("replicas-spec", f"kube_{obj}_spec_replicas{{{sel}}}"))

    failed = 0
    for name, query in series:
        try:
            body = range_query(a.prom, query, a.start, a.end, a.step, a.insecure)
        except Exception as e:  # report every series, then fail
            print(f"FAIL {name}: {e}", file=sys.stderr)
            failed += 1
            continue
        path = os.path.join(a.out, name + ".json")
        with open(path, "w") as f:
            json.dump(body, f)
        result = body["data"]["result"]
        points = sum(len(r.get("values", [])) for r in result)
        nonzero = sum(1 for r in result for _, v in r.get("values", []) if float(v) != 0)
        print(f"{path}: {len(result)} series, {points} points, {nonzero} non-zero")
        if not result:
            print(f"WARN {name}: empty result", file=sys.stderr)
            if kind == "DisaggregatedSetRoleScaler" and name.startswith("replicas-"):
                print(f"WARN {name}: no Deployment of this role in the window. A role with "
                      "groupIdentity: Ordinal runs its leaders under a StatefulSet, which this does "
                      "not query; do not report replica-seconds from this file", file=sys.stderr)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

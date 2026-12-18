#!/usr/bin/env python3
"""Gate a run on GPU health (benchmark/protocol/5-gpu-evaluation.md §5.5).

    gpu_gate.py --namespace NS --prom URL --start EPOCH --end EPOCH \
        [--decode-pods REGEX] [--max-itl-ratio 1.5] [--min-tokens 1000] [--insecure]
        [--clock [--serving-pods REGEX] [--container NAME] [--min-mhz 1000]] [--json FILE]

1. Inter-token latency, from Prometheus: each decode pod's mean over the run's
   window, `increase(vllm:inter_token_latency_seconds_sum[W]) / increase(..._count[W])`,
   for the pods matching --decode-pods (a PromQL regex on the `pod` label) that
   produced at least --min-tokens tokens. A pod fails when its mean is more
   than --max-itl-ratio times the median of the other judged pods. The other
   pods, not the whole pool, so that a pool of two still shows a slow pod.
   Fewer than two judged pods: no verdict from this check.
2. SM clock, live, with --clock: `nvidia-smi --query-gpu=index,clocks.sm` in
   every Ready pod whose name matches --serving-pods (a Python regex); a GPU
   under --min-mhz fails. Off by default: a GPU may downclock when idle, so
   read it while the pods are loaded, or on a plant whose idle GPUs hold
   their clock. Check 1 is the one that reads the run itself.

A uniformly slow pool passes check 1; check 2 or the knee shows it.

Exit 0 PASS, 1 FAIL, 3 no verdict (a query failed, or neither check judged
anything). The bearer token, when Prometheus needs one, is read from
$PROM_TOKEN; KUBECTL may carry --context, e.g. KUBECTL="kubectl --context foo".
Standard library only.
"""

import argparse
import json
import os
import re
import shlex
import ssl
import statistics
import subprocess
import sys
import urllib.parse
import urllib.request


def instant_query(prom, query, at, insecure):
    """A PromQL instant query at time `at` -> {pod: value}; NaN and Inf dropped."""
    url = prom.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": query, "time": at})
    req = urllib.request.Request(url)
    token = os.environ.get("PROM_TOKEN")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    ctx = ssl._create_unverified_context() if insecure else None
    with urllib.request.urlopen(req, context=ctx, timeout=120) as resp:
        body = json.load(resp)
    if body.get("status") != "success":
        raise RuntimeError(f"query failed: {body.get('error')}: {query}")
    out = {}
    for r in body["data"]["result"]:
        v = float(r["value"][1])
        if v == v and abs(v) != float("inf"):
            out[r["metric"].get("pod", "")] = v
    return out


def itl_check(a):
    window = max(60, int(a.end - a.start))
    sel = f'namespace="{a.namespace}",pod=~"{a.decode_pods}"'
    s, n = (instant_query(a.prom, f"sum by (pod) (increase(vllm:inter_token_latency_seconds_{x}"
                                  f"{{{sel}}}[{window}s]))", a.end, a.insecure) for x in ("sum", "count"))
    rows, itl = [], {}
    for pod in sorted(n):
        row = {"pod": pod, "tokens": round(n[pod])}
        if n[pod] < a.min_tokens or pod not in s:
            row["skipped"] = f"fewer than {a.min_tokens} tokens"
        else:
            itl[pod] = s[pod] / n[pod]
            row["itl_ms"] = round(itl[pod] * 1000, 1)
        rows.append(row)
    fail = []
    if len(itl) >= 2:
        for row in rows:
            if "itl_ms" not in row:
                continue
            others = statistics.median(v for p, v in itl.items() if p != row["pod"])
            row["others_median_ms"] = round(others * 1000, 1)
            row["ratio"] = round(itl[row["pod"]] / others, 2)
            if itl[row["pod"]] > a.max_itl_ratio * others:
                fail.append(f"itl:{row['pod']}")
    return rows, fail, len(itl) >= 2


def clock_check(a):
    k = shlex.split(os.environ.get("KUBECTL", "kubectl"))
    pods = json.loads(subprocess.run(k + ["-n", a.namespace, "get", "pods", "-o", "json"],
                                     capture_output=True, text=True, check=True).stdout)["items"]
    rx = re.compile(a.serving_pods)
    clocks, fail, unread = [], [], []
    for p in pods:
        name = p["metadata"]["name"]
        ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in (p.get("status") or {}).get("conditions", []))
        if not rx.search(name) or not ready or p["metadata"].get("deletionTimestamp"):
            continue
        cmd = k + ["-n", a.namespace, "exec", name] + (["-c", a.container] if a.container else []) + \
            ["--", "nvidia-smi", "--query-gpu=index,clocks.sm", "--format=csv,noheader,nounits"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        lines = [x for x in r.stdout.strip().splitlines() if x.strip()]
        if r.returncode != 0 or not lines:
            unread.append(name)
            continue
        for line in lines:
            idx, _, mhz = (x.strip() for x in line.partition(","))
            if not mhz.isdigit():  # e.g. "[N/A]"
                unread.append(f"{name}/gpu{idx}")
                continue
            clocks.append({"pod": name, "gpu": idx, "mhz": int(mhz)})
            if int(mhz) < a.min_mhz:
                fail.append(f"clock:{name}:gpu{idx}={mhz}")
    return clocks, fail, unread


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--prom", required=True, help="Prometheus or Thanos Querier base URL")
    ap.add_argument("--start", required=True, type=float, help="run start, epoch seconds")
    ap.add_argument("--end", required=True, type=float, help="run end, epoch seconds")
    ap.add_argument("--decode-pods", default=".*-decode-.*",
                    help="PromQL regex on the pod label: the pods that generate tokens "
                         "(default .*-decode-.*)")
    ap.add_argument("--max-itl-ratio", default=1.5, type=float,
                    help="against the median of the other decode pods (default 1.5)")
    ap.add_argument("--min-tokens", default=1000, type=int,
                    help="fewer tokens than this and a pod is skipped (default 1000)")
    ap.add_argument("--clock", action="store_true", help="also read every serving GPU's SM clock")
    ap.add_argument("--serving-pods", default="-(prefill|decode)-",
                    help="Python regex on pod names, for --clock (default -(prefill|decode)-)")
    ap.add_argument("--container", help="the container with nvidia-smi (default: the pod's default)")
    ap.add_argument("--min-mhz", default=1000, type=int, help="SM clock floor (default 1000)")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification")
    ap.add_argument("--json", help="write the result here")
    a = ap.parse_args()

    try:
        itl, fail, itl_judged = itl_check(a)
    except Exception as e:
        print(f"GPU NO VERDICT: {e}", file=sys.stderr)
        sys.exit(3)
    clocks, unread = [], []
    if a.clock:
        try:
            clocks, cfail, unread = clock_check(a)
            fail += cfail
        except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as e:
            unread = [f"listing pods failed: {e}"]
    judged = itl_judged or bool(clocks)
    verdict = "FAIL" if fail else ("PASS" if judged else "NO VERDICT")
    result = {"gate": "gpu", "verdict": verdict, "namespace": a.namespace,
              "start": a.start, "end": a.end, "max_itl_ratio": a.max_itl_ratio,
              "min_tokens": a.min_tokens, "itl": itl, "itl_judged": itl_judged,
              "clock_checked": a.clock, "min_mhz": a.min_mhz, "clocks": clocks,
              "clock_unread": unread, "fail": fail}
    if a.json:
        with open(a.json, "w") as f:
            json.dump(result, f, indent=1)

    for r in itl:
        if "skipped" in r:
            print(f"  ITL {r['pod']}: {r['tokens']} tokens, skipped ({r['skipped']})")
        elif "ratio" in r:
            mark = "  SLOW" if f"itl:{r['pod']}" in fail else ""
            print(f"  ITL {r['pod']}: {r['itl_ms']} ms, {r['ratio']} x the others' median "
                  f"({r['others_median_ms']} ms){mark}")
        else:
            print(f"  ITL {r['pod']}: {r['itl_ms']} ms (no other pod to compare with)")
    if a.clock:
        print("  clocks:", " ".join(f"{c['pod']}/{c['gpu']}={c['mhz']}" for c in clocks) or "none read")
        for name in unread:
            print(f"WARN {name}: no clock read", file=sys.stderr)
    print("GPU", verdict + (" " + ",".join(fail) if fail else ""))
    sys.exit(1 if fail else (0 if judged else 3))


if __name__ == "__main__":
    main()

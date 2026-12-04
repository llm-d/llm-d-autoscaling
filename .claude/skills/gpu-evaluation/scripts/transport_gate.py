#!/usr/bin/env python3
"""Gate a run on KV-cache transport: every decode pod that pulled KV during the
run pulled it at a healthy rate (benchmark/protocol/5-gpu-evaluation.md §5.5).

    transport_gate.py --namespace NS --prom URL --start EPOCH --end EPOCH \
        [--decode-pods REGEX] [--min-gbps 2] [--min-transfers 5] [--insecure] [--json FILE]

For each pod matching --decode-pods (a PromQL regex on the `pod` label), over
the run's window: transfers (`vllm:nixl_xfer_time_seconds_count`), the time
they took (`_sum`), the bytes they moved (`vllm:nixl_bytes_transferred_sum`),
and failed transfers (`vllm:nixl_num_failed_transfers_total`). A pod's rate is
bytes / transfer time, in GB/s per transfer. A pod with fewer than
--min-transfers transfers is skipped: it says nothing about its path.

Exit 0 PASS (every judged pod at --min-gbps or more), 1 FAIL (a pod below it),
3 no verdict (a query failed, or no pod had enough transfers: a P/D run with
no transfers is not a pass). Failed transfers are reported, not gated.

Metric names as vLLM's NIXL connector defines them
(vllm/distributed/kv_transfer/kv_connector/v1/nixl/stats.py). The bearer
token, when Prometheus needs one, is read from $PROM_TOKEN. Standard library only.
"""

import argparse
import json
import os
import ssl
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


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--prom", required=True, help="Prometheus or Thanos Querier base URL")
    ap.add_argument("--start", required=True, type=float, help="run start, epoch seconds")
    ap.add_argument("--end", required=True, type=float, help="run end, epoch seconds")
    ap.add_argument("--decode-pods", default=".*-decode-.*",
                    help="PromQL regex on the pod label (default .*-decode-.*)")
    ap.add_argument("--min-gbps", default=2.0, type=float, help="GB/s per transfer (default 2)")
    ap.add_argument("--min-transfers", default=5, type=int,
                    help="fewer transfers than this and a pod is skipped (default 5)")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification")
    ap.add_argument("--json", help="write the result here")
    a = ap.parse_args()

    window = max(60, int(a.end - a.start))
    sel = f'namespace="{a.namespace}",pod=~"{a.decode_pods}"'

    def by_pod(metric):
        return instant_query(a.prom, f"sum by (pod) (increase({metric}{{{sel}}}[{window}s]))",
                             a.end, a.insecure)

    try:
        count = by_pod("vllm:nixl_xfer_time_seconds_count")
        seconds = by_pod("vllm:nixl_xfer_time_seconds_sum")
        nbytes = by_pod("vllm:nixl_bytes_transferred_sum")
        failed = by_pod("vllm:nixl_num_failed_transfers_total")
    except Exception as e:
        print(f"TRANSPORT NO VERDICT: {e}", file=sys.stderr)
        sys.exit(3)

    pods, fail = [], []
    for pod in sorted(set(count) | set(failed)):  # a pod whose every transfer failed has no count
        row = {"pod": pod, "transfers": round(count.get(pod, 0)),
               "failed": round(failed[pod]) if pod in failed else None}
        if count.get(pod, 0) < a.min_transfers or seconds.get(pod, 0) <= 0:
            row["skipped"] = f"fewer than {a.min_transfers} transfers"
        else:
            row["gbps"] = round(nbytes.get(pod, 0) / seconds[pod] / 1e9, 2)
            row["mean_s"] = round(seconds[pod] / count[pod], 3)
            if row["gbps"] < a.min_gbps:
                fail.append(pod)
        pods.append(row)

    judged = [p for p in pods if "gbps" in p]
    verdict = "FAIL" if fail else ("PASS" if judged else "NO VERDICT")
    result = {"gate": "transport", "verdict": verdict, "namespace": a.namespace,
              "start": a.start, "end": a.end, "min_gbps": a.min_gbps,
              "min_transfers": a.min_transfers, "pods": pods, "fail": fail,
              "failed_transfers_exported": bool(failed)}
    if a.json:
        with open(a.json, "w") as f:
            json.dump(result, f, indent=1)

    for p in pods:
        f_ = "failed n/a" if p["failed"] is None else f"{p['failed']} failed"
        if "gbps" in p:
            mark = "  SLOW" if p["pod"] in fail else ""
            print(f"  {p['pod']}: {p['transfers']} transfers, {p['gbps']} GB/s, "
                  f"{p['mean_s']} s each, {f_}{mark}")
        else:
            print(f"  {p['pod']}: {p['transfers']} transfers, skipped ({p['skipped']})")
        if p["failed"]:
            print(f"WARN {p['pod']}: {p['failed']} failed transfers", file=sys.stderr)
    if not failed:
        print("WARN vllm:nixl_num_failed_transfers_total: no series; failed transfers unknown",
              file=sys.stderr)
    print("TRANSPORT", verdict + (" " + ",".join(fail) if fail else ""))
    sys.exit(1 if fail else (0 if judged else 3))


if __name__ == "__main__":
    main()

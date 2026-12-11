#!/usr/bin/env python3
"""Replay a frozen public BLIS substitute trial and check its evidence digest."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

HERE = Path(__file__).resolve().parent
SAMPLE = re.compile(
    r"decode-research t=(\d+) ready=(\d+) loading=(\d+) running=(\d+) "
    r"inflight=(\d+) waiting=(\d+) kv=([0-9.]+)"
)


def main():
    design = json.loads((HERE / "frozen.json").read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("case", choices=sorted(design["replay_sha256"]))
    args = parser.parse_args()
    workload, arm = args.case.split("/")
    output = args.output / workload / arm
    output.mkdir(parents=True, exist_ok=False)
    workload_path = output / "workload.json"
    policy_path = output / "policy.json"
    workload_path.write_text(json.dumps(design["workloads"][workload]))
    policy_path.write_text(json.dumps(design["policies"][arm]))

    with (output / "result.json").open("w+") as results, (output / "controller.log").open("w+") as log:
        subprocess.run([
            str(args.binary.resolve()), "run", "--scenario", "qwen3-14b-h100.yaml",
            "--scenarios", str(HERE), "--policy-config", str(policy_path),
            "--workload-spec", str(workload_path), "--num-instances", "1",
            "--seed", "149", "--horizon", str(design["horizon_seconds"] * 10**6),
            "--num-requests", "50000", "--timeout", str(design["deadline_seconds"]),
            "--slo-ttft", "standard=2s", "--slo-itl", "standard=50ms", "--log", "info",
            "--server-series-interval-s", "15",
        ], stdout=results, stderr=log, check=True)
        results.seek(0)
        log.seek(0)
        requests = json.load(results)["request_rows"]
        samples = [list(map(float, match)) for match in SAMPLE.findall(log.read())]

    payload = json.dumps([requests, samples], sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != design["replay_sha256"][args.case]:
        raise SystemExit(f"{args.case}: request ledger or controller digest mismatch ({digest})")
    print(f"{args.case}: {len(requests)} offers and {len(samples)} controller samples matched")


if __name__ == "__main__":
    main()

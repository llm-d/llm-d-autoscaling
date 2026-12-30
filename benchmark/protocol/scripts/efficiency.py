#!/usr/bin/env python3
"""Efficiency η of one run of the evaluation run set against the oracle (step 6).

    efficiency.py score <run dir> --run NAME --plant step3|step5 --objective X \\
        --pool index=INDEX.json,gpus=G[,role=ROLE] [--pool ...] \\
        [--trace RUN.csv] [--json OUT]
    efficiency.py compare STEP3.json STEP5.json ...

`score` reads a run directory that steps 3 and 5 commit (run-set.md §3): per pool,
load-vs-supply[-ROLE].csv (Ready and requested replicas) and stages[-ROLE].json
(sent and A per stage, from stage_table.py), and the run's schedule and μ_SLO
from gen_load.py's index (index-<role>.json for a P/D role with its own
capacities). The definitions are benchmark/protocol/6-efficiency.md §6.2:

    R*(t)  = max(1, ceil(q / μ_SLO(mix)))      the stage's need, for the stage t is in
    Cost*  = Σ_pools g ∫ R*(t) dt
    Cost   = Σ_pools g ∫ max(requested(t), Ready(t)) dt
    A      = requests sent that met the SLO / requests sent
    η      = min(1, A/X) · Cost*/Cost,   η_capped = min(1, A/X) · Cost*/max(Cost, Cost*)

and the waste split of Cost − Cost* (§6.3), on a 1 s grid over the schedule:
surplus Ready (of which the minReplicaCount floor), starting (held, not Ready,
above the need), and below the need: cold-start lag (requested, not Ready), not
requested, and above maxReplicaCount. The identity
Cost − Cost* = surplus + starting − not requested holds to rounding.

Each stage is also split at its settling time (§6.6): the last change of
requested or Ready replicas in any pool within the stage, plus --settle seconds.
Before it is the stage's load change: its length, GPU-s held above the need,
GPU-s Ready below the need, and A. After it is the settled window: held against
the need, A, and η there. A settled window shorter than --min-settled seconds,
or holding no whole attainment bin, is not settled. A per window is the mean of
the figure's attainment bins (by send time) inside it; the rate is constant
within a stage, so each bin holds about the same number of requests.
A settled window with A < X kept its replicas but not its service: the
backlog of the load change may still be draining.

`compare` prints the step 3 and step 5 scores of the same runs side by side.
Standard library only.
"""

import argparse
import bisect
import csv
import glob
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from stage_table import first_offset  # noqa: E402

SENSITIVITY = (0.9, 1.1)        # μ_SLO scaled by these for the η range
RUNS = ["stair", "mixshift", "overload-under", "overload-over", "bootstrap", "bursty", "short-spikes",
        "scale-down", "baseline"]


def pool_spec(s):
    d = dict(kv.split("=", 1) for kv in s.split(","))
    if "index" not in d:
        raise argparse.ArgumentTypeError("--pool needs index=PATH")
    return {"index": d["index"], "gpus": float(d.get("gpus", 1)), "role": d.get("role")}


def series(path):
    out = {}
    with open(path) as f:
        for r in csv.DictReader(f):
            if r["series"] in ("ready", "requested", "attainment"):
                out.setdefault(r["series"], []).append((float(r["t_s"]), float(r["value"])))
    return {k: tuple(map(list, zip(*sorted(v)))) for k, v in out.items()}


def at(ser, t):
    """Value of a step series at t: its last sample at or before t (0 before the first)."""
    i = bisect.bisect_right(ser[0], t)
    return ser[1][i - 1] if i else 0


def shift_of(run_dir, stages, trace):
    """Offset b of the schedule is t = b + shift on the run's clock (stage_table.py)."""
    if "shift_s" in stages:
        return stages["shift_s"], "stages.json"
    if trace:
        o, src = first_offset(run_dir, trace)
        return 1.0 - o, src
    meta = glob.glob(os.path.join(run_dir, "blis-run.json"))
    if meta:
        return 1.0 - json.load(open(meta[0]))["first_arrival_s"], "blis-run.json"
    return 1.0, "assumed: first request at offset 0 (error under one inter-arrival gap)"


def need(rate, mu):
    # as stage_table.py: gen_load.py rounds rates to 4 decimals, so 3 x μ needs 3, not 4
    return max(1, math.ceil(rate / mu - 1e-4)) if mu else 1


def mu_of(inputs, mix):
    return inputs["mu_blend"] if "," in mix else inputs["mu"].get(mix)


def score_pool(run_dir, run, pool, trace):
    sfx = f"-{pool['role']}" if pool["role"] else ""
    index = json.load(open(pool["index"]))
    entry = index.get(run) or sys.exit(f"no run {run} in {pool['index']}")
    if run == "baseline" and "phases" not in entry:
        entry = index["mixshift"]       # run 6 replays run 3's load
    inputs = index["inputs"]
    phases = entry["phases"]
    if not all(ph.get("mix") for ph in phases):
        sys.exit(f"{run}: a phase has no mix (the agentic run): its load has no μ_SLO, so no oracle")
    stages = json.load(open(os.path.join(run_dir, f"stages{sfx}.json")))
    ser = series(os.path.join(run_dir, f"load-vs-supply{sfx}.csv"))
    ready = ser.get("ready") or sys.exit(f"no ready series in load-vs-supply{sfx}.csv")
    spec = ser.get("requested")
    shift, src = shift_of(run_dir, stages, trace)
    g, cap, floor = pool["gpus"], inputs.get("max_replicas"), inputs.get("min_replicas") or 0
    notes = [f"schedule aligned by {src}"]
    if not spec:
        notes.append("no requested series: Cost counts Ready pods only, and starting pods are not seen")

    keys = ("cost", "cost_star", "surplus", "floor", "starting", "under_cold", "under_unrequested",
            "under_cap", "requested_s")
    tot = dict.fromkeys(keys, 0.0)
    sens = {f: 0.0 for f in SENSITIVITY}
    rows, b = [], 0.0
    for k, ph in enumerate(phases):
        mu = mu_of(inputs, ph["mix"])
        rs = need(ph["rate"], mu)
        acc = dict.fromkeys(keys, 0.0)
        rmin = rmax = None
        for i in range(int(round(ph["seconds"]))):
            t = b + shift + i + 0.5
            rd = at(ready, t)
            rq = at(spec, t) if spec else rd
            held = max(rq, rd)
            rmin = rd if rmin is None else min(rmin, rd)
            rmax = rd if rmax is None else max(rmax, rd)
            acc["cost"] += held
            acc["cost_star"] += rs
            acc["surplus"] += max(0, rd - rs)
            acc["floor"] += max(0, min(rd, floor) - rs)
            acc["starting"] += max(0, held - max(rd, rs))
            acc["under_cold"] += max(0, min(rs, held) - rd)
            acc["under_unrequested"] += max(0, rs - held)
            acc["under_cap"] += max(0, rs - max(held, cap)) if cap else 0
            acc["requested_s"] += rq
        for f in SENSITIVITY:
            sens[f] += need(ph["rate"], mu * f if mu else None) * ph["seconds"] * g
        b += ph["seconds"]
        acc = {key: v * g for key, v in acc.items()}
        for key in keys:
            tot[key] += acc[key]
        st = stages["rows"][k] if k < len(stages["rows"]) else {}
        rows.append({"stage": k + 1, "seconds": ph["seconds"], "rate": ph["rate"], "mix": ph["mix"],
                     "mu": mu, "need": rs, "ready": [rmin, rmax], "A": st.get("A"),
                     "sent": st.get("sent"), **{key: acc[key] for key in keys if key != "requested_s"}})
    reported = sum(r.get("requested_replica_s") or 0 for r in stages["rows"]) * g
    if spec and reported and abs(tot["requested_s"] - reported) > 0.01 * reported:
        notes.append(f"requested GPU-s {tot['requested_s']:,.0f} here against {reported:,.0f} in "
                     f"stages{sfx}.json: the alignment differs, check --trace")
    over = [r["stage"] for r in rows if cap and r["need"] > cap]
    bounds, b = [], 0.0
    for ph in phases:
        bounds.append((b + shift, b + ph["seconds"] + shift))
        b += ph["seconds"]
    return {"role": pool["role"], "gpus_per_replica": g, "max_replicas": cap, "min_replicas": floor,
            "index": pool["index"], "totals": tot, "cost_star_sensitivity": sens,
            "stages_over_cap": over, "rows": rows, "stages": stages, "notes": notes,
            "_ready": ready, "_spec": spec, "_attainment": ser.get("attainment"), "_bounds": bounds}


def last_change(ser, lo, hi):
    """Time of the last change of a step series within (lo, hi), or None."""
    ts, vs = ser
    t = None
    for i in range(bisect.bisect_right(ts, lo), bisect.bisect_left(ts, hi)):
        if i and vs[i] != vs[i - 1]:
            t = ts[i]
    return t


def mean_attainment(att, lo, hi):
    """Mean of the attainment bins wholly inside [lo, hi), or None."""
    ts, vs = att
    half = (ts[1] - ts[0]) / 2 if len(ts) > 1 else 15.0
    v = [x for t, x in zip(ts, vs) if t - half >= lo and t + half <= hi]
    return sum(v) / len(v) if v else None


def settle(pools, X, margin, min_len):
    """Per stage: the load change before the settling time and the settled window after it."""
    att = pools[0]["_attainment"]
    out = []
    for k, (lo, hi) in enumerate(pools[0]["_bounds"]):
        tc = [t for p in pools for ser in (p["_ready"], p["_spec"]) if ser
              for t in [last_change(ser, lo, hi)] if t is not None]
        start = min(hi, max(tc) + margin) if tc else lo
        need_g = sum(p["gpus_per_replica"] * p["rows"][k]["need"] for p in pools)

        def held(t):
            return sum(p["gpus_per_replica"] * max(at(p["_spec"], t) if p["_spec"] else 0, at(p["_ready"], t))
                       for p in pools)

        over = under = 0.0
        for i in range(int(start - lo)):
            t = lo + i + 0.5
            over += max(0.0, held(t) - need_g)
            under += sum(p["gpus_per_replica"] * max(0, p["rows"][k]["need"] - at(p["_ready"], t)) for p in pools)
        row = {"stage": k + 1, "need_gpus": need_g, "change_s": start - lo, "change_over": over,
               "change_under": under, "change_A": mean_attainment(att, lo, start) if att else None,
               "settled_s": hi - start, "settled": False}
        A = mean_attainment(att, start, hi) if att else None
        if hi - start >= min_len and A is not None:
            n = int(hi - start)
            h = sum(held(start + i + 0.5) for i in range(n)) / n
            row.update(settled=True, held_gpus=h, A=A,
                       eta=min(1.0, A / X) * need_g / max(h, need_g))
        out.append(row)
    return out


def score(a):
    pools = [score_pool(a.run_dir, a.run, p, a.trace) for p in a.pool]
    # A is per request, end to end: every pool's stages.json holds the same client records
    st = pools[0]["stages"]["rows"]
    sent = sum(r["sent"] for r in st)
    good = sum(round((r["A"] or 0) * r["sent"]) for r in st)
    errors = {}
    for r in st:
        for k, n in r["errors"].items():
            errors[k] = errors.get(k, 0) + n
    A = good / sent if sent else None
    X = a.objective
    cost = sum(p["totals"]["cost"] for p in pools)
    cost_star = sum(p["totals"]["cost_star"] for p in pools)
    af = min(1.0, A / X) if A is not None else None
    eta = af * cost_star / cost if cost else None
    eta_c = af * cost_star / max(cost, cost_star) if cost else None
    rng = sorted(af * sum(p["cost_star_sensitivity"][f] for p in pools) / max(cost, sum(
        p["cost_star_sensitivity"][f] for p in pools)) for f in SENSITIVITY)
    waste = {k: sum(p["totals"][k] for p in pools) for k in
             ("surplus", "floor", "starting", "under_cold", "under_unrequested", "under_cap")}
    residual = (cost - cost_star) - (waste["surplus"] + waste["starting"] - waste["under_unrequested"])
    flags = []
    if cost < cost_star:
        flags.append("Cost < Cost*: the run held less than the oracle; η > η_capped, rank by η_capped")
    if eta is not None and eta > 1:
        flags.append("η > 1: check μ_SLO (the oracle sizes to it)")
    for p in pools:
        if p["stages_over_cap"]:
            flags.append(f"{p['role'] or 'pool'}: the need exceeds maxReplicaCount in stage(s) "
                         f"{p['stages_over_cap']}: η there measures the cap")
    steady = settle(pools, X, a.settle, a.min_settled) if pools[0]["_attainment"] else []
    if not steady:
        flags.append("no attainment series in load-vs-supply.csv: no settled windows")
    out = {"run": a.run, "plant": a.plant, "objective": X, "sent": sent, "good": good, "errors": errors, "A": A,
           "a_factor": af, "cost": cost, "cost_star": cost_star, "ratio": cost_star / cost if cost else None,
           "eta": eta, "eta_capped": eta_c, "eta_capped_mu_range": rng, "waste": waste,
           "identity_residual": residual, "flags": flags,
           "settle": {"margin_s": a.settle, "min_settled_s": a.min_settled, "stages": steady},
           "pools": [{k: v for k, v in p.items() if k != "stages" and not k.startswith("_")} for p in pools]}
    show(out)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(out, f, indent=1)
            f.write("\n")


def gs(x):
    return "–" if x is None else f"{x:,.0f}"


def show(s):
    print(f"{s['run']}: {s['sent']:,} sent, A {s['A']:.3f} (X {s['objective']:g}), "
          f"errors {s['errors'] or 0}")
    print(f"Cost {gs(s['cost'])} GPU-s, Cost* {gs(s['cost_star'])} GPU-s, Cost*/Cost {s['ratio']:.3f}")
    lo, hi = s["eta_capped_mu_range"]
    print(f"η {s['eta']:.3f}, η_capped {s['eta_capped']:.3f} (μ_SLO ±10 %: {lo:.3f} to {hi:.3f})")
    w = s["waste"]
    print(f"waste GPU-s: surplus Ready {gs(w['surplus'])} (floor {gs(w['floor'])}), starting "
          f"{gs(w['starting'])}; below the need: cold-start lag {gs(w['under_cold'])}, not requested "
          f"{gs(w['under_unrequested'])} (above the cap {gs(w['under_cap'])}); identity residual "
          f"{s['identity_residual']:.1f}")
    for p in s["pools"]:
        print(f"\n{p['role'] or 'pool'} ({p['gpus_per_replica']:g} GPU per replica, "
              f"{p['min_replicas']} to {p['max_replicas']}):")
        head = ("| stage | s | set req/s | mix | μ_SLO | need | Ready | A | Cost* GPU-s | Cost GPU-s "
                "| surplus | starting | cold-start lag | not requested |")
        print(head)
        print("|" + "---|" * (head.count("|") - 1))
        for r in p["rows"]:
            mix = "blend" if "," in r["mix"] else r["mix"]
            mu = "–" if not r["mu"] or r["mu"] >= 1e8 else f"{r['mu']:.3f}"
            A = "–" if r["A"] is None else f"{r['A']:.3f}"
            print(f"| {r['stage']} | {r['seconds']:g} | {r['rate']:.3f} | {mix} | {mu} | {r['need']} "
                  f"| {r['ready'][0]:g}–{r['ready'][1]:g} | {A} | {gs(r['cost_star'])} | {gs(r['cost'])} "
                  f"| {gs(r['surplus'])} | {gs(r['starting'])} | {gs(r['under_cold'])} "
                  f"| {gs(r['under_unrequested'])} |")
        for n in p["notes"]:
            print(f"note: {n}")
    st = s["settle"]["stages"]
    if st:
        print(f"\nload change and settled window per stage (settled {s['settle']['margin_s']:g} s after "
              f"the stage's last scale event; at least {s['settle']['min_settled_s']:g} s), GPUs summed "
              f"over the pools:")
        head = ("| stage | need GPUs | change s | change: GPU-s above need | change: GPU-s Ready below need "
                "| change: A | settled s | settled: GPUs held | settled: A | settled: η |")
        print(head)
        print("|" + "---|" * (head.count("|") - 1))
        for r in st:
            f3 = (lambda x: "–" if x is None else f"{x:.3f}")
            mark = " (A < X: backlog?)" if r["settled"] and r["A"] < s["objective"] else ""
            tail = (f"| {r['held_gpus']:.2f} | {r['A']:.3f}{mark} | {r['eta']:.3f} |" if r["settled"]
                    else "| not settled | | |")
            print(f"| {r['stage']} | {r['need_gpus']:g} | {r['change_s']:.0f} | {gs(r['change_over'])} "
                  f"| {gs(r['change_under'])} | {f3(r['change_A'])} | {r['settled_s']:.0f} " + tail)
    for f in s["flags"]:
        print(f"flag: {f}")


def compare(a):
    by = {}
    for path in a.scores:
        sc = json.load(open(path))
        by.setdefault(sc["run"], {})[sc["plant"]] = sc
    head = ("| run | plant | A | Cost*/Cost | η_capped | μ ±10 % | Δη_capped | surplus | starting "
            "| cold-start lag | not requested | flags |")
    print(head)
    print("|" + "---|" * (head.count("|") - 1))
    for run in sorted(by, key=lambda r: RUNS.index(r) if r in RUNS else len(RUNS)):
        plants = by[run]
        for plant in ("step3", "step5"):
            sc = plants.get(plant)
            if not sc:
                continue
            w = {k: f"{100 * v / sc['cost_star']:.0f} %" for k, v in sc["waste"].items()}
            lo, hi = sc["eta_capped_mu_range"]
            d = ""
            if plant == "step5" and "step3" in plants:
                o = plants["step3"]
                d = f"{sc['eta_capped'] - o['eta_capped']:+.3f}"
                lo3, hi3 = o["eta_capped_mu_range"]
                d += " (ranges overlap)" if lo <= hi3 and lo3 <= hi else " (ranges apart)"
            print(f"| {run} | {plant} | {sc['A']:.3f} | {sc['ratio']:.3f} | {sc['eta_capped']:.3f} "
                  f"| {lo:.3f}–{hi:.3f} | {d} | {w['surplus']} | {w['starting']} | {w['under_cold']} "
                  f"| {w['under_unrequested']} | {len(sc['flags'])} |")
    print("\nwaste columns are shares of the run's own Cost*; Δη_capped is step 5 minus step 3")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("run_dir")
    s.add_argument("--run", required=True)
    s.add_argument("--plant", required=True, choices=("step3", "step5"))
    s.add_argument("--objective", required=True, type=float, metavar="X")
    s.add_argument("--pool", required=True, action="append", type=pool_spec,
                   help="index=PATH,gpus=G[,role=ROLE]; one per scaled pool")
    s.add_argument("--trace", help="the run's trace (step 5), when stages.json has no shift_s")
    s.add_argument("--settle", type=float, default=60.0, metavar="S",
                   help="seconds after a stage's last scale event before its settled window (default 60)")
    s.add_argument("--min-settled", type=float, default=120.0, metavar="S",
                   help="shortest settled window that is reported (default 120)")
    s.add_argument("--json")
    c = sub.add_parser("compare")
    c.add_argument("scores", nargs="+")
    a = ap.parse_args()
    score(a) if a.cmd == "score" else compare(a)


if __name__ == "__main__":
    main()

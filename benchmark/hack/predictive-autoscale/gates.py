#!/usr/bin/env python3
"""Automated monotonic regression gates (G1-G5) for llm-d autoscaling runs.

Evaluates five acceptance gates from `summary.json` produced by `analyze.py`,
writing `gates.json` and `gates.md` when `--out-dir` is set, and exiting
non-zero if any required gate fails.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import dataclasses
import json
import logging
import math
from pathlib import Path
from typing import Any


@dataclasses.dataclass(frozen=True)
class GateVerdict:
    """Pass/fail verdict for one regression gate."""

    gate_id: str
    title: str
    status: str  # 'PASS', 'FAIL', or 'SKIP'
    details: str


def _paired_by_spec(
    rows: Sequence[Mapping[str, Any]],
    spec_substr: str,
    arm_a: str,
    arm_b: str,
    field: str,
) -> list[tuple[str, float, float]]:
    """Returns (spec_name, mean_a, mean_b) for specs containing both arms."""
    by_spec: dict[str, dict[str, list[float]]] = {}
    for r in rows:
        spec = str(r.get("spec_name", ""))
        if spec_substr not in spec.lower():
            continue
        arm = str(r.get("arm", ""))
        if arm not in (arm_a, arm_b):
            continue
        val = r.get(field)
        if val is None or math.isnan(float(val)):
            continue
        by_spec.setdefault(spec, {}).setdefault(arm, []).append(float(val))
    out: list[tuple[str, float, float]] = []
    for spec in sorted(by_spec):
        if arm_a in by_spec[spec] and arm_b in by_spec[spec]:
            vals_a = by_spec[spec][arm_a]
            vals_b = by_spec[spec][arm_b]
            out.append(
                (spec, sum(vals_a) / len(vals_a), sum(vals_b) / len(vals_b))
            )
    return out


def evaluate_gates(rows: Sequence[Mapping[str, Any]]) -> list[GateVerdict]:
    """Evaluates G1-G5 over analyzed episode rows using per-spec paired arms."""
    verdicts: list[GateVerdict] = []

    # G1: Overshoot & Drain vs keda-slo-aware on A1.
    g1_att = _paired_by_spec(
        rows, "a1", "hybrid-pred-keda", "keda-slo-aware", "slo_attainment"
    )
    g1_ov = {
        s: (a, b)
        for s, a, b in _paired_by_spec(
            rows,
            "a1",
            "hybrid-pred-keda",
            "keda-slo-aware",
            "peak_overshoot_ratio",
        )
    }
    g1_dr = {
        s: (a, b)
        for s, a, b in _paired_by_spec(
            rows, "a1", "hybrid-pred-keda", "keda-slo-aware", "drain_time_s"
        )
    }
    g1_parts: list[str] = []
    g1_ok = True
    for spec, hyb_att, slo_att in g1_att:
        if spec not in g1_ov or spec not in g1_dr:
            continue
        hyb_ov, slo_ov = g1_ov[spec]
        hyb_dr, slo_dr = g1_dr[spec]
        if not (
            hyb_att >= slo_att - 0.01
            and hyb_ov <= slo_ov
            and (slo_dr == 0 or hyb_dr <= slo_dr)
        ):
            g1_ok = False
        g1_parts.append(
            f"{spec}: hybrid SLO={100 * hyb_att:.1f}% vs slo-aware"
            f" {100 * slo_att:.1f}%, ovsht {hyb_ov:.2f}x vs {slo_ov:.2f}x, drain"
            f" {hyb_dr:.0f}s vs {slo_dr:.0f}s"
        )
    if g1_parts:
        verdicts.append(
            GateVerdict(
                "G1",
                "Overshoot & Drain vs keda-slo-aware (A1)",
                "PASS" if g1_ok else "FAIL",
                "; ".join(g1_parts),
            )
        )
    else:
        verdicts.append(
            GateVerdict(
                "G1",
                "Overshoot & Drain vs keda-slo-aware (A1)",
                "SKIP",
                "A1 data missing",
            )
        )

    # G2: Micro-Burst False-Positive Immunity vs Reactive Arms (A3).
    g2_pairs = _paired_by_spec(
        rows, "a3", "hybrid-pred-keda", "keda-queue", "scale_up_events"
    )
    if g2_pairs:
        g2_ok = all(h <= q and h <= 0.5 for _, h, q in g2_pairs)
        g2_parts = [
            f"{spec}: hybrid scale-ups={h:.1f} vs keda-queue={q:.1f}"
            for spec, h, q in g2_pairs
        ]
        verdicts.append(
            GateVerdict(
                "G2",
                "Micro-Burst False-Positive Immunity (A3)",
                "PASS" if g2_ok else "FAIL",
                "; ".join(g2_parts),
            )
        )
    else:
        verdicts.append(
            GateVerdict(
                "G2",
                "Micro-Burst False-Positive Immunity (A3)",
                "SKIP",
                "A3 data missing",
            )
        )

    # G3: Mix Shift & Priority Isolation (B1, B3).
    g3_pairs = _paired_by_spec(
        rows, "b3", "hybrid-pred-keda", "keda-queue", "critical_slo_attainment"
    )
    if g3_pairs:
        g3_ok = all(h >= q - 0.005 for _, h, q in g3_pairs)
        g3_parts = [
            f"{spec}: critical SLO hybrid={100 * h:.1f}% vs keda-queue={100 * q:.1f}%"
            for spec, h, q in g3_pairs
        ]
        verdicts.append(
            GateVerdict(
                "G3",
                "Priority Isolation & Mix Shift (B1/B3)",
                "PASS" if g3_ok else "FAIL",
                "; ".join(g3_parts),
            )
        )
    else:
        verdicts.append(
            GateVerdict(
                "G3",
                "Priority Isolation & Mix Shift (B1/B3)",
                "SKIP",
                "B1/B3 data missing",
            )
        )

    # G4: Hybrid Non-Regression vs pure pred-ll on normal scenarios (A1-A4).
    g4_diffs: list[str] = []
    g4_ok = True
    for tag in ("a1", "a2", "a3", "a4"):
        g_pairs = _paired_by_spec(
            rows, tag, "hybrid-pred-keda", "pred-ll", "gpu_hours"
        )
        s_map = {
            spec: (h, p)
            for spec, h, p in _paired_by_spec(
                rows, tag, "hybrid-pred-keda", "pred-ll", "slo_attainment"
            )
        }
        for spec, h_g, p_g in g_pairs:
            if spec not in s_map:
                continue
            h_s, p_s = s_map[spec]
            cost_delta = (h_g - p_g) / max(p_g, 1e-6)
            slo_delta = h_s - p_s
            if cost_delta > 0.025 or slo_delta < -0.01:
                g4_ok = False
            g4_diffs.append(
                f"{spec}: cost {100 * cost_delta:+.1f}%, SLO {100 * slo_delta:+.1f}pp"
            )
    if g4_diffs:
        verdicts.append(
            GateVerdict(
                "G4",
                "Hybrid Non-Regression vs pred-ll (A1-A4)",
                "PASS" if g4_ok else "FAIL",
                "; ".join(g4_diffs),
            )
        )
    else:
        verdicts.append(
            GateVerdict(
                "G4",
                "Hybrid Non-Regression vs pred-ll (A1-A4)",
                "SKIP",
                "No paired A1-A4 pred-ll vs hybrid data",
            )
        )

    # G5: Hybrid Outage Advantage over pure pred-ll on C2 / C4b / B2.
    g5_diffs: list[str] = []
    g5_ok = True
    for tag in ("c2", "c4b", "b2"):
        for spec, h_s, p_s in _paired_by_spec(
            rows, tag, "hybrid-pred-keda", "pred-ll", "slo_attainment"
        ):
            if h_s < p_s:
                g5_ok = False
            g5_diffs.append(
                f"{spec}: hybrid SLO {100 * h_s:.1f}% vs pred-ll {100 * p_s:.1f}%"
            )
    if g5_diffs:
        verdicts.append(
            GateVerdict(
                "G5",
                "Hybrid Outage Rescue vs Pure Predictive (B2/C2/C4b)",
                "PASS" if g5_ok else "FAIL",
                "; ".join(g5_diffs),
            )
        )
    else:
        verdicts.append(
            GateVerdict(
                "G5",
                "Hybrid Outage Rescue vs Pure Predictive (B2/C2/C4b)",
                "SKIP",
                "No paired outage data",
            )
        )

    return verdicts


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate G1-G5 autoscaling regression gates from summary.json."
    )
    parser.add_argument(
        "--summary-json",
        required=True,
        help="Path to summary.json emitted by analyze.py.",
    )
    parser.add_argument(
        "--out-dir",
        default="",
        help="Optional directory to write gates.json and gates.md.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any gate is SKIP (missing required paired data).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = _parse_args(argv)
    rows = json.loads(Path(args.summary_json).read_text(encoding="utf-8"))
    verdicts = evaluate_gates(rows)

    lines = ["# Autoscaling Regression Gates", ""]
    failed = False
    for v in verdicts:
        lines.append(f"- **{v.gate_id}** ({v.title}): **{v.status}** — {v.details}")
        if v.status == "FAIL" or (args.strict and v.status == "SKIP"):
            failed = True
    report_md = "\n".join(lines) + "\n"
    print(report_md, end="")

    if args.out_dir:
        out_path = Path(args.out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        (out_path / "gates.json").write_text(
            json.dumps([dataclasses.asdict(v) for v in verdicts], indent=2) + "\n",
            encoding="utf-8",
        )
        (out_path / "gates.md").write_text(report_md, encoding="utf-8")

    logging.info("Evaluated %d gates (failed=%s).", len(verdicts), failed)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

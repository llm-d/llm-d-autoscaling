"""End-to-end tests for analyze.py and gates.py."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analyze  # noqa: E402
import gates  # noqa: E402


def _write_fake_run(root: Path, spec_name: str, arms_data: dict[str, dict]) -> Path:
    spec_text = f"""
name: {spec_name}
description: Synthetic test run
family: A
topology: colocated
min_replicas: 1
max_replicas: 6
repeats: 1
slo:
  ttft_s: 1.0
  tpot_s: 0.05
arms:
"""
    for arm_name in arms_data:
        spec_text += f"  - name: {arm_name}\n"
    spec_text += """streams:
  - name: main
    priority_class: all
    stages:
      - {rate: 10.0, duration_s: 120}
"""
    run_dir = root / spec_name
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "spec.yaml").write_text(spec_text, encoding="utf-8")

    for arm_name, cfg in arms_data.items():
        rep_dir = run_dir / arm_name / "rep1"
        lg_dir = rep_dir / "loadgen" / "main"
        lg_dir.mkdir(parents=True, exist_ok=True)
        (rep_dir / "status.json").write_text(
            json.dumps({
                "valid": True,
                "window_start_epoch": 1000.0,
                "window_end_epoch": 1300.0,
            }),
            encoding="utf-8",
        )
        per_req = []
        for i in range(100):
            bad = i < int(100 * (1.0 - cfg["slo"]))
            per_req.append({
                "start_time": 1000.0 + i,
                "end_time": 1000.0 + i + (2.5 if bad else 0.4),
                "ttft": 1.5 if bad else 0.2,
                "tpot": 0.08 if bad else 0.02,
            })
        (lg_dir / "per_request_lifecycle_metrics.json").write_text(
            json.dumps(per_req), encoding="utf-8"
        )
        timeline_lines = []
        for t in range(0, 301, 10):
            des = cfg["peak"] if t < 120 + cfg["drain"] else 1
            timeline_lines.append(
                json.dumps({
                    "epoch": 1000.0 + t,
                    "deployments": [{
                        "name": "vllm-decode",
                        "spec_replicas": des,
                        "replicas": des,
                        "ready_replicas": des,
                    }],
                    "hpas": [{"desired_replicas": des, "current_replicas": des}],
                })
            )
        (rep_dir / "k8s_timeline.jsonl").write_text(
            "\n".join(timeline_lines) + "\n", encoding="utf-8"
        )
    return run_dir


class AnalyzeAndGatesTest(unittest.TestCase):

    def test_analyze_and_evaluate_gates_g1_g4_g5(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "out"
            a1_dir = _write_fake_run(
                root,
                "sim-a1-ramp",
                {
                    "keda-slo-aware": {"slo": 0.90, "peak": 6, "drain": 160},
                    "pred-ll": {"slo": 0.96, "peak": 4, "drain": 60},
                    "hybrid-pred-keda": {"slo": 0.96, "peak": 4, "drain": 60},
                },
            )
            c2_dir = _write_fake_run(
                root,
                "sim-c2-gray-hang",
                {
                    "pred-ll": {"slo": 0.72, "peak": 2, "drain": 20},
                    "hybrid-pred-keda": {"slo": 0.94, "peak": 4, "drain": 40},
                },
            )

            metrics = analyze.analyze_runs([a1_dir, c2_dir], out_dir)
            self.assertEqual(len(metrics), 5)
            self.assertTrue((out_dir / "summary.json").exists())
            self.assertTrue((out_dir / "summary.csv").exists())
            self.assertTrue((out_dir / "report.md").exists())

            rows = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            verdicts = {v.gate_id: v for v in gates.evaluate_gates(rows)}
            self.assertEqual(verdicts["G1"].status, "PASS")
            self.assertEqual(verdicts["G4"].status, "PASS")
            self.assertEqual(verdicts["G5"].status, "PASS")

    def test_analyze_skips_malformed_timeline_jsonl_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "out"
            a3_dir = _write_fake_run(
                root,
                "sim-a3-microburst",
                {"pred-ll": {"slo": 0.95, "peak": 2, "drain": 30}},
            )
            tl_path = a3_dir / "pred-ll" / "rep1" / "k8s_timeline.jsonl"
            with tl_path.open("a", encoding="utf-8") as f:
                f.write('{"epoch": 1200.0, "deployments": [{"name": "vllm-dec\n')

            metrics = analyze.analyze_runs([a3_dir], out_dir)
            self.assertEqual(len(metrics), 1)
            self.assertGreater(metrics[0].avg_replicas, 0.0)

    def test_analyze_standalone_results_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            res_dir = root / "results"
            res_dir.mkdir()
            (res_dir / "per_request_lifecycle_metrics.json").write_text(
                json.dumps([
                    {"start_time": 100.0, "end_time": 100.5, "ttft": 0.2, "tpot": 0.02},
                    {"start_time": 101.0, "end_time": 101.6, "ttft": 0.3, "tpot": 0.03},
                ]),
                encoding="utf-8",
            )
            workload = root / "a1.yaml.in"
            workload.write_text(
                "load:\n  stages:\n    - {rate: 2, duration: 60}\n",
                encoding="utf-8",
            )
            m, _ = analyze.analyze_standalone_results(
                res_dir,
                spec_name="a1-staged-ramp",
                arm_name="hybrid-pred-keda",
                workload_path=workload,
                single_replica_rps=5.0,
            )
            self.assertEqual(m.total_requests, 2)
            self.assertAlmostEqual(m.slo_attainment, 1.0)
            self.assertGreater(m.oracle_gpu_hours, 0.0)

    def test_gates_pair_arms_strictly_within_same_spec(self):
        rows = [
            {
                "spec_name": "sim-a3-microburst",
                "arm": "pred-ll",
                "gpu_hours": 0.184,
                "slo_attainment": 0.358,
                "scale_up_events": 0,
            },
            {
                "spec_name": "sim-a3-microburst",
                "arm": "hybrid-pred-keda",
                "gpu_hours": 0.183,
                "slo_attainment": 0.358,
                "scale_up_events": 0,
            },
            {
                "spec_name": "gpu-a3-microburst",
                "arm": "hybrid-pred-keda",
                "gpu_hours": 1.092,
                "slo_attainment": 0.505,
                "scale_up_events": 6,
            },
        ]
        verdicts = {v.gate_id: v for v in gates.evaluate_gates(rows)}
        self.assertEqual(verdicts["G4"].status, "PASS")
        self.assertIn("sim-a3-microburst", verdicts["G4"].details)
        self.assertNotIn("gpu-a3-microburst", verdicts["G4"].details)

    def test_fault_offset_supports_scheduled_and_executed_epoch(self):
        self.assertAlmostEqual(
            analyze._fault_offset_s({"scheduled_at_s": 120}, t0=1000.0), 120.0
        )
        self.assertAlmostEqual(
            analyze._fault_offset_s({"executed_epoch": 1185.0}, t0=1000.0), 185.0
        )
        self.assertAlmostEqual(
            analyze._fault_offset_s({"executed_epoch": 950.0}, t0=1000.0), 0.0
        )

    def test_ready_replica_billing_and_avg_rdy_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "out"
            run_dir = _write_fake_run(
                root,
                "sim-a1-ready-billing",
                {"hybrid-pred-keda": {"slo": 0.95, "peak": 4, "drain": 0}},
            )
            # Overwrite timeline so provisioned=4 while ready=1 (3 Pending pods).
            tl_path = run_dir / "hybrid-pred-keda" / "rep1" / "k8s_timeline.jsonl"
            timeline_lines = [
                json.dumps({
                    "epoch": 1000.0 + t,
                    "deployments": [{
                        "name": "vllm-decode",
                        "spec_replicas": 4,
                        "replicas": 4,
                        "ready_replicas": 1,
                    }],
                    "hpas": [{"desired_replicas": 4, "current_replicas": 1}],
                })
                for t in range(0, 301, 10)
            ]
            tl_path.write_text("\n".join(timeline_lines) + "\n", encoding="utf-8")

            metrics = analyze.analyze_runs([run_dir], out_dir)
            self.assertEqual(len(metrics), 1)
            m = metrics[0]
            self.assertAlmostEqual(m.avg_replicas, 4.0)
            self.assertAlmostEqual(m.avg_ready_replicas, 1.0)
            # 300s * 1 ready replica / 3600 = 0.083333 GPU-h (not 4 * 300 / 3600).
            self.assertAlmostEqual(m.gpu_hours, 300.0 / 3600.0, places=5)
            report = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("| Avg Rdy |", report)

    def test_invalidates_all_failed_requests_and_scaleup_stockout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = _write_fake_run(
                root,
                "sim-a1-stockout",
                {
                    "arm-zero-ok": {"slo": 0.0, "peak": 2, "drain": 0},
                    "arm-failed-scaleup": {"slo": 0.95, "peak": 2, "drain": 0},
                },
            )
            # arm-zero-ok: 100% failed requests (error_rate=1.0 > 0.99).
            lg_zero = (
                run_dir
                / "arm-zero-ok"
                / "rep1"
                / "loadgen"
                / "main"
                / "per_request_lifecycle_metrics.json"
            )
            lg_zero.write_text(
                json.dumps([
                    {"start_time": 1000.0 + i, "error": "503 Service Unavailable"}
                    for i in range(10)
                ]),
                encoding="utf-8",
            )
            # arm-failed-scaleup: cluster autoscaler FailedScaleUp during window.
            (run_dir / "arm-failed-scaleup" / "scaleup_events.json").write_text(
                json.dumps({
                    "events": [{
                        "reason": "FailedScaleUp",
                        "pod": "vllm-decode-abc",
                        "message": "GCE quota exceeded",
                        "first": 1050.0,
                        "last": 1100.0,
                    }]
                }),
                encoding="utf-8",
            )

            metrics = analyze.analyze_runs([run_dir])
            by_arm = {m.arm: m for m in metrics}
            self.assertFalse(by_arm["arm-zero-ok"].valid)
            self.assertFalse(by_arm["arm-failed-scaleup"].valid)

    def test_analyze_episode_respects_explicit_scaleup_events_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = _write_fake_run(
                root,
                "sim-a1-explicit-scaleup",
                {"hybrid-pred-keda": {"slo": 0.95, "peak": 2, "drain": 0}},
            )
            spec = analyze.parse_spec((run_dir / "spec.yaml").read_text(encoding="utf-8"))
            m_clean, _ = analyze.analyze_episode(run_dir, spec, "hybrid-pred-keda", 1)
            self.assertTrue(m_clean.valid)

            m_stockout, _ = analyze.analyze_episode(
                run_dir,
                spec,
                "hybrid-pred-keda",
                1,
                scaleup_events_doc={
                    "events": [{
                        "reason": "FailedScaleUp",
                        "pod": "vllm-decode-xyz",
                        "message": "GCE quota exceeded",
                        "first": 1050.0,
                        "last": 1100.0,
                    }]
                },
            )
            self.assertFalse(m_stockout.valid)


if __name__ == "__main__":
    unittest.main()

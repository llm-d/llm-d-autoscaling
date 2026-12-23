"""Unit tests for the offline closed-loop autoscaling replay simulator."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import replay_sim as sim  # noqa: E402


class ReplaySimTest(unittest.TestCase):

    def test_persistence_filter_matches_epp_min_over_time(self):
        pf = sim.PersistenceFilter(persistence_s=65, min_replicas=1)
        outputs = [
            pf.update(t, raw, current_replicas=1)
            for t, raw in zip(range(0, 90, 15), [2, 2, 2, 2, 6, 6])
        ]
        self.assertEqual(outputs, [1, 1, 1, 1, 1, 2])
        # Sustaining 6 for >= 65s (first 6 at t=60 -> cutoff >= 60 at t=135) elevates to 6.
        self.assertEqual(pf.update(90, 6, current_replicas=1), 2)
        self.assertEqual(pf.update(105, 6, current_replicas=1), 2)
        self.assertEqual(pf.update(120, 6, current_replicas=1), 2)
        self.assertEqual(pf.update(135, 6, current_replicas=1), 6)

    def test_persistence_filter_retains_latest_sample_at_or_before_cutoff(self):
        # 60s burst starting at t=15 on 15s ticks must not fire at t=75 with 65s persistence
        # because the step-function value at cutoff=10s is still the t=0 baseline (1).
        pf = sim.PersistenceFilter(persistence_s=65, min_replicas=1)
        outputs = [
            pf.update(t, raw, current_replicas=1)
            for t, raw in zip(range(0, 90, 15), [1, 6, 6, 6, 6, 6])
        ]
        self.assertEqual(outputs, [1, 1, 1, 1, 1, 1])

    def test_a3_microburst_zero_false_positives_for_predictive_arms(self):
        hw = sim.HardwareModel(startup_s=120)
        steps = sim.build_scenario_trace("A3", hw)
        pred = sim.simulate_arm("A3", "pred-ll", steps, hw)
        hyb = sim.simulate_arm("A3", "hybrid-pred-keda", steps, hw)
        self.assertEqual(pred.false_positive_scaleups, 0)
        self.assertEqual(hyb.false_positive_scaleups, 0)

    def test_a1_hybrid_drains_faster_and_uses_less_gpu_than_slo_aware(self):
        hw = sim.HardwareModel(startup_s=120)
        steps = sim.build_scenario_trace("A1", hw)
        slo_aware = sim.simulate_arm("A1", "keda-slo-aware", steps, hw)
        queue = sim.simulate_arm("A1", "keda-queue", steps, hw)
        hyb = sim.simulate_arm("A1", "hybrid-pred-keda", steps, hw)
        self.assertLess(hyb.drain_time_s, slo_aware.drain_time_s * 0.5)
        self.assertLess(hyb.gpu_hours, slo_aware.gpu_hours * 0.6)
        self.assertGreater(hyb.slo_attainment, queue.slo_attainment)

    def test_c2_and_c4b_hybrid_rescues_pure_predictive(self):
        hw = sim.HardwareModel(startup_s=120)
        for scen in ("C2", "C4b"):
            steps = sim.build_scenario_trace(scen, hw)
            pred = sim.simulate_arm(scen, "pred-ll", steps, hw)
            hyb = sim.simulate_arm(scen, "hybrid-pred-keda", steps, hw)
            with self.subTest(scenario=scen):
                self.assertGreater(hyb.slo_attainment, pred.slo_attainment)
                self.assertGreater(hyb.reactive_override_frac, 0.0)

    def test_run_replay_suite_writes_json_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = sim.run_replay_suite(["A1"], startup_s=120, out_dir=tmp)
            self.assertEqual(len(results), len(sim.ALL_ARMS))
            self.assertTrue((Path(tmp) / "replay_results.json").exists())
            self.assertTrue((Path(tmp) / "replay_results.csv").exists())


if __name__ == "__main__":
    unittest.main()

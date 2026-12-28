import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from scaling_advisor import calibrate  # noqa: E402
from scaling_advisor.template import Capacity  # noqa: E402

KNEE = Capacity(parameter="prefill.knee", load="comp", slo="queue-prefill", scale=0.7,
                unit="prompt tokens/s")


def run(per_pod, attainment, knee=50000, ready=2):
    """One point per load per pod, each `ready` replicas carrying it."""
    n = len(per_pod)
    return calibrate.assess(KNEE, {"prefill.knee": str(knee)}, "prefill queueing", 0.9,
                            list(range(n)), [x * ready for x in per_pod], [ready] * n,
                            attainment)


def ramp(top, n=120):
    return [top * (i + 1) / n for i in range(n)]


class Verdicts(unittest.TestCase):
    def test_misses_below_the_sized_load(self):
        # Sized to 35,000 a pod; attainment misses from 20,000.
        xs = ramp(40000)
        c = run(xs, [0.97 if x < 20000 else 0.6 for x in xs])
        self.assertEqual(c["verdict"], "too-high")
        self.assertEqual(c["sized"], 35000)
        self.assertAlmostEqual(c["knee"], 20000, delta=3400)
        self.assertEqual(list(c["set"]), ["prefill.knee"])
        self.assertIn("below the 35,000 the configuration sizes each replica to", c["text"])
        self.assertIn("Try prefill.knee at about", c["text"])
        self.assertEqual(len(c["points"]), 120)
        self.assertEqual(c["points"][0][1], xs[0])           # per pod, not the total

    def test_misses_at_every_load(self):
        # All points near 30,000 a pod and all missing: the knee is there or lower.
        xs = [30000 + i for i in range(40)]
        c = run(xs, [0.6] * 40)
        self.assertEqual(c["verdict"], "too-high")
        self.assertAlmostEqual(c["knee"], 30000)             # an observed load, not a bin edge
        self.assertIn("at every load the range shows", c["text"])
        self.assertIn("where the misses begin, or lower.", c["text"])

    def test_misses_between_the_sized_load_and_the_knee(self):
        xs = ramp(60000)
        c = run(xs, [0.97 if x < 42000 else 0.5 for x in xs])
        self.assertEqual(c["verdict"], "tight")
        self.assertIsNotNone(c["set"])

    def test_misses_from_the_knee(self):
        xs = ramp(70000)
        c = run(xs, [0.97 if x < 52000 else 0.5 for x in xs])
        self.assertEqual(c["verdict"], "agrees")
        self.assertIsNone(c["set"])
        self.assertIn("The calibration holds", c["text"])

    def test_never_misses_past_the_knee(self):
        c = run(ramp(80000), [0.99] * 120)
        self.assertEqual(c["verdict"], "conservative")
        self.assertEqual(c["set"], {"prefill.knee": "80000"})

    def test_never_misses_past_the_sized_load(self):
        c = run(ramp(45000), [0.99] * 120)
        self.assertEqual(c["verdict"], "unproven")
        self.assertIsNone(c["set"])

    def test_never_loaded(self):
        c = run(ramp(10000), [0.99] * 120)
        self.assertEqual(c["verdict"], "untested")
        self.assertIn("knee run", c["text"])

    def test_too_few_points(self):
        c = run(ramp(40000, 10), [0.5] * 10)
        self.assertEqual(c["verdict"], "no-data")

    def test_points_need_load_attainment_and_ready_pods(self):
        c = calibrate.assess(KNEE, {"prefill.knee": "50000"}, "prefill queueing", 0.9,
                             [0, 1, 2], [None, 100.0, 100.0], [2, 0, 2], [0.9, 0.9, None])
        self.assertEqual(c["points"], [])

    def test_a_parameter_that_is_not_a_number(self):
        self.assertIsNone(run([1.0], [1.0], knee="${x}"))

    def test_a_lone_noisy_point_does_not_move_the_knee(self):
        # One miss at low load is noise: a bin needs its median below the target.
        xs = ramp(60000)
        att = [0.97 if x < 52000 else 0.5 for x in xs]
        att[3] = 0.2
        self.assertEqual(run(xs, att)["verdict"], "agrees")


CEILING = Capacity(parameter="prefill.knee", scale=0.7, unit="prompt tokens/s",
                   peak="sum by (pod) (rate(x[1m]))", lookback="24h")


def peak(*per_pod, knee=50000):
    rows = [{"metric": {"pod": f"p-{i}"}, "values": [[0, str(v)]]} for i, v in enumerate(per_pod)]
    return calibrate.peak(CEILING, {"prefill.knee": str(knee)}, rows,
                          held=lambda t: {"Prefill": True})


class Peak(unittest.TestCase):
    def test_query(self):
        self.assertEqual(calibrate.peak_query(CEILING),
                         "(sum by (pod) (rate(x[1m])))[24h:1m]")

    def test_a_pod_computed_more(self):
        c = peak(30000, 61234)
        self.assertEqual((c["verdict"], c["peak"], c["pod"]), ("low", 61234, "p-1"))
        self.assertEqual([p["pod"] for p in c["pods"]], ["p-1", "p-0"])
        self.assertEqual(c["set"], {"prefill.knee": "61200"})
        self.assertIn("Prefill queue-time attainment met the target at the peak", c["text"])
        self.assertIn("in the last 24h is about 61,200 prompt tokens/s (p-1)", c["text"])

    def test_every_queue_must_meet_the_target(self):
        rows = [{"metric": {"pod": "p"}, "values": [[0, "60000"]]}]

        def run(**queues):
            return calibrate.peak(CEILING, {"prefill.knee": "50000"}, rows,
                                  held=lambda t: {k.replace("_", " "): v
                                                  for k, v in queues.items()})
        c = run(Prefill=True, Flow_Control=True)
        self.assertEqual((c["verdict"], c["set"]), ("low", {"prefill.knee": "60000"}))
        self.assertIn("Prefill and Flow Control queue-time attainment met the target", c["text"])
        for ok, why in ((False, "missed the target"), (None, "was unknown")):
            c = run(Prefill=True, Flow_Control=ok)
            self.assertEqual((c["verdict"], c["set"]), ("unproven", None))
            self.assertTrue(c["text"].endswith(
                f"above prefill.knee 50,000. Flow Control queue-time attainment {why} at the "
                f"peak."), c["text"])
        c = run(Prefill=None, Flow_Control=False)
        self.assertIn("Prefill queue-time attainment was unknown at the peak. Flow Control "
                      "queue-time attainment missed the target at the peak.", c["text"])

    def test_no_gate_is_unknown(self):
        c = calibrate.peak(CEILING, {"prefill.knee": "50000"},
                           [{"metric": {"pod": "p"}, "values": [[0, "60000"]]}])
        self.assertEqual((c["verdict"], c["set"]), ("unproven", None))
        self.assertIn("Prefill queue-time attainment was unknown", c["text"])

    def test_within_the_tolerance(self):
        for v in (47600, 50000, 52400):
            self.assertEqual(peak(v)["verdict"], "agrees", v)

    def test_below_the_knee(self):
        c = peak(40000)
        self.assertEqual(c["verdict"], "unproven")
        self.assertIsNone(c["set"])
        self.assertIn("past the 35,000 each replica is sized to", c["text"])
        self.assertIn("short of the 35,000", peak(20000)["text"])

    def test_no_pods(self):
        self.assertEqual(peak()["verdict"], "no-data")
        bad = [{"metric": {"pod": "p"}, "values": [[0, "NaN"]]}, {"metric": {}}]
        self.assertEqual(calibrate.peak(CEILING, {"prefill.knee": "1"}, bad)["verdict"],
                         "no-data")

    def test_a_parameter_that_is_not_a_number(self):
        self.assertIsNone(peak(1.0, knee="${x}"))

    def test_groups(self):
        # A LeaderWorkerSet's peak is per group, named by its own label.
        rows = [{"metric": {"group": "glm-prefill-1"}, "values": [[0, "70000"]]}]
        c = calibrate.peak(CEILING, {"prefill.knee": "63500"}, rows, "group",
                           lambda t: {"Prefill": True})
        self.assertEqual((c["verdict"], c["pod"], c["per"]), ("low", "glm-prefill-1", "group"))
        self.assertIn("The most any group computed", c["text"])
        self.assertIn("candidate with a knee run", c["text"])
        self.assertIn("No group has", calibrate.peak(CEILING, {"prefill.knee": "1"}, [],
                                                     "group")["text"])


if __name__ == "__main__":
    unittest.main()

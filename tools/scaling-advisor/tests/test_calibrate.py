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


if __name__ == "__main__":
    unittest.main()

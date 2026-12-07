import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from scaling_advisor import check, cli  # noqa: E402


class Selectors(unittest.TestCase):
    def test_quoted_braces_stay_inside_the_matchers(self):
        q = ('sum(vllm:num_requests_running{namespace="n",pod=~"x-[0-9a-z]{5}"}) + '
             'sum(rate(llm_d_epp_request_total{job="j"}[1m]))')
        self.assertEqual(check.selectors(q), [
            ("vllm:num_requests_running", 'namespace="n",pod=~"x-[0-9a-z]{5}"'),
            ("llm_d_epp_request_total", 'job="j"')])

    def test_formulas_compare_by_value(self):
        self.assertTrue(check.same_formula("max(a, b) / 37540", "max(b, a) / (0.7 * 53628)"))
        self.assertFalse(check.same_formula("a / 510", "a / 274"))
        self.assertFalse(check.same_formula("a / 510", ""))


class Check(unittest.TestCase):
    """End to end against the fake cluster."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake = HERE / "fake_kubectl.py"
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.env = {"SCALING_ADVISOR_KUBECTL": str(fake),
                    "SCALING_ADVISOR_CONFIG": os.path.join(self.tmp.name, "config.json"),
                    "NO_COLOR": "1"}

    def tearDown(self):
        self.tmp.cleanup()

    def run_(self, *argv, **fake):
        env = dict(self.env)
        env.update({f"FAKE_{k.upper()}": json.dumps(v) for k, v in fake.items()})
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["check"] + list(argv))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return code, " ".join(out.getvalue().split())

    def test_compatible(self):
        code, out = self.run_("uncached-concurrency")
        self.assertEqual(code, 0, out)
        self.assertIn("✓ conc: the requests running and waiting on decode reads 600.", out)
        self.assertIn("uncached-concurrency: compatible, with warnings", out)

    def test_missing_signal_kedas_cannot_ignore_fails(self):
        code, out = self.run_("uncached-concurrency",
                              missing=["llm_d_epp_prefix_prompt_tokens_sum"])
        self.assertEqual(code, 1)
        self.assertIn("✗ offered: the query returns no series. With ignoreNullValues false, "
                      "KEDA counts that as an error and falls back.", out)
        self.assertIn("✗ No series of llm_d_epp_prefix_prompt_tokens_sum in llm-d. The EPP "
                      "needs a prefix producer plugin", out)
        self.assertIn("not compatible", out)

    def test_missing_flow_control_is_named(self):
        code, out = self.run_("queue", missing=["llm_d_epp_flow_control_queue_size"])
        self.assertEqual(code, 0, out)       # ignoreNullValues defaults to true: it reads 0
        self.assertIn("! queued: the query returns no series, so KEDA reads zero.", out)
        self.assertIn("No series of llm_d_epp_flow_control_queue_size in llm-d. The EPP needs "
                      "Flow Control enabled.", out)

    def test_scaledobject_in_fallback_fails(self):
        so = [{"metadata": {"name": "so-decode"},
               "spec": {"scaleTargetRef": {"name": "ds-lite-decode"}, "minReplicaCount": 2,
                        "maxReplicaCount": 8, "triggers": [{"name": "conc", "metadata":
                                                            {"threshold": "1"}}]},
               "status": {"conditions": [{"type": "Fallback", "status": "True"}]}}]
        code, out = self.run_("uncached-concurrency", scaledobjects=so)
        self.assertEqual(code, 1)
        self.assertIn("✗ decode: so-decode is in fallback", out)
        self.assertIn("maxReplicaCount 8 (the template says 6)", out)
        self.assertIn("! prefill: no ScaledObject scales ds-lite-prefill", out)

    def test_two_scaledobjects_on_one_deployment_fail(self):
        so = [{"metadata": {"name": f"so-{i}"},
               "spec": {"scaleTargetRef": {"name": "ds-lite-decode"}}} for i in range(2)]
        code, out = self.run_("uncached-concurrency", scaledobjects=so)
        self.assertEqual(code, 1)
        self.assertIn("✗ decode: 2 ScaledObjects scale ds-lite-decode; they fight over its "
                      "replicas.", out)

    def test_negative_count_fails(self):
        code, out = self.run_("uncached-concurrency", prom_values={"conc": -940})
        self.assertEqual(code, 1)
        self.assertIn("✗ conc: the requests running and waiting on decode reads -940, below "
                      "zero: the metric is inconsistent", out)

    def test_roles_the_template_does_not_scale(self):
        code, out = self.run_("inflight")
        self.assertIn("! The pool also has prefill Deployments, which the template does not "
                      "scale.", out)

    def test_no_pool_fails_early(self):
        code, out = self.run_("inflight", "-n", "elsewhere", "--pool", "nope")
        self.assertEqual(code, 1)
        self.assertIn("✗ no InferencePool nope", out)


if __name__ == "__main__":
    unittest.main()

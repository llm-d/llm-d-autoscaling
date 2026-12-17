import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from scaling_advisor import metrics, pages, template, yamlsub  # noqa: E402
from scaling_advisor.kube import Kube  # noqa: E402

FAKE = HERE / "fake_kubectl.py"
ADVISOR_ONLY = ("name", "role", "flow", "tuning", "observe")


class Catalog(unittest.TestCase):
    def test_every_builtin_metric_is_described(self):
        for name in template.builtin_names():
            for m in pages.template_page(template.load(name))["metrics"]:
                with self.subTest(template=name, metric=m["name"]):
                    self.assertTrue(m["component"] and m["kind"] and m["since"] and m["means"])

    def test_histogram_series_share_one_entry(self):
        self.assertEqual(metrics.in_query(
            'sum(rate(llm_d_epp_prefix_prompt_tokens_sum{a="b"}[1m])) / '
            'sum(rate(llm_d_epp_prefix_prompt_tokens_count{a="b"}[1m]))'),
            ["llm_d_epp_prefix_prompt_tokens"])

    def test_unknown_metric_names_its_component(self):
        e = metrics.entry("vllm:something_new")
        self.assertEqual((e["component"], e["since"], e["means"]), ("vLLM", "", ""))
        self.assertEqual(metrics.entry("my_metric")["component"], "")


class TemplatePage(unittest.TestCase):
    def test_calibration(self):
        t = pages.template_page(template.load("uncached-concurrency"))
        self.assertTrue(t["calibration"]["required"])
        self.assertEqual([c["parameter"] for c in t["calibration"]["parameters"]],
                         ["prefill.knee", "decode.concurrency", "decode.completions"])
        self.assertEqual(t["calibration"]["parameters"][0]["default"], "53628")
        knee = next(p for p in t["parameters"] if p["name"] == "prefill.knee")
        self.assertTrue(knee["calibrate"])
        self.assertEqual(knee["doc"], "Computed prompt tokens/s one prefill pod serves at its knee.")
        self.assertFalse(pages.template_page(template.load("inflight"))["calibration"]["required"])

    def test_metrics_say_where_they_are_read(self):
        t = pages.template_page(template.load("uncached-concurrency"))
        by = {m["name"]: m for m in t["metrics"]}
        self.assertEqual(by["llm_d_epp_prefix_prompt_tokens"]["since"], "v1.0.0")
        self.assertEqual(by["llm_d_epp_prefix_prompt_tokens"]["used"], ["prefill offered"])
        self.assertIn("prefill calibration", by["vllm:prompt_tokens_by_source_total"]["used"])
        self.assertEqual(by["vllm:inter_token_latency_seconds"]["used"], ["decode itl", "SLO itl"])
        offered = t["scalers"][0]["signals"][0]
        self.assertIn("${prefill.epp.selector}", offered["query"])

    def test_calibration_must_name_a_parameter(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write("parameters:\n  a: 1\ncalibration:\n  - parameter: b\n    how: x\n")
        try:
            with self.assertRaisesRegex(template.TemplateError, "calibration names b"):
                template.load(f.name)
        finally:
            os.unlink(f.name)


class InstancePage(unittest.TestCase):
    def setUp(self):
        FAKE.chmod(FAKE.stat().st_mode | stat.S_IEXEC)
        self.old = {k: os.environ.get(k) for k in ("SCALING_ADVISOR_KUBECTL", "FAKE_SCALEDOBJECTS")}
        os.environ["SCALING_ADVISOR_KUBECTL"] = str(FAKE)
        os.environ.pop("FAKE_SCALEDOBJECTS", None)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def deploy(self, name, values=None):
        """The template's ScaledObjects, as a person would deploy them on the fake stack."""
        t = template.load(name)
        env = {**t.parameters, **{p: "x" for p in t.needs()}, **(values or {})}
        raw = yamlsub.load(template.PLACEHOLDER.sub(lambda m: env[m.group(1)], t.body))
        objs = [{"metadata": {"name": f"ds-lite-{s['role']}"},
                 "spec": {**{k: v for k, v in s.items() if k not in ADVISOR_ONLY},
                          "scaleTargetRef": {"name": f"ds-lite-{s['role']}"}}}
                for s in raw["scalers"]]
        os.environ["FAKE_SCALEDOBJECTS"] = json.dumps(objs)

    def test_names_the_template_it_instantiates(self):
        self.deploy("uncached-concurrency", {"decode.maxReplicas": "9"})
        d = pages.instance_page(Kube(), "llm-d", "ds-lite")
        self.assertEqual((d["template"], d["closest"]), ("uncached-concurrency", None))
        decode = next(r for r in d["roles"] if r["role"] == "decode")
        self.assertEqual((decode["scaledobject"]["name"], decode["scaledobject"]["max"]),
                         ("ds-lite-decode", 9))
        self.assertIn("vllm:kv_cache_usage_perc", {m["name"] for m in d["metrics"]})

    def test_closest_template_and_where_it_differs(self):
        d = pages.instance_page(Kube(), "llm-d", "ds-lite")    # the fake's own ScaledObject
        self.assertIsNone(d["template"])
        self.assertFalse(d["closest"]["matches"])
        self.assertTrue(d["closest"]["diffs"])
        prefill = next(r for r in d["roles"] if r["role"] == "prefill")
        self.assertIsNone(prefill["scaledobject"])

    def test_no_scaledobject_no_template(self):
        os.environ["FAKE_SCALEDOBJECTS"] = json.dumps(
            [{"metadata": {"name": "other"}, "spec": {"scaleTargetRef": {"name": "other"}}}])
        d = pages.instance_page(Kube(), "llm-d", "ds-lite")
        self.assertEqual((d["template"], d["closest"], d["metrics"]), (None, None, []))


if __name__ == "__main__":
    unittest.main()

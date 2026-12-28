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
from scaling_advisor.cli import Setup  # noqa: E402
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

    def test_work_rate_reads_only_the_routers_series_and_the_catalog_knows_each(self):
        from scaling_advisor import metrics
        for name in ("work-rate", "work-rate-fc"):
            t = pages.template_page(template.load(name))
            read = {m["name"]: m for m in t["metrics"]}
            for sig in ("work", "hold", "served"):
                for m in metrics.in_query(next(
                        s["query"] for s in t["scalers"][0]["signals"] if s["name"] == sig)):
                    self.assertTrue(m.startswith(("llm_d_epp_", "up", "kube_")), (name, sig, m))
                    e = metrics.entry(m)
                    self.assertTrue(e["component"], (name, m))
                    if m.startswith("llm_d_epp_"):
                        self.assertTrue(e["since"] and e["means"], (name, m))
            self.assertEqual(read["llm_d_epp_fairness_id_resolved_total"]["since"], "v1.1.0")
            self.assertEqual(read["llm_d_epp_request_input_tokens"]["since"], "v0.9.0")
            self.assertIn("--enable-prompt-tokens-details",
                          read["llm_d_epp_request_cached_tokens"]["needs"])
            self.assertIn("requestStreamUsage", read["llm_d_epp_request_output_tokens"]["needs"])
        self.assertIn("llm_d_epp_ready_endpoints", {m["name"] for m in pages.template_page(
            template.load("work-rate"))["metrics"]})

    def test_calibration_must_name_a_parameter(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write("parameters:\n  a: 1\ncalibration:\n  - parameter: b\n    how: x\n")
        try:
            with self.assertRaisesRegex(template.TemplateError, "calibration names b"):
                template.load(f.name)
        finally:
            os.unlink(f.name)


class FilledPage(unittest.TestCase):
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
        raw = yamlsub.load(template.substitute(t.body, env))
        objs = [{"metadata": {"name": f"ds-lite-{s['role']}"},
                 "spec": {**{k: v for k, v in s.items() if k not in ADVISOR_ONLY},
                          "scaleTargetRef": {"name": f"ds-lite-{s['role']}"}}}
                for s in raw["scalers"]]
        os.environ["FAKE_SCALEDOBJECTS"] = json.dumps(objs)

    def page(self, name="uncached-concurrency", given=None):
        return pages.filled_page(Setup(Kube(), name, "llm-d", "DeepSeek-V2-Lite", given or {}, None))

    def param(self, d, name):
        return next(p for p in d["parameters"] if p["name"] == name)

    def test_in_sync(self):
        self.deploy("uncached-concurrency", {"decode.maxReplicas": "9"})
        d = self.page()
        self.assertEqual((d["keda"]["deployed"], d["keda"]["inSync"]), (True, True))
        p = self.param(d, "decode.maxReplicas")
        self.assertEqual((p["value"], p["source"], p["deployed"], p["sync"]),
                         ("9", "deployed", "9", "in-sync"))
        # A constant inside a formula cannot be read back from the ScaledObject.
        self.assertEqual(self.param(d, "decode.concurrency")["sync"], "not-deployed")
        decode = d["scalers"][1]
        self.assertEqual((decode["max"], decode["workload"]), (9, "Deployment ds-lite-decode"))
        self.assertIn('pod=~"ds-lite-decode-', decode["signals"][0]["query"])

    def test_a_set_value_is_out_of_sync(self):
        self.deploy("uncached-concurrency")
        d = self.page(given={"decode.maxReplicas": "10", "decode.concurrency": "274"})
        self.assertFalse(d["keda"]["inSync"])
        p = self.param(d, "decode.maxReplicas")
        self.assertEqual((p["value"], p["source"], p["deployed"], p["sync"]),
                         ("10", "set", "6", "differs"))
        decode = next(r for r in d["keda"]["roles"] if r["role"] == "decode")
        self.assertIn("maxReplicaCount 6 (the template says 10)", decode["diffs"])
        cal = {c["parameter"]: c for c in d["calibration"]["parameters"]}
        self.assertEqual((cal["decode.concurrency"]["value"], cal["decode.concurrency"]["source"]),
                         ("274", "set"))

    def test_another_template_is_deployed(self):
        self.deploy("inflight")
        k = self.page()["keda"]
        self.assertEqual((k["deployed"], k["inSync"], k["instanceOf"]), (True, False, "inflight"))
        prefill = next(r for r in k["roles"] if r["role"] == "prefill")
        self.assertIsNone(prefill["scaledobject"])

    def test_settings_edit_parameters_or_literals(self):
        self.deploy("uncached-concurrency")
        d = self.page(given={"keda.decode.fallback.failureThreshold": "5",
                             "keda.decode.trigger.conc.ignoreNullValues": "true"})
        decode = d["scalers"][1]
        by = {f["key"]: f for f in decode["settings"]}
        # A trigger's settings sit with its query, not in the scaler's table.
        self.assertFalse([k for k in by if ".trigger." in k])
        conc = next(g for g in decode["signals"] if g["name"] == "conc")
        self.assertEqual([f["label"] for f in conc["settings"]],
                         ["Threshold", "Activation threshold", "No value reads zero"])
        by.update({f["key"]: f for f in conc["settings"]})
        # A lone placeholder is edited through its parameter.
        self.assertEqual((by["keda.decode.maxReplicaCount"]["parameter"],
                          by["keda.decode.maxReplicaCount"]["source"]),
                         ("decode.maxReplicas", "deployed"))
        self.assertEqual((by["keda.decode.fallback.failureThreshold"]["value"],
                          by["keda.decode.fallback.failureThreshold"]["source"]), ("5", "set"))
        self.assertEqual(by["keda.decode.trigger.conc.ignoreNullValues"]["value"], "true")
        self.assertEqual(by["keda.decode.fallback.behavior"]["source"], "template")
        self.assertEqual(by["keda.decode.scaleUp.tolerance"]["source"], "HPA default")
        self.assertEqual(by["keda.decode.cooldownPeriod"]["source"], "KEDA default")
        decode = next(r for r in d["keda"]["roles"] if r["role"] == "decode")
        self.assertFalse(decode["inSync"])

    def test_nothing_deployed(self):
        os.environ["FAKE_SCALEDOBJECTS"] = json.dumps(
            [{"metadata": {"name": "other"}, "spec": {"scaleTargetRef": {"name": "other"}}}])
        k = self.page()["keda"]
        self.assertEqual((k["listed"], k["deployed"], k["inSync"]), (True, False, False))


if __name__ == "__main__":
    unittest.main()

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from scaling_advisor import eppconfig  # noqa: E402

IMAGE = "ghcr.io/llm-d/llm-d-router-endpoint-picker:"
CAPACITY = "llm_d_epp_flow_control_detector_capacity"
FAIRNESS = "llm_d_epp_fairness_id_resolved_total"

CONCURRENCY = """featureGates:
- flowControl
plugins:
- type: inflight-load-producer
- type: concurrency-detector
  name: pool-concurrency
flowControl:
  saturationDetector:
    pluginRef: pool-concurrency
"""

COMPOSITE = """featureGates:
- flowControl
plugins:
- type: inflight-load-producer
- type: concurrency-detector
  name: pool-concurrency
- type: utilization-detector
  name: pool-queue
- type: max-saturation-detector
  name: pool-saturation
  parameters:
    detectors: [pool-concurrency, pool-queue]
flowControl:
  saturationDetector:
    pluginRef: pool-saturation
"""

UTILIZATION = """featureGates:
- flowControl
plugins:
- type: queue-scorer
"""

FILTER_ONLY = """featureGates:
- flowControl
plugins:
- type: concurrency-detector
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: concurrency-detector
"""


def config(text, tag="v1.1.0"):
    cfg = eppconfig.EPPConfig(image=IMAGE + tag, source="the test config",
                              version=eppconfig._version(IMAGE + tag))
    eppconfig.parse(text, cfg)
    return cfg


class VersionedMetrics(unittest.TestCase):
    def test_capacity_needs_v1_1_0_even_with_flow_control_and_a_detector(self):
        emitted, why, fix = eppconfig.requirement(config(CONCURRENCY, "v1.0.0"), CAPACITY, "")
        self.assertFalse(emitted)
        self.assertIn("needs llm-d-router v1.1.0 or later; the EPP runs "
                      + IMAGE + "v1.0.0", why)
        self.assertEqual(fix, "Upgrade the EPP image.")

    def test_capacity_needs_a_concurrency_detector_on_v1_1_0(self):
        emitted, why, fix = eppconfig.requirement(config(UTILIZATION), CAPACITY, "")
        self.assertFalse(emitted)
        self.assertIn("needs a concurrency-detector that Flow Control evaluates", why)
        self.assertIn("the default utilization-detector", why)
        self.assertIn("flowControl.saturationDetector.pluginRef", fix)

    def test_a_concurrency_detector_only_in_a_profile_is_not_evaluated_by_flow_control(self):
        self.assertFalse(eppconfig.requirement(config(FILTER_ONLY), CAPACITY, "")[0])

    def test_capacity_with_flow_control_off_needs_the_gate(self):
        text = CONCURRENCY.replace("featureGates:\n- flowControl\n", "")
        emitted, why, _ = eppconfig.requirement(config(text), CAPACITY, "")
        self.assertFalse(emitted)
        self.assertIn("needs Flow Control", why)

    def test_capacity_with_a_concurrency_detector_on_v1_1_0(self):
        emitted, why, _ = eppconfig.requirement(
            config(CONCURRENCY), CAPACITY, 'detector="pool-concurrency"')
        self.assertTrue(emitted, why)
        self.assertIn("pool-concurrency", why)

    def test_capacity_of_a_child_of_a_max_saturation_detector(self):
        emitted, why, _ = eppconfig.requirement(
            config(COMPOSITE), CAPACITY, 'detector="pool-concurrency"')
        self.assertTrue(emitted, why)
        # The utilization child is not a concurrency-detector.
        emitted, why, _ = eppconfig.requirement(
            config(COMPOSITE), CAPACITY, 'detector="pool-queue"')
        self.assertFalse(emitted)
        self.assertIn('selects detector="pool-queue"', why)

    def test_capacity_on_a_later_release(self):
        self.assertTrue(eppconfig.requirement(config(CONCURRENCY, "v1.2.0"), CAPACITY, "")[0])

    def test_fairness_id_resolved_needs_v1_1_0(self):
        emitted, why, fix = eppconfig.requirement(config(UTILIZATION, "v1.0.0"), FAIRNESS, "")
        self.assertFalse(emitted)
        self.assertIn("needs llm-d-router v1.1.0 or later", why)
        self.assertEqual(fix, "Upgrade the EPP image.")

    def test_fairness_id_resolved_on_v1_1_0_with_or_without_flow_control(self):
        for text in ("plugins:\n- type: queue-scorer\n", UTILIZATION):
            emitted, why, _ = eppconfig.requirement(config(text), FAIRNESS, "")
            self.assertTrue(emitted, why)

    def test_the_work_rate_metrics_need_v1_1_0_for_the_arrival_counter_only(self):
        # an older EPP is rejected with a clear message, on the counter that is new
        emitted, why, fix = eppconfig.requirement(config(UTILIZATION, "v1.0.0"), FAIRNESS,
                                                   'namespace="n",job="j"')
        self.assertFalse(emitted)
        self.assertIn("needs llm-d-router v1.1.0 or later; the EPP runs " + IMAGE + "v1.0.0", why)
        self.assertEqual(fix, "Upgrade the EPP image.")
        # The token histograms and pool gauges exist since v0.9.0: the older EPP is not
        # rejected on them (the catalog's `since` says so), only on the counter.
        for m in ("llm_d_epp_request_input_tokens_sum", "llm_d_epp_request_input_tokens_count",
                  "llm_d_epp_request_cached_tokens_sum", "llm_d_epp_request_output_tokens_sum"):
            for tag in ("v1.0.0", "v1.1.0"):
                emitted, why, _ = eppconfig.requirement(config(UTILIZATION, tag), m, "")
                self.assertTrue(emitted, (m, tag))
                self.assertIn("if the response's usage has the count", why)
        for m in ("llm_d_epp_ready_endpoints", "llm_d_epp_average_queue_size",
                  "llm_d_epp_average_kv_cache_utilization"):
            self.assertTrue(eppconfig.requirement(config(UTILIZATION, "v1.0.0"), m, "")[0], m)

    def test_stream_usage_is_read_from_the_request_handler(self):
        self.assertFalse(config(UTILIZATION).stream_usage)
        on = config("requestHandler:\n  requestStreamUsage: true\n" + UTILIZATION)
        self.assertTrue(on.stream_usage)
        off = config("requestHandler:\n  requestStreamUsage: false\n" + UTILIZATION)
        self.assertFalse(off.stream_usage)
        ok, why, fix = eppconfig.usage_note(on)
        self.assertTrue(ok, why)
        ok, why, fix = eppconfig.usage_note(off)
        self.assertFalse(ok)
        self.assertIn("a response without usage adds no observation", why)
        self.assertIn("requestStreamUsage: true", fix)

    def test_every_v1_1_0_metric_is_held_to_its_release(self):
        for metric in ("llm_d_epp_request_outcome_total",
                       "llm_d_epp_request_body_budget_rejections_total"):
            self.assertFalse(eppconfig.requirement(config(UTILIZATION, "v1.0.0"), metric, "")[0])
            self.assertTrue(eppconfig.requirement(config(UTILIZATION), metric, "")[0])

    def test_an_unknown_version_is_not_judged_on_it(self):
        # Like the v0.10.0 and v1.0.0 checks, a tag that is not vX.Y.Z has no version.
        for tag in ("main", "latest"):
            cfg = config(UTILIZATION, tag)
            self.assertIsNone(cfg.version)
            self.assertIsNone(eppconfig.requirement(cfg, FAIRNESS, ""))
            self.assertFalse(eppconfig.requirement(cfg, CAPACITY, "")[0])   # still needs a detector
            self.assertTrue(eppconfig.requirement(config(CONCURRENCY, tag), CAPACITY, "")[0])

    def test_earlier_version_checks_use_the_catalog(self):
        self.assertFalse(eppconfig.requirement(
            config("plugins:\n- type: inflight-load-producer\n", "v0.9.2"),
            "llm_d_epp_inflight_requests", "")[0])
        self.assertFalse(eppconfig.requirement(
            config("plugins:\n- type: approx-prefix-cache-producer\n", "v0.11.0"),
            "llm_d_epp_prefix_prompt_tokens_sum", "")[0])


if __name__ == "__main__":
    unittest.main()

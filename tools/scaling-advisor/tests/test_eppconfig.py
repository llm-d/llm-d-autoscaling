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


def policy(plugins, ref="limits"):
    return config("featureGates:\n- flowControl\nplugins:\n" + plugins
                  + (f"flowControl:\n  usageLimitPolicyPluginRef: {ref}\n" if ref else ""))


class UsageLimitThreshold(unittest.TestCase):
    def test_unset_ref_is_the_default_static_policy(self):
        th = eppconfig.threshold(policy("- type: queue-scorer\n", ref=""))
        self.assertEqual((th.value, th.policy), (1.0, "static-usage-limit-policy"))
        self.assertIn("the default static-usage-limit-policy", th.source)

    def test_unset_ref_reads_a_listed_static_policy(self):
        th = eppconfig.threshold(policy(
            "- type: static-usage-limit-policy\n  parameters:\n    threshold: 0.9\n", ref=""))
        self.assertEqual(th.value, 0.9)

    def test_static_threshold_and_its_default(self):
        th = eppconfig.threshold(policy("- type: static-usage-limit-policy\n  name: limits\n"
                                        "  parameters:\n    threshold: 0.8\n"))
        self.assertEqual(th.value, 0.8)
        self.assertEqual(th.source, "the threshold of static-usage-limit-policy limits")
        th = eppconfig.threshold(policy("- type: static-usage-limit-policy\n  name: limits\n"))
        self.assertEqual(th.value, 1.0)

    def test_priority_holdback_rank_and_value(self):
        for domain in ("", "    domain: value\n"):
            th = eppconfig.threshold(policy(
                "- type: priority-holdback-policy\n  name: limits\n  parameters:\n"
                + domain + "    minCeiling: 0.6\n"))
            self.assertEqual(th.value, 0.6)
            self.assertIn("the minCeiling of priority-holdback-policy limits", th.source)
            self.assertIn("starts holding at its maxCeiling, 1", th.notes[0])
            self.assertIn("two or more priority levels", th.notes[0])
        th = eppconfig.threshold(policy(
            "- type: priority-holdback-policy\n  name: limits\n  parameters:\n"
            "    minCeiling: 0.6\n    maxCeiling: 0.9\n"))
        self.assertIn("maxCeiling, 0.9", th.notes[0])

    def test_priority_holdback_explicit_ceilings(self):
        block = ("- type: priority-holdback-policy\n  name: limits\n  parameters:\n"
                 "    domain: explicit\n    ceilings:\n      0: 0.7\n      10: 1.0\n")
        inline = ("- type: priority-holdback-policy\n  name: limits\n  parameters:\n"
                  "    domain: explicit\n    ceilings: {0: 0.7, 10: 1.0}\n")
        for text in (block, inline):
            th = eppconfig.threshold(policy(text))
            self.assertEqual(th.value, 0.7)
            self.assertIn("the lowest of the ceilings", th.source)
            self.assertEqual(th.notes, [])

    def test_peer_demand_follows_its_delegate(self):
        th = eppconfig.threshold(policy(
            "- type: priority-holdback-policy\n  name: shared\n  parameters:\n"
            "    minCeiling: 0.5\n"
            "- type: peer-demand-holdback-policy\n  name: limits\n  parameters:\n"
            "    delegate: shared\n"))
        self.assertEqual((th.value, th.policy), (0.5, "priority-holdback-policy"))
        self.assertIn("the delegate of peer-demand-holdback-policy limits", th.source)
        th = eppconfig.threshold(policy("- type: peer-demand-holdback-policy\n  name: limits\n"))
        self.assertEqual(th.value, 1.0)
        self.assertIn("no delegate", th.source)

    def test_soft_reflective_has_no_fixed_threshold(self):
        th = eppconfig.threshold(policy("- type: soft-reflective-ceiling-policy\n"
                                        "  name: limits\n"))
        self.assertIsNone(th.value)
        self.assertTrue(th.adaptive)

    def test_unresolvable(self):
        th = eppconfig.threshold(policy("- type: queue-scorer\n"))
        self.assertIsNone(th.value)
        self.assertIn("no plugin has that name", th.source)
        th = eppconfig.threshold(policy(
            "- type: peer-demand-holdback-policy\n  name: limits\n  parameters:\n"
            "    delegate: limits\n"))
        self.assertIsNone(th.value)
        self.assertFalse(th.adaptive)


if __name__ == "__main__":
    unittest.main()

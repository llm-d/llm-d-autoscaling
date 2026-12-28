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


class Deployed(unittest.TestCase):
    """The deployed ScaledObject against the template."""

    def decode(self):
        from scaling_advisor import template
        t = template.load("uncached-concurrency")
        v = {k: "X" for k in t.needs()}
        return {s.name: s for s in template.instantiate(t, v)}["decode"]

    def so(self, **spec):
        sc = self.decode()
        base = {"minReplicaCount": sc.min_replicas, "maxReplicaCount": sc.max_replicas,
                "pollingInterval": sc.polling,
                "fallback": {"failureThreshold": sc.fallback_failures,
                             "replicas": sc.fallback_replicas, "behavior": sc.fallback_behavior},
                "triggers": [{"type": "prometheus", "name": t.name,
                              "metadata": {"query": t.query, "threshold": f"{t.threshold:g}",
                                           "ignoreNullValues": str(t.ignore_null).lower()}}
                             for t in sc.triggers],
                "advanced": {"scalingModifiers": {"formula": sc.formula.replace(
                                 "(8.4 * 2133)", "17917.2"), "target": "1"},
                             "horizontalPodAutoscalerConfig": {"behavior": {
                                 "scaleUp": {"stabilizationWindowSeconds": 0, "policies": [
                                     {"type": "Pods", "value": 4, "periodSeconds": 15},
                                     {"type": "Percent", "value": 100, "periodSeconds": 15}]},
                                 "scaleDown": {"stabilizationWindowSeconds": 300, "policies": [
                                     {"type": "Pods", "value": 1, "periodSeconds": 120}]}}}}}
        base.update(spec)
        return {"metadata": {"name": "so"}, "spec": base}

    def test_the_same_configuration_written_otherwise_matches(self):
        from scaling_advisor import deployed
        self.assertEqual(deployed.compare(self.decode(), self.so()), [])

    def test_differences_are_named(self):
        from scaling_advisor import deployed
        so = self.so(maxReplicaCount=8)
        so["spec"]["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]["scaleDown"][
            "stabilizationWindowSeconds"] = 600
        d = deployed.compare(self.decode(), so)
        self.assertEqual(d[0], "maxReplicaCount 8 (the template says 6)")
        self.assertIn("scale-down window 600 s", d[1])

    def test_polling_fallback_activation_and_tolerance_are_compared(self):
        from scaling_advisor import deployed
        so = self.so(pollingInterval=30, fallback={"failureThreshold": 5, "replicas": 2,
                                                   "behavior": "static"})
        so["spec"]["triggers"][0]["metadata"].update(activationThreshold="3",
                                                     ignoreNullValues="true")
        so["spec"]["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]["scaleUp"][
            "tolerance"] = 0.05
        d = deployed.compare(self.decode(), so)
        self.assertIn("pollingInterval 30 (the template says 15)", d)
        self.assertIn("fallback 2 replicas after 5 failed reads, static (the template says 2 "
                      "replicas after 3 failed reads, currentReplicasIfHigher)", d)
        self.assertIn("conc activationThreshold 3 (the template says 0)", d)
        self.assertIn("conc ignoreNullValues true (the template says false)", d)
        self.assertTrue(any(x.startswith("scale-up") and "tolerance 0.05" in x for x in d))

    def test_a_deployed_scaledobject_replays_like_a_template(self):
        from scaling_advisor import deployed, engine
        sc = self.decode()
        mine = deployed.to_scaler(self.so(maxReplicaCount=8), sc)
        self.assertEqual((mine.name, mine.role, mine.max_replicas), ("decode", "decode", 8))
        self.assertEqual(mine.terms, sc.terms)            # same formula: the template's terms
        self.assertEqual(mine.triggers[0].says, sc.triggers[0].says)
        n = engine.lookback(mine) // 15 + 1
        reads = {"conc": 4000, "lam": 3, "gen": 6000, "ok": 3, "pods": 2, "kv": 0.3, "itl": 0.02}
        h = engine.History([1e6 + 15 * i for i in range(n)],
                           {k: [v] * n for k, v in reads.items()}, [6] * n)
        self.assertEqual((engine.decide(sc, h).final, engine.decide(mine, h).final), (6, 8))


class DeployedValues(unittest.TestCase):
    """A lone ${parameter} field takes the value the deployed ScaledObject runs."""

    def values(self, name, objs, deployments):
        from scaling_advisor import deployed, template
        return deployed.parameter_values(template.load(name), objs, deployments)

    def so(self, target, **spec):
        return {"metadata": {"name": target}, "spec": {"scaleTargetRef": {"name": target},
                                                      **spec}}

    def test_bounds_thresholds_and_behavior(self):
        so = self.so("d", minReplicaCount=2, maxReplicaCount=6, triggers=[
            {"name": "inflight", "metadata": {"threshold": "20"}}],
            advanced={"horizontalPodAutoscalerConfig": {"behavior": {"scaleUp": {
                "stabilizationWindowSeconds": 60,
                "policies": [{"type": "Percent", "value": 50, "periodSeconds": 30}]}}}})
        v, notes = self.values("inflight", [so], {"decode": "d"})
        self.assertEqual(notes, [])
        self.assertEqual({k: v[k] for k in ("minReplicas", "maxReplicas", "inflight.target",
                                             "scaleUpWindow", "scaleUpPercent", "scaleUpPeriod")},
                         {"minReplicas": "2", "maxReplicas": "6", "inflight.target": "20",
                          "scaleUpWindow": "60", "scaleUpPercent": "50", "scaleUpPeriod": "30"})
        # Fields the ScaledObject leaves out have KEDA's defaults.
        self.assertEqual((v["pollingInterval"], v["cooldownPeriod"]), ("30", "300"))
        self.assertNotIn("scaleDownWindow", v)       # no deployed behavior to read

    def test_shared_parameters_that_disagree_keep_the_default(self):
        objs = [self.so("p", pollingInterval=15), self.so("d", pollingInterval=30)]
        v, notes = self.values("token-aware-pd", objs, {"prefill": "p", "decode": "d"})
        self.assertNotIn("pollingInterval", v)
        self.assertEqual(notes, ["the deployed ScaledObjects disagree on pollingInterval (15, "
                                 "30); using the template's default"])

    def test_no_scaledobject_no_values(self):
        self.assertEqual(self.values("inflight", [], {"decode": "d"}), ({}, []))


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

    def test_peak_gate_warns_without_scoped_queue(self):
        from scaling_advisor import template
        path = Path(self.tmp.name) / "gate.yaml"
        text = template.load("uncached-concurrency").text
        hist = "vllm:request_queue_time_seconds"
        for body in (text.replace(hist, "other"),
                     text.replace(hist + "\n      selector: ${prefill.selector}", hist)):
            path.write_text(body)
            code, out = self.run_(str(path))
            self.assertEqual(code, 0, out)
            self.assertIn("! prefill: peak gate needs a prefill queue-time histogram", out)

    def test_pools_from_epp_pods(self):
        # json.dumps(1) is "1": the fake's switch.
        code, out = self.run_("uncached-concurrency", no_pool_access=1)
        self.assertEqual(code, 0, out)
        self.assertIn("✓ Model DeepSeek-V2-Lite in llm-d: Deployments, behind InferencePools "
                      "ds-lite (EPP ds-lite-router-epp).", out)
        self.assertIn("! InferencePool ds-lite cannot be read, so it comes from EPP pod "
                      "ds-lite-router-epp-7d9f8c6b5-x7k2p.", out)
        self.assertIn("✓ conc: the requests running and waiting on decode reads 600.", out)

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
        self.assertIn("✓ No series of llm_d_epp_prefix_prompt_tokens_sum yet: the EPP's "
                      "configuration emits it", out)
        self.assertIn("not compatible", out)

    def test_a_hold_with_no_series_is_expected(self):
        # work-rate's hold reads no value while the pool is not stressed: not a failure, and
        # not KEDA reading zero by accident.
        from scaling_advisor import describe, template
        t = template.load("work-rate")
        v = {k: "X" for k in t.needs()}
        [sc] = template.instantiate(t, v)
        hold = next(tr for tr in sc.triggers if tr.name == "hold")
        rep = check.Report()

        class Empty:
            def query(self, expr, at=None):
                return []

            def scalar(self, expr, at=None):
                return 1.0

        check._signal(rep, "signals", Empty(), hold, "ns", keda=True, verdicts={})
        statuses = [(r.status, r.text) for r in rep.results if "hold:" in r.text]
        self.assertEqual(statuses[0][0], check.OK, statuses)
        self.assertIn("as it does while the pool is not stressed", statuses[0][1])
        self.assertFalse(rep.failed)
        self.assertTrue(any("never grows it" in line for line in describe.usage(sc, hold)))

    def test_role_at_zero_replicas_cannot_be_checked(self):
        # A role scaled to 0 has no pod to export vLLM series: not a template failure, and
        # not the PodMonitor.
        code, out = self.run_("uncached-concurrency", missing=["vllm:"])
        self.assertIn("check their PodMonitor", out)          # with pods, it is the scrape
        code, out = self.run_("uncached-concurrency", missing=["vllm:"],
                              replicas={"prefill": 0, "decode": 0})
        out = " ".join(out.split())
        self.assertIn("the query returns no series, and cannot be checked: prefill has 0 "
                      "replicas, so no pod exports vllm:", out)
        self.assertIn("decode has 0 replicas, so no pod exports it.", out)     # the SLOs
        self.assertNotIn("check their PodMonitor", out)

    def test_no_series_yet_is_expected_when_the_config_emits_it(self):
        cfg = "featureGates:\n- flowControl\nplugins:\n- type: queue-scorer\n"
        code, out = self.run_("queue", epp_config=cfg,
                              missing=["llm_d_epp_flow_control_queue_size"])
        self.assertEqual(code, 0, out)       # ignoreNullValues defaults to true: it reads 0
        self.assertIn("! queued: the query returns no series, so KEDA reads zero.", out)
        self.assertIn("✓ No series of llm_d_epp_flow_control_queue_size yet: the EPP's "
                      "configuration emits it, and the EPP writes it on the first request, "
                      "then drops it after 5 idle minutes.", out)

    def test_work_rate_needs_llm_d_router_v1_1_0(self):
        code, out = self.run_(
            "work-rate", epp_image="ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0")
        self.assertEqual(code, 1, out)
        self.assertIn("✗ pool work: llm_d_epp_fairness_id_resolved_total needs llm-d-router "
                      "v1.1.0 or later; the EPP runs "
                      "ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0.", out)
        self.assertIn("Upgrade the EPP image.", out)
        code, out = self.run_("work-rate")
        self.assertNotIn("needs llm-d-router v1.1.0 or later; the EPP runs", out)

    def test_work_rate_asks_for_usage_in_every_response(self):
        for name in ("work-rate", "work-rate-fc"):
            code, out = self.run_(name, epp_config="featureGates:\n- flowControl\n")
            self.assertIn("! pool: requestHandler.requestStreamUsage is not set, so a stream "
                          "records token counts only if the client sends "
                          "stream_options.include_usage or vLLM runs with "
                          "--enable-force-include-usage; a response without usage adds no "
                          "observation", out, name)
            self.assertIn("Set `requestHandler.requestStreamUsage: true` in key epp.yaml", out, name)
            # once per scaler, not once per series
            self.assertEqual(out.count("requestStreamUsage is not set"), 1, name)
        cfg = "featureGates:\n- flowControl\nrequestHandler:\n  requestStreamUsage: true\n"
        code, out = self.run_("work-rate-fc", epp_config=cfg)
        self.assertNotIn("requestStreamUsage is not set", out)
        self.assertIn("✓ pool: the EPP adds stream_options.include_usage to streams that lack "
                      "it (requestHandler.requestStreamUsage).", out)

    def test_no_cached_tokens_beside_input_tokens_means_no_prompt_token_details(self):
        code, out = self.run_("work-rate", missing=["llm_d_epp_request_cached_tokens"])
        self.assertIn("llm_d_epp_request_cached_tokens_sum in llm-d, though the EPP records "
                      "input tokens: no response's usage carries prompt_tokens_details, so the "
                      "query counts every prompt token as computed.", out)
        self.assertIn("--enable-prompt-tokens-details", out)

    def test_scaledobject_in_fallback_fails(self):
        so = [{"metadata": {"name": "so-decode"},
               "spec": {"scaleTargetRef": {"name": "ds-lite-decode"}, "minReplicaCount": 2,
                        "maxReplicaCount": 8, "triggers": [{"name": "conc", "metadata":
                                                            {"threshold": "1"}}]},
               "status": {"conditions": [{"type": "Fallback", "status": "True"}]}}]
        code, out = self.run_("uncached-concurrency", scaledobjects=so)
        self.assertEqual(code, 1)
        self.assertIn("keda status ✗ decode: so-decode is in fallback", out)
        # KEDA not reading its triggers is not the template's doing.
        self.assertIn("uncached-concurrency: compatible, but KEDA is not working", out)
        self.assertIn("decode.maxReplicas 8 (default 6)", out)    # a value, not a difference
        self.assertIn("! prefill: no ScaledObject scales ds-lite-prefill", out)

    def test_scaledobject_on_a_disaggregatedset_role_scaler(self):
        # A DisaggregatedSet role is scaled through its DisaggregatedSetRoleScaler
        # <set>-<role>, not its LeaderWorkerSet: that ScaledObject is the role's.
        so = [{"metadata": {"name": "so-decode"},
               "spec": {"scaleTargetRef": {"apiVersion": "disaggregatedset.x-k8s.io/v1",
                                           "kind": "DisaggregatedSetRoleScaler",
                                           "name": "ds-lite-decode"},
                        "minReplicaCount": 2, "maxReplicaCount": 8,
                        "triggers": [{"name": "conc", "metadata": {"threshold": "1"}}]},
               "status": {"conditions": [{"type": "Fallback", "status": "True"}]}}]
        from unittest import mock
        with mock.patch.dict(os.environ, {"FAKE_LWS": "1"}):
            code, out = self.run_("uncached-concurrency", scaledobjects=so)
        self.assertIn("keda status ✗ decode: so-decode is in fallback", out)
        self.assertNotIn("no ScaledObject scales ds-lite-5a369303-decode", out)
        self.assertIn("! prefill: no ScaledObject scales ds-lite-5a369303-prefill", out)
        # Only the RoleScaler kind matches <set>-<role>; a Deployment of that name does not.
        from scaling_advisor import deployed, discover
        r = discover.Role(name="decode", deployment="ds-lite-5a369303-decode", replicas=1,
                          ready=1, kind="LeaderWorkerSet", owner="ds-lite", set_role="decode")
        other = [{"spec": {"scaleTargetRef": {"kind": "Deployment", "name": "ds-lite-decode"}}}]
        self.assertEqual(deployed.targeting(other, r.scale_targets()), [])
        self.assertEqual(len(deployed.targeting(so, r.scale_targets())), 1)

    def test_paused_scaledobject_is_reported(self):
        # A paused ScaledObject is Ready and out of fallback, but KEDA does not scale it.
        so = [{"metadata": {"name": "so-decode",
                            "annotations": {"autoscaling.keda.sh/paused": "true"}},
               "spec": {"scaleTargetRef": {"name": "ds-lite-decode"}, "minReplicaCount": 2,
                        "maxReplicaCount": 8, "triggers": [{"name": "conc", "metadata":
                                                            {"threshold": "1"}}]},
               "status": {"conditions": [{"type": "Ready", "status": "True"},
                                         {"type": "Fallback", "status": "False"},
                                         {"type": "Paused", "status": "True"}]}}]
        code, out = self.run_("uncached-concurrency", scaledobjects=so)
        self.assertIn("decode: so-decode is paused (autoscaling.keda.sh/paused): KEDA does "
                      "not act on the recommendations.", out)
        from scaling_advisor import deployed
        self.assertEqual(deployed.paused({"metadata": {"annotations": {
            "autoscaling.keda.sh/paused-replicas": "3"}}}),
            "paused at 3 replicas (autoscaling.keda.sh/paused-replicas)")
        self.assertEqual(deployed.paused({"status": {"conditions": [
            {"type": "Paused", "status": "True"}]}}), "paused (its Paused condition is True)")
        self.assertIsNone(deployed.paused({"metadata": {"annotations": {
            "autoscaling.keda.sh/paused": "false"}}}))
        self.assertIsNone(deployed.paused(None))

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
        self.assertIn("! The model also has prefill workloads, which the template does not "
                      "scale.", out)

    def test_flow_control_off_in_the_epp_config_fails(self):
        code, out = self.run_("queue")
        self.assertEqual(code, 1)
        self.assertIn("✗ pool queued: llm_d_epp_flow_control_queue_size needs Flow Control, "
                      "and the EPP does not enable it: the flowControl feature gate is off.", out)
        self.assertIn("Add `- flowControl` under featureGates in key epp.yaml of ConfigMap "
                      "ds-lite-router-epp (--config-file /config/epp.yaml)", out)
        self.assertIn("✗ queued: the query returns no series, and cannot: the EPP does not "
                      "emit llm_d_epp_flow_control_queue_size (see epp).", out)

    def test_flow_control_gate_in_config_or_flag(self):
        cfg = "featureGates:\n- flowControl\nplugins:\n- type: queue-scorer\n"
        code, out = self.run_("queue", epp_config=cfg)
        self.assertIn("Flow Control is on", out)
        self.assertNotIn("needs Flow Control", out)
        code, out = self.run_("queue", epp_args=["--config-file", "/config/epp.yaml",
                                                 "--feature-gates=flowControl"])
        self.assertIn("Flow Control is on", out)

    def test_flow_control_queue_histogram_before_traffic(self):
        gone = ["llm_d_epp_flow_control_request_queue_duration_seconds"]
        cfg = "featureGates:\n- flowControl\nplugins:\n- type: queue-scorer\n"
        code, out = self.run_("queue", epp_config=cfg, missing=gone)
        self.assertIn("That is expected until a request goes through the EPP's Flow Control "
                      "queue.", out)
        self.assertNotIn("expected while the feature is off", out)
        code, out = self.run_("queue", missing=gone)
        self.assertIn("That is expected while the feature is off.", out)

    def test_inflight_producer_created_for_a_scorer(self):
        code, out = self.run_("inflight")
        self.assertIn("✓ pool inflight: llm_d_epp_inflight_requests: the EPP runs an in-flight "
                      "producer (inflight-load-producer).", out)
        self.assertNotIn("can come back below zero", out)
        code, out = self.run_("inflight", epp_config="plugins:\n- type: queue-scorer\n")
        self.assertEqual(code, 1)
        self.assertIn("needs an inflight-load-producer, and the EPP runs none", out)

    def test_inflight_residue_warning_on_v1_0_0(self):
        code, out = self.run_(
            "inflight", epp_image="ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.0.0")
        self.assertIn("in-flight series of a removed endpoint can come back below zero", out)
        self.assertIn("Use an EPP of v1.1.0 or later (llm-d-router#3439 keeps them pruned)", out)

    def test_producer_name_must_match(self):
        cfg = "plugins:\n- type: inflight-load-producer\n  name: mine\n"
        code, out = self.run_("inflight", epp_config=cfg)
        self.assertEqual(code, 1)
        self.assertIn('selects producer_name="inflight-load-producer", and the EPP\'s in-flight '
                      'producer is named mine', out)

    def test_prefill_role_needs_a_prefill_profile(self):
        cfg = ("plugins:\n- type: approx-prefix-cache-producer\nschedulingProfiles:\n"
               "- name: default\n")
        code, out = self.run_("uncached-concurrency", epp_config=cfg)
        self.assertEqual(code, 1)
        self.assertIn('selects endpoint_role="prefill", which the EPP records only for a '
                      'scheduling profile named prefill', out)

    def test_built_in_default_configuration(self):
        code, out = self.run_("inflight", epp_args=["--pool-name", "ds-lite"])
        self.assertIn("configured by the EPP's built-in default configuration", out)
        self.assertIn("needs an inflight-load-producer, and the EPP runs none", out)

    def test_deployed_values_are_not_differences(self):
        code, out = self.run_("uncached-concurrency")
        self.assertIn("decode.maxReplicas 8 (default 6)", out)
        self.assertNotIn("maxReplicaCount 8 (the template says 6)", out)
        code, out = self.run_("uncached-concurrency", "--no-deployed")
        self.assertIn("maxReplicaCount 8 (the template says 6)", out)

    def test_overrides_are_not_differences(self):
        code, out = self.run_("uncached-concurrency", "--set", "decode.maxReplicas=10")
        self.assertIn("ScaledObject ds-lite-decode differs from the template: triggers", out)
        self.assertNotIn("maxReplicaCount 8 (the template says 10)", out)

    def test_no_pool_fails_early(self):
        code, out = self.run_("inflight", "-n", "elsewhere", "--pool", "nope")
        self.assertEqual(code, 1)
        self.assertIn("✗ no model behind pool nope in namespace elsewhere", out)


if __name__ == "__main__":
    unittest.main()

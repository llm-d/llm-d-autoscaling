import contextlib
import io
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from scaling_advisor import kube  # noqa: E402
from scaling_advisor.kube import Kube  # noqa: E402
from scaling_advisor import cli, coordinator, discover, engine, explain, formula, template, yamlsub  # noqa: E402

UNCACHED = template.load("uncached-concurrency")


def scalers(**values):
    v = {k: "X" for k in UNCACHED.needs()}
    v.update(values)
    return {s.name: s for s in template.instantiate(UNCACHED, v)}


def history(sc, reads, replicas, span=None):
    """reads(name, i, n) and replicas(i, n) give each point, oldest first."""
    n = (span or engine.lookback(sc)) // engine.HPA_SYNC + 1
    times = [1_000_000.0 + i * engine.HPA_SYNC for i in range(n)]
    return engine.History(times, {t.name: [reads(t.name, i, n) for i in range(n)]
                                  for t in sc.triggers},
                          [replicas(i, n) for i in range(n)])


def flat(values):
    return lambda name, i, n: values[name]


def run(sc, reads, replicas):
    d = engine.decide(sc, history(sc, reads, replicas))
    return d, explain.explain(d)


DECODE = {"conc": 600, "lam": 3, "gen": 6000, "ok": 3, "pods": 2, "kv": 0.3, "itl": 0.02}
PREFILL = {"offered": 30000, "comp": 30000, "done": 30000}


class Formula(unittest.TestCase):
    def ev(self, text, **env):
        return formula.evaluate(formula.parse(text), env)

    def test_arithmetic_and_precedence(self):
        self.assertEqual(self.ev("1 + 2 * 3 - 4 / 2"), 5)
        self.assertEqual(self.ev("2 ** 3 ** 2"), 512)
        self.assertEqual(self.ev("-a + 1", a=3), -2)

    def test_ternary_and_comparisons(self):
        f = "done > 0 ? offered * comp / done : offered"
        self.assertEqual(self.ev(f, done=0, offered=5, comp=1), 5)
        self.assertEqual(self.ev(f, done=10, offered=5, comp=2), 1)
        self.assertEqual(self.ev("a > 1 && b < 1 ? 1 : 0", a=2, b=0), 1)
        self.assertEqual(self.ev("a > 1 and not (b < 1) ? 1 : 0", a=2, b=0), 0)

    def test_functions(self):
        self.assertEqual(self.ev("max(1, 4, 2) + min(3, 2) + abs(-1) + ceil(0.2) + floor(1.8)"), 9)

    def test_division_by_zero_is_infinite(self):
        self.assertTrue(math.isinf(self.ev("1 / 0")))
        self.assertTrue(math.isnan(self.ev("0 / 0")))

    def test_errors(self):
        for bad in ("1 +", "max(1, 2", "foo(1)", "1 $ 2"):
            with self.assertRaises(formula.FormulaError):
                formula.parse(bad)

    def test_terms_split_the_outer_max(self):
        node, terms = formula.compile_formula("max(a, b * 2) / 4")
        self.assertEqual([formula.evaluate(t, {"a": 8, "b": 1}) for t in terms], [2, 0.5])
        self.assertEqual(len(formula.compile_formula("a / 4")[1]), 1)
        self.assertEqual(len(formula.compile_formula("max(a, max(b, c))")[1]), 3)


class Yaml(unittest.TestCase):
    def test_subset(self):
        doc = yamlsub.load("a: 1  # c\nb: 'x # y'\nc:\n  - k: v\n    n: 2.5\n  - plain\n"
                           "d: |\n  line1\n  line2\n")
        self.assertEqual(doc, {"a": 1, "b": "x # y", "c": [{"k": "v", "n": 2.5}, "plain"],
                               "d": "line1\nline2\n"})


class Template(unittest.TestCase):
    def test_needs_only_discovered_values(self):
        self.assertEqual(UNCACHED.needs(), ["decode.selector", "epp.selector", "prefill.epp.selector",
                                            "prefill.selector"])
        self.assertEqual(UNCACHED.roles(), ["prefill", "decode"])

    def test_instantiate_matches_the_scenario(self):
        s = scalers(**{"prefill.epp.selector": 'namespace="n",job="j"'})
        p, d = s["prefill"], s["decode"]
        self.assertEqual((p.min_replicas, p.max_replicas, d.min_replicas, d.max_replicas),
                         (2, 4, 2, 6))
        self.assertEqual(p.scale_up.window, 900)
        self.assertEqual(p.scale_down.policies[0].period, 600)
        self.assertEqual([x.type for x in d.scale_up.policies], ["Pods", "Percent"])
        self.assertIn('job="j",plugin_name="approx-prefix-cache-producer"', p.triggers[0].query)
        self.assertFalse(p.triggers[0].ignore_null)
        self.assertTrue(d.triggers[2].ignore_null)
        self.assertEqual(len(d.terms), 4)
        self.assertEqual(p.fallback_failures, 3)

    def test_set_overrides_a_default(self):
        d = scalers(**{"decode.maxReplicas": "9", "decode.concurrency": "274"})["decode"]
        self.assertEqual(d.max_replicas, 9)
        self.assertIn("conc / 274", d.formula)

    def test_set_a_keda_or_hpa_field(self):
        s = scalers(**{"keda.decode.fallback.failureThreshold": "5",
                       "keda.decode.trigger.conc.threshold": "2",
                       "keda.prefill.scaleDown.Pods.periodSeconds": "60",
                       "keda.decode.cooldownPeriod": "120",
                       # It wins over the parameter the field holds.
                       "keda.decode.maxReplicaCount": "11"})
        p, d = s["prefill"], s["decode"]
        self.assertEqual((d.fallback_failures, d.triggers[0].threshold, d.cooldown,
                          d.max_replicas), (5, 2.0, 120, 11))
        self.assertEqual(p.scale_down.policies[0].period, 60)
        # Without behavior in the template, the HPA's defaults are written out first.
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write("scalers:\n  - name: a\n    triggers:\n      - name: x\n"
                    "        type: prometheus\n        metadata:\n          query: up\n")
        try:
            a = template.instantiate(template.load(f.name), {"keda.a.scaleUp.tolerance": "0.05"})[0]
            self.assertEqual((a.scale_up.tolerance, a.scale_up.window,
                              [x.type for x in a.scale_up.policies]), (0.05, 0, ["Pods", "Percent"]))
        finally:
            os.unlink(f.name)
        for key, msg in (("keda.nope.minReplicaCount", "no scaler nope"),
                         ("keda.decode.bogus", "bogus is not a KEDA or HPA setting"),
                         ("keda.decode.trigger.nope.threshold", "no trigger nope"),
                         ("keda.prefill.scaleUp.Percent.value", "no Percent policy")):
            with self.subTest(key=key), self.assertRaisesRegex(template.TemplateError, msg):
                scalers(**{key: "1"})

    def test_missing_value_is_named(self):
        with self.assertRaisesRegex(template.TemplateError, "decode.selector"):
            template.instantiate(UNCACHED, {"prefill.selector": "x", "epp.selector": "y"})

    def test_formula_must_use_trigger_names(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write("scalers:\n  - name: a\n    advanced:\n      scalingModifiers:\n"
                    "        formula: x + y\n    triggers:\n      - name: x\n"
                    "        type: prometheus\n        metadata:\n          query: up\n")
        try:
            with self.assertRaisesRegex(template.TemplateError, "uses y"):
                template.instantiate(template.load(f.name), {})
        finally:
            os.unlink(f.name)

    def test_prefill_knee_peak_per_pod(self):
        cap = scalers(**{"prefill.peakLookback": "7d"})["prefill"].capacity
        self.assertEqual((cap.parameter, cap.lookback, cap.load, cap.slo, cap.scale),
                         ("prefill.knee", "7d", "", "", 0.7))
        self.assertIn('source="local_compute"}[1m]', cap.peak)
        self.assertTrue(cap.peak.startswith("sum by (pod) (max by (pod, engine)"))

    def test_peak_ttft_is_an_unknown_capacity_field(self):
        from dataclasses import replace
        t = replace(UNCACHED)
        t.text = t.text.replace("        peak: |", "        peakTTFT: 2\n        peak: |")
        with self.assertRaisesRegex(template.TemplateError, "unknown capacity field peakTTFT"):
            template.instantiate(t, {k: "X" for k in t.needs()})

    def test_peak_lookback_must_be_a_duration(self):
        with self.assertRaisesRegex(template.TemplateError, "lookback 1 day"):
            scalers(**{"prefill.peakLookback": "1 day"})


class Guides(unittest.TestCase):
    """The llm-d workload-autoscaling guides' ScaledObjects, as templates."""

    def build(self, name, **values):
        t = template.load(name)
        v = {k: "X" for k in t.needs()}
        v.update(values)
        return t, {sc.name: sc for sc in template.instantiate(t, v)}

    def test_every_builtin_parses(self):
        for name in template.builtin_names():
            t, scs = self.build(name)
            self.assertTrue(scs, name)
            self.assertIsNotNone(template.slos(t, {k: "X" for k in t.needs()}), name)

    def test_guide_constants(self):
        _, s = self.build("inflight")
        p = s["pool"]
        self.assertEqual((p.role, p.min_replicas, p.max_replicas), ("decode", 1, 8))
        self.assertEqual([(t.name, t.threshold) for t in p.triggers], [("inflight", 16)])
        self.assertEqual((p.scale_up.window, p.scale_up.policies[0].type), (300, "Percent"))
        _, s = self.build("queue")
        self.assertEqual([(t.name, t.threshold) for t in s["pool"].triggers],
                         [("queued", 1), ("running", 16)])
        _, s = self.build("saturation")
        sat = s["pool"].triggers[0]
        self.assertEqual((sat.metric_type, sat.threshold, s["pool"].max_replicas),
                         ("Value", 0.7, 10))
        _, s = self.build("token-aware")
        self.assertIn("/ 15928", s["pool"].triggers[0].query)
        self.assertEqual([t.threshold for t in s["pool"].triggers], [1.5, 0.8])
        self.assertEqual((s["pool"].scale_up.policies[0].value,
                          s["pool"].scale_up.policies[0].period), (1, 180))
        _, s = self.build("token-aware-pd")
        self.assertIn("/ 33821", s["prefill"].triggers[0].query)
        self.assertIn('endpoint_name=~".*prefill.*"', s["prefill"].triggers[0].query)
        self.assertEqual(s["decode"].triggers[0].threshold, 0.8)
        self.assertIsNone(s["decode"].flow)

    def test_fc_knee_peak_per_group(self):
        _, s = self.build("uncached-concurrency-fc", **{"prefill.deployment": "glm-5-prefill"})
        cap = s["prefill"].capacity
        self.assertEqual((cap.parameter, cap.lookback, cap.slo), ("prefill.knee", "24h", ""))
        self.assertTrue(cap.peak.startswith("sum by (group) (label_replace("), cap.peak)
        self.assertIn('"pod", "(glm-5-prefill-[0-9]+)(-[0-9]+)?"', cap.peak)

    def test_fc_gives_the_flow_control_queue_to_the_saturated_stage(self):
        _, s = self.build("uncached-concurrency-fc")
        pre, dec = s["prefill"], s["decode"]
        self.assertIn('plugin_name="prefill-prefix-producer",endpoint_role="prefill"',
                      pre.signal("offered").query)
        self.assertIn("/ 4", dec.signal("pods").query)
        _, u = self.build("uncached-concurrency", **{"decode.size": "4"})
        self.assertIn("/ 4", u["decode"].signal("pods").query)

        def now(sc, reads, replicas):
            p = engine.decide(sc, history(sc, flat(reads), lambda i, n: replicas)).now
            return p.ask, p.terms

        idle = {"conc": 300, "queued": 0, "satp": 0.3, "satd": 0.5, "lam": 10, "gen": 12500,
                "ok": 10, "pods": 10, "kv": 0.4, "itl": 0.05}
        self.assertEqual(now(dec, idle, 10), (5, [5, 0, 5, 5, 5]))
        # Decode at the router's cap: its backlog waits in the prefill EPP's queue.
        full = dict(idle, conc=640, queued=640, satd=1.0)
        self.assertEqual(now(dec, full, 10), (20, [10, 20, 5, 5, 5]))
        # The same queue behind a more saturated prefill is prefill's, not decode's.
        self.assertEqual(now(dec, dict(full, satp=1.2), 10), (10, [10, 0, 5, 5, 5]))
        # Prefill: a tenth of the prompt work is uncached, and 600 queued requests of 100k
        # tokens double it over the 60 s drain: 2e5 tokens/s over 0.7 x 63500 per replica.
        reads = {"offered": 1e6, "comp": 1e5, "done": 1e6, "plen": 1e5, "queued": 600,
                 "satp": 1.0, "satd": 0.5}
        self.assertEqual(now(pre, reads, 2), (5, [3, 3, 5]))
        self.assertEqual(now(pre, dict(reads, satp=0.4), 2), (3, [3, 3, 0]))

    def test_value_target_scales_the_whole_pool(self):
        _, s = self.build("saturation")
        sc = s["pool"]
        h = history(sc, lambda name, i, n: 1.4 if name == "saturation" else 0, lambda i, n: 2)
        d = engine.decide(sc, h)
        self.assertEqual(d.now.ask, 4)        # 2 replicas at twice the target
        h = history(sc, lambda name, i, n: 0.75 if name == "saturation" else 0,
                    lambda i, n: 2)
        self.assertEqual(engine.decide(sc, h).final, 2)   # within the 10 % tolerance

    def test_observed_signals_do_not_scale(self):
        _, s = self.build("inflight")
        sc = s["pool"]
        self.assertEqual([o.name for o in sc.observed], ["arriving", "finishing"])
        # A huge arrival rate is not a KEDA trigger: only the in-flight count sizes it.
        reads = {"inflight": 40, "arriving": 1e6, "finishing": 0}
        n = engine.lookback(sc) // engine.HPA_SYNC + 1
        h = engine.History([1_000_000.0 + 15 * i for i in range(n)],
                           {k: [v] * n for k, v in reads.items()}, [2] * n)
        self.assertEqual(engine.decide(sc, h).now.ask, 3)

    def test_work_rate_constants(self):
        for name, knee in (("work-rate", 20884), ("work-rate-fc", 21339)):
            t, s = self.build(name)
            p = s["pool"]
            self.assertEqual((p.role, p.min_replicas, p.max_replicas), ("decode", 1, 6), name)
            work = p.triggers[0]
            self.assertEqual((work.name, work.metric_type), ("work", "AverageValue"), name)
            self.assertAlmostEqual(work.threshold, 0.7 * knee, msg=name)
            self.assertEqual((p.scale_up.window, p.scale_up.policies[0].type,
                              p.scale_up.policies[0].period), (0, "Pods", 180), name)
            self.assertEqual((p.scale_down.window, p.scale_down.policies[0].period),
                             (300, 300), name)
            # The defaults are parenthesized in one `or vector()`; no vLLM series, no clamp.
            self.assertIn("or vector(8192 + 3.3 * 128))", work.query)
            self.assertNotIn("vllm:", work.query)
            self.assertNotIn("clamp", work.query)
            self.assertNotIn("0.001", work.query)
            self.assertIn("and on() (max(up{", work.query)
            self.assertIn("> 0)", work.query)
        off = self.build("work-rate")[1]["pool"].triggers[0].query
        on = self.build("work-rate-fc")[1]["pool"].triggers[0].query
        # The offered rate is the arrival counter, whatever Flow Control does: one query.
        self.assertEqual(on, off)
        self.assertIn("llm_d_epp_fairness_id_resolved_total", off)
        for q in (off, on):
            self.assertNotIn("llm_d_epp_request_total", q)
            self.assertNotIn("flow_control", q)
            self.assertNotIn("delta(", q)
        for name in ("work-rate", "work-rate-fc"):
            p = self.build(name)[1]["pool"]
            self.assertEqual((p.fallback_failures, p.fallback_replicas, p.fallback_behavior),
                             (3, 1, "currentReplicas"), name)
            self.assertFalse(p.triggers[0].ignore_null, name)

    def test_work_rate_parameters_and_calibration(self):
        common = {"work.target": "0.7", "work.decodeWeight": "3.3", "work.cachedWeight": "0",
                  "rate.window": "1m", "lengths.window": "1m",
                  "prompt.default": "8192", "output.default": "128", "guard.enabled": "1"}
        guard = {"work-rate": {"guard.waiting": "5", "guard.kv": "0.8"},
                 "work-rate-fc": {"guard.queue": "5", "guard.saturation": "1"}}
        for name, knee in (("work-rate", "20884"), ("work-rate-fc", "21339")):
            t = template.load(name)
            want = {**common, **guard[name], "work.knee": knee}
            for k, v in want.items():
                self.assertEqual(t.parameters.get(k), v, (name, k))
            # No longer read: the cached sources and the model length came from vLLM.
            for k in ("work.cachedSources", "maxModelLen"):
                self.assertNotIn(k, t.parameters, (name, k))
                self.assertNotIn(k, {c.parameter for c in t.calibration}, (name, k))
            docs = t.parameter_docs()
            hows = {c.parameter: c.how for c in t.calibration}
            # Every tunable parameter says what it is, and how to fit it unless it is a plain switch
            for k in want:
                self.assertTrue(docs.get(k), (name, k))
            for k in ("work.knee", "work.decodeWeight", "work.cachedWeight", "lengths.window",
                      "prompt.default", "output.default", *guard[name]):
                self.assertTrue(hows.get(k), (name, k))
            self.assertIn("ONE PLANT'S", docs["work.knee"], name)
            # The hold's Ready count is the EPP's, so no ready query is needed
            self.assertEqual(sorted(t.needs()), ["decode.requested", "decode.selector",
                                                  "epp.selector"], name)

    def test_flow_control_slo_is_optional(self):
        # The EPP deletes its Flow Control series after 5 idle minutes, so a missing
        # queue-duration histogram is no data yet, not a missed SLO.
        for name in template.builtin_names():
            t = template.load(name)
            s = template.slos(t, {k: "X" for k in t.needs()})
            for m in (s.metrics if s else []):
                if m.histogram.startswith("llm_d_epp_flow_control_"):
                    self.assertTrue(m.optional, f"{name} {m.name}")
    def test_per_replica_takes_arithmetic(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write("scalers:\n  - name: a\n    flow:\n      incoming: x\n      outgoing: x\n"
                    "      backlog: x\n      perReplica: 15928 * 1.5\n    triggers:\n"
                    "      - name: x\n        type: prometheus\n        metadata:\n"
                    "          query: up\n")
        try:
            sc = template.instantiate(template.load(f.name), {})[0]
            self.assertAlmostEqual(sc.flow.per_replica, 23892)
        finally:
            os.unlink(f.name)


class Engine(unittest.TestCase):
    def setUp(self):
        s = scalers()
        self.prefill, self.decode = s["prefill"], s["decode"]

    def test_scale_up_names_the_deciding_signal(self):
        d, e = run(self.decode, flat(dict(DECODE, conc=1500)), lambda i, n: 2)
        self.assertEqual(d.final, 3)
        self.assertEqual(e.headline, "add 1 replica: 2 → 3")
        self.assertIn("Decode needs 3 replicas for the requests in progress", e.reasons[0])

    def test_capped_at_max(self):
        d, e = run(self.decode, flat(dict(DECODE, conc=4000)), lambda i, n: 6)
        self.assertEqual(d.final, 6)
        self.assertIn("needs 8 replicas for the requests in progress but is capped at 6",
                      e.reasons[0])

    def test_growing_into_the_maximum_is_a_warning(self):
        d, e = run(self.decode, flat(dict(DECODE, conc=4000)), lambda i, n: 2)
        self.assertEqual(e.headline, "add 4 replicas: 2 → 6, the maximum; the signals ask for "
                                     "8 replicas")
        self.assertEqual(e.severity, "warning")

    def test_missing_signal_is_a_warning(self):
        d, e = run(self.decode, lambda name, i, n: None if name == "conc" else DECODE[name],
                   lambda i, n: 2)
        self.assertEqual(e.severity, "warning")

    def test_scale_up_policy_limits_the_step(self):
        d, e = run(self.decode, flat(dict(DECODE, conc=4000)), lambda i, n: 2)
        self.assertEqual(d.final, 6)      # max(+4 pods, +100 %) from 2
        d, e = run(self.prefill, flat({k: 120000 for k in PREFILL}), lambda i, n: 2)
        self.assertEqual(d.final, 3)
        self.assertIn("adds at most 1 replica every 5 minutes", " ".join(e.reasons))

    def test_floor_at_min(self):
        d, e = run(self.decode, flat(dict(DECODE, conc=10, lam=0.1)), lambda i, n: 2)
        self.assertEqual(d.final, 2)
        self.assertEqual(e.headline, "keep 2 replicas (the minimum); the signals ask for 1 replica")
        self.assertEqual(e.severity, "")
        self.assertEqual((d.bound, d.unbounded), ("min", 1))
        self.assertIn("Only its minimum of 2 replicas holds it: without it, this configuration "
                      "would scale decode down to 1 now.", " ".join(e.reasons))

    def test_min_overrules_the_scale_down_window(self):
        d, e = run(self.prefill, lambda n, i, N: PREFILL[n] if i > N - 16 else 80000.0,
                   lambda i, n: 2)
        # The recent peak asked for 3: without the minimum, the 1-hour window would still
        # hold 2, so the minimum is not the only thing holding it.
        self.assertEqual((d.final, d.limited_by, d.unbounded), (2, "", 2))
        self.assertIn("Even without its minimum of 2 replicas, this configuration would not "
                      "scale down yet: it removes replicas only after 1 hour of lower demand.",
                      " ".join(e.reasons))

    def test_capped_says_what_the_maximum_holds_back(self):
        d, e = run(self.decode, flat(dict(DECODE, conc=4500)), lambda i, n: 6)
        self.assertEqual((d.final, d.bound, d.unbounded), (6, "max", 9))
        self.assertEqual(e.headline, "at its maximum of 6 replicas; the signals ask for 9 replicas")
        self.assertEqual(e.severity, "warning")
        self.assertIn("Only its maximum of 6 replicas holds it: without it, this configuration "
                      "would scale decode up to 9 now.", " ".join(e.reasons))

    def test_no_bound_note_when_the_bounds_do_not_bind(self):
        d, e = run(self.decode, flat(dict(DECODE, conc=1500)), lambda i, n: 2)
        self.assertEqual((d.bound, d.unbounded), ("", None))
        self.assertEqual(e.headline, "add 1 replica: 2 → 3")

    def test_tolerance_holds_a_small_change(self):
        d, e = run(self.decode, flat(dict(DECODE, conc=1050)), lambda i, n: 2)
        self.assertEqual(d.final, 2)
        self.assertIn("too small to act on", e.reasons[0])

    def test_scale_up_stabilization_waits(self):
        hi = {k: 120000 for k in PREFILL}
        reads = lambda name, i, n: hi[name] if i > n - 25 else 30000  # noqa: E731
        d, e = run(self.prefill, reads, lambda i, n: 2)
        self.assertEqual(d.final, 2)
        self.assertEqual(d.limited_by, "stabilization-up")
        self.assertIn("for only 6 minutes", " ".join(e.reasons))
        self.assertIn("after 15 minutes of sustained demand", " ".join(e.reasons))

    def test_scale_down_stabilization_keeps_the_recent_peak(self):
        low = dict(DECODE, conc=100, lam=0.5, gen=1000, ok=0.5)
        reads = lambda name, i, n: low[name] if i > n - 8 else dict(DECODE, conc=1500)[name]  # noqa
        d, e = run(self.decode, reads, lambda i, n: 4)
        self.assertEqual(d.final, 3)
        self.assertIn("removes replicas only after 5 minutes of lower demand",
                      " ".join(e.reasons))

    def test_scale_down_waits_after_a_recent_removal(self):
        low = dict(DECODE, conc=100, lam=0.5, gen=1000, ok=0.5)
        d, e = run(self.decode, flat(low), lambda i, n: 4 if i < n - 4 else 3)
        self.assertEqual(d.final, 3)
        self.assertIn("used that allowance, so it waits", " ".join(e.reasons))

    def test_missing_signal_holds_then_falls_back(self):
        gone = lambda k: (lambda name, i, n: None if name == k and i > n - k_n[0] else  # noqa
                          DECODE[name])
        k_n = [3]
        d, e = run(self.decode, gone("conc"), lambda i, n: 3)
        self.assertEqual((d.final, d.limited_by), (3, "error"))
        self.assertIn("After 2 more failed reads, KEDA falls back", " ".join(e.reasons))
        k_n[0] = 5
        d, e = run(self.decode, gone("conc"), lambda i, n: 3)
        self.assertTrue(d.now.fallback)
        self.assertEqual(d.final, 3)      # currentReplicasIfHigher
        self.assertIn("fallback applies", e.reasons[0])

    def test_or_vector_zero_trigger_tolerates_no_data(self):
        d, _ = run(self.decode, lambda name, i, n: None if name == "itl" else DECODE[name],
                   lambda i, n: 2)
        self.assertNotEqual(d.limited_by, "error")

    def test_idle(self):
        d, e = run(self.prefill, flat({k: 0.0 for k in PREFILL}), lambda i, n: 2)
        self.assertEqual(d.final, 2)
        self.assertIn("no load reaches this role", e.reasons[0])

    def test_current_above_max(self):
        d, e = run(self.prefill, flat(PREFILL), lambda i, n: 7)
        self.assertEqual(d.final, 4)
        self.assertIn("more replicas than the maximum of 4", e.reasons[0])

    def test_scale_to_zero_after_cooldown(self):
        sc = scalers(**{"decode.minReplicas": "0"})["decode"]
        zero = {k: 0.0 for k in DECODE}
        d, e = run(sc, flat(zero), lambda i, n: 2)
        self.assertEqual(d.final, 0)
        self.assertIn("scales this role to zero", e.reasons[0])

    def test_no_reason_uses_math(self):
        cases = [(self.decode, dict(DECODE, conc=c)) for c in (10, 600, 1050, 1500, 4000)]
        for sc, vals in cases:
            for r in run(sc, flat(vals), lambda i, n: 2)[1].reasons:
                self.assertNotRegex(r, r"[*/=<>]|\d\.\d")


TWO_TRIGGERS = """
scalers:
  - name: decode
    minReplicaCount: ${min}
    maxReplicaCount: 10
    cooldownPeriod: 600
    fallback:
      failureThreshold: ${threshold}
      replicas: 2
      behavior: ${behavior}
    advanced:
      horizontalPodAutoscalerConfig:
        behavior:
          scaleDown:
            stabilizationWindowSeconds: 60
            tolerance: 0.3
    triggers:
      - name: queue
        type: prometheus
        says: the queued requests
        metadata:
          query: q
          threshold: "20"
          ignoreNullValues: "false"
      - name: kv
        type: prometheus
        says: the KV cache use
        metadata:
          query: k
          threshold: "0.9"
"""


def two_triggers(min_="1", threshold="3", behavior="static"):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        f.write(TWO_TRIGGERS)
    try:
        return template.instantiate(template.load(f.name), {
            "min": min_, "threshold": threshold, "behavior": behavior})[0]
    finally:
        os.unlink(f.name)


class ZeroCooldown(unittest.TestCase):
    def setUp(self):
        self.sc = two_triggers(min_="0")
        self.sc.fallback = False
        self.sc.cooldown = 300
        self.sc.triggers = self.sc.triggers[:1]

    def test_failed_reads_hold_even_at_zero(self):
        for value, reason in [(engine.Missing("HTTP 503"), "HTTP 503"), (None, "no value")]:
            for current in (6, 0):
                with self.subTest(reason=reason, current=current):
                    d, e = run(self.sc, flat({"queue": value}), lambda i, n: current)
                    self.assertEqual((d.final, d.limited_by), (current, "error"))
                    self.assertIn("the queued requests", e.reasons[0])
                    self.assertIn(reason, e.reasons[0])
                    self.assertNotIn("idle", " ".join(e.reasons))

    def test_inactive_error_still_enforces_maximum(self):
        sc = two_triggers(min_="0")
        sc.fallback = False
        d, _ = run(sc, flat({"queue": engine.Missing("HTTP 503"), "kv": 0.0}),
                   lambda i, n: 12)
        self.assertEqual((d.final, d.limited_by), (10, "current-above-max"))

    def test_missing_formula_input_with_zero_minimum(self):
        sc = scalers()["decode"]
        sc.min_replicas = 0
        sc.fallback = False
        for current in (4, 0):
            with self.subTest(current=current):
                d, e = run(sc, flat(dict(DECODE, conc=engine.Missing("HTTP 503"))),
                           lambda i, n: current)
                self.assertEqual((d.final, d.limited_by), (current, "error"))
                reasons = " ".join(e.reasons)
                self.assertIn("KEDA cannot compute the formula while a signal is missing", reasons)
                self.assertIn("keeps the current size" if current else "keeps this role at zero", reasons)

    def test_recovery_scales_to_zero_when_cooldown_elapsed_during_outage(self):
        def reads(name, i, n):
            if i == 1:
                return 10.0
            return engine.Missing("HTTP 503") if 1 < i < n - 1 else 0.0

        h = history(self.sc, reads, lambda i, n: 6, span=330)
        at = [t // engine.HPA_SYNC for t in (315, 330)]
        outage, recovered = engine.replay(self.sc, h, at)
        self.assertEqual((outage.idle_for, outage.final, outage.limited_by), (300, 6, "error"))
        self.assertEqual((recovered.final, recovered.limited_by), (0, "zero"))

    def test_other_trigger_can_grow(self):
        sc = two_triggers(min_="0")
        sc.fallback = False
        for activation in (0, 5):
            with self.subTest(activation=activation):
                sc.triggers[1].activation = activation
                d, _ = run(sc, flat({"queue": engine.Missing("HTTP 503"), "kv": 4.5}),
                           lambda i, n: 4)
                self.assertEqual(d.final, 5)

    def test_fallback_can_grow(self):
        self.sc.fallback = True
        d, _ = run(self.sc, flat({"queue": engine.Missing("HTTP 503")}), lambda i, n: 1)
        self.assertTrue(d.now.fallback)
        self.assertEqual(d.final, 2)


class Review(unittest.TestCase):
    """KEDA and HPA details checked against their sources."""

    def test_nan_reads_zero_with_ignore_null(self):
        sc = two_triggers()
        d, _ = run(sc, lambda n, i, N: math.nan if n == "kv" else 40.0, lambda i, n: 2)
        self.assertEqual((d.final, d.limited_by), (2, ""))

    def test_failures_count_per_trigger(self):
        sc = scalers(**{"decode.fallbackReplicas": "5"})["decode"]
        # conc and lam fail on alternate syncs: neither fails twice in a row.
        reads = lambda n, i, N: None if (n == "conc" and i % 2) or (n == "lam" and not i % 2) \
            else DECODE[n]  # noqa: E731
        sc.fallback_failures = 1
        dec, _ = run(sc, reads, lambda i, n: 2)
        self.assertFalse(dec.now.fallback)

    def test_threshold_zero_falls_back_on_the_first_failure(self):
        sc = two_triggers(threshold="0", behavior="static")
        d, e = run(sc, lambda n, i, N: None if n == "queue" and i == N - 1 else 1.0,
                   lambda i, n: 6)
        self.assertTrue(d.now.fallback)
        self.assertIn("fallback applies: 2 replicas", " ".join(e.reasons))

    def test_lookback_covers_the_fallback_threshold(self):
        sc = two_triggers(threshold="400")
        self.assertGreaterEqual(engine.lookback(sc), 401 * engine.HPA_SYNC)

    def test_invalid_metric_blocks_only_scale_down(self):
        sc = two_triggers()
        gone = lambda v: lambda n, i, N: None if n == "queue" and i == N - 1 else v  # noqa: E731
        d, e = run(sc, gone(0.1), lambda i, n: 4)
        self.assertEqual((d.final, d.limited_by), (4, "error"))
        self.assertIn("does not remove replicas while a signal is missing", " ".join(e.reasons))
        d, e = run(sc, gone(4.5), lambda i, n: 4)
        self.assertEqual(d.final, 5)
        self.assertIn("goes on with the other signals", e.reasons[0])

    def test_min_zero_keeps_one_until_cooldown(self):
        sc = two_triggers(min_="0")
        reads = lambda n, i, N: 0.0 if i > N - 10 else 40.0  # noqa: E731
        d, _ = run(sc, reads, lambda i, n: 2)
        self.assertEqual(d.final, 1)       # HPA floor is 1; idle for 2 minutes, cooldown 10
        d, e = run(sc, flat({"queue": 0.0, "kv": 0.0}), lambda i, n: 1)
        self.assertEqual(d.final, 0)
        self.assertIn("scales this role to zero", e.reasons[0])

    def test_fallback_goes_through_the_tolerance(self):
        sc = scalers(**{"decode.fallbackReplicas": "11", "decode.maxReplicas": "20"})["decode"]
        d, _ = run(sc, lambda n, i, N: None if n == "conc" else DECODE[n], lambda i, n: 10)
        self.assertTrue(d.now.fallback)
        self.assertEqual(d.final, 10)

    def test_tolerance_is_per_direction(self):
        sc = two_triggers()             # scale down tolerance 0.3, scale up 0.1
        d, e = run(sc, flat({"queue": 60.0, "kv": 0.1}), lambda i, n: 4)
        self.assertEqual(d.final, 4)    # asks 3 of 4: within 30 percent
        self.assertIn("within 30 percent", e.reasons[0])
        d, _ = run(sc, flat({"queue": 90.0, "kv": 0.1}), lambda i, n: 4)
        self.assertEqual(d.final, 5)    # asks 5 of 4: beyond 10 percent

    def test_fallback_behavior_is_described(self):
        for behavior, words in (("currentReplicas", "the current size"),
                                ("currentReplicasIfLower", "or the current size if smaller")):
            sc = two_triggers(threshold="0", behavior=behavior)
            _, e = run(sc, lambda n, i, N: None if n == "queue" else 1.0, lambda i, n: 6)
            self.assertIn(words, " ".join(e.reasons))

    def test_formula_dialect(self):
        self.assertEqual(formula.evaluate(formula.parse("-a ** 2"), {"a": 2}), -4)
        self.assertEqual(formula.evaluate(formula.parse("round(-2.5)"), {}), -3)
        with self.assertRaises(formula.FormulaError):
            formula.parse("a % 2")

    def test_pod_regex_is_anchored(self):
        import re as _re
        rx = _re.compile(discover.pod_regex("x-decode"))
        self.assertTrue(rx.fullmatch("x-decode-7d9f6c5b4-abcde"))
        self.assertFalse(rx.fullmatch("x-decode-canary-7d9f6c5b4-abcde"))

    def test_pod_regex_matches_cut_pod_names(self):
        import re as _re

        def pod(deployment, template_hash):
            # The API server cuts "<replicaset>-" to 58 characters and appends 5 more.
            return f"{deployment}-{template_hash}-"[:58] + "x7k2p"

        long_name = "ms-inference-scheduling-llm-d-modelservice-decode"
        self.assertEqual(pod(long_name, "8ff7fd5b8c"),
                         long_name + "-8ff7fd5bx7k2p")     # no hyphen before the suffix
        names = [long_name] + ["a" * n for n in range(40, 64)]
        for name in names:
            for h in ("5f6d7c8", "5f6d7c8b94"):
                rx = _re.compile(discover.pod_regex(name))
                self.assertTrue(rx.fullmatch(pod(name, h)), pod(name, h))
        rx = _re.compile(discover.pod_regex(long_name))
        self.assertFalse(rx.fullmatch(pod(long_name + "-canary", "5f6d7c8b94")))
        self.assertFalse(rx.fullmatch(pod(long_name + "-experimental", "5f6d7c8b94")))
        self.assertFalse(rx.fullmatch(pod(long_name.replace("decode", "prefill"), "5f6d7c8b94")))


class CLI(unittest.TestCase):
    """End to end: discovery, Prometheus through the service proxy, and the report."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake = HERE / "fake_kubectl.py"
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.env = {"SCALING_ADVISOR_KUBECTL": str(fake),
                    "SCALING_ADVISOR_CONFIG": os.path.join(self.tmp.name, "config.json"),
                    "NO_COLOR": "1"}

    def tearDown(self):
        kube.stop_proxies()
        self.tmp.cleanup()

    def cli(self, *argv, **fake):
        env = dict(self.env)
        env.update({f"FAKE_{k.upper()}": v if isinstance(v, str) else json.dumps(v)
                    for k, v in fake.items()})
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(list(argv))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return code, out.getvalue(), err.getvalue()

    def test_discover_without_cluster_scope(self):
        # Not allowed to list across namespaces: it searches the context's namespace.
        code, out, _ = self.cli("discover", no_cluster_scope="1", namespace="llm-d")
        self.assertEqual(code, 0, out)
        self.assertIn("searched llm-d", out)
        self.assertIn("Model DeepSeek-V2-Lite", out)
        code, out, _ = self.cli("discover", "-n", "llm-d", no_cluster_scope="1")
        self.assertEqual(code, 0, out)
        self.assertNotIn("searched", out)
        code, _, err = self.cli("show", "uncached-concurrency", "--no-prom",
                                no_cluster_scope="1", namespace="team-a")
        self.assertNotEqual(code, 0)
        # The fake runs the same workloads in every namespace, with no pool in team-a.
        self.assertIn("no InferencePool or EPP picks the pods of model DeepSeek-V2-Lite in team-a",
                      err)

    def test_discover_from_epp_pods(self):
        # No read access to InferencePools: the EPP pod names the pool, which fronts the
        # namespace's one model.
        code, out, err = self.cli("discover", no_pool_access="1")
        self.assertEqual(code, 0, out)
        self.assertIn("Model DeepSeek-V2-Lite  in llm-d, Deployments\n"
                      "  pool     ds-lite: EPP ds-lite-router-epp\n", out)
        self.assertIn("decode   Deployment ds-lite-decode: 2 replicas", out)
        self.assertIn("InferencePool ds-lite cannot be read, so it comes from EPP pod "
                      "ds-lite-router-epp-7d9f8c6b5-x7k2p", err)
        code, out, err = self.cli("discover", no_pool_access="1", no_cluster_scope="1",
                                namespace="llm-d")
        self.assertEqual(code, 0, out)
        self.assertIn("Model DeepSeek-V2-Lite", out)
        # An EPP without a pool picks its model servers with --endpoint-selector, and is
        # named after its Deployment.
        code, out, err = self.cli("discover", no_pool_access="1", epp_args=[
            "--endpoint-selector", "llm-d.ai/inference-serving=true,tier!=canary",
            "--config-file", "/config/epp.yaml"])
        self.assertEqual(code, 0, out)
        self.assertIn("pool     ds-lite-router-epp: EPP ds-lite-router-epp", out)
        self.assertIn("prefill  Deployment ds-lite-prefill", out)

    def test_leaderworkersets(self):
        # The roles run as LeaderWorkerSets: a replica is a group, its GPUs the group's.
        code, out, _ = self.cli("discover", lws="1")
        self.assertEqual(code, 0, out)
        self.assertIn("decode   LeaderWorkerSet ds-lite-5a369303-decode of DisaggregatedSet "
                      "ds-lite: 2 groups of 4 pods, 2 ready, 32 GPUs each", out)
        self.assertIn('decode.selector = namespace="llm-d",pod=~"ds-lite-5a369303-decode-'
                      '[0-9]+(-[0-9]+)?",role="decode"', out)
        self.assertIn("decode.size = 4", out)
        log = os.path.join(self.tmp.name, "kubectl.log")
        code, out, err = self.cli("run", "uncached-concurrency", "--once", lws="rollout",
                                  kubectl_log=log)
        self.assertEqual(code, 0, out + err)
        self.assertIn("a replica is a group of 4 pods", out)
        self.assertIn("DisaggregatedSet ds-lite runs 2 revisions (ds-lite-5a369303-decode, "
                      "ds-lite-9c1e2f00-decode); following ds-lite-5a369303-decode", err)
        with open(log) as f:
            calls = f.read()
        self.assertIn("kube_statefulset_replicas", calls)
        self.assertNotIn("kube_deployment_spec_replicas", calls)

    def test_leaderworkersets_with_hash_identity(self):
        # groupIdentity Hash: each LeaderWorkerSet manages its leaders through a Deployment
        # of its own name. One workload per role; pods <leader pod> and <leader pod>-<worker>;
        # replicas from that Deployment.
        code, out, err = self.cli("discover", lws="hash")
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("2 decode workloads", out + err)
        self.assertIn("decode   LeaderWorkerSet ds-lite-5a369303-decode of DisaggregatedSet "
                      "ds-lite: 2 groups of 4 pods", out)
        self.assertIn('decode.selector = namespace="llm-d",pod=~"ds-lite-5a369303-decode-'
                      '[0-9a-z]+-[0-9a-z]{5}(-[0-9]+)?"', out)
        self.assertIn("decode.size = 4", out)
        import re as _re
        rx = _re.compile(discover.pod_regex("ds-lite-5a369303-decode", "LeaderWorkerSet", "Hash"))
        self.assertTrue(rx.fullmatch("ds-lite-5a369303-decode-5d9bbd7877-895b6"))     # leader
        self.assertTrue(rx.fullmatch("ds-lite-5a369303-decode-5d9bbd7877-895b6-3"))   # worker
        self.assertFalse(rx.fullmatch("ds-lite-5a369303-decode-0"))                    # Ordinal
        log = os.path.join(self.tmp.name, "kubectl.log")
        code, out, err = self.cli("run", "uncached-concurrency", "--once", lws="hash",
                                  kubectl_log=log)
        self.assertEqual(code, 0, out + err)
        with open(log) as f:
            calls = f.read()
        self.assertIn("kube_deployment_spec_replicas", calls)
        self.assertNotIn("kube_statefulset_replicas", calls)

    def test_the_routed_epp_wins(self):
        code, out, err = self.cli("discover", "--no-prom", no_pool_access="1", epps="1")
        self.assertEqual(code, 0, out)
        self.assertIn("pool     ds-lite: EPP ds-lite-router-epp\n", out)
        self.assertIn("EPP Deployments ds-lite-router-epp and ds-lite-epp-old name the same "
                      "pool; the advisor uses ds-lite-router-epp, because a proxy that a "
                      "Service routes to names its Service ds-lite-router-epp-headless", err)

    def test_the_model_the_pods_run(self):
        # The llm-d.ai/model label of the role workloads names the model, and its value.
        code, out, _ = self.cli("discover", "--no-prom")
        self.assertEqual(code, 0, out)
        self.assertIn("Model DeepSeek-V2-Lite  in llm-d, Deployments\n", out)
        self.assertIn("model = DeepSeek-V2-Lite\n", out)
        # LeaderWorkerSets carry it too: the model is the DisaggregatedSet's.
        code, out, _ = self.cli("discover", "--no-prom", lws="1")
        self.assertEqual(code, 0, out)
        self.assertIn("Model DeepSeek-V2-Lite  in llm-d, DisaggregatedSet ds-lite\n", out)
        # Roles that run different models are two models, each behind the pool.
        code, out, err = self.cli("discover", "--no-prom",
                                  models={"prefill": "DeepSeek-V2-Lite", "decode": "Qwen3-32B"})
        self.assertEqual(code, 0, err)
        self.assertIn("Model DeepSeek-V2-Lite", out)
        self.assertIn("Model Qwen3-32B", out)
        # Workloads with no model label: the model is named after the pool that picks them.
        code, out, err = self.cli("discover", "--no-prom", model="")
        self.assertEqual(code, 0, out)
        self.assertIn("Model ds-lite  in llm-d, Deployments\n", out)
        self.assertIn("its pods carry no llm-d.ai/model label, so the model is named after "
                      "InferencePool ds-lite", err)

    def test_the_model_of_the_template(self):
        # Templates name the model their constants were calibrated for.
        self.assertEqual(template.load("token-aware-pd").model, "gpt-oss-120b")
        self.assertEqual(template.load("token-aware").model, "Qwen3-32B")
        self.assertEqual(template.load("uncached-concurrency").model, "DeepSeek-V2-Lite")
        self.assertEqual(template.load("uncached-concurrency-fc").model, "GLM-5.3")
        self.assertEqual(template.load("inflight").model, "")     # the guide pins no model

    def test_a_template_calibrated_for_another_model_warns(self):
        # The stack runs DeepSeek-V2-Lite: uncached-concurrency matches it, token-aware-pd
        # was calibrated for gpt-oss-120b and says so.
        code, _, err = self.cli("run", "uncached-concurrency", "--once")
        self.assertEqual(code, 0, err)
        self.assertNotIn("calibrated for", err)
        code, _, err = self.cli("run", "token-aware-pd", "--once")
        self.assertEqual(code, 0, err)
        self.assertIn("the template's constants were calibrated for gpt-oss-120b; "
                      "this is DeepSeek-V2-Lite", err)

    def test_epp_order_without_a_routed_proxy(self):
        class K:
            def json(self, args, timeout=0):
                if args[1] == "services":
                    return {"items": [{"metadata": {"name": "b"},
                                       "spec": {"selector": {"app": "b"}}}]}
                return {"items": []}
        r = discover._Routes(K(), "ns")
        a = {"deployment": "a", "labels": {"app": "a"}, "ready": 3, "newest": "2"}
        b = {"deployment": "b", "labels": {"app": "b"}, "ready": 1, "newest": "1"}
        self.assertEqual(r.pick([a, b])[0]["deployment"], "b")     # a Service selects it
        c = {"deployment": "c", "labels": {"app": "c"}, "ready": 3, "newest": "1"}
        best, why = r.pick([a, c])
        self.assertEqual(best["deployment"], "a")                  # the newest of equals
        self.assertIn("because it is the newest", why)

    def test_coordinator_in_front_of_one_pool(self):
        # One EPP for every phase, with the Coordinator in front of the model.
        code, out, err = self.cli("discover", coordinator="1")
        self.assertEqual(code, 0, out + err)
        self.assertIn("pool     ds-lite: EPP ds-lite-router-epp\n", out)
        self.assertIn("coordinator Deployment llm-d-coordinator: conditional-decode → prefill "
                      "→ decode, 1 ready", out)
        self.assertIn('coordinator.selector = namespace="llm-d",pod=~"llm-d-coordinator-'
                      '[0-9a-z]+-[0-9a-z]{5}"', out)
        self.assertIn('prefill.epp.selector = namespace="llm-d",job="ds-lite-router-epp"', out)
        code, _, err = self.cli("show", "uncached-concurrency", "--no-prom",
                                "--set", "coordinator.deployment=nope", coordinator="1")
        self.assertNotEqual(code, 0)
        self.assertIn("no Coordinator Deployment llm-d/nope", err)
        # A template need not use coordinator.deployment for --set to name it.
        code, _, err = self.cli("show", "uncached-concurrency", "--no-prom",
                                "--set", "coordinator.deployment=llm-d-coordinator",
                                coordinator="1")
        self.assertEqual(code, 0, err)

    def test_coordinator_with_an_epp_per_role(self):
        # One InferencePool and EPP per role: both front the one model.
        for fake in ({}, {"no_pool_access": "1"}):
            code, out, err = self.cli("discover", coordinator="3epp", **fake)
            self.assertEqual(code, 0, out + err)
            self.assertIn("Model DeepSeek-V2-Lite  in llm-d, Deployments\n"
                          "  pool     ds-lite-prefill (prefill): EPP ds-lite-prefill-epp\n"
                          "  pool     ds-lite-decode (decode): EPP ds-lite-decode-epp\n", out)
            self.assertIn("prefill  Deployment ds-lite-prefill: 2 replicas", out)
            self.assertIn("decode   Deployment ds-lite-decode: 2 replicas", out)
            self.assertIn('epp.selector = namespace="llm-d",job=~"ds-lite-decode-epp|'
                          'ds-lite-prefill-epp"', out)
            self.assertIn('prefill.epp.selector = namespace="llm-d",job="ds-lite-prefill-epp"',
                          out)
            self.assertIn("coordinator Deployment llm-d-coordinator", out)
        self.assertIn("InferencePool ds-lite-prefill cannot be read, so it comes from EPP pod",
                      err)

    def test_check_behind_a_coordinator(self):
        code, out, err = self.cli("check", "token-aware-pd", coordinator="3epp")
        out = " ".join(out.split())
        self.assertIn("✓ Model DeepSeek-V2-Lite in llm-d: Deployments, behind InferencePools "
                      "ds-lite-prefill (prefill, EPP ds-lite-prefill-epp), ds-lite-decode "
                      "(decode, EPP ds-lite-decode-epp), and Coordinators llm-d-coordinator.",
                      out)
        self.assertNotIn("! Coordinator llm-d-coordinator sends", out)
        # Each role's triggers are checked against its own EPP's configuration.
        self.assertIn("✓ Deployment ds-lite-prefill-epp runs", out)
        self.assertIn("✓ Deployment ds-lite-decode-epp runs", out)
        self.assertIn("✓ Deployment llm-d-coordinator runs ghcr.io/llm-d/llm-d-router-"
                      "coordinator:v1.0.0, 1 of 1 ready, configured by key coordinator.yaml of "
                      "ConfigMap llm-d-coordinator-config (--config /etc/coordinator/"
                      "coordinator.yaml): conditional-decode → prefill → decode.", out)
        self.assertIn("! prefill arriving: llm_d_epp_request_total counts each phase the "
                      "Coordinator sends through the EPP, up to 3 times per client request", out)
        self.assertNotIn("read llm_d_coordinator_request_total", out)
        code, out, err = self.cli("check", "token-aware-pd", coordinator="1",
                                  coordinator_config="pipeline:\n  steps:\n  - type: prefill\n")
        out = " ".join(out.split())
        self.assertIn("! decode: the pipeline has no decode step, so the Coordinator sends "
                      "decode no work.", out)
        self.assertNotIn("counts each phase", out)

    def test_request_rate_from_the_one_epp_a_request_reaches_once(self):
        # lam reads prefill.epp.selector: the prefill EPP sees each request once when no
        # conditional-decode decides whether prefill runs.
        code, out, err = self.cli("check", "uncached-concurrency", coordinator="3epp",
                                  coordinator_config="pipeline:\n  steps:\n  - type: render\n"
                                                     "  - type: prefill\n  - type: decode\n")
        out = " ".join(out.split())
        self.assertIn("render → prefill → decode.", out)
        self.assertNotIn("counts each phase", out)
        code, out, err = self.cli("check", "uncached-concurrency", coordinator="3epp")
        self.assertIn("! decode lam: llm_d_epp_request_total counts each phase the Coordinator "
                      "sends through the prefill EPP, which the pipeline does not call exactly "
                      "once per request", " ".join(out.split()))

    def test_coordinator_found_by_its_image(self):
        class K:
            def json(self, args, timeout=0):
                if args[1] == "deployments":
                    return {"items": [co]}
                return {"data": {"coordinator.yaml": "pipeline:\n  steps:\n  - type: decode\n"}}
        co = {"metadata": {"name": "co"}, "spec": {"template": {"spec": {"containers": [
            {"name": "main", "image": "ghcr.io/llm-d/llm-d-router-coordinator:v1.0.0",
             "volumeMounts": [{"name": "c", "mountPath": "/config/coordinator"}]}],
            "volumes": [{"name": "c", "configMap": {"name": "cfg"}}]}}}}
        [c] = coordinator.find(K(), "ns")       # found by its image, default --config
        self.assertEqual((c.steps, c.roles(), c.calls(), c.error), (["decode"], ["decode"], 1, ""))

    def test_coordinator_pipeline(self):
        c = coordinator.Coordinator("co", "ns")
        coordinator.parse("pipeline:\n  steps:\n  - type: render\n  - type: conditional-decode\n"
                          "  - type: encode\n  - type: prefill\n  - type: decode\n", c)
        self.assertEqual(c.roles(), ["decode", "encode", "prefill"])
        self.assertEqual(c.calls(), 4)
        self.assertFalse(c.once("prefill"))     # conditional-decode decides whether it runs
        # One EPP places every role: each phase step goes through it. One EPP per role:
        # only that role's steps (conditional-decode goes to decode).
        one = {r: {"router-epp"} for r in ("prefill", "decode", "encode")}
        self.assertEqual(c.calls_through("prefill", one), 4)
        per_role = {"prefill": {"p-epp"}, "decode": {"d-epp"}, "encode": {"e-epp"}}
        self.assertEqual((c.calls_through("prefill", per_role),
                          c.calls_through("decode", per_role)), (1, 2))
        coordinator.parse("pipeline:\n  steps:\n  - type: render\n  - type: prefill\n"
                          "  - type: decode\n", c)
        self.assertEqual((c.once("prefill"), c.once("decode"), c.once("encode")),
                         (True, True, False))
        coordinator.parse("gateway:\n  address: x\n", c)
        self.assertEqual(c.error, "its configuration lists no pipeline steps")

    def test_selector_equalities(self):
        self.assertEqual(discover._equalities("a=1, b==2,c!=3,d in (x),e"),
                         {"a": "1", "b": "2"})

    def test_credentials(self):
        import base64

        def jwt(exp):
            body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode()
            return "eyJhbGciOiJSUzI1NiJ9." + body.rstrip("=") + ".c2ln"
        self.assertEqual(kube.jwt_expiry(jwt(1700000000)), 1700000000)
        self.assertIsNone(kube.jwt_expiry("sha256~opaque"))          # an OpenShift token
        cases = [({}, True, ""),
                 ({"FAKE_TOKEN": jwt(1_000_000 + 3 * 3600)}, True, ""),
                 ({"FAKE_TOKEN": jwt(1_000_000 - 2 * 3600)}, False,
                  "The token of kube context fake expired 2 hours ago"),
                 ({"FAKE_AUTH": "expired"}, False, "The cluster rejects the credentials of "
                                                   "kube context fake: they have expired")]
        for env, ok, message in cases:
            os.environ.update({**self.env, **env})
            try:
                got = Kube().credentials(now=1_000_000)
            finally:
                for key in list(self.env) + list(env):
                    os.environ.pop(key, None)
            self.assertEqual(got["ok"], ok, got)
            self.assertEqual(got["expired"], not ok, got)
            self.assertIn(message, got["message"])

    def test_namespaces(self):
        os.environ.update(self.env)
        try:
            k = Kube()
            self.assertEqual(discover.namespaces(k), ["default", "llm-d"])
            os.environ["FAKE_NO_CLUSTER_SCOPE"] = "1"
            self.assertEqual(discover.namespaces(k), ["llm-d"])   # the user's projects
        finally:
            for key in list(self.env) + ["FAKE_NO_CLUSTER_SCOPE"]:
                os.environ.pop(key, None)

    def test_discover(self):
        code, out, _ = self.cli("discover")
        self.assertEqual(code, 0, out)
        self.assertIn("decode   Deployment ds-lite-decode: 2 replicas", out)
        self.assertIn('epp.selector = namespace="llm-d",job="ds-lite-router-epp"', out)
        self.assertIn('decode.selector = namespace="llm-d",pod=~"ds-lite-decode-[0-9a-z]+-'
                      '[0-9a-z]{5}",role="decode"', out)

    def test_show_fills_the_queries(self):
        code, out, _ = self.cli("show", "uncached-concurrency", "--set", "decode.maxReplicas=8")
        self.assertEqual(code, 0, out)
        self.assertIn("decode.maxReplicas = 8  set", out)
        self.assertIn("replicas 2 to 8", out)
        self.assertIn('vllm:prompt_tokens_total{namespace="llm-d",pod=~"ds-lite-prefill-'
                      '[0-9a-z]+-[0-9a-z]{5}",role="prefill"}', out)

    def test_run_once(self):
        code, out, err = self.cli("run", "uncached-concurrency", "--once",
                                  prom_values={"conc": 1500}, replicas={"decode": 2})
        self.assertEqual(code, 0, err)
        self.assertIn("decode    add 1 replica: 2 → 3", out)
        self.assertIn("Decode needs 3 replicas for the requests in progress", out)
        self.assertIn("prefill   keep 2 replicas", out)

    def test_run_reports_a_missing_signal(self):
        code, out, _ = self.cli("run", "uncached-concurrency", "--once",
                                prom_values={"offered": None})
        self.assertEqual(code, 0)
        self.assertIn("Prometheus has returned no value for the prompt tokens the router sends "
                      "to prefill for at least 1 hour, so KEDA's fallback applies", " ".join(out.split()))

    def test_unknown_set_is_refused(self):
        code, _, err = self.cli("show", "uncached-concurrency", "--set", "nope=1")
        self.assertEqual(code, 1)
        self.assertIn("--set nope: the template does not use it", err)

    def saved(self):
        with open(self.env["SCALING_ADVISOR_CONFIG"]) as f:
            return json.load(f)["saved_contexts"]

    def test_saved_contexts(self):
        code, out, _ = self.cli("context", "list")
        self.assertEqual((code, out), (0, "no saved context; `scaling-advisor context save NAME` "
                                          "saves one\n"))
        code, out, err = self.cli("context", "save", "dev", "-n", "llm-d",
                                  "-t", "uncached-concurrency")
        self.assertEqual(code, 0, err)
        self.assertIn("saved context dev in", out)
        self.assertIn("kube context fake, model DeepSeek-V2-Lite in llm-d; "
                      "Prometheus svc/", " ".join(out.split()))
        saved = self.saved()["dev"]
        self.assertEqual({k: saved[k] for k in ("cluster", "namespace", "model", "template")},
                         {"cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite",
                          "template": "uncached-concurrency"})
        self.assertNotIn("pool", saved)
        self.assertEqual(saved["prometheus"]["kind"], "service")
        # --use fills the kube context, the model, the Prometheus and the template.
        log = os.path.join(self.tmp.name, "kubectl.log")
        code, out, err = self.cli("--use", "dev", "run", "--once", kubectl_log=log)
        self.assertEqual(code, 0, err)
        self.assertIn("DeepSeek-V2-Lite  template uncached-concurrency", out)
        with open(log) as f:
            self.assertIn("--context fake", f.read())
        # The values the dashboard saved with the context apply under --use; --set wins.
        with open(self.env["SCALING_ADVISOR_CONFIG"]) as f:
            cfg = json.load(f)
        cfg["saved_contexts"]["dev"]["parameters"] = {"uncached-concurrency": {
            "decode.concurrency": "274", "decode.maxReplicas": "9"}}
        with open(self.env["SCALING_ADVISOR_CONFIG"], "w") as f:
            json.dump(cfg, f)
        code, out, err = self.cli("--use", "dev", "show", "--set", "decode.maxReplicas=7")
        self.assertEqual(code, 0, err)
        self.assertIn("conc / 274", out)
        self.assertIn("decode.maxReplicas = 7", out)
        saved = self.saved()["dev"]
        # Saving again keeps the template, the Prometheus and the values it does not name.
        # --pool names the model by a pool in front of it.
        code, out, _ = self.cli("context", "save", "dev", "--pool", "ds-lite")
        self.assertIn("updated context dev", out)
        self.assertEqual(self.saved()["dev"], saved)
        code, out, _ = self.cli("context", "save", "bare", "--model", "DeepSeek-V2-Lite")
        code, out, _ = self.cli("context", "list")
        self.assertIn("bare\n  kube context fake, model DeepSeek-V2-Lite in llm-d", out)
        self.assertIn("dev\n  kube context fake, model DeepSeek-V2-Lite in llm-d", out)
        with self.assertRaises(SystemExit) as e:     # bare has no template: a usage error
            self.cli("--use", "bare", "run", "--once")
        self.assertEqual(e.exception.code, 2)
        with self.assertRaises(SystemExit) as e:
            self.cli("--use", "dev", "--context", "other", "show", "inflight")
        self.assertIn("context dev is on kube context fake, not other", str(e.exception.code))
        self.assertEqual(self.cli("context", "remove", "dev")[1], "removed context dev\n")
        self.assertEqual(self.cli("context", "remove", "dev")[0], 1)
        with self.assertRaises(SystemExit) as e:
            self.cli("--use", "dev", "discover")
        self.assertIn("no saved context 'dev'", str(e.exception.code))
        with self.assertRaises(SystemExit) as e:
            self.cli("context", "save", " ")
        self.assertIn("a context needs a name", str(e.exception.code))
        # reset forgets the contexts and the Prometheus choices, and asks first.
        with self.assertRaises(SystemExit) as e:
            self.cli("context", "reset")
        self.assertIn("pass --yes", str(e.exception.code))
        self.assertEqual(self.cli("context", "reset", "--yes")[1],
                         "forgot 1 saved context and 1 Prometheus choice\n")
        self.assertEqual(self.cli("context", "list")[1][:16], "no saved context")

    def test_contexts_saved_as_stacks_carry_over(self):
        # An earlier version saved contexts as "stacks", the kube context as "context".
        with open(self.env["SCALING_ADVISOR_CONFIG"], "w") as f:
            json.dump({"stacks": {"old": {"context": "fake", "namespace": "llm-d",
                                          "pool": "ds-lite", "epp": "", "prometheus": None,
                                          "template": "inflight"}}}, f)
        code, out, _ = self.cli("context", "show", "old")
        self.assertEqual(code, 0, out)
        self.assertIn("kube context fake, InferencePool llm-d/ds-lite (until it is used", out)
        self.cli("context", "save", "new", "--pool", "ds-lite")
        with open(self.env["SCALING_ADVISOR_CONFIG"]) as f:
            cfg = json.load(f)
        self.assertNotIn("stacks", cfg)
        self.assertEqual(sorted(cfg["saved_contexts"]), ["new", "old"])
        self.assertEqual(cfg["saved_contexts"]["old"]["cluster"], "fake")
        # A context that names an InferencePool names the model that pool serves once used.
        code, out, err = self.cli("--use", "old", "discover", "--no-prom")
        self.assertEqual(code, 0, err)
        self.assertIn("context old named InferencePool ds-lite; it now names model "
                      "DeepSeek-V2-Lite", err)
        old = self.saved()["old"]
        self.assertEqual(old["model"], "DeepSeek-V2-Lite")
        self.assertNotIn("pool", old)

    def test_mimir(self):
        # Discovery finds the query-frontend, not its headless twin or the distributor, and
        # reads it under /prometheus.
        code, out, _ = self.cli("prom", "list", "--no-probe", mimir="team-a")
        self.assertEqual(code, 0, out)
        self.assertIn("svc/mimir/mimir-query-frontend:http-metrics/prometheus", out)
        self.assertIn("(Mimir Service)", out)
        self.assertNotIn("headless", out)
        self.assertNotIn("distributor", out)
        # Without a tenant Mimir refuses the query, and the probe says what to pass.
        code, out, _ = self.cli("prom", "list", mimir="team-a")
        self.assertIn("Mimir needs a tenant (no X-Scope-OrgID header): name it, with "
                      "--prom-tenant", out)
        # With one, the query goes through `kubectl proxy`, which passes the header on.
        code, out, _ = self.cli("prom", "list", "--prom-tenant", "team-a", mimir="team-a")
        self.assertIn("mimir-query-frontend:http-metrics/prometheus (tenant team-a)", out)
        self.assertRegex(out, r"\(tenant team-a\)\s+\(Mimir Service\)  ok: reachable, 1 "
                              r"llm_d_epp_request_total series")
        idx = next(i for i, line in enumerate(out.splitlines(), 1) if "mimir" in line)
        code, out, _ = self.cli("prom", "select", str(idx), "--prom-tenant", "team-a",
                                mimir="team-a")
        self.assertEqual(code, 0, out)
        with open(self.env["SCALING_ADVISOR_CONFIG"]) as f:
            saved = json.load(f)["contexts"]["fake"]
        self.assertEqual(saved["prometheus"]["path"], "/prometheus")
        self.assertEqual(saved["prometheus"]["headers"], {"X-Scope-OrgID": "team-a"})
        code, out, _ = self.cli("prom", "show", mimir="team-a")
        self.assertEqual(code, 0, out)
        self.assertIn("(tenant team-a)", out)
        # A command reads the signals from it.
        code, out, err = self.cli("run", "uncached-concurrency", "--once", mimir="team-a")
        self.assertEqual(code, 0, err)
        self.assertIn("decode", out)
        # --prom-tenant replaces the saved tenant: Mimir then refuses the query.
        code, out, err = self.cli("run", "uncached-concurrency", "--once", "--prom-tenant",
                                  "team-b", mimir="team-a")
        self.assertIn("HTTP 401: no org id", err)

    def test_tenant_with_a_url(self):
        from scaling_advisor import prom
        ep = prom.resolve(Kube(), "http://mimir.example.com", tenant="t1").ep
        self.assertEqual(ep.headers, {"X-Scope-OrgID": "t1"})
        self.assertEqual(ep.describe(), "http://mimir.example.com (tenant t1)")
        ep = prom.Endpoint(kind="url", source="x", url="http://m:8080/", path="/prometheus")
        seen = []
        p = prom.Prom(Kube(), prom.with_tenant(ep, "t1"))
        p._fetch = lambda url, token: seen.append(url) or json.dumps(
            {"status": "success", "data": {"result": []}})
        p.query("up")
        self.assertTrue(seen[0].startswith("http://m:8080/prometheus/api/v1/query?"), seen)
        self.assertEqual(prom.with_tenant(ep, "  "), ep)
        self.assertNotEqual(prom.with_tenant(ep, "a").key, prom.with_tenant(ep, "b").key)
        # A pasted query URL loses the API path the advisor adds itself.
        for pasted in ("https://m.example.com/prometheus/api/v1/query",
                       "https://m.example.com/prometheus/api/v1/query?query=up",
                       "https://m.example.com/prometheus/", "https://m.example.com"):
            self.assertEqual(prom.mimir_url(pasted), ("https://m.example.com", "/prometheus"))
        self.assertEqual(prom.base_url("http://p:9090/api/v1/query_range?query=up"),
                         "http://p:9090")
        ep = prom.resolve(Kube(), "https://m.example.com/prometheus/api/v1/query").ep
        self.assertEqual(ep.describe(), "https://m.example.com/prometheus")


class Counted(unittest.TestCase):
    def test_counts_agree(self):
        lws = discover.Role(name="decode", deployment="d", replicas=1, ready=1,
                            kind="LeaderWorkerSet", size=1)
        self.assertEqual(lws.counted(1), "1 group of 1 pod")
        lws.size = 4
        self.assertEqual(lws.counted(2), "2 groups of 4 pods")
        dep = discover.Role(name="decode", deployment="d", replicas=1, ready=1)
        self.assertEqual(dep.counted(1), "1 replica")

class Models(unittest.TestCase):
    """What a model is: the role workloads of a namespace that carry one llm-d.ai/model label,
    with every pool whose selector picks them and the Coordinators in front of them."""

    def workload(self, name, role, model="GLM-5.3", owner="", app="glm"):
        labels = {"app": app, "llm-d.ai/role": role}
        if model:
            labels["llm-d.ai/model"] = model
        return discover.Workload(kind="LeaderWorkerSet", name=name, labels=labels, replicas=1,
                                 ready=1, gpus=8, size=4, owner=owner)

    def pool(self, name, app="glm", role=None):
        sel = {"app": app, **({"llm-d.ai/role": role} if role else {})}
        return {"namespace": "ns", "name": name, "epp": name + "-epp", "selector": sel}

    def models(self, ws, pools, coordinators=()):
        cos = [coordinator.Coordinator(deployment=n, namespace="ns", labels=lbl)
               for n, lbl in coordinators]
        old = coordinator.find
        coordinator.find = lambda kube, ns, deployments=None: cos
        try:
            return discover._models_in(None, "ns", ws, pools)
        finally:
            coordinator.find = old

    def test_one_model_behind_several_pools(self):
        # glm53-serving: one DisaggregatedSet and two pairs of per-role pools, each pair
        # behind its own Coordinator.
        ws = [self.workload("glm-0-abc-prefill", "prefill", owner="glm"),
              self.workload("glm-0-abc-decode", "decode", owner="glm")]
        pools = [self.pool(f"glm53-{g}-{r}") for g in ("g1", "g2") for r in ("prefill", "decode")]
        [m] = self.models(ws, pools, [("glm53-g1-coordinator", {}), ("glm53-g2-coordinator", {})])
        self.assertEqual((m["name"], m["workloads"], m["roles"]),
                         ("GLM-5.3", "DisaggregatedSet glm",
                          {"decode": ["glm-0-abc-decode"], "prefill": ["glm-0-abc-prefill"]}))
        self.assertEqual([(p["name"], p["role"]) for p in m["pools"]],
                         [("glm53-g1-prefill", "prefill"), ("glm53-g1-decode", "decode"),
                          ("glm53-g2-prefill", "prefill"), ("glm53-g2-decode", "decode")])
        self.assertEqual(m["coordinators"], ["glm53-g1-coordinator", "glm53-g2-coordinator"])
        # Its EPP signals read every EPP; a role's, the EPPs whose pool serves that role.
        st = discover.Model(namespace="ns", name="GLM-5.3", epps=[
            discover.EPP(service=p["epp"], pool=p["name"], role=p["role"], job=p["epp"])
            for p in m["pools"]])
        st.roles = {"prefill": discover.Role(name="prefill", deployment="x", replicas=1, ready=1)}
        v = st.values()
        self.assertEqual(v["prefill.epp.selector"],
                         'namespace="ns",job=~"glm53-g1-prefill-epp|glm53-g2-prefill-epp"')
        self.assertIn("glm53-g1-decode-epp", v["epp.selector"])
        self.assertEqual(v["pools"], "glm53-g1-decode|glm53-g1-prefill|glm53-g2-decode|"
                                     "glm53-g2-prefill")
        self.assertNotIn("pool", v)

    def test_two_models_in_a_namespace(self):
        ws = [self.workload("a-decode", "decode", "A", app="a"),
              self.workload("b-decode", "decode", "B", app="b")]
        out = self.models(ws, [self.pool("a", "a"), self.pool("b", "b")],
                          [("a-coordinator", {"llm-d.ai/model": "A"}), ("b-router", {})])
        self.assertEqual([(m["name"], [p["name"] for p in m["pools"]], m["coordinators"])
                          for m in out], [("A", ["a"], ["a-coordinator"]), ("B", ["b"], [])])

    def test_unlabelled_workloads_are_named_after_their_pool(self):
        ws = [self.workload("x-decode", "decode", model="", app="x"),
              self.workload("x-prefill", "prefill", model="", app="x")]
        [m] = self.models(ws, [self.pool("x-pool", "x")])
        self.assertEqual((m["name"], m["label"]), ("x-pool", False))
        self.assertIn("its pods carry no llm-d.ai/model label", m["notes"][0])

    def test_a_workload_without_the_label_joins_its_disaggregatedset(self):
        ws = [self.workload("glm-prefill", "prefill", owner="glm"),
              self.workload("glm-decode", "decode", model="", owner="glm")]
        [m] = self.models(ws, [self.pool("p")])
        self.assertEqual(sorted(m["roles"]), ["decode", "prefill"])

    def test_a_workload_that_runs_both_phases_is_the_decode_role(self):
        # One Deployment labelled llm-d.ai/role=both serves every phase: a single-role
        # template scales it as decode, and a P/D template has no prefill to scale.
        w = discover.Workload(kind="Deployment", name="ergo", replicas=2, ready=2, gpus=1,
                              labels={"app": "ergo", "llm-d.ai/role": "both",
                                      "llm-d.ai/model": "Ergo"})
        [m] = self.models([w], [self.pool("ergo", "ergo")])
        self.assertEqual(m["roles"], {"both": ["ergo"]})
        self.assertEqual(discover.scalable_roles(m["roles"]), {"decode": ["ergo"]})

        class Kube:
            def json(self, args, timeout=None):
                return {"items": [] if args[1] == discover.LWS else [
                    {"metadata": {"name": "ergo"},
                     "spec": {"replicas": 2, "template": {"metadata": {"labels": w.labels}}},
                     "status": {"readyReplicas": 2}}]}

        old = coordinator.find
        coordinator.find = lambda kube, ns, deployments=None: []
        try:
            st = discover.model(Kube(), None, {**m, "pools": []}, ["decode"])
            self.assertEqual(st.roles["decode"].deployment, "ergo")
            with self.assertRaises(discover.DiscoveryError) as e:
                discover.model(Kube(), None, {**m, "pools": []}, ["prefill", "decode"])
        finally:
            coordinator.find = old
        self.assertIn("the template scales a prefill role", str(e.exception))
        self.assertNotIn("--set", str(e.exception))

class LeaderPods(unittest.TestCase):
    """A pool picks a LeaderWorkerSet's leader pods, which carry the labels the controller adds
    (its name and worker index 0) as well as the template's."""

    NS = "serving"

    def lws(self, name="big-g3"):
        tpl = {"metadata": {"labels": {"llm-d.ai/model": "big", "llm-d.ai/role": "both",
                                       "app.kubernetes.io/part-of": "big"}},
               "spec": {"containers": [{"name": "vllm", "resources": {
                   "limits": {"nvidia.com/gpu": "8"}}}]}}
        return {"metadata": {"name": name, "namespace": self.NS},
                "spec": {"replicas": 2, "leaderWorkerTemplate": {"size": 2, "workerTemplate": tpl}},
                "status": {"readyReplicas": 2}}

    def pool(self, **selector):
        return {"namespace": self.NS, "name": "big-g3", "epp": "big-g3-epp",
                "epp_deployment": "big-g3-epp",
                "selector": {"llm-d.ai/model": "big", **selector}}

    def models(self, pool):
        old = coordinator.find
        coordinator.find = lambda kube, ns, deployments=None: []
        try:
            return discover._models_in(None, self.NS, [discover._lws(self.lws())], [pool])
        finally:
            coordinator.find = old

    def test_a_pool_selecting_the_leader_picks_the_set(self):
        pool = self.pool(**{"leaderworkerset.sigs.k8s.io/worker-index": "0",
                            "app.kubernetes.io/part-of": "big"})
        [m] = self.models(pool)
        self.assertEqual([p["name"] for p in m["pools"]], ["big-g3"])
        self.assertEqual(m["roles"], {"both": ["big-g3"]})

    def test_the_set_name_label_picks_only_that_set(self):
        self.assertEqual(len(self.models(self.pool(
            **{"leaderworkerset.sigs.k8s.io/name": "big-g3"}))[0]["pools"]), 1)
        self.assertEqual(self.models(self.pool(
            **{"leaderworkerset.sigs.k8s.io/name": "big-g4"}))[0]["pools"], [])

    def test_labels_of_one_group_or_worker_pick_nothing(self):
        for k, v in (("leaderworkerset.sigs.k8s.io/group-index", "0"),
                     ("leaderworkerset.sigs.k8s.io/group-key", "abc"),
                     ("leaderworkerset.sigs.k8s.io/worker-index", "1")):
            self.assertEqual(self.models(self.pool(**{k: v}))[0]["pools"], [], k)

    def test_the_labels_stay_out_of_the_template_labels(self):
        w = discover._lws(self.lws())
        self.assertNotIn("leaderworkerset.sigs.k8s.io/worker-index", w.labels)
        self.assertEqual(discover.Workload("Deployment", "d", {"a": "b"}, 1, 1, 0)
                         .selectable_labels(), {"a": "b"})

    def test_the_model_resolves_with_its_pool_and_instantiates(self):
        pool = self.pool(**{"leaderworkerset.sigs.k8s.io/worker-index": "0"})
        [m] = self.models(pool)

        class Kube:
            def json(self, args, timeout=None):
                return {"items": [self.lws] if args[1] == discover.LWS else []}

        Kube.lws = self.lws()
        old = coordinator.find
        coordinator.find = lambda kube, ns, deployments=None: []
        try:
            st = discover.model(Kube(), None, m, ["decode"])
        finally:
            coordinator.find = old
        self.assertEqual([e.pool for e in st.epps], ["big-g3"])
        v = st.values()
        self.assertEqual(v["pool"], "big-g3")
        self.assertEqual(v["decode.selector"],
                         'namespace="serving",pod=~"big-g3-[0-9]+(-[0-9]+)?"')
        self.assertEqual((v["decode.size"], st.roles["decode"].kind), ("2", "LeaderWorkerSet"))
        [sc] = template.instantiate(template.load("work-rate"), v)
        self.assertIn('job="big-g3-epp"', sc.triggers[0].query)
        # the trigger reads the router alone: no pod selector reaches it
        self.assertNotIn("big-g3-[0-9]+", sc.triggers[0].query)


PROMTOOL = os.environ.get("PROMTOOL") or shutil.which("promtool")
WORK_EPP = 'namespace="llm-d",job="m-epp"'
WORK_DECODE = 'namespace="llm-d",pod=~"m-decode-[0-9a-z]+-[0-9a-z]{5}"'
WORK_DEFAULT = 8192 + 3.3 * 128


class WorkRate(unittest.TestCase):
    """The work-rate templates' work term, windows and scale-in hold."""

    def build(self, name, **values):
        t = template.load(name)
        v = {"epp.selector": WORK_EPP, "decode.selector": WORK_DECODE,
             "decode.requested": discover.replica_queries("llm-d", "m-decode")["requested"]}
        v.update(values)
        [sc] = template.instantiate(t, v)
        return {tr.name: tr for tr in sc.triggers + sc.observed}, sc

    def test_defaults_count_computed_tokens(self):
        for name in ("work-rate", "work-rate-fc"):
            tr, sc = self.build(name)
            q = tr["work"].query
            self.assertIn("llm_d_epp_fairness_id_resolved_total{%s}[1m]" % WORK_EPP, q, name)
            self.assertIn("(1 - 0) * (sum(rate(llm_d_epp_request_cached_tokens_sum{%s}[1m]))"
                          % WORK_EPP, q, name)
            self.assertIn("3.3 * (sum(rate(llm_d_epp_request_output_tokens_sum{%s}[1m]))"
                          % WORK_EPP, q, name)
            self.assertIn("/ (sum(rate(llm_d_epp_request_input_tokens_count{%s}[1m])) > 0)"
                          % WORK_EPP, q, name)
            self.assertIn("or vector(8192 + 3.3 * 128)", q, name)
            self.assertNotIn("${", q)
            # nothing of the model servers: no vLLM series, no pod selector, no clamp
            for gone in ("vllm:", "pod=~", "clamp", "source"):
                self.assertNotIn(gone, q, (name, gone))
                self.assertNotIn(gone, tr["served"].query, (name, gone))
            self.assertEqual([t.name for t in sc.triggers], ["work", "hold"], name)

    def test_cached_weight_one_is_the_full_prompt(self):
        for name in ("work-rate", "work-rate-fc"):
            tr, _ = self.build(name, **{"work.cachedWeight": "1"})
            self.assertIn("- (1 - 1) * (sum(rate(llm_d_epp_request_cached_tokens_sum", tr["work"].query)
            self.assertIn("- (1 - 1) * (sum(rate(llm_d_epp_request_cached_tokens_sum",
                          tr["served"].query)

    def test_windows_land_in_the_query(self):
        for name in ("work-rate", "work-rate-fc"):
            tr, _ = self.build(name, **{"rate.window": "2m", "lengths.window": "15m"})
            q = tr["work"].query
            self.assertIn("llm_d_epp_fairness_id_resolved_total{%s}[2m]" % WORK_EPP, q, name)
            for metric in ("input_tokens_sum", "input_tokens_count", "cached_tokens_sum",
                           "output_tokens_sum"):
                self.assertIn("llm_d_epp_request_%s{%s}[15m]" % (metric, WORK_EPP), q, name)
            self.assertNotIn("[1m]", q)
            # the served work is a rate, over the arrival window
            self.assertIn("llm_d_epp_request_input_tokens_sum{%s}[2m]" % WORK_EPP,
                          tr["served"].query, name)

    def test_duration_seconds(self):
        self.assertEqual([template.seconds(x) for x in ("90s", "1m", "5m", "1h", "1m30s")],
                         [90, 60, 300, 3600, 90])
        for bad in ("", "0s", "m", "5", "5 m", "-1m"):
            with self.assertRaises(template.TemplateError, msg=bad):
                template.seconds(bad)
        self.assertEqual(template.substitute("${a}/${a|seconds}", {"a": "2m"}), "2m/120")

    def test_hold_is_a_guard_never_a_driver(self):
        for name in ("work-rate", "work-rate-fc"):
            tr, sc = self.build(name)
            hold = tr["hold"]
            self.assertTrue(hold.hold)
            self.assertFalse(tr["work"].hold)
            self.assertEqual((hold.threshold, hold.metric_type, hold.ignore_null),
                             (1.0, "AverageValue", True), name)
            # it asks for the EPP's Ready endpoints, at most the spec's replicas
            self.assertTrue(hold.query.startswith(
                "(clamp_max(max(llm_d_epp_ready_endpoints{%s}), scalar(max(kube_deployment_spec_"
                "replicas{" % WORK_EPP), name)
            self.assertNotIn("kube_deployment_status_replicas_ready", hold.query)
            self.assertNotIn("vllm:", hold.query)
            self.assertNotIn("${", hold.query)
        on = self.build("work-rate-fc")[0]["hold"].query
        self.assertIn("sum(llm_d_epp_flow_control_queue_size{%s}) > 5" % WORK_EPP, on)
        self.assertIn('max(llm_d_epp_flow_control_pool_saturation{%s,stage="effective"}) >= 1'
                      % WORK_EPP, on)
        off = self.build("work-rate")[0]["hold"].query
        self.assertIn("avg(llm_d_epp_average_queue_size{%s} and (llm_d_epp_ready_endpoints{%s} > 0))"
                      " >= 5" % (WORK_EPP, WORK_EPP), off)
        self.assertIn("avg(llm_d_epp_average_kv_cache_utilization{%s} and "
                      "(llm_d_epp_ready_endpoints{%s} > 0)) >= 0.8" % (WORK_EPP, WORK_EPP), off)
        self.assertNotIn("flow_control", off)

    def test_hold_counts_a_leaderworkerset_by_its_leaders_through_the_epp(self):
        # discovery's ready query is no longer read: the EPP counts the pods the pool selects
        tr, _ = self.build("work-rate", **{"decode.requested": discover.replica_queries(
            "ns", "big", "LeaderWorkerSet")["requested"]})
        self.assertIn("llm_d_epp_ready_endpoints{", tr["hold"].query)
        self.assertIn("kube_statefulset_replicas{", tr["hold"].query)

    def test_a_hold_must_read_no_value_without_stress(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write("scalers:\n  - name: a\n    triggers:\n      - name: h\n        type: prometheus\n"
                    "        hold: true\n        metadata:\n          query: up\n"
                    "          ignoreNullValues: \"false\"\n")
        try:
            with self.assertRaisesRegex(template.TemplateError, "ignoreNullValues must be true"):
                template.instantiate(template.load(f.name), {})
        finally:
            os.unlink(f.name)

    def test_the_hold_blocks_scale_down_only_while_stressed(self):
        _, sc = self.build("work-rate")
        # 3 Ready; the work rate asks for 2.
        reads = {"work": 2 * sc.triggers[0].threshold}
        calm = history(sc, lambda n, i, k: reads["work"] if n == "work" else None, lambda i, k: 3)
        self.assertEqual(engine.decide(sc, calm).final, 2)       # no value: reads 0, work decides
        stressed = history(sc, lambda n, i, k: reads["work"] if n == "work" else 3, lambda i, k: 3)
        self.assertEqual(engine.decide(sc, stressed).final, 3)   # held at the Ready count
        # at or below the Ready count, it never adds replicas, whatever the work rate says
        quiet = history(sc, lambda n, i, k: 0.0 if n == "work" else 3, lambda i, k: 3)
        self.assertEqual(engine.decide(sc, quiet).final, 3)

    def promtool_check(self, query):
        if not PROMTOOL:
            self.skipTest("promtool is not installed (set PROMTOOL)")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "r.yml"
            f.write_text("groups:\n- name: g\n  rules:\n  - record: x\n    expr: |\n      %s\n"
                         % query)
            r = subprocess.run([PROMTOOL, "check", "rules", str(f)], capture_output=True,
                               text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_every_query_is_valid_promql(self):
        for name in ("work-rate", "work-rate-fc"):
            for cw in ("0", "0.5", "1"):
                tr, _ = self.build(name, **{"work.cachedWeight": cw})
                for t in tr.values():
                    self.promtool_check(t.query)

    def promtool(self, series, expr, want, at="10m"):
        """Evaluate `expr` over `series` with promtool's engine and assert it returns `want`
        (a number, or None for no series at all), both to the nearest integer."""
        if not PROMTOOL:
            self.skipTest("promtool is not installed (set PROMTOOL)")
        lines = ["evaluation_interval: 15s", "tests:", "  - interval: 15s", "    input_series:"]
        for sel, vals in series.items():
            lines += ["      - series: '%s'" % sel, "        values: '%s'" % vals]
        lines += ["    promql_expr_test:",
                  "      - expr: '%s'" % ("round(%s, 1)" % expr).replace("'", "''"),
                  "        eval_time: %s" % at]
        if want is None:
            lines += ["        exp_samples: []"]
        else:
            lines += ["        exp_samples:", "          - labels: '{}'",
                      "            value: %r" % float(round(want))]
        with tempfile.TemporaryDirectory() as d:
            spec = Path(d) / "t.yml"
            spec.write_text("\n".join(lines) + "\n")
            r = subprocess.run([PROMTOOL, "test", "rules", str(spec)], capture_output=True,
                               text=True, cwd=d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def work_series(self, **over):
        """10 requests/s, each 1,000 prompt tokens of which 900 cached, and 128 output."""
        pool = 'inference_pool="m",fairness_id="default-flow",source="default"'
        s = {
            f'llm_d_epp_fairness_id_resolved_total{{{WORK_EPP},{pool}}}': '0+150x80',
            f'up{{{WORK_EPP}}}': '1x80',
            f'llm_d_epp_request_input_tokens_sum{{{WORK_EPP},api_surface="chat_completions"}}':
                '0+150000x80',
            f'llm_d_epp_request_input_tokens_count{{{WORK_EPP},api_surface="chat_completions"}}':
                '0+150x80',
            f'llm_d_epp_request_cached_tokens_sum{{{WORK_EPP},api_surface="chat_completions"}}':
                '0+135000x80',
            f'llm_d_epp_request_output_tokens_sum{{{WORK_EPP},api_surface="chat_completions"}}':
                '0+19200x80',
        }
        s.update(over)
        return s

    def test_work_term_counts_computed_tokens_and_cachedweight_restores_the_prompt(self):
        c = 3.3 * 128
        for name in ("work-rate", "work-rate-fc"):
            for cw, prompt in (("0", 100), ("1", 1000), ("0.5", 550)):
                tr, _ = self.build(name, **{"work.cachedWeight": cw})
                self.promtool(self.work_series(), tr["work"].query, 10 * (prompt + c))
                self.promtool(self.work_series(), tr["served"].query, 10 * (prompt + c))

    def test_the_arrival_rate_is_the_fairness_counter_over_every_fairness_id_and_replica(self):
        # two EPP replicas, each counting its share of the requests; two fairness IDs
        series = {k: v for k, v in self.work_series().items() if "fairness_id" not in k}
        for pod, fid in (("a", "x"), ("a", "y"), ("b", "x")):
            series[f'llm_d_epp_fairness_id_resolved_total{{{WORK_EPP},pod="{pod}",'
                   f'fairness_id="{fid}",source="header",inference_pool="m"}}'] = '0+50x80'
        tr, _ = self.build("work-rate")
        self.promtool(series, tr["work"].query, 10 * (100 + 3.3 * 128))
        # the request counter, which flattens at what the pool serves, is not read
        series[f'llm_d_epp_request_total{{{WORK_EPP}}}'] = '0+15x80'
        self.promtool(series, tr["work"].query, 10 * (100 + 3.3 * 128))

    def test_a_requests_first_sample_is_lost(self):
        # A fairness ID's series is created by its first request, at 1: rate() needs a second
        # sample, so the first request is not counted (a cold start sees it one scrape late).
        series = {k: v for k, v in self.work_series().items() if "fairness_id" not in k}
        series[f'llm_d_epp_fairness_id_resolved_total{{{WORK_EPP},fairness_id="a"}}'] = \
            '_x38 1x3'
        tr, _ = self.build("work-rate")
        self.promtool(series, tr["work"].query, 0)

    def test_without_the_cached_histogram_every_prompt_token_counts_as_computed(self):
        # vLLM without --enable-prompt-tokens-details: the EPP records no cached tokens
        nocache = {k: v for k, v in self.work_series().items() if "cached" not in k}
        c = 3.3 * 128
        for name in ("work-rate", "work-rate-fc"):
            for cw in ("0", "1"):
                tr, _ = self.build(name, **{"work.cachedWeight": cw})
                self.promtool(nocache, tr["work"].query, 10 * (1000 + c))
                self.promtool(nocache, tr["served"].query, 10 * (1000 + c))

    def test_the_means_default_when_no_request_completed_with_usage(self):
        # requests arrive, but no response has reported usage: the means are the defaults
        nousage = {k: v for k, v in self.work_series().items() if "request_input" not in k
                   and "request_cached" not in k and "request_output" not in k}
        tr, _ = self.build("work-rate", **{"prompt.default": "2000", "output.default": "100"})
        self.promtool(nousage, tr["work"].query, 10 * (2000 + 3.3 * 100))
        tr, _ = self.build("work-rate")
        self.promtool(nousage, tr["work"].query, 10 * WORK_DEFAULT)
        # idle: no arrivals, so no work whatever the means are
        idle = {k: v for k, v in nousage.items() if "fairness" not in k}
        self.promtool(idle, tr["work"].query, 0)
        # the EPP gone: the trigger reads nothing, so KEDA's fallback holds the size
        noepp = {k: v for k, v in self.work_series().items() if "llm_d_epp" not in k
                 and "up{" not in k}
        self.promtool(noepp, tr["work"].query, None)

    def test_a_response_without_usage_is_not_a_zero_in_the_mean(self):
        # The EPP records tokens only above 0, so a request without usage adds to neither _sum
        # nor _count: 10 requests/s arrive, 5 report usage (1,000 prompt, 128 output each); the
        # mean stays 1,000 and 128, and the offered rate counts all 10.
        series = self.work_series(**{
            f'llm_d_epp_request_input_tokens_sum{{{WORK_EPP}}}': '0+75000x80',
            f'llm_d_epp_request_input_tokens_count{{{WORK_EPP}}}': '0+75x80',
            f'llm_d_epp_request_output_tokens_sum{{{WORK_EPP}}}': '0+9600x80',
            f'llm_d_epp_request_cached_tokens_sum{{{WORK_EPP}}}': '0+67500x80'})
        for k in [k for k in series if "chat_completions" in k]:
            del series[k]
        tr, _ = self.build("work-rate", **{"work.cachedWeight": "1"})
        self.promtool(series, tr["work"].query, 10 * (1000 + 3.3 * 128))

    def hold_series(self, ready="3x80", spec="3x80", pod="epp-a", **extra):
        s = {f'llm_d_epp_ready_endpoints{{{WORK_EPP},pod="{pod}",name="m"}}': ready,
             'kube_deployment_spec_replicas{namespace="llm-d",deployment="m-decode"}': spec}
        s.update(extra)
        return s

    def gauge(self, name, pod="epp-a"):
        return f'llm_d_epp_{name}{{{WORK_EPP},pod="{pod}",name="m"}}'

    def test_the_hold_off_flow_control(self):
        wait = self.gauge("average_queue_size")
        kv = self.gauge("average_kv_cache_utilization")
        q = self.build("work-rate")[0]["hold"].query
        off = self.build("work-rate", **{"guard.enabled": "0"})[0]["hold"].query
        # empty without stress, the EPP's Ready count at either limit
        for extra, want in (({wait: "0x80", kv: "0.3x80"}, None),           # normal operation
                            ({wait: "4x80", kv: "0.79x80"}, None),          # just below both
                            ({wait: "5x80", kv: "0.3x80"}, 3),              # waiting at the limit
                            ({wait: "0x80", kv: "0.8x80"}, 3)):             # KV at the limit
            self.promtool(self.hold_series(**extra), q, want)
        stressed = {wait: "6x80", kv: "0.9x80"}
        # capped at the spec: a rollout surge (4 endpoints for a spec of 3)
        self.promtool(self.hold_series(ready="4x80", spec="3x80", **stressed), q, 3)
        # and a pod the EPP does not see Ready (2 of 3)
        self.promtool(self.hold_series(ready="2x80", spec="3x80", **stressed), q, 2)
        # no EPP series: no value, never 0, so KEDA reads 0 and the driver decides
        self.promtool({k: v for k, v in self.hold_series(**stressed).items()
                       if "ready_endpoints" not in k}, q, None)
        # turned off
        self.promtool(self.hold_series(**stressed), off, None)

    def test_the_hold_ignores_a_mean_the_epp_stopped_refreshing(self):
        # Through llm-d-router v1.1.0 the means keep their last value when no endpoint has
        # fresh metrics, while ready_endpoints drops to 0.
        q = self.build("work-rate")[0]["hold"].query
        wait_a, wait_b = self.gauge("average_queue_size"), self.gauge("average_queue_size", "epp-b")
        kv_a, kv_b = (self.gauge("average_kv_cache_utilization"),
                      self.gauge("average_kv_cache_utilization", "epp-b"))
        # one replica of two lost its endpoints and froze at 9 waiting and 0.95 KV; the other
        # sees 3 Ready endpoints and an idle pool
        series = self.hold_series(ready="0x80", **{
            wait_a: "9x80", kv_a: "0.95x80", wait_b: "0x80", kv_b: "0.2x80",
            self.gauge("ready_endpoints", "epp-b"): "3x80"})
        self.promtool(series, q, None)
        # both see the pool full: the hold asks for the pool once, not for each replica
        both = self.hold_series(**{
            wait_a: "6x80", kv_a: "0.5x80", wait_b: "6x80", kv_b: "0.5x80",
            self.gauge("ready_endpoints", "epp-b"): "3x80"})
        self.promtool(both, q, 3)
        # the only replica lost its endpoints: no stress to see, so no value (KEDA reads 0)
        self.promtool(self.hold_series(ready="0x80", **{wait_a: "9x80", kv_a: "0.95x80"}), q, None)

    def test_the_hold_with_flow_control(self):
        queue = f'llm_d_epp_flow_control_queue_size{{{WORK_EPP},fairness_id="a"}}'
        queue2 = f'llm_d_epp_flow_control_queue_size{{{WORK_EPP},fairness_id="b"}}'
        sat = f'llm_d_epp_flow_control_pool_saturation{{{WORK_EPP},inference_pool="m",stage="effective"}}'
        sat_stage = f'llm_d_epp_flow_control_pool_saturation{{{WORK_EPP},inference_pool="m",stage="decode"}}'
        q = self.build("work-rate-fc")[0]["hold"].query
        off = self.build("work-rate-fc", **{"guard.enabled": "0"})[0]["hold"].query
        for extra, want in (({queue: "0x80", sat: "0.5x80"}, None),
                            ({queue: "3x80", queue2: "2x80", sat: "0.5x80"}, None),   # 5 is not above 5
                            ({queue: "4x80", queue2: "3x80", sat: "0.5x80"}, 3),
                            ({queue: "0x80", sat: "1x80"}, 3),
                            ({queue: "0x80", sat: "0.2x80", sat_stage: "2x80"}, None)):  # only `effective`
            self.promtool(self.hold_series(**extra), q, want)
            self.promtool(self.hold_series(**extra), off, None)
        # capped at the spec: never more than it asks for
        self.promtool({**self.hold_series(ready="5x80", spec="3x80"), queue: "9x80"}, q, 3)
        # the EPP's Ready count, not kube-state-metrics': 2 Ready of a spec of 3
        self.promtool({**self.hold_series(ready="2x80"), sat: "1.2x80"}, q, 2)
        # two EPP replicas each see the whole pool: its size once, not twice
        self.promtool({**self.hold_series(),
                       self.gauge("ready_endpoints", "epp-b"): "3x80",
                       sat: "1x80",
                       sat.replace("{", '{pod="epp-b",', 1): "1.1x80"}, q, 3)
        # the queue is a per-replica stock: replicas add
        self.promtool({**self.hold_series(),
                       self.gauge("ready_endpoints", "epp-b"): "3x80",
                       queue: "3x80", queue.replace("{", '{pod="epp-b",', 1): "3x80"}, q, 3)


if __name__ == "__main__":
    unittest.main()

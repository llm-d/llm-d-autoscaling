import json
import math
import os
import stat
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from scaling_advisor import (dashboard, diagnose, discover, engine, eppconfig,  # noqa: E402
                             flowrate, kube, predict, slo, template, throughput, timeline,
                             topology, tune)
from scaling_advisor.prom import PromError  # noqa: E402
from test_scaling_advisor import DECODE, PREFILL, flat, history, scalers, UNCACHED  # noqa: E402


class Attainment(unittest.TestCase):
    BUCKETS = [(0.01, 5.0), (0.05, 60.0), (0.1, 90.0), (math.inf, 100.0)]

    def test_on_a_bucket_bound(self):
        self.assertAlmostEqual(slo.share_under(self.BUCKETS, 0.05), 0.6)

    def test_interpolates_inside_a_bucket(self):
        self.assertAlmostEqual(slo.share_under(self.BUCKETS, 0.075), 0.75)

    def test_beyond_the_last_bound(self):
        self.assertAlmostEqual(slo.share_under(self.BUCKETS, 5), 0.9)

    def test_only_the_inf_bucket_places_nothing(self):
        self.assertIsNone(slo.share_under([(math.inf, 10.0)], 0.05))

    def test_invalid_counts_even_after_threshold(self):
        for n in (math.nan, math.inf, 59, 101):
            buckets = [(1, 60), (2, n), (math.inf, 100)]
            self.assertIsNone(slo.share_under(buckets, 1))
        self.assertIsNone(slo.share_under([(1, 1), (math.inf, math.inf)], 1))
        self.assertEqual(predict.attainment("TTFT", [1, None], 0.9),
                         ["No current TTFT attainment data."])

    def test_live_timeline_rejects_invalid_final_counts(self):
        from unittest.mock import Mock, patch

        sc = scalers()["decode"]
        h = history(sc, flat(DECODE), lambda i, n: 2)
        start, end = h.times[-2:]
        values = {k: "X" for k in UNCACHED.needs()}
        slos = template.slos(UNCACHED, values)
        slos.metrics = [m for m in slos.metrics if m.name == "itl"]
        setup = Mock(tpl=UNCACHED, values=values, scalers=[sc], slos=slos,
                     notes=[], scaledobjects=None)
        setup.model.notes = []
        setup.model.namespace = "test"
        setup.model.summary.return_value = {}
        setup.model.roles = {"decode": Mock(replicas=2, ready=2, gpus=1, size=1,
                                            kind="Deployment", deployment="decode")}
        # The final cumulative bucket exceeds the total despite positive traffic.
        setup.prom.query_range.return_value = [
            {"metric": {"le": "0.05"}, "values": [[start, "95"], [end, "101"]]},
            {"metric": {"le": "+Inf"}, "values": [[start, "100"], [end, "100"]]}]
        with patch.object(timeline.time, "time", return_value=end), \
                patch.object(timeline.collect, "history", return_value=h), \
                patch.object(timeline, "_rates", return_value=None):
            result = timeline.build(setup, start)["slo"]
        metric, = result["metrics"]
        self.assertEqual(metric["values"], [0.95, None])
        self.assertIsNone(metric["latest"])
        self.assertEqual(result["prediction"], ["No current inter-token latency attainment data."])

    def test_no_requests(self):
        self.assertIsNone(slo.share_under([(0.1, 0.0), (math.inf, 0.0)], 0.05))
        self.assertIsNone(slo.share_under([], 0.05))

    def test_quantiles_as_histogram_quantile(self):
        self.assertAlmostEqual(slo.quantile(self.BUCKETS, 0.6), 0.05)      # on a bound
        self.assertAlmostEqual(slo.quantile(self.BUCKETS, 0.75), 0.075)    # inside one
        self.assertAlmostEqual(slo.quantile(self.BUCKETS, 0.03), 0.006)    # the first
        # In the +Inf bucket: the last finite bound, as histogram_quantile() returns.
        self.assertAlmostEqual(slo.quantile(self.BUCKETS, 0.99), 0.1)
        self.assertIsNone(slo.quantile([(0.1, 0.0), (math.inf, 0.0)], 0.5))

    def test_template_slos_follow_the_parameters(self):
        v = {k: "X" for k in UNCACHED.needs()}
        s = template.slos(UNCACHED, {**v, "slo.itl": "0.04", "slo.attainment": "0.95"})
        self.assertEqual(s.attainment, 0.95)
        self.assertEqual([(m.name, m.kind, m.threshold) for m in s.metrics],
                         [("ttft", "distribution", None), ("prompt", "distribution", None),
                          ("itl", "attainment", 0.04), ("queue-prefill", "attainment", 0.5),
                          ("queue-decode", "attainment", 0.5),
                          ("queue-flow-control", "attainment", 0.5)])
        self.assertEqual(s.metrics[1].unit, "tokens")
        self.assertTrue(s.metrics[-1].optional)
        itl = scalers(**{"slo.attainment": "0.95"})["decode"].triggers[-1]
        self.assertIn("histogram_quantile(0.95,", itl.query)


class PeakGate(unittest.TestCase):
    def test_peak_uses_configured_queue_threshold(self):
        from unittest.mock import Mock

        prom = Mock()
        prom.query.return_value = [{"metric": {"pod": "a"}, "values": [[120, "60000"]]}]
        prom.query_range.return_value = [
            {"metric": {"le": le}, "values": [[120, count]]}
            for le, count in (("0.25", "94"), ("0.5", "96"), ("+Inf", "100"))]
        values = {k: "X" for k in UNCACHED.needs()}
        values.update({"prefill.selector": 'role="prefill"', "slo.attainment": "0.95"})
        role = types.SimpleNamespace(kind="Deployment")
        for threshold, verdict in (("0.5", "low"), ("0.25", "unproven")):
            with self.subTest(threshold=threshold):
                values["slo.queue"] = threshold
                setup = types.SimpleNamespace(prom=prom, slos=template.slos(UNCACHED, values),
                                              tpl=UNCACHED, values=values)
                c = timeline._peak(setup, scalers(**values)["prefill"], role, 240, [])
                self.assertEqual(c["verdict"], verdict)
                if verdict == "unproven":
                    self.assertIsNone(c["set"])

    def test_peak_instant_and_role_attainment(self):
        from unittest.mock import Mock

        prom = Mock()
        prom.query.return_value = [
            {"metric": {"pod": name}, "values": [[60, "60000"], [120, rate], [180, "1"]]}
            for name, rate in (("a", "1"), ("z", "60000"), ("b", "60000"))]
        values = {k: "X" for k in UNCACHED.needs()}
        values["prefill.selector"] = 'namespace="n",role="prefill"'
        slos = template.slos(UNCACHED, values)
        slos.attainment = 0.95
        slos.metrics.remove(slo.flow_control_metric(slos))      # see the Flow Control tests
        metric = slo.peak_metric(slos)
        metric.window = "5m"
        setup = types.SimpleNamespace(prom=prom, slos=slos, tpl=UNCACHED, values=values)
        sc = scalers()["prefill"]
        role = types.SimpleNamespace(kind="Deployment")
        for count, verdict in ((0.95, "low"), (0.94, "unproven"), (1.1, "unproven"),
                               (None, "unproven")):
            prom.query_range.return_value = [] if count is None else [
                {"metric": {"le": le}, "values": [[120, str(n)]]}
                for le, n in (("0.5", count), ("+Inf", 1))]
            c = timeline._peak(setup, sc, role, 240, [])
            self.assertEqual((c["pod"], c["verdict"]), ("b", verdict))
            if verdict == "low":
                self.assertTrue(c["set"])
            else:
                self.assertIsNone(c["set"])
            prom.query_range.assert_called_once_with(
                'sum by (le) (rate(vllm:request_queue_time_seconds_bucket{'
                'namespace="n",role="prefill"}[2m]))', 120, 120, 60)
            prom.reset_mock()
        self.assertEqual((metric.threshold, metric.window), (0.5, "5m"))
        for selector in (" ", 'role="prefill"'):
            metric.selector = selector
            if selector.strip():
                slos.metrics.remove(metric)
            c = timeline._peak(setup, sc, role, 240, [])
            self.assertEqual((c["verdict"], c["set"]), ("unproven", None))
            prom.query_range.assert_not_called()


    def flow_control(self, fc, prefill=((0.5, 99), ("+Inf", 100)), optional=True):
        """The verdict on a peak above the knee with Flow Control's cumulative buckets `fc`,
        or the error its read raises, and the range queries made."""
        from unittest.mock import Mock

        tpl = template.load("uncached-concurrency-fc")
        values = {k: "X" for k in tpl.needs()}
        values.update({"prefill.selector": 'role="prefill"', "prefill.epp.selector": 'job="epp"',
                       "prefill.deployment": "p"})

        def query_range(expr, start, end, step):
            buckets = fc if "flow_control" in expr else prefill
            if isinstance(buckets, Exception):
                raise buckets
            return [{"metric": {"le": str(le)}, "values": [[start, str(n)]]}
                    for le, n in buckets]
        prom = Mock()
        prom.query.return_value = [{"metric": {"group": "p-0"}, "values": [[120, "90000"]]}]
        prom.query_range.side_effect = query_range
        slos = template.slos(tpl, values)
        slo.flow_control_metric(slos).optional = optional
        sc = next(s for s in template.instantiate(tpl, values) if s.name == "prefill")
        setup = types.SimpleNamespace(prom=prom, slos=slos, tpl=tpl, values=values)
        c = timeline._peak(setup, sc, types.SimpleNamespace(kind="LeaderWorkerSet"), 240, [])
        return c, [x.args for x in prom.query_range.call_args_list]

    def test_flow_control_queue_at_the_peak(self):
        # Engine queues are short in every case: only Flow Control shows the backlog.
        for fc, verdict, why in (
                ([(0.5, 90), ("+Inf", 100)], "low", "Prefill and Flow Control"),
                ([(0.5, 89), ("+Inf", 100)], "unproven",
                 "Flow Control queue-time attainment missed"),
                ([(0.5, 0), ("+Inf", 0)], "unproven",
                 "Flow Control queue-time attainment was unknown"),
                (PromError("timeout"), "unproven",
                 "Flow Control queue-time attainment was unknown")):
            with self.subTest(fc=fc):
                c, queries = self.flow_control(fc)
                self.assertEqual(c["verdict"], verdict, c["text"])
                self.assertEqual(c["set"], {"prefill.knee": "90000"} if verdict == "low" else None)
                self.assertIn(why, c["text"])
                self.assertEqual(queries, [
                    ('sum by (le) (rate(vllm:request_queue_time_seconds_bucket{role="prefill"}'
                     '[2m]))', 120, 120, 60),
                    # Rejected requests, recorded with no wait, count only in the total.
                    ('sum by (le) (rate(llm_d_epp_flow_control_request_queue_duration_seconds_'
                     'bucket{job="epp",outcome!~"Rejected.*"}[2m]) or '
                     'rate(llm_d_epp_flow_control_request_queue_duration_seconds_'
                     'bucket{job="epp",le="+Inf"}[2m]))', 120, 120, 60)])

    def test_flow_control_without_series_is_skipped(self):
        c, _ = self.flow_control([])
        self.assertEqual((c["verdict"], c["set"]), ("low", {"prefill.knee": "90000"}))
        self.assertNotIn("Flow Control", c["text"])
        # Only an optional metric may be missing.
        self.assertEqual(self.flow_control([], optional=False)[0]["verdict"], "unproven")

    def test_flow_control_does_not_replace_the_prefill_gate(self):
        for prefill in ([(0.5, 50), ("+Inf", 100)], [], PromError("timeout")):
            c, _ = self.flow_control([(0.5, 100), ("+Inf", 100)], prefill)
            self.assertEqual((c["verdict"], c["set"]), ("unproven", None))


class Replay(unittest.TestCase):
    def test_last_replayed_decision_is_the_decision_now(self):
        sc = scalers()["decode"]
        h = history(sc, lambda name, i, n: DECODE[name] * (1 + 2 * i / n) if name == "conc"
                    else DECODE[name], lambda i, n: 2, span=engine.lookback(sc) * 2)
        last = engine.replay(sc, h, [len(h.times) - 1])[0]
        self.assertEqual(last.final, engine.decide(sc, engine.History(
            h.times[-engine.lookback(sc) // 15:], {k: v[-engine.lookback(sc) // 15:]
                                                    for k, v in h.reads.items()},
            h.replicas[-engine.lookback(sc) // 15:])).final)

    def test_needs_are_unrounded_terms(self):
        sc = scalers()["decode"]
        d = engine.decide(sc, history(sc, flat(dict(DECODE, conc=765)), lambda i, n: 2))
        self.assertAlmostEqual(d.now.needs[0], 1.5)
        self.assertEqual(d.now.terms[0], 2)


class Rates(unittest.TestCase):
    """The incoming and outgoing prompt-token rates, by whether Flow Control is on."""

    class Prom:
        def __init__(self, rows=()):
            self.rows = list(rows)

        def query(self, expr, at=None):
            return self.rows if "plugin_name" in expr else []

    values = {"prefill.epp.selector": 'job="p"', "epp.selector": 'job=~"p|d"',
              "prefill.selector": 'pod=~"x-prefill.*"', "decode.selector": 'pod=~"x-decode.*"'}

    def test_flow_control_on_counts_arrivals_not_dispatches(self):
        p = flowrate.plan(self.Prom(), self.values, ["prefill", "decode"], 0, 3600, True,
                          {"prefill-prefix-producer"}, "ConfigMap c")
        q = p["incoming"]["query"]
        self.assertIn('llm_d_epp_flow_control_requests_total{job="p"}', q)
        # The queue's growth is its change over the window, not deriv()'s fitted slope.
        self.assertIn('sum(delta(llm_d_epp_flow_control_queue_size{job="p"}[1m])) / 60', q)
        self.assertNotIn("deriv(", q)
        self.assertIn("Flow Control is on, from the EPP's configuration", p["incoming"]["text"])
        self.assertEqual(p["outgoing"]["query"],
                         'sum(rate(vllm:prompt_tokens_total{pod=~"x-prefill.*"}[1m]))')

    def test_incoming_is_in_vllm_tokens(self):
        # With the token producer's default `estimate` backend (about 4 bytes per token), the
        # prefix producers' prompt tokens can differ from vLLM's count; incoming takes the
        # prompt length from the pods outgoing reads, so the two rates are in the same
        # tokens, Flow Control on or off.
        plen = ('(sum(rate(vllm:request_prompt_tokens_sum{pod=~"x-prefill.*"}[5m])) / '
                'sum(rate(vllm:request_prompt_tokens_count{pod=~"x-prefill.*"}[5m])))')
        for fc in (True, False):
            p = flowrate.plan(self.Prom(), self.values, ["prefill", "decode"], 0, 3600, fc,
                              {"prefill-prefix-producer"}, "ConfigMap c")
            q = p["incoming"]["query"]
            self.assertTrue(q.endswith(" * " + plen), q)
            self.assertNotIn("prefix_prompt_tokens_sum", q)
            self.assertIn("mean prompt length vLLM counts on the prefill pods",
                          p["incoming"]["text"])
        # Flow Control off: the producer counts each request when it arrives.
        self.assertTrue(q.startswith('sum(rate(llm_d_epp_prefix_prompt_tokens_count{job="p",'
                                     'plugin_name="prefill-prefix-producer",'
                                     'endpoint_role="prefill"}[1m])) * '), q)

    def test_without_config_prometheus_decides(self):
        rows = [{"metric": {"plugin_name": "seen-producer"}, "value": [0, "1"]}]
        p = flowrate.plan(self.Prom(rows), self.values, ["decode"], 0, 3600, None, set(), "")
        self.assertFalse(p["flowControl"])
        self.assertIn('plugin_name="seen-producer",endpoint_role="decode"',
                      p["incoming"]["query"])
        self.assertIn("cannot be read", p["incoming"]["text"])

    def test_no_prefix_producer_no_incoming(self):
        p = flowrate.plan(self.Prom(), self.values, ["decode"], 0, 3600, False, set(), "c")
        self.assertEqual(p["incoming"]["query"], "")
        self.assertIn("runs no prefix cache producer", p["incoming"]["text"])

    def test_one_epp_behind_a_coordinator_with_flow_control(self):
        # Flow Control counts and holds the Coordinator's probe, prefill and decode calls in
        # one queue: the requests arriving for prefill cannot be told apart, so no incoming.
        p = flowrate.plan(self.Prom(), self.values, ["prefill", "decode"], 0, 3600, True,
                          {"prefill-prefix-producer"}, "ConfigMap c", epp_calls=3,
                          coordinator="co")
        self.assertEqual(p["incoming"]["query"], "")
        self.assertIn("Coordinator co sends each request through this EPP up to 3 times",
                      p["incoming"]["text"])
        # Flow Control off: the producer counts each prefill call once, when it arrives.
        p = flowrate.plan(self.Prom(), self.values, ["prefill", "decode"], 0, 3600, False,
                          {"prefill-prefix-producer"}, "ConfigMap c", epp_calls=3,
                          coordinator="co")
        self.assertIn('endpoint_role="prefill"', p["incoming"]["query"])


class Outlook(unittest.TestCase):
    """With Flow Control on, the Outlook reads arrivals, not the EPP's dispatch count."""

    class Prom:
        def __init__(self):
            self.exprs = []

        def query_range(self, expr, start, end, step):
            self.exprs.append(expr)
            return [{"metric": {}, "values": [[start, "7"], [end, "7"]]}]

    def setUp(self):
        t = template.load("queue")
        self.sc = template.instantiate(t, {k: 'job="j"' for k in t.needs()})[0]
        names = [x.name for x in self.sc.triggers + self.sc.observed]
        # Flow Control holds every request: the EPP dispatches none.
        self.h = engine.History([0.0, 15.0], {n: [0.0, 0.0] for n in names}, [1, 1])
        self.setup = types.SimpleNamespace(prom=self.Prom())

    def test_flow_control_on_reads_arrivals(self):
        oh, swapped = timeline._outlook(self.setup, self.sc, self.h, True)
        self.assertTrue(swapped)
        self.assertEqual(self.setup.prom.exprs, [flowrate.arrivals('job="j"')])
        self.assertEqual(oh.reads["arriving"], [7.0, 7.0])
        self.assertEqual(self.h.reads["arriving"], [0.0, 0.0])    # the replay keeps KEDA's
        self.assertFalse(timeline._idle(self.sc, oh))
        self.assertTrue(timeline._idle(self.sc, self.h))
        self.assertIn("(7)", predict.role(self.sc, oh, 1, 600).sentences[0])

    def test_flow_control_off_keeps_the_signal(self):
        oh, swapped = timeline._outlook(self.setup, self.sc, self.h, False)
        self.assertFalse(swapped)
        self.assertIs(oh, self.h)
        self.assertEqual(self.setup.prom.exprs, [])


class Forecast(unittest.TestCase):
    """The need chart's forecast: only terms that read nothing but rates, each rate extended
    along its least-squares trend over the last 10 minutes."""

    def setUp(self):
        s = scalers()
        self.prefill, self.decode = s["prefill"], s["decode"]

    def test_only_rate_terms_are_forecast(self):
        # offered grows by 10 tokens/s every 15 s; comp and done hold, so the uncached share
        # is 1 and term 1 is offered / (0.7 x 53628).
        sc = self.prefill
        h = history(sc, lambda name, i, n: PREFILL[name] + (10 * i if name == "offered" else 0),
                    lambda i, n: 2)
        f = predict.forecast(sc, h, 1800)
        self.assertEqual([t["index"] for t in f["terms"]], [0, 1])
        t = f["terms"][0]
        off = next(x for x in t["inputs"] if x["name"] == "offered")
        self.assertAlmostEqual(off["slope"], 10 / 15)
        self.assertEqual(off["points"], 41)            # 600 s at 15 s, both ends
        later = off["latest"] + off["slope"] * (f["times"][-1] - f["times"][0])
        self.assertAlmostEqual(t["values"][-1], later / (0.7 * 53628))
        self.assertIn("least-squares fit of its reads over the last 10 minutes", f["method"])

    def test_levels_and_latencies_are_not(self):
        sc = self.decode
        h = history(sc, flat(DECODE), lambda i, n: 2)
        f = predict.forecast(sc, h, 1800)
        self.assertEqual([t["label"] for t in f["terms"]],
                         ["the output that incoming requests will need"])
        why = {t["label"]: t["why"] for t in f["skipped"]}
        self.assertEqual(why["the requests in progress"],
                         "it reads the requests running and waiting on decode, which is not "
                         "a rate")
        self.assertIn("the decode inter-token latency", why["inter-token latency to stay "
                                                            "under the SLO"])
        self.assertFalse(predict.is_rate(sc.signal("itl")))
        self.assertTrue(predict.is_rate(sc.signal("lam")))

    def test_too_few_reads_no_forecast(self):
        sc = self.prefill
        h = history(sc, lambda name, i, n: PREFILL[name] if i >= n - 3 else None,
                    lambda i, n: 2)
        f = predict.forecast(sc, h, 1800)
        self.assertEqual(f["terms"], [])
        self.assertIn("fewer than 4 reads", f["skipped"][0]["why"])


class Predict(unittest.TestCase):
    """Predictions read only the latest incoming and outgoing rates."""

    def setUp(self):
        s = scalers()
        self.prefill, self.decode = s["prefill"], s["decode"]

    def now(self, sc, **reads):
        # A history whose past disagrees with now: only the last point may count.
        base = {**DECODE, **PREFILL}
        return history(sc, lambda name, i, n: reads.get(name, base[name]) if i == n - 1
                       else base[name] * 50, lambda i, n: 2)

    def test_balanced_rates_build_nothing(self):
        p = predict.role(self.decode, self.now(self.decode, lam=3, ok=3), 2, 1800)
        self.assertIsNone(p.exceeds_current_in)
        self.assertEqual(p.sentences, [
            "The requests per second reaching the router (3) match the requests decode "
            "finishes (3), so nothing builds up and decode should not need more than its "
            "current 2 replicas."])

    def test_surplus_reaches_current_then_max(self):
        # 600 in progress; 2 more arrive than leave each second. Each replica holds 510:
        # past 2 replicas with the tolerance (1122) in 261 s, past 6 (3060) in 1230 s.
        p = predict.role(self.decode, self.now(self.decode, lam=5, ok=3, conc=600), 2, 3600)
        self.assertAlmostEqual(p.exceeds_current_in, 261)
        self.assertAlmostEqual(p.exceeds_max_in, 1230)
        self.assertEqual(p.violates_in, p.exceeds_max_in)
        self.assertEqual(p.sentences[0], "The requests per second reaching the router (5) "
                         "exceed the requests decode finishes (3), so the surplus builds up.")
        self.assertEqual(p.sentences[1], "At this pace, decode needs more than its current 2 "
                         "replicas in about 4 minutes, and more than its maximum of 6 "
                         "replicas in about 20 minutes. From then on, the SLO is likely to "
                         "be violated.")

    def test_backlog_over_capacity_that_drains(self):
        p = predict.role(self.decode, self.now(self.decode, lam=2, ok=3, conc=1500), 2, 1800)
        self.assertEqual(p.exceeds_current_in, 0)
        self.assertEqual(p.sentences, [
            "Decode already holds more work than its current 2 replicas are sized for.",
            "The requests per second reaching the router (2) are below the requests decode "
            "finishes (3), so that backlog drains."])

    def test_backlog_over_one_replica(self):
        p = predict.role(self.decode, self.now(self.decode, lam=2, ok=3, conc=1500), 1, 1800)
        self.assertEqual(p.sentences[0],
                         "Decode already holds more work than its current 1 replica is sized for.")

    def test_queue_wait_against_the_queueing_slo(self):
        # 1,000 more prompt tokens/s arrive than prefill finishes (20,000/s): the queue
        # takes more than slo.queue, 0.5 s, to clear after 10 s.
        p = predict.role(self.prefill, self.now(self.prefill, offered=21000, done=20000),
                         2, 1800)
        self.assertAlmostEqual(p.violates_in, 10)
        self.assertIn("At this pace, in less than a minute the work queued for prefill takes "
                      "more than 0.5 seconds to clear.", p.sentences[1])
        self.assertIn("only after 15 minutes of sustained demand", p.sentences[1])
        self.assertEqual(p.need, [])

    def test_no_value_no_prediction(self):
        h = self.now(self.decode)
        h.reads["lam"][-1] = None
        p = predict.role(self.decode, h, 2, 1800)
        self.assertEqual(p.sentences, ["Prometheus has no value now for the requests per "
                                       "second reaching the router, so there is no "
                                       "prediction."])

    def test_attainment_now(self):
        self.assertEqual(predict.attainment("inter-token latency", [0.99, 0.8], 0.9),
                         ["Inter-token latency attainment is 80 percent, below the 90 percent "
                          "target."])
        self.assertEqual(predict.attainment("inter-token latency", [0.9496], 0.95),
                         ["Inter-token latency attainment is 95.0 percent, below the 95 "
                          "percent target."])

    def test_flow_must_name_triggers(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write("scalers:\n  - name: a\n    flow:\n      incoming: x\n      outgoing: y\n"
                    "    triggers:\n      - name: x\n        type: prometheus\n"
                    "        metadata:\n          query: up\n")
        try:
            with self.assertRaisesRegex(template.TemplateError, "flow names y"):
                template.instantiate(template.load(f.name), {})
        finally:
            os.unlink(f.name)

    def test_no_math_in_predictions(self):
        h = self.now(self.decode, lam=5, ok=3, conc=600)
        for s in predict.role(self.decode, h, 2, 3600).sentences:
            for sym in ("=", "/", "*", "ceil", "≥"):
                self.assertNotIn(sym, s)


class D:
    """A stand-in for engine.Decision: what tune.advise and diagnose read."""

    def __init__(self, final, current, limited_by="", desired=None, bound=""):
        self.final, self.limited_by, self.bound = final, limited_by, bound
        self.stage = {"desired": final if desired is None else desired}
        self.now = engine.Point(t=0, current=current)


class Tune(unittest.TestCase):
    """Advice reads the decision and attainment now, never the range."""

    def setUp(self):
        s = scalers()
        self.prefill, self.decode = s["prefill"], s["decode"]
        self.values = {**UNCACHED.parameters}

    def advise(self, sc, d, asked, attainment=None, load=None, ready=None):
        return tune.advise(sc, template.params(UNCACHED, sc.name), self.values, d, asked,
                           d.now.current if ready is None else ready, load, attainment, 0.9,
                           "inter-token latency", 1)

    def kinds(self, items):
        return [(x["kind"], x["set"]) for x in items]

    def test_params(self):
        self.assertEqual(template.params(UNCACHED, "prefill"), {
            "min": "prefill.minReplicas", "max": "prefill.maxReplicas",
            "scaleUpWindow": "prefill.scaleUpWindow", "scaleDownWindow": "prefill.scaleDownWindow",
            "scaleUpPods": "prefill.scaleUpPods"})

    def test_lower_the_minimum(self):
        a = self.advise(self.prefill, D(2, 2, bound="min"), 1, 0.99)
        self.assertEqual(self.kinds(a), [("lower-min", {"prefill.minReplicas": "1"})])
        self.assertTrue(a[0]["text"].startswith("The signals ask for 1 replica now, fewer "
                                                "than the minimum of 2."))
        self.assertIn("would free 1 GPU", a[0]["text"])

    def test_raise_the_maximum(self):
        a = self.advise(self.decode, D(6, 6, bound="max"), 9)
        self.assertEqual(self.kinds(a), [("raise-max", {"decode.maxReplicas": "9"})])
        self.assertEqual(a[0]["text"], "The signals ask for 9 replicas now, above the maximum "
                         "of 6. Raising the maximum to 9 would take 3 GPUs more. While the "
                         "role is capped, the SLO is at risk.")

    def test_shorter_scale_up_window_when_it_holds_replicas_and_the_slo_misses(self):
        a = self.advise(self.prefill, D(2, 2, "stabilization-up"), 3, 0.8)
        self.assertEqual(self.kinds(a), [("scale-up-window", {"prefill.scaleUpWindow": "480"})])
        self.assertIn("Now, the 15 minutes scale-up window holds back replicas", a[0]["text"])

    def test_no_scale_up_advice_while_the_slo_holds(self):
        self.assertEqual(self.advise(self.prefill, D(2, 2, "stabilization-up"), 3, 0.95), [])

    def test_larger_steps_when_the_rate_policy_holds_replicas(self):
        a = self.advise(self.prefill, D(3, 2, "rate-up"), 4, 0.8)
        self.assertEqual(self.kinds(a), [("scale-up-step", {"prefill.scaleUpPods": "2"})])

    def test_shorter_scale_down_window_when_it_keeps_idle_replicas(self):
        a = self.advise(self.decode, D(4, 4, "stabilization-down", desired=2), 2, 0.97)
        self.assertEqual(self.kinds(a), [("scale-down-window", {"decode.scaleDownWindow": "120"})])
        self.assertIn("keeps 2 replicas the signals no longer ask for", a[0]["text"])

    def test_capacity_when_pods_miss_the_slo_at_their_size(self):
        a = self.advise(self.decode, D(2, 2), 2, 0.8, load=800)
        self.assertEqual(self.kinds(a), [("capacity", None)])
        self.assertEqual(a[0]["title"], "Lower decode.concurrency below 400")
        self.assertIn("The pods carry about 400 each now and miss the target", a[0]["text"])

    def test_no_advice_reads_the_past(self):
        cases = [(self.prefill, D(2, 2, bound="min"), 1, 0.99, None),
                 (self.decode, D(6, 6, bound="max"), 9, 0.8, None),
                 (self.prefill, D(2, 2, "stabilization-up"), 3, 0.8, None),
                 (self.prefill, D(3, 2, "rate-up"), 4, 0.8, None),
                 (self.decode, D(4, 4, "stabilization-down", desired=2), 2, 0.97, None),
                 (self.decode, D(2, 2), 2, 0.8, 800)]
        for sc, d, asked, att, load in cases:
            for a in self.advise(sc, d, asked, att, load=load):
                for past in ("of the last", "Over ", "Throughout", "this range", "asked for"):
                    self.assertNotIn(past, a["text"], a["title"])


class Diagnose(unittest.TestCase):
    """Why attainment missed the target, one cause per point."""

    def setUp(self):
        self.decode = scalers()["decode"]

    def run_(self, decisions, asked, actual, ready, att, live=True, idle=False,
             advice=None, calibration=None):
        times = [1_800_000_000 + 15 * i for i in range(len(att))]
        return diagnose.diagnose(self.decode, "inter-token latency", att, 0.9, decisions,
                                 asked, actual, ready, 15, template.params(UNCACHED, "decode"),
                                 advice, live, len(att) * 15, times, idle, calibration)

    def test_met_target_has_no_diagnosis(self):
        self.assertIsNone(self.run_([D(2, 2)] * 40, [2] * 40, [2] * 40, [2] * 40, [0.95] * 40))

    def test_cold_start_needs_no_keda_change(self):
        # At point 10 the Deployment asks for 4; pods are Ready 5 minutes later.
        actual = [2] * 10 + [4] * 70
        ready = [2] * 30 + [4] * 50
        att = [0.95] * 10 + [0.7] * 20 + [0.95] * 50
        dg = self.run_([D(a, a) for a in actual], [4] * 80, actual, ready, att)
        c = dg["causes"][0]
        self.assertEqual(c["cause"], "cold-start")
        self.assertEqual(c["title"], "Nothing in the KEDA configuration: improve cold start")
        self.assertIn("new pods took about 5 minutes to start", c["text"])
        self.assertIsNone(c["set"])
        self.assertIn("Mostly, new decode pods were still starting.", dg["summary"])

    def test_keda_not_acting_comes_before_the_bounds(self):
        dg = self.run_([D(3, 2)] * 40, [3] * 40, [2] * 40, [2] * 40, [0.8] * 40)
        self.assertEqual(dg["causes"][0]["cause"], "not-applied")
        self.assertTrue(dg["causes"][0]["now"])
        self.assertIn("throughout the last 10 minutes. Now, KEDA does not act", dg["summary"])

    def test_paused_keda_is_named(self):
        times = [1_800_000_000 + 15 * i for i in range(40)]
        dg = diagnose.diagnose(self.decode, "inter-token latency", [0.8] * 40, 0.9,
                               [D(3, 2)] * 40, [3] * 40, [2] * 40, [2] * 40, 15,
                               template.params(UNCACHED, "decode"), None, True, 40 * 15, times,
                               paused="paused (autoscaling.keda.sh/paused)")
        c = dg["causes"][0]
        self.assertEqual(c["cause"], "not-applied")
        self.assertEqual(c["title"], "KEDA is paused on this role")
        self.assertIn("its ScaledObject is paused (autoscaling.keda.sh/paused)", c["text"])
        self.assertNotIn("credentials", c["text"])
        self.assertIn("Now, KEDA is paused on decode.", dg["summary"])

    def test_capped_window_and_rate_propose_a_setting(self):
        dg = self.run_([D(6, 6)] * 20 + [D(4, 4, "stabilization-up")] * 20
                       + [D(5, 4, "rate-up")] * 20,
                       [9] * 20 + [6] * 20 + [6] * 20, [6] * 20 + [4] * 20 + [5] * 20,
                       [6] * 20 + [4] * 20 + [5] * 20, [0.8] * 60, live=False)
        got = {c["cause"]: c["set"] for c in dg["causes"]}
        self.assertEqual(got["capped"], {"decode.maxReplicas": "9"})
        self.assertIsNone(got["window"])     # decode's scale-up window is 0: no proposal
        self.assertEqual(got["rate"], {"decode.scaleUpPods": "8"})

    def test_otherwise_the_pods_hold_less_than_assumed(self):
        dg = self.run_([D(2, 2)] * 40, [2] * 40, [2] * 40, [2] * 40, [0.8] * 40)
        self.assertEqual(dg["causes"][0]["cause"], "capacity")
        self.assertIn("found decode's replicas enough", dg["causes"][0]["text"])
        # With no data on where the misses begin, it still names the setting to change.
        self.assertEqual(dg["causes"][0]["title"], "Lower decode.concurrency, or calibrate it")

    def test_the_capacity_fix_names_a_value_from_the_data(self):
        args = ([D(2, 2)] * 40, [2] * 40, [2] * 40, [2] * 40, [0.8] * 40)
        # The range's calibration verdict says where the misses begin.
        cal = {"verdict": "too-high", "title": "decode.concurrency is too high for this data",
               "text": "Try decode.concurrency at about 300.", "set": {"decode.concurrency": "300"},
               "value": 510, "per": "replica", "target": 0.9, "points": []}
        c = self.run_(*args, calibration=cal)["causes"][0]
        self.assertEqual((c["title"], c["set"]), (cal["title"], cal["set"]))
        self.assertIn("Try decode.concurrency at about 300.", c["text"])
        # Without one, the load each replica carried at the misses bounds the value.
        pts = [[0, 400, 0.8]] * 5 + [[0, 200, 0.95]] * 5
        c = self.run_(*args, calibration=dict(cal, verdict="no-data", set=None,
                                              points=pts))["causes"][0]
        self.assertEqual(c["title"], "Lower decode.concurrency below 400")
        self.assertIn("decode.concurrency is 510 requests per replica", c["text"])
        self.assertIn("each replica carried about 400 requests", c["text"])
        # Advice from the latest decision is used when the range gives no value.
        adv = {"kind": "capacity", "title": "Lower decode.concurrency below 250", "text": "t",
               "set": None}
        c = self.run_(*args, advice=adv)["causes"][0]
        self.assertEqual(c["title"], "Lower decode.concurrency below 250")

    def test_past_misses_say_when_and_that_nothing_arrives_now(self):
        # Capped at the end of a load, then the load stops and attainment recovers.
        att = [0.95] * 20 + [0.7] * 5 + [0.99] * 15
        dg = self.run_([D(6, 6, bound="max")] * 25 + [D(6, 6)] * 15, [8] * 25 + [6] * 15,
                       [6] * 40, [6] * 40, att, idle=True)
        self.assertFalse(dg["now"])
        self.assertRegex(dg["summary"], r"for 75 seconds of the last 10 minutes, last at "
                                        r"\d\d:\d\d\. Mostly, decode was held at its "
                                        r"maximum\. No work arrives at decode now: the misses "
                                        r"came while the load was running\.")
        self.assertRegex(dg["causes"][0]["text"], r"^For 75 seconds, last at \d\d:\d\d, ")

    def test_startup_times(self):
        self.assertEqual(diagnose.startup([2, 4, 4, 4, 5, 5], [2, 2, 2, 4, 4, 5], 15),
                         [45, 30])


class Gpus(unittest.TestCase):
    """The GPUs a recommendation saves or needs, per role and for the stack."""

    def test_scale_down_saves_a_replica_of_gpus(self):
        # A LeaderWorkerSet of 4-pod groups, 8 GPUs a pod: 32 GPUs a replica.
        self.assertEqual(timeline.gpus(32, 4, 3), {"perReplica": 32, "current": 128,
                                                   "recommended": 96, "change": -32})

    def test_scale_up_needs_more(self):
        self.assertEqual(timeline.gpus(2, 2, 5)["change"], 6)

    def test_keep_changes_nothing(self):
        self.assertEqual(timeline.gpus(8, 3, 3)["change"], 0)

    def test_no_gpus_or_no_size_no_figure(self):
        self.assertIsNone(timeline.gpus(0, 4, 3))
        self.assertIsNone(timeline.gpus(8, None, 3))
        self.assertIsNone(timeline.gpus(8, 4, None))

    def test_stack_total_over_the_roles(self):
        roles = [timeline.gpus(32, 4, 3), timeline.gpus(32, 11, 10)]
        self.assertEqual(timeline.gpu_total(roles),
                         {"current": 480, "recommended": 416, "change": -64})

    def test_no_total_when_a_role_has_none(self):
        # A total without a role would read as the whole stack.
        self.assertIsNone(timeline.gpu_total([timeline.gpus(32, 4, 3), None]))
        self.assertIsNone(timeline.gpu_total([]))

    def test_page_shows_the_gpus(self):
        with open(Path(dashboard.WEB) / "app.js") as f:
            js = f.read()
        self.assertIn("tile('GPUs'", js)
        self.assertIn("'saves ' + fmtGpus(-g.change)", js)


class Throughput(unittest.TestCase):
    """What the replicas can carry, now and with one more or one fewer, against live demand."""

    def timeline(self, template_name="uncached-concurrency-fc"):
        sig = lambda name, values: {"name": name, "values": values, "query": ""}  # noqa: E731
        return {"template": {"name": template_name},
                "values": [{"name": "prefill.target", "value": "0.7"}, {"name": "prefill.knee", "value": "63500"},
                           {"name": "decode.concurrency", "value": "64"}],
                "roles": [
                    {"name": "prefill", "min": 2, "max": 6, "actual": [4, 4], "ready_series": [4, None],
                     "signals": [sig("offered", [1000000.0, 2000000.0]), sig("comp", [30000.0, 40000.0]),
                                 sig("done", [1000000.0, 1000000.0])]},
                    {"name": "decode", "min": 6, "max": 14, "actual": [14, 6], "ready_series": [14, 6],
                     "signals": [sig("conc", [100.0, 500.0])]}]}

    def test_demand_and_what_the_replicas_carry(self):
        t = throughput.attach(self.timeline())
        p, d = t["prefill"], t["decode"]
        # offered x comp / done: 1M x 3 %, then 2M x 4 %
        self.assertEqual(p["demand"], [30000.0, 80000.0])
        self.assertAlmostEqual(p["capacity"], 44450.0)
        # Ready, else requested; one more and one fewer stay within the bounds
        self.assertEqual(p["atReady"], [4 * 44450.0, 4 * 44450.0])
        self.assertEqual(d["plusOne"], [14 * 64.0, 7 * 64.0])
        self.assertEqual(d["minusOne"], [13 * 64.0, 6 * 64.0])
        # the fewest replicas for the range's peak: 500 / 64 -> 8
        self.assertEqual((d["peak"], d["fewestForPeak"], d["readyNow"]), (500.0, 8, 6))
        self.assertEqual(p["fewestForPeak"], 2)        # 80,000 / 44,450 -> 2, the minimum

    def test_only_for_uncached_concurrency_templates(self):
        self.assertIsNone(throughput.attach(self.timeline("token-aware")))
        self.assertIsNotNone(throughput.attach(self.timeline("uncached-concurrency")))


class Recommend(unittest.TestCase):
    """The template topology recommends for each kind of stack."""

    def rec(self, pd, fc, met=None, routing="direct"):
        met = met or {}
        reqs = {n: {"met": met.get(n, True), "problems": [] if met.get(n, True) else ["x"],
                    "set": {}} for n in template.builtin_names()}
        return topology._recommend({"disaggregated": pd, "flowControl": fc, "routing": routing,
                                    "eppPerRole": False, "templates": reqs})

    def test_aggregated_follows_flow_control(self):
        self.assertEqual(self.rec(False, True)["recommended"], "queue")
        self.assertEqual(self.rec(False, False)["recommended"], "inflight")

    def test_unread_flow_control_counts_as_off(self):
        r = self.rec(True, None, routing="proxy")
        self.assertEqual(r["recommended"], "uncached-concurrency")
        self.assertIn("cannot be read", r["why"])

    def test_unmet_requirements_pass_to_the_next(self):
        r = self.rec(True, True, {"uncached-concurrency-fc": False})
        self.assertEqual(r["recommended"], "token-aware-pd")
        self.assertIn("uncached-concurrency-fc would fit better, but x", r["why"])
        r = self.rec(True, True, {"uncached-concurrency-fc": False, "token-aware-pd": False})
        self.assertEqual(r["recommended"], "")
        self.assertIn("No built-in template fits", r["caveat"])

    def test_unchecked_comes_after_met(self):
        r = self.rec(False, True, {"queue": None})
        self.assertEqual(r["recommended"], "saturation")
        r = self.rec(False, False, {"inflight": None, "token-aware": False})
        self.assertEqual(r["recommended"], "inflight")
        self.assertIn("not checked", r["caveat"])


class AssumedMinCeiling(unittest.TestCase):
    """flowControl.minCeiling, assumed from the EPPs' usage-limit policies."""

    FC = "uncached-concurrency-fc"

    def cfg(self, policy=""):
        c = eppconfig.EPPConfig(source="the test config")
        eppconfig.parse("featureGates:\n- flowControl\nplugins:\n"
                        "- type: approx-prefix-cache-producer\n  name: prefill-prefix-producer\n"
                        + policy + "schedulingProfiles:\n- name: prefill\n", c)
        return c

    def assumed(self, *cfgs, values=None):
        fronts = discover.Model(namespace="ns", name="m")
        roles = ["prefill", "decode"][:len(cfgs)] if len(cfgs) > 1 else [""]
        for i, role in enumerate(roles):
            fronts.epps.append(discover.EPP(service=f"epp{i}", role=role))
        req = topology.requirements(template.load(self.FC), {"prefill", "decode"}, True,
                                    fronts, {f"epp{i}": c for i, c in enumerate(cfgs)},
                                    values or {})
        return req["set"].get("flowControl.minCeiling")

    def holdback(self, v):
        return (f"- type: priority-holdback-policy\n  name: hb\n  parameters:\n"
                f"    minCeiling: {v}\nflowControl:\n  usageLimitPolicyPluginRef: hb\n")

    def test_the_epps_threshold_is_assumed(self):
        self.assertEqual(self.assumed(self.cfg(self.holdback(0.6))), "0.6")
        self.assertEqual(self.assumed(self.cfg()), "1")

    def test_the_default_or_a_set_value_is_not_assumed(self):
        self.assertIsNone(self.assumed(self.cfg(self.holdback(0.75))))
        self.assertIsNone(self.assumed(self.cfg(self.holdback(0.6)),
                                       values={"flowControl.minCeiling": "0.5"}))

    def test_disagreeing_or_unresolvable_epps_assume_nothing(self):
        self.assertIsNone(self.assumed(self.cfg(self.holdback(0.6)), self.cfg()))
        self.assertEqual(self.assumed(self.cfg(self.holdback(0.6)),
                                      self.cfg(self.holdback(0.6))), "0.6")
        soft = ("- type: soft-reflective-ceiling-policy\n  name: s\n"
                "flowControl:\n  usageLimitPolicyPluginRef: s\n")
        self.assertIsNone(self.assumed(self.cfg(soft)))


class Server(unittest.TestCase):
    """The API end to end, against the fake cluster."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        fake = HERE / "fake_kubectl.py"
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        cls.old = {k: os.environ.get(k) for k in
                   ("SCALING_ADVISOR_KUBECTL", "SCALING_ADVISOR_CONFIG", "FAKE_PROM_VALUES")}
        os.environ.update({"SCALING_ADVISOR_KUBECTL": str(fake),
                           "SCALING_ADVISOR_CONFIG": os.path.join(cls.tmp.name, "config.json"),
                           "FAKE_PROM_VALUES": json.dumps(
                               {"conc": {"from": 300, "to": 1400, "over": 1800}})})
        state = dashboard.State(None, None, None, False, False)
        handler = type("H", (dashboard.Handler,), {"state": state})
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for k, v in cls.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.tmp.cleanup()

    def call(self, path, body=None, headers=None):
        h = {"X-Scaling-Advisor": "1"} if headers is None else headers
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h = {**h, "Content-Type": "application/json"}
        req = urllib.request.Request(self.base + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_api_needs_the_header(self):
        self.assertEqual(self.call("/api/clusters", headers={})[0], 403)
        code, _ = self.call("/api/clusters", headers={"X-Scaling-Advisor": "1",
                                                      "Origin": "https://evil.example"})
        self.assertEqual(code, 403)

    def test_static_files(self):
        # The page's own fonts and icon, with their types: the page loads nothing else.
        for name, ctype in (("geist.woff2", "font/woff2"), ("bricolage-grotesque.woff2",
                                                             "font/woff2"),
                            ("llm-d-icon.svg", "image/svg+xml"),
                            ("FONTS-LICENSE.txt", "text/plain; charset=utf-8")):
            with urllib.request.urlopen(self.base + "/" + name, timeout=10) as r:
                self.assertEqual(r.headers["Content-Type"], ctype, name)
                self.assertTrue(r.read(4), name)
        with open(Path(dashboard.WEB) / "index.html") as f:
            self.assertNotIn("googleapis", f.read())

    def test_context_picker_label(self):
        # With no saved context the picker says so, instead of reading like a missing value.
        with open(Path(dashboard.WEB) / "app.js") as f:
            js = f.read()
        self.assertIn("'No saved context'", js)
        self.assertNotIn("'None yet'", js)

    def test_lists(self):
        self.assertEqual(self.call("/api/clusters")[1], {"clusters": ["fake", "other"],
                                                         "current": "fake"})
        self.assertEqual(self.call("/api/models?cluster=fake")[1]["models"][0]["name"],
                         "DeepSeek-V2-Lite")
        self.assertEqual(self.call("/api/models?cluster=fake&namespace=llm-d")[1],
                         {"models": [{"namespace": "llm-d", "name": "DeepSeek-V2-Lite",
                                      "label": True, "workloads": "Deployments",
                                      "roles": {"decode": ["ds-lite-decode"],
                                                "prefill": ["ds-lite-prefill"]},
                                      "pools": [{"name": "ds-lite", "epp": "ds-lite-router-epp",
                                                 "epp_deployment": "", "role": ""}],
                                      "coordinators": [], "notes": []}],
                          "namespace": "llm-d", "migrated": []})
        self.assertEqual(self.call("/api/namespaces?cluster=fake")[1],
                         {"namespaces": ["default", "llm-d"], "current": "default"})
        names = [t["name"] for t in self.call("/api/templates")[1]["templates"]]
        self.assertIn("uncached-concurrency", names)

    def test_metrics_of_queries(self):
        code, d = self.call("/api/metrics", {"queries": [
            'sum(vllm:num_requests_running{pod=~"a"}) + sum(vllm:num_requests_waiting{pod=~"a"})',
            'max(kube_deployment_spec_replicas{deployment="d"})',
            'sum(rate(vllm:num_requests_running{pod=~"b"}[1m]))']})
        self.assertEqual(code, 200, d)
        by = {m["name"]: m for m in d["metrics"]}
        self.assertEqual(list(by), ["vllm:num_requests_running", "vllm:num_requests_waiting",
                                    "kube_deployment_spec_replicas"])
        self.assertEqual(by["vllm:num_requests_running"]["queries"], [0, 2])
        self.assertEqual(by["vllm:num_requests_running"]["component"], "vLLM")
        self.assertTrue(by["kube_deployment_spec_replicas"]["means"])
        self.assertEqual(self.call("/api/metrics", {"queries": "x"})[0], 400)

    def test_timeline(self):
        code, d = self.call("/api/timeline", {
            "cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite",
            "template": "uncached-concurrency", "start": -3600, "end": None,
            "set": {"slo.itl": "0.1"}})
        self.assertEqual(code, 200, d)
        n = len(d["times"])
        self.assertEqual(n, 240)
        dec = d["roles"][1]
        self.assertEqual(dec["name"], "decode")
        for k in ("actual", "ready_series", "recommended", "need"):
            self.assertEqual(len(dec[k]), n, k)
        self.assertEqual(dec["gpusPerPod"], 1)
        self.assertEqual(dec["recommended"][-1], 3)
        # GPUs now and at the recommended size, per role and over the stack.
        for r in d["roles"]:
            cur, fin = r["latest"]["current"], r["latest"]["final"]
            self.assertEqual(r["gpus"], {"perReplica": r["gpusPerPod"],
                                         "current": cur * r["gpusPerPod"],
                                         "recommended": fin * r["gpusPerPod"],
                                         "change": (fin - cur) * r["gpusPerPod"]}, r["name"])
        self.assertEqual(d["gpus"]["change"], sum(r["gpus"]["change"] for r in d["roles"]))
        self.assertEqual(dec["asked"][-1], 3)
        pre = d["roles"][0]
        self.assertEqual((pre["latest"]["asked"], pre["latest"]["bound"],
                          pre["latest"]["unbounded"]), (1, "min", 1))
        self.assertEqual((pre["advice"][0]["kind"], pre["advice"][0]["category"]),
                         ("lower-min", "Bounds"))
        self.assertEqual(len(dec["terms"]), 4)
        # The busiest pod handled 60 % of 30,000 prompt tokens/s, below prefill.knee.
        cal = pre["calibration"]
        self.assertEqual((cal["kind"], cal["parameter"], cal["sized"], cal["verdict"]),
                         ("peak", "prefill.knee", 53628 * 0.7, "unproven"))
        self.assertEqual((cal["peak"], cal["pod"], cal["lookback"]),
                         (18000, "ds-lite-prefill-7d9f-0abcd", "24h"))
        self.assertEqual([p["peak"] for p in cal["pods"]], [18000, 12000])
        self.assertTrue(cal["query"].startswith("(sum by (pod)"), cal["query"])
        self.assertIn("[24h:1m]", cal["query"])
        self.assertNotIn("capacity", [a["kind"] for a in pre["advice"]])
        _, low = self.call("/api/timeline", {
            "cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite",
            "template": "uncached-concurrency", "start": -3600, "end": None,
            "set": {"prefill.knee": "15000", "prefill.peakLookback": "6h"}})
        cal = low["roles"][0]["calibration"]
        self.assertEqual((cal["verdict"], cal["set"]), ("low", {"prefill.knee": "18000"}))
        self.assertIn("[6h:1m]", cal["query"])
        self.assertEqual(dec["calibration"]["parameter"], "decode.concurrency")
        self.assertTrue(dec["prediction"]["sentences"])
        # The need chart's forecast: decode's output-demand term reads only rates.
        self.assertNotIn("times", dec["prediction"])
        self.assertEqual([t["index"] for t in dec["forecast"]["terms"]], [1])
        self.assertTrue(dec["forecast"]["method"])
        # The stack's prompt-token rates: the fake EPP runs no Flow Control, so incoming is
        # the prompt tokens its prefix producer records at dispatch.
        rates = {m["name"]: m for m in d["rates"]["metrics"]}
        self.assertFalse(d["rates"]["flowControl"])
        self.assertIn('plugin_name="approx-prefix-cache-producer",endpoint_role="prefill"',
                      rates["incoming"]["query"])
        self.assertIn("vllm:prompt_tokens_total", rates["outgoing"]["query"])
        self.assertIsNotNone(rates["incoming"]["latest"])
        self.assertEqual(len(rates["outgoing"]["values"]), n)
        self.assertIn("dispatches each request when it arrives", rates["incoming"]["text"])
        # TTFT and the prompts are distributions; the Flow Control queue, which the fake
        # EPP does not run, is left out.
        self.assertEqual([m["name"] for m in d["slo"]["metrics"]],
                         ["itl", "queue-prefill", "queue-decode"])
        ttft, prompt = d["slo"]["distributions"]
        self.assertEqual([q["q"] for q in ttft["quantiles"]], [0.5, 0.9, 0.99])
        self.assertAlmostEqual(ttft["quantiles"][0]["latest"], 0.5)
        self.assertAlmostEqual(prompt["quantiles"][0]["latest"], 416)
        self.assertEqual(prompt["unit"], "tokens")
        self.assertAlmostEqual(d["slo"]["metrics"][1]["latest"], 0.92)
        itl = d["slo"]["metrics"][0]
        self.assertEqual(itl["threshold"], 0.1)
        self.assertAlmostEqual(itl["latest"], 0.9)
        self.assertIn({"name": "slo.itl", "value": "0.1", "source": "set", "default": "0.05"},
                      d["values"])
        # The deployed ScaledObject sets decode.maxReplicas: a value, not a difference.
        self.assertIn({"name": "decode.maxReplicas", "value": "8", "source": "deployed",
                       "default": "6"}, d["values"])
        self.assertEqual(dec["max"], 8)
        # The fake's decode ScaledObject differs from the template, so it is replayed too.
        dep = dec["deployed"]
        self.assertEqual((dep["name"], dep["matches"], dep["max"]), ("ds-lite-decode", False, 8))
        self.assertFalse(any("maxReplicaCount" in x for x in dep["diffs"]))
        self.assertIn("triggers conc (the template has conc, lam, gen, ok, pods, kv, itl)",
                      dep["diffs"])
        self.assertEqual(len(dep["recommended"]), n)
        self.assertEqual(dep["recommended"][-1], 6)       # 1,400 requests at 250 per replica
        self.assertEqual(d["roles"][0]["deployed"], {"name": None, "matches": None,
                                                     "diffs": []})
        conc = dec["signals"][0]
        self.assertTrue(conc["explain"].startswith("The requests on the decode pods"))
        self.assertIn("the formula uses it for the requests in progress", conc["usage"][0])
        self.assertIn("KEDA falls back to 2 replicas, or the current size if larger",
                      conc["usage"][1])
        self.assertIn("  name: conc\n", conc["yaml"])
        self.assertIn('ignoreNullValues: "false"', conc["yaml"])
        self.assertIn('pod=~"ds-lite-decode-', conc["yaml"])
        sel = 'namespace="llm-d",pod=~"ds-lite-decode-[0-9a-z]+-[0-9a-z]{5}",role="decode"'
        self.assertEqual(conc["query"], f"sum(vllm:num_requests_running{{{sel}}}) + "
                                        f"sum(vllm:num_requests_waiting{{{sel}}})")
        self.assertEqual(dec["queries"]["requested"], 'max(kube_deployment_spec_replicas'
                         '{namespace="llm-d",deployment="ds-lite-decode"})')
        self.assertIn("kube_deployment_status_replicas_ready", dec["queries"]["ready"])
        self.assertTrue(dec["formula"].startswith("max(conc / 510,"))
        self.assertIn("vllm:inter_token_latency_seconds_bucket{", itl["query"])
        self.assertIn("Predictions start from it", conc["usage"][-1])
        self.assertIn("Predictions compare it with the work leaving the role",
                      dec["signals"][1]["usage"][-1])
        # The fake router's 3 requests/s match decode's 3 finished per second.
        self.assertIn("match the requests decode finishes", " ".join(
            dec["prediction"]["sentences"]))
        self.assertIn("formula: \"max(conc / 510,", dec["scaling"])

    def test_capacity(self):
        # From Prometheus over the range: the fake answers per pod, every pod saturated.
        code, d = self.call("/api/capacity", {"cluster": "fake", "namespace": "llm-d",
                                              "model": "DeepSeek-V2-Lite", "start": -600})
        self.assertEqual(code, 200, d)
        self.assertEqual((d["source"], d["role"], d["live"]), ("prometheus", "decode", True))
        n = len(d["times"])
        self.assertGreater(n, 1)
        self.assertEqual(d["latest"]["status"], "saturated")
        self.assertTrue(d["limits"][0].startswith("vLLM: --max-num-seqs 64"))
        for p in d["pods"]:
            self.assertEqual(len(p["running"]), n)
            self.assertEqual(p["slots"][-1], 64)
        self.assertEqual(d["pool"]["count"]["saturated"][-1], len(d["latest"]["pods"]))

    def test_capacity_from_the_pods(self):
        # No Prometheus answers: each call adds one live reading of the pods.
        st = self.httpd.RequestHandlerClass.state
        old = dashboard.CAPACITY_WINDOW
        dashboard.CAPACITY_WINDOW = 0.2
        st._capacity_prom = lambda cluster, use: None
        try:
            body = {"cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite"}
            code, d = self.call("/api/capacity", body)
            self.assertEqual(code, 200, d)
            self.assertEqual((d["source"], len(d["times"])), ("pods", 1))
            code, d = self.call("/api/capacity", body)
            self.assertEqual(len(d["times"]), 2)
            self.assertIn(d["latest"]["status"], ("saturated", "uneven", "near", "headroom"))
            code, d = self.call("/api/capacity", {**body, "start": 0, "end": 60})
            self.assertEqual(code, 400)
        finally:
            dashboard.CAPACITY_WINDOW = old
            del st._capacity_prom
            st.capacities.clear()

    def test_check(self):
        code, d = self.call("/api/check", {"cluster": "fake", "namespace": "llm-d",
                                           "model": "DeepSeek-V2-Lite", "template": "queue"})
        self.assertEqual(code, 200, d)
        # The fake EPP runs without Flow Control, which the queue template needs.
        self.assertEqual((d["template"], d["failed"], d["verdict"]),
                         ("queue", True, "not compatible"))
        areas = {r["area"] for r in d["results"]}
        self.assertTrue({"template", "model", "epp", "prometheus", "signals: pool",
                         "keda"} <= areas)
        self.assertTrue(any(r["area"] == "epp" and r["status"] == "fail"
                            and "needs Flow Control" in r["text"] for r in d["results"]))
        self.assertIn({"area": "model", "status": "warn", "text": "The model also has prefill "
                       "workloads, which the template does not scale.",
                       "fix": "Check that the template is meant for this topology.",
                       "runtime": False},
                      d["results"])
        code, d = self.call("/api/check", {"cluster": "fake"})
        self.assertEqual(code, 400)

    def test_template_page(self):
        code, d = self.call("/api/template?name=token-aware")
        self.assertEqual(code, 200, d)
        self.assertEqual((d["name"], d["model"], d["calibration"]["required"]),
                         ("token-aware", "Qwen3-32B", True))
        self.assertIn("llm_d_epp_inflight_tokens", {m["name"] for m in d["metrics"]})
        code, d = self.call("/api/templates")
        self.assertEqual({t["name"]: t["calibrate"] for t in d["templates"]}["inflight"], False)
        # Built-in names only: the page reads no file.
        code, d = self.call("/api/template?name=" + str(HERE / "fake_kubectl.py"))
        self.assertEqual(code, 404)

    def test_filled_template_page(self):
        code, d = self.call("/api/template", {"cluster": "fake", "namespace": "llm-d",
                                              "model": "DeepSeek-V2-Lite",
                                              "template": "uncached-concurrency", "set": {"decode.maxReplicas": "7"}})
        self.assertEqual(code, 200, d)
        self.assertEqual((d["filled"], d["selection"]["pools"], d["keda"]["deployed"],
                          d["keda"]["inSync"]), (True, ["ds-lite"], True, False))
        p = next(x for x in d["parameters"] if x["name"] == "decode.maxReplicas")
        self.assertEqual((p["value"], p["deployed"], p["sync"]), ("7", "8", "differs"))

    def test_context_parameters(self):
        ctx = {"name": "with-values", "cluster": "fake", "namespace": "llm-d",
               "model": "DeepSeek-V2-Lite", "template": "uncached-concurrency"}
        self.assertEqual(self.call("/api/contexts", ctx)[0], 200)
        code, d = self.call("/api/contexts/parameters", {
            "name": "with-values", "template": "uncached-concurrency",
            "parameters": {"decode.concurrency": "274", "decode.kvLimit": ""}})
        self.assertEqual(code, 200, d)
        saved = next(c for c in d["contexts"] if c["name"] == "with-values")
        self.assertEqual(saved["parameters"], {"uncached-concurrency": {"decode.concurrency": "274"}})
        # Editing the context keeps them; clearing them forgets the template's entry.
        self.call("/api/contexts", {**ctx, "previous": "with-values", "name": "renamed"})
        d = self.call("/api/contexts")[1]
        self.assertEqual(next(c for c in d["contexts"] if c["name"] == "renamed")["parameters"],
                         {"uncached-concurrency": {"decode.concurrency": "274"}})
        d = self.call("/api/contexts/parameters", {"name": "renamed", "template":
                                                   "uncached-concurrency", "parameters": {}})[1]
        self.assertIsNone(next(c for c in d["contexts"] if c["name"] == "renamed")["parameters"])
        self.assertEqual(self.call("/api/contexts/parameters", {"name": "nope", "template": "x",
                                                                "parameters": {}})[0], 404)
        self.call("/api/contexts/remove", {"name": "renamed"})

    def test_timeline_has_the_throughput_chart(self):
        code, d = self.call("/api/timeline", {"cluster": "fake", "template": "uncached-concurrency",
                                               "start": -900})
        self.assertEqual(code, 200, d)
        n = len(d["times"])
        for name in ("prefill", "decode"):
            t = d["throughput"][name]
            self.assertEqual([len(t[k]) for k in ("demand", "atReady", "plusOne", "minusOne")], [n] * 4)
            self.assertGreater(t["capacity"], 0)
        _, other = self.call("/api/timeline", {"cluster": "fake", "template": "token-aware-pd", "start": -900})
        self.assertIsNone(other.get("throughput"))

    def test_historical_range_has_no_prediction(self):
        import time
        end = time.time() - 600
        code, d = self.call("/api/timeline", {
            "cluster": "fake", "template": "uncached-concurrency", "start": end - 1800,
            "end": end})
        self.assertEqual(code, 200, d)
        self.assertFalse(d["live"])
        self.assertIsNone(d["roles"][0]["prediction"])
        self.assertEqual([r["advice"] for r in d["roles"]], [[], []])

    def test_roles_share_the_grid_when_the_clock_ticks(self):
        # Each role's history used to read the clock itself: a 15 s boundary between the
        # two reads gave the roles different grids.
        from scaling_advisor import collect
        real, ticks = collect.time.time, iter(range(10**6))
        collect.time.time = lambda: real() + 15 * next(ticks)
        try:
            code, d = self.call("/api/timeline", {"cluster": "fake",
                                                  "template": "uncached-concurrency",
                                                  "start": -900})
        finally:
            collect.time.time = real
        self.assertEqual(code, 200, d)
        self.assertEqual(len(d["roles"][0]["actual"]), len(d["times"]))

    def test_display_grid_is_at_most_720_points(self):
        import time
        end = (time.time() // 120 - 10) * 120
        code, d = self.call("/api/timeline", {"cluster": "fake",
                                              "template": "uncached-concurrency",
                                              "start": end - 86400, "end": end})
        self.assertEqual(code, 200, d)
        self.assertLessEqual(len(d["times"]), 720)

    def test_bad_input(self):
        code, d = self.call("/api/timeline", {"cluster": "fake",
                                              "template": "uncached-concurrency",
                                              "start": -200000})
        self.assertEqual(code, 400)
        self.assertIn("24 hours", d["error"])
        code, d = self.call("/api/timeline", {"cluster": "fake",
                                              "template": "uncached-concurrency",
                                              "set": {"nope": "1"}})
        self.assertEqual(code, 400)
        code, d = self.call("/api/timeline", {"cluster": "fake",
                                              "template": "uncached-concurrency",
                                              "set": {"slo.queue": "inf"}})
        self.assertEqual(code, 400, d)
        self.assertIn("finite", d["error"])
        req = urllib.request.Request(self.base + "/api/timeline", data=b"[1]", headers={
            "X-Scaling-Advisor": "1", "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(e.exception.code, 400)

    def test_auth(self):
        self.assertEqual(self.call("/api/auth?cluster=fake")[1]["ok"], True)
        os.environ["FAKE_AUTH"] = "expired"
        try:
            d = self.call("/api/auth?cluster=fake")[1]
            # Expired credentials are not an empty cluster: the model list says why it fails.
            code, pools = self.call("/api/models?cluster=fake&namespace=llm-d")
        finally:
            os.environ.pop("FAKE_AUTH")
        self.assertEqual((d["ok"], d["expired"]), (False, True))
        self.assertIn("they have expired or been revoked", d["message"])
        self.assertEqual(code, 400, pools)
        self.assertIn("they have expired or been revoked", pools["error"])

    def test_models_behind_a_coordinator(self):
        # One pool per role behind a Coordinator: one model, with both pools.
        os.environ["FAKE_COORDINATOR"] = "3epp"
        try:
            models = self.call("/api/models?cluster=fake&namespace=llm-d")[1]["models"]
        finally:
            os.environ.pop("FAKE_COORDINATOR")
        self.assertEqual([(m["name"], m["coordinators"], [(p["name"], p["role"])
                                                          for p in m["pools"]])
                          for m in models],
                         [("DeepSeek-V2-Lite", ["llm-d-coordinator"],
                           [("ds-lite-prefill", "prefill"), ("ds-lite-decode", "decode")])])

    def test_models_migrate_contexts_saved_with_a_pool(self):
        # A context saved before models names an InferencePool, or the Coordinator a stack
        # was named after: listing the models rewrites it with the model.
        cfg = dashboard.config.load()
        cfg["saved_contexts"] = {
            "old": {"cluster": "fake", "namespace": "llm-d", "pool": "ds-lite",
                    "epp": "ds-lite-router-epp", "template": "inflight"},
            "coord": {"cluster": "fake", "namespace": "llm-d", "pool": "llm-d-coordinator"}}
        dashboard.config.save(cfg)
        try:
            listed = {x["name"]: x for x in self.call("/api/contexts")[1]["contexts"]}
            self.assertEqual((listed["old"]["model"], listed["old"]["pool"]), (None, "ds-lite"))
            self.assertEqual(self.call("/api/models?cluster=fake&namespace=llm-d")[1]
                             ["migrated"], ["old"])
            os.environ["FAKE_COORDINATOR"] = "3epp"
            try:
                d = self.call("/api/models?cluster=fake&namespace=llm-d")[1]
            finally:
                os.environ.pop("FAKE_COORDINATOR")
            self.assertEqual(d["migrated"], ["coord"])
            saved = dashboard.config.saved_contexts()
            self.assertEqual((saved["old"]["model"], saved["coord"]["model"]),
                             ("DeepSeek-V2-Lite", "DeepSeek-V2-Lite"))
            self.assertNotIn("pool", saved["old"])
            self.assertEqual(saved["old"]["template"], "inflight")
        finally:
            for name in ("old", "coord"):
                self.call("/api/contexts/remove", {"name": name})

    def topology(self, model="DeepSeek-V2-Lite", **env):
        os.environ.update(env)
        try:
            return self.call(f"/api/topology?cluster=fake&namespace=llm-d&model={model}")
        finally:
            for k in env:
                os.environ.pop(k)

    def test_topology(self):
        # P/D on Deployments, Flow Control off, and nothing known to send prefill its work.
        code, t = self.topology()
        self.assertEqual(code, 200, t)
        self.assertEqual((t["disaggregated"], t["workloads"], t["flowControl"], t["routing"]),
                         (True, "Deployments", False, "unknown"))
        self.assertEqual(t["recommended"], "uncached-concurrency")
        self.assertIn("routing sidecar", t["caveat"])
        # The decode pods' routing sidecar sends the prefill: proxy mode, no caveat.
        t = self.topology(FAKE_PROXY="1")[1]
        self.assertEqual((t["routing"], t["caveat"]), ("proxy", ""))
        self.assertEqual(t["roles"]["decode"][0]["proxy"], "routing-proxy")
        # Flow Control on, a DisaggregatedSet's LeaderWorkerSets.
        t = self.topology(FAKE_LWS="1", FAKE_EPP_ARGS=json.dumps(
            ["--pool-name", "ds-lite", "--config-file", "/config/epp.yaml",
             "--feature-gates=flowControl"]))[1]
        self.assertEqual((t["workloads"], t["flowControl"], t["recommended"]),
                         ("DisaggregatedSet ds-lite", True, "uncached-concurrency-fc"))
        # Its default prefix producer is not the EPP's, nor its minCeiling the threshold of
        # the EPP's default usage-limit policy: checked with the EPP's, and said.
        self.assertEqual(t["templates"]["uncached-concurrency-fc"]["set"],
                         {"epp.prefixProducer": "approx-prefix-cache-producer",
                          "flowControl.minCeiling": "1"})
        self.assertIn("epp.prefixProducer=approx-prefix-cache-producer, "
                      "flowControl.minCeiling=1 to match the EPP's plugins", t["caveat"])

    def test_topology_checks_template_requirements(self):
        t = self.topology()[1]
        req = t["templates"]
        self.assertEqual((req["uncached-concurrency"]["met"], req["token-aware-pd"]["met"]),
                         (True, True))
        self.assertFalse(req["uncached-concurrency-fc"]["met"])
        self.assertTrue(any("needs Flow Control" in p
                            for p in req["uncached-concurrency-fc"]["problems"]))
        self.assertIn("it scales one role", req["inflight"]["problems"][0])
        # Flow Control on, and no prefix cache producer: the uncached templates do not fit.
        t = self.topology(FAKE_EPP_CONFIG=json.dumps(
            "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\nfeatureGates:\n"
            "- flowControl\nplugins:\n- type: active-request-scorer\n"
            "schedulingProfiles:\n- name: default\n"))[1]
        self.assertEqual(t["recommended"], "token-aware-pd")
        self.assertIn("needs a prefix cache producer",
                      t["templates"]["uncached-concurrency-fc"]["problems"][0])
        self.assertIn("uncached-concurrency-fc would fit better", t["why"])

    def test_topology_takes_the_contexts_parameters(self):
        self.call("/api/contexts", {"name": "topo", "cluster": "fake", "namespace": "llm-d",
                                    "model": "DeepSeek-V2-Lite", "prometheus": "default"})
        self.call("/api/contexts/parameters", {
            "name": "topo", "template": "uncached-concurrency",
            "parameters": {"epp.prefixProducer": "nope"}})
        try:
            t = self.call("/api/topology?cluster=fake&namespace=llm-d&model=DeepSeek-V2-Lite"
                          "&use=topo")[1]
        finally:
            self.call("/api/contexts/remove", {"name": "topo"})
        req = t["templates"]["uncached-concurrency"]
        self.assertFalse(req["met"])
        self.assertIn('plugin_name="nope"', req["problems"][0])

    def test_topology_behind_a_coordinator(self):
        # One EPP for every role: its request counts are phases, which the caveat says.
        t = self.topology(FAKE_COORDINATOR="1")[1]
        self.assertEqual((t["routing"], t["coordinator"], t["eppPerRole"]),
                         ("coordinator", "llm-d-coordinator", False))
        self.assertIn("phases, not client requests", t["caveat"])
        # One EPP per role: Flow Control is read from each, and the prefill EPP decides.
        t = self.topology(FAKE_COORDINATOR="3epp")[1]
        self.assertEqual(t["flowControlByEpp"], {"ds-lite-prefill-epp": False,
                                                 "ds-lite-decode-epp": False})
        self.assertEqual((t["eppPerRole"], t["recommended"], t["caveat"]),
                         (True, "uncached-concurrency", ""))

    def test_topology_of_an_unknown_model(self):
        self.assertEqual(self.topology("nope")[0], 404)
        self.assertEqual(self.call("/api/topology?cluster=fake&namespace=llm-d")[0], 400)

    def test_the_model_and_the_templates(self):
        # The model (its pods' llm-d.ai/model label) and the template's, matched
        # in the answer and on each calibration panel, with a note when they differ.
        code, d = self.call("/api/timeline", {
            "cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite",
            "template": "uncached-concurrency", "start": -3600, "end": None})
        self.assertEqual(code, 200, d)
        self.assertEqual(d["model"]["label"], "DeepSeek-V2-Lite")
        self.assertEqual(d["template"]["model"], "DeepSeek-V2-Lite")
        cal = d["roles"][0]["calibration"]
        self.assertEqual((cal["modelLabel"], cal["templateModel"]),
                         ("DeepSeek-V2-Lite", "DeepSeek-V2-Lite"))
        self.assertFalse(any("calibrated for" in n for n in d["notes"]))
        # token-aware-pd was calibrated for gpt-oss-120b: the answer says so, and each
        # calibration panel carries both models for the page to warn about.
        code, d = self.call("/api/timeline", {
            "cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite",
            "template": "token-aware-pd", "start": -3600, "end": None})
        self.assertEqual(code, 200, d)
        self.assertEqual(d["model"]["label"], "DeepSeek-V2-Lite")
        self.assertEqual(d["template"]["model"], "gpt-oss-120b")
        cal = d["roles"][0]["calibration"]
        self.assertEqual((cal["modelLabel"], cal["templateModel"]),
                         ("DeepSeek-V2-Lite", "gpt-oss-120b"))
        self.assertIn("the template's constants were calibrated for gpt-oss-120b; "
                      "this is DeepSeek-V2-Lite", d["notes"])

    def test_saved_contexts(self):
        self.assertEqual(self.call("/api/contexts")[1], {"contexts": []})
        pool = {"cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite",
                "template": "inflight"}
        code, d = self.call("/api/contexts", {**pool, "name": " "})
        self.assertEqual((code, d["error"]), (400, "A context needs a name."))
        # By default a context reads its cluster's Prometheus.
        code, d = self.call("/api/contexts", {**pool, "name": "dev"})
        self.assertEqual(code, 200, d)
        self.assertEqual(d["saved"], "dev")
        self.assertEqual(d["contexts"], [{"name": "dev", **pool, "prometheus": None,
                                         "mimir": None, "tenant": None,
                                         "parameters": None}])
        ctx_prom = self.call("/api/prom?cluster=fake")[1]["selected"]["describe"]
        code, d = self.call("/api/contexts", {**pool, "name": "dev"})
        self.assertEqual((code, d["error"]), (409, "A context named dev already exists."))
        try:
            # A candidate discovery finds, probed before it is saved.
            info = self.call("/api/prom?cluster=fake&find=1")[1]
            self.assertEqual(info["candidates"][0]["index"], 1)
            code, d = self.call("/api/contexts", {**pool, "name": "dev", "previous": "dev",
                                                "prometheus": {"index": 1}})
            self.assertEqual(code, 200, d)
            self.assertEqual(d["contexts"][0]["prometheus"], info["candidates"][0]["describe"])
            # A context with a Prometheus of its own reads it, not the cluster's.
            own = {"kind": "service", "source": "test", "namespace": "metrics",
                   "name": "thanos", "port": "9091"}
            dashboard.config.save_context("dev", {**pool, "prometheus": own})
            sel = self.call("/api/prom?cluster=fake&use=dev")[1]["selected"]
            self.assertEqual((sel["describe"], sel["own"]), ("svc/metrics/thanos:9091", True))
            self.assertFalse(self.call("/api/prom?cluster=fake")[1]["selected"]["own"])
            code, t = self.call("/api/timeline", {**pool, "use": "dev", "start": -900})
            self.assertEqual(code, 200, t)
            self.assertEqual(t["model"]["prometheus"], "svc/metrics/thanos:9091")
            code, t = self.call("/api/timeline", {**pool, "start": -900})
            self.assertEqual(t["model"]["prometheus"], ctx_prom)
            code, c = self.call("/api/check", {**pool, "use": "dev"})
            self.assertEqual(code, 200, c)
            self.assertIn("svc/metrics/thanos:9091",
                          " ".join(r["text"] for r in c["results"] if r["area"] == "prometheus"))
            # Renaming keeps the Prometheus when asked to.
            code, d = self.call("/api/contexts", {**pool, "name": "prod", "previous": "dev",
                                                "prometheus": "keep"})
            self.assertEqual([(x["name"], x["prometheus"]) for x in d["contexts"]],
                             [("prod", "svc/metrics/thanos:9091")])
            code, d = self.call("/api/timeline", {**pool, "cluster": "other", "use": "prod"})
            self.assertEqual((code, d["error"]), (400, "Context prod is on cluster fake, not other."))
            code, d = self.call("/api/prom?cluster=fake&use=nope")
            self.assertEqual((code, d["error"]), (404, "There is no saved context named nope."))
        finally:
            for name in ("dev", "prod"):
                self.call("/api/contexts/remove", {"name": name})

    def test_mimir_tenant(self):
        os.environ["FAKE_MIMIR"] = "team-a"
        try:
            info = self.call("/api/prom?cluster=fake&find=1")[1]
            mimir = next(c for c in info["candidates"] if c["mimir"])
            self.assertEqual(mimir["describe"],
                             "svc/mimir/mimir-query-frontend:http-metrics/prometheus")
            pool = {"cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite",
                    "template": "inflight"}
            code, d = self.call("/api/contexts", {**pool, "name": "mim",
                                                "prometheus": {"index": mimir["index"]}})
            self.assertEqual(code, 502, d)
            self.assertIn("Mimir needs a tenant", d["error"])
            code, d = self.call("/api/contexts", {**pool, "name": "mim", "prometheus": {
                "index": mimir["index"], "tenant": "team-a"}})
            self.assertEqual(code, 200, d)
            self.assertEqual(d["contexts"][0]["prometheus"], mimir["describe"] + " (tenant team-a)")
            code, t = self.call("/api/timeline", {**pool, "use": "mim", "start": -900})
            self.assertEqual(code, 200, t)
            self.assertTrue(self.call("/api/prom?cluster=fake&use=mim")[1]["selected"]["mimir"])
            ctx = self.call("/api/contexts")[1]["contexts"][0]
            self.assertEqual((ctx["mimir"], ctx["tenant"]), (True, "team-a"))
            # Keeping the endpoint takes the tenant the form names now.
            code, d = self.call("/api/contexts", {**pool, "name": "mim", "previous": "mim",
                                                "prometheus": {"keep": True, "tenant": "team-b"}})
            self.assertEqual(code, 502, d)
            self.assertIn("no org id", d["error"])
            code, d = self.call("/api/contexts", {**pool, "name": "mim", "previous": "mim",
                                                "prometheus": {"keep": True, "tenant": "team-a"}})
            self.assertEqual(code, 200, d)
            # A Mimir URL is read under /prometheus, whether it ends with it or not.
            for url in ("http://127.0.0.1:1", "http://127.0.0.1:1/prometheus/"):
                self.assertEqual(dashboard.prom.mimir_url(url),
                                 ("http://127.0.0.1:1", "/prometheus"))
        finally:
            os.environ.pop("FAKE_MIMIR")
            self.call("/api/contexts/remove", {"name": "mim"})
            kube.stop_proxies()
        self.assertEqual(self.call("/api/contexts")[1], {"contexts": []})
        self.assertEqual(self.call("/api/contexts/remove", {"name": "dev"})[0], 404)

    def test_reset_to_factory(self):
        pool = {"cluster": "fake", "namespace": "llm-d", "model": "DeepSeek-V2-Lite"}
        self.assertEqual(self.call("/api/prom?cluster=fake")[0], 200)   # saves the choice
        self.assertEqual(self.call("/api/contexts", {**pool, "name": "a"})[0], 200)
        self.assertEqual(self.call("/api/contexts", {**pool, "name": "b"})[0], 200)
        code, d = self.call("/api/contexts/reset", {})
        self.assertEqual(code, 200, d)
        self.assertEqual(d, {"contexts": [], "removed": {"contexts": 2, "prometheus": 1}})
        self.assertIsNone(dashboard.config.get_prometheus("fake"))
        self.assertNotIn("contexts", dashboard.config.load())
        # The page still finds the cluster's only Prometheus again, and saves it.
        self.assertIsNotNone(self.call("/api/prom?cluster=fake")[1]["selected"])

if __name__ == "__main__":
    unittest.main()

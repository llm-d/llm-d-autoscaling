import json
import math
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from recommender import dashboard, engine, predict, slo, template  # noqa: E402
from test_recommender import DECODE, flat, history, scalers, UNCACHED  # noqa: E402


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

    def test_no_requests(self):
        self.assertIsNone(slo.share_under([(0.1, 0.0), (math.inf, 0.0)], 0.05))
        self.assertIsNone(slo.share_under([], 0.05))

    def test_template_slos_follow_the_parameters(self):
        v = {k: "X" for k in UNCACHED.needs()}
        s = template.slos(UNCACHED, {**v, "slo.itl": "0.04", "slo.attainment": "0.95"})
        self.assertEqual(s.attainment, 0.95)
        self.assertEqual([(m.name, m.threshold) for m in s.metrics],
                         [("ttft", 2.0), ("itl", 0.04)])
        itl = scalers(**{"slo.attainment": "0.95"})["decode"].triggers[-1]
        self.assertIn("histogram_quantile(0.95,", itl.query)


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


class Predict(unittest.TestCase):
    def setUp(self):
        self.decode = scalers()["decode"]

    def ramp(self, start, slope_per_point):
        return lambda name, i, n: (start + slope_per_point * i if name == "conc"
                                   else DECODE[name])

    def test_trend(self):
        v, slope = predict.trend([(0, 1.0), (10, 2.0), (20, 3.0), (30, 4.0)], 30)
        self.assertAlmostEqual(v, 4.0)
        self.assertAlmostEqual(slope, 0.1)
        self.assertIsNone(predict.trend([(0, 1.0)], 0))

    def test_rising_load_reaches_current_then_max(self):
        # conc rises by 20 every 15 s, to about 820 now: 1.6 replicas of 510.
        h = history(self.decode, self.ramp(400, 20), lambda i, n: 2)
        p = predict.role(self.decode, h, 2, window=600, horizon=3600)
        self.assertIsNotNone(p.exceeds_current_in)
        self.assertIsNotNone(p.exceeds_max_in)
        self.assertLess(p.exceeds_current_in, p.exceeds_max_in)
        self.assertIn("will need more than its maximum of 6 replicas in about", p.sentences[0])
        self.assertIn("for the requests in progress", p.sentences[0])
        self.assertIn("the SLO is likely to be violated", p.sentences[0])

    def test_scale_up_window_puts_the_slo_at_risk(self):
        pre = scalers()["prefill"]
        h = history(pre, lambda name, i, n: 50000 + 300 * max(0, i - n + 41), lambda i, n: 2)
        p = predict.role(pre, h, 2, window=600, horizon=1800)
        self.assertIn("will need more than its current 2 replicas", p.sentences[0])
        self.assertIn("only after 15 minutes of sustained demand", p.sentences[1])

    def test_steady_load(self):
        h = history(self.decode, flat(DECODE), lambda i, n: 2)
        p = predict.role(self.decode, h, 2, window=600, horizon=1800)
        self.assertIsNone(p.exceeds_current_in)
        self.assertEqual(p.sentences, ["Decode should not need more than its current 2 "
                                       "replicas in the next 30 minutes."])

    def test_oversized_flat_load_is_not_falling(self):
        h = history(self.decode, flat(dict(DECODE, conc=900)), lambda i, n: 6)
        p = predict.role(self.decode, h, 6, window=600, horizon=1800)
        self.assertEqual(p.sentences, ["Decode should not need more than its current 6 "
                                       "replicas in the next 30 minutes."])
        h = history(self.decode, lambda name, i, n: (3000 - 50 * i if name == "conc"
                                                     else DECODE[name]), lambda i, n: 6)
        p = predict.role(self.decode, h, 6, window=600, horizon=1800)
        self.assertIn("The load is falling.", p.sentences[0])

    def test_attainment_near_the_target_keeps_a_digit(self):
        out = predict.attainment("inter-token latency", [0.0, 15.0], [0.9496, 0.9496], 0.95,
                                 600, 1800)
        self.assertEqual(out, ["Inter-token latency attainment is 95.0 percent, below the 95 "
                               "percent target."])

    def test_pods_are_held(self):
        # The pod count falls as replicas go away; the KV term must not fall with it.
        h = history(self.decode, lambda name, i, n: (6 - 4 * i / n if name == "pods"
                                                     else DECODE[name]), lambda i, n: 2)
        p = predict.role(self.decode, h, 2, window=600, horizon=1800)
        kv = p.terms[2]
        self.assertAlmostEqual(kv[0], kv[-1])

    def test_attainment_falls_below_target(self):
        times = [i * 15.0 for i in range(41)]
        vals = [0.99 - 0.001 * i for i in range(41)]
        out = predict.attainment("inter-token latency", times, vals, 0.9, 600, 3600)
        self.assertIn("falls below the 90 percent target in about", out[0])
        out = predict.attainment("inter-token latency", times, [0.8] * 41, 0.9, 600, 3600)
        self.assertEqual(out, ["Inter-token latency attainment is 80 percent, below the 90 "
                               "percent target."])

    def test_no_math_in_predictions(self):
        h = history(self.decode, self.ramp(400, 10), lambda i, n: 2)
        for s in predict.role(self.decode, h, 2, 600, 3600).sentences:
            for sym in ("=", "/", "*", "ceil", "≥"):
                self.assertNotIn(sym, s)


class Server(unittest.TestCase):
    """The API end to end, against the fake cluster."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        fake = HERE / "fake_kubectl.py"
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        cls.old = {k: os.environ.get(k) for k in
                   ("RECOMMENDER_KUBECTL", "RECOMMENDER_CONFIG", "FAKE_PROM_VALUES")}
        os.environ.update({"RECOMMENDER_KUBECTL": str(fake),
                           "RECOMMENDER_CONFIG": os.path.join(cls.tmp.name, "config.json"),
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
        h = {"X-Recommender": "1"} if headers is None else headers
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
        self.assertEqual(self.call("/api/contexts", headers={})[0], 403)
        code, _ = self.call("/api/contexts", headers={"X-Recommender": "1",
                                                      "Origin": "https://evil.example"})
        self.assertEqual(code, 403)

    def test_lists(self):
        self.assertEqual(self.call("/api/contexts")[1], {"contexts": ["fake", "other"],
                                                         "current": "fake"})
        self.assertEqual(self.call("/api/pools?context=fake")[1]["pools"][0]["name"], "ds-lite")
        names = [t["name"] for t in self.call("/api/templates")[1]["templates"]]
        self.assertIn("uncached-concurrency", names)

    def test_timeline(self):
        code, d = self.call("/api/timeline", {
            "context": "fake", "namespace": "llm-d", "pool": "ds-lite",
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
        self.assertEqual(dec["asked"][-1], 3)
        pre = d["roles"][0]
        self.assertEqual((pre["latest"]["asked"], pre["latest"]["bound"],
                          pre["latest"]["unbounded"]), (1, "min", 1))
        self.assertEqual(pre["advice"][0]["kind"], "scale-down")
        self.assertEqual(len(dec["terms"]), 4)
        self.assertTrue(dec["prediction"]["sentences"])
        itl = d["slo"]["metrics"][1]
        self.assertEqual(itl["threshold"], 0.1)
        self.assertAlmostEqual(itl["latest"], 0.9)
        self.assertIn({"name": "slo.itl", "value": "0.1", "source": "set"}, d["values"])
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
        pods = dec["signals"][4]
        self.assertIn("predictions keep its latest value", pods["usage"][-1])
        self.assertIn("formula: \"max(conc / 510,", dec["scaling"])

    def test_advice_on_the_bounds(self):
        from recommender import timeline
        pre, dec = scalers()["prefill"], scalers()["decode"]
        params = template.bound_params(UNCACHED, "prefill")
        self.assertEqual(params, {"min": "prefill.minReplicas", "max": "prefill.maxReplicas"})
        a = timeline.advice(pre, params, [1] * 240, 15, 1, True, 3600)
        self.assertEqual([(x["kind"], x["set"]) for x in a],
                         [("scale-down", {"prefill.minReplicas": "1"})])
        self.assertIn("never asked for more than 1 replica, fewer than the minimum of 2",
                      a[0]["text"])
        self.assertIn("would free 1 GPU", a[0]["text"])
        a = timeline.advice(dec, template.bound_params(UNCACHED, "decode"),
                            [6] * 120 + [9] * 120, 15, 1, True, 3600)
        self.assertEqual([(x["kind"], x["set"]) for x in a],
                         [("raise-max", {"decode.maxReplicas": "9"})])
        self.assertIn("For 30 minutes of the last 1 hour", a[0]["text"])
        self.assertIn("would take up to 3 more GPUs", a[0]["text"])
        # Under 10 minutes of signals, or a peak at the minimum: no advice.
        self.assertEqual(timeline.advice(pre, params, [1] * 30, 15, 1, True, 450), [])
        self.assertEqual(timeline.advice(pre, params, [1] * 200 + [2] * 40, 15, 1, True, 3600),
                         [])

    def test_historical_range_has_no_prediction(self):
        import time
        end = time.time() - 600
        code, d = self.call("/api/timeline", {
            "context": "fake", "template": "uncached-concurrency", "start": end - 1800,
            "end": end})
        self.assertEqual(code, 200, d)
        self.assertFalse(d["live"])
        self.assertIsNone(d["roles"][0]["prediction"])

    def test_roles_share_the_grid_when_the_clock_ticks(self):
        # Each role's history used to read the clock itself: a 15 s boundary between the
        # two reads gave the roles different grids.
        from recommender import collect
        real, ticks = collect.time.time, iter(range(10**6))
        collect.time.time = lambda: real() + 15 * next(ticks)
        try:
            code, d = self.call("/api/timeline", {"context": "fake",
                                                  "template": "uncached-concurrency",
                                                  "start": -900})
        finally:
            collect.time.time = real
        self.assertEqual(code, 200, d)
        self.assertEqual(len(d["roles"][0]["actual"]), len(d["times"]))

    def test_display_grid_is_at_most_720_points(self):
        import time
        end = (time.time() // 120 - 10) * 120
        code, d = self.call("/api/timeline", {"context": "fake",
                                              "template": "uncached-concurrency",
                                              "start": end - 86400, "end": end})
        self.assertEqual(code, 200, d)
        self.assertLessEqual(len(d["times"]), 720)

    def test_bad_input(self):
        code, d = self.call("/api/timeline", {"context": "fake",
                                              "template": "uncached-concurrency",
                                              "start": -200000})
        self.assertEqual(code, 400)
        self.assertIn("24 hours", d["error"])
        code, d = self.call("/api/timeline", {"context": "fake",
                                              "template": "uncached-concurrency",
                                              "set": {"nope": "1"}})
        self.assertEqual(code, 400)
        code, d = self.call("/api/timeline", {"context": "fake",
                                              "template": "uncached-concurrency",
                                              "set": {"slo.ttft": "inf"}})
        self.assertEqual(code, 400, d)
        self.assertIn("finite", d["error"])
        req = urllib.request.Request(self.base + "/api/timeline", data=b"[1]", headers={
            "X-Recommender": "1", "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(e.exception.code, 400)


if __name__ == "__main__":
    unittest.main()

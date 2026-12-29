import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from scaling_advisor import capacity, eppconfig, scrape  # noqa: E402
from scaling_advisor.capacity import EngineLimits, PodReading, PoolReading, RouterLimits  # noqa: E402

VLLM = """# HELP vllm:num_requests_running Number of requests in model execution batches.
# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{engine="0",model_name="m"} 60.0
vllm:num_requests_waiting{engine="0",model_name="m"} 7.0
vllm:num_requests_waiting_by_reason{engine="0",model_name="m",reason="capacity"} 7.0
vllm:num_requests_waiting_by_reason{engine="0",model_name="m",reason="deferred"} 0.0
vllm:kv_cache_usage_perc{engine="0",model_name="m"} 0.5
vllm:num_preemptions_total{engine="0",model_name="m"} {pre}
vllm:prompt_tokens_by_source_total{engine="0",model_name="m",source="local_compute"} {comp}
vllm:prompt_tokens_by_source_total{engine="0",model_name="m",source="local_cache_hit"} 9e9
vllm:generation_tokens_total{engine="0",model_name="m"} {gen}
vllm:request_success_total{engine="0",finished_reason="stop",model_name="m"} {ok}
vllm:request_success_total{engine="0",finished_reason="length",model_name="m"} 0.0
vllm:request_queue_time_seconds_sum{engine="0",model_name="m"} {qs}
vllm:request_queue_time_seconds_count{engine="0",model_name="m"} {ok}
vllm:iteration_tokens_total_bucket{engine="0",le="1024.0",model_name="m"} {small}
vllm:iteration_tokens_total_bucket{engine="0",le="8192.0",model_name="m"} {steps}
vllm:iteration_tokens_total_bucket{engine="0",le="+Inf",model_name="m"} {steps}
"""


def text(pre=0, comp=0, gen=0, ok=0, qs=0.0, small=0, steps=0):
    return (VLLM.replace("{pre}", str(pre)).replace("{comp}", str(comp))
            .replace("{gen}", str(gen)).replace("{ok}", str(ok)).replace("{qs}", str(qs))
            .replace("{small}", str(small)).replace("{steps}", str(steps)))


def reading(**kw):
    r = PodReading(pod=kw.pop("pod", "srv-0"), t=0.0, window=30.0)
    for k, v in kw.items():
        setattr(r, k, v)
    return r


LIM = EngineLimits(pod="srv-0", max_num_seqs=64, max_batched_tokens=8192)
NO_ROUTER = RouterLimits(flow_control=False)


class Scrape(unittest.TestCase):
    def test_parse(self):
        s = scrape.parse(text(pre=3) + 'x{a="b\\"c"} +Inf\nbad line\n')
        self.assertEqual(scrape.select(s, "vllm:num_requests_running")[0][1], 60.0)
        self.assertEqual(scrape.select(s, "vllm:request_success_total",
                                       {"finished_reason": "stop"})[0][0]["model_name"], "m")
        self.assertEqual(scrape.select(s, "x")[0][0]["a"], 'b"c')
        self.assertEqual(len(scrape.select(s, "vllm:request_success_total")), 2)


class Limits(unittest.TestCase):
    def test_engine_limits_from_a_shell_script(self):
        script = ("set -u\nexec vllm serve /models \\\n  --tensor-parallel-size 8 \\\n"
                  "  --max-num-seqs 64 --max-num-batched-tokens 8192 \\\n"
                  "  --max-model-len=1048576 --port 8000\n")
        pod = {"metadata": {"name": "srv-0"}, "spec": {"containers": [
            {"name": "sidecar"},
            {"name": "main", "command": ["/bin/sh", "-c"], "args": [script]}]}}
        e = capacity.engine_limits(pod)
        self.assertEqual((e.max_num_seqs, e.max_batched_tokens, e.max_model_len, e.port),
                         (64, 8192, 1048576, "8000"))

    def test_a_variable_cannot_be_read(self):
        pod = {"metadata": {"name": "p"}, "spec": {"containers": [
            {"name": "vllm", "args": ["--max-num-seqs", "$SEQS"]}]}}
        e = capacity.engine_limits(pod)
        self.assertIsNone(e.max_num_seqs)
        self.assertIn("cannot be read", e.notes[0])

    def test_an_unset_max_num_seqs_takes_vllms_default_for_the_gpu(self):
        def pod(gpus="1", args=("vllm", "serve", "/m")):
            return {"metadata": {"name": "p"}, "spec": {"nodeName": "n", "containers": [
                {"name": "vllm", "command": list(args),
                 "resources": {"limits": {"nvidia.com/gpu": gpus}}}]}}
        h100 = {"nvidia.com/gpu.product": "NVIDIA-H100-80GB-HBM3", "nvidia.com/gpu.memory": "81559"}
        a100 = {"nvidia.com/gpu.product": "NVIDIA-A100-SXM4-80GB", "nvidia.com/gpu.memory": "81920"}
        l40s = {"nvidia.com/gpu.product": "NVIDIA-L40S", "nvidia.com/gpu.memory": "46068"}
        e = capacity.engine_limits(pod(), lambda: h100)
        self.assertEqual(e.max_num_seqs, 1024)
        self.assertIn("NVIDIA-H100-80GB-HBM3 (80 GiB)", e.max_num_seqs_default)
        self.assertEqual(capacity.engine_limits(pod(), lambda: a100).max_num_seqs, 256)
        self.assertEqual(capacity.engine_limits(pod(), lambda: l40s).max_num_seqs, 256)
        self.assertEqual(capacity.engine_limits(
            pod(args=("vllm", "serve", "/m", "--performance-mode", "throughput")), lambda: h100
        ).max_num_seqs, 2048)
        e = capacity.engine_limits(pod())
        self.assertIsNone(e.max_num_seqs)
        self.assertIn("vLLM's default cannot be told: the GPU's memory is unknown", e.notes[0])

    def test_an_unset_max_num_seqs_on_cpu(self):
        pod = {"metadata": {"name": "p"}, "spec": {"containers": [
            {"name": "vllm", "image": "quay.io/example/vllm-cpu:v0.31.0",
             "command": ["vllm", "serve", "/m", "-tp", "2"]}]}}
        e = capacity.engine_limits(pod)
        self.assertEqual((e.max_num_seqs, e.max_num_seqs_default), (256, "CPU, 2 ranks"))

    def test_a_simulator_has_no_vllm_default(self):
        pod = {"metadata": {"name": "p"}, "spec": {"containers": [
            {"name": "vllm", "image": "ghcr.io/llm-d/llm-d-inference-sim:v0.5.0",
             "args": ["--model", "m"]}]}}
        self.assertIsNone(capacity.engine_limits(pod).max_num_seqs)

    def cfg(self, text):
        c = eppconfig.EPPConfig(source="test")
        eppconfig.parse(text, c)
        return c

    def test_a_detector_inside_a_composite_gates_the_pool_but_filters_no_pod(self):
        r = capacity.router_limits(self.cfg("""featureGates:
- flowControl
plugins:
- type: concurrency-detector
  name: guard
  parameters:
    concurrencyMode: hybrid
    maxConcurrency: 48
    maxTokenConcurrency: 1000
- type: max-saturation-detector
  name: sat
  parameters:
    detectors: [guard]
- type: token-load-scorer
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: token-load-scorer
flowControl:
  saturationDetector:
    pluginRef: sat
"""))
        self.assertEqual(r.filters, [])
        self.assertEqual([(g["name"], g["requests"], g["tokens"], g["mode"]) for g in r.gate],
                         [("guard", 48, 1000, "hybrid")])

    def test_the_saturation_detector_filters_every_profile(self):
        r = capacity.router_limits(self.cfg("""featureGates:
- flowControl
plugins:
- type: concurrency-detector
  name: guard
  parameters:
    maxConcurrency: 20
    headroom: 0.5
schedulingProfiles:
- name: default
flowControl:
  saturationDetector:
    pluginRef: guard
"""))
        self.assertEqual([(f["name"], f["requests"], f["headroom"], f["injected"])
                          for f in r.filters], [("guard", 20, 0.5, True)])

    def test_without_flow_control_the_default_utilization_detector_filters(self):
        r = capacity.router_limits(self.cfg("plugins:\n- type: queue-scorer\n"
                                            "schedulingProfiles:\n- name: default\n"))
        self.assertFalse(r.flow_control)
        self.assertEqual([(f["kind"], f["queue"], f["kv"]) for f in r.filters],
                         [("utilization-detector", 5, 0.8)])
        self.assertEqual(r.gate, [])

    def test_max_num_seqs_from_the_engine(self):
        r = capacity.router_limits(self.cfg("""plugins:
- type: engine-capacity-extractor
- type: concurrency-detector
  name: guard
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: guard
"""))
        self.assertEqual((r.filters[0]["requests"], r.filters[0]["requestsFrom"]),
                         (None, "engine"))


class Readings(unittest.TestCase):
    def test_rates_from_two_scrapes(self):
        a = scrape.parse(text(comp=1000, gen=100, ok=10, qs=1.0, small=50, steps=100))
        b = scrape.parse(text(comp=4000, gen=400, ok=40, qs=16.0, small=60, steps=200))
        r = capacity.from_scrapes("srv-0", 0.0, a, 10.0, b)
        self.assertEqual((r.running, r.waiting, r.waiting_capacity, r.kv), (60, 7, 7, 0.5))
        self.assertEqual((r.computed, r.output, r.done), (300, 30, 3))
        self.assertAlmostEqual(r.queue_time, 0.5)
        self.assertEqual(capacity.full_steps(r.steps, 8192), 0.9)

    def test_a_counter_reset_gives_no_rate(self):
        a = scrape.parse(text(gen=500))
        b = scrape.parse(text(gen=10))
        self.assertIsNone(capacity.from_scrapes("p", 0.0, a, 10.0, b).output)

    def test_epp_view_sums_replicas_and_strips_the_rank(self):
        e1 = scrape.parse('llm_d_epp_inflight_requests{endpoint_name="srv-0-rank-0",fairness_id="a"} 2\n'
                          'llm_d_epp_inflight_requests{endpoint_name="srv-0-rank-0",fairness_id="b"} 1\n'
                          'llm_d_epp_flow_control_queue_size{fairness_id="a"} 3\n'
                          'llm_d_epp_flow_control_pool_saturation{stage="effective"} 1.2\n')
        e2 = scrape.parse('llm_d_epp_inflight_requests{endpoint_name="srv-0-rank-0"} 4\n'
                          'llm_d_epp_flow_control_queue_size{fairness_id="a"} 2\n'
                          'llm_d_epp_flow_control_pool_saturation{stage="effective"} 0.9\n')
        inflight, pool = capacity.epp_view([e1, e2])
        self.assertEqual(inflight, {"srv-0": 7})
        self.assertEqual((pool.queue, pool.saturation), (5, 1.2))


class Judge(unittest.TestCase):
    def test_full_slots_with_waiting_is_saturated(self):
        v = capacity.judge(LIM, NO_ROUTER, reading(running=64, waiting=5, waiting_capacity=5,
                                                   kv=0.4))
        self.assertEqual((v.status, v.binding), ("saturated", "slots"))
        self.assertIn("its batch slots are full and work waits (64 running of 64", v.why)

    def test_full_slots_without_waiting_is_at_limit(self):
        v = capacity.judge(LIM, NO_ROUTER, reading(running=63, waiting=0, kv=0.4))
        self.assertEqual((v.status, v.binding), ("at-limit", "slots"))

    def test_deferred_waiting_is_not_pressure(self):
        v = capacity.judge(LIM, NO_ROUTER, reading(running=64, waiting=3, waiting_capacity=0,
                                                   waiting_deferred=3, kv=0.4))
        self.assertEqual(v.status, "at-limit")

    def test_preemption_saturates_the_kv_cache(self):
        v = capacity.judge(LIM, NO_ROUTER, reading(running=20, waiting=0, kv=0.97,
                                                   preemptions=0.2))
        self.assertEqual((v.status, v.binding), ("saturated", "kv"))

    def test_waiting_with_free_slots_and_a_full_kv_cache(self):
        v = capacity.judge(LIM, NO_ROUTER, reading(running=20, waiting=4, kv=0.99))
        self.assertEqual((v.status, v.binding), ("saturated", "kv"))

    def test_waiting_with_free_slots_and_kv_cache_blames_the_token_budget(self):
        steps = [(1024.0, 10.0), (8192.0, 100.0), (float("inf"), 100.0)]
        v = capacity.judge(LIM, NO_ROUTER, reading(running=10, waiting=4, kv=0.3, steps=steps))
        self.assertEqual((v.status, v.binding), ("saturated", "budget"))

    def test_unknown_slots_do_not_blame_waiting_on_the_token_budget(self):
        lim = EngineLimits(pod="srv-0", max_batched_tokens=8192)
        steps = [(1024.0, 10.0), (8192.0, 100.0), (float("inf"), 100.0)]
        v = capacity.judge(lim, NO_ROUTER, reading(running=256, waiting=4, kv=0.3, steps=steps))
        self.assertEqual((v.status, v.binding), ("at-limit", "budget"))
        self.assertIn("batch-slot limit is unknown (--max-num-seqs not on the command line, "
                      "and vLLM's default unknown for its hardware)", v.why)
        self.assertNotIn("nothing waits", v.why)

    def test_unknown_slots_do_not_blame_waiting_on_a_full_kv_cache(self):
        v = capacity.judge(EngineLimits(pod="srv-0"), NO_ROUTER,
                           reading(running=256, waiting=4, kv=0.99))
        self.assertEqual((v.status, v.binding), ("at-limit", "kv"))

    def test_vllms_default_slots_are_judged_like_set_ones(self):
        lim = EngineLimits(pod="srv-0", max_num_seqs=1024, max_num_seqs_default="H100 (80 GiB)")
        v = capacity.judge(lim, NO_ROUTER, reading(running=1024, waiting=4, kv=0.3))
        self.assertEqual((v.status, v.binding), ("saturated", "slots"))
        self.assertIn("1,024 running of 1024 (--max-num-seqs, vLLM's default)", v.why)

    def test_unknown_slots_still_saturate_on_preemption(self):
        v = capacity.judge(EngineLimits(pod="srv-0"), NO_ROUTER,
                           reading(running=256, waiting=4, kv=0.97, preemptions=0.2))
        self.assertEqual((v.status, v.binding), ("saturated", "kv"))

    def test_the_router_limit_is_at_limit_never_saturated(self):
        router = RouterLimits(flow_control=True, filters=[
            {"name": "guard", "kind": "concurrency-detector", "mode": "requests",
             "requests": 20, "headroom": 0.0, "tokens": 0, "overrides": False,
             "injected": True, "requestsFrom": "config"}])
        v = capacity.judge(LIM, router, reading(running=20, waiting=0, kv=0.3, epp_inflight=20))
        self.assertEqual((v.status, v.binding), ("at-limit", "router"))
        self.assertIn("the router stops sending it requests", v.why)

    def test_near_and_headroom(self):
        self.assertEqual(capacity.judge(LIM, NO_ROUTER, reading(running=55, waiting=0,
                                                                kv=0.3)).status, "near")
        self.assertEqual(capacity.judge(LIM, NO_ROUTER, reading(running=5, waiting=0,
                                                                kv=0.1)).status, "headroom")

    def test_data_parallel_engines_multiply_the_slots(self):
        v = capacity.judge(LIM, NO_ROUTER, reading(running=64, waiting=0, kv=0.3, engines=2))
        self.assertEqual(v.status, "headroom")


class Pool(unittest.TestCase):
    def verdicts(self, *rs):
        return [capacity.judge(LIM, NO_ROUTER, r) for r in rs]

    def test_uneven(self):
        vs = self.verdicts(reading(pod="a", running=64, waiting=3, kv=0.4),
                           reading(pod="b", running=2, waiting=0, kv=0.1))
        pv = capacity.pool_verdict(vs, PoolReading(t=0), NO_ROUTER)
        self.assertEqual(pv.status, "uneven")

    def test_flow_control_holding_requests_saturates_the_pool(self):
        vs = self.verdicts(reading(pod="a", running=10, waiting=0, kv=0.4))
        pv = capacity.pool_verdict(vs, PoolReading(t=0, queue=12, saturation=1.0), NO_ROUTER)
        self.assertEqual(pv.status, "saturated")
        self.assertIn("holds 12 requests", pv.why)

    def test_every_pod_saturated(self):
        vs = self.verdicts(reading(pod="a", running=64, waiting=3, kv=0.4),
                           reading(pod="b", running=64, waiting=1, kv=0.4))
        self.assertEqual(capacity.pool_verdict(vs, PoolReading(t=0), NO_ROUTER).status,
                         "saturated")

    def test_summary_reports_capacity_only_while_saturated(self):
        def rd(running, waiting, output):
            r = reading(pod="a", running=running, waiting=waiting, kv=0.4, output=output)
            pv = capacity.pool_verdict(self.verdicts(r), PoolReading(t=0), NO_ROUTER)
            return capacity.Reading(t=0, pods=[r], pool=PoolReading(t=0)), pv
        s = capacity.summarize([rd(10, 0, 500.0), rd(64, 4, 2000.0), rd(64, 6, 2200.0)])
        p = s["pods"][0]
        self.assertEqual(p["capacity"]["output"], 2100.0)
        self.assertEqual(p["binding"], {"slots": 2})
        s = capacity.summarize([rd(10, 0, 500.0), rd(20, 0, 900.0)])
        self.assertEqual((s["pods"][0]["capacity"], s["pods"][0]["atLeast"]["output"]),
                         ({}, 900.0))


class FromPrometheus(unittest.TestCase):
    def test_one_reading_per_time(self):
        class P:
            def query_range(self, expr, start, end, step):
                def row(m, v):
                    return {"metric": m, "values": [[start, str(v)], [end, str(v)]]}
                if expr.startswith("sum by (pod) (vllm:num_requests_running"):
                    return [row({"pod": "a"}, 64), row({"pod": "b"}, 3)]
                if expr.startswith("sum by (pod) (vllm:num_requests_waiting{"):
                    return [row({"pod": "a"}, 2), row({"pod": "b"}, 0)]
                if "kv_cache_usage" in expr:
                    return [row({"pod": "a"}, 0.5), row({"pod": "b"}, 0.1)]
                if "inflight_requests" in expr:
                    return [row({"endpoint_name": "a-rank-0"}, 64)]
                if "flow_control_queue_size" in expr:
                    return [row({}, 0)]
                return []
        reads = capacity.from_prometheus(P(), 'pod=~"x"', 'job="epp"', [100.0, 130.0], 30,
                                         30, [])
        self.assertEqual(len(reads), 2)
        self.assertEqual([(r.pod, r.running, r.epp_inflight) for r in reads[0].pods],
                         [("a", 64, 64), ("b", 3, None)])
        lims = capacity.Plan(model=None, role="decode", engines=[
            EngineLimits(pod="a", max_num_seqs=64), EngineLimits(pod="b", max_num_seqs=64)],
            epp_pods=[], router=NO_ROUTER)
        self.assertEqual(capacity.evaluate(lims, reads[0]).status, "uneven")


class CLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake = HERE / "fake_kubectl.py"
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.env = {"SCALING_ADVISOR_KUBECTL": str(fake), "NO_COLOR": "1",
                    "SCALING_ADVISOR_CONFIG": os.path.join(self.tmp.name, "config.json")}

    def tearDown(self):
        self.tmp.cleanup()

    def test_capacity_from_the_pods(self):
        import contextlib
        import io
        from scaling_advisor import cli
        old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["capacity", "--source", "pods", "-w", "0.2", "--count", "2"])
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        o = out.getvalue()
        self.assertIn("vLLM: --max-num-seqs 64 requests per engine; --max-num-batched-tokens "
                      "8,192 tokens per step", o)
        self.assertIn("router filter utilization-detector (added to every profile)", o)
        self.assertIn("ds-lite-decode-5f6d7c8b9-x7k2p", o)
        self.assertIn("saturated", o)
        self.assertIn("over 2 readings", o)

    def test_capacity_from_prometheus_over_a_range(self):
        import contextlib
        import io
        from scaling_advisor import cli
        old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                cli.main(["prom", "select", "1"])
                out.truncate(0)
                code = cli.main(["capacity", "--range", "2m"])
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        o = out.getvalue()
        self.assertIn("pool saturated: every model server is saturated", o)
        self.assertIn("its batch slots are full and work waits", o)
        self.assertIn("hard capacity while saturated (median): 2,000 output tokens/s "
                      "(bound by its batch slots)", o)


if __name__ == "__main__":
    unittest.main()

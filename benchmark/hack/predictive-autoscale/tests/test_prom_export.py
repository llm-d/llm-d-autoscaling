"""Unit tests for prom_export.py."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prom_export  # noqa: E402


class PromExportTest(unittest.TestCase):

    def test_proxy_base_path_defaults_to_upstream_monitoring(self):
        self.assertEqual(
            prom_export.proxy_base_path(),
            "/api/v1/namespaces/monitoring/services/"
            "http:prometheus-operated:9090/proxy/api/v1/",
        )

    def test_export_episode_prometheus_with_mock_raw_get(self):
        def fake_raw_get(path: str):
            if "label/__name__/values" in path:
                return {
                    "status": "success",
                    "data": [
                        "llm_d_epp_autoscaling_required_replicas",
                        "llm_d_epp_autoscaling_required_replicas_created",
                        "epp:saturation:smoothed",
                        "keda_scaler_metrics_value",
                    ],
                }
            return {
                "status": "success",
                "data": {
                    "resultType": "matrix",
                    "result": [{"metric": {"__name__": "m"}, "values": [[1000, "2"]]}],
                },
            }

        out = prom_export.export_episode_prometheus(
            "bench-ns", 1000.0, 1300.0, fake_raw_get, parallelism=2
        )
        self.assertEqual(out["autoscale"]["status"], "success")
        self.assertEqual(
            out["autoscale"]["queries"],
            ['llm_d_epp_autoscaling_required_replicas{namespace="bench-ns"}'],
        )
        self.assertEqual(
            out["recording"]["queries"],
            ['epp:saturation:smoothed{target_namespace="bench-ns"}'],
        )
        self.assertEqual(len(out["keda"]["data"]["result"]), 1)


if __name__ == "__main__":
    unittest.main()

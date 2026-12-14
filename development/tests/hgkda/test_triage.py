"""NVIDIA ComputeTriage routing uses only supplied facts and never invents metrics."""
import unittest

from hgkda.triage import analyze

BASE = {
    "backend": "nvidia",
    "duration": {"ncu": 1.0, "nsys": 1.05, "unit": "ms"},
    "flags": {"metrics_plausible": True, "release_build": True, "lineinfo": True},
    "metrics": {
        "launch__waves_per_multiprocessor": 2.0,
        "launch__block_size": 256,
        "sm__warps_active.avg.pct_of_peak_sustained_active": 70,
        "sm__throughput.avg.pct_of_peak_sustained_elapsed": 35,
        "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed": 30,
        "smsp__issue_active.avg.pct_of_peak_sustained_active": 40,
    },
}


def facts(**metrics):
    payload = {key: (dict(value) if isinstance(value, dict) else value)
               for key, value in BASE.items()}
    payload["metrics"] = dict(BASE["metrics"], **metrics)
    return payload


class TriageTests(unittest.TestCase):
    def test_untrustworthy_duration_recollects(self):
        payload = facts()
        payload["duration"] = {"ncu": 4.0, "nsys": 1.0, "unit": "ms"}
        result = analyze(payload)
        self.assertEqual(result["status"], "recollect")
        self.assertEqual(result["decision"], "decision-0")

    def test_debug_build_recollects(self):
        payload = facts()
        payload["flags"] = dict(payload["flags"], release_build=False)
        result = analyze(payload)
        self.assertEqual(result["decision"], "decision-0")

    def test_undersized_grid_routes_to_decision_one(self):
        result = analyze(facts(launch__waves_per_multiprocessor=0.5))
        self.assertEqual(result["decision"], "decision-1")
        self.assertEqual(result["status"], "route")

    def test_missing_top_level_metric_is_needs_evidence(self):
        payload = facts()
        del payload["metrics"]["gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed"]
        result = analyze(payload)
        self.assertEqual(result["status"], "needs_evidence")
        self.assertIn("gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed",
                      result["missing"])

    def test_both_low_routes_to_latency(self):
        result = analyze(facts(**{
            "sm__throughput.avg.pct_of_peak_sustained_elapsed": 35,
            "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed": 30,
        }))
        self.assertEqual(result["decision"], "decision-3")
        self.assertEqual(result["classification"], "latency")

    def test_compute_dominant_routes_to_decision_four(self):
        result = analyze(facts(**{
            "sm__throughput.avg.pct_of_peak_sustained_elapsed": 85,
            "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed": 40,
        }))
        self.assertEqual(result["decision"], "decision-4")
        self.assertEqual(result["classification"], "compute")

    def test_memory_dominant_routes_to_decision_five(self):
        result = analyze(facts(**{
            "sm__throughput.avg.pct_of_peak_sustained_elapsed": 40,
            "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed": 85,
        }))
        self.assertEqual(result["decision"], "decision-5")
        self.assertEqual(result["classification"], "memory")

    def test_both_high_routes_to_limits(self):
        result = analyze(facts(**{
            "sm__throughput.avg.pct_of_peak_sustained_elapsed": 85,
            "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed": 85,
        }))
        self.assertEqual(result["decision"], "decision-7")
        self.assertEqual(result["status"], "stop")

    def test_issue_starvation_routes_to_latency(self):
        result = analyze(facts(**{
            "sm__throughput.avg.pct_of_peak_sustained_elapsed": 65,
            "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed": 65,
            "smsp__issue_active.avg.pct_of_peak_sustained_active": 10,
        }))
        self.assertEqual(result["decision"], "decision-3")

    def test_non_nvidia_backend_is_unsupported(self):
        payload = facts()
        payload["backend"] = "dcu"
        result = analyze(payload)
        self.assertEqual(result["status"], "unsupported")

    def test_result_binds_map_sha(self):
        result = analyze(facts())
        self.assertEqual(len(result["map_sha256"]), 64)
        self.assertIn("nsight-compute", result["source"])


if __name__ == "__main__":
    unittest.main()

"""Native harness backend selection and device variables for NVIDIA and Hygon DCU."""
import os
import unittest
from pathlib import Path

from hgkda.runtime import native_harness


class NativeHarnessTests(unittest.TestCase):
    def test_backend_defaults_to_nvidia(self):
        self.assertEqual(native_harness.backend({}), "nvidia")
        self.assertEqual(native_harness.backend({"backend": "dcu"}), "dcu")
        self.assertEqual(native_harness.backend({"backend": "ascend"}), "nvidia")

    def test_remote_transport_defaults_driver_and_flags(self):
        config = {
            "backend": "nvidia",
            "native": {
                "harness": "/tmp/harness.py",
                "harness_sha256": "0" * 64,
                "operator_directory": "/tmp/operator",
                "request": "/tmp/request.json",
                "reference": "/tmp/reference",
                "transport": {
                    "ssh_host": "gpu-host",
                    "container": "cuda-env",
                    "remote_root": "/srv/hgkda",
                    "device_python": "/opt/venv/bin/python",
                    "ssh_port": 2222,
                    "strict_host_key": True,
                    "connect_timeout": 7,
                    "remote_environment": {"TRITON_CACHE_DIR": "/tmp/triton"},
                },
            },
        }
        block = native_harness.remote_transport(config)
        self.assertTrue(str(block["driver"]).endswith("remote_driver.py"))
        self.assertEqual(block["container_runtime"], "docker")
        arguments = native_harness.transport_arguments(block)
        self.assertEqual(arguments[0:2], ["--container-runtime", "docker"])
        self.assertIn("2222", arguments)
        self.assertIn("--strict-host-key", arguments)
        self.assertIn("TRITON_CACHE_DIR=/tmp/triton", arguments)

    def test_device_identity_prefers_model_labels(self):
        self.assertEqual(native_harness.device_identity({"device_label": "RTX 5090"}, "cuda:0"),
                         "RTX 5090")
        self.assertEqual(native_harness.device_identity({}, {"name": "A100", "compute_cap": "8.0"}),
                         {"name": "A100", "compute_cap": "8.0"})
        self.assertEqual(native_harness.device_identity({}, "fake-harness-device"),
                         "fake-harness-device")
        self.assertEqual(native_harness.device_identity({}, "cuda:0"), "cuda:0")

    def test_dcu_uses_rocm_visible_devices(self):
        saved = {key: os.environ.get(key) for key in
                 ("CUDA_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES")}
        try:
            for key in saved:
                os.environ.pop(key, None)
            env = native_harness.harness_env({"backend": "dcu", "device": "3"}, Path("/tmp/run"))
            self.assertEqual(env["ROCR_VISIBLE_DEVICES"], "3")
            self.assertEqual(env["HIP_VISIBLE_DEVICES"], "3")
            self.assertNotIn("CUDA_VISIBLE_DEVICES", env)
            env = native_harness.harness_env({"backend": "nvidia", "device": "1"}, Path("/tmp/run"))
            self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "1")
            self.assertNotIn("ROCR_VISIBLE_DEVICES", env)
            self.assertNotIn("HIP_VISIBLE_DEVICES", env)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()

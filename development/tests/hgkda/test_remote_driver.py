"""Remote transport driver pushes, runs, and pulls over an SSH/container boundary.

The fake `ssh` and `docker` executables keep the test offline: `ssh` executes the
remote command string locally and `docker exec` strips its own arguments. The
harness and container still follow the production CLI contract.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DRIVER = ROOT / "hgkda/src/hgkda/runtime/remote_driver.py"

SSH = """#!/bin/sh
for last; do :; done
exec /bin/sh -c "$last"
"""

DOCKER = """#!/bin/sh
while [ "$#" -gt 0 ] && [ "$1" != "bash" ]; do shift; done
[ "$#" -gt 0 ] || exit 2
exec "$@"
"""

HARNESS = """import argparse, hashlib, json
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("verb")
parser.add_argument("--operator-dir")
parser.add_argument("--source")
parser.add_argument("--request")
parser.add_argument("--output")
args = parser.parse_args()
if args.verb == "verify":
    data = Path(args.source).read_bytes()
    Path(args.output).write_text(json.dumps({
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "passed": 1, "total": 1, "device": "fake",
    }))
else:
    request = json.loads(Path(args.request).read_text())
    data = request["implementation"]["sources"][0]["content"].encode("utf8")
    output = Path(args.output)
    output.mkdir()
    (output / "result.json").write_text(json.dumps({
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "status": "PASSED", "num_passed": 1, "num_workloads": 1,
        "geo_mean": 1.0, "per_workload": [],
    }))
"""


def write_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf8")
    path.chmod(0o755)


class RemoteDriverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        write_executable(self.bin / "ssh", SSH)
        write_executable(self.bin / "docker", DOCKER)
        self.operator = self.root / "operator"
        self.operator.mkdir()
        (self.operator / "kernel.py").write_text("def run(A):\n    return A\n", encoding="utf8")
        self.harness = self.root / "harness.py"
        self.harness.write_text(HARNESS, encoding="utf8")
        self.source = self.root / "source.py"
        self.source.write_text("def run(A):\n    return A + 1\n", encoding="utf8")
        self.request = self.root / "request.json"
        self.request.write_text(json.dumps({"implementation": {"sources": [
            {"content": self.source.read_text(encoding="utf8")}]}}), encoding="utf8")
        self.remote = self.root / "remote"
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ.get("PATH", ""))

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, *arguments):
        return subprocess.run([sys.executable, "-X", "utf8", str(DRIVER), *map(str, arguments)],
                              capture_output=True, text=True, encoding="utf8", env=self.env)

    def common(self, verb, work):
        return [verb, "--ssh-host", "fake", "--container", "box",
                "--remote-root", str(self.remote), "--device-python", sys.executable,
                "--work", str(work), "--operator-dir", str(self.operator),
                "--harness", str(self.harness), "--timeout", "30"]

    def test_verify_pulls_bound_json_and_reports_transport(self):
        work = self.remote / "runs/run/attempts/sha"
        output = self.root / "verify.json"
        result = self.invoke(*self.common("verify", work),
                            "--source", str(self.source), "--output", "verify.json",
                            "--local-output", str(output))
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(output.read_bytes())
        self.assertEqual(value["source_sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertTrue((work / "operator/kernel.py").is_file())
        report = json.loads(Path(str(output) + ".transport.json").read_bytes())
        self.assertEqual(report["schema"], "hgkda.remote-transport/v1")
        self.assertEqual(report["work"], str(work))
        self.assertEqual(report["hashes"]["source.py"], value["source_sha256"])
        self.assertEqual(len(report["hashes"]["operator"]), 64)

    def test_evaluate_pulls_result_tree(self):
        work = self.remote / "runs/run/formal-sha"
        output = self.root / "evaluation"
        result = self.invoke(*self.common("evaluate", work),
                            "--request", str(self.request), "--output", "evaluation",
                            "--local-output", str(output))
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads((output / "result.json").read_bytes())
        self.assertEqual(value["source_sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertTrue((work / "request.json").is_file())

    def test_setup_creates_remote_root(self):
        result = self.invoke("setup", "--ssh-host", "fake", "--container", "box",
                            "--remote-root", str(self.remote), "--device-python", sys.executable)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.remote / "runs").is_dir())
        self.assertEqual(json.loads(result.stdout)["status"], "completed")

    def test_work_outside_remote_root_is_rejected(self):
        result = self.invoke(*self.common("verify", self.root / "outside"),
                            "--source", str(self.source), "--output", "verify.json",
                            "--local-output", str(self.root / "verify.json"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("inside remote_root", result.stderr)

    def test_existing_local_output_is_not_overwritten(self):
        output = self.root / "verify.json"
        output.write_text("keep", encoding="utf8")
        result = self.invoke(*self.common("verify", self.remote / "runs/run/attempts/sha"),
                            "--source", str(self.source), "--output", "verify.json",
                            "--local-output", str(output))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(output.read_text(encoding="utf8"), "keep")


if __name__ == "__main__":
    unittest.main()

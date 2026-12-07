"""插件离线测试：不连接设备、KGS 或模型，只验证解析、协议与前端 API。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SERVER = PLUGIN / "server"
sys.path.insert(0, str(SERVER))

import kda_core as core  # noqa: E402
import kda_dashboard as dashboard  # noqa: E402
import kda_mcp as mcp  # noqa: E402


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def fixture(root: Path) -> dict:
    distribution = root / "distribution"
    (distribution / "hgkda/src/hgkda").mkdir(parents=True)
    (distribution / "hgkda/src/hgkda/__init__.py").write_text('__version__ = "0.1.0"\n', encoding="utf8")
    (distribution / "hgkda/pyproject.toml").write_text("[project]\nname='hgkda'\n", encoding="utf8")
    operator_source = distribution / "operators/demo/versions/retained/kernel.py"
    operator_source.parent.mkdir(parents=True)
    operator_source.write_text("def run(A):\n    return A\n", encoding="utf8")
    source_sha = digest(operator_source.read_text(encoding="utf8"))
    write(distribution / "operators/index.json", {
        "schema": "hgkda.deliveries/v1",
        "rows": [{
            "operator": "demo",
            "scope": "main_30",
            "group": "1015",
            "order": 1,
            "status": "accepted",
            "accepted": True,
            "cann_score": 0.5,
            "manifest": "demo/manifest.json",
            "source": "operators/demo/versions/retained/kernel.py",
        }],
    })
    write(distribution / "operators/demo/manifest.json", {
        "operator": "demo",
        "reference_kind": "cann",
        "formal_cases": 3,
        "selected": {
            "accepted": True,
            "path": "operators/demo/versions/retained/kernel.py",
            "sha256": source_sha,
        },
        "checks": {"supplementary": {}, "cann_supplementary": {}},
    })
    (distribution / "operators/demo/README.md").write_text("# demo\n\n测试算子。\n", encoding="utf8")

    run = root / "runs/demo-run"
    run.mkdir(parents=True)
    starter = "def run(A):\n    return A\n"
    candidate = "def run(A):\n    return A + 1\n"
    starter_sha = digest(starter)
    candidate_sha = digest(candidate)
    write(run / "config.json", {
        "operator": "demo",
        "run_directory": str(run),
        "formal_cases": 3,
        "optimization_policy": "performance_first",
        "phase": "development",
        "job": {"operator": "demo"},
        "harness_plugin": {"version": "0.1.0", "distribution": str(distribution)},
    })
    write(run / "controller-state.json", {"status": "awaiting_source_review"})
    (run / "workspace").mkdir()
    (run / "workspace/starter.py").write_text(starter, encoding="utf8")
    (run / "workspace/candidate.py").write_text(candidate, encoding="utf8")
    write(run / "workspace/context-brief.json", {"source_sha256": candidate_sha})
    write(run / "workspace/latest-preflight.json", {
        "status": "passed",
        "source_sha256": candidate_sha,
        "supplementary": {"passed": 3, "total": 3},
    })
    write(run / "workspace/performance-feedback.json", {
        "decision": "target_met",
        "accepted": True,
        "geo_mean": 0.9,
        "source_sha256": candidate_sha,
        "operator": "demo",
        "selected_cases": [{"case": "demo-timing-1", "speedup": 0.9, "dtype": "float16", "shape": [4]}],
    })
    for name, text in (("starter", starter), ("candidate", candidate)):
        (run / "trace/sources").mkdir(parents=True, exist_ok=True)
        (run / f"trace/sources/{digest(text)}.py").write_text(text, encoding="utf8")
    write(run / "trace/events/e1.json", {
        "schema": "hgkda.trace-event/v1", "id": "e1", "recorded_at": "2026-11-20T00:00:00+00:00",
        "kind": "action_finished", "operator": "demo", "round_id": "attempt-001",
        "action": "generate", "status": "returned", "input_source": {"sha256": starter_sha},
        "output_source": {"sha256": candidate_sha}, "source_changed": True,
    })
    write(run / "trace/events/e2.json", {
        "schema": "hgkda.trace-event/v1", "id": "e2", "recorded_at": "2026-11-20T00:01:00+00:00",
        "kind": "action_finished", "operator": "demo", "round_id": None,
        "action": "preflight", "status": "returned", "input_source": {"sha256": candidate_sha},
        "output_source": {"sha256": candidate_sha}, "source_changed": False,
    })
    write(run / "trace/rounds/attempt-001/round.json", {
        "schema": "hgkda.trace-event/v1", "id": "r1", "recorded_at": "2026-11-20T00:00:00+00:00",
        "kind": "action_finished", "operator": "demo", "round_id": "attempt-001",
        "action": "generate", "status": "returned",
        "input_source": {"sha256": starter_sha}, "output_source": {"sha256": candidate_sha},
        "source_changed": True, "decisions": [], "attribution_status": "recorded_claim",
    })
    write(run / "trace/decisions/d1.json", {
        "schema": "hgkda.trace-decision/v1", "id": "d1", "round_id": "attempt-001",
        "recorded_at": "2026-11-19T23:59:00+00:00",
        "input_source": {"sha256": starter_sha},
        "hypothesis": "减少标量除模", "change": "二维仿射分块", "expected": "标量指令下降",
        "validation": "重新采集模拟器并完整评测",
        "evidence": [{
            "category": "simulator", "role": "trigger", "finding": "标量除模热点",
            "original": {"path": "workspace/simulator.json", "sha256": "a" * 64},
        }],
    })
    write(run / "source-reviews" / (candidate_sha + ".json"), {
        "operator": "demo", "source_sha256": candidate_sha,
        "status": "reviewed_strict_triton", "all_branches_reviewed": True,
        "dependencies_reviewed": True, "reviewer": "test",
    })
    write(run / "attempts" / candidate_sha / "preflight.json", {
        "status": "passed", "source_sha256": candidate_sha,
        "supplementary": {"passed": 3, "total": 3},
    })
    formal = run / ("formal-" + candidate_sha[:12])
    formal.mkdir()
    (formal / "candidate.py").write_text(candidate, encoding="utf8")
    write(formal / "performance-feedback.json", {
        "schema_version": "hgkda.result/v1", "status": "completed",
        "result": {
            "decision": "target_met", "accepted": True, "geo_mean": 0.9, "threshold": 0.8,
            "selected_cases": [{"case": "demo-timing-1", "speedup": 0.9, "dtype": "float16", "shape": [4]}],
            "ranked_cases": [{"case": "demo-timing-1", "speedup": 0.9}],
        },
    })
    write(formal / "audit-final.json", {
        "evidence_verified": True,
        "rows": [{
            "operator": "demo", "source_sha256": candidate_sha, "full_passed": True,
            "formal_cases": 3, "geo_mean": 0.9, "accepted": True,
            "checks": {"supplementary": {"status": "passed", "passed": 3, "total": 3}},
        }],
    })
    entry = {
        "id": "demo-run", "operator": "demo", "run_directory": str(run),
        "created_at": "2026-11-20T00:00:00+00:00", "policy": "performance_first",
        "distribution": str(distribution), "starter_sha256": starter_sha,
    }
    return {"distribution": distribution, "run": run, "entry": entry, "candidate_sha": candidate_sha}


class PluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.data = fixture(cls.root)
        os.environ["KDA_HOME"] = str(cls.root / "state")
        os.environ["HGKDA_DISTRIBUTION"] = str(cls.data["distribution"])
        core.register_run(cls.data["entry"])

    @classmethod
    def tearDownClass(cls):
        dashboard.stop()
        cls.temp.cleanup()
        os.environ.pop("KDA_HOME", None)
        os.environ.pop("HGKDA_DISTRIBUTION", None)

    def test_doctor_reports_fixture(self):
        result = core.doctor(self.data["distribution"])
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["checks"]["operators"]["ok"])
        self.assertEqual(result["checks"]["operators"]["rows"], 1)

    def test_operator_detail(self):
        detail = core.operator_detail(self.data["distribution"], "demo")
        self.assertEqual(detail["manifest"]["formal_cases"], 3)
        self.assertTrue(detail["source"]["matches_manifest"])

    def test_overview(self):
        data = core.overview()
        self.assertEqual(data["schema"], "kda.overview/v1")
        self.assertEqual(data["totals"]["operators"], 1)
        self.assertEqual(data["totals"]["accepted"], 1)
        self.assertEqual(data["totals"]["formal_points"], 1)
        row = data["operators"][0]
        self.assertEqual(row["operator"], "demo")
        self.assertEqual(row["best_score"], 0.9)
        self.assertTrue(row["best_full_passed"])
        self.assertEqual(row["runs"], 1)
        self.assertEqual(data["recent"][0]["operator"], "demo")

    def test_state_pipeline_rounds_and_feedback(self):
        state = core.state_summary("demo-run")
        self.assertEqual(state["run"]["source_sha256"], self.data["candidate_sha"])
        stages = {stage["key"]: stage for stage in state["pipeline"]}
        for key in ("prepared", "context", "baseline", "design", "review", "preflight", "evaluate", "feedback"):
            self.assertEqual(stages[key]["status"], "done", key)
        self.assertEqual(state["summary"]["best"]["score"], 0.9)
        self.assertEqual(state["rounds"][0]["method"], "二维仿射分块")
        self.assertEqual(state["rounds"][0]["preflight"]["supplementary"]["passed"], 3)
        self.assertTrue(state["rounds"][0]["retained"])

    def test_history_keeps_baseline_and_points(self):
        history = core.operator_history("demo")
        self.assertEqual(history["baseline"]["score"], 0.5)
        self.assertEqual(len(history["points"]), 1)
        self.assertEqual(history["points"][0]["score"], 0.9)
        self.assertEqual(history["best"]["score"], 0.9)
        self.assertEqual(history["points"][0]["source_sha256"], self.data["candidate_sha"])

    def test_diff_and_source(self):
        diff = core.round_diff("demo-run", "attempt-001")
        self.assertIn("+    return A + 1", diff["diff"])
        self.assertEqual(diff["added"], 1)
        source = core.source_text("demo-run", self.data["candidate_sha"])
        self.assertIn("A + 1", source["text"])

    def test_mcp_protocol(self):
        init = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "hgkda-kernel-design")
        tools = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        names = {tool["name"] for tool in tools["result"]["tools"]}
        self.assertIn("kda_advance", names)
        status = mcp.handle({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "kda_status", "arguments": {"run": "demo-run"}},
        })
        self.assertFalse(status["result"]["isError"])
        self.assertEqual(status["result"]["structuredContent"]["summary"]["best"]["score"], 0.9)
        missing = mcp.handle({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "kda_status", "arguments": {"run": "missing-run"}},
        })
        self.assertTrue(missing["result"]["isError"])

    def test_status_without_runs_returns_guidance(self):
        old_home = os.environ.get("KDA_HOME")
        old_run = os.environ.get("KDA_RUN")
        os.environ.pop("KDA_RUN", None)
        with tempfile.TemporaryDirectory() as temp:
            os.environ["KDA_HOME"] = temp
            try:
                result = mcp.call_tool("kda_status", {})
            finally:
                if old_home is None:
                    os.environ.pop("KDA_HOME", None)
                else:
                    os.environ["KDA_HOME"] = old_home
                if old_run is not None:
                    os.environ["KDA_RUN"] = old_run
        self.assertEqual(result["runs"], [])
        self.assertIn("kda_start", result["guidance"])
        self.assertIn("kda_start", mcp.summarize("kda_status", result))

    def test_mcp_probe(self):
        import contextlib
        import io
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = mcp.probe()
        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["server"], "hgkda-kernel-design")
        self.assertEqual(payload["version"], core.PLUGIN_VERSION)

    def test_dashboard_api_and_token(self):
        status = dashboard.ensure()
        self.assertTrue(status.get("running"))
        base = "http://127.0.0.1:%d" % status["port"]
        with urllib.request.urlopen(base + "/healthz", timeout=3) as response:
            self.assertEqual(json.loads(response.read())["status"], "ok")
        with self.assertRaises(urllib.error.HTTPError) as denied:
            urllib.request.urlopen(base + "/api/state?run=demo-run", timeout=3)
        self.assertEqual(denied.exception.code, 403)
        token = json.loads((Path(os.environ["KDA_HOME"]) / "dashboard.json").read_text())["token"]
        with urllib.request.urlopen(base + "/api/state?run=demo-run&token=" + token, timeout=3) as response:
            state = json.loads(response.read())
        self.assertEqual(state["run"]["operator"], "demo")
        with urllib.request.urlopen(base + "/api/overview?token=" + token, timeout=3) as response:
            overview = json.loads(response.read())
        self.assertEqual(overview["operators"][0]["operator"], "demo")
        self.assertEqual(overview["operators"][0]["best_score"], 0.9)
        with urllib.request.urlopen(base + "/api/doctor?token=" + token, timeout=30) as response:
            doctor = json.loads(response.read())
        self.assertEqual(doctor["status"], "ready")
        self.assertTrue(doctor["checks"]["distribution"]["ok"])
        self.assertTrue(doctor["checks"]["operators"]["ok"])
        with urllib.request.urlopen(base + "/?token=" + token, timeout=3) as response:
            html = response.read().decode("utf8")
        self.assertIn("HG-KDA", html)
        self.assertNotIn("__KDA_TOKEN__", html)
        self.assertIn(token, html)
        self.assertIn('href="style.css"', html)
        with urllib.request.urlopen(base + "/?token=" + token + "&base=/hgkda/dashboard", timeout=3) as response:
            hosted = response.read().decode("utf8")
        self.assertIn('name="kda-base" content="/hgkda/dashboard"', hosted)
        with urllib.request.urlopen(base + "/?token=" + token + "&base=//evil.example", timeout=3) as response:
            rejected = response.read().decode("utf8")
        self.assertIn('name="kda-base" content=""', rejected)

    def test_cli(self):
        import subprocess
        env = dict(os.environ)
        result = subprocess.run(
            [sys.executable, str(SERVER / "kda_cli.py"), "status", "--run", "demo-run", "--pretty"],
            capture_output=True, text=True, env=env, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["summary"]["best"]["score"], 0.9)


class PackageTests(unittest.TestCase):
    def test_marketplace_and_plugin_manifests(self):
        repo = PLUGIN.parents[1]
        catalog = json.loads((repo / ".omp-plugin/marketplace.json").read_text(encoding="utf8"))
        self.assertEqual(catalog["name"], "ascend-optimization")
        entry = catalog["plugins"][0]
        self.assertEqual(entry["name"], "hgkda-kernel-design")
        self.assertTrue((repo / entry["source"]).is_dir())
        manifest = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf8"))
        self.assertEqual(manifest["name"], "hgkda-kernel-design")
        config = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf8"))
        server = config["mcpServers"]["hgkda"]
        self.assertEqual(server["command"], "python3")
        self.assertIn("${CLAUDE_PLUGIN_ROOT}", server["args"][0])
        self.assertNotIn("${HOME}", json.dumps(server))
        self.assertGreaterEqual(server["timeout"], 600000)

    def test_dsh_bundle_manifest(self):
        package = json.loads((PLUGIN / "package.json").read_text(encoding="utf8"))
        self.assertEqual(package["type"], "module")
        self.assertTrue((PLUGIN / package["main"]).is_file())
        patch = PLUGIN / package["dsh"]["bundle"]["patch"]
        self.assertTrue(patch.is_file())
        self.assertIn(package["name"], patch.read_text(encoding="utf8"))
        self.assertEqual(package["dsh"]["client"]["platform"], "web")
        client = PLUGIN / package["exports"]["./client"]
        self.assertTrue(client.is_file())
        self.assertIn("sidebar.panellist", client.read_text(encoding="utf8"))
        self.assertIn("/hgkda/dashboard/", client.read_text(encoding="utf8"))

    def test_dsh_proxy_routes_cover_dashboard_api(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = r"""
const routes = []
let registration = null
const noop = () => () => {}
const ctx = {
  inject: (deps, cb) => cb({ effect: (fn) => fn(), webServer: { register: (route) => { routes.push(route); return () => {} } }, logger: { info() {} } }),
  effect: (fn) => fn(),
  mcpManager: { register: (name, entry) => { registration = entry; return () => {} }, list: () => [] },
  skills: { register: noop },
}
const matches = path => {
  for (const route of routes) if (route.kind === "exact" && path === route.path) return route
  let best = null
  for (const route of routes) {
    if (route.kind !== "prefix") continue
    if (path !== route.path && !path.startsWith(route.path + "/")) continue
    if (!best || route.path.length > best.path.length) best = route
  }
  return best
}
import(process.env.PLUGIN_INDEX).then(mod => {
  mod.apply(ctx)
  const paths = routes.map(route => route.kind + " " + route.path)
  const covered = ["/hgkda/dashboard/", "/hgkda/dashboard/api/state", "/hgkda/dashboard/style.css"].every(path => !!matches(path))
  console.log(JSON.stringify({
    routes: paths,
    covered,
    mcp: registration && {
      command: registration.command,
      cwd: registration.cwd,
      script: registration.args[registration.args.length - 1],
    },
  }))
}).catch(error => { console.error(error); process.exit(1) })
"""
        env = dict(os.environ, PLUGIN_INDEX=str(PLUGIN / "index.js"))
        result = subprocess.run([node, "-e", script], cwd=str(PLUGIN), capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["routes"], ["exact /hgkda/healthz", "prefix /hgkda"])
        self.assertTrue(payload["covered"])
        self.assertTrue(payload["mcp"]["command"])
        self.assertEqual(payload["mcp"]["cwd"], str(PLUGIN))
        self.assertEqual(payload["mcp"]["script"], str(PLUGIN / "server/kda_mcp.py"))

    def test_skill_and_command_exist(self):
        self.assertTrue((PLUGIN / "skills/kernel-design/SKILL.md").is_file())
        skill = (PLUGIN / "skills/kernel-design/SKILL.md").read_text(encoding="utf8")
        self.assertIn("name: kernel-design", skill)
        self.assertIn("kda_record", skill)
        command = (PLUGIN / "commands/kda.md").read_text(encoding="utf8")
        self.assertIn("$ARGUMENTS", command)


if __name__ == "__main__":
    unittest.main()

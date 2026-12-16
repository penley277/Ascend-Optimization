"""插件离线测试：不连接设备、KGS 或模型，只验证解析、协议与前端 API。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SERVER = PLUGIN / "server"
sys.path.insert(0, str(SERVER))

import kda_core as core  # noqa: E402
import kda_dashboard as dashboard  # noqa: E402
import kda_mcp as mcp  # noqa: E402
import kda_swarm as swarm  # noqa: E402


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
    knowledge = distribution / "hgkda/src/hgkda/data/knowledge"
    mechanism = {
        "id": "demo-mechanism", "operators": ["demo"], "types": ["pointwise"],
        "status": "validated", "signal": "demo signal", "mechanism": "demo mechanism",
        "action": "demo action", "constraints": ["fixture only"],
        "source_sha256": "0" * 64,
    }
    mechanism_path = knowledge / "mechanisms/pointwise/demo-mechanism.json"
    mechanism_path.parent.mkdir(parents=True)
    mechanism_path.write_text(json.dumps(mechanism, indent=2) + "\n", encoding="utf8")
    normative = knowledge / "normative/contract.md"
    normative.parent.mkdir(parents=True)
    normative.write_text("# Contract\n\nFixture contract.\n", encoding="utf8")
    backend = knowledge / "backends/nvidia/backend.json"
    backend.parent.mkdir(parents=True)
    write(backend, {"schema": "hgkda.backend/v1", "name": "nvidia",
                    "device_family": "NVIDIA GPU", "capabilities": {},
                    "environment": {"required": []},
                    "actions": {"supported": [], "unsupported": []},
                    "reference_kind": "native_pytorch"})
    entries = []
    for kind, id_value, path in (
        ("mechanism", "mechanism/pointwise/demo-mechanism", mechanism_path),
        ("normative", "normative/contract", normative),
        ("backend", "backend/nvidia", backend),
    ):
        entries.append({"id": id_value, "kind": kind, "title": id_value,
                        "summary": "fixture", "path": path.relative_to(knowledge).as_posix(),
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "status": "validated", "tags": [kind], "version": 1,
                        "applies_to": {"operators": ["demo"] if kind == "mechanism" else [],
                                       "operator_types": ["pointwise"] if kind == "mechanism" else [],
                                       "backends": ["nvidia"] if kind == "backend" else []}})
    write(knowledge / "index.json", {"schema": "hgkda.knowledge-index/v1",
                                     "source_checkpoint": "fixture", "entries": entries})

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

    def test_wiki_search_and_resources(self):
        result = mcp.call_tool("kda_wiki_search", {"query": "demo"})
        self.assertIn("mechanism/pointwise/demo-mechanism",
                      {item["id"] for item in result["items"]})
        filtered = mcp.call_tool("kda_wiki_search", {"kind": "backend", "backend": "nvidia"})
        self.assertEqual([item["id"] for item in filtered["items"]], ["backend/nvidia"])
        body = mcp.call_tool("kda_wiki_search", {"query": "only"})
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["items"][0]["id"], "mechanism/pointwise/demo-mechanism")
        self.assertIn("body", body["items"][0]["matched_in"])
        self.assertIn("fixture only", body["items"][0]["snippet"])
        first = mcp.call_tool("kda_wiki_search", {"query": "fixture", "limit": 1, "offset": 0})
        second = mcp.call_tool("kda_wiki_search", {"query": "fixture", "limit": 1, "offset": 1})
        self.assertGreaterEqual(first["total"], 2)
        self.assertEqual(second["offset"], 1)
        self.assertTrue(second["items"])
        index = mcp.handle({"jsonrpc": "2.0", "id": 20, "method": "resources/read",
                            "params": {"uri": "kda://wiki/index"}})
        self.assertIn("demo-mechanism", index["result"]["contents"][0]["text"])
        record = mcp.handle({"jsonrpc": "2.0", "id": 21, "method": "resources/read",
                             "params": {"uri": "kda://wiki/mechanism/pointwise/demo-mechanism"}})
        self.assertIn("demo mechanism", record["result"]["contents"][0]["text"])

    def test_wiki_body_tokens_aliases_and_status_rank(self):
        with tempfile.TemporaryDirectory() as temp:
            distribution = Path(temp)
            root = distribution / "hgkda/src/hgkda/data/knowledge"
            (root / "mechanisms/pointwise").mkdir(parents=True)
            (root / "operators").mkdir(parents=True)
            (root / "mechanisms/pointwise/body-a.json").write_text(
                json.dumps({"constraints": ["constexpr UB overflow and unified buffer"]}), encoding="utf8")
            (root / "mechanisms/pointwise/body-b.json").write_text(
                json.dumps({"mechanism": "validated constexpr note",
                            "constraints": ["memory transfer pointer"]}), encoding="utf8")
            (root / "operators/subtract_.md").write_text(
                "# subtract_\n\nElementwise subtraction.\n", encoding="utf8")
            entries = [
                {"id": "mechanism/pointwise/body-a", "kind": "mechanism", "title": "Body A",
                 "summary": "summary without target words", "path": "mechanisms/pointwise/body-a.json",
                 "sha256": "a" * 64, "status": "historically_observed", "tags": ["pointwise"],
                 "applies_to": {"operators": ["demo"], "operator_types": ["pointwise"], "backends": ["ascend"]}},
                {"id": "mechanism/pointwise/body-b", "kind": "mechanism", "title": "Body B",
                 "summary": "summary without target words", "path": "mechanisms/pointwise/body-b.json",
                 "sha256": "b" * 64, "status": "validated", "tags": ["pointwise"],
                 "applies_to": {"operators": ["demo"], "operator_types": ["pointwise"], "backends": ["ascend"]}},
                {"id": "operator/subtract_", "kind": "operator", "title": "subtract",
                 "summary": "elementwise subtraction", "path": "operators/subtract_.md",
                 "sha256": "c" * 64, "status": "accepted", "tags": ["operator"]},
            ]
            write(root / "index.json", {"schema": "hgkda.knowledge-index/v1",
                                        "source_checkpoint": "test", "entries": entries})
            hits = core.wiki_search(query="constexpr", distribution=distribution)
            self.assertEqual([item["id"] for item in hits["items"]],
                             ["mechanism/pointwise/body-b", "mechanism/pointwise/body-a"])
            self.assertTrue(all("body" in item["matched_in"] for item in hits["items"]))
            self.assertTrue(hits["items"][0].get("snippet"))
            ub = core.wiki_search(query="ub", distribution=distribution)
            self.assertEqual({item["id"] for item in ub["items"]}, {"mechanism/pointwise/body-a"})
            mte = core.wiki_search(query="mte", distribution=distribution)
            self.assertEqual({item["id"] for item in mte["items"]}, {"mechanism/pointwise/body-b"})
            self.assertEqual(core.wiki_search(query="ub", operator="nobody",
                                              distribution=distribution)["total"], 0)
            page = core.wiki_search(query="constexpr", limit=1, offset=1,
                                    distribution=distribution)
            self.assertEqual(page["total"], 2)
            self.assertEqual(page["offset"], 1)
            self.assertEqual([item["id"] for item in page["items"]],
                             ["mechanism/pointwise/body-a"])
            with self.assertRaises(core.KdaError):
                core.wiki_search(query="constexpr", offset=-1, distribution=distribution)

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
        self.assertEqual(data["totals"]["unverified_points"], 0)
        row = data["operators"][0]
        self.assertEqual(row["operator"], "demo")
        self.assertEqual(row["best_score"], 0.9)
        self.assertTrue(row["best_full_passed"])
        self.assertEqual(row["runs"], 1)
        self.assertEqual(row["latest_run_status"]["code"], "target_met")
        self.assertEqual(row["latest_run_status"]["tone"], "ok")
        self.assertEqual(data["recent"][0]["operator"], "demo")

    def test_state_pipeline_rounds_and_feedback(self):
        state = core.state_summary("demo-run")
        self.assertEqual(state["run"]["source_sha256"], self.data["candidate_sha"])
        stages = {stage["key"]: stage for stage in state["pipeline"]}
        for key in ("prepared", "context", "baseline", "design", "review", "preflight", "evaluate", "feedback"):
            self.assertEqual(stages[key]["status"], "done", key)
        self.assertEqual(state["summary"]["best"]["score"], 0.9)
        self.assertEqual(state["summary"]["unverified_formals"], 0)
        self.assertEqual(state["status"]["code"], "target_met")
        self.assertEqual(state["status"]["tone"], "ok")
        self.assertEqual(state["status"]["label"], "已达标")
        self.assertEqual(state["rounds"][0]["method"], "二维仿射分块")
        self.assertEqual(state["rounds"][0]["preflight"]["supplementary"]["passed"], 3)
        self.assertTrue(state["rounds"][0]["retained"])

    def test_run_status_state_machine(self):
        cases = [
            ({"running": True}, "running"),
            ({"controller": {"status": "requires_attention"}}, "needs_attention"),
            ({"controller": {"error": "boom"}}, "needs_attention"),
            ({"incomplete_formal": True}, "needs_attention"),
            ({"current_unverified": {"evidence": {"reason": "sha mismatch"}}}, "evidence_mismatch"),
            ({"current_formal": {"accepted": True, "evidence_verified": True}}, "target_met"),
            ({"current_formal": {"accepted": False, "full_passed": True}}, "evaluated"),
            ({"current_formal": {"accepted": False, "full_passed": False}}, "evaluation_failed"),
            ({"controller": {"status": "awaiting_source_review"}}, "waiting_review"),
            ({"controller": {"status": "awaiting_preflight_source_review"}}, "waiting_review"),
            ({"controller": {"status": "agent_generating_and_preflighting"}}, "interrupted"),
            ({"evidence": True}, "active"),
            ({}, "prepared"),
        ]
        for kwargs, expected in cases:
            status = core._derive_run_status(**kwargs)
            self.assertEqual(status["code"], expected, kwargs)
            self.assertIn("label", status)
            self.assertIn("tone", status)
        self.assertEqual(core._derive_run_status(
            current_formal={"accepted": True, "evidence_verified": True})["tone"], "ok")
        self.assertEqual(core._derive_run_status(
            current_formal={"accepted": False, "full_passed": False})["tone"], "bad")

    def test_list_runs_and_prepared_status(self):
        runs = core.list_runs()["runs"]
        demo = next(row for row in runs if row["id"] == "demo-run")
        self.assertEqual(demo["status"]["code"], "target_met")
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "run"
            shutil.copytree(self.data["run"], run)
            for name in ("trace/rounds", "trace/decisions", "attempts"):
                shutil.rmtree(run / name, ignore_errors=True)
            for directory in run.glob("formal-*"):
                shutil.rmtree(directory)
            (run / "workspace/performance-feedback.json").unlink(missing_ok=True)
            (run / "workspace/latest-preflight.json").unlink(missing_ok=True)
            write(run / "controller-state.json", {"status": "prepared"})
            entry = dict(self.data["entry"], id="demo-prepared", run_directory=str(run))
            core.register_run(entry)
            self.addCleanup(core.remove_run, entry["id"])
            state = core.state_summary(entry["id"])
            self.assertEqual(state["status"]["code"], "prepared")
            self.assertEqual(state["status"]["tone"], "info")
            listed = next(row for row in core.list_runs()["runs"] if row["id"] == entry["id"])
            self.assertEqual(listed["status"]["code"], "prepared")

    def test_history_keeps_baseline_and_points(self):
        history = core.operator_history("demo")
        self.assertEqual(history["baseline"]["score"], 0.5)
        self.assertEqual(len(history["points"]), 1)
        self.assertEqual(history["points"][0]["score"], 0.9)
        self.assertEqual(history["best"]["score"], 0.9)
        self.assertEqual(history["points"][0]["source_sha256"], self.data["candidate_sha"])
        self.assertIs(history["points"][0]["evidence_verified"], True)

    def test_history_separates_same_reference_on_different_devices(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            entries = []
            for name, label, arch, score in (
                    ("rtx", "NVIDIA GeForce RTX 5090", "12.0", 0.91),
                    ("a100", "NVIDIA A100-SXM4-80GB", "8.0", 0.77)):
                run = root / name
                (run / "workspace").mkdir(parents=True)
                source = "def run(A):\n    return A + 1\n"
                (run / "workspace/candidate.py").write_text(source, encoding="utf8")
                sha = digest(source)
                write(run / "config.json", {
                    "operator": "devices_demo", "run_directory": str(run),
                    "backend": "nvidia", "device": "0", "reference_kind": "native_pytorch",
                    "active_source": "candidate.py", "phase": "development",
                    "job": {"operator": "devices_demo"},
                })
                formal = run / ("formal-" + sha[:12])
                formal.mkdir()
                (formal / "candidate.py").write_text(source, encoding="utf8")
                device = {"name": label, "compute_cap": arch}
                write(formal / "performance-feedback.json", {
                    "schema_version": "hgkda.result/v1", "status": "completed",
                    "result": {
                        "geo_mean": score, "accepted": True, "full_passed": True,
                        "decision": "target_met", "threshold": 0.8,
                        "backend": "nvidia", "reference_kind": "native_pytorch",
                        "device": device, "source_sha256": sha,
                    },
                })
                write(formal / "audit-final.json", {
                    "evidence_verified": True,
                    "rows": [{
                        "operator": "devices_demo", "source_sha256": sha,
                        "full_passed": True, "formal_cases": 1, "geo_mean": score,
                        "backend": "nvidia", "reference_kind": "native_pytorch",
                        "device": device,
                    }],
                })
                entry = dict(self.data["entry"], id="devices-" + name,
                             run_directory=str(run), operator="devices_demo")
                entries.append(entry)
                core.register_run(entry)
            self.addCleanup(lambda: [core.remove_run(entry["id"]) for entry in entries])
            history = core.operator_history("devices_demo",
                                            distribution=self.data["distribution"])
            self.assertEqual(len(history["series"]), 2)
            self.assertEqual(len(history["best_by_series"]), 2)
            self.assertEqual(sorted(history["devices"]),
                             ["NVIDIA A100-SXM4-80GB · 8.0",
                              "NVIDIA GeForce RTX 5090 · 12.0"])
            self.assertEqual(sorted(history["best_by_series"].values()), [0.77, 0.91])
            for point in history["points"]:
                self.assertIn(point["series_key"], history["best_by_series"])
                self.assertIn(point["device_key"], {row["device_key"] for row in history["series"]})
            self.assertEqual(len({point["series_key"] for point in history["points"]}), 2)
            overview = core.overview(self.data["distribution"])
            row = next(item for item in overview["operators"]
                       if item["operator"] == "devices_demo")
            self.assertEqual(row["device_count"], 2)
            self.assertEqual(len(row["series"]), 2)
            device_view = core.device_overview(self.data["distribution"])
            ours = [item for item in device_view["devices"]
                    if any(op.get("operator") == "devices_demo" for op in item.get("operators") or [])]
            self.assertEqual(len(ours), 2)
            for item in ours:
                self.assertEqual(item["operator_count"], 1)
                self.assertEqual(len(item["runs"]), 1)

    def test_machine_separates_same_device_label_across_hosts(self):
        first = core._machine_identity({"transport": {"ssh_host": "10.0.0.1"}})
        second = core._machine_identity({"transport": {"ssh_host": "10.0.0.2"}})
        self.assertNotEqual(first["machine_key"], second["machine_key"])
        self.assertIn("10.0.0.1", first["machine_label"])
        left = core._series_identity("nvidia", "native_pytorch", "cuda:0", first)
        right = core._series_identity("nvidia", "native_pytorch", "cuda:0", second)
        self.assertNotEqual(left["series_key"], right["series_key"])
        local = core._machine_identity({"machine": "node-a"})
        self.assertEqual(local["machine_label"], "node-a")
        self.assertEqual(local["machine_key"], "node-a")

    def test_stable_machine_id_unifies_host_aliases_and_device_series(self):
        first = core._machine_identity({"machine_id": "zkyd", "transport": {"ssh_host": "zkyd-a"}})
        second = core._machine_identity({"machine_id": "zkyd", "transport": {"ssh_host": "10.0.0.9"}})
        self.assertEqual(first["machine_key"], "zkyd")
        self.assertEqual(second["machine_key"], "zkyd")
        self.assertEqual(first["machine_label"], "zkyd")
        left = core._series_identity("nvidia", "native_pytorch", "GeForce RTX 5090", first)
        right = core._series_identity("nvidia", "native_pytorch", "NVIDIA GeForce RTX 5090", second)
        self.assertEqual(left["device_label"], "NVIDIA GeForce RTX 5090")
        self.assertEqual(left["device_key"], right["device_key"])
        self.assertEqual(left["series_key"], right["series_key"])
        self.assertNotEqual(core._series_identity("nvidia", "other", "NVIDIA GeForce RTX 5090", first)["series_key"],
                            left["series_key"])

    def test_device_labels_normalize_model_objects_and_missing_selectors(self):
        self.assertEqual(core._device_label({"name": "GeForce RTX 5090", "compute_cap": "12.0"}),
                         "NVIDIA GeForce RTX 5090 · 12.0")
        for value in ("0", "cuda:0", "hip:0", "npu:0"):
            with self.subTest(value=value):
                identity = core._device_identity("nvidia", value)
                self.assertEqual(identity["device_label"], f"型号未记录（{value}）")
        self.assertEqual(core._device_identity("nvidia", None)["device_label"], "型号未记录")

    def test_run_prefers_recorded_hardware_over_selector(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp)
            device = {"name": "NVIDIA GeForce RTX 5090", "compute_cap": "12.0"}
            write(run / "formal-older/performance-feedback.json", {"result": {"device": device}})
            write(run / "formal-newer/performance-feedback.json", {"result": {"device": "cuda:0"}})
            os.utime(run / "formal-older", (100, 100))
            os.utime(run / "formal-newer", (200, 200))
            identity = core._run_device_identity(run, {"backend": "nvidia", "device": "0",
                                                       "device_label": "cuda:0", "machine_id": "zkyd"})
            self.assertEqual(identity["machine_label"], "zkyd")
            self.assertEqual(identity["device_label"], "NVIDIA GeForce RTX 5090 · 12.0")
            explicit = core._run_device_identity(run, {"backend": "nvidia", "device_label": "NVIDIA A100"})
            self.assertEqual(explicit["device_label"], "NVIDIA A100")

    def test_legacy_decisions_and_formals_become_rounds(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp)
            decisions = run / "trace/decisions"
            decisions.mkdir(parents=True)
            source_sha = "a" * 64
            write(decisions / "d1.json", {
                "round_id": "legacy-round",
                "recorded_at": "2026-12-09T04:00:00+00:00",
                "input_source": {"sha256": source_sha},
                "hypothesis": "legacy hypothesis",
                "change": "legacy change",
                "expected": "legacy expected",
                "validation": "legacy validation",
                "evidence": [],
            })
            formal = run / ("formal-" + source_sha[:12])
            formal.mkdir()
            write(formal / "performance-feedback.json", {
                "result": {"geo_mean": 0.75, "decision": "continue_optimization",
                           "accepted": False, "threshold": 0.8, "selected_cases": []},
            })
            write(formal / "audit-final.json", {
                "rows": [{"source_sha256": source_sha, "full_passed": True, "formal_cases": 1}],
            })
            rounds = core._round_records(run, core._load_formals(run), core._load_decisions(run))
            self.assertEqual(len(rounds), 1)
            self.assertEqual(rounds[0]["source_kind"], "decision")
            self.assertEqual(rounds[0]["status"], "evaluated")
            self.assertEqual(rounds[0]["formal"]["score"], 0.75)
            self.assertEqual(rounds[0]["method"], "legacy change")
            self.assertFalse(rounds[0]["diff_available"])
            self.assertTrue(rounds[0]["retained"])

    def test_formal_evidence_verification_excludes_tampered_point(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "run"
            shutil.copytree(self.data["run"], run)
            formal = next(run.glob("formal-*"))
            (formal / "candidate.py").write_text("def run(A):\n    return A - 1\n", encoding="utf8")
            entry = dict(self.data["entry"], id="demo-tampered", run_directory=str(run))
            core.register_run(entry)
            self.addCleanup(core.remove_run, entry["id"])

            formals = core._load_formals(run)
            self.assertEqual(len(formals), 1)
            self.assertIs(formals[0]["evidence_verified"], False)
            self.assertTrue(formals[0]["evidence"]["discrepancies"])

            state = core.state_summary(entry["id"])
            self.assertEqual(state["status"]["code"], "evidence_mismatch")
            self.assertIsNone(state["summary"]["best"])
            self.assertEqual(state["summary"]["unverified_formals"], 1)
            stages = {stage["key"]: stage for stage in state["pipeline"]}
            self.assertEqual(stages["evaluate"]["status"], "failed")
            self.assertIn("证据绑定校验失败", stages["evaluate"]["detail"])

            history = core.operator_history("demo")
            points = [point for point in history["points"] if point["run_id"] == entry["id"]]
            self.assertTrue(points)
            self.assertIs(points[0]["evidence_verified"], False)
            self.assertNotEqual((history.get("best") or {}).get("run_id"), entry["id"])

            blocked = core.run_action(run_reference=entry["id"], action="evaluate",
                                      distribution=self.data["distribution"])
            self.assertEqual(blocked["status"], "blocked")
            self.assertEqual(blocked["code"], "FORMAL_EVIDENCE_MISMATCH")

    def test_restore_exact_source_dry_run_guard_and_cross_run(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "run"
            shutil.copytree(self.data["run"], run)
            entry = dict(self.data["entry"], id="demo-restore", run_directory=str(run))
            core.register_run(entry)
            self.addCleanup(core.remove_run, entry["id"])
            starter_sha = digest("def run(A):\n    return A\n")
            current_sha = core.sha256_file(run / "workspace/candidate.py")

            preview = core.restore(run_reference=entry["id"], source_sha256=starter_sha,
                                   reason="unit preview", dry_run=True)
            self.assertEqual(preview["status"], "preview")
            self.assertEqual(core.sha256_file(run / "workspace/candidate.py"), current_sha)

            with self.assertRaises(core.KdaError):
                core.restore(run_reference=entry["id"], source_sha256=starter_sha,
                             expected_source_sha256="0" * 64, reason="wrong guard")

            restored = core.restore(run_reference=entry["id"], source_sha256=starter_sha,
                                    expected_source_sha256=current_sha, reason="retain baseline")
            self.assertEqual(restored["status"], "restored")
            self.assertEqual(restored["previous_sha256"], current_sha)
            self.assertFalse(restored["scores_imported"])
            self.assertEqual(core.sha256_file(run / "workspace/candidate.py"), starter_sha)

            events = [json.loads(path.read_text(encoding="utf8"))
                      for path in (run / "trace/events").glob("*.json")]
            self.assertTrue(any(event.get("kind") == "source_restored"
                                and event.get("reason") == "retain baseline" for event in events))
            self.assertFalse((run / "source-reviews" / (starter_sha + ".json")).exists())

            cross = core.restore(run_reference=entry["id"], source_run=self.data["entry"]["id"],
                                 round_id="best", reason="warm start from verified best")
            self.assertTrue(cross["cross_run"])
            self.assertEqual(cross["source_sha256"], self.data["candidate_sha"])
            self.assertEqual(core.sha256_file(run / "workspace/candidate.py"),
                             self.data["candidate_sha"])

    def test_start_from_imports_only_source_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            task = root / "task"
            task.mkdir()
            (task / "starter.py").write_text("def run(A):\n    return A\n", encoding="utf8")
            write(task / "task.json", {
                "schema": "hgkda.task/v1", "operator": "demo", "source": "starter.py",
                "backend": "generic", "gate": "none",
                "evaluate": {"command": ["python3", "-c", "print('{}')"], "result": "result.json"},
            })
            result = core.prepare_task_run(
                task, run_directory=str(root / "run"), trusted=True,
                start_from=self.data["entry"]["id"], start_source="best",
            )
            entry = result["run"]
            self.addCleanup(core.remove_run, entry["id"])
            self.assertEqual(entry["start_source"]["from_run"], self.data["entry"]["id"])
            self.assertEqual(entry["start_source"]["from_source_sha256"], self.data["candidate_sha"])
            self.assertFalse(entry["start_source"]["scores_imported"])
            self.assertEqual((root / "run/workspace/candidate.py").read_text(encoding="utf8"),
                             (self.data["run"] / "workspace/candidate.py").read_text(encoding="utf8"))
            config = json.loads((root / "run/config.json").read_text(encoding="utf8"))
            self.assertEqual(config["start_source"], entry["start_source"])
            provenance = json.loads((root / "run/workspace/starter-provenance.json").read_text(encoding="utf8"))
            self.assertEqual(provenance["warm_start"], entry["start_source"])

    def test_review_blocks_ascend_launcher_for_native_run(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "dcu-run"
            (run / "workspace").mkdir(parents=True)
            (run / "workspace/candidate.py").write_text(
                "import triton.backends.ascend\n", encoding="utf8")
            write(run / "config.json", {
                "operator": "demo", "run_directory": str(run), "backend": "dcu",
                "active_source": "candidate.py",
            })
            entry = dict(self.data["entry"], id="dcu-review", run_directory=str(run),
                         backend="dcu")
            core.register_run(entry)
            self.addCleanup(core.remove_run, entry["id"])
            gate_result = {"returncode": 0, "parsed": {"result": {
                "admission": "review_bound", "static_passed": True,
                "portability": {
                    "required": True,
                    "findings": [{"line": 1, "kind": "ascend_launcher_internal",
                                  "severity": "blocking",
                                  "text": "import triton.backends.ascend"}],
                },
            }}}
            with patch.object(core, "execute", return_value=gate_result):
                with self.assertRaises(core.KdaError) as raised:
                    core.record_review(
                        run_reference=entry["id"], reviewer="test",
                        review_note="reviewed every path",
                        all_branches_reviewed=True, dependencies_reviewed=True,
                        distribution=self.data["distribution"])
            self.assertIn("Ascend", str(raised.exception))

    def test_existing_formal_is_not_resubmitted(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "run"
            shutil.copytree(self.data["run"], run)
            entry = dict(self.data["entry"], id="demo-eval-guard", run_directory=str(run))
            core.register_run(entry)
            self.addCleanup(core.remove_run, entry["id"])

            reused = core.run_action(run_reference=entry["id"], action="evaluate",
                                     distribution=self.data["distribution"])
            self.assertEqual(reused["status"], "already_evaluated")
            self.assertTrue(reused["reused"])
            self.assertEqual(reused["formal"]["state"], "completed")

            formal = next(run.glob("formal-*"))
            (formal / "performance-feedback.json").unlink()
            blocked = core.run_action(run_reference=entry["id"], action="evaluate",
                                      distribution=self.data["distribution"])
            self.assertEqual(blocked["status"], "blocked")
            self.assertEqual(blocked["code"], "FORMAL_EVALUATION_INCOMPLETE")
            self.assertIn("operation_id", blocked["next_action"])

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
        self.assertIn("kda_restore", names)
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
        resources = mcp.handle({"jsonrpc": "2.0", "id": 5, "method": "resources/list"})
        uris = {item["uri"] for item in resources["result"]["resources"]}
        self.assertIn("kda://skill/task-mode", uris)
        reference = mcp.handle({
            "jsonrpc": "2.0", "id": 6, "method": "resources/read",
            "params": {"uri": "kda://skill/task-mode"},
        })
        self.assertIn("trusted=True", reference["result"]["contents"][0]["text"])

    def _fake_harness(self) -> Path:
        path = self.root / "fake-omp"
        path.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$KDA_HOME/fake-omp.args\"\nexit 0\n",
            encoding="utf8",
        )
        path.chmod(0o755)
        previous = os.environ.get("KDA_HARNESS_BIN")
        os.environ["KDA_HARNESS_BIN"] = str(path)

        def restore():
            if previous is None:
                os.environ.pop("KDA_HARNESS_BIN", None)
            else:
                os.environ["KDA_HARNESS_BIN"] = previous

        self.addCleanup(restore)
        return path

    def _wait_swarm(self, swarm_id: str, predicate, timeout: float = 10):
        deadline = time.time() + timeout
        state = None
        while time.time() < deadline:
            state = swarm.status(swarm_id)
            if predicate(state):
                return state
            time.sleep(0.05)
        self.fail("swarm did not reach the expected state: " + json.dumps(state, ensure_ascii=False)[-2000:])

    def test_swarm_plan_and_tool_registration(self):
        blueprint = swarm.plan(operator="demo", hypotheses=["a", "b"], max_parallel=2)
        self.assertEqual([item["hypothesis"]["id"] for item in blueprint["runs"]], ["h1", "h2"])
        self.assertEqual(blueprint["roles"], ["author"])
        with self.assertRaises(core.KdaError):
            swarm.plan(mode="parallel_runs", operator="demo", roles=["analyst", "author"])
        with self.assertRaises(core.KdaError):
            swarm.plan(mode="staged", operator="demo", hypotheses=["a", "b"])
        tools = mcp.handle({"jsonrpc": "2.0", "id": 30, "method": "tools/list", "params": {}})
        self.assertIn("kda_swarm", {tool["name"] for tool in tools["result"]["tools"]})
        planned = mcp.call_tool("kda_swarm", {"action": "plan", "operator": "demo", "hypotheses": ["a"]})
        self.assertEqual(planned["schema"], "kda.swarm-plan/v1")

    def test_swarm_parallel_author_and_selection(self):
        self._fake_harness()
        started = swarm.start(mode="parallel_runs",
                              runs=[{"run": "demo-run", "hypothesis": "h1"}],
                              max_parallel=1)
        swarm_id = started["swarm"]["id"]
        self.addCleanup(lambda: swarm.stop(swarm_id))
        self.assertIsNotNone(started["swarm"]["runs"][0]["current_job"])
        state = self._wait_swarm(swarm_id, lambda value: value["runs"][0]["status"] == "done")
        self.assertEqual(state["runs"][0]["roles"], ["author"])
        selection = swarm.select(swarm_id)
        self.assertEqual(selection["selected"]["run_id"], "demo-run")
        self.assertEqual(selection["selected"]["score"], 0.9)

    def test_swarm_staged_roles_advance(self):
        self._fake_harness()
        started = swarm.start(mode="staged",
                              runs=[{"run": "demo-run", "hypothesis": "h1"}],
                              roles=["analyst", "author"], max_parallel=1)
        swarm_id = started["swarm"]["id"]
        self.addCleanup(lambda: swarm.stop(swarm_id))
        first = self._wait_swarm(swarm_id, lambda value: value["runs"][0]["role_index"] >= 1)
        self.assertEqual(first["runs"][0]["roles"], ["analyst"])
        advanced = swarm.advance(swarm_id)
        self.assertEqual(advanced["swarm"]["runs"][0]["role_index"], 1)
        self.assertIsNotNone(advanced["swarm"]["runs"][0]["current_job"])
        final = self._wait_swarm(swarm_id, lambda value: value["runs"][0]["status"] == "done")
        self.assertEqual(final["runs"][0]["roles"], ["analyst", "author"])

    def test_swarm_native_dsh_delegation(self):
        saved = {key: os.environ.get(key) for key in
                 ("KDA_HARNESS_KIND", "KDA_PLUGIN_ROOT", "KDA_DSH_NATIVE")}
        os.environ["KDA_HARNESS_KIND"] = "dsh"
        os.environ["KDA_PLUGIN_ROOT"] = str(self.root / ".dsh/profiles/remote/node_modules/hgkda-kernel-design")
        os.environ["KDA_DSH_NATIVE"] = "1"
        try:
            started = swarm.start(mode="staged",
                                  runs=[{"run": "demo-run", "hypothesis": "native"}],
                                  roles=["analyst", "author"], max_parallel=1)
            swarm_id = started["swarm"]["id"]
            self.addCleanup(lambda: swarm.stop(swarm_id))
            self.assertTrue(started["swarm"]["native"])
            self.assertEqual(len(started["delegation"]), 1)
            task = started["delegation"][0]
            self.assertEqual(task["tool"], "subagent")
            self.assertEqual(task["role"], "analyst")
            self.assertEqual(task["cwd"], str(Path(self.data["run"]) / "workspace"))
            self.assertIn('run="demo-run"', task["task"])
            state = swarm.status(swarm_id)
            self.assertEqual(state["runs"][0]["status"], "delegated")
            next_step = swarm.advance(swarm_id, completed=[task["name"]])
            self.assertEqual(len(next_step["delegation"]), 1)
            self.assertEqual(next_step["delegation"][0]["role"], "author")
            final = swarm.advance(swarm_id, completed=["demo-run"])
            self.assertEqual(final["delegation"], [])
            self.assertEqual(final["swarm"]["runs"][0]["status"], "done")
            selection = swarm.select(swarm_id)
            self.assertEqual(selection["selected"]["run_id"], "demo-run")
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_swarm_native_respects_max_parallel(self):
        saved = {key: os.environ.get(key) for key in ("KDA_HARNESS_KIND", "KDA_PLUGIN_ROOT", "KDA_DSH_NATIVE")}
        os.environ["KDA_HARNESS_KIND"] = "dsh"
        os.environ["KDA_PLUGIN_ROOT"] = str(self.root / ".dsh/profiles/remote/node_modules/hgkda-kernel-design")
        os.environ["KDA_DSH_NATIVE"] = "1"
        try:
            record = {
                "id": "swarm-limit", "roles": ["author"], "max_parallel": 1,
                "runs": [
                    {"run_id": "demo-run", "run_directory": str(self.data["run"]),
                     "hypothesis": {"id": "h1", "text": "a"}, "role_index": 0,
                     "completed_roles": [], "status": "pending", "current_role": None},
                    {"run_id": "demo-run", "run_directory": str(self.data["run"]),
                     "hypothesis": {"id": "h2", "text": "b"}, "role_index": 0,
                     "completed_roles": [], "status": "pending", "current_role": None},
                ],
            }
            first = swarm._native_delegation(record)
            self.assertEqual(len(first), 1)
            self.assertEqual([state["status"] for state in record["runs"]], ["delegated", "pending"])
            second = swarm._native_delegation(record, completed=[first[0]["name"]])
            self.assertEqual(len(second), 1)
            self.assertEqual([state["status"] for state in record["runs"]], ["done", "delegated"])
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_dsh_harness_uses_headless_profile_and_stdin(self):
        saved = {key: os.environ.get(key) for key in
                 ("KDA_HOME", "KDA_PLUGIN_ROOT", "KDA_HARNESS_KIND", "KDA_DSH_PROFILE",
                  "KDA_DSH_BIN", "DSH_HOME")}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile = root / "profiles/headless"
            package = profile / "node_modules/hgkda-kernel-design/package.json"
            write(package, {"name": "hgkda-kernel-design", "version": core.PLUGIN_VERSION})
            (profile / "cordis.patch.yml").write_text(
                "- insert:\n    - id: mcp-manager\n      name: '@deepseek-ai/dsh-mcp-manager'\n",
                encoding="utf8")
            fake = root / "fake-dsh"
            fake.write_text("#!/bin/sh\ncat > \"$KDA_HOME/dsh-stdin.txt\"\nexit 0\n", encoding="utf8")
            fake.chmod(0o755)
            run = root / "run"
            (run / "workspace").mkdir(parents=True)
            os.environ.update({
                "KDA_HOME": str(root / "state"),
                "KDA_PLUGIN_ROOT": str(root / ".dsh/profiles/remote/node_modules/hgkda-kernel-design"),
                "KDA_HARNESS_KIND": "dsh",
                "KDA_DSH_PROFILE": "headless",
                "KDA_DSH_BIN": str(fake),
                "DSH_HOME": str(root),
            })
            try:
                result = core.spawn_harness(
                    entry={"id": "dsh-test", "operator": "demo", "run_directory": str(run)},
                    prompt="hello dsh prompt", role="author",
                )
                job = result["job"]
                self.assertEqual(job["harness_kind"], "dsh")
                self.assertEqual(job["profile"], "headless")
                self.assertEqual(job["command"][0], str(fake))
                self.assertIn("--profile", job["command"])
                self.assertIn("headless", job["command"])
                self.assertEqual(job["command"][-1], "-")
                deadline = time.time() + 10
                refreshed = None
                while time.time() < deadline:
                    refreshed = next((row for row in core.refresh_jobs() if row["id"] == job["id"]), None)
                    if refreshed and refreshed.get("status") not in {"starting", "running"}:
                        break
                    time.sleep(0.05)
                self.assertEqual(refreshed["status"], "finished")
                self.assertEqual((root / "state/dsh-stdin.txt").read_text(encoding="utf8"),
                                 "hello dsh prompt")
            finally:
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_job_registry_reserves_one_active_job(self):
        run_id = "reserve-test-run"
        job = {
            "id": "reserve-job-1", "run_id": run_id, "status": "starting", "pid": None,
            "exit_file": str(self.root / "missing.exit"),
        }
        core.reserve_job(job)
        try:
            with self.assertRaises(core.KdaError):
                core.reserve_job(dict(job, id="reserve-job-2"))
            self.assertEqual(core.active_job(run_id)["id"], "reserve-job-1")
        finally:
            job["status"] = "finished"
            core.update_job(job)
        self.assertIsNone(core.active_job(run_id))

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

    def test_configure_persists_distribution_and_environment(self):
        saved = {key: os.environ.get(key) for key in
                 ("KDA_HOME", "HGKDA_DISTRIBUTION", "HGKDA_ROOT", "KDA_PLUGIN_ROOT")}
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as temp:
            for key in ("HGKDA_DISTRIBUTION", "HGKDA_ROOT"):
                os.environ.pop(key, None)
            os.environ["KDA_HOME"] = str(Path(temp) / "state")
            os.environ["KDA_PLUGIN_ROOT"] = str(Path(temp) / "plugin")
            os.chdir(temp)
            try:
                self.assertIsNone(core.resolve_distribution())
                environment = {key: "fixture" for key in core.REQUIRED_ENVIRONMENT}
                result = mcp.call_tool("kda_configure", {
                    "distribution": str(self.data["distribution"]),
                    "environment_json": environment,
                })
                self.assertEqual(result["status"], "configured")
                self.assertEqual(core.resolve_distribution(), self.data["distribution"].resolve())
                doctor = mcp.call_tool("kda_doctor", {})
                self.assertEqual(doctor["status"], "ready")
                self.assertTrue(doctor["checks"]["config"]["present"])
                self.assertTrue(doctor["checks"]["environment"]["present"])
                self.assertIn("kda_configure", {tool["name"] for tool in mcp.TOOLS})
            finally:
                os.chdir(cwd)
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_discovery_requires_external_harness_before_saving(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"KDA_HOME": temp}), \
                patch.object(core, "_local_devices", return_value={"nvidia": [
                    {"device": "3", "name": "NVIDIA GeForce RTX 5090", "uuid": "GPU-fixture", "compute_cap": "12.0"},
                ]}), patch.object(core, "_probe_text", return_value=sys.executable):
            harness = Path(temp) / "harness.py"
            harness.touch()
            discovery = mcp.call_tool("kda_discover", {})
            self.assertEqual(discovery["missing"], ["native_harness"])
            self.assertEqual(discovery["environment"]["device"], "GPU-fixture")
            self.assertEqual(discovery["environment"]["device_identity"]["name"], "NVIDIA GeForce RTX 5090")
            configure = {"discover": True, "distribution": str(self.data["distribution"])}
            self.assertEqual(mcp.call_tool("kda_configure", configure)["status"], "needs_input")
            self.assertFalse(core.config_path().exists())
            result = mcp.call_tool("kda_configure", {**configure, "environment_json": {
                "native_harness": str(harness),
            }})
            document, path = core.environment_document(None, self.data["distribution"])
            self.assertEqual(path, Path(result["environment"]))
            self.assertEqual(document["device"], "GPU-fixture")
            self.assertEqual(document["native_harness"], str(harness))

    def test_discovery_never_labels_a_different_or_remote_device(self):
        inventory = {"nvidia": [
            {"device": "0", "name": "GPU A", "uuid": "GPU-a", "compute_cap": "8.0"},
            {"device": "1", "name": "GPU B", "uuid": "GPU-b", "compute_cap": "12.0"},
        ], "ascend": [{"device": "0"}]}
        with patch.object(core, "_local_devices", return_value=inventory) as probe, \
                patch.object(core, "_probe_text", return_value=None):
            self.assertEqual(core.discover_environment()["missing"], ["backend"])
            self.assertIn("device", core.discover_environment(backend="nvidia")["missing"])
            ordinal = core.discover_environment(backend="nvidia", overrides={"device": "1"})
            self.assertNotIn("device_identity", ordinal["environment"])
            result = core.discover_environment(backend="nvidia", overrides={"device": "GPU-b"})
            self.assertEqual(result["environment"]["device_identity"]["name"], "GPU B")
            self.assertIn("device_python", result["missing"])
            probe.reset_mock()
            result = core.discover_environment(backend="nvidia", overrides={"transport": {"ssh_host": "remote"}})
            probe.assert_not_called()
            self.assertNotIn("machine_id", result["environment"])
            self.assertNotIn("device_identity", result["environment"])
            self.assertIn("transport.container", result["missing"])

    def test_discovery_uses_selected_ascend_container(self):
        def probe(command):
            self.assertEqual(command[:3], ["docker", "exec", "ascend-worker"])
            if command[3] == "python3":
                return "/opt/venv/bin/python"
            return "/usr/local/Ascend/sdk" if "set_env.sh" in command[-1] else "7"

        with patch.object(core, "_local_devices", return_value={"ascend": [{"device": "3"}]}), \
                patch.object(core, "_probe_text", side_effect=probe):
            result = core.discover_environment(overrides={"container": "ascend-worker", "kgs_server": "http://kgs:9000"})
            self.assertTrue(result["complete"])
            self.assertEqual(result["environment"]["device"], "7")
            self.assertEqual(result["environment"]["device_python"], "/opt/venv/bin/python")
            self.assertEqual(result["environment"]["sdk"], "/usr/local/Ascend/sdk")

    def test_distribution_survives_deleted_cwd(self):
        saved = {key: os.environ.get(key) for key in
                 ("KDA_HOME", "HGKDA_DISTRIBUTION", "HGKDA_ROOT", "KDA_PLUGIN_ROOT")}
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as temp:
            for key in ("HGKDA_DISTRIBUTION", "HGKDA_ROOT"):
                os.environ.pop(key, None)
            os.environ["KDA_HOME"] = str(Path(temp) / "state")
            os.environ["KDA_PLUGIN_ROOT"] = str(Path(temp) / "plugin")
            vanished = Path(temp) / "vanished"
            vanished.mkdir()
            os.chdir(vanished)
            try:
                core.configure(distribution=self.data["distribution"])
                os.rmdir(vanished)
                self.assertEqual(core.resolve_distribution(), self.data["distribution"].resolve())
                self.assertEqual(core.doctor()["status"], "ready")
            finally:
                os.chdir(cwd)
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_nvidia_environment_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            harness = Path(temp) / "harness.py"
            harness.write_text("print('ok')\n", encoding="utf8")
            document = {
                "backend": "nvidia",
                "device": "0",
                "device_python": sys.executable,
                "native_harness": str(harness),
                "reference_kind": "native_pytorch",
            }
            self.assertEqual(core.validate_environment(document), "nvidia")
            with self.assertRaises(core.KdaError):
                core.validate_environment(dict(document, reference_kind="cann"))
            with self.assertRaises(core.KdaError):
                core.validate_environment({key: value for key, value in document.items()
                                           if key != "native_harness"})

    def test_dcu_environment_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            harness = Path(temp) / "harness.py"
            harness.write_text("print('ok')\n", encoding="utf8")
            document = {
                "backend": "dcu",
                "device": "0",
                "device_python": sys.executable,
                "native_harness": str(harness),
                "reference_kind": "dcu_native_pytorch",
            }
            self.assertEqual(core.validate_environment(document), "dcu")
            self.assertEqual(core.required_environment(document), core.DCU_ENVIRONMENT)
            with self.assertRaises(core.KdaError):
                core.validate_environment(dict(document, reference_kind="native_pytorch"))
            with self.assertRaises(core.KdaError):
                core.validate_environment(dict(document, backend="tpu"))
            with self.assertRaises(core.KdaError):
                core.validate_environment({key: value for key, value in document.items()
                                           if key != "native_harness"})
            check = core.device_check(document)
            self.assertEqual(check["backend"], "dcu")
            self.assertIn("kfd", check)
            self.assertIn("hint", check)

    def test_transport_environment_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            harness = Path(temp) / "harness.py"
            harness.write_text("print('ok')\n", encoding="utf8")
            document = {
                "backend": "nvidia",
                "device": "0",
                "device_python": sys.executable,
                "native_harness": str(harness),
                "reference_kind": "native_pytorch",
                "transport": {
                    "ssh_host": "gpu-host",
                    "container": "cuda-env",
                    "remote_root": "/srv/hgkda",
                    "device_python": "/opt/venv/bin/python",
                },
            }
            self.assertEqual(core.validate_environment(document), "nvidia")
            bad = dict(document, transport=dict(document["transport"], ssh_host=""))
            with self.assertRaises(core.KdaError):
                core.validate_environment(bad)
            bad = dict(document, transport=dict(document["transport"], remote_root="relative/path"))
            with self.assertRaises(core.KdaError):
                core.validate_environment(bad)
            bad = dict(document, transport=dict(document["transport"], container_runtime="nerdctl"))
            with self.assertRaises(core.KdaError):
                core.validate_environment(bad)
            bad = dict(document, transport=dict(document["transport"], unexpected=True))
            with self.assertRaises(core.KdaError):
                core.validate_environment(bad)

    def test_remote_device_check_probes_ssh_and_container(self):
        document = {
            "backend": "nvidia", "device": "0",
            "transport": {
                "ssh_host": "gpu-host", "container": "cuda-env",
                "remote_root": "/srv/hgkda", "device_python": "/opt/venv/bin/python",
            },
        }
        calls = []

        def probe(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch.object(core.subprocess, "run", side_effect=probe):
            result = core.device_check(document)
        self.assertTrue(result["ok"])
        self.assertEqual(result["scope"], "remote")
        self.assertEqual(len(calls), 2)
        self.assertIn("ssh", calls[0][0])
        self.assertIn("true", calls[0][-1])
        self.assertIn("docker exec", calls[1][-1])
        self.assertIn("cuda-env", calls[1][-1])

        with patch.object(
                core.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 255, b"", b"Permission denied")):
            failed = core.device_check(document)
        self.assertFalse(failed["ok"])
        self.assertIn("SSH", failed["hint"])

    def test_runs_root_default(self):
        saved = {key: os.environ.get(key) for key in ("KDA_RUNS_ROOT", "KDA_HOME")}
        with tempfile.TemporaryDirectory() as temp:
            os.environ.pop("KDA_RUNS_ROOT", None)
            os.environ["KDA_HOME"] = str(Path(temp) / "state")
            try:
                core.configure(runs_root=temp)
                self.assertEqual(core.default_runs_root(), Path(temp))
                other = Path(temp) / "other"
                other.mkdir()
                os.environ["KDA_RUNS_ROOT"] = str(other)
                self.assertEqual(core.default_runs_root(), other)
            finally:
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_nvidia_ascend_actions_are_blocked(self):
        saved = os.environ.get("KDA_RUNS_ROOT")
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "nvidia-run"
            run.mkdir()
            write(run / "config.json", {
                "operator": "demo", "run_directory": str(run), "backend": "nvidia",
                "reference_kind": "native_pytorch",
            })
            os.environ["KDA_RUNS_ROOT"] = temp
            try:
                result = core.run_action(run_reference=str(run), action="pair")
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["backend"], "nvidia")
                self.assertIn("ncu", result["reason"])
            finally:
                if saved is None:
                    os.environ.pop("KDA_RUNS_ROOT", None)
                else:
                    os.environ["KDA_RUNS_ROOT"] = saved

    def test_dcu_ascend_actions_are_blocked(self):
        saved = os.environ.get("KDA_RUNS_ROOT")
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "dcu-run"
            run.mkdir()
            write(run / "config.json", {
                "operator": "demo", "run_directory": str(run), "backend": "dcu",
                "reference_kind": "dcu_native_pytorch",
            })
            os.environ["KDA_RUNS_ROOT"] = temp
            try:
                for action in ("pair", "simulate"):
                    result = core.run_action(run_reference=str(run), action=action)
                    self.assertEqual(result["status"], "blocked")
                    self.assertEqual(result["backend"], "dcu")
                    self.assertIn("rocprof", result["reason"])
            finally:
                if saved is None:
                    os.environ.pop("KDA_RUNS_ROOT", None)
                else:
                    os.environ["KDA_RUNS_ROOT"] = saved

    def test_generic_task_mode_end_to_end(self):
        saved = {key: os.environ.get(key) for key in
                 ("KDA_HOME", "KDA_RUNS_ROOT", "HGKDA_DISTRIBUTION", "KDA_PLUGIN_ROOT")}
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            task_dir = root / "task"
            task_dir.mkdir()
            (task_dir / "starter.py").write_text(
                "def run(A):\n    return A\n", encoding="utf8")
            (task_dir / ".env").write_text("SECRET=do-not-copy\n", encoding="utf8")
            (task_dir / "eval.py").write_text(
                "import hashlib, json, sys\n"
                "from pathlib import Path\n"
                "action = sys.argv[1]\n"
                "source = Path(sys.argv[sys.argv.index('--source') + 1])\n"
                "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
                "output.mkdir(parents=True, exist_ok=True)\n"
                "digest = hashlib.sha256(source.read_bytes()).hexdigest()\n"
                "if action == 'preflight':\n"
                "    (output / 'preflight.json').write_text(json.dumps({"
                "'status': 'passed', 'source_sha256': digest, 'passed': 2, 'total': 2}))\n"
                "else:\n"
                "    (output / 'result.json').write_text(json.dumps({"
                "'status': 'PASSED', 'full_passed': True, 'score': 1.25, "
                "'source_sha256': digest, 'cases': [{'case': 'c1', 'speedup': 1.25}]}))\n",
                encoding="utf8")
            write(task_dir / "task.json", {
                "schema": "hgkda.task/v1",
                "operator": "demo_task",
                "source": "starter.py",
                "gate": "none",
                "reference": {"kind": "pytorch", "path": "reference.py"},
                "preflight": {
                    "command": [sys.executable, "eval.py", "preflight",
                                "--source", "{source}", "--output", "{output}"],
                    "result": "preflight.json",
                },
                "evaluate": {
                    "command": [sys.executable, "eval.py", "evaluate",
                                "--source", "{source}", "--output", "{output}"],
                    "result": "result.json",
                    "formal_cases": 1,
                },
                "baseline": {"score": 1.0, "label": "reference", "reference_kind": "pytorch"},
            })
            os.environ["KDA_HOME"] = str(root / "state")
            os.environ["KDA_RUNS_ROOT"] = str(root / "runs")
            os.environ.pop("HGKDA_DISTRIBUTION", None)
            os.environ.pop("HGKDA_ROOT", None)
            os.environ["KDA_PLUGIN_ROOT"] = str(root / "plugin")
            os.chdir(root)
            try:
                with self.assertRaises(core.KdaError):
                    core.prepare_task_run(task_dir)
                with self.assertRaises(core.KdaError):
                    core.prepare_task_run(task_dir, run_directory=str(task_dir / "inside"), trusted=True)
                prepared = mcp.call_tool("kda_start", {"task": str(task_dir), "trusted": True})
                run = prepared["run"]
                self.assertEqual(run["mode"], "task")
                self.assertFalse((Path(run["run_directory"]) / "task-snapshot" / ".env").exists())
                review = core.record_review(
                    run_reference=run["id"], reviewer="test", review_note="all paths reviewed",
                    all_branches_reviewed=True, dependencies_reviewed=True)
                self.assertEqual(review["status"], "reviewed")
                context = core.run_action(run_reference=run["id"], action="context")
                self.assertEqual(context["status"], "completed")
                preflight = core.run_action(run_reference=run["id"], action="preflight")
                self.assertEqual(preflight["status"], "completed")
                self.assertEqual(preflight["parsed"]["status"], "passed")
                evaluate = core.run_action(run_reference=run["id"], action="evaluate")
                self.assertEqual(evaluate["status"], "completed")
                self.assertEqual(evaluate["parsed"]["score"], 1.25)
                self.assertTrue(evaluate["parsed"]["accepted"])
                state = core.state_summary(run["id"])
                self.assertEqual(state["run"]["backend"], "generic")
                self.assertEqual(state["summary"]["best"]["score"], 1.25)
                history = core.operator_history("demo_task")
                self.assertEqual(history["baseline"]["score"], 1.0)
                self.assertEqual(len(history["points"]), 1)
                self.assertEqual(history["points"][0]["reference_kind"], "pytorch")
                rows = core.operator_rows(core.resolve_distribution())
                self.assertIn("demo_task", {row["operator"] for row in rows})
                doctor = core.doctor()
                self.assertEqual(doctor["status"], "ready")
                self.assertEqual(doctor["mode"], "task")
            finally:
                dashboard.stop()
                os.chdir(cwd)
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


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

    def test_version_sync(self):
        result = subprocess.run(
            [sys.executable, str(PLUGIN / "scripts/check_versions.py")],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("plugin version:", result.stdout)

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
        self.assertEqual(payload["mcp"]["cwd"], str(Path.home()))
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

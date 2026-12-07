"""HG-KDA harness plug-in 的控制核心。

只使用 Python 标准库。核心负责三件事：
1. 把显式 hgkda runtime 动作包装成稳定、可审计的 JSON 结果；
2. 从运行目录读取 trace、正式评测和决策记录，生成流程与优化历史视图；
3. 管理本地 dashboard 与无头 harness 作业。

候选源码始终由调用方模型生成；本模块不生成、改写或修补目标算子实现。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "kda.plugin/v1"
PLUGIN_VERSION = "0.3.2"
REQUIRED_ENVIRONMENT = ("container", "device", "device_python", "sdk", "lock", "kgs_server")
CORE_ACTIONS = {"context", "pair", "simulate", "preflight", "evaluate", "generate"}
LONG_ACTIONS = {"generate", "evaluate", "upstream-test", "simulate", "capture-compiled"}
ACTION_LABELS = {
    "context": "整理上下文",
    "pair": "成对采集",
    "simulate": "模拟器采集",
    "preflight": "设备预检",
    "evaluate": "KGS 完整评测",
    "generate": "模型生成",
    "decision": "修改前决策",
    "review": "源码审查",
    "prepare": "准备运行",
    "compare-ir": "编译产物对比",
    "profile-host": "宿主 profiling",
    "probe-timing": "计时探针",
    "probe-cache": "缓存探针",
    "runtime-api": "运行时接口",
    "capture-compiled": "采集编译产物",
    "upstream-test": "FlagGems 原生验收",
}
DECISION_CATEGORIES = {
    "paired_profiling", "simulator", "source_ir", "roofline", "knowledge",
    "evaluation", "probe", "other",
}
DECISION_ROLES = {"trigger", "disambiguation", "mechanism", "background"}
EVIDENCE_LABELS = {
    "paired_profiling": "成对 profiling",
    "simulator": "模拟器",
    "source_ir": "源码/IR",
    "roofline": "Roofline",
    "knowledge": "知识库",
    "evaluation": "正式评测",
    "probe": "专项探针",
    "other": "其他",
}
STAGE_LABELS = {
    "prepared": "准备",
    "context": "证据上下文",
    "baseline": "基线采集",
    "design": "候选设计",
    "review": "源码审查",
    "preflight": "设备预检",
    "evaluate": "完整评测",
    "feedback": "性能反馈",
}
HEX64 = re.compile(r"^[0-9a-f]{64}$")
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


class KdaError(RuntimeError):
    """可返回给模型的明确失败，不携带未分类的宿主异常。"""


# ---------------------------------------------------------------- 基础工具


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def iso_mtime(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    except OSError:
        return None


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return default


def atomic_write(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + secrets.token_hex(8) + ".partial")
    try:
        temporary.write_bytes(data)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path: Path, value: Any, *, mode: int = 0o600) -> None:
    atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf8"), mode=mode)


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_file(path: Path) -> str | None:
    try:
        return sha256_bytes(Path(path).read_bytes())
    except OSError:
        return None


def short_sha(value: str | None, length: int = 12) -> str | None:
    return value[:length] if value else None


def safe_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")
    return cleaned[:64] or "run"


def shell_tail(text: str, limit: int = 4000) -> str:
    text = text or ""
    return text[-limit:]


def parse_json_tail(text: str) -> Any:
    """解析命令输出：优先整段 JSON，其次最后一行 JSON。"""
    raw = (text or "").strip()
    if raw:
        try:
            return json.loads(raw)
        except ValueError:
            pass
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


def find_plugin_root() -> Path:
    explicit = os.environ.get("KDA_PLUGIN_ROOT") or os.environ.get("CLAUDE_PLUGIN_ROOT")
    if explicit:
        return Path(explicit).expanduser().resolve()
    return Path(__file__).resolve().parent.parent


def state_home() -> Path:
    value = os.environ.get("KDA_HOME")
    root = Path(value).expanduser() if value else Path.home() / ".local/share/hgkda-kernel-design"
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def resolve_distribution(explicit: str | None = None) -> Path | None:
    """定位包含 hgkda 包与 operators 目录的分发根。"""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get("HGKDA_DISTRIBUTION") or os.environ.get("HGKDA_ROOT")
    if env:
        candidates.append(Path(env).expanduser())
    seed = [find_plugin_root(), Path.cwd()]
    for start in seed:
        try:
            start = start.resolve()
        except OSError:
            continue
        candidates.extend([start, *start.parents])
    seen: set[str] = set()
    for candidate in candidates:
        try:
            candidate = candidate.resolve()
        except OSError:
            continue
        if str(candidate) in seen:
            continue
        seen.add(str(candidate))
        if (candidate / "hgkda/src/hgkda/__init__.py").is_file() and (candidate / "operators/index.json").is_file():
            return candidate
    return None


def log_line(message: str) -> None:
    root = state_home() / "logs"
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"plugin-{os.getpid()}.log"
    try:
        with path.open("a", encoding="utf8") as handle:
            handle.write(f"{utcnow()} {message}\n")
    except OSError:
        pass


# ---------------------------------------------------------------- 运行登记表


def registry_path() -> Path:
    return state_home() / "runs.json"


def _locked_registry_update(mutator):
    path = registry_path()
    lock = state_home() / "runs.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as handle:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        registry = read_json(path, default={}) or {}
        runs = registry.get("runs") or []
        result = mutator(runs)
        write_json(path, {"schema": "kda.registry/v1", "runs": runs})
        return result


def load_registry() -> list[dict]:
    registry = read_json(registry_path(), default={}) or {}
    runs = registry.get("runs") or []
    return [row for row in runs if isinstance(row, dict)]


def register_run(entry: dict) -> dict:
    def mutate(runs: list[dict]) -> dict:
        directory = str(Path(entry["run_directory"]).resolve())
        runs[:] = [row for row in runs if str(Path(row.get("run_directory", "")).resolve()) != directory]
        runs.append(entry)
        return entry
    return _locked_registry_update(mutate)


def remove_run(run_id: str) -> bool:
    def mutate(runs: list[dict]) -> bool:
        before = len(runs)
        runs[:] = [row for row in runs if row.get("id") != run_id]
        return len(runs) != before
    return _locked_registry_update(mutate)


def latest_run(operator: str | None = None) -> dict | None:
    rows = [row for row in load_registry() if not operator or row.get("operator") == operator]
    rows.sort(key=lambda row: row.get("created_at") or "", reverse=True)
    return rows[0] if rows else None


def entry_distribution(entry: dict, distribution: Path | None = None) -> Path | None:
    if distribution is not None:
        return distribution
    if entry.get("distribution"):
        return Path(entry["distribution"]).expanduser()
    return resolve_distribution()


def resolve_run(reference: str | None = None) -> dict:
    """按 id、目录或 latest 解析运行；拒绝未登记且不在默认运行根的目录。"""
    rows = load_registry()
    if reference:
        expanded = Path(reference).expanduser()
        if expanded.exists() and (expanded / "config.json").is_file():
            directory = expanded.resolve()
            for row in rows:
                if Path(row.get("run_directory", "")).resolve() == directory:
                    return row
            allowed = [state_home() / "runs"]
            env_root = os.environ.get("KDA_RUNS_ROOT")
            if env_root:
                allowed.append(Path(env_root).expanduser())
            if os.environ.get("KDA_ALLOW_ANY_RUN") == "1" or any(
                directory == root.resolve() or directory.is_relative_to(root.resolve()) for root in allowed
            ):
                return synthetic_entry(directory)
            raise KdaError("该运行目录未登记；先用 kda_start 注册，或设置 KDA_ALLOW_ANY_RUN=1 仅用于受信任的本地目录")
        for row in rows:
            if row.get("id") == reference or Path(row.get("run_directory", "")).name == reference:
                return row
        raise KdaError(f"未找到运行：{reference}")
    row = latest_run()
    if not row:
        raise KdaError("尚无运行；先调用 kda_start")
    return row


def synthetic_entry(directory: Path) -> dict:
    config = read_json(directory / "config.json", default={}) or {}
    return {
        "id": directory.name,
        "operator": config.get("operator") or config.get("job", {}).get("operator"),
        "run_directory": str(directory),
        "created_at": iso_mtime(directory / "config.json") or utcnow(),
        "policy": config.get("optimization_policy", "performance_first"),
    }


# ---------------------------------------------------------------- 算子与交付


def operators_root(distribution: Path | None) -> Path | None:
    if not distribution:
        return None
    root = distribution / "operators"
    return root if root.is_dir() else None


def operator_index(distribution: Path | None) -> dict:
    root = operators_root(distribution)
    if not root:
        return {"schema": "hgkda.deliveries/v1", "rows": []}
    value = read_json(root / "index.json", default={"schema": "hgkda.deliveries/v1", "rows": []}) or {}
    if not isinstance(value.get("rows"), list):
        value["rows"] = []
    return value


def operator_rows(distribution: Path | None) -> list[dict]:
    rows = []
    for row in operator_index(distribution).get("rows", []):
        if not isinstance(row, dict):
            continue
        rows.append({
            "operator": row.get("operator"),
            "scope": row.get("scope"),
            "group": row.get("group"),
            "order": row.get("order"),
            "status": row.get("status"),
            "accepted": bool(row.get("accepted")),
            "cann_score": row.get("cann_score"),
            "manifest": row.get("manifest"),
            "source": row.get("source"),
        })
    return rows


def operator_detail(distribution: Path | None, name: str) -> dict:
    root = operators_root(distribution)
    if not root:
        raise KdaError("未找到 operators 目录；设置 HGKDA_DISTRIBUTION")
    if not SAFE_NAME.match(name or ""):
        raise KdaError("算子名只允许字母、数字、点、下划线和连字符")
    directory = (root / name).resolve()
    if not directory.is_relative_to(root.resolve()) or not directory.is_dir():
        raise KdaError(f"未知算子：{name}")
    row = next((item for item in operator_rows(distribution) if item.get("operator") == name), None)
    manifest = read_json(directory / "manifest.json", default={}) or {}
    readme = directory / "README.md"
    selected = manifest.get("selected") or {}
    source = None
    if selected.get("path"):
        candidate = (root.parent / selected["path"]).resolve()
        source = {
            "path": str(candidate),
            "sha256": sha256_file(candidate),
            "matches_manifest": sha256_file(candidate) == selected.get("sha256"),
        }
    summary = ""
    if readme.is_file():
        summary = readme.read_text(encoding="utf8", errors="replace")[:6000]
    registered = [item for item in load_registry() if item.get("operator") == name]
    return {
        "operator": name,
        "directory": str(directory),
        "index": row,
        "manifest": {
            "operator": manifest.get("operator"),
            "reference_kind": manifest.get("reference_kind"),
            "formal_cases": manifest.get("formal_cases"),
            "selected": selected,
            "checks": sorted((manifest.get("checks") or {}).keys()),
            "special_checks": sorted((manifest.get("special_checks") or {}).keys()),
        },
        "source": source,
        "readme": summary,
        "runs": [
            {"id": item.get("id"), "run_directory": item.get("run_directory"), "created_at": item.get("created_at")}
            for item in registered
        ],
    }


# ---------------------------------------------------------------- hgkda 调用


def hgkda_env(distribution: Path | None) -> dict:
    env = dict(os.environ)
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if distribution:
        source = distribution / "hgkda/src"
        if (source / "hgkda/__init__.py").is_file():
            existing = env.get("PYTHONPATH")
            env["PYTHONPATH"] = str(source) + (os.pathsep + existing if existing else "")
    return env


def hgkda_python() -> str:
    return os.environ.get("HGKDA_PYTHON") or sys.executable


def hgkda_argv(distribution: Path | None, arguments: Iterable[Any]) -> list[str]:
    return [hgkda_python(), "-X", "utf8", "-m", "hgkda.runtime", *map(str, arguments)]


def execute(
    argv: list[str],
    *,
    distribution: Path | None,
    cwd: Path | None = None,
    timeout: int = 600,
    env_extra: dict | None = None,
) -> dict:
    env = hgkda_env(distribution)
    if env_extra:
        env.update({str(key): str(value) for key, value in env_extra.items()})
    started = time.monotonic()
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf8",
            errors="replace",
            timeout=timeout,
        )
        return {
            "command": argv,
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "parsed": parse_json_tail(completed.stdout),
            "seconds": round(time.monotonic() - started, 3),
        }
    except subprocess.TimeoutExpired as error:
        return {
            "command": argv,
            "returncode": None,
            "timeout": True,
            "stdout": (error.stdout or "") if isinstance(error.stdout, str) else "",
            "stderr": (error.stderr or "") if isinstance(error.stderr, str) else "",
            "parsed": None,
            "seconds": round(time.monotonic() - started, 3),
            "error": f"命令超过 {timeout} 秒未返回；已保存当前输出，恢复时先检查现场",
        }


def hgkda_import_probe(distribution: Path | None, interpreter: str | None = None) -> dict:
    python = interpreter or hgkda_python()
    argv = [python, "-c", "import hgkda,json;print(json.dumps({'version':getattr(hgkda,'__version__','unknown'),'path':hgkda.__file__}))"]
    result = execute(argv, distribution=distribution, timeout=20)
    ok = result["returncode"] == 0 and isinstance(result.get("parsed"), dict)
    return {
        "ok": ok,
        "interpreter": python,
        "module": (result.get("parsed") or {}).get("path"),
        "version": (result.get("parsed") or {}).get("version"),
        "error": None if ok else shell_tail(result.get("stderr") or result.get("stdout") or ""),
    }


def environment_document(path: str | Path | dict | None, distribution: Path | None) -> tuple[dict, Path | None]:
    if isinstance(path, dict):
        document = dict(path)
        target = state_home() / "environments" / (sha256_bytes(json.dumps(document, sort_keys=True).encode()) [:16] + ".json")
        write_json(target, document)
        return document, target
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    env = os.environ.get("HGKDA_ENVIRONMENT")
    if env:
        candidates.append(Path(env).expanduser())
    if distribution:
        candidates.append(distribution / "environment.json")
    candidates.append(state_home() / "environment.json")
    for candidate in candidates:
        if candidate.is_file():
            document = read_json(candidate, default=None)
            if isinstance(document, dict):
                return document, candidate.resolve()
            raise KdaError(f"环境文件不是 JSON 对象：{candidate}")
    if not candidates:
        raise KdaError("缺少设备环境；提供 environment 路径或对象，或设置 HGKDA_ENVIRONMENT")
    raise KdaError("未找到设备环境文件；已尝试：" + ", ".join(str(item) for item in candidates))


# ---------------------------------------------------------------- 准备运行


def prepare_run(
    *,
    operator: str,
    distribution: Path | None = None,
    environment: str | Path | dict | None = None,
    run_directory: str | None = None,
    optimization_policy: str = "performance_first",
    threshold: float | None = None,
    label: str | None = None,
) -> dict:
    distribution = distribution or resolve_distribution()
    if not distribution:
        raise KdaError("未定位分发根；设置 HGKDA_DISTRIBUTION 指向包含 hgkda 与 operators 的目录")
    if not SAFE_NAME.match(operator or ""):
        raise KdaError("算子名只允许字母、数字、点、下划线和连字符")
    operator_directory = distribution / "operators" / operator
    if not (operator_directory / "manifest.json").is_file():
        raise KdaError(f"算子交付不存在：{operator_directory}")
    document, environment_path = environment_document(environment, distribution)
    missing = [key for key in REQUIRED_ENVIRONMENT if key not in document]
    if missing:
        raise KdaError("环境文件缺少字段：" + ", ".join(missing))
    policy = optimization_policy if optimization_policy in {"performance_first", "target_only"} else "performance_first"
    run_id = f"{safe_name(operator)}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    target = Path(run_directory).expanduser().resolve() if run_directory else state_home() / "runs" / run_id
    if target.is_relative_to(distribution):
        raise KdaError("运行目录必须位于分发仓库之外；活动运行、缓存和证据不写入冻结源码树")
    if target.exists():
        raise KdaError(f"运行目录已存在：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    argv = hgkda_argv(distribution, [
        "prepare",
        "--operator-directory", operator_directory,
        "--package", distribution / "hgkda",
        "--environment", environment_path,
        "--run-directory", target,
    ])
    result = execute(argv, distribution=distribution, cwd=distribution, timeout=600)
    if result["returncode"] != 0:
        raise KdaError("prepare 失败：" + shell_tail(result.get("stderr") or result.get("stdout") or "无输出"))
    config_path = target / "config.json"
    config = read_json(config_path, default={}) or {}
    config["optimization_policy"] = policy
    if threshold is not None:
        config["threshold"] = float(threshold)
    config["harness_plugin"] = {"version": PLUGIN_VERSION, "distribution": str(distribution)}
    write_json(config_path, config, mode=0o644)
    write_json(target / "workspace/agent-config.json", dict(config, trace_round_id="host"), mode=0o644)
    source = target / "workspace/candidate.py"
    entry = {
        "id": run_id,
        "operator": operator,
        "run_directory": str(target),
        "created_at": utcnow(),
        "environment": str(environment_path),
        "policy": policy,
        "threshold": threshold,
        "label": label or operator,
        "distribution": str(distribution),
        "starter_sha256": sha256_file(source),
    }
    register_run(entry)
    dashboard = ensure_dashboard()
    return {
        "status": "prepared",
        "run": entry,
        "source_sha256": entry["starter_sha256"],
        "config": str(config_path),
        "workspace": str(target / "workspace"),
        "dashboard": dashboard,
    }


# ---------------------------------------------------------------- 显式动作


def _option_arguments(options: dict | None) -> list[str]:
    arguments: list[str] = []
    for raw_key, value in (options or {}).items():
        key = str(raw_key).lstrip("-").replace("_", "-")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,60}", key):
            raise KdaError(f"非法参数名：{raw_key}")
        if key in {"config", "source", "review"}:
            continue
        if value is None or value is False:
            continue
        if value is True:
            arguments.append("--" + key)
        elif isinstance(value, (list, tuple)):
            for item in value:
                arguments.extend(["--" + key, str(item)])
        else:
            arguments.extend(["--" + key, str(value)])
    return arguments


def ensure_agent_config(run: Path, round_id: str = "host") -> Path:
    path = run / "workspace/agent-config.json"
    config = read_json(run / "config.json", default={}) or {}
    config["trace_round_id"] = round_id
    write_json(path, config, mode=0o644)
    return path


def current_source(run: Path) -> Path:
    candidate = run / "workspace/candidate.py"
    if candidate.is_file():
        return candidate
    starter = run / "workspace/starter.py"
    if starter.is_file():
        return starter
    raise KdaError("运行目录缺少 workspace/candidate.py 与 workspace/starter.py")


def run_action(
    *,
    run_reference: str | None,
    action: str,
    options: dict | None = None,
    round_id: str = "host",
    timeout: int | None = None,
    distribution: Path | None = None,
) -> dict:
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    distribution = entry_distribution(entry, distribution)
    if not distribution:
        raise KdaError("未定位分发根；设置 HGKDA_DISTRIBUTION")
    action = (action or "").strip()
    if action not in CORE_ACTIONS:
        raise KdaError("插件只执行核心动作：" + ", ".join(sorted(CORE_ACTIONS)))
    options = dict(options or {})
    extra = _option_arguments(options)
    config_path = run / "config.json"
    if not config_path.is_file():
        raise KdaError(f"运行缺少 config.json：{run}")
    timeout = timeout or (3600 if action in LONG_ACTIONS else 1200)
    if action == "context":
        agent_config = ensure_agent_config(run, round_id)
        argv = hgkda_argv(distribution, ["context", "--config", agent_config])
        cwd = run / "workspace"
    elif action in {"pair", "preflight", "evaluate", "generate"}:
        if action == "generate":
            invocation = options.get("invocation") or round_id
            if not (run / "model-settings.json").is_file():
                raise KdaError("缺少 model-settings.json；插件默认用 kda_launch 启动无头 harness，而不是内置 claude 生成器")
            cleaned = {key: value for key, value in options.items()
                       if key not in {"invocation", "max_turns", "generation_timeout", "config"}}
            extra = _option_arguments(cleaned)
            if options.get("max_turns") is not None:
                extra += ["--max-turns", str(int(options["max_turns"]))]
            if options.get("generation_timeout") is not None:
                extra += ["--generation-timeout", str(int(options["generation_timeout"]))]
            argv = hgkda_argv(distribution, ["generate", "--config", config_path, "--invocation", invocation, *extra])
        else:
            source = current_source(run)
            digest = sha256_file(source)
            if action in {"pair", "preflight", "evaluate"} and not (run / "source-reviews" / (digest + ".json")).is_file():
                return {
                    "status": "blocked",
                    "action": action,
                    "source_sha256": digest,
                    "reason": "当前源码缺少逐路径审查记录；先调用 kda_record(kind=review) 写入审查，再执行设备动作",
                    "run": entry,
                }
            argv = hgkda_argv(distribution, [action, "--config", config_path, *extra])
        cwd = run
    else:
        argv = hgkda_argv(distribution, ["simulate", "--config", config_path, *extra])
        cwd = run
    result = execute(argv, distribution=distribution, cwd=cwd, timeout=timeout)
    state = read_json(run / "controller-state.json", default={}) or {}
    return {
        "status": "completed" if result.get("returncode") == 0 else ("timeout" if result.get("timeout") else "failed"),
        "action": action,
        "label": ACTION_LABELS.get(action, action),
        "returncode": result.get("returncode"),
        "seconds": result.get("seconds"),
        "parsed": result.get("parsed"),
        "stdout_tail": shell_tail(result.get("stdout") or ""),
        "stderr_tail": shell_tail(result.get("stderr") or ""),
        "controller_state": state.get("status"),
        "run": entry,
        "dashboard": ensure_dashboard(),
    }


# ---------------------------------------------------------------- 决策与审查


def record_decision(
    *,
    run_reference: str | None,
    hypothesis: str,
    change: str,
    expected: str,
    validation: str,
    evidence: list[dict] | None = None,
    alternatives: list[str] | None = None,
    discriminating_observation: str = "",
    unknown: list[str] | None = None,
    round_id: str = "host",
    distribution: Path | None = None,
) -> dict:
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    distribution = entry_distribution(entry, distribution)
    if not distribution:
        raise KdaError("未定位分发根")
    source = current_source(run)
    digest = sha256_file(source)
    for name, value in {"hypothesis": hypothesis, "change": change, "expected": expected, "validation": validation}.items():
        if not isinstance(value, str) or not value.strip():
            raise KdaError(f"决策字段 {name} 不能为空")
    normalized = []
    for item in evidence or []:
        if not isinstance(item, dict) or not item.get("path"):
            raise KdaError("每条证据需要 path")
        category = item.get("category")
        role = item.get("role")
        if category not in DECISION_CATEGORIES:
            raise KdaError("证据 category 必须是：" + ", ".join(sorted(DECISION_CATEGORIES)))
        if role not in DECISION_ROLES:
            raise KdaError("证据 role 必须是：" + ", ".join(sorted(DECISION_ROLES)))
        normalized.append({
            "path": item["path"],
            "category": category,
            "role": role,
            "finding": str(item.get("finding", "")),
            **({"source_sha256": item["source_sha256"]} if item.get("source_sha256") else {}),
            **({"sha256": item["sha256"]} if item.get("sha256") else {}),
        })
    document = {
        "schema_version": "hgkda.diagnosis/v1",
        "source_sha256": digest,
        "evidence": normalized,
        "hypothesis": hypothesis.strip(),
        "alternatives": [str(item) for item in (alternatives or [])],
        "discriminating_observation": discriminating_observation,
        "change": change.strip(),
        "expected": expected.strip(),
        "validation": validation.strip(),
        "unknown": [str(item) for item in (unknown or [])],
    }
    write_json(run / "workspace/diagnosis.json", document, mode=0o644)
    agent_config = ensure_agent_config(run, round_id)
    argv = hgkda_argv(distribution, ["decision", "--config", agent_config, "--record", "diagnosis.json"])
    result = execute(argv, distribution=distribution, cwd=run / "workspace", timeout=120)
    if result["returncode"] != 0:
        raise KdaError("决策登记失败：" + shell_tail(result.get("stderr") or result.get("stdout") or "无输出"))
    return {
        "status": "recorded",
        "source_sha256": digest,
        "decision": result.get("parsed"),
        "run": entry,
    }


def record_review(
    *,
    run_reference: str | None,
    reviewer: str,
    review_note: str,
    method: str = "",
    all_branches_reviewed: bool = False,
    dependencies_reviewed: bool = False,
    reviewed_host_bridges: list[dict] | None = None,
    source_sha256: str | None = None,
    distribution: Path | None = None,
) -> dict:
    """登记逐路径只读审查；必须先通过 hgkda 静态筛查。"""
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    distribution = entry_distribution(entry, distribution)
    if not distribution:
        raise KdaError("未定位分发根")
    source = current_source(run)
    digest = sha256_file(source)
    if source_sha256 and source_sha256 != digest:
        raise KdaError("审查绑定的源码不是当前候选；重新读取当前源码后再登记")
    if not reviewer.strip() or not review_note.strip():
        raise KdaError("reviewer 与 review_note 必须描述实际审查人与范围")
    if not all_branches_reviewed or not dependencies_reviewed:
        raise KdaError("必须完成全部调用路径与依赖审查；不能以静态筛查替代")
    gate_argv = [hgkda_python(), "-X", "utf8", "-m", "hgkda", "gate", "--source", source]
    gate = execute(gate_argv, distribution=distribution, cwd=run, timeout=60)
    envelope = gate.get("parsed") if isinstance(gate.get("parsed"), dict) else None
    inspection = (envelope or {}).get("result") if isinstance(envelope, dict) else None
    if gate["returncode"] != 0 or not inspection:
        raise KdaError("静态筛查失败：" + shell_tail(gate.get("stderr") or gate.get("stdout") or "无输出"))
    if not inspection.get("static_passed"):
        raise KdaError("静态筛查存在待处理风险：" + json.dumps(inspection.get("issues"), ensure_ascii=False))
    config = read_json(run / "config.json", default={}) or {}
    document = {
        "operator": entry.get("operator") or config.get("operator"),
        "source": str(source),
        "source_sha256": digest,
        "status": "reviewed_strict_triton",
        "all_branches_reviewed": True,
        "dependencies_reviewed": True,
        "method": method,
        "review_note": review_note,
        "reviewer": reviewer,
        "attribution": "审查由调用模型逐路径完成；本插件只保存身份并执行静态筛查",
        "storage_rewrite": False,
        "helper_sha256": None,
        "origin": str(source),
        "origin_sha256": digest,
        "reviewed_host_bridges": reviewed_host_bridges or [],
        "static_inspection": inspection,
    }
    target = run / "source-reviews" / (digest + ".json")
    write_json(target, document, mode=0o644)
    return {
        "status": "reviewed",
        "source_sha256": digest,
        "path": str(target),
        "static_inspection": {
            "static_passed": inspection.get("static_passed"),
            "triton_kernels": inspection.get("triton_kernels"),
            "issues": inspection.get("issues"),
        },
        "run": entry,
    }


# ---------------------------------------------------------------- 无头 harness 作业


def jobs_path() -> Path:
    return state_home() / "jobs.json"


def load_jobs() -> list[dict]:
    value = read_json(jobs_path(), default={}) or {}
    return [row for row in (value.get("jobs") or []) if isinstance(row, dict)]


def save_jobs(rows: list[dict]) -> None:
    write_json(jobs_path(), {"schema": "kda.jobs/v1", "jobs": rows[-200:]})


def reap_child(pid: int | None) -> None:
    """Reap a direct child without blocking; harmless for unknown or foreign PIDs."""
    if os.name == "nt" or not pid:
        return
    try:
        os.waitpid(int(pid), os.WNOHANG)
    except (ChildProcessError, OSError):
        pass


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) terminates a Windows process; query the exit code instead.
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        state = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf8", errors="replace").split()
        if len(state) > 2 and state[2] == "Z":
            return False
    except OSError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def active_job(run_id: str) -> dict | None:
    for job in load_jobs():
        if job.get("run_id") != run_id:
            continue
        if job.get("status") == "running" and pid_alive(job.get("pid")) and not Path(job.get("exit_file", "")).exists():
            return job
    return None


def launch_prompt(entry: dict, run: Path, extra: str | None) -> str:
    operator = entry.get("operator")
    prompt = f"""你是 HG-KDA kernel design 子代理，在 DeepSeek harness（omp/dsh）中工作。
运行目录：{run}
算子：{operator}
工作区：{run / 'workspace'}

开始前读取 skill://kernel-design；若 skill 未加载，直接读取 {find_plugin_root() / 'skills/kernel-design/SKILL.md'}。
按其中流程使用 mcp__hgkda__kda_* 工具；若工具不可用，使用
"{sys.executable or ('python' if os.name == 'nt' else 'python3')}" {find_plugin_root() / 'server/kda_cli.py'} <action> --run {entry.get('id')}。
先调用 kda_status 确认当前阶段，再按需调用 kda_operators（读取算子交付、合同与既有成绩）、
kda_advance（context/pair/simulate/preflight/evaluate）和 kda_history（历史性能点）。

必须遵守：
1. 只在工作区内读写 candidate.py、diagnosis.json 及 hgkda 工具生成的文件；不读取其他实验目录或历史最佳源码。
2. 每次修改候选前，用 kda_record(kind=decision) 登记当前源码 SHA、实际引用证据、机制假设、改法、预期与验证方式。
3. 修改后逐路径只读审查全部调用路径与依赖，再用 kda_record(kind=review) 登记；静态筛查不能替代审查。
4. 只有绑定当前源码的正式 KGS 评测和补测才能作为性能结论；预检、通过静态筛查和局部测试都不等于达标。
5. 严格 Triton：设备计算、搬运、布局转换与回退全部使用 Triton；CANN/Ascend C 仅作参考。
6. 性能优先：不以验收阈值、默认轮数、耗时或成本结束搜索；短期无收益时换假设、分块或优化层次，保留已验证最佳。
7. 每次交接评测是阶段边界，不是任务结束；收到 kda_advance(evaluate) 结果后继续依据逐 case 损失优化。
8. 缺失采集或证据保留为未知；不虚构模拟器、IR 或性能数据。候选源码由你生成，插件与宿主不代写目标实现。

每轮结束前输出：当前源码 SHA、机制、预检结果、正式评测结果（若有）、下一步行动。"""
    if extra:
        prompt += "\n\n本轮附加要求：\n" + extra.strip()
    return prompt


def launch_design(
    *,
    run_reference: str | None,
    extra_prompt: str | None = None,
    model: str | None = None,
    max_time: str | None = None,
    approval_mode: str = "yolo",
    distribution: Path | None = None,
) -> dict:
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    running = active_job(entry["id"])
    if running:
        raise KdaError(f"该运行已有无头作业在运行：{running.get('id')}；先查询 kda_job 或停止")
    harness = os.environ.get("KDA_HARNESS_BIN") or "omp"
    binary = shutil.which(harness)
    if not binary:
        raise KdaError(f"未找到 harness 可执行文件：{harness}；设置 KDA_HARNESS_BIN")
    launch_prefix = [binary]
    if os.name == "nt" and Path(binary).suffix.lower() in {".cmd", ".bat"}:
        launch_prefix = ["cmd.exe", "/c", binary]
    plugin_root = find_plugin_root()
    prompt = launch_prompt(entry, run, extra_prompt)
    job_id = f"job-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    job_dir = run / "kda/jobs"
    job_dir.mkdir(parents=True, exist_ok=True)
    log_path = job_dir / (job_id + ".log")
    exit_path = job_dir / (job_id + ".exit")
    argv = [
        *launch_prefix, "-p", "--mode", "json",
        "--cwd", str(run / "workspace"),
        "--add-dir", str(plugin_root),
        "--plugin-dir", str(plugin_root),
        "--no-session",
        "--approval-mode", approval_mode,
    ]
    if model:
        argv += ["--model", model]
    if max_time:
        argv += ["--max-time", max_time]
    argv.append(prompt)
    watcher = (
        "import subprocess, sys\n"
        "code = subprocess.call(sys.argv[2:])\n"
        "open(sys.argv[1], 'w', encoding='utf8').write(str(code))\n"
    )
    launch = [sys.executable, "-c", watcher, str(exit_path), *argv]
    env = dict(os.environ)
    env.update({
        "KDA_HOME": str(state_home()),
        "KDA_PLUGIN_ROOT": str(plugin_root),
        "KDA_RUN": entry["id"],
        "KDA_LAUNCHED": "1",
    })
    if entry.get("distribution"):
        env["HGKDA_DISTRIBUTION"] = entry["distribution"]
    if entry.get("environment"):
        env["HGKDA_ENVIRONMENT"] = entry["environment"]
    detach = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    log_handle = log_path.open("ab")
    try:
        process = subprocess.Popen(
            launch,
            cwd=str(run / "workspace"),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            **detach,
        )
    finally:
        log_handle.close()
    job = {
        "id": job_id,
        "run_id": entry["id"],
        "operator": entry.get("operator"),
        "pid": process.pid,
        "status": "running",
        "started_at": utcnow(),
        "finished_at": None,
        "returncode": None,
        "log": str(log_path),
        "exit_file": str(exit_path),
        "command": argv,
        "prompt": prompt,
        "model": model,
        "harness": binary,
    }
    rows = load_jobs()
    rows.append(job)
    save_jobs(rows)
    (run / "kda/job.json").write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return {
        "status": "launched",
        "job": job,
        "log": str(log_path),
        "dashboard": ensure_dashboard()["url"],
        "hint": "用 kda_job(action=status) 查看进度；无头 harness 与交互会话共享同一运行目录和 dashboard。",
    }


def refresh_job(job: dict) -> dict:
    reap_child(job.get("pid"))
    exit_path = Path(job.get("exit_file", ""))
    if job.get("status") == "stopped" and not pid_alive(job.get("pid")):
        return job
    if exit_path.is_file():
        try:
            job["returncode"] = int(exit_path.read_text(encoding="utf8").strip() or 0)
        except ValueError:
            job["returncode"] = None
        job["status"] = "finished" if job.get("returncode") == 0 else "failed"
        job.setdefault("finished_at", iso_mtime(exit_path) or utcnow())
    elif pid_alive(job.get("pid")):
        job["status"] = "running"
    else:
        job["status"] = "stale"
    return job


def job_action(action: str = "status", job_id: str | None = None, run_reference: str | None = None) -> dict:
    rows = load_jobs()
    if job_id:
        rows = [job for job in rows if job.get("id") == job_id]
    elif run_reference:
        entry = resolve_run(run_reference)
        rows = [job for job in rows if job.get("run_id") == entry["id"]]
    rows = [refresh_job(job) for job in rows]
    if action == "list":
        return {"status": "ok", "jobs": rows[-30:]}
    if not rows:
        raise KdaError("未找到作业")
    job = rows[-1]
    if action == "stop":
        if job.get("status") == "running" and pid_alive(job.get("pid")):
            pid = int(job["pid"])
            try:
                if os.name == "nt":
                    result = subprocess.run(
                        ["taskkill", "/T", "/F", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                    if result.returncode != 0 and pid_alive(pid):
                        raise OSError(f"taskkill exited {result.returncode}")
                else:
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
            except OSError as error:
                raise KdaError("停止作业失败：" + str(error))
            for _ in range(20):
                if not pid_alive(job.get("pid")):
                    break
                time.sleep(0.25)
            reap_child(job.get("pid"))
            job["status"] = "stopped"
            job["finished_at"] = utcnow()
        return {"status": "stopped", "job": job}
    log = Path(job.get("log", ""))
    tail = ""
    if log.is_file():
        with log.open("rb") as handle:
            handle.seek(max(0, log.stat().st_size - 12000))
            tail = handle.read().decode("utf8", "replace")
    save_jobs([job if item.get("id") == job.get("id") else item for item in load_jobs()])
    return {"status": "ok", "job": job, "log_tail": tail}


# ---------------------------------------------------------------- 运行视图


def _safe_source(run: Path, sha: str) -> str | None:
    if not HEX64.match(sha or ""):
        return None
    for candidate in (run / "trace/sources" / (sha + ".py"),):
        if candidate.is_file():
            return candidate.read_text(encoding="utf8", errors="replace")
    for candidate in run.glob("formal-*/candidate.py"):
        if sha256_file(candidate) == sha:
            return candidate.read_text(encoding="utf8", errors="replace")
    for candidate in run.glob("attempts/*/candidate.py"):
        if sha256_file(candidate) == sha:
            return candidate.read_text(encoding="utf8", errors="replace")
    return None


def source_text(run_reference: str | None, sha: str | None = None) -> dict:
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    if sha:
        text = _safe_source(run, sha)
        if text is None:
            raise KdaError("未找到该源码快照：" + sha)
        return {"source_sha256": sha, "text": text, "truncated": False}
    path = current_source(run)
    text = path.read_text(encoding="utf8", errors="replace")
    return {"source_sha256": sha256_file(path), "path": str(path), "text": text, "truncated": False}


def round_diff(run_reference: str | None, round_id: str) -> dict:
    import difflib
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    if not SAFE_NAME.match(round_id):
        raise KdaError("非法轮次标识")
    round_file = run / "trace/rounds" / round_id / "round.json"
    document = read_json(round_file, default=None)
    if not isinstance(document, dict):
        raise KdaError("未找到轮次：" + round_id)
    before = (document.get("input_source") or {}).get("sha256")
    after = (document.get("output_source") or {}).get("sha256")
    old = _safe_source(run, before) if before else None
    new = _safe_source(run, after) if after else None
    if old is None or new is None:
        return {"round": round_id, "before_sha256": before, "after_sha256": after, "diff": "", "note": "缺少源码快照"}
    diff = list(difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile=f"{round_id}/input-{short_sha(before, 8)}.py",
        tofile=f"{round_id}/output-{short_sha(after, 8)}.py",
        lineterm="",
    ))
    added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
    text = "\n".join(diff)
    return {
        "round": round_id,
        "before_sha256": before,
        "after_sha256": after,
        "added": added,
        "removed": removed,
        "truncated": len(text) > 120000,
        "diff": text[:120000],
    }


def _event_summary(event: dict) -> str:
    action = event.get("action") or event.get("kind")
    status = event.get("status")
    if event.get("kind") == "tool_result":
        outcome = event.get("outcome") or {}
        if isinstance(outcome, dict):
            status = outcome.get("status") or status
    parts = [ACTION_LABELS.get(action, str(action))]
    if status:
        parts.append(str(status))
    if event.get("error_type"):
        parts.append(str(event["error_type"]))
    return " · ".join(parts)


def _load_events(run: Path, limit: int = 400) -> list[dict]:
    events = []
    for path in (run / "trace/events").glob("*.json"):
        value = read_json(path, default=None)
        if isinstance(value, dict):
            events.append({
                "id": value.get("id"),
                "recorded_at": value.get("recorded_at"),
                "kind": value.get("kind"),
                "action": value.get("action"),
                "round_id": value.get("round_id"),
                "status": value.get("status"),
                "error_type": value.get("error_type"),
                "summary": _event_summary(value),
                "source_sha256": (value.get("output_source") or {}).get("sha256")
                or (value.get("input_source") or {}).get("sha256"),
            })
    events.sort(key=lambda item: (item.get("recorded_at") or "", item.get("id") or ""))
    return events[-limit:]


def _load_decisions(run: Path) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {}
    for path in sorted((run / "trace/decisions").glob("*.json"), key=lambda p: p.stat().st_mtime):
        value = read_json(path, default=None)
        if not isinstance(value, dict):
            continue
        result.setdefault(value.get("round_id") or "", []).append(value)
    return result


def _load_formals(run: Path) -> list[dict]:
    rows = []
    for directory in sorted(run.glob("formal-*")):
        feedback = read_json(directory / "performance-feedback.json", default=None)
        audit = read_json(directory / "audit-final.json", default=None)
        if not isinstance(feedback, dict) and not isinstance(audit, dict):
            continue
        result = (feedback or {}).get("result") or {}
        audit_row = ((audit or {}).get("rows") or [{}])[0]
        source_sha = audit_row.get("source_sha256") or sha256_file(directory / "candidate.py")
        rows.append({
            "directory": directory.name,
            "timestamp": iso_mtime(directory / "performance-feedback.json") or iso_mtime(directory),
            "source_sha256": source_sha,
            "score": result.get("geo_mean"),
            "decision": result.get("decision"),
            "accepted": result.get("accepted"),
            "threshold": result.get("threshold"),
            "full_passed": audit_row.get("full_passed"),
            "formal_cases": audit_row.get("formal_cases"),
            "checks": audit_row.get("checks") or {},
            "cases": result.get("selected_cases") or (result.get("ranked_cases") or [])[:6],
            "case_count": len(result.get("ranked_cases") or result.get("selected_cases") or []),
            "candidate_us": (result.get("selected_cases") or [{}])[0].get("candidate_us")
            if result.get("selected_cases") else None,
        })
    return rows


def _round_records(run: Path, formals: list[dict], decisions: dict[str, list[dict]]) -> list[dict]:
    records = []
    by_sha = {row["source_sha256"]: row for row in formals if row.get("source_sha256")}
    documents = []
    for path in (run / "trace/rounds").glob("*/round.json"):
        value = read_json(path, default=None)
        if isinstance(value, dict):
            documents.append((value.get("recorded_at") or "", path.parent.name, value))
    documents.sort(key=lambda item: (item[0], item[1]))
    for index, (_, path_name, value) in enumerate(documents, start=1):
        path = run / "trace/rounds" / path_name / "round.json"
        round_id = value.get("round_id") or path.parent.name
        input_sha = (value.get("input_source") or {}).get("sha256")
        output_sha = (value.get("output_source") or {}).get("sha256")
        round_decisions = decisions.get(round_id, [])
        method = ""
        hypothesis = ""
        expected = ""
        validation = ""
        categories: list[str] = []
        evidence: list[dict] = []
        if round_decisions:
            latest = round_decisions[-1]
            method = latest.get("change") or ""
            hypothesis = latest.get("hypothesis") or ""
            expected = latest.get("expected") or ""
            validation = latest.get("validation") or ""
            for entry in latest.get("evidence") or []:
                category = entry.get("category")
                if category and category not in categories:
                    categories.append(category)
                evidence.append({
                    "category": category,
                    "role": entry.get("role"),
                    "finding": entry.get("finding", ""),
                    "original": (entry.get("original") or {}).get("path"),
                    "sha256": (entry.get("original") or {}).get("sha256"),
                })
        # formal-* 以源码 SHA 为目录，只能归到实际产生该源码的轮次；
        # 无修改或失败轮次不继承同一 SHA 的正式结果。
        formal = by_sha.get(output_sha) if output_sha and value.get("source_changed") else None
        review = run / "source-reviews" / ((output_sha or "") + ".json")
        preflight = read_json(run / "attempts" / (output_sha or "") / "preflight.json", default=None) if output_sha else None
        usage = read_json(run / "agent-calls" / round_id / "model-usage.json", default=None)
        status = value.get("status") or "unknown"
        if value.get("kind") == "action_finished" and status == "returned" and not value.get("source_changed"):
            status = "no_change"
        records.append({
            "id": round_id,
            "index": index,
            "started_at": value.get("recorded_at"),
            "status": status,
            "error_type": value.get("error_type"),
            "input_sha256": input_sha,
            "output_sha256": output_sha,
            "source_changed": bool(value.get("source_changed")),
            "method": method,
            "hypothesis": hypothesis,
            "expected": expected,
            "validation": validation,
            "evidence_categories": categories,
            "evidence": evidence,
            "review": {"present": review.is_file(), "path": str(review) if review.is_file() else None},
            "preflight": {
                "status": preflight.get("status") if isinstance(preflight, dict) else None,
                "source_sha256": preflight.get("source_sha256") if isinstance(preflight, dict) else None,
                "supplementary": preflight.get("supplementary") if isinstance(preflight, dict) else None,
            } if isinstance(preflight, dict) else None,
            "formal": formal,
            "usage": (usage or {}).get("result") if isinstance(usage, dict) else None,
        })
    # 按时间顺序记录最佳包络；retained 只标记最终保留的最佳合格轮次。
    best = None
    best_index = None
    for index, record in enumerate(records):
        formal = record.get("formal")
        if formal and formal.get("score") is not None and formal.get("full_passed"):
            prior = best
            if best is None or formal["score"] >= best:
                best = formal["score"]
                best_index = index
            record["best_so_far"] = best
            record["delta"] = round(formal["score"] - prior, 6) if prior is not None else None
        else:
            record["best_so_far"] = best
            record["delta"] = None
    for index, record in enumerate(records):
        record["retained"] = index == best_index
    return records


def _pipeline(run: Path, rounds: list[dict], formals: list[dict], events: list[dict]) -> list[dict]:
    config = read_json(run / "config.json", default={}) or {}
    source = current_source(run)
    digest = sha256_file(source)
    latest_preflight = read_json(run / "workspace/latest-preflight.json", default=None)
    feedback = read_json(run / "workspace/performance-feedback.json", default=None)
    current_formal = next((row for row in formals if row.get("source_sha256") == digest), None)
    context_brief = run / "workspace/context-brief.json"
    paired = sorted(run.glob("paired-*"))
    stages = []

    def add(key: str, done: bool, detail: str, at: str | None = None, status: str | None = None):
        stages.append({
            "key": key,
            "label": STAGE_LABELS[key],
            "status": status or ("done" if done else "pending"),
            "detail": detail,
            "at": at,
        })

    add("prepared", True, "运行目录、合同与起点源码已就绪", iso_mtime(run / "config.json"))
    add("context", context_brief.is_file(), "context-brief.json" if context_brief.is_file() else "尚无绑定当前源码的上下文摘要", iso_mtime(context_brief))
    preflights = [row for row in rounds if row.get("preflight")]
    if paired:
        baseline_detail = "已采集 " + str(len(paired)) + " 组成对目录"
    elif formals:
        baseline_detail = f"已有 {len(formals)} 次正式评测；尚未采集成对 profiling"
    elif preflights:
        baseline_detail = f"已有 {len(preflights)} 次设备预检；尚未采集成对 profiling"
    else:
        baseline_detail = "尚无成对 profiling、预检或正式评测"
    add(
        "baseline",
        bool(paired) or bool(preflights) or bool(formals),
        baseline_detail,
        iso_mtime(paired[-1]) if paired else None,
    )
    add("design", bool(rounds), f"已记录 {len(rounds)} 轮模型调用" if rounds else "尚无候选设计轮次", rounds[-1]["started_at"] if rounds else None)
    review = run / "source-reviews" / (digest + ".json")
    add("review", review.is_file(), "当前源码审查已登记" if review.is_file() else "当前源码缺少逐路径审查", iso_mtime(review))
    preflight_ok = isinstance(latest_preflight, dict) and latest_preflight.get("source_sha256") == digest and latest_preflight.get("status") == "passed"
    preflight_status = None
    if isinstance(latest_preflight, dict) and latest_preflight.get("source_sha256") == digest:
        preflight_status = "done" if preflight_ok else "failed"
    elif not review.is_file():
        preflight_status = "blocked"
    add(
        "preflight", preflight_ok,
        (f"当前源码预检 {latest_preflight.get('status')}，补测 "
         f"{(latest_preflight.get('supplementary') or {}).get('passed')}/{(latest_preflight.get('supplementary') or {}).get('total')}")
        if isinstance(latest_preflight, dict) and latest_preflight.get("source_sha256") == digest else "尚无绑定当前源码的预检",
        iso_mtime(run / "workspace/latest-preflight.json"), preflight_status,
    )
    evaluate_status = None
    if current_formal:
        evaluate_status = "done" if current_formal.get("full_passed") else "failed"
    elif not preflight_ok:
        evaluate_status = "blocked"
    add(
        "evaluate", bool(current_formal),
        (f"{current_formal.get('directory')}：geo_mean={current_formal.get('score')}，"
         f"{'完整通过' if current_formal.get('full_passed') else '存在失败'}")
        if current_formal else "当前源码尚无正式完整评测",
        current_formal.get("timestamp") if current_formal else None, evaluate_status,
    )
    feedback_sha = ((feedback or {}).get("result") or {}).get("source_sha256") or (feedback or {}).get("source_sha256")
    feedback_ok = bool(feedback) and feedback_sha == digest
    add(
        "feedback", feedback_ok,
        "性能反馈已绑定当前源码" if feedback_ok else "尚无绑定当前源码的性能反馈",
        iso_mtime(run / "workspace/performance-feedback.json"),
    )
    return stages


def state_summary(run_reference: str | None = None, *, distribution: Path | None = None) -> dict:
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    config = read_json(run / "config.json", default={}) or {}
    controller = read_json(run / "controller-state.json", default={}) or {}
    events = _load_events(run)
    decisions = _load_decisions(run)
    formals = _load_formals(run)
    rounds = _round_records(run, formals, decisions)
    stages = _pipeline(run, rounds, formals, events)
    source = current_source(run)
    digest = sha256_file(source)
    best = max((row for row in formals if row.get("full_passed") and row.get("score") is not None),
               key=lambda row: row["score"], default=None)
    accepted_best = max((row for row in formals if row.get("accepted") and row.get("score") is not None),
                        key=lambda row: row["score"], default=None)
    current_candidates = [row for row in formals if row.get("source_sha256") == digest]
    current_formal = max(current_candidates, key=lambda row: row.get("timestamp") or "", default=None)
    jobs = [refresh_job(job) for job in load_jobs() if job.get("run_id") == entry.get("id")]
    active_stage = next((stage for stage in stages if stage["status"] in {"pending", "blocked", "failed"}), stages[-1])
    status_code = controller.get("status") or ("prepared" if not rounds else "active")
    if current_formal and current_formal.get("accepted"):
        status_code = "target_met"
    return {
        "schema": "kda.run-state/v1",
        "generated_at": utcnow(),
        "run": {
            "id": entry.get("id"),
            "operator": entry.get("operator") or config.get("operator"),
            "directory": str(run),
            "created_at": entry.get("created_at"),
            "policy": config.get("optimization_policy", "performance_first"),
            "threshold": config.get("threshold"),
            "active_source": source.name,
            "source_sha256": digest,
            "phase": config.get("phase"),
            "formal_cases": config.get("formal_cases"),
        },
        "status": {
            "code": status_code,
            "label": "已达标" if status_code == "target_met" else ("进行中" if rounds else "已准备"),
            "stage": active_stage["key"],
            "detail": active_stage["detail"],
            "error": controller.get("error"),
        },
        "pipeline": stages,
        "summary": {
            "rounds": len(rounds),
            "formals": len(formals),
            "best": best,
            "accepted_best": accepted_best,
            "current": current_formal,
        },
        "rounds": rounds,
        "formals": sorted(formals, key=lambda row: row.get("timestamp") or ""),
        "events": events[-160:],
        "decisions": [
            {
                "id": value.get("id"),
                "round_id": value.get("round_id"),
                "recorded_at": value.get("recorded_at"),
                "hypothesis": value.get("hypothesis"),
                "change": value.get("change"),
                "expected": value.get("expected"),
                "validation": value.get("validation"),
                "alternatives": value.get("alternatives") or [],
                "unknown": value.get("unknown") or [],
                "source_sha256": (value.get("input_source") or {}).get("sha256"),
                "evidence": [
                    {
                        "category": item.get("category"),
                        "role": item.get("role"),
                        "finding": item.get("finding"),
                        "original": (item.get("original") or {}).get("path"),
                        "sha256": (item.get("original") or {}).get("sha256"),
                    }
                    for item in value.get("evidence") or []
                ],
            }
            for values in decisions.values() for value in values
        ],
        "jobs": jobs,
        "dashboard": dashboard_status(),
    }


def operator_history(operator: str, *, limit: int = 0, distribution: Path | None = None) -> dict:
    distribution = distribution or resolve_distribution()
    detail = operator_detail(distribution, operator)
    runs = [entry for entry in load_registry() if entry.get("operator") == operator]
    runs.sort(key=lambda entry: entry.get("created_at") or "")
    baseline = None
    row = detail.get("index") or {}
    source = detail.get("source") or {}
    if row or source:
        baseline = {
            "kind": "delivered",
            "label": "交付起点",
            "score": row.get("cann_score"),
            "source_sha256": source.get("sha256"),
            "status": row.get("status"),
            "accepted": row.get("accepted"),
            "timestamp": None,
        }
    points: list[dict] = []
    attempts: list[dict] = []
    for entry in runs:
        try:
            state = state_summary(entry.get("id"))
        except KdaError:
            continue
        for record in state.get("rounds") or []:
            formal = record.get("formal")
            if formal and formal.get("score") is not None:
                points.append({
                    "kind": "formal",
                    "run_id": entry.get("id"),
                    "run_created_at": entry.get("created_at"),
                    "round": record.get("id"),
                    "round_index": record.get("index"),
                    "timestamp": formal.get("timestamp") or record.get("started_at"),
                    "score": formal.get("score"),
                    "accepted": formal.get("accepted"),
                    "full_passed": formal.get("full_passed"),
                    "decision": formal.get("decision"),
                    "source_sha256": formal.get("source_sha256"),
                    "method": record.get("method"),
                    "hypothesis": record.get("hypothesis"),
                    "evidence_categories": record.get("evidence_categories"),
                })
            else:
                reason = record.get("error_type") or record.get("status")
                attempts.append({
                    "kind": "attempt",
                    "run_id": entry.get("id"),
                    "round": record.get("id"),
                    "round_index": record.get("index"),
                    "timestamp": record.get("started_at"),
                    "status": record.get("status"),
                    "reason": reason,
                    "source_sha256": record.get("output_sha256"),
                    "method": record.get("method"),
                })
        # 同一源码的重复正式评测只保留最后一次，避免历史图重复计分。
        dedup: dict[tuple, dict] = {}
        for point in points:
            if point.get("run_id") == entry.get("id"):
                dedup[(point.get("run_id"), point.get("source_sha256"))] = point
        points = [point for point in points if point.get("run_id") != entry.get("id")] + list(dedup.values())
    points.sort(key=lambda item: (item.get("timestamp") or "", item.get("run_id") or "", item.get("round") or ""))
    best = None
    best_index = None
    for index, point in enumerate(points):
        if point.get("full_passed") and point.get("score") is not None:
            if best is None or point["score"] >= best:
                best = point["score"]
                best_index = index
            point["best_so_far"] = best
        else:
            point["best_so_far"] = best
    for index, point in enumerate(points):
        point["retained"] = index == best_index
    attempts.sort(key=lambda item: item.get("timestamp") or "")
    return {
        "schema": "kda.history/v1",
        "operator": operator,
        "generated_at": utcnow(),
        "baseline": baseline,
        "points": points[-limit:] if limit and len(points) > limit else points,
        "total_points": len(points),
        "attempts": attempts[-limit:] if limit else attempts,
        "best": max(points, key=lambda item: item.get("score") or float("-inf"), default=None),
        "runs": [
            {
                "id": entry.get("id"),
                "created_at": entry.get("created_at"),
                "run_directory": entry.get("run_directory"),
            }
            for entry in runs
        ],
        "note": "分数来自各运行目录内绑定源码的正式评测 geo_mean；不同参考或合同不自动可比。交付起点取自 operators/index.json。",
    }


def overview(distribution: Path | None = None, *, recent_limit: int = 20) -> dict:
    """跨算子汇总交付起点、正式评测点与未计分尝试。

    只按算子聚合绑定当前源码的正式评测；交付起点来自交付索引，
    是独立参考，不与其他算子的曲线混合比较。
    """
    distribution = distribution or resolve_distribution()
    rows = operator_rows(distribution)
    runs = load_registry()
    grouped: dict[str, list[dict]] = {}
    for entry in runs:
        grouped.setdefault(entry.get("operator"), []).append(entry)
    operators: list[dict] = []
    recent: list[dict] = []
    totals = {
        "operators": len(rows),
        "accepted": 0,
        "runs": len(runs),
        "formal_points": 0,
        "attempts": 0,
    }
    for row in rows:
        name = row.get("operator")
        op_runs = grouped.get(name) or []
        best_score = None
        best_point = None
        formal = 0
        attempts = 0
        last_at = None
        for entry in op_runs:
            try:
                state = state_summary(entry.get("id"))
            except KdaError:
                continue
            dedup: dict[str, dict] = {}
            for record in state.get("rounds") or []:
                started = record.get("started_at")
                if started and (last_at is None or started > last_at):
                    last_at = started
                formal_record = record.get("formal")
                if formal_record and formal_record.get("score") is not None:
                    source = formal_record.get("source_sha256") or record.get("output_sha256")
                    timestamp = formal_record.get("timestamp") or started
                    point = {
                        "operator": name,
                        "run_id": entry.get("id"),
                        "round": record.get("id"),
                        "round_index": record.get("index"),
                        "timestamp": timestamp,
                        "score": formal_record.get("score"),
                        "accepted": formal_record.get("accepted"),
                        "full_passed": formal_record.get("full_passed"),
                        "decision": formal_record.get("decision"),
                        "source_sha256": source,
                        "method": record.get("method"),
                    }
                    dedup[source or f"round:{record.get('id')}"] = point
                    if timestamp and (last_at is None or timestamp > last_at):
                        last_at = timestamp
                else:
                    attempts += 1
            for point in dedup.values():
                formal += 1
                score = point.get("score")
                if best_score is None or (score is not None and score > best_score):
                    best_score = score
                    best_point = point
                recent.append(point)
        if row.get("accepted"):
            totals["accepted"] += 1
        totals["formal_points"] += formal
        totals["attempts"] += attempts
        operators.append({
            "operator": name,
            "status": row.get("status"),
            "accepted": bool(row.get("accepted")),
            "cann_score": row.get("cann_score"),
            "runs": len(op_runs),
            "formal_points": formal,
            "attempts": attempts,
            "best_score": best_score,
            "best_full_passed": bool(best_point and best_point.get("full_passed")),
            "best_run_id": best_point.get("run_id") if best_point else None,
            "best_round": best_point.get("round") if best_point else None,
            "last_at": last_at,
        })
    operators.sort(key=lambda item: (item["best_score"] is None, -(item["best_score"] or 0.0), item["operator"] or ""))
    recent.sort(
        key=lambda item: (item.get("timestamp") or "", item.get("run_id") or "", item.get("round") or ""),
        reverse=True,
    )
    return {
        "schema": "kda.overview/v1",
        "generated_at": utcnow(),
        "distribution": str(distribution) if distribution else None,
        "totals": totals,
        "operators": operators,
        "recent": recent[:recent_limit],
        "note": "每行只汇总绑定源码的正式评测；交付起点来自 operators/index.json，是独立参考，不连入曲线。",
    }


def list_runs(operator: str | None = None) -> dict:
    rows = load_registry()
    if operator:
        rows = [row for row in rows if row.get("operator") == operator]
    rows = sorted(rows, key=lambda row: row.get("created_at") or "", reverse=True)
    return {
        "schema": "kda.runs/v1",
        "runs": rows,
        "operators": sorted({row.get("operator") for row in rows if row.get("operator")}),
    }


# ---------------------------------------------------------------- 状态与环境


def dashboard_status() -> dict:
    from kda_dashboard import dashboard_status as status
    return status()


def ensure_dashboard(*, start: bool = True) -> dict:
    """dashboard 故障不应使已完成的运行准备或 runtime 动作失败。"""
    try:
        from kda_dashboard import ensure as start_dashboard
        return start_dashboard(start=start)
    except Exception as error:  # noqa: BLE001
        log_line(f"dashboard unavailable: {type(error).__name__}: {error}")
        return {"running": False, "error": f"{type(error).__name__}: {error}"}


def doctor(distribution: Path | None = None) -> dict:
    distribution = distribution or resolve_distribution()
    probe = hgkda_import_probe(distribution)
    root = operators_root(distribution)
    index = operator_index(distribution) if distribution else {"rows": []}
    checks = {
        "distribution": {
            "ok": bool(distribution),
            "path": str(distribution) if distribution else None,
            "detail": "包含 hgkda 与 operators" if distribution else "设置 HGKDA_DISTRIBUTION 或从仓库运行",
        },
        "hgkda_import": probe,
        "operators": {
            "ok": bool(root and (root / "index.json").is_file()),
            "path": str(root) if root else None,
            "rows": len(index.get("rows") or []),
            "accepted": sum(1 for row in index.get("rows") or [] if row.get("accepted")),
        },
        "state_home": {"ok": True, "path": str(state_home())},
        "dashboard": dashboard_status(),
        "harness": {
            "bin": os.environ.get("KDA_HARNESS_BIN") or "omp",
            "path": shutil.which(os.environ.get("KDA_HARNESS_BIN") or "omp"),
        },
        "environment": {
            "variable": os.environ.get("HGKDA_ENVIRONMENT"),
            "local": str(state_home() / "environment.json"),
            "present": any(path.is_file() for path in [
                *([Path(os.environ["HGKDA_ENVIRONMENT"]).expanduser()] if os.environ.get("HGKDA_ENVIRONMENT") else []),
                *([distribution / "environment.json"] if distribution else []),
                state_home() / "environment.json",
            ]),
        },
    }
    ready = all([checks["distribution"]["ok"], probe["ok"], checks["operators"]["ok"]])
    return {"status": "ready" if ready else "needs_attention", "version": PLUGIN_VERSION, "checks": checks}

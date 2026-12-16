"""HG-KDA harness plug-in 的控制核心。

只使用 Python 标准库。核心负责三件事：
1. 把显式 hgkda runtime 动作包装成稳定、可审计的 JSON 结果；
2. 从运行目录读取 trace、正式评测和决策记录，生成流程与优化历史视图；
3. 管理本地 dashboard 与无头 harness 作业。

候选源码始终由调用方模型生成；本模块不生成、改写或修补目标算子实现。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import posixpath
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "kda.plugin/v1"
PLUGIN_VERSION = "0.8.14"
REQUIRED_ENVIRONMENT = ("container", "device", "device_python", "sdk", "lock", "kgs_server")
NATIVE_ENVIRONMENT = ("device", "device_python", "native_harness", "reference_kind")
NVIDIA_ENVIRONMENT = NATIVE_ENVIRONMENT
DCU_ENVIRONMENT = NATIVE_ENVIRONMENT
NATIVE_BACKENDS = {"nvidia", "dcu"}
NATIVE_REFERENCE_KINDS = {"nvidia": {"native_pytorch", "pytorch"},
                          "dcu": {"dcu_native_pytorch"}}
TRANSPORT_REQUIRED = ("ssh_host", "container", "remote_root", "device_python")
TRANSPORT_FIELDS = {
    "driver", "driver_sha256", "driver_python", "ssh_host", "ssh_port", "ssh_key",
    "strict_host_key", "connect_timeout", "container", "container_runtime",
    "remote_root", "device_python", "remote_environment", "environment", "harness_sha256",
    "machine_ip",
}


def validate_transport(document: dict) -> dict | None:
    """Validate the explicit SSH/container block that moves native device actions."""
    block = document.get("transport")
    if block is None:
        return None
    if not isinstance(block, dict):
        raise KdaError("transport 必须是对象")
    unknown = sorted(set(block) - TRANSPORT_FIELDS)
    if unknown:
        raise KdaError("transport 含未知字段：" + ", ".join(unknown))
    missing = [key for key in TRANSPORT_REQUIRED if not block.get(key)]
    if missing:
        raise KdaError("transport 缺少字段：" + ", ".join(missing))
    for key in ("ssh_host", "container", "remote_root", "device_python"):
        value = str(block[key])
        if not value or "\n" in value or "\r" in value:
            raise KdaError(f"transport.{key} 必须是非空单行字符串")
    if block["ssh_host"].startswith("-") or any(ch.isspace() for ch in str(block["ssh_host"])):
        raise KdaError("transport.ssh_host 不能以连字符开头或包含空白")
    if any(ch.isspace() for ch in str(block["container"])):
        raise KdaError("transport.container 不能包含空白")
    if not posixpath.isabs(str(block["remote_root"])):
        raise KdaError("transport.remote_root 必须是远程绝对路径")
    if block.get("container_runtime") not in {None, "docker", "podman"}:
        raise KdaError("transport.container_runtime 必须是 docker 或 podman")
    port = block.get("ssh_port")
    if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535):
        raise KdaError("transport.ssh_port 必须是 1..65535 的整数")
    connect = block.get("connect_timeout")
    if connect is not None and (isinstance(connect, bool) or not isinstance(connect, int) or connect <= 0):
        raise KdaError("transport.connect_timeout 必须是正整数")
    strict = block.get("strict_host_key")
    if strict is not None and not isinstance(strict, bool):
        raise KdaError("transport.strict_host_key 必须是布尔值")
    for key in ("remote_environment", "environment"):
        value = block.get(key)
        if value is not None and (not isinstance(value, dict)
                                  or any(not isinstance(name, str) or not name or not isinstance(item, str)
                                         for name, item in value.items())):
            raise KdaError(f"transport.{key} 必须是字符串到字符串的对象")
    for key in ("harness_sha256", "driver_sha256"):
        value = block.get(key)
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)):
            raise KdaError(f"transport.{key} 必须是 64 位小写 SHA-256")
    if block.get("driver"):
        driver = Path(str(block["driver"])).expanduser()
        if not driver.is_file():
            raise KdaError(f"transport.driver 不存在：{driver}")
    return block


def required_environment(document: dict) -> tuple[str, ...]:
    backend = str(document.get("backend") or "ascend").lower()
    return NATIVE_ENVIRONMENT if backend in NATIVE_BACKENDS else REQUIRED_ENVIRONMENT


def validate_environment(document: dict) -> str:
    backend = str(document.get("backend") or "ascend").lower()
    if backend not in {"ascend", *NATIVE_BACKENDS}:
        raise KdaError("环境 backend 必须是 ascend、nvidia 或 dcu")
    if backend == "ascend" and document.get("transport"):
        raise KdaError("transport 目前只支持 nvidia/dcu 原生评测；Ascend 仍使用本地可达的 container 与 KGS")
    missing = [key for key in required_environment(document) if key not in document]
    if missing:
        raise KdaError(f"{backend} 环境缺少字段：" + ", ".join(missing))
    if backend in NATIVE_BACKENDS:
        kinds = NATIVE_REFERENCE_KINDS[backend]
        if str(document.get("reference_kind")) not in kinds:
            raise KdaError(f"{backend} 正式评测只接受 " + "/".join(sorted(kinds)) + " 参考")
        harness = Path(str(document["native_harness"])).expanduser()
        if not harness.is_file():
            raise KdaError(f"native_harness 不存在：{harness}")
        validate_transport(document)
    return backend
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
    "restore": "恢复源码",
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


def config_path() -> Path:
    return state_home() / "config.json"


def read_config() -> dict:
    value = read_json(config_path(), default={})
    return value if isinstance(value, dict) else {}


def default_runs_root() -> Path:
    value = os.environ.get("KDA_RUNS_ROOT") or read_config().get("runs_root")
    return Path(str(value)).expanduser() if value else state_home() / "runs"

def _probe_text(command: list[str], timeout: int = 4) -> str | None:
    try:
        result = subprocess.run(command, capture_output=True, encoding="utf8", errors="replace",
                                timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


_DEVICE_PYTHON_PROBE = (
    "import importlib.util,sys; "
    "print(sys.executable) if all(importlib.util.find_spec(m) for m in sys.argv[1:]) "
    "else sys.exit(1)"
)
_NATIVE_PYTHON_PROBE = (
    "import importlib.util,sys,torch; "
    "print(sys.executable) if getattr(torch.version, sys.argv[1], None) "
    "and importlib.util.find_spec('triton') else sys.exit(1)"
)


def _local_devices() -> dict[str, list[dict]]:
    devices = {}
    query = _probe_text(["nvidia-smi", "--query-gpu=index,name,uuid,compute_cap",
                         "--format=csv,noheader,nounits"])
    nvidia = []
    for line in (query or "").splitlines():
        fields = [value.strip() for value in line.split(",")]
        if len(fields) == 4 and fields[0].isdigit():
            index, name, uuid, cap = fields
            nvidia.append({"device": index, "name": name, "uuid": uuid, "compute_cap": cap})
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is not None:
        selectors = set(visible.split(","))
        nvidia = [item for item in nvidia
                  if item["device"] in selectors or item["uuid"] in selectors]
    if nvidia:
        devices["nvidia"] = nvidia
    visible = os.environ.get("ASCEND_RT_VISIBLE_DEVICES")
    selectors = set(visible.split(",")) if visible is not None else None
    ascend = [{"device": suffix} for path in sorted(Path("/dev").glob("davinci*"))
              if (suffix := path.name.removeprefix("davinci")).isdigit()
              and (selectors is None or suffix in selectors)]
    if ascend:
        devices["ascend"] = ascend
    # KFD is also present on AMD GPUs. A Hygon tool or user-specified backend is
    # needed to identify DCU; never turn generic render nodes into device indexes.
    if Path("/dev/kfd").exists() and list(Path("/dev/dri").glob("renderD*")):
        topology = _probe_text(["rocminfo"])
        names = re.findall(r"^\s*Marketing Name:\s*(.*(?:Hygon|DCU).*)$", topology or "", re.M | re.I)
        if names:
            devices["dcu"] = [{"name": name.strip()} for name in names]
    return devices


def discover_environment(*, backend: str | None = None, overrides: dict | None = None) -> dict:
    """Propose local environment fields without inventing an evaluator or target."""
    document = dict(overrides or {})
    selected = backend or document.get("backend")
    if selected is not None and selected not in {"ascend", *NATIVE_BACKENDS}:
        raise KdaError("环境 backend 必须是 ascend、nvidia 或 dcu")
    if backend and document.get("backend") not in (None, backend):
        raise KdaError("backend 与环境对象不一致")
    remote = bool(document.get("transport"))
    inventory = {} if remote else _local_devices()
    if not selected and len(inventory) == 1:
        selected = next(iter(inventory))
    if not selected:
        return {"complete": False, "environment": document, "devices": inventory,
                "missing": ["backend"], "errors": []}

    document["backend"] = selected
    devices = inventory.get(selected, [])
    if selected in NATIVE_BACKENDS:
        document.setdefault("reference_kind", "native_pytorch" if selected == "nvidia" else "dcu_native_pytorch")
    if not remote:
        if not (document.get("machine_id") or document.get("machine") or document.get("host")):
            document["machine_id"] = socket.gethostname()
        if selected == "nvidia":
            # NVML and CUDA ordinal ordering can differ. Bind detected model
            # metadata only to UUIDs (not to explicit CUDA ordinals).
            if document.get("device") in (None, "") and len(devices) == 1:
                document["device"] = devices[0]["uuid"]
            selector = str(document.get("device"))
            match = next((item for item in devices if selector == item["uuid"]), None)
            if match:
                document.setdefault("device_identity", {key: match[key] for key in ("name", "uuid", "compute_cap")})
        if selected in NATIVE_BACKENDS and document.get("device") not in (None, ""):
            document.setdefault("lock", str(state_home() / f"{selected}-device.lock"))
        if selected in NATIVE_BACKENDS and not document.get("device_python"):
            for python in dict.fromkeys(filter(None, (sys.executable, shutil.which("python3"), shutil.which("python")))):
                if executable := _probe_text([python, "-I", "-c", _NATIVE_PYTHON_PROBE,
                                               "cuda" if selected == "nvidia" else "hip"]):
                    document["device_python"] = executable
                    break
        if selected == "ascend" and (container := document.get("container")):
            if not isinstance(container, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", container):
                raise KdaError("container 必须是 Docker 容器名或 ID")
            command = ["docker", "exec", container]
            if document.get("device") in (None, ""):
                indexes = _probe_text(command + ["sh", "-c", (
                    'if [ "${ASCEND_RT_VISIBLE_DEVICES+x}" ]; then printf "%s\n" "$ASCEND_RT_VISIBLE_DEVICES"; '
                    'else for d in /dev/davinci[0-9]*; do '
                    'if [ -e "$d" ]; then printf "%s\n" "${d#/dev/davinci}"; fi; done; fi'
                )])
                if indexes and indexes.isdecimal():
                    document["device"] = indexes
            if not document.get("sdk"):
                sdk = _probe_text(command + ["sh", "-c", (
                    'for d in "$ASCEND_HOME_PATH" "$ASCEND_TOOLKIT_HOME" /usr/local/Ascend/ascend-toolkit/latest; '
                    'do if [ -n "$d" ] && [ -f "$d/set_env.sh" ]; then printf "%s\n" "$d"; exit 0; fi; done'
                )])
                if sdk:
                    document["sdk"] = sdk
            if not document.get("device_python"):
                if executable := _probe_text(command + ["python3", "-I", "-c", _DEVICE_PYTHON_PROBE,
                                                         "torch", "triton", "torch_npu"]):
                    document["device_python"] = executable
        if selected == "ascend" and document.get("device") not in (None, ""):
            document.setdefault("lock", str(state_home() / "ascend-device.lock"))

    if remote and not document.get("device_python"):
        # The legacy top-level field is required but never used by remote native execution.
        document["device_python"] = sys.executable
    required = required_environment(document)
    missing = [key for key in required if document.get(key) in (None, "")]
    if isinstance(document.get("transport"), dict):
        missing.extend(f"transport.{key}" for key in TRANSPORT_REQUIRED if not document["transport"].get(key))
    errors = []
    if not missing:
        try:
            validate_environment(document)
        except KdaError as error:
            errors.append(str(error))
    return {"complete": not (missing or errors), "environment": document, "devices": inventory,
            "missing": missing, "errors": errors}


def configure(
    *,
    distribution: str | Path | None = None,
    environment: str | Path | dict | None = None,
    runs_root: str | Path | None = None,
    discover: bool = False,
    backend: str | None = None,
) -> dict:
    """持久化分发根与设备环境。

    安装后的插件位于 profile 的 node_modules 下，不能从插件根或 cwd
    找到只存在于分发目录中的 hgkda 源码与 operators。把用户确认过的路径
    写入状态目录，后续调用即可脱离 Host 环境变量工作。
    """
    current = read_config()
    discovery = None
    if discover:
        if environment is not None and not isinstance(environment, dict):
            raise KdaError("自动探测接受 environment_json 补充字段；现有环境文件请直接指定 environment")
        if environment is None:
            resolved = resolve_distribution(str(distribution) if distribution else None)
            existing, path = _find_environment(None, resolved)
            if path and existing is None:
                raise KdaError(f"环境文件不是 JSON 对象：{path}")
            if existing is not None and (not backend or backend == (existing.get("backend") or "ascend")):
                environment = dict(existing, backend=existing.get("backend") or "ascend")
        discovery = discover_environment(backend=backend, overrides=environment)
        if not discovery["complete"]:
            return {"status": "needs_input", "discovery": discovery}
        environment = discovery["environment"]
    elif backend is not None:
        raise KdaError("backend 仅用于自动探测")
    if distribution is not None:
        candidate = Path(distribution).expanduser()
        try:
            candidate = candidate.resolve()
        except OSError:
            candidate = candidate.absolute()
        if not ((candidate / "hgkda/src/hgkda/__init__.py").is_file()
                and (candidate / "operators/index.json").is_file()):
            raise KdaError(f"分发根缺少 hgkda/ 或 operators/：{candidate}")
        current["distribution"] = str(candidate)
    if environment is not None:
        if isinstance(environment, dict):
            document = dict(environment)
            validate_environment(document)
            target = state_home() / "environments" / (
                sha256_bytes(json.dumps(document, sort_keys=True).encode("utf8"))[:16] + ".json")
            write_json(target, document)
            current["environment"] = str(target)
        else:
            path = Path(environment).expanduser()
            if not path.is_file():
                raise KdaError(f"环境文件不存在：{path}")
            document = read_json(path, default=None)
            if not isinstance(document, dict):
                raise KdaError(f"环境文件不是 JSON 对象：{path}")
            validate_environment(document)
            current["environment"] = str(path.resolve())
    if runs_root is not None:
        candidate = Path(runs_root).expanduser()
        try:
            candidate = candidate.resolve()
        except OSError:
            candidate = candidate.absolute()
        if not candidate.is_dir():
            raise KdaError(f"运行根不存在：{candidate}")
        current["runs_root"] = str(candidate)
    if not current:
        raise KdaError("没有可保存的配置；提供 distribution、environment、runs_root 或 discover=True")
    write_json(config_path(), current)
    result = {
        "status": "configured",
        "config": str(config_path()),
        "distribution": current.get("distribution"),
        "environment": current.get("environment"),
        "runs_root": current.get("runs_root"),
    }
    if discovery is not None:
        result["discovery"] = {"complete": True}
    return result


def resolve_distribution(explicit: str | None = None) -> Path | None:
    """定位包含 hgkda 包与 operators 目录的分发根。"""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get("HGKDA_DISTRIBUTION") or os.environ.get("HGKDA_ROOT")
    if env:
        candidates.append(Path(env).expanduser())
    persisted = read_config().get("distribution")
    if persisted:
        candidates.append(Path(str(persisted)).expanduser())
    seed: list[Path] = []
    try:
        seed.append(find_plugin_root())
    except OSError:
        pass
    try:
        # 升级插件时安装目录可能被替换，进程 cwd 随之消失；
        # 此时 getcwd 会抛 OSError，不能让它中断检查。
        seed.append(Path.cwd())
    except OSError:
        pass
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
            env_root = os.environ.get("KDA_RUNS_ROOT") or read_config().get("runs_root")
            if env_root:
                allowed.append(Path(str(env_root)).expanduser())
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
    known = {row.get("operator") for row in rows}
    for entry in load_registry():
        name = entry.get("operator")
        if not name or name in known:
            continue
        config = read_json(Path(entry.get("run_directory", "")) / "config.json", default={}) or {}
        rows.append({
            "operator": name,
            "scope": "task",
            "group": "task",
            "order": None,
            "status": "task",
            "accepted": False,
            "cann_score": None,
            "manifest": None,
            "source": (config.get("workspace", "") + "/candidate.py") if config.get("workspace") else None,
            "task": (config.get("task") or {}).get("path"),
        })
        known.add(name)
    return rows


def knowledge_root(distribution: Path | None = None) -> Path | None:
    distribution = distribution or resolve_distribution()
    if not distribution:
        return None
    root = distribution / "hgkda/src/hgkda/data/knowledge"
    return root if (root / "index.json").is_file() else None


def wiki_index(distribution: Path | None = None) -> tuple[Path, dict]:
    root = knowledge_root(distribution)
    if not root:
        raise KdaError("未找到知识索引；设置 HGKDA_DISTRIBUTION 指向含 hgkda/ 的分发根")
    value = read_json(root / "index.json", default=None)
    if not isinstance(value, dict) or not isinstance(value.get("entries"), list):
        raise KdaError("知识索引格式无效：" + str(root / "index.json"))
    return root, value


WIKI_SCAN_BYTES = 64 * 1024
WIKI_STATUS_RANK = {"validated": 5, "observed_failure": 4,
                    "historically_observed": 3, "draft": 2, "deprecated": 1}
WIKI_ALIASES = {
    "ub": (("unified", "buffer"),),
    "mte": (("memory", "transfer"),),
    "ptr": (("pointer",),),
}
WIKI_TOKEN = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")


def _wiki_tokens(text: str) -> set[str]:
    return set(WIKI_TOKEN.findall(str(text).lower()))


def _wiki_term_groups(term: str) -> tuple[tuple[str, ...], ...]:
    value = term.lower()
    return ((value,), *WIKI_ALIASES.get(value, ()))


def _wiki_match(term: str, tokens: set[str]) -> bool:
    for group in _wiki_term_groups(term):
        matched = True
        for item in group:
            if item in tokens:
                continue
            if len(item) >= 3 and any(token.startswith(item) for token in tokens):
                continue
            matched = False
            break
        if matched:
            return True
    return False


def _wiki_body(root: Path, entry: dict) -> str:
    path = (root / str(entry.get("path") or "")).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return ""
    raw = path.read_bytes()[:(WIKI_SCAN_BYTES * 4)]
    if path.suffix != ".json":
        return raw.decode("utf8", "replace")[:WIKI_SCAN_BYTES]
    try:
        value = json.loads(raw)
    except ValueError:
        return raw.decode("utf8", "replace")[:WIKI_SCAN_BYTES]
    parts: list[str] = []

    def visit(item) -> None:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict):
            for key, child in item.items():
                if key in {"id", "path", "sha256", "schema", "source_sha256",
                           "evidence_checkpoint", "version"}:
                    continue
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return "\n".join(parts)[:WIKI_SCAN_BYTES]


def _wiki_snippet(text: str, terms: list[str], limit: int = 400) -> str:
    alternatives = [item for term in terms for group in _wiki_term_groups(term) for item in group]
    lower = text.lower()
    positions = [(lower.find(item), item) for item in alternatives]
    positions = [item for item in positions if item[0] >= 0]
    if not positions:
        return ""
    offset = min(item[0] for item in positions)
    start = max(0, offset - 120)
    return " ".join(text[start:start + limit].split())


def wiki_search(*, query: str | None = None, kind: str | None = None,
                operator: str | None = None, operator_type: str | None = None,
                backend: str | None = None, status: str | None = None,
                limit: int = 20, offset: int = 0,
                distribution: Path | None = None) -> dict:
    root, index = wiki_index(distribution)
    root = root.resolve()
    terms = WIKI_TOKEN.findall((query or "").lower())
    if type(offset) is not int or offset < 0:
        raise KdaError("offset 必须是非负整数")
    items = []
    for entry in index["entries"]:
        applies = entry.get("applies_to") or {}
        tags = [str(tag) for tag in (entry.get("tags") or [])]
        if kind and entry.get("kind") != kind:
            continue
        if operator and operator not in (applies.get("operators") or []):
            continue
        if operator_type and operator_type not in (applies.get("operator_types") or []):
            continue
        if status and entry.get("status") != status:
            continue
        if backend and (backend not in (applies.get("backends") or [])
                        and backend not in tags and backend not in str(entry.get("id", ""))):
            continue
        metadata = " ".join([str(entry.get("id", "")), str(entry.get("title", "")),
                             str(entry.get("summary", "")), " ".join(tags)])
        metadata_tokens = _wiki_tokens(metadata)
        body = _wiki_body(root, entry) if terms else ""
        body_tokens = _wiki_tokens(body) if body else set()
        if terms:
            combined = metadata_tokens | body_tokens
            if not all(_wiki_match(term, combined) for term in terms):
                continue
            matched_in = []
            if any(_wiki_match(term, metadata_tokens) for term in terms):
                matched_in.append("metadata")
            if body and any(_wiki_match(term, body_tokens) for term in terms):
                matched_in.append("body")
            if not matched_in:
                matched_in.append("metadata")
        else:
            matched_in = []
        score = WIKI_STATUS_RANK.get(str(entry.get("status")), 0)
        if operator and operator in (applies.get("operators") or []):
            score += 6
        if operator_type and operator_type in (applies.get("operator_types") or []):
            score += 3
        if backend and backend in (applies.get("backends") or []):
            score += 2
        title_tokens = _wiki_tokens(f"{entry.get('id', '')} {entry.get('title', '')}")
        for term in terms:
            if _wiki_match(term, title_tokens):
                score += 2
            elif _wiki_match(term, metadata_tokens):
                score += 1
            elif body and _wiki_match(term, body_tokens):
                score += 1
        item = dict(entry, score=score, matched_in=matched_in)
        if body and terms:
            snippet = _wiki_snippet(body, terms)
            if snippet:
                item["snippet"] = snippet
        items.append(item)
    items.sort(key=lambda item: (-item["score"], item.get("kind", ""), item.get("id", "")))
    limit = max(1, min(int(limit or 20), 50))
    page = items[offset:offset + limit]
    return {
        "schema": "hgkda.wiki-search/v1",
        "index": str(root / "index.json"),
        "source_checkpoint": index.get("source_checkpoint"),
        "total": len(items),
        "offset": offset,
        "items": page,
        "next_offset": offset + len(page) if offset + len(page) < len(items) else None,
        "policy": ("Metadata first, then bounded body scan. Terms match whole tokens (prefix for 3+ chars) "
                   "with a small alias map; validated records rank above observed failures and historical "
                   "observations. Filters apply before matching; missing records stay missing."),
    }


def wiki_read(identifier: str, distribution: Path | None = None) -> dict:
    root, index = wiki_index(distribution)
    wanted = (identifier or "").strip().lstrip("/")
    entry = next((item for item in index["entries"] if item.get("id") == wanted), None)
    if not entry:
        raise KdaError("未知知识条目：" + wanted)
    path = (root / entry["path"]).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise KdaError("知识条目路径无效：" + entry["path"])
    mime = "text/markdown" if path.suffix == ".md" else "application/json"
    return {"uri": "kda://wiki/" + wanted, "id": wanted, "kind": entry.get("kind"),
            "status": entry.get("status"), "path": entry["path"], "mimeType": mime,
            "sha256": sha256_file(path), "text": path.read_text(encoding="utf8")}


def operator_detail(distribution: Path | None, name: str) -> dict:
    if not SAFE_NAME.match(name or ""):
        raise KdaError("算子名只允许字母、数字、点、下划线和连字符")
    registered = [item for item in load_registry() if item.get("operator") == name]
    root = operators_root(distribution)
    directory = (root / name).resolve() if root else None
    if directory is None or not directory.is_relative_to(root.resolve()) or not directory.is_dir():
        if not registered:
            if not root:
                raise KdaError("未找到 operators 目录；设置 HGKDA_DISTRIBUTION")
            raise KdaError(f"未知算子：{name}")
        latest = max(registered, key=lambda item: item.get("created_at") or "")
        config = read_json(Path(latest.get("run_directory", "")) / "config.json", default={}) or {}
        source_path = Path(config.get("workspace", "")) / "candidate.py"
        return {
            "operator": name,
            "directory": None,
            "index": None,
            "manifest": {
                "operator": name,
                "reference_kind": config.get("reference_kind"),
                "formal_cases": config.get("formal_cases"),
                "selected": {},
                "checks": [],
                "special_checks": [],
            },
            "source": {
                "path": str(source_path),
                "sha256": sha256_file(source_path),
                "matches_manifest": None,
            } if source_path.is_file() else None,
            "readme": "",
            "task": config.get("task"),
            "runs": [
                {"id": item.get("id"), "run_directory": item.get("run_directory"),
                 "created_at": item.get("created_at")}
                for item in registered
            ],
        }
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


def _find_environment(path: str | Path | None, distribution: Path | None) -> tuple[dict | None, Path | None]:
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    env = os.environ.get("HGKDA_ENVIRONMENT")
    if env:
        candidates.append(Path(env).expanduser())
    persisted = read_config().get("environment")
    if persisted:
        candidates.append(Path(str(persisted)).expanduser())
    if distribution:
        candidates.append(distribution / "environment.json")
    candidates.append(state_home() / "environment.json")
    for candidate in candidates:
        if candidate.is_file():
            document = read_json(candidate, default=None)
            return (document if isinstance(document, dict) else None), candidate.resolve()
    return None, None


def environment_document(path: str | Path | dict | None, distribution: Path | None) -> tuple[dict, Path]:
    if isinstance(path, dict):
        document = dict(path)
        target = state_home() / "environments" / (sha256_bytes(json.dumps(document, sort_keys=True).encode())[:16] + ".json")
        write_json(target, document)
        return document, target
    document, target = _find_environment(path, distribution)
    if target is None:
        raise KdaError("未找到设备环境；先调用 kda_configure(discover=true)，或指定现有环境")
    if document is None:
        raise KdaError(f"环境文件不是 JSON 对象：{target}")
    return document, target



# ---------------------------------------------------------------- 通用任务模式

TASK_SCHEMA = "hgkda.task/v1"
TASK_GATES = {"none", "strict_triton"}
TASK_SNAPSHOT_IGNORE_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv",
                             "runs", "outputs", ".mypy_cache", ".pytest_cache", ".idea"}
TASK_SNAPSHOT_IGNORE_FILES = {".env", ".netrc", ".credentials", ".credentials.yaml",
                              "id_rsa", "id_ed25519", "credentials.json"}
TASK_SNAPSHOT_IGNORE_SUFFIXES = {".pyc", ".pem", ".key", ".p12", ".pfx"}
TASK_SNAPSHOT_MAX_FILES = 20000
TASK_SNAPSHOT_MAX_BYTES = 512 * 1024 * 1024


def _task_snapshot(task_directory: Path, document: dict, snapshot: Path) -> list[dict]:
    """Copy a task tree without caches/credentials, rejecting escapes and huge inputs."""
    options = document.get("snapshot") if isinstance(document.get("snapshot"), dict) else {}
    ignored_dirs = set(TASK_SNAPSHOT_IGNORE_DIRS) | {str(item).strip("/") for item in (options.get("exclude") or [])}
    max_files = int(options.get("max_files") or TASK_SNAPSHOT_MAX_FILES)
    max_bytes = int(options.get("max_bytes") or TASK_SNAPSHOT_MAX_BYTES)
    files = []
    total = 0
    for path in task_directory.rglob("*"):
        if path.is_symlink():
            continue
        if not path.is_file():
            continue
        relative = path.relative_to(task_directory)
        if any(part in ignored_dirs for part in relative.parts):
            continue
        if path.name in TASK_SNAPSHOT_IGNORE_FILES or path.name.startswith(".env"):
            continue
        if path.suffix in TASK_SNAPSHOT_IGNORE_SUFFIXES:
            continue
        size = path.stat().st_size
        total += size
        if total > max_bytes:
            raise KdaError(f"任务快照超过大小上限（{max_bytes} 字节）；在 task.json 的 snapshot 中排除大文件")
        if len(files) >= max_files:
            raise KdaError(f"任务快照文件数超过上限（{max_files}）；在 task.json 的 snapshot 中排除无关目录")
        destination = snapshot / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        files.append(dict(path=relative.as_posix(), sha256=sha256_file(destination), bytes=size))
    return files


def load_task(task_reference: str | Path) -> tuple[dict, Path]:
    path = Path(task_reference).expanduser()
    if path.is_dir():
        path = path / "task.json"
    if not path.is_file():
        raise KdaError(f"任务定义不存在：{path}")
    path = path.resolve()
    document = read_json(path, default=None)
    if not isinstance(document, dict):
        raise KdaError(f"任务定义不是 JSON 对象：{path}")
    if document.get("schema") not in (None, TASK_SCHEMA):
        raise KdaError(f"任务 schema 必须是 {TASK_SCHEMA}")
    operator = str(document.get("operator") or "")
    if not SAFE_NAME.match(operator):
        raise KdaError("任务 operator 只允许字母、数字、点、下划线和连字符")
    source = document.get("source")
    if not isinstance(source, str) or not source:
        raise KdaError("任务需要 source（相对任务目录的初始候选文件）")
    source_path = (path.parent / source).resolve()
    if not source_path.is_file() or not source_path.is_relative_to(path.parent):
        raise KdaError(f"任务 source 不存在或不在任务目录内：{source_path}")
    gate = str(document.get("gate") or "none")
    if gate not in TASK_GATES:
        raise KdaError("任务 gate 只能是 none 或 strict_triton")
    evaluate = document.get("evaluate")
    if not isinstance(evaluate, dict) or not isinstance(evaluate.get("command"), list) or not evaluate["command"]:
        raise KdaError("任务需要非空 evaluate.command 数组")
    for label in ("preflight", "evaluate"):
        spec = document.get(label)
        if spec is None:
            continue
        if not isinstance(spec, dict) or not isinstance(spec.get("command"), list) or not spec["command"]:
            raise KdaError(f"任务 {label} 需要非空 command 数组")
        if not all(isinstance(token, str) for token in spec["command"]):
            raise KdaError(f"任务 {label}.command 必须是字符串数组")
    reference = document.get("reference")
    if reference is not None and not isinstance(reference, dict):
        raise KdaError("任务 reference 必须是对象")
    return document, path


def prepare_task_run(
    task_reference: str | Path,
    *,
    run_directory: str | None = None,
    optimization_policy: str = "performance_first",
    threshold: float | None = None,
    label: str | None = None,
    trusted: bool = False,
    start_from: str | None = None,
    start_source: str | None = None,
) -> dict:
    document, task_path = load_task(task_reference)
    if not trusted:
        raise KdaError("任务模式会执行 task.json 中的评测命令并可能跳过静态筛查；确认任务目录可信后显式传入 trusted=True")
    task_directory = task_path.parent
    operator = str(document["operator"])
    warm = _warm_start_plan(start_from, start_source) if start_from else None
    if warm and warm[0].get("operator") and warm[0]["operator"] != operator:
        raise KdaError("跨运行恢复要求同一 operator；不同算子的源码不可直接替换")
    source_path = (task_directory / str(document["source"])).resolve()
    policy = optimization_policy if optimization_policy in {"performance_first", "target_only"} else "performance_first"
    run_id = f"{safe_name(operator)}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    target = Path(run_directory).expanduser().resolve() if run_directory else default_runs_root() / run_id
    if target.exists():
        raise KdaError(f"运行目录已存在：{target}")
    roots = [task_directory.resolve()]
    distribution = resolve_distribution()
    if distribution:
        roots.append(distribution.resolve())
    for root in roots:
        if target == root or target.is_relative_to(root):
            raise KdaError("任务运行目录必须位于任务目录与分发仓库之外")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()
    snapshot = target / "task-snapshot"
    snapshot.mkdir()
    workspace = target / "workspace"
    workspace.mkdir()
    (workspace / "starter.py").write_bytes(source_path.read_bytes())
    (workspace / "candidate.py").write_bytes(source_path.read_bytes())
    write_json(workspace / "task.json", document, mode=0o644)
    files = _task_snapshot(task_directory, document, snapshot)
    if not (snapshot / str(document["source"])).is_file():
        raise KdaError("任务 source 未进入快照；检查 snapshot.exclude 或凭据过滤规则")
    write_json(target / "task-manifest.json", dict(schema="hgkda.task-manifest/v1", files=files), mode=0o644)
    reference = document.get("reference") or {}
    reference_kind = str(reference.get("kind") or document.get("reference_kind") or "task")
    baseline = document.get("baseline") if isinstance(document.get("baseline"), dict) else None
    threshold_value = float(threshold if threshold is not None else document.get("threshold", .8))
    evaluate = document["evaluate"]
    config = {
        "schema": "hgkda.task-run/v1",
        "mode": "task",
        "backend": str(document.get("backend") or "generic"),
        "operator": operator,
        "run_directory": str(target),
        "workspace": str(workspace),
        "active_source": "candidate.py",
        "optimization_policy": policy,
        "threshold": threshold_value,
        "reference_kind": reference_kind,
        "reference": reference,
        "baseline": baseline,
        "formal_cases": int(evaluate.get("formal_cases") or 0),
        "gate": str(document.get("gate") or "none"),
        "trusted": True,
        "snapshot": {"files": len(files), "bytes": sum(item["bytes"] for item in files)},
        "task": {
            "path": str(task_path),
            "directory": str(task_directory),
            "snapshot": str(snapshot),
            "preflight": document.get("preflight") or {},
            "evaluate": evaluate,
        },
    }
    write_json(target / "config.json", config, mode=0o644)
    write_json(workspace / "agent-config.json", dict(config, trace_round_id="host"), mode=0o644)
    write_json(target / "controller-state.json", {"status": "prepared"}, mode=0o644)
    entry = {
        "id": run_id,
        "operator": operator,
        "run_directory": str(target),
        "created_at": utcnow(),
        "policy": policy,
        "threshold": threshold_value,
        "label": label or operator,
        "mode": "task",
        "backend": config["backend"],
        "reference_kind": reference_kind,
        "baseline": baseline,
        "task": str(task_path),
        "trusted": True,
        "snapshot": {"files": len(files), "bytes": sum(item["bytes"] for item in files)},
        "starter_sha256": sha256_file(workspace / "candidate.py"),
    }
    register_run(entry)
    if warm:
        origin, origin_path, sha = warm
        imported = restore(
            run_reference=run_id,
            source_run=str(origin_path),
            source_sha256=sha,
            reason=f"warm start from {origin.get('id') or start_from}:{sha[:12]}",
        )
        entry = _record_start_source(entry, imported)
    return {
        "status": "prepared",
        "run": entry,
        "source_sha256": entry["starter_sha256"],
        "config": str(target / "config.json"),
        "workspace": str(workspace),
        "task": str(task_path),
        "dashboard": ensure_dashboard(),
        "start_source": entry.get("start_source"),
    }


def _task_command(spec: dict, config: dict, source: Path, output: Path) -> list[str]:
    values = {
        "source": str(source),
        "output": str(output),
        "run": str(config["run_directory"]),
        "workspace": str(config["workspace"]),
        "config": str(Path(config["run_directory"]) / "config.json"),
        "operator": str(config.get("operator") or ""),
    }
    command = []
    for token in spec.get("command") or []:
        text = str(token)
        for key, value in values.items():
            text = text.replace("{" + key + "}", value)
        command.append(text)
    return command


def _task_execute(config: dict, spec: dict, source: Path, output: Path) -> dict:
    if not config.get("trusted"):
        raise KdaError("任务未标记 trusted；拒绝执行任务命令")
    output.mkdir(parents=True, exist_ok=True)
    command = _task_command(spec, config, source, output)
    timeout = int(spec.get("timeout_seconds") or config.get("device_timeout") or 1800)
    log = output / "command.log"
    env = dict(os.environ)
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "KDA_RUN": str(config.get("run_id") or Path(config["run_directory"]).name),
        "KDA_OPERATOR": str(config.get("operator") or ""),
        "KDA_BACKEND": str(config.get("backend") or "generic"),
        "KDA_SOURCE_SHA256": sha256_file(source) or "",
    })
    with log.open("xb") as stream:
        completed = subprocess.run(command, cwd=config["task"]["snapshot"], env=env,
                                   stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    return {"command": command, "returncode": completed.returncode, "log": str(log)}


def _task_result(config: dict, spec: dict, output: Path, default: str) -> Path:
    name = str(spec.get("result") or default)
    path = (output / name).resolve()
    output = output.resolve()
    if not path.is_relative_to(output):
        raise KdaError(f"任务结果路径必须位于输出目录内：{name}")
    return path


def task_context(config: dict) -> dict:
    run = Path(config["run_directory"])
    source = current_source(run)
    digest = sha256_file(source)
    brief = {
        "schema": "hgkda.task-context/v1",
        "operator": config.get("operator"),
        "source_sha256": digest,
        "source": source.name,
        "backend": config.get("backend"),
        "reference_kind": config.get("reference_kind"),
        "reference": config.get("reference"),
        "baseline": config.get("baseline"),
        "threshold": config.get("threshold"),
        "task": {
            "path": (config.get("task") or {}).get("path"),
            "evaluate": (config.get("task") or {}).get("evaluate"),
            "preflight": (config.get("task") or {}).get("preflight"),
        },
        "instructions": [
            "只修改 workspace/candidate.py；任务快照保持只读。",
            "先登记决策与逐路径审查，再执行 preflight/evaluate。",
            "评测命令与参考由 task.json 定义；不要修改任务快照或伪造结果。",
        ],
    }
    write_json(run / "workspace/context-brief.json", brief, mode=0o644)
    return {"status": "completed", "source_sha256": digest,
            "output": str(run / "workspace/context-brief.json")}


def task_preflight(config: dict, source: Path) -> dict:
    run = Path(config["run_directory"])
    workspace = run / "workspace"
    digest = sha256_file(source)
    attempt = run / "attempts" / digest
    previous = attempt / "preflight.json"
    if previous.is_file():
        result = read_json(previous, default={}) or {}
        write_json(workspace / "latest-preflight.json", result, mode=0o644)
        return result
    attempt.mkdir(parents=True, exist_ok=False)
    frozen = attempt / "candidate.py"
    frozen.write_bytes(source.read_bytes())
    spec = (config.get("task") or {}).get("preflight") or {}
    if not spec.get("command"):
        result = {
            "status": "skipped",
            "source_sha256": digest,
            "frozen_source": str(frozen),
            "backend": config.get("backend"),
            "reference_kind": config.get("reference_kind"),
            "reason": "task.json has no preflight command",
        }
    else:
        output = attempt / "preflight"
        execution = _task_execute(config, spec, frozen, output)
        path = _task_result(config, spec, output, "preflight.json")
        value = read_json(path, default=None)
        if not isinstance(value, dict):
            raise KdaError("任务 preflight 未产出 JSON 对象：" + str(path))
        declared = value.get("source_sha256")
        if declared and declared != digest:
            raise KdaError("任务 preflight 结果绑定了其他源码")
        raw_status = str(value.get("status") or "").lower()
        qualified = raw_status in {"passed", "pass", "ok", "success"} or bool(value.get("full_passed"))
        if execution["returncode"] != 0:
            qualified = False
        passed = value.get("passed")
        total = value.get("total")
        supplementary = value.get("supplementary")
        if not isinstance(supplementary, dict) and isinstance(passed, int) and isinstance(total, int):
            supplementary = {"passed": passed, "total": total}
        result = {
            "status": "passed" if qualified else "failed",
            "source_sha256": digest,
            "frozen_source": str(frozen),
            "backend": config.get("backend"),
            "reference_kind": config.get("reference_kind"),
            "supplementary": supplementary,
            "checks": value.get("checks"),
            "failed_cases": value.get("failed_cases"),
            "command": execution["command"],
            "log": execution["log"],
        }
    write_json(previous, result, mode=0o644)
    write_json(workspace / "latest-preflight.json", result, mode=0o644)
    return result


def task_evaluate(config: dict, source: Path, review_path: Path) -> dict:
    run = Path(config["run_directory"])
    digest = sha256_file(source)
    if not review_path.is_file():
        raise KdaError("当前源码缺少逐路径审查记录；先调用 kda_record(kind=review)")
    formal = run / ("formal-" + digest[:12])
    formal.mkdir(parents=True, exist_ok=False)
    candidate = formal / "candidate.py"
    candidate.write_bytes(source.read_bytes())
    shutil.copyfile(review_path, formal / "review.json")
    spec = (config.get("task") or {}).get("evaluate") or {}
    output = formal / "evaluation"
    execution = _task_execute(config, spec, candidate, output)
    path = _task_result(config, spec, output, "result.json")
    value = read_json(path, default=None)
    if not isinstance(value, dict):
        raise KdaError("任务 evaluate 未产出 JSON 对象：" + str(path))
    declared = value.get("source_sha256")
    if declared and declared != digest:
        raise KdaError("任务 evaluate 结果绑定了其他源码")
    score = value.get("score")
    if not isinstance(score, (int, float)) or not math.isfinite(float(score)):
        raise KdaError("任务 evaluate 结果需要有限的 score")
    raw_status = str(value.get("status") or "").lower()
    full_passed = value.get("full_passed")
    if full_passed is None:
        full_passed = raw_status in {"passed", "pass", "ok", "success"}
    full_passed = bool(full_passed) and execution["returncode"] == 0
    cases = value.get("cases") if isinstance(value.get("cases"), list) else []
    threshold = float(config.get("threshold", .8))
    accepted = full_passed and float(score) > threshold
    decision = ("target_met" if accepted else
                ("continue_optimization" if full_passed else "repair_correctness_or_runtime"))
    feedback = {
        "decision": decision,
        "accepted": accepted,
        "geo_mean": float(score),
        "threshold": threshold,
        "selected_cases": cases[:4],
        "ranked_cases": cases,
        "source_sha256": digest,
        "operator": config.get("operator"),
        "backend": config.get("backend"),
        "reference_kind": config.get("reference_kind"),
        "reference": config.get("reference"),
        "task": {"path": (config.get("task") or {}).get("path")},
        "reason": value.get("reason"),
        "interpretation": "Task-defined evaluator; compare only within the same reference_kind.",
    }
    write_json(formal / "performance-feedback.json",
               dict(schema_version="hgkda.result/v1", status="completed", result=feedback), mode=0o644)
    formal_cases = int(spec.get("formal_cases") or len(cases) or 0)
    checks = value.get("checks") if isinstance(value.get("checks"), dict) else {
        "task_evaluate": {"status": "passed" if full_passed else "failed"}
    }
    audit = dict(
        evidence_verified=True,
        backend=config.get("backend"),
        reference_kind=config.get("reference_kind"),
        rows=[dict(
            operator=config.get("operator"),
            source_sha256=digest,
            full_passed=full_passed,
            formal_cases=formal_cases,
            geo_mean=float(score),
            accepted=accepted,
            checks=checks,
            task={"path": (config.get("task") or {}).get("path")},
        )],
        command=execution["command"],
        log=execution["log"],
    )
    write_json(formal / "audit-final.json", audit, mode=0o644)
    write_json(run / "workspace/performance-feedback.json", feedback, mode=0o644)
    config["active_source"] = "candidate.py"
    write_json(Path(config["run_directory"]) / "config.json", config, mode=0o644)
    return {"status": "completed", "directory": str(formal), "decision": decision,
            "score": float(score), "accepted": accepted,
            "reference_kind": config.get("reference_kind")}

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
    start_from: str | None = None,
    start_source: str | None = None,
) -> dict:
    distribution = distribution or resolve_distribution()
    if not distribution:
        raise KdaError("未定位分发根；设置 HGKDA_DISTRIBUTION 指向包含 hgkda 与 operators 的目录")
    if not SAFE_NAME.match(operator or ""):
        raise KdaError("算子名只允许字母、数字、点、下划线和连字符")
    operator_directory = distribution / "operators" / operator
    if not (operator_directory / "manifest.json").is_file():
        raise KdaError(f"算子交付不存在：{operator_directory}")
    warm = _warm_start_plan(start_from, start_source) if start_from else None
    if warm and warm[0].get("operator") and warm[0]["operator"] != operator:
        raise KdaError("跨运行恢复要求同一 operator；不同算子的源码不可直接替换")
    document, environment_path = environment_document(environment, distribution)
    backend = validate_environment(document)
    machine_id = str(document.get("machine_id") or (document.get("transport") or {}).get("machine_id") or document.get("machine") or "").strip()
    policy = optimization_policy if optimization_policy in {"performance_first", "target_only"} else "performance_first"
    run_id = f"{safe_name(operator)}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    target = (Path(run_directory).expanduser().resolve() if run_directory
              else default_runs_root() / run_id)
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
    if machine_id:
        config["machine_id"] = machine_id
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
        "backend": backend,
        "reference_kind": config.get("reference_kind") or document.get("reference_kind"),
        "machine_id": machine_id or config.get("machine_id"),
        "harness": (config.get("native") or {}) if backend in NATIVE_BACKENDS else None,
        "transport": ({key: (document.get("transport") or {}).get(key)
                       for key in ("ssh_host", "container", "container_runtime", "remote_root", "ssh_port")}
                      if (document.get("transport")) else None),
        "reference_scope": ("native_pytorch_full_call" if backend == "nvidia"
                            else "dcu_native_pytorch_full_call" if backend == "dcu"
                            else config.get("job", {}).get("reference_kind")),
    }
    register_run(entry)
    if warm:
        origin, origin_path, sha = warm
        imported = restore(
            run_reference=run_id,
            source_run=str(origin_path),
            source_sha256=sha,
            reason=f"warm start from {origin.get('id') or start_from}:{sha[:12]}",
        )
        entry = _record_start_source(entry, imported)
    dashboard = ensure_dashboard()
    return {
        "status": "prepared",
        "run": entry,
        "source_sha256": entry["starter_sha256"],
        "config": str(config_path),
        "workspace": str(target / "workspace"),
        "dashboard": dashboard,
        "start_source": entry.get("start_source"),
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


def _run_task_action(*, entry: dict, run: Path, config: dict, action: str,
                     options: dict | None, round_id: str, timeout: int | None,
                     distribution: Path | None) -> dict:
    source = current_source(run)
    digest = sha256_file(source)
    if action == "evaluate":
        existing = _existing_formal(run, digest)
        if existing:
            return _formal_conflict(entry, action, existing)
    if action in {"pair", "simulate", "generate"}:
        return {
            "status": "blocked",
            "action": action,
            "backend": config.get("backend") or "generic",
            "reason": "通用任务模式只提供 context / preflight / evaluate；采集与生成由任务自己的评测器或调用方负责。",
            "run": entry,
        }
    if action == "context":
        parsed = task_context(config)
    elif action in {"preflight", "evaluate"}:
        review = run / "source-reviews" / (digest + ".json")
        if not review.is_file():
            return {
                "status": "blocked",
                "action": action,
                "source_sha256": digest,
                "reason": "当前源码缺少逐路径审查记录；先调用 kda_record(kind=review) 写入审查，再执行评测",
                "run": entry,
            }
        if action == "preflight":
            parsed = task_preflight(config, source)
        else:
            parsed = task_evaluate(config, source, review)
    else:
        raise KdaError(f"任务模式不支持动作：{action}")
    state = read_json(run / "controller-state.json", default={}) or {}
    status = "completed" if str(parsed.get("status")) in {"passed", "skipped", "completed"} else "failed"
    return {
        "status": status,
        "action": action,
        "label": ACTION_LABELS.get(action, action),
        "returncode": 0 if status == "completed" else 1,
        "parsed": parsed,
        "controller_state": state.get("status"),
        "run": entry,
        "dashboard": ensure_dashboard(),
    }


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
    action = (action or "").strip()
    if action not in CORE_ACTIONS:
        raise KdaError("插件只执行核心动作：" + ", ".join(sorted(CORE_ACTIONS)))
    options = dict(options or {})
    extra = _option_arguments(options)
    config_path = run / "config.json"
    if not config_path.is_file():
        raise KdaError(f"运行缺少 config.json：{run}")
    config = read_json(config_path, default={}) or {}
    if str(config.get("mode") or "") == "task":
        return _run_task_action(entry=entry, run=run, config=config, action=action,
                                options=options, round_id=round_id, timeout=timeout,
                                distribution=distribution)
    distribution = entry_distribution(entry, distribution)
    if not distribution:
        raise KdaError("未定位分发根；设置 HGKDA_DISTRIBUTION")
    backend = str(config.get("backend") or "ascend").lower()
    if backend in NATIVE_BACKENDS and action in {"pair", "simulate"}:
        profiler = "ncu/nsys" if backend == "nvidia" else "rocprof/rocprof-sys"
        return {
            "status": "blocked",
            "action": action,
            "backend": backend,
            "reason": (f"{backend.upper()} native path 只提供 context / preflight / evaluate；"
                       "pair 与 simulate 是 Ascend 采集动作。" + profiler + " 报告可作为诊断证据，"
                       "但不属于绑定源码的正式评测。"),
            "run": entry,
        }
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
            if action == "evaluate":
                existing = _existing_formal(run, digest)
                if existing:
                    return _formal_conflict(entry, action, existing)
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


def task_record_decision(*, run: Path, config: dict, entry: dict, hypothesis: str, change: str,
                          expected: str, validation: str, evidence: list[dict] | None,
                          alternatives: list[str] | None, discriminating_observation: str,
                          unknown: list[str] | None, round_id: str) -> dict:
    source = current_source(run)
    digest = sha256_file(source)
    for name, value in {"hypothesis": hypothesis, "change": change, "expected": expected,
                        "validation": validation}.items():
        if not isinstance(value, str) or not value.strip():
            raise KdaError(f"决策字段 {name} 不能为空")
    normalized = []
    for item in evidence or []:
        if not isinstance(item, dict) or not item.get("path"):
            raise KdaError("每条证据需要 path")
        path = Path(item["path"]).expanduser()
        if not path.is_absolute():
            path = run / path
        if not path.is_file():
            raise KdaError(f"证据文件不存在：{path}")
        raw = path.read_bytes()
        checksum = sha256_bytes(raw)
        frozen = run / "trace/evidence" / (checksum + path.suffix)
        if not frozen.is_file():
            atomic_write(frozen, raw, mode=0o644)
        category = item.get("category") or "other"
        role = item.get("role") or "background"
        if category not in DECISION_CATEGORIES:
            raise KdaError("证据 category 必须是：" + ", ".join(sorted(DECISION_CATEGORIES)))
        if role not in DECISION_ROLES:
            raise KdaError("证据 role 必须是：" + ", ".join(sorted(DECISION_ROLES)))
        normalized.append({
            "reference": {"path": str(frozen.relative_to(run)), "sha256": checksum},
            "original": {"path": str(path), "sha256": checksum},
            "category": category,
            "role": role,
            "finding": str(item.get("finding", "")),
            **({"source_sha256": item["source_sha256"]} if item.get("source_sha256") else {}),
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
    decision_id = secrets.token_hex(16)
    source_ref = {"path": str(source), "sha256": digest}
    decision = {
        "schema": "hgkda.trace-decision/v1",
        "id": decision_id,
        "recorded_at": utcnow(),
        "round_id": round_id,
        "input_source": source_ref,
        "evidence": normalized,
        "hypothesis": document["hypothesis"],
        "change": document["change"],
        "expected": document["expected"],
        "validation": document["validation"],
        "alternatives": document["alternatives"],
        "discriminating_observation": discriminating_observation,
        "author": "agent",
        "attribution_status": "author_claim_not_causal_proof",
    }
    decision_path = run / "trace/decisions" / (decision_id + ".json")
    write_json(decision_path, decision, mode=0o644)
    event_id = secrets.token_hex(16)
    event = {
        "schema": "hgkda.trace-event/v1",
        "id": event_id,
        "recorded_at": utcnow(),
        "kind": "decision_recorded_before_change",
        "operator": config.get("operator"),
        "round_id": round_id,
        "decision": {"path": str(decision_path.relative_to(run)), "sha256": sha256_file(decision_path)},
        "source": source_ref,
    }
    write_json(run / "trace/events" / (event_id + ".json"), event, mode=0o644)
    return {"status": "recorded", "source_sha256": digest, "decision_id": decision_id,
            "path": str(decision_path), "run": entry}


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
    config = read_json(run / "config.json", default={}) or {}
    if str(config.get("mode") or "") == "task":
        return task_record_decision(
            run=run, config=config, entry=entry, hypothesis=hypothesis, change=change,
            expected=expected, validation=validation, evidence=evidence,
            alternatives=alternatives, discriminating_observation=discriminating_observation,
            unknown=unknown, round_id=round_id)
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
    """登记逐路径只读审查；静态问题只能由精确的 reviewed_host_bridges 声明放行。"""
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    config = read_json(run / "config.json", default={}) or {}
    strict = not (str(config.get("mode") or "") == "task"
                  and str(config.get("gate") or "none") == "none")
    distribution = entry_distribution(entry, distribution)
    if strict and not distribution:
        raise KdaError("未定位分发根")
    source = current_source(run)
    digest = sha256_file(source)
    if source_sha256 and source_sha256 != digest:
        raise KdaError("审查绑定的源码不是当前候选；重新读取当前源码后再登记")
    if not reviewer.strip() or not review_note.strip():
        raise KdaError("reviewer 与 review_note 必须描述实际审查人与范围")
    if not all_branches_reviewed or not dependencies_reviewed:
        raise KdaError("必须完成全部调用路径与依赖审查；不能以静态筛查替代")
    document = {
        "operator": entry.get("operator") or config.get("operator"),
        "source": str(source),
        "source_sha256": digest,
        "status": "reviewed_strict_triton" if strict else "reviewed",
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
        "static_inspection": None,
    }
    if strict:
        # Backend portability comes first: an Ascend launch path must be rewritten
        # before bridge declarations or admission make it look ready to measure.
        backend = str(config.get("backend") or "ascend").lower()
        precheck = execute([hgkda_python(), "-X", "utf8", "-m", "hgkda", "gate",
                            "--source", str(source), "--backend", backend],
                           distribution=distribution, cwd=run, timeout=60)
        envelope = precheck.get("parsed") if isinstance(precheck.get("parsed"), dict) else None
        portability = ((envelope or {}).get("result") or {}).get("portability") or {}
        if portability.get("required"):
            detail = "; ".join(
                f"line {item.get('line')}: {item.get('kind')} {item.get('text')}"
                for item in portability.get("findings") or []
                if item.get("severity") == "blocking")
            raise KdaError(
                "候选仍使用 Ascend 专用启动/流路径，不能直接在目标后端评测。" +
                (detail + "。" if detail else "") +
                "先改写成目标后端的 current-stream、Triton launcher 与 tile/grid，再登记审查。")
        # Admission must see the bridge declarations in the review itself.
        # Write a temporary payload outside source-reviews, run gate --review,
        # and persist only after every static risk is explicitly covered.
        pending = run / "kda" / ("pending-review-" + digest[:12] + ".json")
        write_json(pending, document, mode=0o600)
        try:
            gate_argv = [hgkda_python(), "-X", "utf8", "-m", "hgkda", "gate",
                         "--source", str(source), "--review", str(pending),
                         "--backend", backend]
            gate = execute(gate_argv, distribution=distribution, cwd=run, timeout=60)
        finally:
            pending.unlink(missing_ok=True)
        envelope = gate.get("parsed") if isinstance(gate.get("parsed"), dict) else None
        inspection = (envelope or {}).get("result") if isinstance(envelope, dict) else None
        if gate["returncode"] != 0 or not inspection:
            raise KdaError("静态筛查/桥接审查失败：" + shell_tail(gate.get("stderr") or gate.get("stdout") or "无输出"))
        if inspection.get("admission") != "review_bound":
            raise KdaError("静态筛查未通过：" + json.dumps(inspection, ensure_ascii=False))
        portability = inspection.get("portability") or {}
        if portability.get("required"):
            detail = "; ".join(
                f"line {item.get('line')}: {item.get('kind')} {item.get('text')}"
                for item in portability.get("findings") or []
                if item.get("severity") == "blocking")
            raise KdaError(
                "候选仍使用 Ascend 专用启动/流路径，不能直接在目标后端评测。" +
                (detail + "。" if detail else "") +
                "先改写成目标后端的 current-stream、Triton launcher 与 tile/grid，再登记审查。")
        document["static_inspection"] = inspection
    else:
        # 通用任务可能使用非 Triton 语言或多文件依赖；静态筛查由任务自己的评测器负责。
        inspection = {"static_passed": True, "skipped": True, "reason": "task gate=none",
                      "triton_kernels": None, "issues": []}
        document["static_inspection"] = inspection
    target = run / "source-reviews" / (digest + ".json")
    write_json(target, document, mode=0o644)
    return {
        "status": "reviewed",
        "source_sha256": digest,
        "path": str(target),
        "static_inspection": {
            "static_passed": inspection.get("static_passed"),
            "admission": inspection.get("admission"),
            "accepted_bridges": inspection.get("accepted_bridges") or [],
            "unresolved_issues": inspection.get("unresolved_issues") or [],
            "triton_kernels": inspection.get("triton_kernels"),
            "issues": inspection.get("issues"),
        },
        "run": entry,
    }


# ---------------------------------------------------------------- 无头 harness 作业


def jobs_path() -> Path:
    return state_home() / "jobs.json"


_HARNESS_PROCESSES: list[subprocess.Popen] = []


def _locked_jobs_update(mutator):
    """Serialize read-modify-write updates so parallel agents cannot drop jobs."""
    path = jobs_path()
    lock = state_home() / "jobs.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as handle:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        value = read_json(path, default={}) or {}
        rows = [row for row in (value.get("jobs") or []) if isinstance(row, dict)]
        result = mutator(rows)
        write_json(path, {"schema": "kda.jobs/v1", "jobs": rows[-200:]})
        return result


def load_jobs() -> list[dict]:
    value = read_json(jobs_path(), default={}) or {}
    return [row for row in (value.get("jobs") or []) if isinstance(row, dict)]


def save_jobs(rows: list[dict]) -> None:
    def replace(current: list[dict]) -> None:
        current[:] = list(rows[-200:])
    _locked_jobs_update(replace)


def append_job(job: dict) -> dict:
    def append(current: list[dict]) -> dict:
        current.append(job)
        return job
    return _locked_jobs_update(append)


def update_job(job: dict) -> dict:
    def update(current: list[dict]) -> dict:
        for index, row in enumerate(current):
            if row.get("id") == job.get("id"):
                current[index] = job
                break
        else:
            current.append(job)
        return job
    return _locked_jobs_update(update)


def reserve_job(job: dict) -> dict:
    """Atomically reject a second active job for one run, then reserve the slot."""
    def reserve(current: list[dict]) -> dict:
        for row in current:
            if row.get("run_id") == job.get("run_id") and _job_running(row):
                raise KdaError(f"该运行已有无头作业在运行：{row.get('id')}；先查询 kda_job 或停止")
        current.append(job)
        return job
    return _locked_jobs_update(reserve)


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


def _job_running(job: dict) -> bool:
    if job.get("status") not in {"running", "starting"}:
        return False
    if job.get("status") == "starting" and not job.get("pid"):
        return True
    return pid_alive(job.get("pid")) and not Path(job.get("exit_file", "")).exists()


def active_job(run_id: str) -> dict | None:
    for job in load_jobs():
        if job.get("run_id") != run_id:
            continue
        if _job_running(job):
            return job
    return None


def refresh_jobs() -> list[dict]:
    for process in list(_HARNESS_PROCESSES):
        if process.poll() is not None:
            _HARNESS_PROCESSES.remove(process)

    def refresh(current: list[dict]) -> None:
        for row in current:
            refresh_job(row)
    _locked_jobs_update(refresh)
    return load_jobs()


def launch_prompt(entry: dict, run: Path, extra: str | None) -> str:
    operator = entry.get("operator")
    prompt = f"""你是 HG-KDA 通用算子优化子代理，在 DeepSeek harness（omp/dsh）中工作。
运行目录：{run}
算子：{operator}
工作区：{run / 'workspace'}

运行 id：{entry.get('id')}。所有 kda_* 工具调用都必须显式传 run="{entry.get('id')}"，不要依赖 KDA_RUN 或“最近运行”。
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
5. 已交付 Ascend 算子保持严格 Triton：设备计算、搬运、布局转换与回退全部使用 Triton；CANN/Ascend C 仅作参考。通用 task.json 任务按任务定义的语言与评测器执行。
6. 性能优先：不以验收阈值、默认轮数、耗时或成本结束搜索；短期无收益时换假设、分块或优化层次，保留已验证最佳。
7. 每次交接评测是阶段边界，不是任务结束；收到 kda_advance(evaluate) 结果后继续依据逐 case 损失优化。
8. 缺失采集或证据保留为未知；不虚构模拟器、IR 或性能数据。候选源码由你生成，插件与宿主不代写目标实现。

每轮结束前输出：当前源码 SHA、机制、预检结果、正式评测结果（若有）、下一步行动。"""
    if extra:
        prompt += "\n\n本轮附加要求：\n" + extra.strip()
    return prompt


def harness_kind(plugin_root: Path | None = None) -> str:
    """Select the external agent launcher for this plugin host."""
    explicit = (os.environ.get("KDA_HARNESS_KIND") or "").strip().lower()
    if explicit in {"omp", "dsh"}:
        return explicit
    if os.environ.get("KDA_DSH_BIN"):
        return "dsh"
    root = str(plugin_root or find_plugin_root()).replace("\\", "/")
    if "/.dsh/" in root or "/dsh-desktop/" in root:
        return "dsh"
    return "omp"


def dsh_profile() -> str:
    return (os.environ.get("KDA_DSH_PROFILE") or "headless").strip() or "headless"


def dsh_home() -> Path:
    return Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh")).expanduser()


def dsh_profile_root(profile: str | None = None) -> Path:
    return dsh_home() / "profiles" / (profile or dsh_profile())


def dsh_launch_prefix() -> list[str]:
    explicit = os.environ.get("KDA_DSH_BIN")
    if explicit:
        candidate = Path(explicit).expanduser()
        binary = str(candidate) if candidate.is_file() else shutil.which(explicit)
        if not binary:
            raise KdaError("KDA_DSH_BIN does not point to an executable: " + explicit)
        return [binary]
    node = Path(os.environ.get("KDA_DSH_NODE") or (Path.home() / ".dsh-desktop/runtime/bin/node")).expanduser()
    script = Path(os.environ.get("KDA_DSH_JS") or (
        Path.home() / ".dsh-desktop/dependencies/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js"
    )).expanduser()
    if node.is_file() and script.is_file():
        return [str(node), str(script)]
    binary = shutil.which("dsh")
    if binary:
        return [binary]
    raise KdaError("dsh executable not found; set KDA_DSH_BIN or KDA_DSH_NODE/KDA_DSH_JS")


def dsh_plugin_root(profile: str | None = None) -> Path:
    return dsh_profile_root(profile) / "node_modules" / "hgkda-kernel-design"


def _check_dsh_profile(profile: str) -> Path:
    root = dsh_profile_root(profile)
    package = root / "node_modules" / "hgkda-kernel-design" / "package.json"
    if not package.is_file():
        raise KdaError(
            f"dsh profile {profile!r} does not contain hgkda-kernel-design; install it with: "
            f"dsh plugin --profile {profile} add {Path.home() / '.dsh/plugins' / ('hgkda-kernel-design-' + PLUGIN_VERSION + '.tgz')}"
        )
    installed = str((read_json(package, default={}) or {}).get("version") or "")
    if installed and installed != PLUGIN_VERSION:
        raise KdaError(
            f"dsh profile {profile!r} has hgkda-kernel-design {installed}, expected {PLUGIN_VERSION}; "
            f"reinstall the matching tarball"
        )
    profile_package = read_json(root / "package.json", default={}) or {}
    bundles = ((profile_package.get("dsh") or {}).get("profile") or {}).get("bundles") or []
    patch = root / "cordis.patch.yml"
    patch_text = patch.read_text(encoding="utf8", errors="replace") if patch.is_file() else ""
    if "dsh-web-app" not in bundles and "mcp-manager" not in patch_text:
        raise KdaError(
            f"dsh profile {profile!r} has no MCP manager; add the headless MCP/credential rows to "
            f"{patch} (credentials disabled:false + insert @deepseek-ai/dsh-mcp-manager inject:[credentials])"
        )
    return root / "node_modules" / "hgkda-kernel-design"


def spawn_harness(
    *,
    entry: dict,
    prompt: str,
    role: str = "author",
    swarm_id: str | None = None,
    hypothesis: dict | None = None,
    model: str | None = None,
    max_time: str | None = None,
    approval_mode: str = "yolo",
) -> dict:
    """Launch one detached harness session for a prepared run.

    The job slot is reserved atomically before the process starts, so two
    parallel agents cannot both claim the same run.
    """
    run = Path(entry["run_directory"]).resolve()
    plugin_root = find_plugin_root()
    kind = harness_kind(plugin_root)
    job_id = f"job-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    job_dir = run / "kda/jobs"
    job_dir.mkdir(parents=True, exist_ok=True)
    log_path = job_dir / (job_id + ".log")
    exit_path = job_dir / (job_id + ".exit")
    prompt_path = None
    env = dict(os.environ)
    if kind == "dsh":
        profile = dsh_profile()
        dsh_plugin = _check_dsh_profile(profile)
        launch_prefix = dsh_launch_prefix()
        binary = launch_prefix[-1]
        argv = [*launch_prefix, "--profile", profile, "--json",
                "--approval-policy", "never", "-"]
        prompt_path = job_dir / (job_id + ".prompt.txt")
        prompt_path.write_text(prompt, encoding="utf8")
        watcher = (
            "import subprocess, sys\n"
            "with open(sys.argv[2], 'rb') as stream:\n"
            "    code = subprocess.call(sys.argv[3:], stdin=stream)\n"
            "open(sys.argv[1], 'w', encoding='utf8').write(str(code))\n"
        )
        launch = [sys.executable, "-c", watcher, str(exit_path), str(prompt_path), *argv]
        env.update({"KDA_PLUGIN_ROOT": str(dsh_plugin), "KDA_HARNESS_KIND": "dsh",
                    "KDA_DSH_PROFILE": profile})
        harness_label = "dsh:" + profile
    else:
        harness = os.environ.get("KDA_HARNESS_BIN") or "omp"
        binary = shutil.which(harness)
        if not binary:
            raise KdaError(f"harness executable not found: {harness}; set KDA_HARNESS_BIN")
        launch_prefix = [binary]
        if os.name == "nt" and Path(binary).suffix.lower() in {".cmd", ".bat"}:
            launch_prefix = ["cmd.exe", "/c", binary]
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
        env.update({"KDA_PLUGIN_ROOT": str(plugin_root)})
        harness_label = binary
    env.update({
        "KDA_HOME": str(state_home()),
        "KDA_RUN": entry["id"],
        "KDA_LAUNCHED": "1",
    })
    if role:
        env["KDA_AGENT_ROLE"] = role
    if swarm_id:
        env["KDA_SWARM_ID"] = swarm_id
    if entry.get("distribution"):
        env["HGKDA_DISTRIBUTION"] = entry["distribution"]
    if entry.get("environment"):
        env["HGKDA_ENVIRONMENT"] = entry["environment"]
    job = {
        "id": job_id,
        "run_id": entry["id"],
        "operator": entry.get("operator"),
        "role": role,
        "swarm_id": swarm_id,
        "hypothesis": hypothesis,
        "pid": None,
        "status": "starting",
        "started_at": utcnow(),
        "finished_at": None,
        "returncode": None,
        "log": str(log_path),
        "exit_file": str(exit_path),
        "prompt_file": str(prompt_path) if prompt_path else None,
        "command": argv,
        "prompt": prompt,
        "model": model,
        "max_time": max_time,
        "harness": harness_label,
        "harness_kind": kind,
        "profile": profile if kind == "dsh" else None,
    }
    reserve_job(job)
    detach = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    log_handle = None
    try:
        log_handle = log_path.open("ab")
        process = subprocess.Popen(
            launch,
            cwd=str(run / "workspace"),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            **detach,
        )
    except Exception as error:  # noqa: BLE001 - preserve the failed reservation
        job.update(status="failed", finished_at=utcnow(),
                   error=f"{type(error).__name__}: {error}")
        update_job(job)
        raise KdaError(f"无法启动 harness：{type(error).__name__}: {error}") from error
    finally:
        if log_handle is not None:
            log_handle.close()
    _HARNESS_PROCESSES.append(process)
    job.update(pid=process.pid, status="running")
    update_job(job)
    write_json(run / "kda/job.json", job, mode=0o644)
    return {
        "status": "launched",
        "job": job,
        "log": str(log_path),
        "dashboard": ensure_dashboard()["url"],
        "hint": "Use kda_job(action=status) for progress; headless and interactive sessions share the run directory and dashboard.",
    }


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
    return spawn_harness(
        entry=entry,
        prompt=launch_prompt(entry, run, extra_prompt),
        role="author",
        model=model,
        max_time=max_time,
        approval_mode=approval_mode,
    )


def refresh_job(job: dict) -> dict:
    if job.get("status") == "starting" and not job.get("pid"):
        return job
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
        if job.get("status") in {"running", "starting"} and job.get("pid") and pid_alive(job.get("pid")):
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
        if job.get("status") in {"running", "starting"}:
            job["status"] = "stopped"
            job.setdefault("finished_at", utcnow())
        update_job(job)
        return {"status": "stopped", "job": job}
    log = Path(job.get("log", ""))
    tail = ""
    if log.is_file():
        with log.open("rb") as handle:
            handle.seek(max(0, log.stat().st_size - 12000))
            tail = handle.read().decode("utf8", "replace")
    update_job(job)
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


def _resource_source(run: Path, sha: str) -> tuple[bytes, str] | None:
    """Find exact source bytes in a run's immutable snapshots, never a score or review."""
    if not HEX64.fullmatch(sha or ""):
        return None
    paths = [run / "trace/sources" / (sha + ".py")]
    paths += list(run.glob("formal-*/candidate.py"))
    paths += list(run.glob("attempts/*/candidate.py"))
    paths += [run / "workspace/candidate.py", run / "workspace/starter.py"]
    for path in paths:
        if path.is_file() and sha256_file(path) == sha:
            return path.read_bytes(), str(path)
    return None


def _round_source_sha(run: Path, round_id: str) -> str:
    if str(round_id) == "best":
        formals = [row for row in _load_formals(run)
                   if row.get("full_passed") and row.get("score") is not None
                   and row.get("evidence_verified") is not False]
        best = max(formals, key=lambda row: row["score"], default=None)
        if not best or not best.get("source_sha256"):
            raise KdaError("该运行没有可恢复的最佳合格源码")
        return best["source_sha256"]
    records = _round_records(run, _load_formals(run), _load_decisions(run))
    for record in records:
        if str(record.get("id")) == str(round_id) or str(record.get("index")) == str(round_id):
            formal = record.get("formal") or {}
            sha = formal.get("source_sha256") or record.get("output_sha256") or record.get("input_sha256")
            if sha:
                return sha
    raise KdaError(f"未找到轮次：{round_id}")


def _warm_start_plan(start_from: str, start_source: str | None) -> tuple[dict, Path, str]:
    """Resolve the exact warm-start source before a new run directory is created."""
    origin = resolve_run(start_from)
    path = Path(origin["run_directory"]).resolve()
    selector = str(start_source or "best")
    sha = selector if HEX64.fullmatch(selector) else _round_source_sha(path, selector)
    if not _resource_source(path, sha):
        raise KdaError(f"来源运行没有该源码快照：{sha}")
    return origin, path, sha


def _record_start_source(entry: dict, imported: dict) -> dict:
    """Attach warm-start provenance without importing reviews, decisions or scores."""
    entry = dict(entry)
    delivered = entry.get("starter_sha256")
    start_source = {
        "kind": "warm_start",
        "from_run": imported.get("origin_run") or (imported.get("run") or {}).get("id"),
        "from_source_sha256": imported.get("source_sha256"),
        "imported_source_sha256": imported.get("source_sha256"),
        "scores_imported": False,
        "reason": imported.get("reason") or "warm start",
    }
    if delivered and delivered != imported.get("source_sha256"):
        entry.setdefault("delivered_sha256", delivered)
    entry["starter_sha256"] = imported.get("source_sha256")
    entry["start_source"] = start_source
    target = Path(entry["run_directory"])
    config_path = target / "config.json"
    config = read_json(config_path, default={}) or {}
    config["start_source"] = start_source
    write_json(config_path, config, mode=0o644)
    provenance_path = target / "workspace/starter-provenance.json"
    provenance = read_json(provenance_path, default={}) or {}
    if not isinstance(provenance, dict):
        provenance = {}
    provenance["warm_start"] = start_source
    write_json(provenance_path, provenance, mode=0o644)
    register_run(entry)
    return entry


def restore(
    *,
    run_reference: str | None = None,
    source_sha256: str | None = None,
    round_id: str | None = None,
    source_run: str | None = None,
    expected_source_sha256: str | None = None,
    reason: str,
    dry_run: bool = False,
) -> dict:
    """Restore exact candidate bytes from this run or an explicit read-only source run.

    Only source bytes move. Reviews, decisions, scores and controller state are not
    imported; the restored SHA still needs its own review, preflight and formal
    evaluation in this run.
    """
    entry = resolve_run(run_reference)
    run = Path(entry["run_directory"]).resolve()
    if not isinstance(reason, str) or not reason.strip():
        raise KdaError("restore 需要 reason：说明依据哪条证据恢复该源码")
    origin_entry = resolve_run(source_run) if source_run else entry
    origin = Path(origin_entry["run_directory"]).resolve()
    if (source_run and entry.get("operator") and origin_entry.get("operator")
            and entry["operator"] != origin_entry["operator"]):
        raise KdaError("跨运行恢复要求同一 operator；不同算子的源码不可直接替换")
    if source_sha256 and not HEX64.fullmatch(str(source_sha256)):
        raise KdaError("source_sha256 必须是 64 位小写十六进制")
    if not source_sha256 and not round_id:
        raise KdaError("restore 需要 source_sha256 或 round")
    if not source_sha256:
        source_sha256 = _round_source_sha(origin, str(round_id))
    found = _resource_source(origin, str(source_sha256))
    if not found:
        raise KdaError(f"来源运行没有该源码快照：{source_sha256}")
    content, source_path = found
    destination = run / "workspace/candidate.py"
    previous = sha256_file(destination) if destination.is_file() else None
    if expected_source_sha256 and expected_source_sha256 != previous:
        raise KdaError("当前候选 SHA 与 expected_source_sha256 不一致；先读取当前源码再恢复")
    active = active_job(entry["id"])
    if active:
        raise KdaError(f"该运行有活动无头作业 {active.get('id')}；先 kda_job stop 再恢复")
    result = {
        "status": "preview" if dry_run else "restored",
        "run": entry,
        "source_sha256": source_sha256,
        "previous_sha256": previous,
        "source": source_path,
        "origin_run": origin_entry.get("id"),
        "cross_run": origin != run,
        "scores_imported": False,
        "review_present": (run / "source-reviews" / (source_sha256 + ".json")).is_file(),
        "reason": reason.strip(),
    }
    if previous == source_sha256 and destination.is_file():
        result.update(status="unchanged",
                      hint="候选已是该源码；审查、预检与正式评测按现有 SHA 记录复用。")
        return result
    if dry_run:
        return result
    destination.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(destination, content, mode=0o644)
    event_id = secrets.token_hex(16)
    event = {
        "schema": "hgkda.trace-event/v1",
        "id": event_id,
        "recorded_at": utcnow(),
        "kind": "source_restored",
        "operator": entry.get("operator"),
        "round_id": round_id or "restore",
        "action": "restore",
        "input_source": ({"path": "workspace/candidate.py", "sha256": previous}
                         if previous else None),
        "output_source": {"path": "workspace/candidate.py", "sha256": source_sha256},
        "source_changed": previous != source_sha256,
        "reason": reason.strip(),
        "origin": {
            "run_id": origin_entry.get("id"),
            "run_directory": str(origin),
            "snapshot": source_path,
            "cross_run": origin != run,
        },
        "scores_imported": False,
    }
    write_json(run / "trace/events" / (event_id + ".json"), event, mode=0o644)
    result["event_id"] = event_id
    result["hint"] = ("源码已恢复。审查记录按 SHA 复用；跨运行导入不携带评分、决策或其他运行的状态。"
                      if result["cross_run"] else
                      "源码已恢复；审查、预检与正式评测仍以当前源码 SHA 绑定。")
    return result


def _existing_formal(run: Path, digest_value: str) -> dict | None:
    directory = run / ("formal-" + digest_value[:12])
    if not directory.is_dir():
        return None
    feedback = read_json(directory / "performance-feedback.json", default=None)
    audit = read_json(directory / "audit-final.json", default=None)
    evidence = _formal_evidence(directory,
                                feedback if isinstance(feedback, dict) else None,
                                audit if isinstance(audit, dict) else None)
    if isinstance(feedback, dict):
        result = feedback.get("result") or {}
        audit_row = ((audit or {}).get("rows") or [{}])[0]
        return {"state": "completed", "directory": directory.name,
                "score": result.get("geo_mean"), "decision": result.get("decision"),
                "accepted": result.get("accepted"),
                "full_passed": (audit_row.get("full_passed")
                                if isinstance(audit_row, dict) else None),
                "evidence_verified": evidence["verified"],
                "evidence": evidence}
    return {
        "state": "incomplete", "directory": directory.name, "evidence": evidence,
        "operation": read_json(directory / "evaluation" / "operation.json", default=None),
        "transport_error": read_json(directory / "evaluation" / "transport-error.json", default=None),
        "files": [str(path.relative_to(run)) for path in sorted(directory.rglob("*"))
                  if path.is_file()][:20],
    }


def _formal_conflict(entry: dict, action: str, existing: dict) -> dict:
    if existing.get("state") == "completed" and (existing.get("evidence") or {}).get("verified") is False:
        return {
            "status": "blocked", "action": action, "code": "FORMAL_EVIDENCE_MISMATCH",
            "formal": existing, "run": entry,
            "reason": "正式评测声明的源码与 formal 目录内的 candidate.py 字节不一致。",
            "next_action": "先核对 formal 目录、audit-final.json 与 request.json 的来源；不要重发，也不要手动改写证据。",
        }
    if existing.get("state") == "completed":
        return {
            "status": "already_evaluated", "action": action, "reused": True,
            "source_sha256": (existing.get("evidence") or {}).get("candidate_sha256"),
            "formal": existing, "run": entry,
            "reason": "当前源码已有绑定该源码的正式评测；不要重复提交。",
            "next_action": "使用现有正式结果；需要新结论时先修改源码，或由操作方处理该正式目录。",
        }
    return {
        "status": "blocked", "action": action, "code": "FORMAL_EVALUATION_INCOMPLETE",
        "formal": existing, "run": entry,
        "reason": ("当前源码的正式评测目录已存在，但没有完成的 performance-feedback.json；"
                   "上一次调用可能已被受理或仍在运行。"),
        "next_action": ("先读取 operation.json / transport-error.json，用其中的 operation_id 查询 KGS；"
                        "确认未受理或已完成后由操作方处理该目录，禁止自动重发。"),
    }


RUN_STATUS_LABELS = {
    "prepared": ("已准备", "info"),
    "running": ("运行中", "warn"),
    "waiting_review": ("待审查", "warn"),
    "active": ("进行中", "warn"),
    "evaluated": ("已评测", "ok"),
    "evaluation_failed": ("评测未通过", "bad"),
    "target_met": ("已达标", "ok"),
    "needs_attention": ("需处理", "bad"),
    "evidence_mismatch": ("证据异常", "bad"),
    "interrupted": ("已中断", "warn"),
}
WAITING_RUN_STATUSES = {"awaiting_source_review", "awaiting_preflight_source_review"}
FAILED_RUN_STATUSES = {"requires_attention", "failed", "blocked", "error"}


def _status_value(code: str, reason: str = "", tone: str | None = None) -> dict:
    label, default_tone = RUN_STATUS_LABELS.get(code, (code, "info"))
    return {"code": code, "label": label, "tone": tone or default_tone, "reason": reason}


def _derive_run_status(*, controller: dict | None = None,
                       current_formal: dict | None = None,
                       current_unverified: dict | None = None,
                       incomplete_formal: bool = False,
                       evidence: bool = False, running: bool = False) -> dict:
    """Derive one run status from facts; controller-state is only a fallback."""
    controller = controller or {}
    controller_status = str(controller.get("status") or "")
    if running:
        return _status_value("running", "存在活动的无头作业")
    if controller_status in FAILED_RUN_STATUSES or controller.get("error"):
        return _status_value("needs_attention",
                             str(controller.get("error") or controller_status or "运行需要处理"))
    if incomplete_formal:
        return _status_value("needs_attention",
                             "正式评测目录存在但没有完成的 performance-feedback.json")
    if current_unverified:
        reason = ((current_unverified.get("evidence") or {}).get("reason")
                  or "正式评测声明的源码与 candidate.py 字节不一致")
        return _status_value("evidence_mismatch", reason)
    if current_formal:
        if (current_formal.get("accepted")
                and current_formal.get("evidence_verified") is not False):
            return _status_value("target_met", "当前源码有已接受的正式评测")
        if current_formal.get("full_passed") is False:
            return _status_value("evaluation_failed", "正式评测存在失败用例")
        return _status_value("evaluated", "正式评测已完成，尚未达标")
    if controller_status in WAITING_RUN_STATUSES:
        return _status_value("waiting_review", controller_status)
    if controller_status == "agent_generating_and_preflighting":
        return _status_value("interrupted", "上次生成/预检未留下活动作业")
    if evidence:
        return _status_value("active", "已记录轮次/决策，当前源码尚无正式评测")
    return _status_value("prepared", "尚未记录轮次或正式评测")


def _has_run_evidence(run: Path) -> bool:
    return (any((run / "trace/rounds").glob("*/round.json"))
            or any((run / "trace/decisions").glob("*.json"))
            or any(run.glob("formal-*"))
            or any((run / "attempts").glob("*/preflight.json")))


def _run_status_for_entry(entry: dict, jobs: list[dict] | None = None) -> dict:
    """Lightweight status for list views; full state_summary uses the same helper."""
    run = Path(str(entry.get("run_directory") or "")).resolve()
    controller = read_json(run / "controller-state.json", default={}) or {}
    jobs = load_jobs() if jobs is None else jobs
    running = any(job.get("run_id") == entry.get("id") and _job_running(job) for job in jobs)
    try:
        digest = sha256_file(current_source(run))
    except (KdaError, OSError):
        digest = None
    formal = _existing_formal(run, digest) if digest else None
    completed = formal if formal and formal.get("state") == "completed" else None
    unverified = completed if completed and completed.get("evidence_verified") is False else None
    return _derive_run_status(
        controller=controller,
        current_formal=completed,
        current_unverified=unverified,
        incomplete_formal=bool(formal and formal.get("state") != "completed"),
        evidence=_has_run_evidence(run),
        running=running,
    )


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


def _formal_evidence(directory: Path, feedback: dict | None, audit: dict | None) -> dict:
    """Verify a formal directory's own bytes against every declared source identity.

    The plugin only reads what the evaluator wrote. When candidate.py exists, every
    declaration must match its bytes; missing candidate bytes stay explicitly
    unverifiable instead of being treated as valid.
    """
    candidate = directory / "candidate.py"
    candidate_sha = sha256_file(candidate) if candidate.is_file() else None
    declared: list[dict] = []
    audit_row = ((audit or {}).get("rows") or [{}])[0]
    if isinstance(audit_row, dict) and audit_row.get("source_sha256"):
        declared.append({"path": "audit-final.json", "sha256": str(audit_row["source_sha256"])})
    result = (feedback or {}).get("result") or {}
    for label, container in (("performance-feedback.json", feedback or {}),
                             ("performance-feedback.json.result", result)):
        value = container.get("source_sha256") if isinstance(container, dict) else None
        if value:
            declared.append({"path": label, "sha256": str(value)})
    request = read_json(directory / "request.json", default=None)
    if isinstance(request, dict):
        sources = (request.get("implementation") or {}).get("sources") or []
        if (len(sources) == 1 and isinstance(sources[0], dict)
                and isinstance(sources[0].get("content"), str)):
            declared.append({"path": "request.json",
                             "sha256": sha256_bytes(sources[0]["content"].encode("utf8"))})
    discrepancies = [item for item in declared
                     if candidate_sha and item["sha256"] != candidate_sha]
    verified = None if candidate_sha is None else not discrepancies
    return {
        "verified": verified,
        "candidate_sha256": candidate_sha,
        "declared": declared,
        "discrepancies": discrepancies,
        "reason": ("缺少 candidate.py，无法校验证据绑定" if candidate_sha is None else
                   "正式评测声明的源码与 candidate.py 字节不一致" if discrepancies else ""),
    }


def _device_label(value) -> str | None:
    """Stable human label for a device fact without inventing a model."""
    if isinstance(value, dict):
        parts = []
        for key in ("label", "name", "model", "device_name", "gpu"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                parts.append(_device_label(item))
                break
        for key in ("arch", "compute_cap", "gfx", "target"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
                break
        if parts:
            return " · ".join(dict.fromkeys(parts))[:120]
        if value:
            return json.dumps(value, ensure_ascii=False, sort_keys=True)[:120]
        return None
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        text = str(value).strip()
        if re.search(r"\b5090\b", text, re.IGNORECASE):
            return "NVIDIA GeForce RTX 5090"
        return text[:120] if text else None
    return None


def _bare_device(value) -> bool:
    return (isinstance(value, str)
            and re.fullmatch(r"\s*(?:cuda|hip|npu)?:?\d+(?:,\d+)*\s*", value) is not None)


@lru_cache(maxsize=128)
def _host_ip(host: str) -> str | None:
    """Best-effort IPv4 for a configured machine; never invent one."""
    try:
        address = ipaddress.ip_address(host)
        return str(address)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return None
    for info in infos:
        value = info[4][0]
        try:
            if ipaddress.ip_address(value).version == 4:
                return value
        except ValueError:
            continue
    return infos[0][4][0] if infos else None


def _machine_identity(config: dict | None) -> dict:
    """Resolve host identity while preferring an explicit stable machine ID."""
    config = config or {}
    transport = config.get("transport") if isinstance(config.get("transport"), dict) else {}
    remote_host = str(transport.get("ssh_host") or "").strip()
    machine_id = str(config.get("machine_id") or transport.get("machine_id") or "").strip()
    configured_machine = str(config.get("machine") or config.get("host") or "").strip()
    host = str(configured_machine or remote_host or socket.gethostname() or "localhost").strip()
    host = host.rsplit("@", 1)[-1] or host
    ip = str(config.get("machine_ip") or transport.get("machine_ip") or "").strip()
    if not ip and remote_host:
        ip = _host_ip(host) or ""
    stable_id = machine_id or configured_machine
    label = stable_id or host
    if not stable_id and ip and ip != host:
        label += " (" + ip + ")"
    return {
        "machine": host,
        "machine_id": stable_id or None,
        "machine_ip": ip or None,
        "machine_label": label,
        "machine_key": stable_id or ip or host,
    }


def _device_identity(backend: str | None, value, machine: dict | None = None) -> dict:
    label = _device_label(value)
    backend = str(backend or "unknown").lower()
    if not label or _bare_device(label):
        label = ("型号未记录" if not label else f"型号未记录（{label}）")
    machine = machine or {"machine": None, "machine_ip": None,
                          "machine_label": "未记录机器", "machine_key": "unknown"}
    device_key = machine["machine_key"] + "|" + backend + "|" + (label or "unknown")
    return {
        "device": value,
        "device_label": label,
        "device_key": device_key,
        **machine,
    }


def _series_identity(backend: str | None, reference_kind: str | None, value,
                     machine: dict | None = None) -> dict:
    identity = _device_identity(backend, value, machine)
    identity["series_key"] = (identity["device_key"] + "|"
                              + str(reference_kind or "unknown"))
    return identity


def _load_formals(run: Path) -> list[dict]:
    rows = []
    config = read_json(run / "config.json", default={}) or {}
    machine = _machine_identity(config)
    fallback_device = (config.get("device_identity") or config.get("device_label")
                       or config.get("device"))
    for directory in sorted(run.glob("formal-*")):
        feedback = read_json(directory / "performance-feedback.json", default=None)
        audit = read_json(directory / "audit-final.json", default=None)
        if not isinstance(feedback, dict) and not isinstance(audit, dict):
            continue
        result = (feedback or {}).get("result") or {}
        audit_row = ((audit or {}).get("rows") or [{}])[0]
        device_value = result.get("device") or audit_row.get("device")
        configured_device = (config.get("device_identity") or config.get("device_label"))
        if configured_device and (not device_value or _bare_device(device_value)
                                  or (isinstance(device_value, dict)
                                      and not (device_value.get("name") or device_value.get("model")))):
            device_value = configured_device
        evidence = _formal_evidence(directory,
                                    feedback if isinstance(feedback, dict) else None,
                                    audit if isinstance(audit, dict) else None)
        declared_sha = next((item["sha256"] for item in evidence["declared"]), None)
        source_sha = declared_sha or evidence["candidate_sha256"]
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
            "backend": result.get("backend") or audit_row.get("backend"),
            "reference_kind": result.get("reference_kind") or audit_row.get("reference_kind"),
            "device": device_value or fallback_device,
            **machine,
            "harness": result.get("harness") or audit_row.get("harness"),
            "checks": audit_row.get("checks") or {},
            "cases": result.get("selected_cases") or (result.get("ranked_cases") or [])[:6],
            "case_count": len(result.get("ranked_cases") or result.get("selected_cases") or []),
            "candidate_us": (result.get("selected_cases") or [{}])[0].get("candidate_us")
            if result.get("selected_cases") else None,
            "evidence_verified": evidence["verified"],
            "evidence": evidence,
        })
    return rows


def _synthetic_round_id(prefix: str, value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "")).strip("-._") or "legacy"
    return (prefix + "-" + text)[:120]


def _formal_binding(run: Path, formal: dict) -> tuple[dict, dict | None]:
    source_sha = formal.get("source_sha256")
    review_path = run / "source-reviews" / ((source_sha or "") + ".json")
    review = {
        "present": bool(source_sha) and review_path.is_file(),
        "path": str(review_path) if source_sha and review_path.is_file() else None,
    }
    preflight = (read_json(run / "attempts" / str(source_sha) / "preflight.json", default=None)
                 if source_sha else None)
    if isinstance(preflight, dict):
        preflight = {
            "status": preflight.get("status"),
            "source_sha256": preflight.get("source_sha256"),
            "supplementary": preflight.get("supplementary"),
        }
    else:
        preflight = None
    return review, preflight


def _round_records(run: Path, formals: list[dict], decisions: dict[str, list[dict]]) -> list[dict]:
    records = []
    by_sha = {row["source_sha256"]: row for row in formals
              if row.get("source_sha256") and row.get("evidence_verified") is not False}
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
            "source_kind": "trace_round",
            "formal_binding": "source_sha" if formal else None,
            "diff_available": True,
        })
    trace_ids = {record["id"] for record in records}
    trace_inputs = {record["id"]: record.get("input_sha256")
                    for record in records if record.get("source_kind") == "trace_round"}
    used_formals = {record["formal"]["directory"] for record in records
                    if isinstance(record.get("formal"), dict) and record["formal"].get("directory")}
    # Older runs recorded decisions and formal evaluations but no trace/rounds.
    # Keep those records visible as derived rounds; never rewrite the evidence.
    # A generic round id such as "host" is split by input source, so separate
    # design decisions on different bytes do not collapse into one row.
    decision_groups: dict[tuple[str, str], list[dict]] = {}
    for round_id, items in decisions.items():
        for item in items:
            source_sha = (item.get("input_source") or {}).get("sha256") or ""
            decision_groups.setdefault((round_id, source_sha), []).append(item)
    for (round_id, input_sha), items in decision_groups.items():
        if not items:
            continue
        if round_id in trace_inputs and (not input_sha or input_sha == trace_inputs[round_id]):
            continue
        items = sorted(items, key=lambda item: item.get("recorded_at") or "")
        latest = items[-1]
        categories: list[str] = []
        evidence: list[dict] = []
        for item in items:
            for entry in item.get("evidence") or []:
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
        usage = read_json(run / "agent-calls" / round_id / "model-usage.json", default=None) if round_id else None
        identifier = _synthetic_round_id(
            "decision", (round_id or "legacy") + ("-" + input_sha[:8] if input_sha else ""))
        records.append({
            "id": identifier,
            "index": None,
            "started_at": items[0].get("recorded_at"),
            "status": "recorded",
            "error_type": None,
            "input_sha256": (latest.get("input_source") or {}).get("sha256"),
            "output_sha256": None,
            "source_changed": False,
            "method": latest.get("change") or "",
            "hypothesis": latest.get("hypothesis") or "",
            "expected": latest.get("expected") or "",
            "validation": latest.get("validation") or "",
            "evidence_categories": categories,
            "evidence": evidence,
            "review": {"present": None, "path": None, "note": "derived round has no trace review record"},
            "preflight": None,
            "formal": None,
            "usage": (usage or {}).get("result") if isinstance(usage, dict) else None,
            "source_kind": "decision",
            "formal_binding": None,
            "diff_available": False,
            "trace_round_id": round_id,
        })
    for formal in sorted(formals, key=lambda row: row.get("timestamp") or ""):
        directory = formal.get("directory")
        if not directory or directory in used_formals:
            continue
        timestamp = formal.get("timestamp") or ""
        candidates = ([] if formal.get("evidence_verified") is False else
                      [record for record in records
                       if record.get("source_kind") == "decision" and not record.get("formal")
                       and (record.get("started_at") or "") <= timestamp])
        target = max(candidates, key=lambda record: record.get("started_at") or "", default=None)
        review, preflight = _formal_binding(run, formal)
        if target is None:
            source_sha = formal.get("source_sha256")
            round_id = directory if directory not in trace_ids else _synthetic_round_id("formal", directory)
            unverified = formal.get("evidence_verified") is False
            records.append({
                "id": round_id,
                "index": None,
                "started_at": formal.get("timestamp"),
                "status": ("evidence_unverified" if unverified else
                           "baseline_evaluation" if not records else "formal_only"),
                "error_type": None,
                "input_sha256": source_sha,
                "output_sha256": source_sha,
                "source_changed": False,
                "method": "",
                "hypothesis": "",
                "expected": "",
                "validation": "",
                "evidence_categories": [],
                "evidence": [],
                "review": review,
                "preflight": preflight,
                "formal": formal,
                "usage": None,
                "source_kind": "formal",
                "formal_binding": "unverified" if unverified else "formal_only",
                "diff_available": False,
            })
        else:
            target["formal"] = formal
            target["output_sha256"] = formal.get("source_sha256")
            target["source_changed"] = bool(
                target.get("input_sha256") and target.get("input_sha256") != formal.get("source_sha256"))
            target["review"] = review
            target["preflight"] = preflight
            target["status"] = "evaluated"
            target["formal_binding"] = "time_order"
        used_formals.add(directory)
    records.sort(key=lambda record: (record.get("started_at") or "", record.get("id") or ""))
    for index, record in enumerate(records, start=1):
        record["index"] = index
    # 按时间顺序记录最佳包络；retained 只标记最终保留的最佳合格轮次。
    best = None
    best_index = None
    for index, record in enumerate(records):
        formal = record.get("formal")
        if (formal and formal.get("score") is not None and formal.get("full_passed")
                and formal.get("evidence_verified") is not False):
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
    current_formal = next((row for row in formals
                           if row.get("source_sha256") == digest
                           and row.get("evidence_verified") is not False), None)
    current_unverified = next((row for row in formals
                               if row.get("source_sha256") == digest
                               and row.get("evidence_verified") is False), None)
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
    add("design", bool(rounds), f"已记录 {len(rounds)} 轮设计/评测记录" if rounds else "尚无候选设计轮次", rounds[-1]["started_at"] if rounds else None)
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
    evaluate_detail = "当前源码尚无正式完整评测"
    if current_formal:
        evaluate_status = "done" if current_formal.get("full_passed") else "failed"
        evaluate_detail = (f"{current_formal.get('directory')}：geo_mean={current_formal.get('score')}，"
                           f"{'完整通过' if current_formal.get('full_passed') else '存在失败'}")
    elif current_unverified:
        evaluate_status = "failed"
        reason = ((current_unverified.get("evidence") or {}).get("reason")
                  or "正式评测声明的源码与 candidate.py 字节不一致")
        evaluate_detail = f"{current_unverified.get('directory')}：证据绑定校验失败（{reason}）"
    elif not preflight_ok:
        evaluate_status = "blocked"
    add(
        "evaluate", bool(current_formal), evaluate_detail,
        (current_formal or current_unverified or {}).get("timestamp"), evaluate_status,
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
    best = max((row for row in formals if row.get("full_passed") and row.get("score") is not None
                and row.get("evidence_verified") is not False),
               key=lambda row: row["score"], default=None)
    accepted_best = max((row for row in formals if row.get("accepted") and row.get("score") is not None
                         and row.get("evidence_verified") is not False),
                        key=lambda row: row["score"], default=None)
    current_candidates = [row for row in formals if row.get("source_sha256") == digest
                          and row.get("evidence_verified") is not False]
    current_formal = max(current_candidates, key=lambda row: row.get("timestamp") or "", default=None)
    unverified_formals = [row for row in formals if row.get("evidence_verified") is False]
    current_unverified = next((row for row in unverified_formals
                               if row.get("source_sha256") == digest), None)
    formal_directory = run / ("formal-" + digest[:12])
    incomplete_formal = (formal_directory.is_dir()
                         and not (formal_directory / "performance-feedback.json").is_file())
    jobs = [refresh_job(job) for job in load_jobs() if job.get("run_id") == entry.get("id")]
    running = any(_job_running(job) for job in jobs)
    active_stage = next((stage for stage in stages if stage["status"] in {"pending", "blocked", "failed"}), stages[-1])
    status = _derive_run_status(
        controller=controller,
        current_formal=current_formal,
        current_unverified=current_unverified,
        incomplete_formal=incomplete_formal,
        evidence=_has_run_evidence(run),
        running=running,
    )
    status.update(stage=active_stage["key"], detail=active_stage["detail"],
                  error=controller.get("error"))
    usage_paths = sorted((run / "agent-calls").glob("*/model-usage.json"))
    usage_results = []
    for usage_path in usage_paths:
        document = read_json(usage_path, default={}) or {}
        result = document.get("result") if isinstance(document, dict) else None
        if isinstance(result, dict):
            usage_results.append(result)
    usage_numbers = {"invocations": len(usage_results)}
    for key in ("num_turns", "duration_ms", "total_cost_usd"):
        values = [item[key] for item in usage_results if type(item.get(key)) in (int, float)]
        if values:
            usage_numbers[key] = sum(values)
    usage_numbers["reported_invocations"] = sum(bool(item.get("usage") or item.get("modelUsage")) for item in usage_results)
    usage_tokens = {}
    for item in usage_results:
        for model_usage in (item.get("modelUsage") or {}).values():
            if not isinstance(model_usage, dict):
                continue
            for key, value in model_usage.items():
                if "token" in key.lower() and type(value) is int:
                    usage_tokens[key] = usage_tokens.get(key, 0) + value
    if usage_tokens:
        usage_numbers["tokens"] = usage_tokens
    usage_numbers["invocations"] = len(usage_results)
    usage_numbers["reported_invocations"] = sum(bool(item.get("usage") or item.get("modelUsage")) for item in usage_results)
    identity = _run_device_identity(run, config)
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
            "start_source": entry.get("start_source"),
            "phase": config.get("phase"),
            "formal_cases": config.get("formal_cases"),
            "backend": config.get("backend", "ascend"),
            "reference_kind": config.get("reference_kind") or config.get("job", {}).get("reference_kind"),
            "device": identity["device"],
            "device_label": identity["device_label"],
            "device_key": identity["device_key"],
            "machine": identity["machine"],
            "machine_ip": identity["machine_ip"],
            "machine_label": identity["machine_label"],
            "machine_key": identity["machine_key"],
            "machine_id": identity.get("machine_id"),
            "harness": config.get("native") if str(config.get("backend") or "ascend").lower() in NATIVE_BACKENDS else None,
        },
        "status": status,
        "pipeline": stages,
        "summary": {
            "rounds": len(rounds),
            "formals": len(formals),
            "unverified_formals": len(unverified_formals),
            "best": best,
            "accepted_best": accepted_best,
            "current": current_formal,
            "usage": usage_numbers,
        },
        "rounds": rounds,
        "usage": usage_numbers,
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
    try:
        detail = operator_detail(distribution, operator)
    except KdaError:
        detail = {}
    runs = [entry for entry in load_registry() if entry.get("operator") == operator]
    runs.sort(key=lambda entry: entry.get("created_at") or "")
    baseline = None
    row = detail.get("index") or {}
    source = detail.get("source") or {}
    if row:
        baseline = {
            "kind": "delivered",
            "label": "交付起点",
            "score": row.get("cann_score"),
            "source_sha256": source.get("sha256"),
            "status": row.get("status"),
            "accepted": row.get("accepted"),
            "timestamp": None,
            "reference_kind": (detail.get("manifest") or {}).get("reference_kind"),
            "reference_scope": "cann",
        }
    if baseline is None and runs:
        latest = max(runs, key=lambda item: item.get("created_at") or "")
        config = read_json(Path(latest.get("run_directory", "")) / "config.json", default={}) or {}
        value = config.get("baseline")
        if isinstance(value, dict):
            baseline = {
                "kind": "task",
                "label": value.get("label") or "任务参考",
                "score": value.get("score"),
                "source_sha256": None,
                "status": None,
                "accepted": None,
                "timestamp": None,
                "reference_kind": value.get("reference_kind") or config.get("reference_kind"),
                "reference_scope": "task",
            }
    points: list[dict] = []
    attempts: list[dict] = []
    for entry in runs:
        config = read_json(Path(str(entry.get("run_directory") or "")) / "config.json",
                           default={}) or {}
        machine = _machine_identity(config)
        try:
            state = state_summary(entry.get("id"))
        except KdaError:
            continue
        used_formals = set()
        for record in state.get("rounds") or []:
            formal = record.get("formal")
            if formal and formal.get("score") is not None:
                used_formals.add(formal.get("directory"))
                backend = formal.get("backend") or state.get("run", {}).get("backend")
                reference_kind = formal.get("reference_kind") or state.get("run", {}).get("reference_kind")
                identity = _series_identity(
                    backend, reference_kind,
                    formal.get("device") or state.get("run", {}).get("device"), machine)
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
                    "evidence_verified": formal.get("evidence_verified"),
                    "backend": backend,
                    "reference_kind": reference_kind,
                    "harness": formal.get("harness"),
                    "method": record.get("method"),
                    "hypothesis": record.get("hypothesis"),
                    "evidence_categories": record.get("evidence_categories"),
                    **identity,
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
        # 直接执行的正式评测可能没有 trace round（例如同一源码的基线复测）；
        # 它们仍属于绑定源码的证据，必须出现在历史中。
        for formal in state.get("formals") or []:
            if formal.get("directory") in used_formals or formal.get("score") is None:
                continue
            backend = formal.get("backend") or state.get("run", {}).get("backend")
            reference_kind = formal.get("reference_kind") or state.get("run", {}).get("reference_kind")
            identity = _series_identity(
                backend, reference_kind,
                formal.get("device") or state.get("run", {}).get("device"), machine)
            points.append({
                "kind": "formal",
                "run_id": entry.get("id"),
                "run_created_at": entry.get("created_at"),
                "round": None,
                "round_index": None,
                "timestamp": formal.get("timestamp"),
                "score": formal.get("score"),
                "accepted": formal.get("accepted"),
                "full_passed": formal.get("full_passed"),
                "decision": formal.get("decision"),
                "source_sha256": formal.get("source_sha256"),
                "evidence_verified": formal.get("evidence_verified"),
                "backend": backend,
                "reference_kind": reference_kind,
                "harness": formal.get("harness"),
                "method": None,
                "hypothesis": None,
                "evidence_categories": [],
                **identity,
            })
        # 同一源码的重复正式评测只保留最后一次，避免历史图重复计分。
        dedup: dict[tuple, dict] = {}
        for point in points:
            if point.get("run_id") == entry.get("id"):
                dedup[(point.get("run_id"), point.get("source_sha256"))] = point
        points = [point for point in points if point.get("run_id") != entry.get("id")] + list(dedup.values())
    points.sort(key=lambda item: (item.get("series_key") or "", item.get("timestamp") or "",
                                  item.get("run_id") or "", item.get("round") or ""))
    running: dict[str, float | None] = {}
    best_index_by_series: dict[str, int] = {}
    for index, point in enumerate(points):
        series = point.get("series_key") or "unknown"
        best = running.get(series)
        if (point.get("full_passed") and point.get("score") is not None
                and point.get("evidence_verified") is not False):
            if best is None or point["score"] >= best:
                best = point["score"]
                best_index_by_series[series] = index
        running[series] = best
        point["best_so_far"] = best
    for index, point in enumerate(points):
        series = point.get("series_key") or "unknown"
        point["retained"] = index == best_index_by_series.get(series)
    series_rows: dict[str, dict] = {}
    for point in points:
        key = point.get("series_key") or "unknown"
        row = series_rows.setdefault(key, {
            "key": key,
            "backend": point.get("backend"),
            "reference_kind": point.get("reference_kind"),
            "device": point.get("device"),
            "device_key": point.get("device_key"),
            "device_label": point.get("device_label"),
            "machine": point.get("machine"),
            "machine_ip": point.get("machine_ip"),
            "machine_label": point.get("machine_label"),
            "machine_key": point.get("machine_key"),
            "points": 0,
            "best": None,
            "best_point": None,
            "first_at": point.get("timestamp"),
            "last_at": point.get("timestamp"),
        })
        row["points"] += 1
        row["last_at"] = max(row["last_at"] or "", point.get("timestamp") or "")
        if (point.get("full_passed") and point.get("score") is not None
                and point.get("evidence_verified") is not False):
            if row["best"] is None or point["score"] >= row["best"]:
                row["best"] = point["score"]
                row["best_point"] = point
    series = sorted(series_rows.values(), key=lambda item: (item.get("first_at") or "", item["key"]))
    attempts.sort(key=lambda item: item.get("timestamp") or "")
    last_series = points[-1].get("series_key") if points else None
    return {
        "schema": "kda.history/v1",
        "operator": operator,
        "generated_at": utcnow(),
        "baseline": baseline,
        "points": points[-limit:] if limit and len(points) > limit else points,
        "total_points": len(points),
        "attempts": attempts[-limit:] if limit else attempts,
        "best": max((point for point in points
                     if point.get("series_key") == last_series
                     and point.get("evidence_verified") is not False),
                    key=lambda item: item.get("score") or float("-inf"), default=None),
        "best_by_series": {key: score for key, score in running.items() if score is not None},
        "series": series,
        "devices": sorted({point.get("device_label") for point in points if point.get("device_label")}),
        "machines": sorted({point.get("machine_label") for point in points if point.get("machine_label")}),
        "reference_kinds": sorted({point.get("reference_kind") for point in points if point.get("reference_kind")}),
        "runs": [
            {
                "id": entry.get("id"),
                "created_at": entry.get("created_at"),
                "run_directory": entry.get("run_directory"),
            }
            for entry in runs
        ],
        "note": "分数来自各运行目录内绑定源码的正式评测 geo_mean；只在同一 backend、device 和 reference_kind 的 series 内可比。不同 GPU/设备或参考类别分段显示，不互相连比；交付起点取自 operators/index.json 的 CANN 基线。",
    }


def overview(distribution: Path | None = None, *, recent_limit: int = 20) -> dict:
    """跨算子汇总交付起点、正式评测点与未计分尝试。

    只按算子聚合绑定当前源码的正式评测；交付起点来自交付索引，
    是独立参考，不与其他算子的曲线混合比较。
    """
    distribution = distribution or resolve_distribution()
    rows = operator_rows(distribution)
    runs = load_registry()
    jobs = load_jobs()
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
        "unverified_points": 0,
    }
    for row in rows:
        name = row.get("operator")
        try:
            history = operator_history(name, distribution=distribution)
        except KdaError:
            history = {"points": [], "attempts": [], "best": None, "best_by_series": {},
                       "series": [], "devices": [], "reference_kinds": []}
        points = history.get("points") or []
        attempts_rows = history.get("attempts") or []
        formal = len(points)
        attempts = len(attempts_rows)
        unverified = sum(1 for point in points if point.get("evidence_verified") is False)
        stamps = [point.get("timestamp") for point in points if point.get("timestamp")]
        stamps += [attempt.get("timestamp") for attempt in attempts_rows if attempt.get("timestamp")]
        last_at = max(stamps) if stamps else None
        best_point = history.get("best")
        if best_point is None:
            series_with_best = [item for item in history.get("series") or []
                                if item.get("best_point")]
            if series_with_best:
                best_point = max(series_with_best,
                                 key=lambda item: item.get("last_at") or "").get("best_point")
        operator_runs = [entry for entry in runs if entry.get("operator") == name]
        latest_entry = max(operator_runs, key=lambda item: item.get("created_at") or "", default=None)
        latest_status = _run_status_for_entry(latest_entry, jobs) if latest_entry else None
        for point in points:
            recent.append({
                "operator": name,
                "run_id": point.get("run_id"),
                "round": point.get("round"),
                "round_index": point.get("round_index"),
                "timestamp": point.get("timestamp"),
                "score": point.get("score"),
                "accepted": point.get("accepted"),
                "full_passed": point.get("full_passed"),
                "decision": point.get("decision"),
                "source_sha256": point.get("source_sha256"),
                "evidence_verified": point.get("evidence_verified"),
                "backend": point.get("backend"),
                "reference_kind": point.get("reference_kind"),
                "device": point.get("device"),
                "device_label": point.get("device_label"),
                "device_key": point.get("device_key"),
                "machine": point.get("machine"),
                "machine_ip": point.get("machine_ip"),
                "machine_label": point.get("machine_label"),
                "machine_key": point.get("machine_key"),
                "series_key": point.get("series_key"),
                "method": point.get("method"),
            })
        if row.get("accepted"):
            totals["accepted"] += 1
        totals["formal_points"] += formal
        totals["attempts"] += attempts
        totals["unverified_points"] += unverified
        operators.append({
            "operator": name,
            "status": row.get("status"),
            "accepted": bool(row.get("accepted")),
            "cann_score": row.get("cann_score"),
            "runs": len(operator_runs),
            "latest_run_id": latest_entry.get("id") if latest_entry else None,
            "latest_run_status": latest_status,
            "formal_points": formal,
            "attempts": attempts,
            "unverified_points": unverified,
            "best_score": best_point.get("score") if best_point else None,
            "best_full_passed": bool(best_point and best_point.get("full_passed")),
            "best_run_id": best_point.get("run_id") if best_point else None,
            "best_round": best_point.get("round") if best_point else None,
            "best_reference_kind": best_point.get("reference_kind") if best_point else None,
            "best_device": best_point.get("device_label") if best_point else None,
            "best_device_key": best_point.get("device_key") if best_point else None,
            "best_machine": best_point.get("machine_label") if best_point else None,
            "best_machine_key": best_point.get("machine_key") if best_point else None,
            "best_series_key": best_point.get("series_key") if best_point else None,
            "best_by_series": history.get("best_by_series") or {},
            "series": history.get("series") or [],
            "devices": history.get("devices") or [],
            "device_count": len(history.get("devices") or []),
            "reference_kinds": history.get("reference_kinds") or [],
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
        "note": "每行只汇总绑定源码的正式评测；best 只取最近 series（backend/device/reference_kind）内的最佳，不同 GPU/设备或参考类别不互相比较；交付起点来自 operators/index.json 的 CANN 基线，不连入曲线。",
    }


def device_overview(distribution: Path | None = None) -> dict:
    """Group operators and runs by backend/device for the device view."""
    data = overview(distribution)
    runs = list_runs().get("runs") or []
    groups: dict[str, dict] = {}

    def group(key: str, backend=None, label=None, device=None,
              machine_key=None, machine_label=None, machine=None, machine_ip=None,
              machine_id=None):
        return groups.setdefault(key, {
            "key": key,
            "backend": backend,
            "device_label": label,
            "device": device,
            "machine_key": machine_key,
            "machine_label": machine_label,
            "machine": machine,
            "machine_ip": machine_ip,
            "machine_id": machine_id,
            "reference_kinds": set(),
            "operators": [],
            "runs": [],
            "last_at": None,
        })

    for row in data.get("operators") or []:
        for series in row.get("series") or []:
            key = series.get("device_key") or "unknown"
            item = group(key, series.get("backend"), series.get("device_label"),
                         series.get("device"), series.get("machine_key"),
                         series.get("machine_label"), series.get("machine"),
                         series.get("machine_ip"), series.get("machine_id"))
            item["reference_kinds"].add(series.get("reference_kind"))
            item["operators"].append({
                "operator": row.get("operator"),
                "best_score": series.get("best"),
                "reference_kind": series.get("reference_kind"),
                "series_key": series.get("key"),
                "formal_points": series.get("points", 0),
                "runs": 0,
            })
            item["last_at"] = max(item["last_at"] or "", series.get("last_at") or "")
    for run in runs:
        item = group(run.get("device_key") or "unknown", run.get("backend"), run.get("device_label"),
                     run.get("device"), run.get("machine_key"), run.get("machine_label"),
                     run.get("machine"), run.get("machine_ip"), run.get("machine_id"))
        item["runs"].append({
            "id": run.get("id"),
            "operator": run.get("operator"),
            "status": run.get("status"),
            "created_at": run.get("created_at"),
            "policy": run.get("policy"),
        })
        item["last_at"] = max(item["last_at"] or "", run.get("created_at") or "")
        for operator in item["operators"]:
            if operator.get("operator") == run.get("operator"):
                operator["runs"] += 1
    devices = []
    for item in groups.values():
        item["reference_kinds"] = sorted(value for value in item["reference_kinds"] if value)
        item["operator_count"] = len({row.get("operator") for row in item["operators"]})
        item["formal_points"] = sum(row.get("formal_points") or 0 for row in item["operators"])
        item["operators"].sort(key=lambda row: (row.get("best_score") is None,
                                                -(row.get("best_score") or 0.0),
                                                row.get("operator") or "",
                                                row.get("reference_kind") or ""))
        devices.append(item)
    devices.sort(key=lambda item: (item.get("last_at") or "", item["key"]), reverse=True)
    return {
        "schema": "kda.devices/v1",
        "generated_at": utcnow(),
        "distribution": str(distribution or resolve_distribution()) if (distribution or resolve_distribution()) else None,
        "devices": devices,
        "totals": {
            "machines": len({item.get("machine_key") for item in devices if item.get("machine_key")}),
            "devices": len(devices),
            "runs": len(runs),
            "operators": len({row.get("operator") for item in devices
                               for row in item.get("operators") or []}),
            "formal_points": sum(item.get("formal_points") or 0 for item in devices),
        },
        "note": "一个设备条目只组合同一 backend 与设备标识；不同 GPU/设备不合并。算子最佳分数仍限定在同一 reference_kind 内。",
    }


def _run_device_identity(run: Path, config: dict) -> dict:
    backend = config.get("backend")
    value = config.get("device_identity") or config.get("device_label")
    if not value or _bare_device(value):
        for directory in sorted(run.glob("formal-*"), key=lambda path: path.stat().st_mtime, reverse=True):
            feedback = read_json(directory / "performance-feedback.json", default=None) or {}
            audit = read_json(directory / "audit-final.json", default=None) or {}
            row = ((audit.get("rows") or [{}])[0] if isinstance(audit, dict) else {}) or {}
            recorded = (feedback.get("result") or {}).get("device") or row.get("device")
            if recorded:
                value = recorded
                if not _bare_device(recorded):
                    break
    return _device_identity(backend, value or config.get("device"),
                            _machine_identity(config))


def list_runs(operator: str | None = None) -> dict:
    rows = load_registry()
    if operator:
        rows = [row for row in rows if row.get("operator") == operator]
    rows = sorted(rows, key=lambda row: row.get("created_at") or "", reverse=True)
    jobs = load_jobs()
    enriched = []
    for entry in rows:
        run = Path(str(entry.get("run_directory") or "")).resolve()
        config = read_json(run / "config.json", default={}) or {}
        identity = _run_device_identity(run, config)
        enriched.append({**entry, "status": _run_status_for_entry(entry, jobs),
                         "backend": config.get("backend"),
                         "device": identity["device"],
                         "device_key": identity["device_key"],
                         "device_label": identity["device_label"],
                         "machine": identity["machine"],
                         "machine_ip": identity["machine_ip"],
                         "machine_label": identity["machine_label"],
                         "machine_key": identity["machine_key"]})
    rows = enriched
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


def _transport_probe(argv: list[str], timeout: int = 10) -> dict:
    try:
        completed = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, timeout=timeout, check=False)
    except FileNotFoundError:
        return {"ok": False, "error": "executable not found: " + argv[0]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "probe timed out after " + str(timeout) + "s"}
    error = completed.stderr.decode("utf8", "replace").strip()[-600:]
    return {"ok": completed.returncode == 0, "returncode": completed.returncode,
            "error": error or None}


def remote_device_check(backend: str, document: dict) -> dict:
    transport = document.get("transport") or {}
    connect = min(int(transport.get("connect_timeout") or 10), 10)
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=" + str(connect)]
    if transport.get("ssh_port") is not None:
        ssh += ["-p", str(int(transport["ssh_port"]))]
    if transport.get("ssh_key"):
        ssh += ["-i", str(Path(str(transport["ssh_key"])).expanduser())]
    if transport.get("strict_host_key"):
        ssh += ["-o", "StrictHostKeyChecking=yes"]
    ssh.append(str(transport["ssh_host"]))
    ssh_status = _transport_probe(ssh + ["true"])
    runtime = str(transport.get("container_runtime") or "docker")
    container_command = shlex.join([runtime, "exec", str(transport["container"]), "true"])
    container_status = _transport_probe(ssh + [container_command]) if ssh_status["ok"] else None
    ok = bool(ssh_status["ok"] and container_status and container_status["ok"])
    hint = None
    if not ssh_status["ok"]:
        hint = ("SSH 不可达或未配置免交互登录（BatchMode）；确认 ssh_config、密钥与网络。"
                "密码/私钥口令不写入环境文件。")
    elif container_status and not container_status["ok"]:
        hint = f"SSH 可用，但容器内执行失败：{container_status.get('error') or 'exit ' + str(container_status.get('returncode'))}"
    return {
        "ok": ok,
        "backend": backend,
        "scope": "remote",
        "ssh": dict(ssh_status, host=transport["ssh_host"]),
        "container": dict(container_status or {"ok": None, "error": "not probed"},
                          name=transport["container"], runtime=runtime),
        "remote_root": transport["remote_root"],
        "hint": hint,
    }


def device_check(document: dict | None) -> dict:
    backend = str((document or {}).get("backend") or "ascend").lower()
    if backend not in NATIVE_BACKENDS:
        return {"ok": None, "backend": backend, "detail": "由 runtime 设备动作执行时检查"}
    if (document or {}).get("transport"):
        try:
            return remote_device_check(backend, document)
        except (KdaError, AttributeError, TypeError) as error:
            return {"ok": False, "backend": backend, "scope": "remote", "hint": str(error)}
    index = str((document or {}).get("device", "0")).split(",")[0].strip() or "0"
    try:
        pid1 = Path("/proc/1/comm").read_text().strip()
    except OSError:
        pid1 = None
    capeff = None
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("CapEff:"):
                capeff = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    if backend == "dcu":
        kfd = Path("/dev/kfd").exists()
        nodes = sorted(str(path) for path in Path("/dev/dri").glob("renderD*"))
        present = kfd and bool(nodes)
        return {
            "ok": present,
            "backend": "dcu",
            "device": index,
            "kfd": kfd,
            "nodes": nodes,
            "pid1": pid1,
            "capeff": capeff,
            "hint": None if present else
                    "MCP 进程看不到 /dev/kfd 或 /dev/dri/renderD*；Host 可能运行在 bwrap 等沙箱中。"
                    "设备动作需在非沙箱 Host 或 danger-full-access 下运行。",
        }
    nodes = sorted(str(path) for path in Path("/dev").glob("nvidia*"))
    present = Path("/dev/nvidia" + index).exists() or Path("/dev/nvidiactl").exists()
    return {
        "ok": present,
        "backend": "nvidia",
        "device": index,
        "nodes": nodes,
        "pid1": pid1,
        "capeff": capeff,
        "hint": None if present else
                "MCP 进程看不到 /dev/nvidia*；Host 可能运行在 bwrap 等沙箱中。"
                "设备动作需在非沙箱 Host 或 danger-full-access 下运行。",
    }


def harness_status() -> dict:
    kind = harness_kind()
    if kind == "dsh":
        profile = dsh_profile()
        item = {"kind": "dsh", "profile": profile, "ok": False}
        try:
            prefix = dsh_launch_prefix()
            item["path"] = prefix[-1]
            plugin = _check_dsh_profile(profile)
            item["plugin"] = str(plugin)
            item["plugin_version"] = str((read_json(plugin / "package.json", default={}) or {}).get("version") or "")
            item["ok"] = True
        except Exception as error:  # noqa: BLE001 - doctor reports, never raises
            item["error"] = f"{type(error).__name__}: {error}"
        return item
    binary = os.environ.get("KDA_HARNESS_BIN") or "omp"
    path = shutil.which(binary)
    return {"kind": "omp", "bin": binary, "path": path, "ok": bool(path)}


def doctor(distribution: Path | None = None) -> dict:
    distribution = distribution or resolve_distribution()
    probe = hgkda_import_probe(distribution)
    root = operators_root(distribution)
    index = operator_index(distribution) if distribution else {"rows": []}
    config = read_config()
    configured_environment = config.get("environment")
    task_runs = 0
    for entry in load_registry():
        value = read_json(Path(entry.get("run_directory", "")) / "config.json", default={}) or {}
        if str(value.get("mode") or "") == "task":
            task_runs += 1
    document, environment_path = _find_environment(None, distribution)
    discovery = None if environment_path else discover_environment()
    checks = {
        "distribution": {
            "ok": bool(distribution),
            "path": str(distribution) if distribution else None,
            "detail": "包含 hgkda 与 operators" if distribution else "设置 HGKDA_DISTRIBUTION，或调用 kda_configure 保存分发根",
        },
        "hgkda_import": probe,
        "operators": {
            "ok": bool(root and (root / "index.json").is_file()),
            "path": str(root) if root else None,
            "rows": len(index.get("rows") or []),
            "accepted": sum(1 for row in index.get("rows") or [] if row.get("accepted")),
        },
        "state_home": {"ok": True, "path": str(state_home())},
        "tasks": {"ok": task_runs > 0, "count": task_runs},
        "config": {
            "ok": True,
            "path": str(config_path()),
            "present": bool(config),
            "distribution": bool(config.get("distribution")),
            "environment": bool(configured_environment),
        },
        "dashboard": dashboard_status(),
        "harness": harness_status(),
        "device": device_check(document),
        "discovery": discovery,
        "environment": {
            "variable": os.environ.get("HGKDA_ENVIRONMENT"),
            "configured": str(configured_environment) if configured_environment else None,
            "backend": str((document or {}).get("backend") or "ascend"),
            "reference_kind": (document or {}).get("reference_kind"),
            "local": str(state_home() / "environment.json"),
            "present": document is not None,
            "path": str(environment_path) if environment_path else None,
        },
    }
    delivery_ready = all([checks["distribution"]["ok"], probe["ok"], checks["operators"]["ok"]])
    ready = delivery_ready or task_runs > 0
    return {"status": "ready" if ready else "needs_attention",
            "mode": "delivery" if delivery_ready else ("task" if task_runs else "none"),
            "version": PLUGIN_VERSION, "checks": checks}

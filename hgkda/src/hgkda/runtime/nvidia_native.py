"""Shared helpers for the pinned native NVIDIA evaluation path.

The harness is host-provided and pinned by SHA; this module only runs it and
normalizes its JSON. It performs no Ascend/KGS/docker action.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
from pathlib import Path


def read(path: Path):
    return json.loads(Path(path).read_bytes())


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf8").splitlines() if line.strip()]


def save(path: Path, value) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf8")


def native(config: dict) -> dict:
    block = config.get("native") or {}
    missing = [key for key in ("harness", "harness_sha256", "operator_directory", "request", "reference")
               if not block.get(key)]
    assert not missing, "nvidia run config is missing native fields: " + ", ".join(missing)
    return block


def harness_env(config: dict, workdir: Path) -> dict:
    env = dict(os.environ)
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "OMP_NUM_THREADS": "1",
        "CUDA_VISIBLE_DEVICES": str(config.get("device", "0")),
        "TRITON_CACHE_DIR": str(Path(workdir) / "triton-cache"),
    })
    if config.get("device_pythonpath"):
        env["PYTHONPATH"] = str(config["device_pythonpath"])
    env.update({str(key): str(value) for key, value in (config.get("device_environment") or {}).items()})
    return env


def require_device(config: dict) -> None:
    index = str(config.get("device", "0")).split(",")[0].strip() or "0"
    if Path("/dev/nvidia" + index).exists() or Path("/dev/nvidiactl").exists():
        return
    raise SystemExit(
        "NVIDIA device nodes are not visible to this process (/dev/nvidia%s missing). "
        "The MCP server is likely inside a sandbox that drops /dev; run the DSH Host/MCP "
        "outside bwrap or grant device access before preflight/evaluate." % index)


@contextlib.contextmanager
def device_lock(config: dict):
    path = config.get("lock")
    if not path:
        yield
        return
    import fcntl
    with Path(path).expanduser().open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def run_harness(config: dict, arguments: list, log_path: Path, *, timeout: int | None = None) -> tuple[int, list[str]]:
    block = native(config)
    harness = Path(block["harness"]).expanduser()
    assert harness.is_file(), "native harness not found: " + str(harness)
    assert sha(harness) == block["harness_sha256"], "native harness changed: " + str(harness)
    command = [str(config["device_python"]), str(harness), *map(str, arguments)]
    limit = timeout or int(config.get("device_timeout") or 1800)
    with Path(log_path).open("xb") as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                                env=harness_env(config, Path(log_path).parent), timeout=limit)
    return result.returncode, command


def verify_source(config: dict, source: Path, output: Path) -> tuple[int, dict, list[str], str]:
    """Run the harness verify layer; return code, JSON, command, log path."""
    require_device(config)
    block = native(config)
    output = Path(output)
    if output.exists():
        raise SystemExit("output exists: " + str(output))
    log_path = output.with_suffix(".log")
    code, command = run_harness(config, [
        "verify", "--operator-dir", block["operator_directory"],
        "--source", str(source), "--output", str(output),
    ], log_path)
    value = read(output) if output.is_file() else {}
    return code, value, command, str(log_path)


def evaluate_source(config: dict, request: Path, output: Path) -> tuple[int, dict, list[str], str]:
    """Run the harness evaluate layer; return code, JSON, command, log path."""
    require_device(config)
    block = native(config)
    output = Path(output)
    if output.exists():
        raise SystemExit("output exists: " + str(output))
    log_path = output.with_name(output.name + ".log")
    code, command = run_harness(config, [
        "evaluate", "--operator-dir", block["operator_directory"],
        "--request", str(request), "--output", str(output),
    ], log_path)
    value = read(output / "result.json") if (output / "result.json").is_file() else {}
    return code, value, command, str(log_path)

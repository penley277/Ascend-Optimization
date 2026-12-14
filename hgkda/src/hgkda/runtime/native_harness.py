"""Shared helpers for pinned native evaluation on NVIDIA GPU and Hygon DCU.

The harness is host-provided and pinned by SHA; this module runs it locally or
through an explicit SSH/container transport and normalizes its JSON. It performs
no Ascend/KGS action. Backend-specific differences are limited to visible-device
variables and device-node checks.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

NATIVE_BACKENDS = {"nvidia", "dcu"}


def backend(config: dict) -> str:
    value = str(config.get("backend") or "nvidia").lower()
    return value if value in NATIVE_BACKENDS else "nvidia"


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
    assert not missing, f"{backend(config)} run config is missing native fields: " + ", ".join(missing)
    return block


def remote_transport(config: dict) -> dict | None:
    """Explicit SSH/container transport for a harness that runs on a remote server.

    Only transport moves; the harness, contract bytes and settings stay pinned by
    SHA on both sides. Absent, every action keeps running the harness locally.
    The driver defaults to the packaged stdlib helper, so a native run becomes
    remote by adding a transport block, not by installing another program.
    """
    block = (config.get("native") or {}).get("transport")
    if not block:
        return None
    missing = [key for key in ("ssh_host", "container", "remote_root", "device_python")
               if not block.get(key)]
    assert not missing, "native transport is missing fields: " + ", ".join(missing)
    assert block.get("harness_sha256") in (None, native(config).get("harness_sha256")), \
        "native transport harness_sha256 disagrees with the pinned harness"
    driver = Path(str(block.get("driver") or Path(__file__).with_name("remote_driver.py"))).expanduser()
    assert driver.is_file(), "native transport driver not found: " + str(driver)
    assert sha(driver) == str(block.get("driver_sha256") or sha(driver)), "native transport driver changed: " + str(driver)
    for key in ("ssh_host", "container", "remote_root", "device_python"):
        assert "\n" not in str(block[key]), "native transport field must be a single line: " + key
    runtime = str(block.get("container_runtime") or "docker")
    assert runtime in {"docker", "podman"}, "native transport container_runtime must be docker or podman"
    return {**block, "driver": driver, "container_runtime": runtime}


def remote_transport_env(config: dict) -> dict:
    block = remote_transport(config) or {}
    return {str(key): str(value) for key, value in (block.get("environment") or {}).items()}


def transport_arguments(block: dict) -> list[str]:
    arguments = ["--container-runtime", str(block.get("container_runtime") or "docker")]
    if block.get("ssh_port") is not None:
        arguments += ["--ssh-port", str(int(block["ssh_port"]))]
    if block.get("ssh_key"):
        arguments += ["--ssh-key", str(Path(str(block["ssh_key"])).expanduser())]
    if block.get("strict_host_key"):
        arguments += ["--strict-host-key"]
    if block.get("connect_timeout") is not None:
        arguments += ["--connect-timeout", str(int(block["connect_timeout"]))]
    for key, value in (block.get("remote_environment") or {}).items():
        arguments += ["--remote-env", str(key) + "=" + str(value)]
    return arguments


def harness_env(config: dict, workdir: Path) -> dict:
    env = dict(os.environ)
    device = str(config.get("device", "0"))
    visible = {"ROCR_VISIBLE_DEVICES": device, "HIP_VISIBLE_DEVICES": device} \
        if backend(config) == "dcu" else {"CUDA_VISIBLE_DEVICES": device}
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "OMP_NUM_THREADS": "1",
        "TRITON_CACHE_DIR": str(Path(workdir) / "triton-cache"),
        **visible,
    })
    if config.get("device_pythonpath"):
        env["PYTHONPATH"] = str(config["device_pythonpath"])
    env.update({str(key): str(value) for key, value in (config.get("device_environment") or {}).items()})
    if remote_transport(config):
        # The remote container runs the harness; a local HGKDA_/KGS switch must
        # not leak into the transport driver's argument list.
        for key in list(env):
            if key.startswith(("HGKDA_", "KDA_", "KGS_")):
                env.pop(key, None)
    return env


DEVICE_PROGRAM = (
    "import json,torch\n"
    "if not torch.cuda.is_available(): raise SystemExit(3)\n"
    "p=torch.cuda.get_device_properties(torch.cuda.current_device())\n"
    "print(json.dumps({'name':p.name,'compute_cap':str(p.major)+'.'+str(p.minor),"
    "'total_memory':p.total_memory,'backend':'dcu' if getattr(torch.version,'hip',None) else 'nvidia'}))\n"
)


def query_device(config: dict) -> dict | None:
    """Best-effort local device fingerprint; remote targets must report their own."""
    if remote_transport(config):
        return None
    python = config.get("device_python")
    if not python:
        return None
    run = Path(config.get("run_directory") or ".")
    try:
        result = subprocess.run([str(python), "-X", "utf8", "-c", DEVICE_PROGRAM],
                                capture_output=True, text=True, timeout=30,
                                env=harness_env(config, run))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        value = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    return value if isinstance(value, dict) and value.get("name") else None


def device_identity(config: dict, value):
    """Return a model-bearing device fact when the harness only reports cuda:N."""
    if isinstance(value, dict) and (value.get("name") or value.get("model")):
        return value
    if isinstance(value, str) and value.strip() and not re.fullmatch(
            r"\s*(?:cuda|hip|npu)?:?\d+(?:,\d+)*\s*", value):
        return value
    configured = config.get("device_identity") or config.get("device_label")
    if configured:
        return configured
    return query_device(config) or value


def require_device(config: dict) -> None:
    if remote_transport(config):
        return
    index = str(config.get("device", "0")).split(",")[0].strip() or "0"
    if backend(config) == "dcu":
        nodes = sorted(str(path) for path in Path("/dev/dri").glob("renderD*"))
        if Path("/dev/kfd").exists() and nodes:
            return
        raise SystemExit(
            "Hygon DCU device nodes are not visible to this process (/dev/kfd or "
            "/dev/dri/renderD* missing). The MCP server is likely inside a sandbox that "
            "drops /dev; run the DSH Host/MCP outside bwrap or grant device access before "
            "preflight/evaluate.")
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
    transport = remote_transport(config)
    if transport:
        work = remote_work_parent(config, output)
        relative = output.relative_to(Path(config["run_directory"]).resolve()).as_posix()
        name = Path(relative).name
        code, command = run_remote(config, "verify", work, source=source, work=work,
                                   output=name, log_path=log_path,
                                   local_output=output)
        return code, read(output) if output.is_file() else {}, command, str(log_path)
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
    transport = remote_transport(config)
    if transport:
        work = remote_work_parent(config, output)
        relative = output.relative_to(Path(config["run_directory"]).resolve()).as_posix()
        name = Path(relative).name
        code, command = run_remote(config, "evaluate", work, request=request, work=work,
                                   output=name, log_path=log_path, local_output=output)
        result_file = output / "result.json"
        return code, read(result_file) if result_file.is_file() else {}, command, str(log_path)
    code, command = run_harness(config, [
        "evaluate", "--operator-dir", block["operator_directory"],
        "--request", str(request), "--output", str(output),
    ], log_path)
    value = read(output / "result.json") if (output / "result.json").is_file() else {}
    return code, value, command, str(log_path)


# ------------------------------------------------------------ remote harness


def remote_work_parent(config: dict, local: Path) -> str:
    """Remote directory for one run-relative output path (parent of its leaf)."""
    transport, run = remote_transport(config), Path(config["run_directory"]).resolve()
    assert transport, "remote harness requested without a transport block"
    local = Path(local).resolve()
    assert local.is_relative_to(run), "remote output must live inside the run directory: " + str(local)
    root = str(transport["remote_root"]).rstrip("/")
    parent = local.relative_to(run).parent.as_posix()
    return root + "/runs/" + run.name + ("/" + parent if parent else "")


def run_remote(config: dict, verb: str, remote_dir: str, *, source=None, request=None,
               work: str | None = None, output: str | None = None, local_output: Path | None = None,
               log_path: Path) -> tuple[int, list[str]]:
    """Drive the pinned transport helper; local log and exit code stay HG-KDA's."""
    transport = remote_transport(config)
    block = native(config)
    assert verb in {"verify", "evaluate"}, verb
    timeout = int(config.get("device_timeout") or 1800)
    arguments = [str(transport["driver"]), verb,
                 "--ssh-host", str(transport["ssh_host"]),
                 "--container", str(transport["container"]),
                 "--remote-root", str(transport["remote_root"]),
                 "--device-python", str(transport["device_python"]),
                 "--work", work or remote_dir, "--timeout", str(timeout),
                 *transport_arguments(transport)]
    # The remote side re-pushes the frozen tree and pinned harness before the
    # action, so a stale remote copy can never serve a result.
    arguments += ["--operator-dir", str(block["operator_directory"]),
                  "--harness", str(block["harness"]),
                  "--source" if verb == "verify" else "--request", str(source or request)]
    if output and local_output:
        arguments += ["--output", output, "--local-output", str(local_output)]
    command = [str(transport.get("driver_python") or sys.executable), "-X", "utf8", *arguments]
    env = dict(os.environ, **harness_env(config, Path(log_path).parent), **remote_transport_env(config))
    with Path(log_path).open("xb") as log:
        try:
            code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=env,
                                  check=False, timeout=timeout + 600).returncode
        except subprocess.TimeoutExpired:
            code = 124
    return code, command


def setup_remote(config: dict, log_path: Path) -> tuple[int, list[str]]:
    """Validate SSH/container access and prepare the remote root before an action."""
    transport, block = remote_transport(config), native(config)
    assert transport, "remote setup requested without a transport block"
    command = [str(transport.get("driver_python") or sys.executable), "-X", "utf8", str(transport["driver"]), "setup",
               "--ssh-host", str(transport["ssh_host"]), "--container", str(transport["container"]),
               "--remote-root", str(transport["remote_root"]),
               "--device-python", str(transport["device_python"]),
               "--timeout", str(int(config.get("device_timeout") or 1800)),
               *transport_arguments(transport),
               "--operator-dir", str(block["operator_directory"]), "--harness", str(block["harness"])]
    env = dict(os.environ, **harness_env(config, Path(log_path).parent), **remote_transport_env(config))
    with Path(log_path).open("ab") as log:
        code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=env,
                              check=False, timeout=1800).returncode
    return code, command
"""Drive a pinned native harness inside a remote SSH/container target.

The control host runs this standard-library driver locally. It pushes the exact
frozen operator tree, harness, source, and request to a new directory under an
explicit remote root, runs the harness inside the configured container, and
brings the harness JSON back. Only transport moves: the harness, contract bytes,
and settings stay pinned by SHA on both sides.

Passwords and key passphrases are never accepted here. Configure the system
OpenSSH client (agent, keys, or `~/.ssh/config`) before starting a remote run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

SKIP_NAMES = {"__pycache__", ".git", ".hg", ".svn"}


class TransportError(Exception):
    pass


def sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def single_line(value, name: str) -> str:
    text = str(value)
    if not text or "\n" in text or "\r" in text:
        raise TransportError(name + " must be a nonempty single-line value")
    return text


def ssh_argv(args) -> list[str]:
    host = single_line(args.ssh_host, "ssh_host")
    if host.startswith("-") or any(ch.isspace() for ch in host):
        raise TransportError("ssh_host must not start with a hyphen or contain whitespace")
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=" + str(args.connect_timeout)]
    if args.ssh_port is not None:
        argv += ["-p", str(args.ssh_port)]
    if args.ssh_key:
        argv += ["-i", str(Path(args.ssh_key).expanduser())]
    if args.strict_host_key:
        argv += ["-o", "StrictHostKeyChecking=yes"]
    argv.append(host)
    return argv


def container_argv(args, script: str, *, stdin: bool) -> list[str]:
    runtime = args.container_runtime
    argv = [runtime, "exec"]
    if stdin:
        argv.append("-i")
    for item in args.remote_env or []:
        if "=" not in item or item.split("=", 1)[0].strip() == "":
            raise TransportError("remote environment must use NAME=VALUE")
        argv += ["-e", item]
    argv.append(single_line(args.container, "container"))
    argv += ["bash", "-lc", script]
    return argv


def remote_command(args, script: str, *, stdin: bool = False) -> list[str]:
    return ssh_argv(args) + [shlex.join(container_argv(args, script, stdin=stdin))]


def run_checked(argv: list[str], *, timeout: int, stdin_data: bytes | None = None,
                stdout=None) -> subprocess.CompletedProcess:
    try:
        if stdin_data is None:
            return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=stdout,
                                  stderr=None, check=False, timeout=timeout)
        return subprocess.run(argv, input=stdin_data, stdout=stdout,
                              stderr=None, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise TransportError("remote transport timed out after " + str(timeout) + "s") from error


def remote_script(args, script: str, *, timeout: int, stdin_data: bytes | None = None,
                  stdout=None) -> subprocess.CompletedProcess:
    return run_checked(remote_command(args, "set -euo pipefail\n" + script, stdin=stdin_data is not None),
                       timeout=timeout, stdin_data=stdin_data, stdout=stdout)


def push_file(args, source: Path, remote: str, *, timeout: int) -> str:
    data = Path(source).read_bytes()
    script = "mkdir -p -- " + shlex.quote(posixpath.dirname(remote)) + "\ncat > " + shlex.quote(remote)
    result = remote_script(args, script, timeout=timeout, stdin_data=data)
    if result.returncode != 0:
        raise TransportError("failed to push " + str(source) + " to " + remote)
    return sha_file(source)


def _tar_filter(info: tarfile.TarInfo):
    parts = Path(info.name).parts
    if SKIP_NAMES.intersection(parts) or info.name.endswith(".pyc"):
        return None
    if info.isdev() or info.isfifo():
        return None
    if info.issym() or info.islnk():
        target = str(info.linkname)
        if posixpath.isabs(target) or ".." in posixpath.normpath(target).split("/"):
            return None
    return info


TREE_DIGEST_PROGRAM = (
    "import hashlib,os,sys\n"
    "root=sys.argv[1];digest=hashlib.sha256()\n"
    "for dirpath,dirs,files in os.walk(root):\n"
    " dirs[:]=sorted(d for d in dirs if d not in {'__pycache__','.git','.hg','.svn'})\n"
    " for name in sorted(files):\n"
    "  if name.endswith('.pyc'): continue\n"
    "  path=os.path.join(dirpath,name); rel=os.path.relpath(path,root).replace(os.sep,'/')\n"
    "  data=hashlib.sha256(open(path,'rb').read()).hexdigest()\n"
    "  digest.update(rel.encode());digest.update(b'\\0');digest.update(data.encode());digest.update(b'\\0')\n"
    "print(digest.hexdigest())\n"
)


def tree_digest(root: Path) -> str:
    root = Path(root)
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_NAMES)
        for name in sorted(filenames):
            if name.endswith(".pyc"):
                continue
            path = Path(dirpath) / name
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            digest.update(relative.encode("utf8"))
            digest.update(b"\0")
            digest.update(sha_file(path).encode("ascii"))
            digest.update(b"\0")
    return digest.hexdigest()


def push_tree(args, source: Path, remote: str, *, timeout: int) -> None:
    source = Path(source).resolve()
    if not source.is_dir():
        raise TransportError("local tree is not a directory: " + str(source))
    script = ("rm -rf -- " + shlex.quote(remote) + "\nmkdir -p -- " + shlex.quote(remote)
              + "\ntar -C " + shlex.quote(remote) + " -xf -")
    process = subprocess.Popen(remote_command(args, script, stdin=True), stdin=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=process.stdin, mode="w|") as archive:
            archive.add(source, arcname=".", recursive=True, filter=_tar_filter)
        process.stdin.close()
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as error:
            process.kill()
            raise TransportError("remote tree push timed out") from error
    except BrokenPipeError as error:
        raise TransportError("remote tree push ended early") from error
    finally:
        if process.poll() is None:
            process.kill()
    if code != 0:
        raise TransportError("failed to push tree " + str(source) + " to " + remote)


def push_source(args, source: Path, remote: str, *, timeout: int) -> str:
    source = Path(source).resolve()
    if not source.is_file():
        raise TransportError("local file is missing: " + str(source))
    return push_file(args, source, remote, timeout=timeout)


def _safe_extract(archive: tarfile.TarFile, destination: Path) -> None:
    destination = destination.resolve()
    for member in archive:
        target = (destination / member.name).resolve()
        if not target.is_relative_to(destination):
            raise TransportError("archive member escapes destination: " + member.name)
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if member.isreg():
            extracted = archive.extractfile(member)
            if extracted is None:
                raise TransportError("archive member has no data: " + member.name)
            with target.open("xb") as handle:
                for chunk in iter(lambda: extracted.read(1024 * 1024), b""):
                    handle.write(chunk)
            if member.mode:
                target.chmod(member.mode & 0o777)
        elif member.issym():
            link = str(member.linkname)
            if posixpath.isabs(link) or ".." in posixpath.normpath(link).split("/"):
                raise TransportError("archive link escapes destination: " + member.name)
            target.symlink_to(member.linkname)
        elif member.islnk():
            link = str(member.linkname)
            if posixpath.isabs(link) or ".." in posixpath.normpath(link).split("/"):
                raise TransportError("archive link escapes destination: " + member.name)
            source = (destination / link).resolve()
            if not source.is_relative_to(destination):
                raise TransportError("archive link escapes destination: " + member.name)
            os.link(source, target)
        else:
            raise TransportError("unsupported archive member: " + member.name)


def pull_tree(args, remote: str, local: Path, *, timeout: int) -> None:
    local = Path(local)
    if local.exists():
        raise TransportError("local output exists: " + str(local))
    command = remote_command(args, "tar -C " + shlex.quote(remote) + " -cf - .")
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    try:
        assert process.stdout is not None
        with tarfile.open(fileobj=process.stdout, mode="r|*") as archive:
            _safe_extract(archive, local)
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as error:
            process.kill()
            raise TransportError("remote tree pull timed out") from error
    finally:
        if process.poll() is None:
            process.kill()
    if code != 0:
        raise TransportError("failed to pull tree " + remote + " to " + str(local))


def pull_file(args, remote: str, local: Path, *, timeout: int) -> None:
    local = Path(local)
    if local.exists():
        raise TransportError("local output exists: " + str(local))
    local.parent.mkdir(parents=True, exist_ok=True)
    with local.open("xb") as handle:
        result = remote_script(args, "cat -- " + shlex.quote(remote), timeout=timeout, stdout=handle)
    if result.returncode != 0:
        local.unlink(missing_ok=True)
        raise TransportError("failed to pull file " + remote + " to " + str(local))


def remote_tree_digest(args, path: str, *, timeout: int) -> str:
    script = shlex.join([str(args.device_python), "-X", "utf8", "-c", TREE_DIGEST_PROGRAM, path])
    result = subprocess.run(remote_command(args, script), stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=timeout)
    if result.returncode != 0:
        raise TransportError("remote operator tree SHA check failed: "
                             + result.stderr.decode("utf8", "replace")[-800:])
    return result.stdout.decode("utf8").strip()


def remote_hashes(args, paths: list[str], *, timeout: int) -> dict[str, str]:
    program = ("import hashlib,json,sys\n"
               "print(json.dumps({p:hashlib.sha256(open(p,'rb').read()).hexdigest() for p in sys.argv[1:]}))\n")
    script = shlex.join([str(args.device_python), "-X", "utf8", "-c", program, *paths])
    try:
        result = subprocess.run(remote_command(args, script), stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise TransportError("remote SHA check timed out") from error
    if result.returncode != 0:
        raise TransportError("remote SHA check failed: " + result.stderr.decode("utf8", "replace")[-800:])
    return json.loads(result.stdout.decode("utf8"))


def require_work_under_root(args) -> str:
    root = posixpath.normpath(str(args.remote_root).rstrip("/") or "/")
    if not posixpath.isabs(root):
        raise TransportError("remote_root must be an absolute path")
    work = posixpath.normpath(str(args.work))
    if not posixpath.isabs(work) or not (work == root or work.startswith(root + "/")):
        raise TransportError("work must be inside remote_root")
    return work


def prepare_work(args) -> str:
    work = require_work_under_root(args)
    script = "rm -rf -- " + shlex.quote(work) + "\nmkdir -p -- " + shlex.quote(work)
    result = remote_script(args, script, timeout=args.timeout + 120)
    if result.returncode != 0:
        raise TransportError("failed to create remote work directory " + work)
    return work


def copy_inputs(args, work: str) -> dict[str, str]:
    timeout = args.timeout + 120
    operator = args.operator_dir
    if not Path(operator).is_dir():
        raise TransportError("operator-dir is not a directory: " + str(operator))
    operator_remote = posixpath.join(work, "operator")
    push_tree(args, Path(operator), operator_remote, timeout=timeout)
    operator_digest = tree_digest(Path(operator))
    remote_digest = remote_tree_digest(args, operator_remote, timeout=timeout)
    if remote_digest != operator_digest:
        raise TransportError("remote operator tree SHA mismatch")
    harness = push_source(args, Path(args.harness), posixpath.join(work, "harness.py"), timeout=timeout)
    hashes = {"harness.py": harness}
    if args.source is not None:
        hashes["source.py"] = push_source(args, Path(args.source), posixpath.join(work, "source.py"), timeout=timeout)
    if args.request is not None:
        hashes["request.json"] = push_source(args, Path(args.request), posixpath.join(work, "request.json"), timeout=timeout)
    paths = [posixpath.join(work, name) for name in hashes]
    remote = remote_hashes(args, paths, timeout=timeout)
    for path in paths:
        name = posixpath.basename(path)
        if remote.get(path) != hashes[name]:
            raise TransportError("remote SHA mismatch for " + name)
    hashes["operator"] = operator_digest
    return hashes


def harness_script(args, work: str, verb: str) -> str:
    output = posixpath.join(work, args.output)
    common = [str(args.device_python), "-X", "utf8", posixpath.join(work, "harness.py"), verb,
              "--operator-dir", posixpath.join(work, "operator")]
    if verb == "verify":
        common += ["--source", posixpath.join(work, "source.py")]
    else:
        common += ["--request", posixpath.join(work, "request.json")]
    common += ["--output", output]
    return "cd " + shlex.quote(work) + "\nexec " + shlex.join(common)


def write_report(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def set_identity(args, work: str) -> dict:
    return {
        "schema": "hgkda.remote-transport/v1",
        "verb": args.verb,
        "ssh_host": args.ssh_host,
        "container": args.container,
        "container_runtime": args.container_runtime,
        "remote_root": args.remote_root,
        "work": work,
        "device_python": args.device_python,
    }


def command_setup(args) -> int:
    root = posixpath.normpath(str(args.remote_root).rstrip("/") or "/")
    if not posixpath.isabs(root):
        raise TransportError("remote_root must be an absolute path")
    script = "mkdir -p -- " + shlex.quote(root.rstrip("/") + "/runs") + "\n" + shlex.join(
        [str(args.device_python), "-c", "import sys; sys.exit(0)"])
    result = remote_script(args, script, timeout=args.timeout + 120)
    if result.returncode != 0:
        raise TransportError("remote setup failed for " + root)
    print(json.dumps({"status": "completed", "remote_root": root, "container": args.container}))
    return 0


def command_work(args) -> int:
    if Path(args.local_output).exists():
        raise TransportError("local output exists: " + str(args.local_output))
    work = prepare_work(args)
    hashes = copy_inputs(args, work)
    report = dict(set_identity(args, work), hashes=hashes)
    report_path = Path(str(args.local_output) + ".transport.json")
    write_report(report_path, report)
    result = remote_script(args, harness_script(args, work, args.verb), timeout=args.timeout + 120)
    remote_output = posixpath.join(work, args.output)
    try:
        if args.verb == "verify":
            pull_file(args, str(remote_output), Path(args.local_output), timeout=args.timeout + 120)
        else:
            pull_tree(args, str(remote_output), Path(args.local_output), timeout=args.timeout + 120)
    except TransportError:
        if result.returncode == 0:
            raise
    return result.returncode


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("verb", choices=["setup", "verify", "evaluate"])
    p.add_argument("--ssh-host", required=True)
    p.add_argument("--container", required=True)
    p.add_argument("--remote-root", required=True)
    p.add_argument("--device-python", required=True)
    p.add_argument("--container-runtime", default="docker", choices=["docker", "podman"])
    p.add_argument("--remote-env", action="append", default=[])
    p.add_argument("--ssh-port", type=int)
    p.add_argument("--ssh-key")
    p.add_argument("--strict-host-key", action="store_true")
    p.add_argument("--connect-timeout", type=int, default=15)
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--work")
    p.add_argument("--operator-dir")
    p.add_argument("--harness")
    p.add_argument("--source")
    p.add_argument("--request")
    p.add_argument("--output")
    p.add_argument("--local-output")
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.ssh_port is not None and not 1 <= args.ssh_port <= 65535:
            raise TransportError("ssh_port must be 1..65535")
        if args.connect_timeout <= 0 or args.timeout <= 0:
            raise TransportError("timeouts must be positive")
        if args.verb == "setup":
            return command_setup(args)
        missing = [name for name, value in [
            ("work", args.work), ("operator-dir", args.operator_dir), ("harness", args.harness),
            ("output", args.output), ("local-output", args.local_output),
        ] if not value]
        if args.verb == "verify" and not args.source:
            missing.append("source")
        if args.verb == "evaluate" and not args.request:
            missing.append("request")
        if missing:
            raise TransportError("missing required arguments: " + ", ".join(missing))
        return command_work(args)
    except (TransportError, OSError, ValueError, tarfile.TarError) as error:
        print("remote transport: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

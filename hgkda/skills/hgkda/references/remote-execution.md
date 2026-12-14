# Remote server execution

Use a remote server when the model and the plugin run on a control host but the
device, native harness, and container live on another Linux machine. The control
host owns source, contracts, reviews, run directories, and the dashboard; the
remote server owns only the device execution.

Remote mode is supported for the native backends (NVIDIA GPU and Hygon DCU)
`preflight` and `evaluate`. Ascend `pair`/`simulate` and KGS evaluation keep their
existing deployment: the KGS service must be reachable, and the configured
container must be local to the process that runs `hgkda.runtime`.

## Environment

Add one explicit `transport` block to the native environment:

```json
{
  "backend": "nvidia",
  "device": "0",
  "device_python": "/usr/bin/python3",
  "native_harness": "/local/control/host/nvidia-native-harness/harness.py",
  "reference_kind": "native_pytorch",
  "lock": "/local/control/host/device.lock",
  "transport": {
    "ssh_host": "gpu-server",
    "ssh_port": 22,
    "ssh_key": "~/.ssh/id_ed25519",
    "strict_host_key": true,
    "container": "cuda-env",
    "container_runtime": "docker",
    "remote_root": "/srv/hgkda",
    "device_python": "/opt/venv/bin/python",
    "remote_environment": {"TRITON_CACHE_DIR": "/tmp/triton"}
  }
}
```

| Field | Meaning |
| --- | --- |
| `ssh_host` | OpenSSH host or alias; no whitespace or leading `-` |
| `ssh_port`, `ssh_key` | Optional port and private-key path for the system `ssh` client |
| `strict_host_key` | `true` enables strict host-key checking; omitted keeps the client config |
| `container` | Container on the remote server; `docker`/`podman` `exec` runs the harness |
| `container_runtime` | `docker` (default) or `podman` |
| `remote_root` | Absolute remote directory; every remote work directory lives below it |
| `device_python` | Interpreter **inside the remote container** |
| `driver_python` | Optional interpreter on the control host for the packaged driver; defaults to the running Python |
| `remote_environment` | Env `NAME=VALUE` pairs passed to the container |
| `environment` | Env pairs for the local driver process only |
| `driver`, `driver_sha256` | Optional override; defaults to the packaged `remote_driver.py` |

`native_harness`, `operator` delivery, `references/pytorch`, and the run directory
remain local control-host paths. `device_python` at the top level is only used by
local native execution; remote execution uses `transport.device_python`.

The top-level `native_harness` is still a local file and is pinned by SHA. The
delivery's operator directory is pushed with it.

## What the driver does

`hgkda.runtime` invokes the packaged standard-library driver on the control host.
The driver path and SHA-256 are recorded in the run; editing it after `prepare`
rejects the run.
For every `verify`/`evaluate` it:

1. creates a fresh directory under `<remote_root>/runs/<run>/<action>/`;
2. streams the frozen operator tree and harness there and checks their SHA-256;
3. streams the frozen source or request and checks its SHA-256;
4. runs the pinned harness inside the container with the remote interpreter;
5. pulls the harness JSON (or the complete evaluation directory) back;
6. writes `*.transport.json` beside the local output with host, container,
   remote work directory, and the pushed hashes.

A stale remote copy is never reused: the work directory is recreated for each
action. The remote side executes only the pinned harness; candidates are still
written by the model, and formal scores are still bound to the local source SHA.

## Preconditions

- The control host can run `ssh` non-interactively (`BatchMode=yes`): keys, agent,
  or `~/.ssh/config`. Passwords and private-key passphrases are not accepted in
  the environment or on the command line.
- The remote container is running, has `bash` and `tar`, and `device_python` can
  import the installed Triton/torch stack.
- `<remote_root>` is writable inside the container, and the runtime can create
  `tar` streams from it.
- The harness version and SHA are unchanged on both sides. The harness is uploaded as
  one file, so keep it self-contained or declare a single-file wrapper.

Run `kda_doctor` before a remote run. With a transport block it probes
`ssh ... true` and `<runtime> exec <container> true` with a short timeout instead
of requiring local `/dev/nvidia*` or `/dev/kfd`. A sandboxed MCP Host without
network or `ssh` access reports the probe failure; run the Host outside the
sandbox or on the remote server itself.

## Evidence boundaries

Remote transport moves bytes and runs the same pinned harness; it does not change
the measurement scope. NVIDIA scores stay `native_pytorch`, Hygon DCU scores stay
`dcu_native_pytorch`, and CANN records stay separate. Profiler evidence
(`ncu`/`nsys`, `rocprof`) is still collected separately and remains diagnostic.
Do not copy a remote result into another backend's record or compare scores across
backends.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `SSH 不可达` in doctor | `ssh -o BatchMode=yes <host> true`; key permissions, alias, port |
| Container probe fails | `docker/podman exec <container> true`; runtime and container name |
| `remote SHA mismatch` | Harness/source changed between push and check; rerun without editing |
| `work must be inside remote_root` | Use the absolute `remote_root` and the run's generated work path |
| `failed to push tree` | Remote root permissions, free space, and `tar` in the container |
| `native harness produced no result.json` | Harness failed remotely; inspect the local log and `*.transport.json` |

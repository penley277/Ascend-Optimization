# Backends and migration

## Ascend delivery

Environment JSON: `container`, `device`, `device_python`, `sdk`, `lock`, `kgs_server`.
`pair` uses paired profiling; `simulate` uses `msprof op simulator`; `preflight`
captures compiled artifacts and supplementary checks; `evaluate` submits the full
KGS contract. Scores are CANN-relative and bound to the frozen delivery.

## NVIDIA delivery

Environment JSON: `backend: "nvidia"`, `device`, `device_python`, `native_harness`,
`reference_kind: "native_pytorch"`, optional `lock`, `harness_version`.

- `preflight` runs the pinned harness `verify`.
- `evaluate` runs `verify` plus the full-call timing contract and writes
  `performance-feedback.json` and `audit-final.json`.
- The harness version and SHA are recorded in the run, feedback, and audit.
- Scores are PyTorch-relative; never compare them with CANN records or present
  them as Ascend evidence.
- `pair` and `simulate` are blocked. ncu/nsys evidence is diagnostic only.
- `/dev/nvidia*` must be visible to the MCP process. bwrap or `CapEff=0` hosts
  must run the Host outside the sandbox; the skill does not elevate privileges.

## Hygon DCU delivery

Environment JSON: `backend: "dcu"`, `device`, `device_python`, `native_harness`,
`reference_kind: "dcu_native_pytorch"`, optional `lock`, `harness_version`,
`device_pythonpath`, `device_environment`.

- `preflight` runs the pinned harness `verify`.
- `evaluate` runs `verify` plus the full-call timing contract and writes
  `performance-feedback.json` and `audit-final.json`.
- The harness version and SHA are recorded in the run, feedback, and audit; the
  harness process receives `ROCR_VISIBLE_DEVICES` and `HIP_VISIBLE_DEVICES`.
- Scores are PyTorch-relative on the same DCU; never compare them with CANN records,
  `native_pytorch` NVIDIA records, or present them as Ascend evidence.
- `pair` and `simulate` are blocked. `rocprof`/`rocprofv3` and `rocprof-sys` evidence is
  diagnostic only.
- `/dev/kfd` and at least one `/dev/dri/renderD*` must be visible to the MCP process.
  bwrap or `CapEff=0` hosts must run the Host outside the sandbox; the skill does not
  elevate privileges.

## Remote server execution

Native backends can keep the model, plugin, source, reviews, and run directory on a
control host while the device and pinned harness run on another Linux server. Add
one `transport` block to the environment:

```json
{
  "backend": "nvidia",
  "device": "0",
  "device_python": "/usr/bin/python3",
  "native_harness": "/control/host/native-harness/harness.py",
  "reference_kind": "native_pytorch",
  "transport": {
    "ssh_host": "gpu-server",
    "ssh_key": "~/.ssh/id_ed25519",
    "container": "cuda-env",
    "container_runtime": "docker",
    "remote_root": "/srv/hgkda",
    "device_python": "/opt/venv/bin/python"
  }
}
```

- `kda_start` records the transport host, container, runtime, and remote root.
- `preflight` and `evaluate` use the packaged standard-library transport driver:
  fresh remote work directory, frozen operator/harness/source/request push with
  SHA-256 checks, remote harness execution, JSON pull-back.
- `native_harness` and the delivery remain local control-host files; the top-level
  `device_python` is unused for remote execution. `transport.device_python` is the
  remote container interpreter.
- `kda_doctor` probes `ssh ... true` and `<runtime> exec <container> true` with a
  short timeout instead of requiring local `/dev/nvidia*` or `/dev/kfd`.
- Password and key-passphrase prompts are rejected. Configure OpenSSH keys/agent or
  `~/.ssh/config`; set `strict_host_key` when the host key is known.
- Scores and reference kinds do not change: `native_pytorch` and
  `dcu_native_pytorch` records stay separate from CANN and from each other.
- Ascend `pair`/`simulate` still require a locally reachable container and KGS
  service; remote transport currently covers native `preflight`/`evaluate`.

## Migration

- Performance numbers, tile/grid constants, launch fast paths, and profiler evidence
  do not transfer between devices.
- Source is portable only when it stays strict Triton and device-neutral. Do not carry
  the `torch_npu` stream path, Ascend launcher ABI, Ascend tile/grid constants, or
  `msprof` branches as the primary path on NVIDIA/DCU; rewrite launch, current-stream,
  device selection, and tile/grid for the target. Keep an Ascend branch only when it is
  explicitly unreachable on the target.
- To migrate to Ascend, create a new Ascend run from the candidate SHA, run Ascend
  preflight and KGS evaluation, and compare only against the CANN baseline.
- To migrate to another NVIDIA GPU, rerun the same pinned harness; scores remain
  within `native_pytorch` but must be remeasured on the target device.
- To migrate to Hygon DCU, create a new DCU run from the candidate SHA, run DCU
  preflight and native evaluation, and compare only within `dcu_native_pytorch`.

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

## Migration

- Performance numbers, tile/grid constants, launch fast paths, and ncu/nsys evidence
  do not transfer between devices.
- Source is portable only when it stays strict Triton and device-neutral; keep the
  `torch_npu` stream path and the generic Triton fallback.
- To migrate to Ascend, create a new Ascend run from the candidate SHA, run Ascend
  preflight and KGS evaluation, and compare only against the CANN baseline.
- To migrate to another NVIDIA GPU, rerun the same pinned harness; scores remain
  within `native_pytorch` but must be remeasured on the target device.

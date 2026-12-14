# Cross-backend portability

Backends: nvidia, dcu

An Ascend/CANN delivery is a contract and numerical reference on NVIDIA or Hygon DCU,
not a prior best for that device. Performance conclusions, launch wrappers, tile/grid
constants, UB footprints, and profiler branches do not transfer.

## Non-transferable paths

Treat these as blocking until rewritten for the target:

- `torch_npu` / `torch.npu` / `_npu_` current-stream and device bridges used as the
  primary launch path; `npu_stream` and `ASCEND_RT_VISIBLE_DEVICES` assumptions.
- `triton.backends.ascend`, `enable_msprof_register_tensor`, `msprof` branches, and
  Ascend launcher positional/tuple ABI.
- UB-sized tiles (for example 32768-element tiles), 40-core grid constants, and
  Ascend-specific loop bounds copied from a delivered kernel.

A guarded `torch_npu` import for an explicit Ascend-only branch is informational, not a
target launch path; it must never be the path measured on NVIDIA/DCU.

## Required rewrite

1. Read `starter-provenance.json` and `context-brief.json` `portability`. If
   `source_backend` differs from `execution_backend`, the starter is a reference source.
2. Replace the launch and current-stream lookup with the target's installed Triton
   driver or `torch.cuda.current_stream()` (ROCm PyTorch also exposes CUDA APIs).
3. Derive grid, tile, and occupancy from target device properties (SM/wavefront count,
   register/shared-memory limits, LDS); do not inherit Ascend UB or core-count constants.
4. Keep strict Triton for all device computation, copies, layout changes, and fallbacks.
   Vendor libraries (CANN/Ascend C, CUDA, ROCm) remain reference-only.
5. Record the portability rewrite as a pre-change decision, then measure. A slow or
   failed first run caused by an Ascend wrapper is a portability defect, not a target
   baseline; do not tune around it or report it as a regression.

`hgkda gate --backend <nvidia|dcu>` reports blocking paths. The packaged review and
native preflight return `portability_required` until they are removed or isolated.

Scores remain scoped: `native_pytorch` (NVIDIA), `dcu_native_pytorch` (Hygon DCU), and
CANN/Ascend records never mix.

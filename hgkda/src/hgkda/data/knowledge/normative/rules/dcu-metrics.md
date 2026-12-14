# Hygon DCU metrics and optimization hypotheses

Backends: dcu

These thresholds are versioned heuristics for `rocprof`/`rocprofv3` counters, not
learned universal laws. Counters are sampled or replayed values; they do not become
instruction execution time or formal latency.

## Execution units

- Waves/wavefronts replace Ascend programs; occupancy is limited by registers, LDS, and
  workgroup size.
- CU/MFMA units replace Vector/Cube: inspect matrix instructions, precision, and
  accumulator paths under the fixed contract.
- LDS is the on-chip scratch space; tile growth trades LDS occupancy against reuse.
- L2/DRAM traffic is counted in bytes and sectors; coalescing and transaction width
  matter more than raw address arithmetic.
- Atomics serialize contended updates in scatter; conflict-free writes can still be
  slow when lowering scalarizes lanes.

## Investigation thresholds

- Memory-pipeline or DRAM utilization >= 0.7: inspect coalescing, transaction width,
  repeated traffic, cache reuse, tile footprint, and compute overlap.
- Compute/MFMA utilization >= 0.7: inspect instruction mix, precision path, accumulator
  layout, and achieved occupancy.
- Scalar/control or address-generation activity >= 0.5: inspect dynamic indexing,
  loop-carried values, wave count, and per-lane address arithmetic.
- Low occupancy with high utilization: inspect register/LDS pressure and workgroup
  geometry before shrinking tiles.

Crossing a threshold prioritizes investigation; it does not establish the bottleneck.
A lower value does not rule one out. `rocprof` replay perturbs caches and durations.

## Launch and measurement

- Use the target's Triton AMD/ROCm path and current HIP stream; do not reuse Ascend
  launcher ABI or UB-derived geometry.
- Collect `rocprofv3 --sys-trace` or `rocprof-sys` for call structure; `--pmc` for
  focused counters. Keep raw databases and exports.
- Full-call timing comes from the pinned native harness; profiler and replay time are
  diagnostic only. Overlapping queue/kernel intervals are never summed into latency.
- Record the DCU model, DTK/ROCm, driver, Triton, and clock state with every capture.

## Knowledge scope

Ascend records suggest mechanisms but not DCU timings, tiles, or acceptance. Promote a
DCU record from `draft` only after a source-bound DCU capture and formal evaluation;
keep negative results and their scope.

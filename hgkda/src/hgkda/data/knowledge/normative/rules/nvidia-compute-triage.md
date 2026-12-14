# NVIDIA ComputeTriage entry

Backends: nvidia

This is the NVIDIA path's top-down triage procedure, adapted from the
[NVIDIA ComputeTriage guide](https://docs.nvidia.com/nsight-compute/ComputeTriage/index.html)
(reviewed 2026-12-14). It routes investigation; it does not replace the source-level
Decisions 3-7 or the pinned native full-call evaluation.

## Ground rules

- Kernel duration is the ground truth; SOL percentages may fall while the kernel gets
  faster when total work is reduced.
- Keep capture settings stable while comparing runs.
- Start from the smallest representative workload, then restore the full workload.
- Focus on the single largest limiter; never optimize from one metric in isolation.
- Apply one targeted refactor, re-profile immediately, and keep or revert by measured
  duration.
- Re-evaluate the dominant limiter on each GPU generation.

## Decision path

| Decision | Question | Primary evidence | Route |
| --- | --- | --- | --- |
| 0 | Are metrics trustworthy? | `ncu` vs `nsys` duration, metric ranges, release/lineinfo, replay/clock/cache controls | fix collection and re-collect |
| 1 | Is the workload too small? | `launch__waves_per_multiprocessor`, `launch__block_size`, achieved occupancy | scale independent work across blocks |
| 2 | Latency or throughput limited? | `sm__throughput`, `gpu__compute_memory_throughput`, `smsp__issue_active` | 3 / 4 / 5 / 7 |
| 2A | Is dispatch/orchestration the bottleneck? | dispatch-to-launch gap, GPU idle/wait, serialized copies | fix submission cadence and dependencies |
| 3 | What prevents issue? | issue per cycle, eligible warps, stall reasons, occupancy limiters, bytes in flight | reduce the dominant stall or raise ILP |
| 4 | Which compute pipeline? | `sm__pipe_*`, `sm__inst_executed_pipe_*`, SASS mix | reduce pressure on the dominant pipe |
| 5 | Which memory mechanism? | L1TEX wavefronts, sectors/request, bytes/sector, local traffic, L2 atoms, bank conflicts | coalescing/layout, stores, spills, atomics |
| 6 | Which source lines? | Source Counters, absolute stall/instruction counts, SASS counters | localize and change one mechanism |
| 7 | Near architectural limits? | expected limiter within ~80% of peak, imbalance ratios | stop micro-optimization; change algorithm |

Practical thresholds used by the packaged router: low `< 60%`, high `>= 80%`, issue
starvation `< 20%`, occupancy low `< 60%`, dispatch/idle `>= 10%`, duration ratio
outside `0.5..2.0` is suspect. These are heuristics, not laws.

## Packaged routing

`hgkda triage --facts facts.json` returns `hgkda.triage/v1` for Decisions 0-2 and
points to the source-level branch. Missing metrics are reported as `needs_evidence`;
the router never invents values.

```json
{
  "backend": "nvidia",
  "duration": {"ncu": 1.20, "nsys": 1.25, "unit": "ms"},
  "flags": {"metrics_plausible": true, "release_build": true, "lineinfo": true,
            "replay": "kernel", "clock_control": "default", "cache_control": "default"},
  "metrics": {
    "launch__waves_per_multiprocessor": 1.4,
    "launch__block_size": 256,
    "sm__warps_active.avg.pct_of_peak_sustained_active": 72,
    "sm__throughput.avg.pct_of_peak_sustained_elapsed": 35,
    "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed": 30,
    "smsp__issue_active.avg.pct_of_peak_sustained_active": 18
  }
}
```

```sh
hgkda triage --facts facts.json --output triage.json
```

The machine-readable map is
`data/knowledge/triage/nvidia-compute-triage.json`; its SHA is recorded in the result.

## Wiki linkage

Mechanism records may carry `triage: ["decision-4", ...]`; the index exposes these as
`triage/<decision>` tags. Records remain evidence-bound; the tag is navigation, not a
validated causal claim.

| Decision | Mechanism candidates (Ascend observations; transfer the mechanism, not timings/tiles) |
| --- | --- |
| 0 | `reference-stability` |
| 2 | `selu-compiled-launch-path` |
| 3 | `log10-regions-wait-transfer` |
| 4 | `expm1-precision-buffer`, `gemm-reuse-direction` |
| 5/6 | `log10-layout-and-streaming`, `gemm-reuse-direction`, `qkv-layout-precision`, `scatter-scalarized-lowering` |

Search without a backend filter to include these Ascend-scoped records, or read them by
their `mechanism/<type>/<id>` wiki id. NVIDIA/DCU draft records are separate.

## Collection validity

`ncu` default replay locks clocks and replays kernels; `nsys` does not. Cross-tool
comparisons and system-representative behavior need explicit controls
(`--clock-control none`, application/range replay, `--cache-control none`) recorded with
the report. Replay duration is diagnostic; formal performance remains the pinned native
full-call contract.

# Ascend NPU backend

Read the [backend contract](README.md) first. This page records only the Ascend-specific
collection, evidence semantics, and evaluation path.

## Declaration

| Item | Ascend |
| --- | --- |
| Device family | Ascend 910B-class NPU |
| Collection | `msprof op` |
| Simulator | `msprof op simulator`; newer documentation calls it `msopprof` |
| Instruction listing | simulator CSV plus per-core trace |
| Timeline | simulator trace with Ascend pipeline lanes |
| Compiled IR | `ttir`, `bcmlir`, `npubin` |
| Reference | CANN libraries and identified Ascend C implementations |
| Formal evaluation | KGS full contract plus bound supplementary checks |
| Upstream FlagGems | packaged `runtime upstream-test` with the configured device env |

Initialize CANN, the device environment, ownership locks, and the target container before
collection. Use exclusive device access. Keep logs, caches, and environments outside the
repository.

## Identity and collection

Fix the operator, input case, source SHA, contract, reference provenance, device, CANN
version, Triton version, and `torch_npu` version. Historical captures are not
current-source evidence.

Paired collection runs the candidate and the frozen reference on the same input:

```sh
python -m hgkda.runtime pair --config /path/run/config.json --case <case>
```

`compare` then reads both sides' `collection.json` and CSV under the same `spec.json`.
When one call launches several kernels, preserve every device task and CSV; the
comparison retains kernel distributions, task counts, totals, and names. One task
duration is not a multi-kernel call latency. Full scores come from KGS.

Simulator collection selects one discovered kernel explicitly:

```sh
python -m hgkda.runtime.collect_simulator --kernel-name <discovered-symbol> ...
```

Record why that kernel was chosen. Missing captures remain explicit missing stages. Do
not substitute historical filenames or reuse a prediction from a different source/case.

## Evidence mapping

| Normalized evidence | Ascend source | Command |
| --- | --- | --- |
| Paired | `OpBasicInfo.csv`, `PipeUtilization.csv`, `Memory.csv`, related CSVs | `hgkda compare` |
| Instruction listing | simulator instruction CSV/trace | simulator parser; `hgkda hotspots` |
| Timeline | simulator trace, same kernel/core | `hgkda regions --trace`, `hgkda timeline` |
| Compiled IR | actual `ttir`/`bcmlir`/`npubin` | `runtime capture-compiled`, `runtime compare-ir` |
| Roofline | PMU-derived curves and empirical envelopes | `hgkda roofline` |
| Evaluation | KGS result, request, review, audit, supplementary checks | `runtime evaluate` |

`context` binds a valid paired comparison, actual IR, Roofline, hotspots, and regions.
Do not fill absent evidence. Counters and ratios are observations, not causes; differing
program counts require scope inspection.

Optional ambient telemetry from `npu-smi` (utilization, HBM/memory, temperature, power)
can be sampled with `hgkda hardware` through the external HG-Profiler CLI. It is bound
to the same source in its own `hgkda.hardware/v1` envelope; it is not `msprof` paired
evidence, does not attribute usage to a kernel, and does not replace kernel metrics.

## Instruction and timeline semantics

Ascend hardware pipelines are named `VECTOR`, `CUBE`, `MTE1`, `MTE2`, `MTE3`, `FIXP`,
`SCALAR`, and `SCALARLDST`. The shared region analyzer treats `WAIT`/`BAR` as waits and
uses PC/source debug locations for grouping. These names and tokens are backend
semantics, not universal labels.

For one source/case/kernel/core, interval unions partition the observed window into
productive, wait-only, and idle. Different pipelines overlap; never add them into total
latency. Visible idle does not establish a causal stall. Simulator time is not formal
hardware timing.

If a common-core clock exists but the absolute unit is unresolved, `timeline` may emit
normalized fractions with `relative_only` and partial-window scope. Confirm units from
the collection format, not `displayTimeUnit`. Cross-check traces against
non-synchronization instruction CSVs on the same PC/core; scalar records can have
different scopes.

## Launch and host path

Inspect the current Ascend Triton launcher rather than guessing an ABI from another
backend. Ordinary `kernel[grid](...)` performs argument binding, device/stream handling,
and dispatch; direct launchers may retain Python slots for explicit `tl.constexpr`
arguments. The observed `make_launcher` maps these to `O`; verify the actual compiled
artifact.

Cache only immutable metadata, function handles, grids, and host templates. Validate
dtype, shape, stride, alignment, device, and current stream on every call. Never cache
tensor values or old streams. Keep ordinary Triton fallbacks for misalignment, tails,
noncontiguous layouts, and debug/profiling modes. Do not retry an in-place launch after
an exception unless non-execution is established.

Historical SELU launch caching reached about 1.039x CANN, while an independent ordinary
launch start achieved 0.210x. Subsequent launch/queue/tiling work reached 0.887x, with
36/36 formal and 42/42 checks on each side, and 33/33 targeted checks. The faster
historical source remains retained. These are implementation-level observations, not
single-variable causality. Use `knowledge --operator selu_` for bound method evidence; do
not present copied historical source as newly generated model output.

## Formal evaluation

KGS full-call timing is the formal score. Run one full request by default and explain
repeats. A request must bind the current source, contract, review, and complete case set.
After a timeout, query the original `operation_id`; do not resend automatically.

The supplementary checks come from `operators/<name>/checks/` and are bound to the same
source. Correctness alone does not satisfy a performance target. CANN/Ascend C is a
reference only; the candidate must use Triton for all device computation, copies, and
fallbacks.

For upstream delivery, use the pinned FlagGems workspace and
[upstream validation](../upstream-validation.md). Native tests and benchmarks are a
separate layer from KGS and supplementary checks. When the same file must also support
the packaged formal adapter, set `require_kgs_entrypoint=true`; the import probe then
requires `run` and the operator export to be the same function object before native
tests.

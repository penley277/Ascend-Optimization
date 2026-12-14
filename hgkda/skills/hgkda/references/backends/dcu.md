# Hygon DCU backend

Read the [backend contract](README.md) first. This page records only the Hygon
DCU-specific collection, evidence semantics, and evaluation path.

Hygon DCU uses the ROCm-derived DTK software stack (HIP runtime, `rocprof`, `hy-smi`).
The packaged runtime drives a host-provided pinned native harness for `preflight` and
`evaluate`; `pair` and `simulate` remain Ascend-only. External `rocprof`/`rocprof-sys`
reports are diagnostic evidence, not the formal score.

## Declaration

| Item | Hygon DCU |
| --- | --- |
| Device family | Hygon DCU with ROCm/DTK |
| Paired profiling | `rocprof`/`rocprofv3` per-kernel metrics |
| Instruction/source | AMDGPU ISA via `roc-objdump`/`llvm-objdump` plus `rocprof` source correlation |
| Timeline | `rocprofv3` or `rocprof-sys` trace |
| Simulator | not supported |
| Compiled IR | `ttir`, `ttgir`, `llir`, `amdgcn`, `hsaco` |
| Reference | ROCm PyTorch, hipBLAS/hipDNN/MIOpen, HIP C++ (reference only) |
| Formal evaluation | pinned native full-call contract (`dcu_native_pytorch`) |
| Upstream FlagGems | native workspace commands |

Packaged analysis that is backend-neutral (`knowledge`, `gate`, `curate`, `retrieve`) is
reused. `roofline` and `feedback` are reusable only when their documented input schemas
are met. The packaged collection actions and the `compare`/simulator parsers expect
Ascend `msprof` formats; do not feed `rocprof` output into them or relabel DCU artifacts
as Ascend evidence. See [interfaces](../interface.md) for the exact schemas.

## Packaged native evaluation

The packaged runtime can drive a host-provided, pinned native harness for DCU
`preflight` and `evaluate`. It performs no docker, CANN, or KGS action.

Environment JSON:

```json
{
  "backend": "dcu",
  "device": "0",
  "device_python": "/opt/dtk/bin/python",
  "native_harness": "/path/to/dcu-native-harness/harness.py",
  "harness_version": "dcu-native-harness/1",
  "reference_kind": "dcu_native_pytorch",
  "lock": "/path/to/device.lock",
  "device_label": "Hygon DCU K100"
}
```

`prepare` records the harness version and SHA; a changed harness is rejected.
`device_label`/`device_identity` identifies the DCU model when the harness reports only
`cuda:0`; local runs also query `torch.cuda.get_device_properties` automatically. Remote
transports skip that query, so set it explicitly when several DCUs or GPU models are in
use; runs with the same backend and label share one history series. The dashboard
labels the machine from `transport.ssh_host`; `machine`/`machine_ip` override it.
`preflight` runs the harness `verify` layer. `evaluate` runs `verify` plus the delivered
full-call timing contract and writes `performance-feedback.json`, `audit-final.json`,
and the raw harness result under `formal-<sha>/`. The harness receives
`ROCR_VISIBLE_DEVICES` and `HIP_VISIBLE_DEVICES` from `device`; extra variables may be
supplied through `device_environment`.

The formal reference is the delivered `references/pytorch/oracle.py` on ROCm PyTorch.
`reference_kind=dcu_native_pytorch` keeps DCU scores separate from
`native_pytorch` (NVIDIA) and CANN records in `kda_history`. The two native kinds use
different hardware and must not be compared or merged into one best envelope.

### Remote execution

Add a `transport` block to run the same pinned harness on an SSH server and
container while source, contracts, reviews, and run directories stay on the control
host. The packaged driver pushes frozen bytes under `remote_root`, verifies their
SHA-256, runs the harness with the remote `device_python`, and pulls the JSON back.
See [remote server execution](../remote-execution.md) for fields and preconditions.

Device nodes must be visible to the process that runs the harness: `/dev/kfd` and at
least one `/dev/dri/renderD*` node. A bwrap-style sandbox with no device nodes produces a
driver-communication error even when the kernel driver is healthy; that is a sandbox
boundary, not a driver failure.

## Tools and scope

- `rocprof`/`rocprofv3` profiles kernel launches with hardware counters; it replays
  kernels and perturbs caches, so its durations are diagnostic.
- `rocprof-sys` (formerly rocprofiler-systems) traces the full call, stream scheduling,
  and host/device gaps.
- `rocminfo` and `hy-smi`/`rocm-smi` report device identity, topology, clocks, power, and
  temperature; SMI telemetry is ambient, not paired evidence.
- Triton's AMD path emits TTIR/TTGIR/LLIR/AMDGCN/HSACO. Use the installed DTK toolchain
  to disassemble the actual code.
- ROCm PyTorch, hipBLAS/hipDNN/MIOpen, HIP C++, and CPU fallbacks are references only.
  The candidate still uses Triton for every device computation, copy, and fallback.

Use exclusive device access. Record the DCU model, driver/DTK version, ROCm version,
Triton version, and clock state before collection. Keep reports, environments, and
caches outside the repository.

```sh
hy-smi --showproductname --showtemp --showpower
rocm-smi --showproductname --showtemp --showpower
rocminfo | head
hipcc --version
rocprof --version
python -c "import torch, triton; print(torch.__version__, torch.version.hip, triton.__version__)"
```

Do not change shared device clocks or persistence settings without authorization. If
clocks are locked, lock them for both sides and record that fact; otherwise record the
observed range and do not treat unstable timings as an optimization result.

## Launch path

Inspect the current Triton HIP launcher, specialization key, current stream, and whether
HIP graph capture is active. Graph replay changes host cost but must not change device
math or stream semantics; keep ordinary launches as the verified fallback for capture,
debug, and unsupported layouts. Measure host issue and device execution separately.
Cache only immutable metadata and function handles; validate dtype, shape, stride,
alignment, device, and current stream every call. Never cache tensor values or old
streams.

Before the first measurement, replace any Ascend-only launch path from a delivered
source. Ascend launcher internals (`packed_metadata`, `enable_msprof_register_tensor`),
`torch_npu`/`torch.npu` stream lookup, UB-sized tiles, and 40-core grids do not transfer;
derive the current-stream call, grid, and tile from this device.

## 1. Full-call and stage evidence

Trace the whole call before deep kernel profiling: it shows the real call structure,
host gaps, copy/compute overlap, and which kernels run.

```sh
rocprofv3 --sys-trace --output-format csv,pftrace -o candidate \
  -- python run_case.py --side candidate
```

Keep the raw output and any statistics export:

```sh
rocprofv3 --stats --input candidate_results.db --output-format csv
```

Kernel durations on different queues overlap and cannot be summed into full-call
latency. Host API time is not device execution. Treat profiler durations as structural
evidence: collection adds overhead. A span around the call includes host issue gaps;
report full-call, device-active, and per-kernel scopes separately.

For a stable full-call measurement, warm up, synchronize, then time the complete call
with the pinned harness, using the same stream, allocator, cache state, and inputs for
candidate and reference. Keep the distribution and the clock state.

## 2. Per-kernel evidence

Profile only the candidate kernel and the matching reference kernel on the same input.
Collect a focused set by default.

```sh
rocprofv3 --kernel-trace --pmc \
  --kernel-include-regex '<kernel-symbol>' --iteration-skip <warmup> --iteration-count 1 \
  -o candidate -- python run_case.py --side candidate
```

Metric names and availability vary by architecture and profiler version. Resolve them
from the active installation instead of copying names across devices:

```sh
rocprofv3 --list-metrics
rocprof --list-metrics
```

Use the same metrics, replay mode, cache control, and launch selection for both
sides. Profiler replay time is not the formal full-call score. Multiple launches
produce multiple rows: keep the distribution and do not sum replay passes or treat one
pass as the whole call.

Start with these questions, then narrow metrics:

- Compute versus memory bound, and achieved percentage of peak.
- DRAM/L2 bytes and throughput, sector efficiency, cache hit rates.
- Pipe utilization, instruction mix, matrix-core use, and precision path.
- Occupancy and launch: register/LDS limits, workgroup size, achieved waves.
- Scheduler/wait state: issue rate and dominant stall reasons.
- Source counters: ISA/source lines carrying sampled stalls or execution counts.

## 3. Actual IR and ISA

Dump what the installed Triton compiler actually emitted. Environment variable names and
dump locations are version-dependent; confirm the directory and file extensions.

```sh
TRITON_ALWAYS_COMPILE=1 TRITON_KERNEL_DUMP=1 TRITON_DUMP_DIR="$PWD/ir" \
  python run_case.py --side candidate
```

Bind the source SHA and every artifact SHA in a manifest. The `--ir-manifest` shape used
by `context` is device-neutral (`source_sha256` plus `files[]` with `path`/`sha256`), but
`context` still requires its paired comparison input; a valid manifest alone does not
create DCU paired evidence. Do not use the Ascend `runtime/compare_compiled` adapter,
which expects `npubin` and `bcmlir`.

Inspect actual code, not source intent:

```sh
roc-objdump --disassemble kernel.hsaco > kernel.isa
llvm-objdump -d --mcpu <gfx-target> kernel.hsaco > kernel.isa.llvm
```

Look for load/store width, unrolling, predication, register spills, LDS layout, async
copy use, matrix-instruction selection, and occupancy limiters. A source loop does not
prove a compiled loop, and a source-level reuse pattern does not prove a reduction in
DRAM traffic.

## 4. Hotspots and timelines

`rocprof` source correlation localizes a limiter to ISA lines or source regions. Those
values are sampled or replayed counters and percentages; they are not instruction
execution time and cannot be added into latency. Rank lines by the relevant stall or
throughput metric, then confirm the mechanism with a controlled change.

`rocprof-sys` traces show inter-kernel gaps, queue overlap, and tails. Use them to
separate host launch cost, memory-copy time, and device execution. Do not add
overlapping lanes and do not call a visible gap a stall cause without a scheduling or
dependency observation.

The packaged `hotspots`/`regions`/`timeline` commands consume the Ascend simulator
listing and trace schemas, including Ascend pipeline lane names. DCU data must not be
relabeled as `VECTOR`, `MTE*`, `CUBE`, or a simulator trace to force a match. Keep
`rocprof` source exports and `rocprof-sys` traces as their own evidence, bound to the
same source and case.

## 5. Roofline and empirical envelopes

`rocprof` counters report achieved values, not a physical guarantee. Build empirical
envelopes on the same device and software stack with microbenchmarks for the relevant
dtype and access pattern. Separate logical/interface bytes from physical DRAM bytes and
state the scope of every bound.

The packaged `roofline` command expects verified work, shape, dtype, timing, and the
documented empirical-curve facts. It is not a `rocprof` importer; do not fabricate the
Ascend PMU curve schema from DCU counters. Report the counter-derived bound and the
empirical envelope separately, and keep the raw report.

## 6. Knowledge scope

Use `knowledge --operator <name> --backend dcu` or `kda_wiki_search(backend="dcu")`.
The DCU wiki currently contains `backend/dcu`, `dcu-metrics.md`,
`cross-backend-portability.md`, and draft mechanisms for launch/wavefront geometry,
atomic contention, and LDS/matrix layout. Draft records are hypotheses, not validated DCU
captures.

Packaged mechanism records from Ascend captures are scoped to Ascend and are filtered
from DCU retrieval. They can suggest mechanisms and constraints, but their signals,
timings, tiles, and acceptance do not transfer to DCU. Record the backend in new
evidence, and do not mark an Ascend record validated for a DCU source without a new
source-bound DCU evaluation. Apply the same rule in the other direction.

## 7. Experiment, review, and validation

Before editing, record the current source SHA, cited evidence, hypothesis, alternatives,
one proposed mechanism, expected direction, and validation plan. Use the same
evidence/decision fields as the Ascend route. `runtime decision` and `runtime trace` are
device-neutral when a compatible run workspace and configuration exist; otherwise keep
the same JSON fields in the workspace and still freeze evidence by SHA.

Validate the whole candidate, not only the profiled kernel:

- dtype, shape, stride, offset, alignment, tails, and empty inputs;
- special values (NaN/Inf/signed zero), accumulation order, and required precision;
- in-place/out identity, current device, stream, and repeated calls;
- all fallback and layout paths, including misalignment and noncontiguous inputs.

Then run one full-call evaluation on the pinned contract and keep the distribution.
Correctness alone does not satisfy a performance target, and a profiled kernel
improvement does not guarantee a full-call gain. Compare same-contract source versions
and retain the best; preserve failures and negative results.

For FlagGems delivery on DCU, use an explicit external pinned workspace and its native
tests/benchmarks. The packaged `runtime upstream-test` sets Ascend device variables; use
it only on a backend it supports, or run the native commands directly on DCU. DCU
scores, NVIDIA native scores, KGS scores, and profiler measurements remain separate
layers.

## 8. Packaged command boundaries

| Command | DCU use |
| --- | --- |
| `hgkda doctor`, `knowledge`, `gate`, `curate`, `retrieve` | Reusable when inputs bind the same source/scope |
| `hgkda roofline` | Only with genuinely available documented facts; not a `rocprof` importer |
| `hgkda feedback` | Only with a matching full-result/audit schema; not a native benchmark parser |
| `hgkda context` | Needs a valid paired comparison envelope; do not synthesize one from `rocprof` CSVs |
| `hgkda compare`, `hotspots`, `regions`, `timeline` | Ascend `msprof`/simulator schemas; do not pass `rocprof` exports |
| `hgkda collect` | Requires an explicit `msprof op` command; not a `rocprof` collector |
| `hgkda hardware` | Optional HG-Profiler SMI telemetry (utilization, memory, thermal, power); ambient context only, not profiler counters or timing |
| `runtime prepare/preflight/evaluate` | DCU native harness actions; usable only with `backend=dcu` |
| `runtime pair/simulate` | Ascend-only; blocked on DCU |
| `runtime decision/trace` | Reusable with a compatible workspace; recording does not execute a device |

## 9. Keep raw evidence

Bind every artifact to one source and case. A minimal `identity.json` is:

```json
{
  "operator": "<name>",
  "case": "<frozen case name>",
  "source_sha256": "<candidate sha256>",
  "backend": "dcu",
  "dcu": {"name": "<device>", "arch": "<gfx-target>"},
  "driver": "<version>",
  "dtk": "<version>",
  "rocm": "<version>",
  "triton": "<version>",
  "clocks": {"core": "<observed>", "mem": "<observed>", "locked": false},
  "commands": ["<exact collection commands>"],
  "reports": [{"path": "<run-relative>", "sha256": "<sha256>"}]
}
```

```text
<run>/dcu/<case>/<side>/
  identity.json                 source/case/device/toolkit/clock state and SHAs
  rocprofv3/<name>_results.db
  rocprofv3/<name>_kernel_trace.csv
  rocprofv3/<name>_stats.csv
  rocprof-sys/<name>.pftrace
  ir/<kernel>.ttir  .ttgir  .llir  .amdgcn  .hsaco
  isa/<kernel>.isa
```

Never overwrite a raw report or replace a failed collection with a later successful one.
Missing profiling remains an explicit unknown, and profiler replay time never becomes the
formal performance result. If `rocprof` cannot attach because of permissions, MIG-like
partitioning, or an unsupported kernel, record the failure and the environment; do not
substitute an inferred metric.

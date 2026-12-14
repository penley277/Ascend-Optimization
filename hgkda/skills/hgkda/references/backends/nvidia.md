# NVIDIA GPU backend

Read the [backend contract](README.md) first. This page records only the NVIDIA-specific
collection, evidence semantics, and evaluation path.

NVIDIA runs use the same staged route as Ascend: fix identity, collect paired evidence,
bind source and actual IR, resolve the mechanism, run one discriminating change, then
validate the full contract. Only the collectors and artifact formats change.

## Declaration

| Item | NVIDIA |
| --- | --- |
| Device family | NVIDIA GPU with CUDA |
| Paired profiling | `ncu` per-kernel metrics |
| Instruction/source | SASS/PTX plus `ncu --page source` |
| Timeline | `nsys` GPU trace; ncu sampling |
| Simulator | not supported |
| Compiled IR | `ttir`, `ttgir`, `llir`, `ptx`, `cubin` |
| Reference | CUDA libraries (cuBLAS, cuDNN, CUB), CUDA C++, PyTorch |
| Formal evaluation | pinned native full-call contract |
| Upstream FlagGems | native workspace commands |

Packaged analysis that is backend-neutral (`knowledge`, `gate`, `curate`, `retrieve`) is
reused. `roofline` and `feedback` are reusable only when their documented input schemas
are met. The packaged collection actions and the `compare`/simulator parsers expect
Ascend `msprof` formats; do not feed ncu/nsys exports into them or relabel NVIDIA
artifacts as Ascend evidence. See [interfaces](../interface.md) for the exact schemas.

## Packaged native evaluation

The packaged runtime can drive a host-provided, pinned native harness for NVIDIA
`preflight` and `evaluate`. It performs no docker, CANN, or KGS action.

Environment JSON:

```json
{
  "backend": "nvidia",
  "device": "0",
  "device_python": "/path/to/python",
  "native_harness": "/path/to/nvidia-native-harness/harness.py",
  "harness_version": "nvidia-native-harness/1",
  "reference_kind": "native_pytorch",
  "lock": "/path/to/device.lock",
  "device_label": "NVIDIA GeForce RTX 5090"
}
```

`prepare` records the harness version and SHA; a changed harness is rejected.
`device_label`/`device_identity` is optional: local native runs query
`torch.cuda.get_device_properties` automatically, but a remote harness or a host that
reports only `cuda:0` should declare the GPU model so history separates devices.
Remote runs label the machine from `transport.ssh_host`; set `machine`/`machine_ip`
to override it.
`preflight` runs the harness `verify` layer. `evaluate` runs `verify` plus the
delivered full-call timing contract and writes `performance-feedback.json`,
`audit-final.json`, and the raw harness result under `formal-<sha>/`.

The formal reference is the delivered `references/pytorch/oracle.py` CUDA/PyTorch
implementation. Scores are only comparable within `reference_kind=native_pytorch`;
they never enter CANN/Ascend records and must not be shown against a CANN score.
`pair` and `simulate` remain Ascend-only; ncu/nsys evidence is diagnostic.

### Remote execution

Add a `transport` block to run the same pinned harness on an SSH server and
container while source, contracts, reviews, and run directories stay on the control
host. The packaged driver pushes frozen bytes under `remote_root`, verifies their
SHA-256, runs the harness with the remote `device_python`, and pulls the JSON back.
See [remote server execution](../remote-execution.md) for fields and preconditions.

Device nodes must be visible to the process that runs the harness. A bwrap-style
sandbox with no `/dev/nvidia*` or `CapEff=0` produces a driver-communication error
even when the kernel driver is healthy; that is a sandbox boundary, not a driver
failure.

## Tools and scope

- `ncu` (Nsight Compute) profiles one kernel launch with hardware counters and replay.
- `nsys` (Nsight Systems) profiles the full call, stream scheduling, and host/device gaps.
- Triton emits TTIR/TTGIR/LLIR/PTX/cubin; `cuobjdump`/`nvdisasm` expose SASS.
- NVIDIA CUDA libraries (cuBLAS, cuDNN, CUB), CUDA C++, and PyTorch are references only.
  The candidate still uses Triton for every device computation, copy, and fallback.

Use exclusive device access. Record the GPU name, compute capability, driver, CUDA
toolkit, Triton version, and clock state before collection. Keep reports, environments,
and caches outside the repository.

```sh
nvidia-smi --query-gpu=name,compute_cap,driver_version,clocks.sm,clocks.mem,power.draw \
  --format=csv
nvcc --version
ncu --version
nsys --version
python -c "import torch, triton; print(torch.__version__, triton.__version__)"
```

Do not change shared GPU clocks or persistence settings without authorization. If clocks
are locked, lock them for both sides and record that fact; otherwise record the observed
range and do not treat unstable timings as an optimization result.

## Launch path

Inspect the current Triton CUDA launcher, specialization key, current stream, and whether
CUDA graph capture is active. Graph replay changes host cost but must not change device
math or stream semantics; keep ordinary launches as the verified fallback for capture,
debug, and unsupported layouts. Measure host issue and device execution separately.
Cache only immutable metadata and function handles; validate dtype, shape, stride,
alignment, device, and current stream every call. Never cache tensor values or old
streams.

Before the first measurement, replace any Ascend-only launch path from a delivered
source. Ascend launcher internals (`packed_metadata`, `enable_msprof_register_tensor`),
`torch_npu`/`torch.npu` stream lookup, UB-sized tiles, and 40-core grids do not transfer;
derive the current-stream call, grid, and tile from this device.

## 1. ComputeTriage entry

Use the NVIDIA ComputeTriage order: trust the collection, check whether the workload
fills the GPU, classify latency versus throughput, then follow the dominant limit. The
packaged router consumes explicit `ncu`/`nsys` facts and returns the next decision; it
does not invent missing metrics.

```sh
hgkda triage --facts triage-facts.json --output triage.json
```

Start with Nsight Systems when kernel priority is unclear. Keep capture settings stable,
change one mechanism at a time, and treat kernel duration as ground truth; SOL
percentages can fall while the kernel gets faster. The full procedure and thresholds are
in [NVIDIA ComputeTriage](../normative/rules/nvidia-compute-triage.md) and
`data/knowledge/triage/nvidia-compute-triage.json`. Do not skip Decision 0 (metric
trust) or Decision 1 (undersized grid) before memory/pipeline micro-optimization.

## 2. Full-call and stage evidence

Use Nsight Systems before Nsight Compute: it shows the real call structure, host gaps,
copy/compute overlap, and which kernels actually run.

```sh
nsys profile --trace=cuda,nvtx --output candidate python run_case.py --side candidate
nsys stats --report cuda_gpu_kern_sum,cuda_gpu_trace,cuda_api_sum \
  --format csv --output . candidate.nsys-rep
```

Keep all three reports:

- `cuda_gpu_kern_sum`: per-kernel total/average/min/max duration and launch count.
- `cuda_gpu_trace`: per-launch start, duration, stream, grid, and block geometry.
- `cuda_api_sum`: host CUDA API time, including launch and synchronization cost.

Kernel durations on different streams overlap and cannot be summed into full-call
latency. API time is host time, not device execution. Treat `nsys` durations as
structural evidence: collection adds overhead. A CUDA-event span around the call
includes host issue gaps; report full-call, device-active, and per-kernel scopes
separately.

For a stable full-call measurement, warm up, synchronize, then time the complete call
with CUDA events or the pinned harness, using the same stream, allocator, cache state,
and inputs for candidate and reference. Keep the distribution and the clock state.

## 3. Per-kernel evidence

Profile only the candidate kernel and the matching reference kernel on the same input.
Collect a focused set rather than the whole `full` set by default.

```sh
ncu --target-processes all --kernel-name regex:<kernel-symbol> \
  --launch-skip <warmup-launches> --launch-count 1 \
  --section SpeedOfLight --section MemoryWorkloadAnalysis \
  --section ComputeWorkloadAnalysis --section Occupancy \
  --section SchedulerStats --section WarpStateStats --section LaunchStats \
  --section SourceCounters \
  --metrics gpu__time_duration.sum,sm__throughput.avg.pct_of_peak_sustained_elapsed,dram__throughput.avg.pct_of_peak_sustained_elapsed,sm__warps_active.avg.pct_of_peak_sustained_active \
  --export candidate.ncu-rep python run_case.py --side candidate
```

Then export immutable views without recollecting:

```sh
ncu --import candidate.ncu-rep --page raw --print-units base --csv > candidate-raw.csv
ncu --import candidate.ncu-rep --page details --print-details all --csv > candidate-details.csv
ncu --import candidate.ncu-rep --page source --print-source sass --csv > candidate-sass.csv
```

Metric names and availability vary by architecture and tool version. Resolve them from
the active installation instead of copying names across GPUs:

```sh
ncu --query-metrics --query-metrics-mode suffix --metrics sm__throughput,dram__throughput
```

Use the same sections, metrics, replay mode, cache control, and launch selection for both
sides. `ncu` replays kernels and perturbs caches; its duration is diagnostic, not the
formal full-call score. Multiple launches produce multiple rows: keep the distribution
and do not sum replay passes or treat one pass as the whole call.

Start with these questions, then narrow metrics:

- Speed of light: compute versus memory bound, and achieved percentage of peak.
- Memory: DRAM/L2 bytes and throughput, sector efficiency, cache hit rates.
- Compute: pipe utilization, instruction mix, tensor-core use, and precision path.
- Occupancy and launch: register/shared-memory limits, block size, achieved warps.
- Scheduler/warp state: issue rate and the dominant stall reasons.
- Source counters: SASS/source lines carrying sampled stalls or execution counts.

## 4. Actual IR and SASS

Dump what the installed Triton compiler actually emitted. Environment variable names and
dump locations are version-dependent; confirm the directory and file extensions.

```sh
TRITON_ALWAYS_COMPILE=1 TRITON_KERNEL_DUMP=1 TRITON_DUMP_DIR="$PWD/ir" \
  python run_case.py --side candidate
```

Bind the source SHA and every artifact SHA in a manifest. The `--ir-manifest` shape used
by `context` is device-neutral (`source_sha256` plus `files[]` with `path`/`sha256`), but
`context` still requires its paired comparison input; a valid manifest alone does not
create NVIDIA paired evidence. Do not use the Ascend `runtime/compare_compiled` adapter,
which expects `npubin` and `bcmlir`.

Inspect actual code, not source intent:

```sh
cuobjdump -sass kernel.cubin > kernel.sass
nvdisasm -g kernel.cubin > kernel.sass.g
```

Look for load/store width, unrolling, predication, register spills, shared-memory layout,
async copy/TMA use, tensor-core instruction selection, and occupancy limiters. A source
loop does not prove a compiled loop, and a source-level reuse pattern does not prove a
reduction in DRAM traffic.

## 5. Hotspots and timelines

ncu rule results and source counters localize a limiter to SASS lines or source regions.
Those values are sampled or replayed counters and percentages; they are not instruction
execution time and cannot be added into latency. Rank lines by the relevant stall or
throughput metric, then confirm the mechanism with a controlled change.

`nsys` `cuda_gpu_trace` shows inter-kernel gaps, stream overlap, and tails. Use it to
separate host launch cost, memory-copy time, and device execution. Do not add overlapping
lanes and do not call a visible gap a stall cause without a scheduling or dependency
observation.

The packaged `hotspots`/`regions`/`timeline` commands consume the Ascend simulator listing
and trace schemas, including Ascend pipeline lane names. NVIDIA data must not be
relabeled as `VECTOR`, `MTE*`, `CUBE`, or a simulator trace to force a match. Keep ncu
source exports and nsys traces as their own evidence, bound to the same source and case.

## 6. Roofline and empirical envelopes

`ncu` SpeedOfLight reports achieved percentages of a modeled peak, not a physical
guarantee. Build empirical envelopes on the same device and software stack with
microbenchmarks for the relevant dtype and access pattern. Separate logical/interface
bytes from physical DRAM bytes and state the scope of every bound.

The packaged `roofline` command expects verified work, shape, dtype, timing, and the
documented empirical-curve facts. It is not an ncu importer; do not fabricate the Ascend
PMU curve schema from NVIDIA counters. Report ncu derived bound and empirical envelope
separately, and keep the raw report.

## 7. Knowledge scope

Packaged knowledge records come from Ascend captures. They can suggest mechanisms and
constraints, but their signals, timings, and acceptance do not transfer to NVIDIA.
Record the backend in new evidence, and do not mark an Ascend record validated for an
NVIDIA source without a new source-bound NVIDIA evaluation. Apply the same rule in the
other direction.

## 8. Experiment, review, and validation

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
Correctness alone does not satisfy a performance target, and a profiled kernel improvement
does not guarantee a full-call gain. Compare same-contract source versions and retain the
best; preserve failures and negative results.

For FlagGems delivery on NVIDIA, use an explicit external pinned workspace and its native
tests/benchmarks. The packaged `runtime upstream-test` sets Ascend device variables; use
it only on a backend it supports, or run the native commands directly on NVIDIA. Native
NVIDIA scores, KGS scores, and profiler measurements remain separate layers.

## 9. Packaged command boundaries

| Command | NVIDIA use |
| --- | --- |
| `hgkda doctor`, `knowledge`, `gate`, `curate`, `retrieve` | Reusable when inputs bind the same source/scope |
| `hgkda roofline` | Only with genuinely available documented facts; not an ncu importer |
| `hgkda feedback` | Only with a matching full-result/audit schema; not a native benchmark parser |
| `hgkda context` | Needs a valid paired comparison envelope; do not synthesize one from ncu CSVs |
| `hgkda compare`, `hotspots`, `regions`, `timeline` | Ascend `msprof`/simulator schemas; do not pass ncu/nsys exports |
| `hgkda collect` | Requires an explicit `msprof op` command; not an ncu collector |
| `hgkda hardware` | Optional HG-Profiler SMI telemetry (utilization, memory, thermal, power); ambient context only, not ncu counters or timing |
| `runtime prepare/pair/simulate/preflight/evaluate` | Ascend `torch_npu`/CANN actions; do not run on NVIDIA |
| `runtime decision/trace` | Reusable with a compatible workspace; recording does not execute a device |

## 10. Keep raw evidence

Bind every artifact to one source and case. A minimal `identity.json` is:

```json
{
  "operator": "<name>",
  "case": "<frozen case name>",
  "source_sha256": "<candidate sha256>",
  "backend": "nvidia",
  "gpu": {"name": "<device>", "compute_cap": "<major.minor>"},
  "driver": "<version>",
  "cuda": "<version>",
  "triton": "<version>",
  "clocks": {"sm": "<observed>", "mem": "<observed>", "locked": false},
  "commands": ["<exact collection commands>"],
  "reports": [{"path": "<run-relative>", "sha256": "<sha256>"}]
}
```

```text
<run>/nvidia/<case>/<side>/
  identity.json                 source/case/GPU/toolkit/clock state and SHAs
  nsys/<name>.nsys-rep
  nsys/<name>_cuda_gpu_kern_sum.csv
  nsys/<name>_cuda_gpu_trace.csv
  nsys/<name>_cuda_api_sum.csv
  ncu/<name>.ncu-rep
  ncu/<name>-raw.csv
  ncu/<name>-details.csv
  ncu/<name>-sass.csv
  ir/<kernel>.ttir  .ttgir  .llir  .ptx  .cubin
  sass/<kernel>.sass
```

Never overwrite a raw report or replace a failed collection with a later successful one.
Missing profiling remains an explicit unknown, and profiler replay time never becomes the
formal performance result. If `ncu` or `nsys` cannot attach because of permissions, MIG,
MPS, or an unsupported kernel, record the failure and the environment; do not substitute
an inferred metric.

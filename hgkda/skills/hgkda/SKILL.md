---
name: hgkda
description: Diagnose operator performance across Ascend NPU, NVIDIA GPU, and additional backends with paired profiling, bound source/IR, numerical references, and hotspot regions; guide testable strict Triton optimization and full optional evaluation.
---

# HG-KDA operator diagnosis and optimization

Use the standalone Python core to compute evidence. The calling host supplies the
model that explains mechanisms and generates candidates. KG is optional; formal
evaluation depends on the active backend. The workflow and evidence discipline are
shared; each backend adapter defines collection, artifacts, capabilities, and
evaluation.

Codex maintains diagnosis, workflow, skills, knowledge, analysis, and scheduling.
CC/DeepSeek writes all target candidate code, including launch wrappers and fallbacks.
Do not implement candidate patches indirectly in control scripts. Preserve model
inputs/outputs, method versions, source SHA, and formal evidence.

## Backend selection

Choose exactly one backend per experiment and record it with the source, contract,
reference, tool versions, and device identity. Do not auto-detect silently or mix
candidate and reference evidence from different vendors.

Read:

- [Backend contract](references/backends/README.md): capabilities, normalized evidence,
  command boundary, and extension checklist.
- [Ascend NPU](references/backends/ascend.md), [NVIDIA GPU](references/backends/nvidia.md),
  [Hygon DCU](references/backends/dcu.md), and the
  [template](references/backends/template.md) for a new vendor.
- [Remote server execution](references/remote-execution.md): native `preflight`/
  `evaluate` on an SSH server and container, with the packaged transport driver.

Packaged CLI commands currently implement the Ascend parsers. Other backends use their
own collectors/adapters and produce the same normalized evidence. An unsupported
capability is an explicit unknown; never estimate it, and never relabel one backend's
raw artifact as another backend's evidence.

## Start

Install with `python -m pip install .` from `hgkda/`, then run:
`python skills/hgkda/scripts/run_hgkda.py doctor`. Outputs use stable JSON envelopes;
`--output` requires a new file. See [interfaces](references/interface.md).

Fix operator, input, source SHA, contract, reference provenance, backend, and device.
Historical captures are not current-source evidence. If the starting candidate contains
non-Triton device code, ask CC/DeepSeek for a minimal compliant replacement before
collection. Run the backend's launch and address preflight first, then collect actual
IR and paired profiling for that candidate. Preflight covers the submitted
implementation, not every device action of exploratory test scripts. Missing IR or
profiling remains explicitly unknown.

## Backend portability

A delivered Ascend/CANN source used on NVIDIA or DCU is a contract and numerical
reference, not a prior best for that device. Before the first edit and measurement:

- inspect `context-brief.json` `portability` and `starter-provenance.json`;
- treat `torch_npu`/`torch.npu`/`_npu_` stream bridges, `triton.backends.ascend`,
  Ascend launcher ABI (`packed_metadata`, `enable_msprof_register_tensor`), `msprof`
  branches, UB-sized tiles, and 40-core grids as non-transferable;
- rewrite launch, current-stream, device selection, and tile/grid for the target
  backend; keep Ascend code only in an explicitly native-Ascend branch, never as the
  primary fast path;
- record the rewrite as a `runtime decision` and do not treat a slow first run from an
  Ascend wrapper as a target baseline or optimize around it.

`hgkda gate --backend <nvidia|dcu>` reports blocking Ascend-only paths. The packaged
review/native preflight also rejects them until the source is rewritten.

## Staged workflow

1. **Establish facts.** Use the active backend's paired collector and normalized
   evidence. On NVIDIA, start with the ComputeTriage order (metrics trustworthy →
   workload saturates → latency/throughput → dominant limit); `hgkda triage` routes
   explicit ncu/nsys facts. Keep raw reports, distributions, valid counter totals, and
   ratios. Do not fill missing data, and do not add overlapping pipeline, kernel, or
   stream durations into call latency.
2. **Build context.** `context --operator <name> --source <candidate.py> --comparison
   <comparison.json>` binds identity when a valid paired comparison exists. For a
   backend without that envelope, bind source, case, toolchain versions, report hashes,
   and normalized tables in the run workspace. `knowledge --operator --backend <name>`
   selects records and rules scoped to that backend; records remain scoped to their
   original backend and are not silently reused across devices. Include actual IR, Roofline, and
   instruction listings only when bound and available.
3. **Resolve ambiguity.** Use the backend's instruction, source, and timeline evidence.
   Examine data movement, compute, writeback, and IR on every backend; a high-cost
   instruction or sampled stall alone does not establish cause. When the external
   HG-Profiler CLI is available, `hgkda hardware` can record ambient utilization,
   memory, thermal, power, and clock telemetry bound to the same source; treat it as
   context, never as paired evidence or timing. Keep immutable captures
   and raw formats, and normalize only through the backend contract; never relabel
   lanes, wait tokens, or IR kinds. After simulation or profiling is introduced, inspect
   both hotspot and pipeline evidence after each complete candidate, recording when
   either has no new diagnostic role. If a normalized common-clock timeline is needed
   but absolute units remain unresolved, use `timeline` only on the schema it supports,
   preserving `relative_only` and partial-window scope; never invent missing timing.
4. **Design a discriminating experiment.** Record evidence, hypothesis, alternatives,
   change, expected observations, validation, and unresolved questions. Prefer one
   mechanism per experiment and verify generated-code behavior.
5. **Validate and continue.** Review every candidate path, run the backend's full formal
   contract and supplementary checks, then return full results to the model. Default to
   performance first without invented call/time/token/cost budgets. Meeting the
   threshold does not stop optimization unless requested. Choose representative loss
   cases and continue after failures; one model return or transport error is not a
   stopping rule. Preserve negative results and deduplicate validated knowledge by
   scope.

Before a concrete edit, submit a `runtime decision` binding current source, evidence,
mechanism, and expectation. Tool reads are not automatic proof of decisive guidance.
See [continuous trace](references/trace.md). When the packaged runtime is not used for a
backend, record the same fields in the run workspace before editing. Keep failed and
unchanged rounds as well as successful ones; do not reconstruct missing historical
pre-change decisions.

For similar fixed latency across small pointwise inputs, inspect the actual launch path
and feedback before changing device tiling. See [launch and feedback](references/launch-and-feedback.md).
When `knowledge` reports `retrieval.empty`, state the method source and distinguish
general constraints from retrieved operator-specific evidence.

## Contracts

Strict candidates use Triton for all device computation, copies, and fallbacks.
Vendor libraries and vendor-language implementations are reference only. Preserve
strides, offsets, dtypes, in-place/out identity, special values, current device, and
streams. Never cache tensor data/results or old streams. Backend-specific dispatch must
not change the contract.

Use same-environment microbenchmarks as empirical envelopes, separate from physical
peaks. Overlapping pipeline, kernel, or stream durations cannot be added into total
latency. Simulator time and profiler replay are not formal hardware timing. Formal
performance is backend-defined; default to one full evaluation per source and explain
additional repeats rather than replacing full acceptance with local benchmarks.

For upstream delivery, also run native tests/benchmarks in an explicit external pinned
FlagGems workspace. Use the packaged upstream adapter where the backend supports it, or
the workspace's native commands; report all three layers separately. See
[upstream validation](references/upstream-validation.md).

Read versioned knowledge with `knowledge --operator <name> --backend <name>` or
`kda_wiki_search(backend=...)`; the index is generated from
`data/knowledge/{normative,backends,operators,mechanisms}`. DCU records and
`dcu-metrics.md`/`cross-backend-portability.md` are filtered by `applies_to.backends`.
Keep facts, hypotheses, and
validated findings distinct. Packaged Ascend device/model entry points live in
`python -m hgkda.runtime`; other backends use their adapter or external collector.
Delivery contracts and checks come from `operators/`. Installed operation must not
require internal `development/` tools.

# Interfaces

Install from `hgkda/` with `python -m pip install .`. The skill script and
`python -m hgkda` use the same entry point. Run examples from `hgkda/`:

```sh
python -m hgkda doctor
python -m hgkda compare --directory examples/paired-expm1/paired --output /tmp/comparison.json
python -m hgkda context --operator expm1_ --source examples/paired-expm1/candidate.py --comparison /tmp/comparison.json --output /tmp/context.json
python -m hgkda hotspots --listing examples/matmul-instructions/listing.json --source examples/matmul-instructions/candidate.py
python -m hgkda regions --listing examples/matmul-instructions/listing.json --source-map examples/matmul-instructions/source-map.json
python -m hgkda timeline --listing <listing.json> --trace <raw-trace.json> --binding <binding.json> --output <relative-timeline.json>
python -m hgkda knowledge --operator expm1_
```

These examples use the packaged Ascend fixtures. On Windows replace `/tmp/` with a new
external output directory. Outputs never overwrite existing evidence. The
`hgkda.result/v1` envelope includes `operation`, `status`, `inputs`, `result`, and SHA-256
for every input. See the [schema](../../../schemas/result.schema.json).

## Backends and evidence

The workflow is shared; backend adapters own collection and parsing. A backend declares
its capabilities and maps raw artifacts to the normalized evidence described in the
[backend contract](backends/README.md). Packaged commands currently implement the
Ascend parsers; see [Ascend](backends/ascend.md), [NVIDIA](backends/nvidia.md), and
[Hygon DCU](backends/dcu.md).

Core commands operate on source identity or normalized evidence:
`knowledge`, `gate`, `curate`, `retrieve`, `context` (with a valid comparison),
`feedback` (with a matching result schema), and `roofline` (with documented facts).
`gate --backend <name>` adds `hgkda.portability/v1` findings for Ascend-only launch,
stream, device, profiler, and launcher-ABI paths that must be rewritten before a
NVIDIA/DCU run is measured.

`hgkda triage --facts <facts.json>` implements the NVIDIA ComputeTriage Decision 0-2
routing from explicit `ncu`/`nsys` facts and returns the next decision plus packaged
actions. Missing metrics are `needs_evidence`; the command never fills them in.

Backend commands supply evidence: `collect`, `pair`, `simulate`, `preflight`,
`evaluate`, `upstream-test`. Availability follows the backend declaration. Never pass
one backend's raw report to another backend's parser, and never relabel pipeline lanes,
wait tokens, or IR kinds.

Native `preflight` and `evaluate` accept an explicit `transport` block to run the
pinned harness on an SSH server and container. The control host keeps source,
contracts, reviews, and run directories; the remote side runs the harness. See
[remote server execution](remote-execution.md).

## Hardware telemetry

`hgkda hardware --config <hardware.json> --run-directory <new-directory>` probes and
optionally samples cross-vendor device telemetry through the external HG-Profiler CLI
(`nvidia-smi`, `npu-smi`, `rocm-smi`/`hy-smi`). Configuration binds `source` and
`source_sha256`, an explicit `target` (`local`, `ssh`, or `container`), optional
`sampling` (`interval_seconds`, `duration_seconds`, `count`), and `tool`. Outputs keep
the raw probe JSON and sample NDJSON plus `hgkda.hardware/v1` normalization and
per-device metric summaries. `collection.json` records status, counts, return codes,
and raw SHAs; degraded sampling keeps its samples and error events, while invalid or
missing samples fail.

This is ambient observation, not the backend's paired profiling: it does not prove a
workload ran, does not attribute utilization to a kernel, and must not feed `compare`,
`diagnose`, `roofline`, `regions`, or `timeline`. See
[hardware telemetry](../../../docs/backends.md#hardware-telemetry-cross-backend).

The packaged Ascend `compare` reads both sides' `collection.json` and CSV under the same
`spec.json`. `hotspots` requires `source_sha256` in the listing. Import historical
listings explicitly after verifying capture requests/source, never by filename alone.
`context` separates `facts` (comparison, source/IR, Roofline, hotspots, regions),
`hypotheses` (heuristics), and versioned `knowledge`. It neither invokes the model nor
asserts optimization occurred.

## Timelines and regions

`regions --listing <listing.json> --trace <bound-trace.json> --kernel <symbol>
--core <core> --trace-unit us` accepts an instruction timeline for one kernel and core.
`hgkda_binding` declares matching `source_sha256`, `case`, `kernel`, `core`, `time_unit`.
The collection adapter verifies raw identity/scope. Confirm units from collection
format, not `displayTimeUnit`. For each pipeline, interval unions partition the same
window into `productive_union`, `wait_only_union`, and `idle_union`. Different pipelines
can overlap; do not add them into total runtime.

The lane names and wait semantics belong to the active backend. Ascend uses
`VECTOR`/`CUBE`/`MTE*` and `WAIT`/`BAR`; another backend must declare its own lanes and
tokens rather than reusing these labels.

Send the result through `context --listing <listing.json> --regions <regions.json>`
with same-source/case profiling and IR. Idle means no observed execution in the window;
it does not alone establish stall causality or a critical path.

`timeline` supports a common-core clock whose absolute unit still needs verification.
The binding declares `source_sha256`, `case`, `kernel`, `core`, `raw_trace_sha256`,
verified against the raw trace and listing. Output uses `time_unit=fraction`,
`clock_qualification=relative_only`, `absolute_time_qualified=false`, and window [0,1].
Fractions are invariant to positive clock scaling. Execution, explicit wait tokens, and
observed idle partition each reported lane. Metadata-only lanes retain idle; unreported
lanes remain unknown. Preserve partial captures and clock qualifications. Use
`context --regions` to pass normalized results; verify absolute durations separately.

Synchronization CSV cumulative time and trace intervals have different scopes. Use
non-synchronization instructions for clock checks; keep waits in region/timeline analysis.

## Numerical reference

`roofline --input <json>` accepts verified GEMM work and matching collection/reference:
`facts`, `shape` (M,N,K), `dtype`, `empirical`, with `source_sha256` and `case`.
Without a workload contract, use paired profiling rather than estimated substitutes.
The documented facts use the packaged Ascend PMU model; another backend must supply a
compatible, explicitly named envelope or report its own roofline separately.

## Knowledge and screening

`curate --records <records.json> --root <evidence-root>` deduplicates by operator type,
action, and scope. `validated` requires matching source, full request/result, backend
review, and required supplementary identities. Missing evidence downgrades to `draft`;
replaced records remain `superseded`.

`observed_failure` includes supplementary failures or correctness-pass/performance-fail
counterexamples. The latter binds full same-source results, feedback, and
`scope.performance_threshold`. Prose alone is insufficient.

`retrieve --index <index.json> --operator-type <type> --scope <scope.json> --max-chars 6000`
revalidates evidence and retrieves scoped whole records without truncating individual
entries. These are deterministic rules, not automatically learned successful methods.

`gate --source <candidate.py>` screens known paths; `--review` binds an existing review.
Host/runtime bridge calls are reported as `bridge_candidate`. A review admits one only
with an exact `reviewed_host_bridges` entry: `{"line": <int>, "call": "<canonical name>",
"reason": "<why it performs no target device computation>"}`. A missing line, call, or
reason, a kernel-internal PyTorch call, or forbidden host computation/data movement
still rejects admission. Formal evaluation also needs a frozen request/review and fresh
output directory. See [backends](../../../docs/backends.md).

## Feedback and runtime

`feedback --operator <name> --source <candidate.py> --result <result.json> --audit
<audit.json> --timing-cases <timing.jsonl> --output <new.json>` verifies source, audit,
and case identity, reconstructs geometric mean, selects loss cases, and covers the
largest input per dtype. `continue_optimization` returns case feedback; `target_met`
requires exceeding the threshold (default 0.8x) and required checks. Offset/stream
checks remain separate. Feedback does not invoke models/devices or replace host review.
Its result/audit shape is the packaged formal-evaluation schema; another backend must
produce that schema or keep its evaluation separate.

`python -m hgkda.runtime --help` exposes configured prepare/context/preflight/generate/
pair/simulate/evaluate actions. These packaged actions currently target Ascend; other
backends use their adapter or external collector. The host owns orchestration and stop
conditions. See [public runtime](../../../docs/runtime.md).

# Backend contract

HG-KDA has one staged workflow and one evidence discipline. A backend is an adapter
that supplies vendor collection, parsing, capability metadata, and formal evaluation.
It must not change the workflow or silently change the meaning of evidence.

## Select exactly one backend

Record the backend name, device family, toolchain versions, source SHA, case, and
reference kind in the run identity. Do not auto-detect silently, and do not mix a
candidate and reference from different backends.

Packaged CLI commands currently implement the Ascend parsers. Other backends use their
own collectors/adapters and produce the same normalized evidence; see
[interface](../interface.md). An unsupported capability is an explicit unknown, never
zero and never an estimate.

## Required declaration

Every backend document and code adapter declares:

- name and device family;
- supported capabilities;
- collection entry points and raw artifacts;
- mapping from raw artifacts to normalized evidence;
- instruction/timeline semantics: lanes, wait tokens, clock unit, PC/source fields;
- reference kinds and the strict-Triton boundary;
- environment, device locking, and exclusive-access rules;
- formal evaluation adapter and acceptance layers;
- unsupported capabilities.

## Capability matrix

| Capability | Ascend NPU | NVIDIA GPU | Hygon DCU |
| --- | --- | --- | --- |
| Paired profiling | `msprof op` CSV | `ncu` per-kernel metrics | `rocprof`/`rocprofv3` per-kernel metrics |
| Instruction listing | simulator instruction listing | SASS/PTX plus `ncu --page source` | AMDGPU ISA plus `rocprof` source correlation |
| Timeline | simulator trace plus CSV | `nsys` GPU trace; ncu sampling | `rocprofv3`/`rocprof-sys` trace |
| Simulator | `msprof op simulator` | not supported | not supported |
| Compiled IR | `ttir`/`bcmlir`/`npubin` | `ttir`/`ttgir`/`llir`/`ptx`/`cubin` | `ttir`/`ttgir`/`llir`/`amdgcn`/`hsaco` |
| Roofline | PMU-derived curves | SpeedOfLight plus empirical envelope | counter-derived plus empirical envelope |
| Formal evaluation | KGS plus supplementary checks | pinned native full-call contract | pinned native full-call contract (`dcu_native_pytorch`) |
| Upstream FlagGems | packaged `runtime upstream-test` | native workspace commands | native workspace commands |

Read [Ascend](ascend.md), [NVIDIA](nvidia.md), or [Hygon DCU](dcu.md) before
collection. Use [template](template.md) to add a vendor.

Instruction/source evidence is not necessarily instruction execution time. Each backend
declares whether its values are durations, cycles, samples, or percentages; normalize
the fields without changing that meaning.

## Normalized evidence

Raw vendor reports remain authoritative. Normalized evidence is a source-bound view
used by the shared analyzers; it does not replace the original bytes. This schema is the
adapter contract: packaged Ascend commands expose equivalent fields in their existing
artifact formats, while a new backend must map its raw evidence into these fields.

```text
paired/v1
  spec          operator, source_sha256, case, reference_kind, backend, device
  observations  kernel, unit, metric, value, unit, aggregation, distribution, scope

listing/v1
  source_sha256, case, backend
  kernels[].units[].instructions[]
    pc, op, pipeline, duration_us, cycles, source {file, line}

timeline/v1
  source_sha256, case, backend
  lanes[]
  events[]      lane, start, duration, name, pc

ir/v1
  source_sha256
  files[]       kind, path, sha256

evaluation/v1
  cases[], geo_mean, checks[], decision
```

Rules:

- Preserve units, aggregation, distribution, and scope. Do not convert a sampled
  percentage, replay duration, or counter total into a different scope.
- Keep raw artifact paths and SHA-256; vendor-specific fields may live in
  `vendor_extras`, but must not replace required normalized fields.
- Overlapping pipeline, kernel, or stream durations are never summed into latency.
- Missing evidence stays missing. Do not synthesize a metric to satisfy a schema.
- One source/case/backend identity per comparison. Historical or cross-backend evidence
  is `background` with its original identity.

Cross-vendor device telemetry is separate from these backend schemas. `hgkda hardware`
uses the external HG-Profiler CLI to retain vendor SMI output and emit
`hgkda.hardware/v1`: devices, metric catalog, timestamped samples, and per-device metric
summaries. It is ambient observation only: it does not pair kernels, prove workload
attribution, or provide formal timing, and it must not be mapped into `paired/v1` or
passed to the backend parsers.

## Command boundary

Core commands consume normalized evidence or source identity: `knowledge`, `gate`,
`curate`, `retrieve`, `context` (with a valid comparison), `feedback` (with a matching
result schema), and `roofline` (with its documented facts).

Backend commands supply evidence: `collect`, `pair`, `simulate`, `preflight`,
`evaluate`, and `upstream-test`. Availability follows the capability declaration.
Packaged `collect`/`pair`/`simulate` implementations target Ascend; NVIDIA and Hygon DCU
use their pinned native `preflight`/`evaluate` adapters. See [Ascend](ascend.md),
[NVIDIA](nvidia.md), and [Hygon DCU](dcu.md).

Never pass one backend's raw report to another backend's parser. Never relabel NVIDIA
SASS or `nsys` lanes as Ascend simulator pipelines, never relabel AMDGPU ISA or
`rocprof` lanes as NVIDIA or Ascend evidence, and never relabel `npubin` as a
CUDA/HSACO artifact.

## Adding a backend

1. Copy [template](template.md) to `<vendor>.md` and fill the declaration.
2. Implement a collector/parser adapter that produces the normalized evidence above and
   retains raw SHAs.
3. Implement the formal evaluator adapter; keep correctness and timing scopes separate.
4. Register the adapter through the backend registry or a package entry point. Core
   analyzers must not import vendor modules.
5. Add raw fixtures and conformance tests for each declared capability. Test unsupported
   capabilities as explicit failures, not fallbacks.
6. Update this matrix and the skill references; verify that existing backends and frozen
   evidence are unchanged.

The test of good abstraction: adding a backend changes its adapter, backend document,
fixtures, and registration only. It does not edit `compare`, `regions`, `timeline`,
`context`, `diagnostics`, or the staged workflow.

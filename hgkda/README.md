<img src="harness-plugin/assets/logo.svg" alt="HG-KDA" width="64" height="64">

# HG-KDA

Hardware-Grounded Kernel Design Agent (HG-KDA) is a general operator optimization
platform and agent skill. It diagnoses operators across supported backends (currently
Ascend NPU, NVIDIA GPU, and Hygon DCU, plus task-defined evaluators) using paired
hardware profiling, source and compiled IR, instruction hotspot regions, pipeline
timelines, and versioned knowledge. An agent skill guides the model; a standalone
Python core computes evidence; optional adapters connect to collection and evaluation.
Offline analysis uses the Python standard library. The host supplies the model.

## Install

Requires Python 3.10 or newer. From this directory, preferably in a virtual environment:

```sh
git lfs pull
python -m pip install .
python -m hgkda doctor
```

LFS supplies original example archives. Installation does not install KG/KGS,
FlagGems, a model client, the device stack, or the external HG-Profiler CLI. See
[optional backends](docs/backends.md).

## Skill deployment

The agent skill can be installed persistently as a local omp plugin or loaded for one
session with `--skill`. See [skill deployment](docs/skill-deployment.md) for the
verified plugin layout, install and refresh commands, usage, and caveats.

## Offline examples

Run from this directory and choose new output paths outside the repository:

```sh
hgkda compare --directory examples/paired-expm1/paired --output ../hgkda-output/compare.json
hgkda context --operator expm1_ --source examples/paired-expm1/candidate.py --comparison ../hgkda-output/compare.json --output ../hgkda-output/context.json
hgkda hotspots --listing examples/matmul-instructions/listing.json --source examples/matmul-instructions/candidate.py --output ../hgkda-output/hotspots.json
hgkda regions --listing examples/matmul-instructions/listing.json --source-map examples/matmul-instructions/source-map.json --output ../hgkda-output/regions.json
```

These produce source-bound comparisons, model context, hotspot rankings, and source
regions. Existing outputs are not overwritten. See [examples](docs/examples.md),
[JSON envelope](schemas/result.schema.json), and [CLI reference](skills/hgkda/references/interface.md).

## Capabilities and workflow

| Capability | Output |
| --- | --- |
| [Backend contract](skills/hgkda/references/backends/README.md) | Shared workflow and per-backend capability/evidence contract; packaged parsers currently Ascend |
| Paired profiling | Per-kernel distributions, counter totals, candidate/reference ratios, movement granularity |
| Staged diagnosis | Mechanism hypotheses, missing evidence, and next investigations |
| Instruction and region analysis | Hotspot rankings, source regions, execution/wait/idle intervals |
| Roofline reference | Contract-matched work, traffic, empirical envelopes, and physical peaks |
| Hardware telemetry | Optional cross-vendor HG-Profiler probe/sample of utilization, memory, thermal, power, and clocks, kept separate from paired evidence |
| [Knowledge index](src/hgkda/data/knowledge/README.md) | Structured normative, backend, operator, and mechanism records with a generated index |
| Context and knowledge | Source-bound evidence, scoped retrieval, and validated deduplication |
| Evaluation | Candidate screening, reviewed formal requests, full results, and performance feedback; delivered Ascend operators keep strict Triton rules |
| Upstream acceptance | Explicit external FlagGems import checks, native correctness tests, and benchmarks |

Fix source and contract, collect paired evidence, inspect source/IR and simulator
regions as needed, propose a testable change, review all candidate paths, evaluate
the full contract, and feed the result back to the model. The host orchestrates rounds;
the Python core does not independently generate or schedule optimization.

Load the [HG-KDA skill](skills/hgkda/SKILL.md) in a model host, or use its equivalent
entry point: `python skills/hgkda/scripts/run_hgkda.py doctor`. For omp installation,
refresh, and usage, see [skill deployment](docs/skill-deployment.md).

## Runtime and measurement

`python -m hgkda.runtime --help` exposes prepare, context, preflight, pair, simulate,
generate, evaluate, and trace actions. Configuration and boundaries are documented
in [public runtime](docs/runtime.md). The package works without `development/`.

Validated collection uses Ascend 910B and CANN 9.0.0 `msprof op` / `msprof op simulator`.
Newer MindStudio Ops Profiler documentation calls the standalone tool `msopprof`.
The tool invokes the vendor simulation library; formal performance comes from real
hardware. NVIDIA collection uses Nsight Compute and Nsight Systems; Hygon DCU collection
uses rocprof/rocprofv3 and rocprof-sys. Both native backends use a pinned native
full-call contract; packaged collection adapters remain Ascend-specific. See the
[NVIDIA backend](skills/hgkda/references/backends/nvidia.md) and
[Hygon DCU backend](skills/hgkda/references/backends/dcu.md). Native runs can execute
their pinned harness on a remote SSH server and container while the control host keeps
source and runs; see [remote server execution](skills/hgkda/references/remote-execution.md).
Strict candidates use Triton throughout; CANN/Ascend C, CUDA/ROCm libraries, and PyTorch
references are recorded separately.
Optional cross-vendor device telemetry is collected with `hgkda hardware` through the
external HG-Profiler CLI and stays separate from profiling and timing; see
[optional backends](docs/backends.md#hardware-telemetry-cross-backend).
Full-call KGS timing, native NVIDIA timing, hardware profiling, simulator costs, and
profiler replay have separate scopes. Overlapping pipeline and instruction durations are
not summed into latency. Delivery status lives in the sibling `operators/index.json`.

# Optional backends

## Backend contract

The skill defines one evidence workflow and a backend adapter contract: capabilities,
raw artifacts, normalized evidence, command boundaries, and formal evaluation. See
[backend contract](../skills/hgkda/references/backends/README.md). Machine-readable
capability and environment facts live in
[`data/knowledge/backends/<name>/backend.json`](../src/hgkda/data/knowledge/backends/README.md);
operational prose remains in the skill references. Packaged collection and parsing
currently target Ascend; other backends use their own adapters and produce the same
normalized evidence.

## Model host and KernelGen

Offline evidence commands (`compare` for the packaged Ascend schema, `diagnose`,
`hotspots`, `regions`, `roofline`, `context`, and `knowledge`) use only the standard
library. They do not start models/devices or depend on KG/KGS. The skill guides
interpretation; the host supplies the model. KG may consume context JSON and use its
Coder role to generate candidates. No KG internal patch is required; other hosts can
invoke the same interfaces.

## KGS evaluation (Ascend)

Adapters use the public HTTP protocol and preserve raw requests/results. Supply the
service address explicitly; there is no private-machine default.

```sh
hgkda kgs status --server http://127.0.0.1:19661
hgkda kgs upload --server http://127.0.0.1:19661 --archive operator.tar
hgkda kgs evaluate --server http://127.0.0.1:19661 --request request.json --review review.json --run-directory /path/out/new-run
```

Requests contain a candidate and the `binding`, `implementation`, and `settings`
accepted by the current KGS version. The pinned KGS client constructs contract bundles;
upload verifies SHA. Default to one request. `num_trials` repeats timing inside a
request, not independent high-score retries.

If contract and candidate both export `run(A)`, keep the contract name and adapt
candidate bindings explicitly. KGS rejects conflicting `run` and operator-name
functions. A Python preflight does not establish that KGS reconstruction can load
the interface; return failures to the generating model and evaluate the new source.

Screen known paths and review all code/fallback paths before submission. After a timeout,
query the original `operation_id` before deciding to retry; never replay automatically.
Static screening is not a full strict-Triton audit or formal performance acceptance.

## Hardware collection (Ascend)

Collection reads explicit JSON: `argv`, `source`, `source_sha256`, and optional `cwd`,
`environment`, `timeout_seconds`. `argv` is an argument array for `msprof op`;
`--run-directory` selects a new output directory. Success alone does not prove a complete capture.

Initialize CANN, device ownership/locks, and the target environment before collection.
Keep target work unchanged. Collection/evaluation use exclusive device access;
logs, environments, and caches live outside the repository. See the
[Ascend backend](../skills/hgkda/references/backends/ascend.md).

### NVIDIA collection

NVIDIA runs use external `ncu` and `nsys` collection with a pinned native full-call
contract. The packaged `collect` adapter is still an explicit `msprof op` adapter; do
not pass ncu/nsys exports to it, to `compare`, or to the simulator listing/trace parsers.
Keep raw reports and source/case/GPU/toolkit identity. See the
[NVIDIA backend](../skills/hgkda/references/backends/nvidia.md).

## Measurement scopes

Formal performance is backend-defined: KGS full-call timing on Ascend; the pinned native
full-call contract on NVIDIA. Hardware profiling, simulation, and profiler replay have
separate costs. CANN/Ascend C, CUDA libraries, and PyTorch references remain distinct;
do not switch reference scope or compare scores across backends to inflate speedup.

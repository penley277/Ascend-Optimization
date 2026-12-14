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

### Hygon DCU collection

Hygon DCU runs use external `rocprof`/`rocprofv3` kernel profiling and `rocprof-sys`
timelines with a pinned native full-call contract. The packaged `collect`, `pair`, and
`simulate` adapters remain Ascend-specific; do not pass `rocprof` exports to `compare`,
`hotspots`, `regions`, or `timeline`. Keep raw reports and source/case/device/DTK/toolkit
identity. See the [Hygon DCU backend](../skills/hgkda/references/backends/dcu.md).

### Remote native execution

NVIDIA and Hygon DCU `preflight`/`evaluate` can run the pinned harness on an SSH
server and container while source, contracts, reviews, and run directories stay on
the control host. Add a `transport` block with `ssh_host`, `container`,
`remote_root`, and the remote `device_python`; the packaged driver pushes frozen
bytes, verifies SHA-256, runs the harness, and pulls the JSON back. See
[remote server execution](../skills/hgkda/references/remote-execution.md).

## Hardware telemetry (cross-backend)

[HG-Profiler](https://github.com/penley277/HG-Profiler) supplies vendor SMI device
telemetry for NVIDIA (`nvidia-smi`), Ascend (`npu-smi`), and Hygon DCU
(`rocm-smi`/`hy-smi`) through one CLI. Build its `cli/` (Rust) or install a released
static binary on the Linux host that runs HG-KDA; the control host may reach the device
locally, over SSH, or inside a container. The CLI is not a Python dependency and does
not start the HG-Profiler web service.

`hgkda hardware` reads an explicit JSON configuration bound to a candidate source:

```json
{
  "source": "/path/candidate.py",
  "source_sha256": "<sha256>",
  "operator": "log10_",
  "case": "timing-1",
  "tool": "hg-profiler",
  "target": {"kind": "ssh", "host": "10.0.0.8", "user": "root",
             "key": "~/.ssh/id_ed25519", "strict_host_key": false},
  "sampling": {"interval_seconds": 1, "duration_seconds": 10, "count": 10}
}
```

```sh
hgkda hardware --config hardware.json --run-directory /path/runs/new-hardware
```

Omit `sampling` to probe vendor, devices, metric catalog, and `ncu`/`nsys` availability
without sampling. `target` accepts `local`, `ssh`, or `container` (with an optional
nested `ssh` block and `runtime` `docker`/`podman`). SSH uses the system OpenSSH client,
which resolves aliases and keys; set `user` and `port` explicitly when they differ from
the local account or alias, because the adapter passes them as `user@host` and `-p`.
SSH passwords and private-key passphrases are not accepted in the configuration or
command line; export `HG_PROFILER_SSH_PASSWORD` or `HG_PROFILER_SSH_PASSPHRASE` in the
process environment that runs `hgkda hardware`. Pin the HG-Profiler release or commit
used for accepted evidence; `request.json` records the reported version.

The adapter runs `probe --json` and, when configured, `sample --format jsonl`, and
writes a new directory containing:

| File | Content |
| --- | --- |
| `request.json` | resolved executable/version, target, argv, source identity, and environment names |
| `probe.json`, `probe.stderr.txt` | raw probe JSON and diagnostics |
| `samples.ndjson`, `sample.stderr.txt` | raw NDJSON event stream and diagnostics |
| `hardware.json` | `hgkda.hardware/v1` normalized devices, metric catalog, samples, per-device metric summaries, raw SHAs |
| `collection.json` | status, counts, return codes, raw and normalized identities |

Status is `completed` only when the stream reaches `stopped` without error events;
`degraded` keeps collected samples and records error messages; invalid JSON, a missing
sample, a nonzero exit, or a timeout fails the command and retains raw output. Probe and
sample identities must agree on vendor, collector, and target, or the capture fails.

Telemetry is ambient device observation, not paired profiling. It does not prove a
workload was running, does not attribute utilization to a kernel, and is never formal
latency, a counter total, or a speedup. Start the sampling window around the backend's
launch when a workload-adjacent view is needed; sample timestamps delimit the window but
do not attribute samples to kernels. Do not pass it to `compare`, `diagnose`,
`roofline`, `regions`, or `timeline`, and do not substitute it for the backend's paired
collection.

## Measurement scopes

Formal performance is backend-defined: KGS full-call timing on Ascend; the pinned native
full-call contract on NVIDIA and Hygon DCU. Hardware profiling, simulation, and profiler
replay have separate costs. CANN/Ascend C, CUDA libraries, ROCm libraries, and PyTorch
references remain distinct; do not switch reference scope or compare scores across
backends to inflate speedup.

# Public runtime

Install `hgkda/`, then use `python -m hgkda` for offline analysis and
`python -m hgkda.runtime` for device/model actions. These interfaces are packaged;
they do not locate scripts inside a development checkout. Backend capabilities and
normalized evidence are defined in the
[backend contract](../skills/hgkda/references/backends/README.md); the packaged runtime
actions below are Ascend-configured unless a native backend is selected.

## Prepare and evaluate

Provide explicit environment JSON with `container`, `device`, `device_python`, `sdk`,
`lock`, `kgs_server`, shared run directories, package path, and device configuration.
On Ascend the device needs matching Triton, torch_npu, and CANN. On NVIDIA it needs
matching Triton and CUDA; on Hygon DCU it needs matching Triton and DTK/ROCm. Both native
backends use a pinned full-call harness, and the packaged runtime runs that harness for
`preflight` and `evaluate` without docker, CANN, or KGS.
KGS is an external configured service; public commands do not start unrelated
infrastructure.

```sh
python -m hgkda.runtime prepare --operator-directory /path/operators/log10_ --package /path/hgkda --environment /path/environment.json --run-directory /path/runs/new-run
python -m hgkda.runtime context --config /path/runs/new-run/config.json
python -m hgkda.runtime preflight --config /path/runs/new-run/config.json
python -m hgkda.runtime evaluate --config /path/runs/new-run/config.json
```

NVIDIA runs set `backend` to `nvidia` and provide `device`, `device_python`,
`native_harness`, and `reference_kind=native_pytorch` (plus optional `lock` and
`harness_version`). Hygon DCU runs use the same fields with `backend=dcu`,
`reference_kind=dcu_native_pytorch`, and `harness_version=dcu-native-harness/1`. The
harness is pinned by SHA in the run config; its scores are only relative to the
delivered PyTorch reference on that backend and never comparable to CANN or to another
backend.

### Remote native execution

Add an explicit `transport` block to run the same native `preflight`/`evaluate` on an
SSH server and container. Source, contracts, reviews, and the run directory remain on
the control host; the harness runs remotely.

```json
{
  "backend": "nvidia",
  "device": "0",
  "device_python": "/usr/bin/python3",
  "native_harness": "/local/harness.py",
  "reference_kind": "native_pytorch",
  "transport": {
    "ssh_host": "gpu-server",
    "container": "cuda-env",
    "container_runtime": "docker",
    "remote_root": "/srv/hgkda",
    "device_python": "/opt/venv/bin/python",
    "ssh_key": "~/.ssh/id_ed25519",
    "strict_host_key": true
  }
}
```

The packaged `remote_driver.py` creates a fresh directory under `remote_root`, pushes
the frozen operator tree, harness, source, and request with SHA-256 checks, runs the
harness with `transport.device_python` inside the container, and pulls the JSON back.
The top-level `device_python` is not used by remote execution; `transport.device_python`
is the remote container interpreter.
Passwords and key passphrases are not accepted; configure the system OpenSSH client.
See [remote server execution](../skills/hgkda/references/remote-execution.md).

`prepare` copies the selected delivery source exactly and records its
`source_backend` and `execution_backend`. `prior_best_source_provided=true` only when
they match; a delivered Ascend source under an NVIDIA/DCU run is marked
`portability_required=true`, and the agent must rewrite launch/stream/tuning for the
target before measuring. This is a contract/reference start, not generation from
scratch. A relocated original contract retains its reference identity; a new
contract records a new hash. Native runs may set optional `device_label` or
`device_identity`; local evaluation also queries `torch.cuda.get_device_properties`, so
history separates GPU models even when the harness reports only `cuda:0`. Remote
transports skip that local query: set `device_identity` explicitly when the remote
harness reports only `cuda:N`, otherwise runs from different GPUs share one series.
Remote runs label the machine from `transport.ssh_host`; set `machine` or `machine_ip`
to override it, and the dashboard shows the machine beside the device. Reviews live in
`source-reviews/<SHA>.json` and expire
when source changes. Preflight cannot replace full evaluation.

## Collection and generation

```sh
python -m hgkda.runtime pair --config /path/runs/new-run/config.json --case log10_-timing-3
python -m hgkda.runtime simulate --help
python -m hgkda.runtime generate --config /path/runs/new-run/config.json --invocation iteration-1
```

The current model adapter invokes local Claude Code. An external `model-settings.json`
selects the model and credentials; never commit this file into research artifacts.
Each invocation requests a concrete change. The host handles review, rounds, and
stopping; do not describe this as autonomous scheduler behavior.

Default `optimization_policy=performance_first` imposes no search budget and does not
stop at the acceptance threshold. `generate` defaults to `--max-turns 0` and
`--generation-timeout 0` (unlimited within the invocation). No outer generation deadline
is added. The host returns full results and continues after failures unless the user
sets a budget or stop. `optimization_policy=target_only` implements an explicit stop-at-target
request. Model context capacity and device-service timeouts still apply. Runtime
transport timeouts support recovery and do not become optimization budgets.

Paired collection preserves every device task and CSV when a call launches multiple
kernels. Comparisons retain kernel distributions, task counts, totals, and names for
that capture. One task duration is not a multi-kernel call latency. Logical CSV identity
ignores timestamp-only filename changes while preserving raw SHA. Full scores come from KGS.

Select multi-kernel simulation with
`python -m hgkda.runtime.collect_simulator --kernel-name <discovered-symbol>` using
current-source discovery and invocation data; record why that kernel was chosen.
Missing captures remain explicit missing stages. Do not fix targets by historical filenames.

Trace units are cross-checked against non-synchronization instruction CSVs on the same
PC/core. Scalar records may have different scopes; do not force a match. Preserve
piecewise clocks when frequency changes. Synchronization interpretation is described
in the [skill interface](../skills/hgkda/references/interface.md).

External device imports use explicit `device_pythonpath`; the runtime does not default
to an internal FlagGems snapshot.

## Decisions and replay

Actions automatically record events and source/artifact bindings. Before changing a
candidate, submit `python -m hgkda.runtime decision`; export with
`python -m hgkda.runtime trace`. See [continuous trace](../skills/hgkda/references/trace.md).
Knowledge retrieval reads `data/knowledge/index.json`, which is generated from
`normative/`, `backends/<name>/backend.json`, `operators/`, and one-record-per-file
`mechanisms/`. Run `python -m hgkda.knowledge_build --check` after editing knowledge.

Original agent logs remain immutable. Public packaged knowledge retains historical
provenance identifiers without depending on their original files at runtime.

## Acceptance layers

| Layer | Entry point | Scope |
| --- | --- | --- |
| Full KGS contract | `runtime evaluate` -> external KGS | Frozen correctness, special values, and full-call timing on Ascend |
| HG-KDA supplementary | Same evaluate action -> bound `operators/<name>/checks/` | Dual references, source paths, special values, required semantics |
| Native FlagGems | `runtime upstream-test` -> external pinned workspace | Import/dispatch, native accuracy, native benchmark |
| Native NVIDIA contract | host-provided pinned harness | Frozen correctness, special values, and full-call timing on NVIDIA |
| Native DCU contract | host-provided pinned harness | Frozen correctness, special values, and full-call timing on Hygon DCU |

`validation.py` interprets results rather than executing every test. Bind each layer
to the same integrated source; rerun after changes. Native benchmark scores do not
replace KGS scores, and native scores from one backend do not replace Ascend KGS scores
or another backend's native scores. Software
unit tests in `development/tests` are separate.

## Native upstream acceptance

`python -m hgkda.runtime upstream-test --config /path/upstream-test.json` verifies an
explicit external Git workspace/commit, source hashes, actual imports, device, and
new output directory. The generating model owns integration code. Tests and tolerances
stay unchanged. The adapter selects exact operators via upstream `tools/run_tests.py`,
does not enable quick mode, and preserves raw results. Missing timing, collection
errors, or all-skipped cases cannot pass. See [upstream validation](../skills/hgkda/references/upstream-validation.md).

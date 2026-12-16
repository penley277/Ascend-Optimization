---
name: kernel-design
description: Drive HG-KDA evidence-bound operator optimization across supported backends through kda_* MCP tools: candidate work, device preflight, formal evaluation, independent retest, and optimization history. Supports delivered Ascend/NVIDIA/Hygon DCU operators and trusted task.json workflows, including NVIDIA ncu compute-triage routing when the bottleneck is unknown.
---

# HG-KDA Operator Optimization

Use the `kda_*` MCP tools to run an evidence-bound optimization loop. The calling model writes candidates; the plugin only executes explicit actions, binds identities, and displays state. Never edit frozen delivery records, fabricate evaluations, or present diagnostic evidence as a formal result.

## When to use

- Optimize, diagnose, or retest an `operators/` delivery on Ascend, NVIDIA, or Hygon DCU.
- Optimize a single-file operator that is not in `operators/`, with a trusted `task.json`.
- Inspect run stages, decisions, preflight, formal scores, diffs, and history.

Not for: rewriting frozen evidence, inventing device configuration, or replacing the candidate's device computation with PyTorch/CANN/HIP.

## Modes

### Delivered operator

`kda_start(operator=..., environment=...)` prepares a run from the frozen delivery.
- Ascend: KGS full-contract evaluation; environment needs `container`, `device`, `device_python`, `sdk`, `lock`, `kgs_server`.
- NVIDIA: pinned native harness; environment needs `device`, `device_python`, `native_harness`, `reference_kind=native_pytorch`.
- Hygon DCU: pinned native harness; environment needs `device`, `device_python`, `native_harness`, `reference_kind=dcu_native_pytorch`.
- Remote native: add a `transport` block (`ssh_host`, `container`, `remote_root`, `transport.device_python`, optional `container_runtime`, `ssh_port`, `ssh_key`, `strict_host_key`). Source, reviews, and the run stay on the control host; the pinned harness runs in the remote container. See `references/backends.md`.
- Scores are comparable only within the same `reference_kind`. Never compare `native_pytorch`, `dcu_native_pytorch`, or CANN records.

### Trusted task

`kda_start(task="/path/to/task", trusted=True)` for a single-file operator with its own evaluator.
- The task tree is snapshotted; caches, VCS metadata, `.env`, and common credentials are excluded.
- Commands use `{source}`, `{output}`, `{run}`, `{workspace}`, `{config}`, `{operator}`.
- The evaluator owns reference, correctness, and timing; the plugin stores its normalized result.
- Untrusted tasks are rejected. Details: `references/task-mode.md`.

### Warm start from a prior run

`kda_start(operator=..., start_from="<run>", start_source="best")` prepares a new run and imports exactly one source from an existing run. `start_source` accepts `best`, a round id/index, or a source SHA. Only source bytes move: scores, decisions, reviews, and controller state are not imported. The new run records `start_source` in `config.json` and `starter-provenance.json`, and still needs its own review, preflight, and formal evaluation. Cross-run import requires the same operator.

## Prechecks

1. Call `kda_doctor`. For delivery, require `distribution.ok` and `hgkda_import.ok`; for pure task mode, `mode=task` is sufficient.
2. Call `kda_operators` for delivery or read the task operator; confirm the source SHA.
3. If no effective environment is configured for a delivery, call `kda_discover`, then `kda_configure(discover=true)` with the distribution and any confirmed overrides. Use `environment_json` to supply only missing fields. Do not guess the backend, device, container, harness, or service when the probe cannot resolve them.
4. Persist confirmed paths with `kda_configure` (`distribution`, `environment`, `runs_root`). Environment variables still override.
5. For a local native run, confirm `device.ok` and visible `/dev/nvidia*` (NVIDIA) or `/dev/kfd` plus `/dev/dri/renderD*` (Hygon DCU). With a `transport` block, `kda_doctor` probes the remote SSH host and container instead; confirm both show `ok`. A sandboxed Host without device or network access must be relaunched outside bwrap. The skill does not elevate privileges.

Use known paths and detected facts first. Ask only for missing or ambiguous fields that the host cannot determine. Do not require the user to author an environment JSON file.

## Run layout

```text
<run>/
├── config.json / controller-state.json
├── task-snapshot/ / task-manifest.json       # task mode
├── workspace/
│   ├── starter.py / candidate.py
│   ├── task.json                             # task mode
│   ├── context-brief.json / diagnosis.json
│   └── latest-preflight.json / performance-feedback.json
├── trace/{events,sources,artifacts,evidence,decisions,rounds}/
├── source-reviews/<SHA>.json
├── attempts/<SHA>/preflight.json
├── formal-<SHA-prefix>/{performance-feedback.json,audit-final.json,candidate.py,evaluation/}
└── agent-calls/<invocation>/
```

Never overwrite these records. Evidence is bound to source SHA; diagnostics and formal results stay separate.

## Loop

### 1. Context

- `kda_status`: stage, source SHA, best accepted version, recent events.
- `kda_advance(action="context")`: refresh `context-brief.json` and knowledge.
- Ascend only: `pair` and `simulate`; confirm the case name comes from the contract.
- NVIDIA/DCU/task: `pair` and `simulate` are blocked; use external diagnostics (ncu/nsys or rocprof/rocprof-sys) as evidence, not formal scores. On NVIDIA, when no source-bound capture explains the current candidate, follow `references/ncu-triage.md` and record the capture as `probe` evidence before the next edit. Remote native runs execute the same `preflight`/`evaluate` actions through the transport driver.

### 1a. Triage before guessing (NVIDIA)

Skipping the profile turns the next round into a guess. When the current candidate has no bound capture, collect one launch with the packaged helper (`scripts/ncu_triage.py`), route Decisions 0-2 through `hgkda triage`, and finish Decisions 3-7 from the counters. See `references/ncu-triage.md`. A decision that names a bottleneck without a duration and a dominant limiter is an unknown, not evidence.

### 2. Decision before edit

Call `kda_record(kind="decision", ...)` before editing `workspace/candidate.py`:
- `hypothesis`, `change`, `expected`, `validation`;
- `evidence` entries with `path`, `category`, `role`, `finding`;
- `alternatives`, `discriminating_observation`, `unknown`.

Evidence categories: `paired_profiling`, `simulator`, `source_ir`, `roofline`, `knowledge`, `evaluation`, `probe`, `other`. Do not claim `disambiguation` unless two explanations were actually distinguished.

### 3. Candidate

- Modify only `workspace/candidate.py`.
- One independently testable performance mechanism per round.
- Strict Triton for delivered operators: all device computation, copies, layout changes, and fallbacks use Triton. CANN/Ascend C, CUDA, and ROCm libraries are reference only.
- **Cross-backend starter:** a delivered Ascend source on NVIDIA/DCU is a contract reference, not a target prior best. Read `context-brief.json` `portability` and `starter-provenance.json`; rewrite `torch_npu`/`torch.npu`/`_npu_` stream paths, `triton.backends.ascend`, Ascend launcher ABI (`packed_metadata`, `enable_msprof_register_tensor`), `msprof` branches, UB tiles, and 40-core grids for the target before measuring. A slow first run from an Ascend wrapper is a portability failure, not a baseline.
- Preserve dtype, shape, stride, offset, aliasing, special values, current device, and current stream. Do not cache tensor results or old streams.
- `kda_record(kind="review")` rejects blocking Ascend-only paths for native targets; rewrite first, then review.

### 4. Path review

Read the full candidate and review every call path, dependency, fallback, and host bridge. Then:

```text
kda_record(
  kind="review",
  reviewer="<reviewer and scope>",
  review_note="<entry, kernels, fallbacks, host calls, dependencies>",
  method="<round method>",
  all_branches_reviewed=true,
  dependencies_reviewed=true,
  reviewed_host_bridges=[{"line": 172, "call": "torch._C._cuda_getCurrentRawStream", "reason": "stream handle only; no device computation"}]
)
```

The plugin runs static screening for delivered operators, or skips it when a trusted task sets `gate: "none"`. A static pass is not a path review. A `bridge_candidate` issue is admitted only by an exact `{line, call, reason}` declaration; prose without line/call does not waive it, and kernel-internal PyTorch calls or forbidden data movement remain rejected.

### 5. Preflight

`kda_advance(action="preflight")`.
- Ascend: compiled artifacts and supplementary correctness.
- NVIDIA/Hygon DCU: pinned harness `verify`.
- Task: the task's preflight command.
Preflight passing only permits a formal evaluation; it is not a performance conclusion.

### 6. Formal evaluation

`kda_advance(action="evaluate")`.
- Ascend: full KGS contract.
- NVIDIA/Hygon DCU: pinned native harness and full-call timing.
- Task: the task's evaluate command.
A formal score requires a source-bound, complete run. Keep timeouts and failures as explicit records; do not auto-resubmit.

### 7. Continue or retain

`performance_first` is the default: the threshold decides retention, not when to stop. Change the hypothesis, tiling, data organization, or layer when a mechanism shows no gain. `target_only` stops only when explicitly requested. Preserve the best source and all negative results.

If the current candidate is worse than the retained best or the original seed, restore exact bytes with `kda_restore(round="best", reason="...")` (or a specific round/SHA). Restoration imports source only; existing review, preflight, and formal records are reused by SHA, and any new measurement still binds to the restored bytes. Never retype a candidate from memory.

## History and UI

- `kda_history(operator)` groups formal points by `backend/device/reference_kind` (series); best envelopes and dashboard curves never mix GPUs or references.
- `kda_status` returns stages, rounds, decisions, preflight, formal results, and events.
- `kda_dashboard` starts the read-only loopback dashboard. The dsh sidebar uses the same route.
- `kda_job` queries or stops headless jobs.

## Headless harness

`kda_launch` starts one headless role session in the run workspace with the same run directory, tools, and dashboard. In omp it uses `omp -p --mode json`; in a dsh profile it uses `dsh --profile headless --json --approval-policy never -` with the prompt on stdin. Do not start a second active job for the same run. Headless mode does not bypass decision, review, or evaluation rules; only use it in trusted run directories. dsh uses the headless profile's model and has no `--max-time` flag; stop long roles with `kda_job`.

## Multi-agent swarm

`kda_swarm` parallelizes search, not one run's evidence chain.

- `parallel_runs`: one independent run and one `author` per hypothesis. Each run has its own `candidate.py`, trace, review, and formal directory.
- `staged`: one run with `analyst` → `author` → `reviewer` role handoffs. Only one role is active at a time; `advance` starts the next one.
- `max_parallel` limits model jobs, not device concurrency. `pair`, `simulate`, `preflight`, and `evaluate` still take the environment lock.
- The analyst and reviewer are read-only with respect to `candidate.py`; the reviewer records a review through `kda_record`.
- `select` ranks only source-bound formal points inside one backend/device/reference series. Mixed devices or references are reported separately, never averaged.
- Never point two runs at the same directory or candidate. A failed role marks that run `attention`; other runs continue.
- In a dsh Host, `start` returns a `delegation` list instead of launching processes. Call the native `subagent` tool once per entry with `name`, `cwd`, and `task`; then call `advance(completed=[run_id,...])` for the next role and `select`. `KDA_DSH_NATIVE=0` falls back to the external headless launcher.

See `references/swarm.md` for the full plan, start, status, advance, select, and CLI examples.

## Failures and unknowns

- Preserve the failure site and explicit follow-ups; never turn a failed collection into evidence.
- Missing timestamps stay missing; do not infer causality from adjacency.
- Simulator instruction time is not formal latency; do not add overlapping pipeline times.
- Do not modify `operators/` frozen originals; new results live in the run and history.
- `kda_advance(action="evaluate")` refuses to resubmit an existing source: `already_evaluated` reuses a completed formal result, while `FORMAL_EVALUATION_INCOMPLETE` points at `operation.json`/`transport-error.json`. Resolve the operation id first; do not clear the formal directory or resubmit automatically.
- `kda_status` verifies formal evidence at read time. `evidence_verified=false` means the declared source differs from `candidate.py` bytes; that point is excluded from the best/history envelope and must be investigated, not re-scored.

## Tools

| Tool | Purpose |
| --- | --- |
| `kda_doctor` | installation, delivery, dashboard, harness, environment, device nodes |
| `kda_discover` | probe local hardware and return environment fields and gaps |
| `kda_configure` | persist distribution, environment, runs root |
| `kda_wiki_search` | metadata-filtered wiki search with bounded body scan, snippets and paging |
| `kda_operators` | delivery index or a single operator |
| `kda_start` | prepare a delivery or trusted task run |
| `kda_status` | stages, rounds, formal results, events, jobs |
| `kda_advance` | one context/pair/simulate/preflight/evaluate action |
| `kda_record` | decision before edit, or path review |
| `kda_restore` | restore exact source bytes into the candidate; never imports scores |
| `kda_launch` | headless harness loop |
| `kda_swarm` | plan/start/status/advance/select/stop multi-agent runs |
| `kda_job` | query or stop a headless job |
| `kda_history` | cross-run optimization history |
| `kda_dashboard` | start, query, stop, or open the dashboard |

## Knowledge retrieval

Use `kda_wiki_search` before inventing a mechanism. It reads the distribution's
`knowledge/index.json`, filters metadata first, then scans a bounded body with
whole-token matching and a small alias map (`ub`/`mte`/`ptr`). Exact operator records
rank first; `validated` records rank above observed failures and historical
observations. Results include `matched_in` and a bounded `snippet`; use `offset` to
page. Read a single entry with `kda://wiki/<id>` or `kda://wiki/index`. Knowledge is
evidence-bound; missing records stay missing, and scores remain non-comparable across
`reference_kind`.

## References

- `references/task-mode.md`: task schema, result contract, trust and snapshot rules.
- `references/backends.md`: Ascend/NVIDIA/Hygon DCU environment, actions, reference semantics, migration.
- `references/swarm.md`: multi-agent modes, role contracts, selection, and failure handling.
- `references/ncu-triage.md`: NVIDIA ncu capture, `facts.json`, `hgkda triage` Decisions 0-2, source-level 3-7, and the decision→Triton action map.
- The run's `workspace/skills/hgkda/` contains the HG-KDA interface and backend references for delivery runs.

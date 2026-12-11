---
name: kernel-design
description: Drive HG-KDA operator diagnosis, strict Triton candidate work, device preflight, formal evaluation, and optimization history through kda_* MCP tools. Supports delivered Ascend/NVIDIA operators and trusted single-file task.json workflows.
---

# HG-KDA Kernel Design

Use the `kda_*` MCP tools to run an evidence-bound optimization loop. The calling model writes candidates; the plugin only executes explicit actions, binds identities, and displays state. Never edit frozen delivery records, fabricate evaluations, or present diagnostic evidence as a formal result.

## When to use

- Optimize, diagnose, or retest an `operators/` delivery on Ascend or NVIDIA.
- Optimize a single-file operator that is not in `operators/`, with a trusted `task.json`.
- Inspect run stages, decisions, preflight, formal scores, diffs, and history.

Not for: rewriting frozen evidence, inventing device configuration, or replacing the candidate's device computation with PyTorch/CANN.

## Modes

### Delivered operator

`kda_start(operator=..., environment=...)` prepares a run from the frozen delivery.
- Ascend: KGS full-contract evaluation; environment needs `container`, `device`, `device_python`, `sdk`, `lock`, `kgs_server`.
- NVIDIA: pinned native harness; environment needs `device`, `device_python`, `native_harness`, `reference_kind=native_pytorch`.
- Scores are comparable only within the same `reference_kind`. Never compare `native_pytorch` with CANN.

### Trusted task

`kda_start(task="/path/to/task", trusted=True)` for a single-file operator with its own evaluator.
- The task tree is snapshotted; caches, VCS metadata, `.env`, and common credentials are excluded.
- Commands use `{source}`, `{output}`, `{run}`, `{workspace}`, `{config}`, `{operator}`.
- The evaluator owns reference, correctness, and timing; the plugin stores its normalized result.
- Untrusted tasks are rejected. Details: `references/task-mode.md`.

## Prechecks

1. Call `kda_doctor`. For delivery, require `distribution.ok` and `hgkda_import.ok`; for pure task mode, `mode=task` is sufficient.
2. Call `kda_operators` for delivery or read the task operator; confirm the source SHA.
3. Validate the environment for the selected backend. Never guess container, device, or service values.
4. Persist user-provided paths with `kda_configure` (`distribution`, `environment`, `runs_root`). Environment variables still override.
5. For NVIDIA, confirm `device.ok` and visible `/dev/nvidia*`; a sandboxed Host needs to be relaunched outside bwrap. The skill does not elevate privileges.

Missing distribution or environment: stop and ask the user for the path. Do not synthesize configuration.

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
- NVIDIA/task: `pair` and `simulate` are blocked; use external diagnostics (ncu/nsys) as evidence, not formal scores.

### 2. Decision before edit

Call `kda_record(kind="decision", ...)` before editing `workspace/candidate.py`:
- `hypothesis`, `change`, `expected`, `validation`;
- `evidence` entries with `path`, `category`, `role`, `finding`;
- `alternatives`, `discriminating_observation`, `unknown`.

Evidence categories: `paired_profiling`, `simulator`, `source_ir`, `roofline`, `knowledge`, `evaluation`, `probe`, `other`. Do not claim `disambiguation` unless two explanations were actually distinguished.

### 3. Candidate

- Modify only `workspace/candidate.py`.
- One independently testable performance mechanism per round.
- Strict Triton for delivered operators: all device computation, copies, layout changes, and fallbacks use Triton. CANN/Ascend C is reference only.
- Preserve dtype, shape, stride, offset, aliasing, special values, current device, and current stream. Do not cache tensor results or old streams.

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
- NVIDIA: pinned harness `verify`.
- Task: the task's preflight command.
Preflight passing only permits a formal evaluation; it is not a performance conclusion.

### 6. Formal evaluation

`kda_advance(action="evaluate")`.
- Ascend: full KGS contract.
- NVIDIA: pinned native harness and full-call timing.
- Task: the task's evaluate command.
A formal score requires a source-bound, complete run. Keep timeouts and failures as explicit records; do not auto-resubmit.

### 7. Continue or retain

`performance_first` is the default: the threshold decides retention, not when to stop. Change the hypothesis, tiling, data organization, or layer when a mechanism shows no gain. `target_only` stops only when explicitly requested. Preserve the best source and all negative results.

## History and UI

- `kda_history(operator)` groups formal points by `reference_kind`; best envelopes never mix references.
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
- `select` ranks only source-bound formal points inside one `reference_kind`. Mixed references are reported separately, never averaged.
- Never point two runs at the same directory or candidate. A failed role marks that run `attention`; other runs continue.
- In a dsh Host, `start` returns a `delegation` list instead of launching processes. Call the native `subagent` tool once per entry with `name`, `cwd`, and `task`; then call `advance(completed=[run_id,...])` for the next role and `select`. `KDA_DSH_NATIVE=0` falls back to the external headless launcher.

See `references/swarm.md` for the full plan, start, status, advance, select, and CLI examples.

## Failures and unknowns

- Preserve the failure site and explicit follow-ups; never turn a failed collection into evidence.
- Missing timestamps stay missing; do not infer causality from adjacency.
- Simulator instruction time is not formal latency; do not add overlapping pipeline times.
- Do not modify `operators/` frozen originals; new results live in the run and history.

## Tools

| Tool | Purpose |
| --- | --- |
| `kda_doctor` | installation, delivery, dashboard, harness, environment, device nodes |
| `kda_configure` | persist distribution, environment, runs root |
| `kda_wiki_search` | search the knowledge index (mechanisms, normative, backends, operators) |
| `kda_operators` | delivery index or a single operator |
| `kda_start` | prepare a delivery or trusted task run |
| `kda_status` | stages, rounds, formal results, events, jobs |
| `kda_advance` | one context/pair/simulate/preflight/evaluate action |
| `kda_record` | decision before edit, or path review |
| `kda_launch` | headless harness loop |
| `kda_swarm` | plan/start/status/advance/select/stop multi-agent runs |
| `kda_job` | query or stop a headless job |
| `kda_history` | cross-run optimization history |
| `kda_dashboard` | start, query, stop, or open the dashboard |

## Knowledge retrieval

Use `kda_wiki_search` before inventing a mechanism. It reads the distribution's
`knowledge/index.json`; exact operator records rank first, then explicit type
transfers, normative docs, backend contracts, and operator pages. Read a single entry
with `kda://wiki/<id>` or `kda://wiki/index`. Knowledge is evidence-bound; missing
records stay missing, and scores remain non-comparable across `reference_kind`.

## References

- `references/task-mode.md`: task schema, result contract, trust and snapshot rules.
- `references/backends.md`: Ascend/NVIDIA environment, actions, reference semantics, migration.
- `references/swarm.md`: multi-agent modes, role contracts, selection, and failure handling.
- The run's `workspace/skills/hgkda/` contains the HG-KDA interface and backend references for delivery runs.

# Multi-agent swarm

`kda_swarm` parallelizes **search**, not one run's evidence chain. Every run keeps
one `workspace/candidate.py`, one trace, one source review per SHA, and one formal
evaluation directory. A swarm only stores the plan, run references, and job ids.

## Modes

| Mode | Runs | Roles | Use |
| --- | --- | --- | --- |
| `parallel_runs` | one per hypothesis | `author` | Explore independent mechanisms or operators at the same time |
| `staged` | exactly one | `analyst` → `author` → `reviewer` | Hand off analysis, implementation, and review without concurrent writers |

`max_parallel` limits model jobs across the swarm. It does **not** increase device
concurrency: `pair`, `simulate`, `preflight`, and `evaluate` still take the environment
lock and run one at a time.

The launcher is selected from the host:

- **dsh (default): native delegation.** `kda_swarm(action="start")` returns a
  `delegation` list. Call the dsh built-in `subagent` tool once per entry with
  `name`, `cwd`, and `task`. Child agents appear in the dsh Subagent panel and inherit
  the Host's MCP tools/skill. Report completion with
  `kda_swarm(action="advance", completed=[run_id, ...])`, then `select`.
- **dsh headless fallback.** With `KDA_DSH_NATIVE=0`, launch
  `dsh --profile headless --json --approval-policy never -` with the prompt on stdin.
  The profile needs the same plugin version, MCP manager, credentials, and model route.
- **omp.** Use `omp -p --mode json` as before.

See the plugin README sections "dsh native subagents" and "dsh headless fallback".

## Roles

| Role | Writes | Must not |
| --- | --- | --- |
| `analyst` | `workspace/analysis.json` | edit `candidate.py`, run device actions, record decisions |
| `author` | `workspace/candidate.py`, decisions, preflight/evaluation calls | edit another run, read historical best outside the workspace |
| `reviewer` | `source-reviews/<sha>.json` through `kda_record` | edit `candidate.py`, run device actions |

A reviewer is an independent model invocation, but its `reviewer` field is still an
author claim. Admission and selection remain bound to source SHA and formal results.

## Start a parallel search

```text
kda_swarm(action="plan", operator="selu_",
          hypotheses=["wider vector tile", "reduce launch wrapper overhead"],
          max_parallel=2)

kda_swarm(action="start", mode="parallel_runs", operator="selu_",
          hypotheses=["wider vector tile", "reduce launch wrapper overhead"],
          environment_json={...}, max_parallel=2)

kda_swarm(action="status", swarm="swarm-...")
kda_swarm(action="select", swarm="swarm-...")
```

Each hypothesis gets its own prepared run and author. Selection ranks only formal
points bound to the current run; different backend/device/reference series are never compared.

## Start a staged run

```text
kda_swarm(action="start", mode="staged",
          runs=[{"run": "<prepared-run-id>", "hypothesis": "scalar lowering"}],
          roles=["analyst", "author", "reviewer"], max_parallel=1)

kda_swarm(action="advance", swarm="swarm-...")
```

`advance` is explicit. It checks the current job and starts the next role only after the
previous role finished successfully. `status` reports completion but never starts work.

## Existing runs

Pass `runs` instead of `operator`/`task` to orchestrate runs prepared by `kda_start`:

```text
kda_swarm(action="start", runs=[
  {"run": "selu_-20261209T...", "hypothesis": "tile A"},
  {"run": "selu_-20261209T...", "hypothesis": "tile B"}
], max_parallel=2)
```

## Invariants and failure handling

- One active role per run; the job registry reserves the slot atomically.
- A failed role marks that run `attention`; other runs continue.
- `select` reports `complete=false` while any run is pending or running.
- Device actions and formal evaluation are serialized by the environment lock.
- Do not point two runs at the same directory, candidate, or review file.

## CLI

```sh
python server/kda_cli.py swarm --action plan --operator selu_ \
  --hypotheses '["tile A","tile B"]' --max-parallel 2
python server/kda_cli.py swarm --action start --operator selu_ \
  --hypotheses '["tile A","tile B"]' --max-parallel 2
python server/kda_cli.py swarm --action status --swarm swarm-...
python server/kda_cli.py swarm --action select --swarm swarm-...
```

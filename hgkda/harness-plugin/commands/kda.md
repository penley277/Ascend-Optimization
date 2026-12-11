---
description: HG-KDA general operator optimization control plane: status, operators, start, dashboard, history, headless loop, restore
argument-hint: "[status|operators|start|dashboard|history|launch|job|restore] ..."
---

Use the `kernel-design` skill and `kda_*` MCP tools for the request below. Read the current state first, then execute the smallest explicit action. Do not skip decisions, reviews, or formal evaluation.

Request: $ARGUMENTS

Mapping:

- No argument or `status`: call `kda_status`; if no run exists, call `kda_dashboard` and explain `kda_start`.
- `operators [name]`: call `kda_operators`; return the delivery details or task runs.
- `start <operator>`: call `kda_doctor`, then `kda_start`. For a general task, require an explicit `trusted=true`. Add `start_from=<run> start_source=best` only when the user asks to start from a prior verified source; the result must still be reviewed, preflighted, and formally evaluated.
- `restore [run] best|<round|sha>`: call `kda_restore` with a concrete `reason`; pass `expected_source_sha256` when the current candidate was just read. Do not copy scores or reuse reviews across runs.
- `dashboard`: call `kda_dashboard(action="ensure")` and return the URL unchanged.
- `history <operator>`: call `kda_history`; explain the baseline, reference kinds, and un-scored attempts.
- `launch [run]`: call `kda_launch`; do not start a second active job for the same run.
- `swarm plan|start|status|advance|select|stop ...`: call `kda_swarm`; use `parallel_runs` for independent hypotheses and `staged` for one run's analyst/author/reviewer handoffs. If the result has `delegation`, call the dsh `subagent` tool once per entry with `name`, `cwd`, and `task`; report completion with `advance(completed=[run_id,...])`.
- `job [status|stop]`: call `kda_job`.
- `advance <action>`: call `kda_advance`; one action at a time; confirm the review binds the current source before device actions.

Hard rules: the model writes candidates; strict Triton for delivered operators; no fabricated preflight, formal results, or history; only a source-bound formal evaluation is a performance conclusion.

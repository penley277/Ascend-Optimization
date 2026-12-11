---
description: HG-KDA kernel-design control plane: status, operators, start, dashboard, history, headless loop
argument-hint: "[status|operators|start|dashboard|history|launch|job] ..."
---

Use the `kernel-design` skill and `kda_*` MCP tools for the request below. Read the current state first, then execute the smallest explicit action. Do not skip decisions, reviews, or formal evaluation.

Request: $ARGUMENTS

Mapping:

- No argument or `status`: call `kda_status`; if no run exists, call `kda_dashboard` and explain `kda_start`.
- `operators [name]`: call `kda_operators`; return the delivery details or task runs.
- `start <operator>`: call `kda_doctor`, then `kda_start`. For a general task, require an explicit `trusted=true`.
- `dashboard`: call `kda_dashboard(action="ensure")` and return the URL unchanged.
- `history <operator>`: call `kda_history`; explain the baseline, reference kinds, and un-scored attempts.
- `launch [run]`: call `kda_launch`; do not start a second active job for the same run.
- `swarm plan|start|status|advance|select|stop ...`: call `kda_swarm`; use `parallel_runs` for independent hypotheses and `staged` for one run's analyst/author/reviewer handoffs. If the result has `delegation`, call the dsh `subagent` tool once per entry with `name`, `cwd`, and `task`; report completion with `advance(completed=[run_id,...])`.
- `job [status|stop]`: call `kda_job`.
- `advance <action>`: call `kda_advance`; one action at a time; confirm the review binds the current source before device actions.

Hard rules: the model writes candidates; strict Triton for delivered operators; no fabricated preflight, formal results, or history; only a source-bound formal evaluation is a performance conclusion.

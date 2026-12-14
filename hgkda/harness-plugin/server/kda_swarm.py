"""Multi-agent orchestration for independent HG-KDA runs.

The swarm parallelizes *search*, not one run's evidence chain:

- every run owns one ``workspace/candidate.py`` and one trace;
- a role is an explicit agent invocation (``analyst``, ``author``, ``reviewer``);
- a run executes roles in order and never runs two roles at once;
- the controller selects a winner from source-bound formal results.

The module only stores plans, run references, and job identifiers.  Candidate
source, decisions, reviews, preflight, and formal results stay in the existing
HG-KDA run layout.
"""

from __future__ import annotations

import os
import re
import secrets
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import kda_core as core

SCHEMA = "kda.swarm/v1"
PLAN_SCHEMA = "kda.swarm-plan/v1"
AGENT_SCHEMA = "kda.swarm-agent/v1"
ROLES = ("analyst", "author", "reviewer")
MODES = ("parallel_runs", "staged")
PARALLEL_ROLES = ("author",)
STAGED_ROLES = ("analyst", "author", "reviewer")
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def swarms_root() -> Path:
    root = core.state_home() / "swarms"
    root.mkdir(parents=True, exist_ok=True)
    return root


def swarm_path(swarm_id: str) -> Path:
    if not SAFE_NAME.match(swarm_id or ""):
        raise core.KdaError("invalid swarm id")
    return swarms_root() / (swarm_id + ".json")


@contextmanager
def _lock():
    """Serialize swarm record updates across parallel MCP server processes."""
    lock = core.state_home() / "swarms.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as handle:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        yield


def _read(swarm_id: str) -> dict:
    document = core.read_json(swarm_path(swarm_id), default=None)
    if not isinstance(document, dict):
        raise core.KdaError("unknown swarm: " + str(swarm_id))
    return document


def _write(document: dict) -> dict:
    document["updated_at"] = utcnow()
    core.write_json(swarm_path(document["id"]), document, mode=0o600)
    return document


def _mode(value: str | None) -> str:
    mode = str(value or "parallel_runs")
    if mode not in MODES:
        raise core.KdaError("mode must be parallel_runs or staged")
    return mode


def _roles(value, mode: str) -> tuple[str, ...]:
    if value is None:
        return PARALLEL_ROLES if mode == "parallel_runs" else STAGED_ROLES
    if isinstance(value, str):
        value = [value]
    roles = []
    for item in value:
        role = str(item)
        if role not in ROLES:
            raise core.KdaError("unknown role: " + role)
        if role not in roles:
            roles.append(role)
    if "author" not in roles:
        raise core.KdaError("every swarm needs an author role")
    if mode == "parallel_runs" and tuple(roles) != PARALLEL_ROLES:
        raise core.KdaError("parallel_runs uses exactly one author role per run")
    if len(roles) != len(value):
        raise core.KdaError("roles must be unique")
    return tuple(roles)


def _hypotheses(value) -> list[dict]:
    if value is None:
        return []
    if isinstance(value, (str, dict)):
        value = [value]
    result = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if isinstance(item, str):
            hypothesis_id, text = f"h{index + 1}", item
        elif isinstance(item, dict):
            hypothesis_id = str(item.get("id") or f"h{index + 1}")
            text = str(item.get("text") or item.get("hypothesis") or "")
        else:
            raise core.KdaError("hypotheses must be strings or objects")
        if not SAFE_NAME.match(hypothesis_id) or hypothesis_id in seen:
            raise core.KdaError("hypothesis ids must be unique and filesystem-safe: " + hypothesis_id)
        seen.add(hypothesis_id)
        result.append({"id": hypothesis_id, "text": text})
    return result


def _runs(value) -> list[dict]:
    if value is None:
        return []
    if isinstance(value, (str, dict)):
        value = [value]
    result = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            result.append({"run": item, "hypothesis": None})
        elif isinstance(item, dict):
            result.append({
                "run": str(item.get("run") or item.get("run_id") or ""),
                "hypothesis": (dict(item["hypothesis"]) if isinstance(item.get("hypothesis"), dict)
                               else (str(item.get("hypothesis")) if item.get("hypothesis") else None)),
            })
        else:
            raise core.KdaError("runs must be strings or objects")
    if any(not item["run"] for item in result):
        raise core.KdaError("every run reference needs a run id or directory")
    return result


def _max_parallel(value) -> int:
    try:
        number = int(value or 1)
    except (TypeError, ValueError):
        raise core.KdaError("max_parallel must be an integer") from None
    if not 1 <= number <= 16:
        raise core.KdaError("max_parallel must be between 1 and 16")
    return number


def _blueprint(*, mode: str, operator: str | None, task: str | None, runs=None,
               hypotheses=None, roles=None, max_parallel=1) -> dict:
    mode = _mode(mode)
    roles = _roles(roles, mode)
    parallel = _max_parallel(max_parallel)
    run_specs = _runs(runs)
    hypotheses = _hypotheses(hypotheses)
    if run_specs and (operator or task):
        raise core.KdaError("pass either runs or operator/task, not both")
    if not run_specs and not (operator or task):
        raise core.KdaError("swarm needs runs or an operator/task")
    if operator and task:
        raise core.KdaError("operator and task are mutually exclusive")
    if not hypotheses:
        if run_specs:
            hypotheses = []
            for index, spec in enumerate(run_specs):
                raw = spec.get("hypothesis")
                text = raw.get("text", "") if isinstance(raw, dict) else (raw or "")
                hypotheses.append({"id": f"h{index + 1}", "text": str(text)})
        else:
            hypotheses = [{"id": "h1", "text": ""}]
    if len(hypotheses) != len(run_specs) and run_specs:
        raise core.KdaError("runs and hypotheses must have the same length")
    if mode == "staged":
        if len(run_specs) > 1 or len(hypotheses) != 1:
            raise core.KdaError("staged mode uses exactly one run and one hypothesis")
        roles = tuple(roles)
    planned = []
    for index, hypothesis in enumerate(hypotheses):
        spec = run_specs[index] if run_specs else None
        planned.append({
            "index": index,
            "hypothesis": hypothesis,
            "run": spec["run"] if spec else None,
        })
    return {
        "schema": PLAN_SCHEMA,
        "mode": mode,
        "operator": operator,
        "task": task,
        "roles": list(roles),
        "max_parallel": parallel,
        "hypotheses": hypotheses,
        "runs": planned,
        "invariants": [
            "one candidate.py and one trace per run",
            "one active role per run",
            "device actions and formal evaluation stay serialized by the environment lock",
            "selection uses only source-bound formal results",
        ],
    }


def plan(*, mode: str = "parallel_runs", operator: str | None = None, task: str | None = None,
         runs=None, hypotheses=None, roles=None, max_parallel: int = 1) -> dict:
    blueprint = _blueprint(mode=mode, operator=operator, task=task, runs=runs,
                           hypotheses=hypotheses, roles=roles, max_parallel=max_parallel)
    blueprint["status"] = "planned"
    return blueprint


def _new_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"swarm-{stamp}-{secrets.token_hex(3)}"


def _run_directory(base: str | None, swarm_id: str, hypothesis_id: str) -> str | None:
    if not base:
        return None
    root = Path(base).expanduser().resolve()
    return str(root / swarm_id / hypothesis_id)


def _create_run(*, blueprint: dict, swarm_id: str, hypothesis: dict, task: str | None,
                trusted: bool, environment, environment_json, policy: str,
                threshold, label: str | None, run_base: str | None) -> dict:
    target = _run_directory(run_base, swarm_id, hypothesis["id"])
    if task:
        prepared = core.prepare_task_run(
            task,
            run_directory=target,
            optimization_policy=policy,
            threshold=threshold,
            label=label or task,
            trusted=trusted,
        )
    else:
        prepared = core.prepare_run(
            operator=blueprint["operator"],
            environment=(environment_json if environment_json is not None else environment),
            run_directory=target,
            optimization_policy=policy,
            threshold=threshold,
            label=(label or blueprint["operator"]) + "/" + hypothesis["id"],
        )
    return prepared["run"]


def _seed(entry: dict, record: dict, state: dict, role: str) -> None:
    run = Path(entry["run_directory"]).resolve()
    core.write_json(run / "workspace" / "swarm.json", {
        "schema": AGENT_SCHEMA,
        "swarm_id": record["id"],
        "run_id": entry["id"],
        "role": role,
        "roles": record["roles"],
        "hypothesis": state.get("hypothesis"),
        "objective": record.get("objective"),
    }, mode=0o644)


def _tool_bridge() -> str:
    plugin = core.find_plugin_root()
    executable = sys.executable or ("python" if os.name == "nt" else "python3")
    return f'"{executable}" "{plugin / "server/kda_cli.py"}"'


def _role_prompt(record: dict, state: dict, role: str) -> str:
    entry = core.resolve_run(state["run_id"])
    run = Path(entry["run_directory"]).resolve()
    hypothesis = state.get("hypothesis") or {}
    text = (hypothesis.get("text") or "").strip()
    common = f"""You are the {role} subagent in HG-KDA swarm {record['id']}.
Run id: {entry.get('id')}
Run directory: {run}
Operator: {entry.get('operator')}
Hypothesis {hypothesis.get('id', '')}: {text or '(none)'}
Use run="{entry.get('id')}" in every kda_* tool call; never rely on the latest run.
Read skill://kernel-design first. Use the mcp__hgkda__kda_* tools; if they are unavailable use
{_tool_bridge()} --run {entry.get('id')}.
"""
    if role == "analyst":
        return common + """
Read-only role. Do not edit workspace/candidate.py and do not run device actions
(pair, simulate, preflight, evaluate). Read workspace/context-brief.json,
workspace/knowledge.json, workspace/contract.json, workspace/diagnosis.json, and the
current candidate. Use kda_status and kda_wiki_search only as read-only tools.

Write workspace/analysis.json with this schema and then stop:
{"schema": "kda.swarm-analysis/v1", "evidence": [...], "hypothesis": "...",
 "alternatives": [...], "expected": "...", "unknowns": [...], "risks": [...]}
Do not record decisions or reviews; the author owns them.
"""
    if role == "reviewer":
        return common + """
Read-only with respect to source. Do not edit candidate.py and do not run device
actions. Read the full candidate, context, diagnosis, analysis, and latest preflight.
Verify every call path, dependency, fallback, and host bridge.

Record the review through the MCP tool:
kda_record(kind="review", reviewer="swarm-reviewer/<swarm id>", review_note="...",
           method="...", all_branches_reviewed=true, dependencies_reviewed=true,
           reviewed_host_bridges=[{"line": <int>, "call": "<canonical call>", "reason": "<why no target device computation>"}])
Every bridge_candidate issue needs an exact line/call/reason entry; kernel-internal
PyTorch calls and forbidden host computation or data movement cannot be waived.
If the candidate is not safe to evaluate, write workspace/review-blocked.json and
do not record a passing review. Stop after recording or reporting the block.
"""
    extra = f"""Swarm role: author. You own only this run's workspace/candidate.py.
Run id: {entry.get('id')}; pass run="{entry.get('id')}" to every kda_* tool call.
Hypothesis {hypothesis.get('id', '')}: {text or '(none)'}
If workspace/analysis.json exists, read it before editing. Keep one independently
verifiable mechanism per round, record the pre-change decision, review every path,
then run preflight and the formal evaluation through the normal tools.
"""
    return core.launch_prompt(entry, run, extra)


def _job_map() -> dict[str, dict]:
    return {job.get("id"): job for job in core.refresh_jobs()}


def _reconcile(record: dict) -> None:
    jobs = _job_map()
    for state in record["runs"]:
        job_id = state.get("current_job")
        if not job_id:
            continue
        job = jobs.get(job_id)
        if not job:
            state["job_status"] = "missing"
            state["status"] = "failed"
            state["error"] = "job record is missing"
            continue
        state["job_status"] = job.get("status")
        state["job_returncode"] = job.get("returncode")
        if job.get("status") in {"running", "starting"}:
            state["status"] = "running"
        elif job.get("status") == "finished":
            state["status"] = "role_finished"
        elif job.get("status") == "stopped":
            state["status"] = "stopped"
        elif job.get("status") in {"failed", "stale"}:
            state["status"] = "failed"
            state["error"] = job.get("error") or ("job " + str(job_id) + " " + str(job.get("status")))


def _complete_finished(record: dict) -> None:
    """Advance finished roles without starting the next one.

    ``status`` uses this to report completion; ``advance`` follows it with a
    launch.  Keeping the transition separate prevents a status read from
    starting model work.
    """
    roles = record["roles"]
    for state in record["runs"]:
        if state.get("current_job") and state.get("status") == "role_finished":
            index = int(state.get("role_index") or 0)
            if index < len(roles):
                state.setdefault("completed_roles", []).append(roles[index])
            state["role_index"] = index + 1
            state["current_job"] = None
            state["current_role"] = None
            state["job_status"] = None
            state["status"] = "pending"
        if state.get("status") == "pending" and int(state.get("role_index") or 0) >= len(roles):
            state["status"] = "done"


def _next_role(record: dict, state: dict) -> str | None:
    if state.get("status") in {"failed", "stopped", "done"}:
        return None
    roles = record["roles"]
    index = int(state.get("role_index") or 0)
    if index >= len(roles):
        state["status"] = "done"
        return None
    if state.get("current_job"):
        return None
    return roles[index]


def _launch_role(record: dict, state: dict, role: str) -> None:
    try:
        entry = core.resolve_run(state["run_id"])
        _seed(entry, record, state, role)
        result = core.spawn_harness(
            entry=entry,
            prompt=_role_prompt(record, state, role),
            role=role,
            swarm_id=record["id"],
            hypothesis=state.get("hypothesis"),
            model=record.get("model"),
            max_time=record.get("max_time"),
        )
    except Exception as error:  # noqa: BLE001 - one failed run must not stop the swarm
        state["status"] = "failed"
        state["error"] = f"{type(error).__name__}: {error}"
        return
    job = result["job"]
    state["current_job"] = job["id"]
    state["current_role"] = role
    state["job_status"] = job.get("status")
    state["status"] = "running"
    state["error"] = None
    state.setdefault("jobs", []).append({
        "id": job["id"],
        "role": role,
        "status": job.get("status"),
        "started_at": job.get("started_at"),
        "log": job.get("log"),
    })


def _active_count(record: dict) -> int:
    return sum(1 for state in record["runs"] if state.get("status") in {"running", "starting"})


def _fill(record: dict) -> None:
    _reconcile(record)
    _complete_finished(record)
    for state in record["runs"]:
        if _active_count(record) >= int(record.get("max_parallel") or 1):
            break
        role = _next_role(record, state)
        if role is None:
            continue
        _launch_role(record, state, role)


def _aggregate(record: dict) -> str:
    states = [state.get("status") for state in record["runs"]]
    if any(state == "failed" for state in states):
        return "attention"
    if any(state in {"running", "starting", "delegated"} for state in states):
        return "running"
    if states and all(state == "done" for state in states):
        return "completed"
    if any(state == "stopped" for state in states):
        return "stopped"
    return "pending"


def start(*, mode: str = "parallel_runs", operator: str | None = None, task: str | None = None,
          trusted: bool = False, environment=None, environment_json=None, runs=None,
          hypotheses=None, roles=None, max_parallel: int = 1,
          policy: str = "performance_first", threshold=None, label: str | None = None,
          model: str | None = None, max_time: str | None = None,
          run_directory: str | None = None) -> dict:
    blueprint = _blueprint(mode=mode, operator=operator, task=task, runs=runs,
                           hypotheses=hypotheses, roles=roles, max_parallel=max_parallel)
    if policy not in {"performance_first", "target_only"}:
        raise core.KdaError("policy must be performance_first or target_only")
    swarm_id = _new_id()
    record = {
        "schema": SCHEMA,
        "id": swarm_id,
        "created_at": utcnow(),
        "updated_at": utcnow(),
        "status": "starting",
        "mode": blueprint["mode"],
        "operator": operator,
        "objective": label or operator or task,
        "roles": blueprint["roles"],
        "max_parallel": blueprint["max_parallel"],
        "policy": policy,
        "threshold": threshold,
        "model": model,
        "max_time": max_time,
        "runs": [],
        "selection": None,
    }
    try:
        for item in blueprint["runs"]:
            hypothesis = item["hypothesis"]
            if item["run"]:
                entry = core.resolve_run(item["run"])
            else:
                entry = _create_run(
                    blueprint=blueprint, swarm_id=swarm_id, hypothesis=hypothesis,
                    task=task, trusted=trusted, environment=environment,
                    environment_json=environment_json, policy=policy,
                    threshold=threshold, label=label, run_base=run_directory,
                )
            record["runs"].append({
                "run_id": entry["id"],
                "run_directory": entry["run_directory"],
                "operator": entry.get("operator") or operator,
                "hypothesis": hypothesis,
                "role_index": 0,
                "current_job": None,
                "job_status": None,
                "completed_roles": [],
                "jobs": [],
                "status": "pending",
                "error": None,
            })
            if not record.get("operator") and entry.get("operator"):
                record["operator"] = entry["operator"]
    except Exception:
        record["status"] = "failed"
        for state in record["runs"]:
            state["status"] = "stopped"
        with _lock():
            _write(record)
        raise
    with _lock():
        if native_delegation_enabled():
            delegation = _native_delegation(record)
            record["status"] = "running" if delegation else _aggregate(record)
        else:
            delegation = None
            _fill(record)
            record["status"] = _aggregate(record)
        _write(record)
    return _result(record, delegation)


def native_delegation_enabled() -> bool:
    if (os.environ.get("KDA_DSH_NATIVE") or "1").strip().lower() in {"0", "false", "no"}:
        return False
    return core.harness_kind(core.find_plugin_root()) == "dsh"


def _native_delegation(record: dict, completed=None) -> list[dict]:
    """Return native dsh subagent tasks; never launch processes.

    The dsh Host model calls its built-in ``subagent`` tool once per entry,
    passing ``task``, ``name``, and ``cwd``. Completion notices are reported
    back through ``advance(completed=[run_id, ...])``.
    """
    completed = {str(item) for item in (completed or [])}
    roles = record["roles"]
    tasks = []
    active = sum(1 for state in record["runs"] if state.get("status") == "delegated")
    limit = int(record.get("max_parallel") or 1)
    for state in record["runs"]:
        finished = state.get("run_id") in completed or state.get("native_name") in completed
        if finished and state.get("status") == "delegated":
            index = int(state.get("role_index") or 0)
            if index < len(roles):
                state.setdefault("completed_roles", []).append(roles[index])
            state["role_index"] = index + 1
            state["current_role"] = None
            state["native_name"] = None
            state["status"] = "pending"
            active = max(0, active - 1)
        if state.get("status") in {"failed", "stopped", "done", "delegated"}:
            continue
        if active >= limit:
            continue
        index = int(state.get("role_index") or 0)
        if index >= len(roles):
            state["status"] = "done"
            continue
        role = roles[index]
        state["current_role"] = role
        state["status"] = "delegated"
        state["delegated_at"] = utcnow()
        active += 1
        entry = core.resolve_run(state["run_id"])
        task = _role_prompt(record, state, role)
        short_name = "kda-" + re.sub(r"[^A-Za-z0-9]+", "", record["id"][-6:] + state["run_id"][-10:] + role)[:30]
        state["native_name"] = short_name
        tasks.append({
            "tool": "subagent",
            "name": short_name,
            "run_id": state["run_id"],
            "run_directory": state.get("run_directory"),
            "cwd": str(Path(entry["run_directory"]).resolve() / "workspace"),
            "role": role,
            "hypothesis": state.get("hypothesis"),
            "task": task,
            "instruction": "Call the dsh subagent tool with this task, name, and cwd; do not call kda_launch.",
        })
    record["native"] = True
    return tasks


def _result(record: dict, delegation: list[dict] | None = None) -> dict:
    result = {
        "schema": SCHEMA,
        "status": record.get("status"),
        "swarm": record,
        "dashboard": core.ensure_dashboard().get("url"),
        "hint": ("Use kda_swarm(action=status) to follow roles; call advance until each run is done, "
                 "then select. Device actions remain serialized by the environment lock."
                 if not record.get("native") else
                 "This is a dsh-native swarm: call the dsh subagent tool for each delegation task, "
                 "then call kda_swarm(action=advance, completed=[run_id,...]) and finally select."),
    }
    if delegation is not None:
        result["delegation"] = delegation
    return result


def _status_run(state: dict) -> dict:
    run = state["run_id"]
    try:
        summary = core.state_summary(run)
        source_sha = summary.get("run", {}).get("source_sha256")
        stage = summary.get("status", {}).get("stage")
        best = summary.get("summary", {}).get("best")
    except Exception as error:  # noqa: BLE001 - one broken run should not hide the others
        source_sha, stage, best, error = None, None, None, f"{type(error).__name__}: {error}"
    return {
        "run_id": run,
        "run_directory": state.get("run_directory"),
        "hypothesis": state.get("hypothesis"),
        "roles": state.get("completed_roles", []) + (
            [state["current_role"]] if state.get("current_role") else []
        ),
        "role_index": state.get("role_index"),
        "current_job": state.get("current_job"),
        "native_name": state.get("native_name"),
        "job_status": state.get("job_status"),
        "status": state.get("status"),
        "error": state.get("error"),
        "source_sha256": source_sha,
        "stage": stage,
        "best": best,
    }


def status(swarm_id: str | None = None) -> dict:
    if not swarm_id:
        rows = []
        for path in sorted(swarms_root().glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            document = core.read_json(path, default=None)
            if isinstance(document, dict):
                rows.append({
                    "id": document.get("id"),
                    "mode": document.get("mode"),
                    "operator": document.get("operator"),
                    "status": document.get("status"),
                    "created_at": document.get("created_at"),
                    "runs": len(document.get("runs") or []),
                })
        return {"schema": "kda.swarm-list/v1", "swarms": rows}
    with _lock():
        record = _read(swarm_id)
        _reconcile(record)
        _complete_finished(record)
        record["status"] = _aggregate(record)
        _write(record)
    for state in record["runs"]:
        state["current_role"] = (
            record["roles"][state["role_index"]]
            if state.get("current_job") and state.get("role_index", 0) < len(record["roles"]) else None
        )
    return {
        "schema": "kda.swarm-status/v1",
        "swarm_id": record["id"],
        "mode": record["mode"],
        "operator": record.get("operator"),
        "status": record.get("status"),
        "roles": record["roles"],
        "max_parallel": record.get("max_parallel"),
        "runs": [_status_run(state) for state in record["runs"]],
        "selection": record.get("selection"),
        "summary": {
            "runs": len(record["runs"]),
            "running": sum(1 for state in record["runs"] if state.get("status") in {"running", "starting", "delegated"}),
            "done": sum(1 for state in record["runs"] if state.get("status") == "done"),
            "failed": sum(1 for state in record["runs"] if state.get("status") == "failed"),
        },
    }


def advance(swarm_id: str, completed=None) -> dict:
    with _lock():
        record = _read(swarm_id)
        if record.get("status") == "stopped":
            return _result(record)
        if record.get("native"):
            delegation = _native_delegation(record, completed)
            record["status"] = "running" if delegation else _aggregate(record)
            _write(record)
            return _result(record, delegation)
        _fill(record)
        record["status"] = _aggregate(record)
        _write(record)
    return _result(record)


def _select_run(history: dict, state: dict) -> dict | None:
    points = [point for point in history.get("points") or []
              if point.get("run_id") == state["run_id"] and point.get("score") is not None]
    if not points:
        return None
    point = max(points, key=lambda item: (
        bool(item.get("full_passed")), bool(item.get("accepted")),
        item.get("score") or float("-inf"), item.get("timestamp") or "",
    ))
    return {
        "run_id": state["run_id"],
        "hypothesis": state.get("hypothesis"),
        "score": point.get("score"),
        "accepted": point.get("accepted"),
        "full_passed": point.get("full_passed"),
        "decision": point.get("decision"),
        "source_sha256": point.get("source_sha256"),
        "reference_kind": point.get("reference_kind") or "unknown",
        "timestamp": point.get("timestamp"),
        "status": state.get("status"),
    }


def select(swarm_id: str) -> dict:
    with _lock():
        record = _read(swarm_id)
        _reconcile(record)
        _complete_finished(record)
        operators = {state.get("operator") for state in record["runs"] if state.get("operator")}
        if len(operators) > 1:
            raise core.KdaError("a swarm must contain runs for one operator before selection")
        operator = record.get("operator") or (next(iter(operators)) if operators else None)
        if not operator:
            raise core.KdaError("swarm has no operator to rank")
        history = core.operator_history(operator, limit=0)
        ranked = [item for item in (_select_run(history, state) for state in record["runs"]) if item]
        ranked.sort(key=lambda item: (
            bool(item.get("full_passed")), bool(item.get("accepted")),
            item.get("score") or float("-inf"), item.get("timestamp") or "",
        ), reverse=True)
        kinds = sorted({item.get("reference_kind") or "unknown" for item in ranked})
        series = sorted({item.get("series_key") or item.get("reference_kind") or "unknown"
                         for item in ranked})
        selected = None
        if len(series) == 1 and ranked:
            selected = ranked[0]
        elif len(series) > 1:
            selected = None
        selection = {
            "schema": "kda.swarm-selection/v1",
            "swarm_id": record["id"],
            "generated_at": utcnow(),
            "operator": operator,
            "reference_kinds": kinds,
            "series_keys": series,
            "ranked": ranked,
            "selected": selected,
            "note": ("Selection is valid only inside one backend/device/reference series; mixed devices "
                     "or references are ranked separately and never compared as one score."
                     if len(series) > 1 else
                     ("No source-bound formal point is available yet."
                      if not ranked else
                      "Ranked by full correctness, acceptance, then geo_mean within one reference_kind.")),
            "complete": all(state.get("status") == "done" for state in record["runs"]) and bool(ranked),
        }
        record["selection"] = selection
        record["status"] = _aggregate(record)
        _write(record)
        core.write_json(swarms_root() / record["id"] / "selection.json", selection, mode=0o644)
    return selection


def stop(swarm_id: str) -> dict:
    with _lock():
        record = _read(swarm_id)
        jobs = {job.get("id"): job for job in core.load_jobs()}
        for state in record["runs"]:
            if state.get("status") == "done":
                continue
            job_id = state.get("current_job")
            if job_id:
                job = jobs.get(job_id)
                if job and core._job_running(job):
                    try:
                        core.job_action(action="stop", job_id=job_id)
                    except core.KdaError as error:
                        state["error"] = str(error)
            state["current_job"] = None
            state["current_role"] = None
            state["status"] = "stopped"
        record["status"] = "stopped"
        _write(record)
    return _result(record)


def dispatch(args: dict) -> dict:
    args = args or {}
    action = str(args.get("action") or "")
    if action == "plan":
        return plan(mode=args.get("mode") or "parallel_runs", operator=args.get("operator"),
                    task=args.get("task"), runs=args.get("runs"), hypotheses=args.get("hypotheses"),
                    roles=args.get("roles"), max_parallel=args.get("max_parallel") or 1)
    if action == "start":
        return start(
            mode=args.get("mode") or "parallel_runs",
            operator=args.get("operator"),
            task=args.get("task"),
            trusted=bool(args.get("trusted")),
            environment=args.get("environment"),
            environment_json=args.get("environment_json"),
            runs=args.get("runs"),
            hypotheses=args.get("hypotheses"),
            roles=args.get("roles"),
            max_parallel=args.get("max_parallel") or 1,
            policy=args.get("policy") or "performance_first",
            threshold=args.get("threshold"),
            label=args.get("label"),
            model=args.get("model"),
            max_time=args.get("max_time"),
            run_directory=args.get("run_directory"),
        )
    if action == "status":
        return status(args.get("swarm"))
    if action == "advance":
        return advance(str(args.get("swarm") or ""), args.get("completed"))
    if action == "select":
        return select(str(args.get("swarm") or ""))
    if action == "stop":
        return stop(str(args.get("swarm") or ""))
    raise core.KdaError("swarm action must be plan, start, status, advance, select, or stop")

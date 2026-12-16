#!/usr/bin/env python3
"""HG-KDA 插件的命令行入口；与 MCP 工具共享同一套显式动作。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import kda_core as core  # noqa: E402
import kda_dashboard as dashboard  # noqa: E402
import kda_swarm as swarm  # noqa: E402


def emit(value, pretty: bool) -> int:
    print(json.dumps(value, ensure_ascii=False, indent=2 if pretty else None, allow_nan=False))
    return 0


def read_json_argument(value: str | None):
    if not value:
        return None
    path = Path(value).expanduser()
    if path.is_file():
        return json.loads(path.read_text(encoding="utf8"))
    return json.loads(value)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="HG-KDA 通用算子优化插件控制面")
    root.add_argument("--pretty", action="store_true")
    commands = root.add_subparsers(dest="command", required=True)

    commands.add_parser("doctor", help="检查安装、交付、dashboard 与设备环境")
    probe = commands.add_parser("discover", help="探测本机设备环境，不写入配置")
    probe.add_argument("--backend", choices=("ascend", "nvidia", "dcu"))

    configure = commands.add_parser("configure", help="持久化分发根与设备环境")
    configure.add_argument("--distribution")
    configure.add_argument("--environment")
    configure.add_argument("--environment-json")
    configure.add_argument("--runs-root")
    configure.add_argument("--discover", action="store_true", help="探测本机并补全 --environment-json")
    configure.add_argument("--backend", choices=("ascend", "nvidia", "dcu"))
    configure.add_argument("--show", action="store_true")

    operators = commands.add_parser("operators", help="列出算子或读取单个算子交付")
    operators.add_argument("--operator")
    operators.add_argument("--accepted-only", action="store_true")

    start = commands.add_parser("start", help="prepare 新运行（交付算子或通用任务）")
    start.add_argument("--operator")
    start.add_argument("--task", help="task.json 或任务目录")
    start.add_argument("--trusted", action="store_true", help="确认通用任务的评测命令可信")
    start.add_argument("--environment")
    start.add_argument("--environment-json")
    start.add_argument("--run-directory")
    start.add_argument("--policy", choices=["performance_first", "target_only"], default="performance_first")
    start.add_argument("--threshold", type=float)
    start.add_argument("--label")
    start.add_argument("--start-from", help="已登记运行 id/目录；从该运行的精确源码热启动")
    start.add_argument("--start-source", help="best、轮次标识或 64 位源码 SHA；默认 best")

    status = commands.add_parser("status", help="运行状态或运行列表")
    status.add_argument("--run")
    status.add_argument("--all", action="store_true")

    advance = commands.add_parser("advance", help="执行一个 hgkda 动作")
    advance.add_argument("--run")
    advance.add_argument("--action", required=True)
    advance.add_argument("--options", help="JSON 对象或文件")
    advance.add_argument("--round", default="host")
    advance.add_argument("--timeout", type=int)

    record = commands.add_parser("record", help="登记决策或源码审查")
    record.add_argument("--run")
    record.add_argument("--round", default="host")
    record.add_argument("--json", help="完整记录 JSON 文件；与下方字段合并")
    record.add_argument("--kind", choices=["decision", "review"])
    record.add_argument("--hypothesis")
    record.add_argument("--change")
    record.add_argument("--expected")
    record.add_argument("--validation")
    record.add_argument("--evidence", help="JSON 证据数组")
    record.add_argument("--reviewer")
    record.add_argument("--review-note")
    record.add_argument("--method")
    record.add_argument("--all-branches", action="store_true")
    record.add_argument("--dependencies", action="store_true")

    restore = commands.add_parser("restore", help="把精确源码恢复到候选（不导入评分）")
    restore.add_argument("--run")
    restore.add_argument("--sha", dest="source_sha256")
    restore.add_argument("--round")
    restore.add_argument("--from-run")
    restore.add_argument("--expected-sha")
    restore.add_argument("--reason", required=True)
    restore.add_argument("--dry-run", action="store_true")

    launch = commands.add_parser("launch", help="启动无头 DeepSeek harness")
    launch.add_argument("--run")
    launch.add_argument("--extra-prompt")
    launch.add_argument("--model")
    launch.add_argument("--max-time")

    swarm = commands.add_parser("swarm", help="Plan or run multiple sub-agents")
    swarm.add_argument("--action", choices=["plan", "start", "status", "advance", "select", "stop"],
                       default="status")
    swarm.add_argument("--swarm")
    swarm.add_argument("--mode", choices=["parallel_runs", "staged"], default="parallel_runs")
    swarm.add_argument("--operator")
    swarm.add_argument("--task")
    swarm.add_argument("--trusted", action="store_true")
    swarm.add_argument("--environment")
    swarm.add_argument("--environment-json")
    swarm.add_argument("--runs", help="JSON array or file: [{run, hypothesis}]")
    swarm.add_argument("--hypotheses", help="JSON array or file: strings or {id, text}")
    swarm.add_argument("--roles", help="Comma-separated analyst,author,reviewer")
    swarm.add_argument("--max-parallel", type=int, default=1)
    swarm.add_argument("--policy", choices=["performance_first", "target_only"], default="performance_first")
    swarm.add_argument("--threshold", type=float)
    swarm.add_argument("--label")
    swarm.add_argument("--model")
    swarm.add_argument("--max-time")
    swarm.add_argument("--run-directory")
    swarm.add_argument("--completed", help="JSON array of completed native run ids")

    job = commands.add_parser("job", help="查询或停止无头作业")
    job.add_argument("--run")
    job.add_argument("--job")
    job.add_argument("--action", choices=["status", "list", "stop"], default="status")

    history = commands.add_parser("history", help="算子优化历史")
    history.add_argument("--operator", required=True)
    history.add_argument("--limit", type=int, default=0)

    dash = commands.add_parser("dashboard", help="本地 dashboard")
    dash.add_argument("--action", choices=["ensure", "status", "stop", "open"], default="ensure")
    # 允许 --pretty 写在子命令之后；默认值由根解析器提供。
    for sub in commands.choices.values():
        sub.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "doctor":
            return emit(core.doctor(), args.pretty)
        if args.command == "discover":
            return emit(core.discover_environment(backend=args.backend), args.pretty)
        if args.command == "configure":
            if args.show or not (args.distribution or args.environment or args.environment_json or args.runs_root or args.discover or args.backend):
                return emit({"config": str(core.config_path()), "values": core.read_config()}, args.pretty)
            environment = (read_json_argument(args.environment_json)
                           if args.environment_json else args.environment)
            result = core.configure(distribution=args.distribution, environment=environment,
                                    runs_root=args.runs_root, discover=args.discover, backend=args.backend)
            emit(result, args.pretty)
            return 2 if result["status"] == "needs_input" else 0
        if args.command == "operators":
            distribution = core.resolve_distribution()
            if args.operator:
                return emit(core.operator_detail(distribution, args.operator), args.pretty)
            rows = core.operator_rows(distribution)
            if args.accepted_only:
                rows = [row for row in rows if row.get("accepted")]
            return emit({"distribution": str(distribution) if distribution else None, "rows": rows}, args.pretty)
        if args.command == "start":
            if args.task:
                return emit(core.prepare_task_run(
                    args.task,
                    run_directory=args.run_directory,
                    optimization_policy=args.policy,
                    threshold=args.threshold,
                    label=args.label,
                    trusted=args.trusted,
                    start_from=args.start_from,
                    start_source=args.start_source,
                ), args.pretty)
            if not args.operator:
                raise core.KdaError("start 需要 --operator 或 --task")
            environment = (read_json_argument(args.environment_json)
                           if args.environment_json else args.environment)
            return emit(core.prepare_run(
                operator=args.operator,
                environment=environment,
                run_directory=args.run_directory,
                optimization_policy=args.policy,
                threshold=args.threshold,
                label=args.label,
                start_from=args.start_from,
                start_source=args.start_source,
            ), args.pretty)
        if args.command == "status":
            if args.all:
                return emit(core.list_runs(), args.pretty)
            run = args.run or os.environ.get("KDA_RUN")
            if run:
                return emit(core.state_summary(run), args.pretty)
            rows = core.list_runs()
            latest = rows["runs"][0] if rows["runs"] else None
            if latest:
                return emit(core.state_summary(latest["id"]), args.pretty)
            rows["guidance"] = "尚无运行。先调用 kda_operators 选择算子，再调用 kda_start。"
            return emit(rows, args.pretty)
        if args.command == "advance":
            return emit(core.run_action(
                run_reference=args.run,
                action=args.action,
                options=read_json_argument(args.options) or {},
                round_id=args.round,
                timeout=args.timeout,
            ), args.pretty)
        if args.command == "record":
            document = read_json_argument(args.json) or {}
            kind = args.kind or ("decision" if document.get("hypothesis") else "review")
            if kind == "decision":
                return emit(core.record_decision(
                    run_reference=args.run,
                    hypothesis=args.hypothesis or document.get("hypothesis", ""),
                    change=args.change or document.get("change", ""),
                    expected=args.expected or document.get("expected", ""),
                    validation=args.validation or document.get("validation", ""),
                    evidence=read_json_argument(args.evidence) or document.get("evidence") or [],
                    alternatives=document.get("alternatives") or [],
                    discriminating_observation=document.get("discriminating_observation", ""),
                    unknown=document.get("unknown") or [],
                    round_id=args.round,
                ), args.pretty)
            return emit(core.record_review(
                run_reference=args.run,
                reviewer=args.reviewer or document.get("reviewer", ""),
                review_note=args.review_note or document.get("review_note", ""),
                method=args.method or document.get("method", ""),
                all_branches_reviewed=args.all_branches or bool(document.get("all_branches_reviewed")),
                dependencies_reviewed=args.dependencies or bool(document.get("dependencies_reviewed")),
                reviewed_host_bridges=document.get("reviewed_host_bridges") or [],
                source_sha256=document.get("source_sha256"),
            ), args.pretty)
        if args.command == "restore":
            return emit(core.restore(
                run_reference=args.run,
                source_sha256=args.source_sha256,
                round_id=args.round,
                source_run=args.from_run,
                expected_source_sha256=args.expected_sha,
                reason=args.reason,
                dry_run=args.dry_run,
            ), args.pretty)
        if args.command == "launch":
            return emit(core.launch_design(
                run_reference=args.run,
                extra_prompt=args.extra_prompt,
                model=args.model,
                max_time=args.max_time,
            ), args.pretty)
        if args.command == "swarm":
            return emit(swarm.dispatch({
                "action": args.action,
                "swarm": args.swarm,
                "mode": args.mode,
                "operator": args.operator,
                "task": args.task,
                "trusted": args.trusted,
                "environment": args.environment,
                "environment_json": (read_json_argument(args.environment_json)
                                     if args.environment_json else None),
                "runs": read_json_argument(args.runs) if args.runs else None,
                "hypotheses": read_json_argument(args.hypotheses) if args.hypotheses else None,
                "roles": [item.strip() for item in args.roles.split(",") if item.strip()] if args.roles else None,
                "max_parallel": args.max_parallel,
                "policy": args.policy,
                "threshold": args.threshold,
                "label": args.label,
                "model": args.model,
                "max_time": args.max_time,
                "run_directory": args.run_directory,
                "completed": read_json_argument(args.completed) if args.completed else None,
            }), args.pretty)
        if args.command == "job":
            return emit(core.job_action(action=args.action, job_id=args.job, run_reference=args.run), args.pretty)
        if args.command == "history":
            return emit(core.operator_history(args.operator, limit=args.limit), args.pretty)
        if args.command == "dashboard":
            if args.action == "status":
                return emit(dashboard.dashboard_status(), args.pretty)
            if args.action == "stop":
                return emit(dashboard.stop(), args.pretty)
            current = dashboard.ensure()
            if args.action == "open" and current.get("url"):
                import webbrowser
                webbrowser.open(current["url"])
            return emit(current, args.pretty)
        raise core.KdaError("未知命令")
    except core.KdaError as error:
        print(json.dumps({"status": "failed", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

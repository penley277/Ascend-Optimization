#!/usr/bin/env python3
"""HG-KDA operator optimization MCP server（stdio，JSON-RPC 2.0）。

只暴露显式动作：准备运行、执行 hgkda 动作、登记决策/审查、启动无头 harness、
读取运行状态与优化历史，以及打开本地 dashboard。所有写操作都落在运行目录或
插件状态目录内；候选源码由模型生成。
"""

from __future__ import annotations

import json
import os
import platform
import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import kda_core as core  # noqa: E402
import kda_dashboard as dashboard  # noqa: E402
import kda_swarm as swarm  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "hgkda-kernel-design"


def _tool(name: str, title: str, description: str, schema: dict, *, read_only: bool = False) -> dict:
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": schema,
        "annotations": {
            "title": title,
            "readOnlyHint": read_only,
            "destructiveHint": False,
            "idempotentHint": read_only,
            "openWorldHint": False,
        },
    }


RUN = {"type": "string", "description": "运行 id、运行目录或 latest；省略时使用 KDA_RUN 或最近运行"}

TOOLS = [
    _tool(
        "kda_discover", "探测设备环境",
        "探测本机可见设备、服务器身份、设备索引和可用 Python/工具路径；不会猜测 native harness、KGS、Ascend 容器或远程 SSH 合同。",
        {"type": "object", "properties": {
            "backend": {"type": "string", "enum": ["ascend", "nvidia", "dcu"]}
        }, "additionalProperties": False},
        read_only=True,
    ),
    _tool(
        "kda_doctor", "HG-KDA 环境检查",
        "检查分发根、hgkda 导入、operators 交付、dashboard、无头 harness、设备环境与设备自动探测。",
        {"type": "object", "properties": {}, "additionalProperties": False},
        read_only=True,
    ),
    _tool(
        "kda_configure", "保存 HG-KDA 配置",
        "持久化分发根与设备环境；discover=true 时先探测本机设备和 runtime 字段，缺失外部 harness、KGS、容器或 SSH 合同时返回需补充字段。",
        {
            "type": "object",
            "properties": {
                "distribution": {"type": "string", "description": "含 hgkda/ 与 operators/ 的分发根"},
                "environment": {"type": "string", "description": "现有设备环境 JSON 路径"},
                "environment_json": {"type": "object", "description": "显式设备环境对象"},
                "runs_root": {"type": "string", "description": "新运行的默认根目录（仓库外）"},
                "discover": {"type": "boolean", "description": "自动探测本机设备与 runtime 字段"},
                "backend": {"type": "string", "enum": ["ascend", "nvidia", "dcu"], "description": "限制探测后端；省略时按可见设备选择"},
            },
            "additionalProperties": False,
        },
    ),
    _tool(
        "kda_operators", "算子交付与成绩",
        "列出 operators/index.json 中的算子；传入 operator 时返回交付清单、选中源码 SHA、合同和既有运行。",
        {
            "type": "object",
            "properties": {
                "operator": {"type": "string", "description": "算子名；省略时返回索引"},
                "accepted_only": {"type": "boolean", "description": "只列出达标算子"},
            },
            "additionalProperties": False,
        },
        read_only=True,
    ),
    _tool(
        "kda_wiki_search", "搜索知识索引",
        "在分发根的 knowledge/index.json 中检索机制、规范、后端与算子页；先按元数据过滤，再对有限正文做 token 检索，支持 kind、operator、operator_type、backend、status 与分页。",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "空格分隔的关键词；要求全部命中，支持少量别名（ub/mte/ptr）"},
                "kind": {"type": "string", "enum": ["mechanism", "normative", "backend", "operator"]},
                "operator": {"type": "string"},
                "operator_type": {"type": "string"},
                "backend": {"type": "string"},
                "status": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
        read_only=True,
    ),
    _tool(
        "kda_start", "启动算子优化运行",
        "从 operators 交付或通用 task.json 建立新运行并登记。交付算子需要设备环境；通用任务由 task.json 定义评测器。",
        {
            "type": "object",
            "properties": {
                "operator": {"type": "string", "description": "operators 中的算子名；与 task 二选一"},
                "task": {"type": "string", "description": "通用任务的 task.json 或任务目录；与 operator 二选一"},
                "trusted": {"type": "boolean", "description": "确认任务目录与评测命令可信；任务模式必须为 true"},
                "environment": {"type": "string", "description": "设备环境 JSON 路径；省略时读取 HGKDA_ENVIRONMENT、持久配置、分发根或插件状态目录"},
                "environment_json": {"type": "object", "description": "直接传入环境对象（backend=ascend|nvidia|dcu；原生评测可附 transport 远程传输）；写入插件状态目录，不写入仓库"},
                "run_directory": {"type": "string", "description": "新运行目录；省略时使用插件状态目录下的 runs/"},
                "optimization_policy": {"type": "string", "enum": ["performance_first", "target_only"], "default": "performance_first"},
                "threshold": {"type": "number", "description": "验收阈值；只用于保留判断，不是默认停止条件"},
                "label": {"type": "string", "description": "可读标签"},
                "start_from": {"type": "string", "description": "可选：已登记运行 id/目录；从该运行的精确源码热启动"},
                "start_source": {"type": "string", "description": "start_from 的源码选择：best（默认）、轮次标识或 64 位源码 SHA"},
            },
            "additionalProperties": False,
        },
    ),
    _tool(
        "kda_status", "运行状态与流程",
        "返回当前或最近运行的阶段、轮次、正式评测、决策、事件与作业；all=true 只列出登记运行。尚无运行时返回空列表和首次使用提示。",
        {
            "type": "object",
            "properties": {
                "run": RUN,
                "all": {"type": "boolean", "description": "只返回登记运行列表，不构建详细状态"},
            },
            "additionalProperties": False,
        },
        read_only=True,
    ),
    _tool(
        "kda_advance", "执行一个 hgkda 动作",
        "执行上下文、成对采集、模拟器采集、预检、正式评测或其他公开 runtime 动作；每次调用只做一个明确动作。",
        {
            "type": "object",
            "properties": {
                "run": RUN,
                "action": {
                    "type": "string",
                    "enum": sorted(core.CORE_ACTIONS),
                },
                "options": {"type": "object", "description": "透传为 --key value 的公开参数；config/source/review 由插件绑定"},
                "round": {"type": "string", "description": "trace 轮次标识，默认 host"},
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    ),
    _tool(
        "kda_record", "登记修改前决策或源码审查",
        "kind=decision 写入 diagnosis.json 并调用 hgkda trace decision；kind=review 先运行静态筛查，再保存逐路径审查绑定到当前源码 SHA。",
        {
            "type": "object",
            "properties": {
                "run": RUN,
                "kind": {"type": "string", "enum": ["decision", "review"]},
                "round": {"type": "string", "description": "trace 轮次标识，默认 host"},
                "hypothesis": {"type": "string", "description": "decision：当前机制解释"},
                "change": {"type": "string", "description": "decision：准备修改的机制"},
                "expected": {"type": "string", "description": "decision：预期可观察变化"},
                "validation": {"type": "string", "description": "decision：重新采集与验收方式"},
                "evidence": {
                    "type": "array",
                    "description": "decision：实际引用的证据；路径相对运行目录或绝对路径",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "category": {"type": "string", "enum": sorted(core.DECISION_CATEGORIES)},
                            "role": {"type": "string", "enum": sorted(core.DECISION_ROLES)},
                            "finding": {"type": "string"},
                            "source_sha256": {"type": "string"},
                            "sha256": {"type": "string"},
                        },
                        "required": ["path", "category", "role"],
                        "additionalProperties": False,
                    },
                },
                "alternatives": {"type": "array", "items": {"type": "string"}},
                "discriminating_observation": {"type": "string"},
                "unknown": {"type": "array", "items": {"type": "string"}},
                "source_sha256": {"type": "string", "description": "review：必须等于当前候选 SHA；省略时自动绑定"},
                "reviewer": {"type": "string", "description": "review：实际审查人与范围"},
                "review_note": {"type": "string", "description": "review：逐路径审查结论"},
                "method": {"type": "string", "description": "review：候选方法说明"},
                "all_branches_reviewed": {"type": "boolean"},
                "dependencies_reviewed": {"type": "boolean"},
                "reviewed_host_bridges": {
                    "type": "array",
                    "description": "review: exact bridge admissions; each {line, call, reason} must match one bridge_candidate static issue",
                    "items": {
                        "type": "object",
                        "properties": {
                            "line": {"type": "integer"},
                            "call": {"type": "string"},
                            "reason": {"type": "string"},
                            "justification": {"type": "string"},
                            "finding": {"type": "string"},
                        },
                    },
                },
            },
            "required": ["kind"],
            "additionalProperties": False,
        },
    ),
    _tool(
        "kda_restore", "恢复精确源码到候选",
        "把本运行或显式来源运行中的精确源码字节恢复到 workspace/candidate.py。只导入源码，不导入评分、决策、审查或运行状态；恢复后仍须按新 SHA 完成审查、预检和正式评测。",
        {
            "type": "object",
            "properties": {
                "run": RUN,
                "source_sha256": {"type": "string", "description": "要恢复的 64 位源码 SHA；与 round 二选一"},
                "round": {"type": "string", "description": "轮次标识、索引或 best；与 source_sha256 二选一"},
                "from_run": {"type": "string", "description": "来源运行 id/目录；省略时从当前运行恢复"},
                "expected_source_sha256": {"type": "string", "description": "当前候选预期 SHA；不一致时拒绝覆盖"},
                "reason": {"type": "string", "description": "恢复依据；写入 trace 事件"},
                "dry_run": {"type": "boolean", "description": "只校验并返回预览，不写入"},
            },
            "required": ["reason"],
            "additionalProperties": False,
        },
        read_only=False,
    ),
    _tool(
        "kda_launch", "启动无头 DeepSeek harness",
        "在运行工作区启动一个无头算子优化子代理（omp -p 或 dsh headless）；共享运行目录、dashboard 与插件工具。作业在后台运行。",
        {
            "type": "object",
            "properties": {
                "run": RUN,
                "extra_prompt": {"type": "string", "description": "本轮附加要求"},
                "model": {"type": "string", "description": "传给 omp 的模型 id 或角色"},
                "max_time": {"type": "string", "description": "例如 30m、2h；无头会话墙钟上限"},
            },
            "additionalProperties": False,
        },
    ),
    _tool(
        "kda_swarm", "Multi-agent orchestration",
        "Start constrained subagents in parallel runs or in one staged run. Each run owns its candidate and evidence; analyst/author/reviewer stay serial inside a run, and device actions stay serialized by the environment lock. action=plan/start/status/advance/select/stop.",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["plan", "start", "status", "advance", "select", "stop"],
                           "default": "status"},
                "swarm": {"type": "string", "description": "swarm id; required by status/advance/select/stop"},
                "mode": {"type": "string", "enum": ["parallel_runs", "staged"], "default": "parallel_runs"},
                "operator": {"type": "string", "description": "Delivered operator; mutually exclusive with task"},
                "task": {"type": "string", "description": "Task-mode task.json or directory; mutually exclusive with operator"},
                "trusted": {"type": "boolean", "description": "Confirm the task directory and evaluator are trusted"},
                "environment": {"type": "string", "description": "Device environment JSON path"},
                "environment_json": {"type": "object", "description": "Inline device environment object"},
                "runs": {
                    "type": "array",
                    "description": "Prepared runs: {run, hypothesis?}",
                    "items": {
                        "type": "object",
                        "properties": {"run": {"type": "string"}, "hypothesis": {"type": "string"}},
                        "required": ["run"],
                        "additionalProperties": False,
                    },
                },
                "hypotheses": {
                    "type": "array",
                    "description": "Hypothesis per independent run; string or {id, text}",
                    "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
                },
                "roles": {
                    "type": "array",
                    "description": "Staged role order; parallel_runs allows only author",
                    "items": {"type": "string", "enum": ["analyst", "author", "reviewer"]},
                },
                "max_parallel": {"type": "integer", "minimum": 1, "maximum": 16, "default": 1},
                "policy": {"type": "string", "enum": ["performance_first", "target_only"],
                           "default": "performance_first"},
                "threshold": {"type": "number"},
                "label": {"type": "string"},
                "model": {"type": "string"},
                "max_time": {"type": "string"},
                "run_directory": {"type": "string", "description": "Parent directory for new runs; each hypothesis gets its own subdirectory"},
                "completed": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "advance: run ids whose dsh-native subagents have completed",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        read_only=False,
    ),
    _tool(
        "kda_job", "无头作业",
        "查询、列出或停止由 kda_launch 启动的作业，并返回日志尾部。",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "list", "stop"], "default": "status"},
                "job": {"type": "string", "description": "作业 id；省略时取运行的最新作业"},
                "run": RUN,
            },
            "additionalProperties": False,
        },
        read_only=False,
    ),
    _tool(
        "kda_history", "算子优化历史",
        "汇总已登记运行的正式评测点、失败尝试与交付起点；按 backend/device/reference_kind 分为独立 series，不同 GPU 不混画。",
        {
            "type": "object",
            "properties": {
                "operator": {"type": "string"},
                "limit": {"type": "integer", "minimum": 0, "description": "0 表示全部"},
            },
            "required": ["operator"],
            "additionalProperties": False,
        },
        read_only=True,
    ),
    _tool(
        "kda_dashboard", "前端 dashboard",
        "启动、查询、停止或打开本地只读 dashboard；显示流程阶段、轮次、决策、diff 与优化历史。",
        {
            "type": "object",
            "properties": {"action": {"type": "string", "enum": ["ensure", "status", "stop", "open"], "default": "ensure"}},
            "additionalProperties": False,
        },
        read_only=False,
    ),
]


# ---------------------------------------------------------------- 结果摘要


def _text(value: Any, limit: int = 6000) -> str:
    if isinstance(value, str):
        return value[:limit]
    return json.dumps(value, ensure_ascii=False, indent=2)[:limit]


def summarize(name: str, result: dict) -> str:
    if name == "kda_doctor":
        checks = result.get("checks", {})
        lines = [f"状态：{result.get('status')} · 插件 {result.get('version')}"]
        for key in ("distribution", "hgkda_import", "operators", "state_home", "tasks", "config", "device", "dashboard", "harness", "environment"):
            item = checks.get(key) or {}
            if key == "hgkda_import":
                lines.append(f"- hgkda: {'ok' if item.get('ok') else 'fail'} {item.get('version') or ''} {item.get('module') or ''}")
            elif key == "operators":
                lines.append(f"- operators: {item.get('rows', 0)} 项，{item.get('accepted', 0)} 达标 · {item.get('path')}")
            elif key == "dashboard":
                lines.append(f"- dashboard: {item.get('url') if item.get('running') else '未运行'}")
            elif key == "harness":
                label = item.get("kind") or "omp"
                if item.get("profile"):
                    label += ":" + str(item["profile"])
                lines.append(f"- harness: {label} · {item.get('path') or '未找到'}"
                             + (f" · {item.get('error')}" if item.get("error") else ""))
            elif key == "environment":
                lines.append(f"- 环境文件: {'已找到' if item.get('present') else '未找到'}")
                discovery = checks.get("discovery") or {}
                if discovery.get("missing"):
                    lines.append("  自动探测待补充：" + "、".join(discovery["missing"]))
            elif key == "state_home":
                lines.append(f"- 状态目录: {item.get('path')}")
            elif key == "config":
                lines.append(f"- 持久配置: {'已保存' if item.get('present') else '未保存'} · {item.get('path')}")
            elif key == "tasks":
                lines.append(f"- 通用任务: {item.get('count', 0)} 个已登记任务运行")
            elif key == "device":
                if item.get("scope") == "remote":
                    ssh = item.get("ssh") or {}
                    box = item.get("container") or {}
                    lines.append(f"- 远程设备: {'ok' if item.get('ok') else '未通过'} · {item.get('backend')}"
                                 f" · ssh={'ok' if ssh.get('ok') else 'fail'} · container={'ok' if box.get('ok') else 'fail'}"
                                 f" · {ssh.get('host') or ''} · {box.get('name') or ''}")
                    if item.get("hint"):
                        lines.append(f"  {item['hint']}")
                elif item.get("ok") is None:
                    lines.append(f"- 设备检查: {item.get('detail')}")
                else:
                    lines.append(f"- 设备检查: {'ok' if item.get('ok') else '未通过'} · {item.get('backend')} · {item.get('hint') or ''}")
            else:
                lines.append(f"- {key}: {'ok' if item.get('ok') else 'fail'} {item.get('path') or ''}")
        return "\n".join(lines)
    if name == "kda_configure":
        if result.get("status") == "needs_input":
            discovery = result["discovery"]
            return "环境未保存；请补充：" + "、".join(discovery["missing"] + discovery["errors"])
        lines = [f"配置已保存：{result.get('config')}"]
        if result.get("distribution"):
            lines.append(f"- 分发根：{result['distribution']}")
        if result.get("environment"):
            lines.append(f"- 设备环境：{result['environment']}")
        if result.get("runs_root"):
            lines.append(f"- 运行根：{result['runs_root']}")
        return "\n".join(lines)
    if name == "kda_operators":
        if "operator" in result:
            item = result
            lines = [f"算子：{item['operator']}"]
            index = item.get("index") or {}
            lines.append(f"- 状态：{index.get('status')} · CANN 分数 {index.get('cann_score')}")
            source = item.get("source") or {}
            lines.append(f"- 源码：{source.get('path')} · {core.short_sha(source.get('sha256'))} · 清单一致={source.get('matches_manifest')}")
            manifest = item.get("manifest") or {}
            lines.append(f"- 合同：正式 {manifest.get('formal_cases')} 项；补测 {', '.join(manifest.get('checks') or [])}")
            lines.append(f"- 已登记运行：{len(item.get('runs') or [])}")
            return "\n".join(lines)
        rows = result.get("rows") or []
        lines = [f"operators：{len(rows)} 项（{result.get('distribution')}）"]
        for row in rows[:40]:
            lines.append(f"- {row['operator']}: {row.get('status')} · 分数 {row.get('cann_score')}")
        if len(rows) > 40:
            lines.append(f"… 其余 {len(rows) - 40} 项见 structuredContent")
        return "\n".join(lines)
    if name == "kda_wiki_search":
        lines = [f"知识条目：{result.get('total', 0)} 项（显示 {len(result.get('items') or [])}）"]
        for item in (result.get("items") or [])[:20]:
            lines.append(f"- {item.get('id')} · {item.get('kind')} · {item.get('status')} · {item.get('path')}")
        return "\n".join(lines)
    if name == "kda_start":
        run = result.get("run") or {}
        lines = [f"运行已准备：{run.get('operator')} · {run.get('id')}",
                 f"- 模式：{run.get('mode') or 'delivery'}",
                 f"- 目录：{run.get('run_directory')}",
                 f"- 起点源码 SHA：{result.get('source_sha256')}",
                 f"- dashboard：{result.get('dashboard', {}).get('url')}"]
        start = result.get("start_source") or run.get("start_source")
        if start:
            lines.append(f"- 热启动：{start.get('from_run')} · {core.short_sha(start.get('from_source_sha256'))} · 未导入评分")
        return "\n".join(lines)
    if name == "kda_status":
        if "runs" in result:
            rows = result.get("runs") or []
            lines = [f"{len(rows)} 个已登记运行"] + [
                f"- {row.get('id')} · {row.get('operator')} · {(row.get('status') or {}).get('label') or '—'} · {row.get('policy')}" for row in rows[:30]
            ]
            if result.get("guidance"):
                lines.append(result["guidance"])
            return "\n".join(lines)
        run = result.get("run") or {}
        summary = result.get("summary") or {}
        best = summary.get("best") or {}
        lines = [
            f"{run.get('operator')} · {run.get('id')}",
            f"- 状态：{(result.get('status') or {}).get('label')}；阶段：{(result.get('status') or {}).get('stage')}",
            f"- 轮次：{summary.get('rounds')}；正式评测：{summary.get('formals')}",
            f"- 当前源码：{core.short_sha(run.get('source_sha256'))}；预算：{run.get('policy')}",
        ]
        if summary.get("unverified_formals"):
            lines.append(f"- 证据警告：{summary['unverified_formals']} 个正式点的源码绑定校验失败，已排除出最佳/历史包络")
        if run.get("start_source"):
            start = run["start_source"]
            lines.append(f"- 热启动：{start.get('from_run')} · {core.short_sha(start.get('from_source_sha256'))} · 未导入评分")
        if best:
            lines.append(f"- 最佳合格：{best.get('score')} · {best.get('directory')} · {core.short_sha(best.get('source_sha256'))}")
        for stage in result.get("pipeline") or []:
            lines.append(f"- [{stage['status']}] {stage['label']}：{stage['detail']}")
        dash = (result.get("dashboard") or {}).get("url")
        if dash:
            lines.append(f"- dashboard：{dash}")
        return "\n".join(lines)
    if name == "kda_advance":
        if result.get("status") in {"already_evaluated", "blocked"} and result.get("reason"):
            return (f"{result.get('action')}：{result.get('status')} · {result.get('reason')}\n"
                    f"{result.get('next_action') or ''}")
        parsed = result.get("parsed")
        return (f"{result.get('label')}：{result.get('status')} · rc={result.get('returncode')} · {result.get('seconds')}s\n"
                f"controller：{result.get('controller_state')}\n" + _text(parsed, 2400))
    if name == "kda_record":
        if result.get("status") == "recorded":
            return f"修改前决策已登记：{result.get('decision', {}).get('decision_id')} · 源码 {core.short_sha(result.get('source_sha256'))}"
        return f"审查已登记：{result.get('path')} · 源码 {core.short_sha(result.get('source_sha256'))}"
    if name == "kda_restore":
        if result.get("status") == "preview":
            return (f"将恢复源码 {core.short_sha(result.get('source_sha256'))}"
                    f"（当前 {core.short_sha(result.get('previous_sha256'))}）"
                    f" · 来源 {result.get('origin_run') or '当前运行'}")
        if result.get("status") == "unchanged":
            return f"候选已是该源码：{core.short_sha(result.get('source_sha256'))}"
        return (f"源码已恢复：{core.short_sha(result.get('source_sha256'))}"
                f"（原 {core.short_sha(result.get('previous_sha256'))}）\n"
                f"- 来源：{result.get('origin_run') or '当前运行'}"
                f" · 跨运行={result.get('cross_run')} · 审查记录={result.get('review_present')}\n"
                f"- 未导入评分；按当前 SHA 继续审查/预检/正式评测。")
    if name == "kda_launch":
        job = result.get("job") or {}
        return (f"无头 harness 已启动：{job.get('id')} · pid {job.get('pid')}\n"
                f"- 日志：{result.get('log')}\n- dashboard：{result.get('dashboard')}")
    if name == "kda_swarm":
        if result.get("delegation") is not None:
            tasks = result.get("delegation") or []
            lines = [f"dsh-native delegation: {len(tasks)} subagent task(s)"]
            for task in tasks[:20]:
                lines.append(f"- subagent {task.get('name')} · {task.get('role')} · {task.get('run_id')} · cwd={task.get('cwd')}")
            lines.append("Call the dsh subagent tool once per task, then kda_swarm(action=advance, completed=[run_id,...]).")
            return "\n".join(lines)
        if result.get("schema") == "kda.swarm-plan/v1":
            return (f"swarm plan: mode={result.get('mode')} · roles={result.get('roles')} · "
                    f"runs={len(result.get('runs') or [])} · max_parallel={result.get('max_parallel')}")
        if result.get("schema") == "kda.swarm-list/v1":
            rows = result.get("swarms") or []
            return "\n".join([f"swarms: {len(rows)}"] + [
                f"- {row.get('id')} · {row.get('mode')} · {row.get('operator')} · {row.get('status')} · runs={row.get('runs')}"
                for row in rows[:20]
            ])
        if result.get("schema") == "kda.swarm-selection/v1":
            selected = result.get("selected") or {}
            lines = [f"swarm selection: {result.get('swarm_id')} · complete={result.get('complete')}"]
            if selected:
                lines.append(f"- selected: {selected.get('run_id')} · {selected.get('score')} · "
                             f"{selected.get('decision')} · {core.short_sha(selected.get('source_sha256'))}")
            for row in (result.get("ranked") or [])[:10]:
                lines.append(f"- {row.get('run_id')} · {row.get('score')} · accepted={row.get('accepted')} · "
                             f"full={row.get('full_passed')} · {row.get('reference_kind')}")
            return "\n".join(lines)
        record = result.get("swarm") or result
        rows = result.get("runs") if result.get("schema") == "kda.swarm-status/v1" else record.get("runs") or []
        lines = [f"swarm {record.get('id')}: {result.get('status') or record.get('status')} · "
                 f"mode={record.get('mode')} · roles={record.get('roles')} · runs={len(rows)}"]
        for state in rows[:20]:
            if "run_id" in state:
                lines.append(f"- {state.get('run_id')} · {state.get('status')} · job={state.get('current_job')} · "
                             f"role_index={state.get('role_index')} · {state.get('stage')} · "
                             f"best={(state.get('best') or {}).get('score')}")
            else:
                lines.append(f"- {state.get('run_id')} · role={state.get('current_role') or state.get('role')}")
        return "\n".join(lines)
    if name == "kda_job":
        if "jobs" in result:
            jobs = result.get("jobs") or []
            return "\n".join([f"{len(jobs)} 个作业"] + [
                f"- {job.get('id')} · {job.get('status')} · rc={job.get('returncode')} · {job.get('run_id')}"
                for job in jobs[-20:]
            ])
        job = result.get("job") or {}
        return (f"作业 {job.get('id')}：{job.get('status')} · rc={job.get('returncode')} · pid {job.get('pid')}\n"
                + (result.get("log_tail") or "")[-2500:])
    if name == "kda_history":
        best = result.get("best") or {}
        series = result.get("series") or []
        devices = result.get("devices") or []
        return (f"{result.get('operator')} 优化历史：{result.get('total_points', 0)} 个正式点，"
                f"{len(result.get('attempts') or [])} 个未计分尝试\n"
                f"- 设备 series：{len(series)} 个" + (f"（{', '.join(devices)}）" if devices else "") + "\n"
                f"- 交付起点：{(result.get('baseline') or {}).get('score')} · {core.short_sha((result.get('baseline') or {}).get('source_sha256'))}\n"
                f"- 最近 series 最佳：{best.get('score')} · {best.get('device_label') or '—'} · {best.get('round')} · {core.short_sha(best.get('source_sha256'))}")
    if name == "kda_dashboard":
        if result.get("url"):
            return f"dashboard：{result.get('url')}"
        return _text(result, 1000)
    return _text(result)


# ---------------------------------------------------------------- 工具派发


def default_run(args: dict) -> str | None:
    return args.get("run") or os.environ.get("KDA_RUN") or None


def call_tool(name: str, args: dict) -> dict:
    args = args or {}
    if name == "kda_discover":
        return core.discover_environment(backend=args.get("backend"))
    if name == "kda_doctor":
        return core.doctor()
    if name == "kda_configure":
        environment = (args.get("environment_json")
                       if args.get("environment_json") is not None else args.get("environment"))
        return core.configure(distribution=args.get("distribution"), environment=environment,
                              runs_root=args.get("runs_root"), discover=bool(args.get("discover")),
                              backend=args.get("backend"))
    if name == "kda_operators":
        distribution = core.resolve_distribution()
        operator = args.get("operator")
        if operator:
            return core.operator_detail(distribution, operator)
        rows = core.operator_rows(distribution)
        if args.get("accepted_only"):
            rows = [row for row in rows if row.get("accepted")]
        return {"distribution": str(distribution) if distribution else None, "rows": rows}
    if name == "kda_wiki_search":
        return core.wiki_search(
            query=args.get("query"), kind=args.get("kind"), operator=args.get("operator"),
            operator_type=args.get("operator_type"), backend=args.get("backend"),
            status=args.get("status"), limit=int(args.get("limit") or 20),
            offset=int(args.get("offset") or 0),
        )
    if name == "kda_start":
        if args.get("task"):
            return core.prepare_task_run(
                args["task"],
                run_directory=args.get("run_directory"),
                optimization_policy=args.get("optimization_policy", "performance_first"),
                threshold=args.get("threshold"),
                label=args.get("label"),
                trusted=bool(args.get("trusted")),
                start_from=args.get("start_from"),
                start_source=args.get("start_source"),
            )
        if not args.get("operator"):
            raise core.KdaError("kda_start 需要 operator 或 task")
        environment = args.get("environment_json") if args.get("environment_json") else args.get("environment")
        return core.prepare_run(
            operator=args["operator"],
            environment=environment,
            run_directory=args.get("run_directory"),
            optimization_policy=args.get("optimization_policy", "performance_first"),
            threshold=args.get("threshold"),
            label=args.get("label"),
            start_from=args.get("start_from"),
            start_source=args.get("start_source"),
        )
    if name == "kda_status":
        if args.get("all"):
            return core.list_runs()
        run = default_run(args)
        if run:
            return core.state_summary(run)
        rows = core.list_runs()
        latest = rows["runs"][0] if rows["runs"] else None
        if not latest:
            rows["guidance"] = "尚无运行。先调用 kda_operators 选择算子，再调用 kda_start。"
            return rows
        return core.state_summary(latest["id"])
    if name == "kda_advance":
        return core.run_action(
            run_reference=default_run(args),
            action=args["action"],
            options=args.get("options") or {},
            round_id=args.get("round") or "host",
            timeout=args.get("timeout_seconds"),
        )
    if name == "kda_record":
        kind = args.get("kind")
        if kind == "decision":
            return core.record_decision(
                run_reference=default_run(args),
                hypothesis=args.get("hypothesis", ""),
                change=args.get("change", ""),
                expected=args.get("expected", ""),
                validation=args.get("validation", ""),
                evidence=args.get("evidence") or [],
                alternatives=args.get("alternatives") or [],
                discriminating_observation=args.get("discriminating_observation", ""),
                unknown=args.get("unknown") or [],
                round_id=args.get("round") or "host",
            )
        if kind == "review":
            return core.record_review(
                run_reference=default_run(args),
                reviewer=args.get("reviewer", ""),
                review_note=args.get("review_note", ""),
                method=args.get("method", ""),
                all_branches_reviewed=bool(args.get("all_branches_reviewed")),
                dependencies_reviewed=bool(args.get("dependencies_reviewed")),
                reviewed_host_bridges=args.get("reviewed_host_bridges") or [],
                source_sha256=args.get("source_sha256"),
            )
        raise core.KdaError("kind 必须是 decision 或 review")
    if name == "kda_restore":
        return core.restore(
            run_reference=default_run(args),
            source_sha256=args.get("source_sha256"),
            round_id=args.get("round") or args.get("round_id"),
            source_run=args.get("from_run"),
            expected_source_sha256=args.get("expected_source_sha256"),
            reason=args.get("reason", ""),
            dry_run=bool(args.get("dry_run")),
        )
    if name == "kda_launch":
        return core.launch_design(
            run_reference=default_run(args),
            extra_prompt=args.get("extra_prompt"),
            model=args.get("model"),
            max_time=args.get("max_time"),
        )
    if name == "kda_swarm":
        return swarm.dispatch(args)
    if name == "kda_job":
        return core.job_action(
            action=args.get("action", "status"),
            job_id=args.get("job"),
            run_reference=default_run(args),
        )
    if name == "kda_history":
        return core.operator_history(args["operator"], limit=int(args.get("limit") or 0))
    if name == "kda_dashboard":
        action = args.get("action", "ensure")
        if action == "status":
            return dashboard.dashboard_status()
        if action == "stop":
            return dashboard.stop()
        if action == "open":
            current = dashboard.ensure()
            if current.get("url"):
                import webbrowser
                webbrowser.open(current["url"])
            return current
        return dashboard.ensure()
    raise core.KdaError("未知工具：" + name)


# ---------------------------------------------------------------- 资源


def resources() -> list[dict]:
    return [
        {"uri": "kda://operators", "name": "HG-KDA 算子索引", "mimeType": "application/json"},
        {"uri": "kda://runs", "name": "已登记运行", "mimeType": "application/json"},
        {"uri": "kda://wiki/index", "name": "知识索引", "mimeType": "application/json"},
        {"uri": "kda://skill/task-mode", "name": "Task mode reference", "mimeType": "text/markdown"},
        {"uri": "kda://skill/backends", "name": "Backend reference", "mimeType": "text/markdown"},
    ]


def read_resource(uri: str) -> dict:
    if uri == "kda://operators":
        distribution = core.resolve_distribution()
        return {"uri": uri, "mimeType": "application/json",
                "text": json.dumps({"distribution": str(distribution) if distribution else None,
                                    "rows": core.operator_rows(distribution)}, ensure_ascii=False, indent=2)}
    if uri == "kda://runs":
        return {"uri": uri, "mimeType": "application/json",
                "text": json.dumps(core.list_runs(), ensure_ascii=False, indent=2)}
    if uri.startswith("kda://run/"):
        parts = uri.removeprefix("kda://run/").split("/")
        run_id = parts[0]
        suffix = parts[1] if len(parts) > 1 else "state"
        if suffix == "state":
            return {"uri": uri, "mimeType": "application/json",
                    "text": json.dumps(core.state_summary(run_id), ensure_ascii=False, indent=2)}
    if uri == "kda://wiki/index":
        root, index = core.wiki_index()
        return {"uri": uri, "mimeType": "application/json",
                "text": json.dumps({"index": str(root / "index.json"),
                                    "source_checkpoint": index.get("source_checkpoint"),
                                    "entries": index.get("entries") or []},
                                   ensure_ascii=False, indent=2)}
    if uri.startswith("kda://wiki/"):
        return core.wiki_read(uri.removeprefix("kda://wiki/"))
    if uri.startswith("kda://skill/"):
        name = uri.removeprefix("kda://skill/")
        if name not in {"task-mode", "backends"}:
            raise core.KdaError("未知 skill 资源：" + name)
        path = core.find_plugin_root() / "skills/kernel-design/references" / (name + ".md")
        if not path.is_file():
            raise core.KdaError("skill reference 不存在：" + str(path))
        return {"uri": uri, "mimeType": "text/markdown", "text": path.read_text(encoding="utf8")}
    raise core.KdaError("未知资源：" + uri)


# ---------------------------------------------------------------- JSON-RPC


def response(request_id, result, *, error=False):
    if error:
        return {"jsonrpc": "2.0", "id": request_id, "error": result}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def handle(request: dict) -> dict | None:
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}
    if method == "initialize":
        return response(request_id, {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
            },
            "serverInfo": {"name": SERVER_NAME, "version": core.PLUGIN_VERSION},
            "instructions": (
                "HG-KDA 通用算子优化控制面。首次使用按 kda_doctor → kda_operators → kda_start 建立运行；"
                "候选源码由模型生成；工具只执行显式 hgkda 动作、保存决策/审查并读取证据。"
                "性能结论只来自绑定当前源码的正式 KGS 评测。"
            ),
        })
    if method in {"notifications/initialized", "notifications/cancelled"}:
        return None
    if method == "ping":
        return response(request_id, {})
    if method == "tools/list":
        return response(request_id, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            value = call_tool(name, arguments)
            return response(request_id, {
                "content": [{"type": "text", "text": summarize(name, value)}],
                "structuredContent": value,
                "isError": False,
            })
        except Exception as error:  # noqa: BLE001
            core.log_line(f"tool {name} failed: {traceback.format_exc()}")
            message = str(error) if isinstance(error, core.KdaError) else f"{type(error).__name__}: {error}"
            return response(request_id, {
                "content": [{"type": "text", "text": "Error: " + message}],
                "isError": True,
            })
    if method == "resources/list":
        return response(request_id, {"resources": resources()})
    if method == "resources/read":
        try:
            return response(request_id, {"contents": [read_resource(params.get("uri", ""))]})
        except Exception as error:  # noqa: BLE001
            return response(request_id, {"code": -32000, "message": str(error)}, error=True)
    if method == "prompts/list":
        return response(request_id, {"prompts": []})
    return response(request_id, {"code": -32601, "message": "Method not found: " + str(method)}, error=True)


def read_message(stream) -> dict | None:
    headers: dict[str, str] = {}
    while True:
        line = stream.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        if b":" in line and not line.lstrip().startswith(b"{"):
            key, _, value = line.decode("ascii", "replace").partition(":")
            headers[key.strip().lower()] = value.strip()
            continue
        try:
            return json.loads(line.decode("utf8"))
        except ValueError:
            core.log_line("invalid JSON on stdin")
            return None
    length = int(headers.get("content-length", "0"))
    if not length:
        return None
    raw = stream.read(length)
    try:
        return json.loads(raw.decode("utf8"))
    except ValueError:
        core.log_line("invalid framed JSON")
        return None


def write_message(message: dict) -> None:
    data = (json.dumps(message, ensure_ascii=False, allow_nan=False) + "\n").encode("utf8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def probe() -> int:
    """Startup self-check used by the dsh Host before registering the server."""
    payload = {
        "ok": True,
        "server": SERVER_NAME,
        "version": core.PLUGIN_VERSION,
        "python": platform.python_version(),
        "executable": sys.executable,
    }
    try:
        core.state_home()
    except Exception as error:  # noqa: BLE001
        payload["ok"] = False
        payload["error"] = f"state directory unavailable: {type(error).__name__}: {error}"
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0 if payload["ok"] else 1


def main() -> int:
    if "--probe" in sys.argv[1:]:
        return probe()
    try:
        core.log_line(f"mcp server started pid={os.getpid()}")
    except Exception:  # noqa: BLE001
        pass
    try:
        dashboard.ensure()
    except Exception as error:  # noqa: BLE001
        core.log_line(f"dashboard startup failed: {type(error).__name__}: {error}")
    stream = sys.stdin.buffer
    while True:
        message = read_message(stream)
        if message is None:
            break
        if isinstance(message, list):
            replies = [handle(item) for item in message if isinstance(item, dict)]
            write_message([reply for reply in replies if reply is not None])
            continue
        if not isinstance(message, dict):
            continue
        reply = handle(message)
        if reply is not None:
            write_message(reply)
    core.log_line("mcp server stopped")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        try:
            import tempfile
            Path(tempfile.gettempdir(), "hgkda-mcp-startup.log").write_text(
                traceback.format_exc(), encoding="utf8")
        except OSError:
            pass
        traceback.print_exc()
        raise

"""Route NVIDIA Nsight Compute facts through the ComputeTriage decision tree.

This is a small, deterministic helper for Decision 0-2 routing. It does not
collect metrics, infer missing values, or replace the source-level Decisions
3-7; it returns the next decision and the actions from the versioned map.
"""
from __future__ import annotations

import hashlib
import json
from importlib.resources import files
from typing import Any

SCHEMA = "hgkda.triage/v1"
MAP_NAME = "nvidia-compute-triage.json"


def map_path():
    return files("hgkda").joinpath("data", "knowledge", "triage", MAP_NAME)


def load_map() -> dict:
    return json.loads(map_path().read_text(encoding="utf8"))


def _value(metrics: dict, *names):
    for name in names:
        value = metrics.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value), name
    return None, None


def _check(checks, name, value, rule, passed, note=None):
    item = {"name": name, "value": value, "rule": rule, "passed": passed}
    if note:
        item["note"] = note
    checks.append(item)


def _result(backend, status, decision, title, checks, missing, actions, map_data, **extra):
    payload = {
        "schema": SCHEMA,
        "backend": backend,
        "status": status,
        "decision": decision,
        "title": title,
        "checks": checks,
        "missing": missing,
        "next_actions": actions,
        "guardrails": map_data.get("guardrails") or [],
        "source": map_data.get("source"),
        "map_sha256": hashlib.sha256(map_path().read_bytes()).hexdigest(),
        "scope": "Decision 0-2 routing; Decisions 2A and 3-7 remain source-level investigations",
    }
    payload.update(extra)
    return payload


def analyze(facts: dict, map_data: dict | None = None) -> dict:
    if not isinstance(facts, dict):
        raise ValueError("triage facts must be a JSON object")
    map_data = map_data or load_map()
    thresholds = map_data.get("thresholds") or {}
    backend = str(facts.get("backend") or "nvidia").lower()
    if backend != "nvidia":
        return _result(backend, "unsupported", None,
                       "ComputeTriage is defined for NVIDIA", [], [],
                       ["Use the active backend's own triage path"], map_data)
    metrics = facts.get("metrics") or {}
    if not isinstance(metrics, dict):
        raise ValueError("facts.metrics must be an object")
    flags = facts.get("flags") or {}
    if not isinstance(flags, dict):
        raise ValueError("facts.flags must be an object")
    checks, missing = [], []
    decisions = map_data.get("decisions") or {}

    def decision(identifier):
        return decisions.get(identifier) or {"title": identifier, "next_actions": []}

    compute, compute_name = _value(
        metrics, "sm__throughput.avg.pct_of_peak_sustained_elapsed",
        "gpu__compute_throughput.avg.pct_of_peak_sustained_elapsed")
    memory, memory_name = _value(
        metrics, "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed",
        "dram__throughput.avg.pct_of_peak_sustained_elapsed")
    issue, issue_name = _value(
        metrics, "smsp__issue_active.avg.pct_of_peak_sustained_active",
        "smsp__issue_active.avg.pct_of_peak_sustained_active")
    occupancy, occupancy_name = _value(
        metrics, "sm__warps_active.avg.pct_of_peak_sustained_active")
    waves, waves_name = _value(metrics, "launch__waves_per_multiprocessor")
    block, block_name = _value(metrics, "launch__block_size")

    # Decision 0: are the collected metrics trustworthy?
    duration = facts.get("duration") or {}
    ncu = duration.get("ncu") if isinstance(duration, dict) else None
    nsys = duration.get("nsys") if isinstance(duration, dict) else None
    suspicious = []
    if isinstance(ncu, (int, float)) and isinstance(nsys, (int, float)) and nsys > 0:
        ratio = float(ncu) / float(nsys)
        low, high = thresholds.get("duration_ratio", [0.5, 2.0])
        passed = low <= ratio <= high
        _check(checks, "ncu duration / nsys wall time", round(ratio, 4),
               f"{low}..{high}", passed)
        if not passed:
            suspicious.append("ncu duration differs from nsys beyond the configured ratio")
    else:
        missing.append("duration.ncu and duration.nsys")
    if flags.get("metrics_plausible") is False:
        suspicious.append("caller marked metric values implausible or out of range")
    if flags.get("release_build") is False:
        suspicious.append("profiled binary is a debug build")
    if flags.get("lineinfo") is False:
        suspicious.append("binary lacks line-table information for source correlation")
    for name, value in [(compute_name, compute), (memory_name, memory), (issue_name, issue)]:
        if value is not None and (value < 0 or value > 105):
            suspicious.append(f"{name} is outside the logical percentage range")
    if suspicious:
        item = decision("decision-0")
        _check(checks, "collection trustworthy", suspicious, "no suspect signals", False)
        return _result(backend, "recollect", "decision-0", item["title"], checks, missing,
                       item.get("next_actions") or [], map_data, findings=suspicious)
    _check(checks, "collection trustworthy", "no suspect signals", "no suspect signals", True)

    # Decision 1: is the workload too small to saturate the GPU?
    small = []
    if waves is not None and waves < 1:
        small.append("grid does not fill all SMs at least once")
    if block is not None and (block % 32 != 0 or block < 32):
        small.append("block size wastes a partial warp or limits block-slot occupancy")
    low = thresholds.get("low", 60)
    if (occupancy is not None and occupancy < thresholds.get("occupancy_low", 60)
            and (compute is None or compute < low) and (memory is None or memory < low)):
        small.append("achieved occupancy is below 60% without high compute/memory SOL")
    if waves is None:
        missing.append("launch__waves_per_multiprocessor")
    if block is None:
        missing.append("launch__block_size")
    if occupancy is None:
        missing.append("sm__warps_active.avg.pct_of_peak_sustained_active")
    if small:
        item = decision("decision-1")
        _check(checks, "workload saturates the GPU", small, "one wave and full warps", False)
        return _result(backend, "route", "decision-1", item["title"], checks, missing,
                       item.get("next_actions") or [], map_data, findings=small)

    # Decision 2A: orchestration/dispatch.
    dispatch_gap = facts.get("dispatch_gap_ratio")
    gpu_idle = facts.get("gpu_idle_ratio")
    limit = thresholds.get("dispatch_gap_ratio", 0.1)
    if ((isinstance(dispatch_gap, (int, float)) and dispatch_gap >= limit)
            or (isinstance(gpu_idle, (int, float)) and gpu_idle >= limit)):
        item = decision("decision-2a")
        _check(checks, "dispatch/idle fraction", dispatch_gap if dispatch_gap is not None else gpu_idle,
               f"< {limit}", False)
        return _result(backend, "route", "decision-2a", item["title"], checks, missing,
                       item.get("next_actions") or [], map_data)

    # Decision 2: latency or throughput limited?
    if compute is None or memory is None:
        if compute is None:
            missing.append("sm__throughput.avg.pct_of_peak_sustained_elapsed")
        if memory is None:
            missing.append("gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed")
        item = decision("decision-2")
        return _result(backend, "needs_evidence", "decision-2", item["title"], checks, missing,
                       ["collect the missing top-level throughput metrics", "do not route on one metric"],
                       map_data)
    item = decision("decision-2")
    _check(checks, "compute SOL", compute, "percentage of peak", True)
    _check(checks, "memory SOL", memory, "percentage of peak", True)
    high = thresholds.get("high", 80)
    margin = thresholds.get("margin_points", 10)
    classification = None
    target = None
    if compute < low and memory < low:
        classification, target = "latency", "decision-3"
    elif compute >= high and memory >= high:
        classification, target = "near-limit", "decision-7"
    elif compute >= memory + margin:
        classification, target = "compute", "decision-4"
    elif memory >= compute + margin:
        classification, target = "memory", "decision-5"
    elif issue is not None and issue < thresholds.get("issue_starved", 20):
        classification, target = "latency", "decision-3"
    elif occupancy is not None:
        if occupancy < thresholds.get("occupancy_low", 60) and compute < low:
            classification, target = "latency", "decision-3"
        elif occupancy < thresholds.get("occupancy_low", 60) and compute >= low:
            classification, target = "compute", "decision-4"
        elif occupancy >= thresholds.get("occupancy_low", 60) and compute < low:
            classification, target = "latency", "decision-3"
        else:
            classification, target = "compute", "decision-4"
    if target is None:
        return _result(backend, "ambiguous", "decision-2", item["title"], checks, missing,
                       item.get("next_actions") or [], map_data,
                       classification="ambiguous", note="top-level throughputs are close; use the occupancy-vs-utilization matrix")
    selected = decision(target)
    status = "stop" if target == "decision-7" else "route"
    return _result(backend, status, target, selected["title"], checks, missing,
                   selected.get("next_actions") or [], map_data, classification=classification,
                   thresholds={"low": low, "high": high, "margin_points": margin})

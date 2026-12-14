#!/usr/bin/env python3
"""Collect one Nsight Compute launch and route it through the HG-KDA triage map.

This is a diagnostic helper, not a formal evaluation. It runs one kernel launch
under ncu with the metric set the NVIDIA ComputeTriage path needs, writes
``facts.json``, and optionally calls ``python -m hgkda triage``.

Usage:
  python ncu_triage.py --driver profile_driver.py --kernel regex:my_kernel \
      --python /path/to/device/python --ncu /usr/local/NVIDIA-Nsight-Compute-2026.3/ncu \
      --out /path/to/evidence [--distribution /path/to/distribution] [--nsys-ms 0.42]

The driver must launch the candidate kernel at least once and must not wrap the
call in a long benchmark loop; ncu replays the selected launch.
"""

import argparse
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

METRICS = [
    "gpu__time_duration.sum",
    "launch__waves_per_multiprocessor",
    "launch__block_size",
    "launch__grid_size",
    "sm__warps_active.avg.pct_of_peak_sustained_active",
    "sm__throughput.avg.pct_of_peak_sustained_elapsed",
    "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed",
    "smsp__issue_active.avg.pct_of_peak_sustained_active",
    "dram__throughput.avg.pct_of_peak_sustained_elapsed",
    "l1tex__t_sectors_pipe_lsu_mem_global_op_ld.sum",
    "l1tex__t_sectors_pipe_lsu_mem_global_op_st.sum",
    "l1tex__t_requests_pipe_lsu_mem_global_op_ld.sum",
    "lts__t_sectors_op_read.sum",
    "lts__t_sectors_op_write.sum",
    "lts__t_sector_hit_rate.pct",
    "smsp__sass_average_data_bytes_per_sector_mem_global_op_ld.pct",
]

PERCENT_LIMIT = 105.0


def to_float(text):
    text = (text or "").strip().replace(",", "")
    if not text or text.lower() in {"n/a", "nan"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_csv(text):
    """Return (kernel_name, metrics) from the first kernel group in ncu CSV output."""
    rows = list(csv.reader(io.StringIO(text)))
    header = None
    for index, row in enumerate(rows):
        if row and any(cell == "Metric Name" for cell in row):
            header = row
            rows = rows[index + 1:]
            break
    if header is None:
        return "", {}
    name_idx = header.index("Metric Name")
    unit_idx = header.index("Metric Unit")
    value_idx = header.index("Metric Value")
    kernel_idx = header.index("Kernel Name") if "Kernel Name" in header else None
    id_idx = header.index("ID") if "ID" in header else None
    groups = {}
    for row in rows:
        if len(row) <= value_idx:
            continue
        key = row[id_idx] if id_idx is not None and id_idx < len(row) else "0"
        groups.setdefault(key, []).append(row)
    if not groups:
        return "", {}
    chosen = max(groups.values(), key=len)
    metrics = {}
    kernel = ""
    for row in chosen:
        name = row[name_idx].strip()
        value = to_float(row[value_idx])
        if value is None:
            continue
        unit = row[unit_idx].strip() if unit_idx < len(row) else ""
        if name == "gpu__time_duration.sum":
            value = value / 1e6 if unit == "ns" else value / 1e3 if unit == "us" else value
        metrics[name] = value
        if kernel_idx is not None and not kernel:
            kernel = row[kernel_idx]
    return kernel, metrics


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver", required=True, help="python script that runs one candidate call")
    parser.add_argument("--kernel", required=True, help="ncu kernel-name filter, e.g. regex:my_kernel")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--ncu", default="ncu")
    parser.add_argument("--out", required=True)
    parser.add_argument("--distribution", default=os.environ.get("HGKDA_DISTRIBUTION"),
                        help="distribution root containing hgkda/src (enables triage routing)")
    parser.add_argument("--nsys-ms", type=float, default=None,
                        help="optional nsys wall time for the same call, for Decision 0")
    parser.add_argument("--clock-control", default="none")
    parser.add_argument("--cache-control", default="none")
    parser.add_argument("--launch-count", default="1")
    args = parser.parse_args()

    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    command = [
        args.ncu, "--target-processes", "all", "--kernel-name", args.kernel,
        "--launch-count", str(args.launch_count),
        "--clock-control", args.clock_control, "--cache-control", args.cache_control,
        "--metrics", ",".join(METRICS), "--csv",
        args.python, str(Path(args.driver).expanduser().resolve()),
    ]
    completed = subprocess.run(command, cwd=str(out), text=True, capture_output=True)
    (out / "ncu.csv").write_text(completed.stdout)
    (out / "ncu.log").write_text(completed.stdout + "\n" + completed.stderr)
    if completed.returncode != 0 and not completed.stdout:
        print(completed.stderr.strip()[-2000:], file=sys.stderr)
        return 2

    kernel, metrics = parse_csv(completed.stdout)
    if not metrics:
        print("no metrics parsed; inspect ncu.log (wrong --kernel regex or unsupported GPU?)", file=sys.stderr)
        return 2

    duration = {"ncu": round(metrics.get("gpu__time_duration.sum", 0.0), 4)}
    if args.nsys_ms is not None:
        duration["nsys"] = args.nsys_ms
    percentages = [value for name, value in metrics.items()
                  if name.endswith(".pct") or "throughput" in name]
    plausible = bool(percentages) and all(0.0 <= value <= PERCENT_LIMIT for value in percentages)
    facts = {
        "backend": "nvidia",
        "duration": duration,
        "flags": {"metrics_plausible": plausible, "release_build": True, "lineinfo": True},
        "metrics": metrics,
    }
    (out / "facts.json").write_text(json.dumps(facts, indent=2) + "\n")

    print(f"kernel: {kernel or args.kernel}")
    print(f"duration_ms: {duration['ncu']:.4f}")
    for name in ("sm__throughput.avg.pct_of_peak_sustained_elapsed",
                 "gpu__compute_memory_throughput.avg.pct_of_peak_sustained_elapsed",
                 "dram__throughput.avg.pct_of_peak_sustained_elapsed",
                 "smsp__issue_active.avg.pct_of_peak_sustained_active",
                 "sm__warps_active.avg.pct_of_peak_sustained_active",
                 "launch__waves_per_multiprocessor", "launch__block_size",
                 "launch__grid_size",
                 "smsp__sass_average_data_bytes_per_sector_mem_global_op_ld.pct"):
        if name in metrics:
            print(f"  {name}: {metrics[name]:g}")

    if args.distribution:
        pythonpath = str(Path(args.distribution).expanduser() / "hgkda" / "src")
        env = dict(os.environ)
        env["PYTHONPATH"] = pythonpath + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        routed = subprocess.run(
            [args.python, "-m", "hgkda", "triage", "--facts", str(out / "facts.json"),
             "--output", str(out / "triage.json")],
            text=True, capture_output=True, env=env,
        )
        if routed.returncode != 0:
            print("triage routing failed: " + routed.stderr.strip()[-800:], file=sys.stderr)
        else:
            triage = json.loads((out / "triage.json").read_text())
            routed_result = triage.get("result") if isinstance(triage.get("result"), dict) else triage
            print(f"decision: {routed_result.get('decision')} ({routed_result.get('status')}) - {routed_result.get('title')}")
            for action in routed_result.get("next_actions") or []:
                print(f"  next: {action}")
            for item in routed_result.get("missing") or []:
                print(f"  missing: {item}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

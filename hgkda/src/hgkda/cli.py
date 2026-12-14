"""HG-KDA command-line interface; standard output is always JSON."""
from __future__ import annotations

import argparse
import ast
import json
import platform
import sys
from pathlib import Path

from . import __version__
from .artifacts import emit, envelope, identity, read_json, unwrap


def parser():
    root = argparse.ArgumentParser(description='HG-KDA: performance evidence, mechanism diagnosis, and evaluation adapters')
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command", required=True)
    for name in ["doctor", "compare", "diagnose", "hotspots", "regions", "timeline", "roofline", "context", "knowledge"]:
        p = commands.add_parser(name)
        p.add_argument("--output", type=Path, help='New JSON output file; existing files are never overwritten')
        if name == "compare":
            p.add_argument("--directory", type=Path, required=True)
        if name in {"diagnose", "roofline"}:
            p.add_argument("--input", type=Path, required=True)
        if name in {"hotspots", "regions", "timeline"}:
            p.add_argument("--listing", type=Path, required=True)
            p.add_argument("--source", type=Path, required=name == "hotspots")
            p.add_argument("--top", type=int, default=12)
        if name == "regions":
            p.add_argument("--kernel")
            p.add_argument("--core")
            p.add_argument("--trace", type=Path)
            p.add_argument("--trace-unit", choices=["us", "ns", "cycles"], default="us")
            p.add_argument("--source-map", type=Path)
        if name == "timeline":
            p.add_argument("--trace", type=Path, required=True)
            p.add_argument("--binding", type=Path, required=True)
            p.add_argument("--source-map", type=Path)
        if name in {"context", "knowledge"}:
            p.add_argument("--operator", required=True)
        if name == "knowledge":
            p.add_argument("--backend", help="Filter mechanism records and backend rules by target")
        if name == "context":
            p.add_argument("--source", type=Path, required=True)
            p.add_argument("--comparison", type=Path, required=True)
            p.add_argument("--listing", type=Path)
            p.add_argument("--ir-manifest", type=Path)
            p.add_argument("--roofline", type=Path)
            p.add_argument("--regions", type=Path)
    p = commands.add_parser("gate")
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--review", type=Path)
    p.add_argument("--backend", help="Target backend for Ascend-only launch/runtime screening")
    p.add_argument("--output", type=Path)
    p = commands.add_parser("triage")
    p.add_argument("--facts", type=Path, required=True)
    p.add_argument("--output", type=Path)
    p = commands.add_parser("feedback")
    p.add_argument("--result", type=Path, required=True)
    p.add_argument("--timing-cases", type=Path, required=True)
    p.add_argument("--audit", type=Path, required=True)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--operator", required=True)
    p.add_argument("--threshold", type=float, default=.8)
    p.add_argument("--output", type=Path)
    p = commands.add_parser("kgs")
    p.add_argument("action", choices=["status", "upload", "evaluate", "operation"])
    p.add_argument("--server", required=True)
    p.add_argument("--request", type=Path)
    p.add_argument("--review", type=Path)
    p.add_argument("--archive", type=Path)
    p.add_argument("--run-directory", type=Path)
    p.add_argument("--operation-id")
    p.add_argument("--output", type=Path)
    p = commands.add_parser("collect")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--run-directory", type=Path, required=True)
    p.add_argument("--output", type=Path)
    p = commands.add_parser("hardware")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--run-directory", type=Path, required=True)
    p.add_argument("--output", type=Path)
    p = commands.add_parser("curate")
    p.add_argument("--records", type=Path, required=True)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--output", type=Path)
    p = commands.add_parser("retrieve")
    p.add_argument("--index", type=Path, required=True)
    p.add_argument("--operator-type", required=True)
    p.add_argument("--scope", type=Path, required=True)
    p.add_argument("--max-chars", type=int, default=6000)
    p.add_argument("--output", type=Path)
    return root


def dispatch(args):
    cmd = args.command
    if cmd == "doctor":
        return {"version": __version__, "python": platform.python_version(),
                "offline_dependencies": "Python standard library", "kg_required": False,
                "kgs_required": False, "device_access": "not_requested"}, []
    if cmd == "compare":
        from .compare import compare
        return compare(args.directory), [identity(args.directory / "spec.json", kind="paired_spec")]
    if cmd == "diagnose":
        from .diagnostics import diagnose_case
        data = unwrap(read_json(args.input))
        return diagnose_case(data, levels=("metrics", "instruction")), [identity(args.input)]
    if cmd == "hotspots":
        from .hotspots import instruction_hotspots
        if args.top < 1:
            raise ValueError('top must be a positive integer')
        listing = read_json(args.listing)
        source = identity(args.source, kind="candidate_source")
        if listing.get("source_sha256") != source["sha256"]:
            raise ValueError('Instruction listing is unbound or belongs to different source')
        result = instruction_hotspots(listing, args.source.read_text(encoding="utf8"), count=args.top)
        return result, [identity(args.listing), source]
    if cmd in {"regions", "timeline"}:
        from .regions import analyze
        sources, inputs = {}, [identity(args.listing)]
        if args.source_map:
            inputs.append(identity(args.source_map))
            for file, entry in read_json(args.source_map).items():
                path = args.source_map.parent / entry["path"]
                entry_id = identity(path)
                if entry_id["sha256"] != entry["sha256"]:
                    raise ValueError('Source-map hash mismatch: ' + file)
                sources[file] = dict(text=path.read_bytes().decode("utf8"), sha256=entry["sha256"])
                inputs.append(entry_id)
        if cmd == "timeline":
            from .timeline import relative_timeline
            result=relative_timeline(read_json(args.listing),args.trace.read_bytes(),binding=read_json(args.binding),sources=sources)
            return result,inputs+[identity(args.trace),identity(args.binding)]
        if args.trace:
            inputs.append(identity(args.trace))
            if not read_json(args.trace).get('hgkda_binding'):
                raise ValueError('Imported timelines require hgkda_binding with source, case, kernel, core, and time unit')
        return analyze(read_json(args.listing), read_json(args.trace) if args.trace else None,
                       kernel=args.kernel, core=args.core, top=args.top,
                       sources=sources, trace_unit=args.trace_unit), inputs
    if cmd == "roofline":
        from .roofline import derive
        data = read_json(args.input)
        result = derive(data["facts"], data["shape"], data["dtype"], data["empirical"])
        result.update(source_sha256=data.get("source_sha256"), case=data.get("case"))
        return result, [identity(args.input)]
    if cmd == "context":
        from .context import build_context
        result = build_context(args.operator, args.source, args.comparison, listing=args.listing,
                               ir_manifest=args.ir_manifest, roofline=args.roofline, regions=args.regions)
        return result, result.pop("inputs")
    if cmd == "knowledge":
        from .context import knowledge
        return knowledge(args.operator, hypotheses=True, backend=args.backend), []
    if cmd == "gate":
        from .gate import admit, inspect_portability, inspect_text
        text = args.source.read_bytes().decode("utf8")
        result = admit(text, read_json(args.review)) if args.review else inspect_text(text)
        if args.backend:
            result = dict(result, portability=inspect_portability(text, args.backend))
        return result, [identity(args.source)] + ([identity(args.review)] if args.review else [])
    if cmd == "triage":
        from .triage import analyze
        return analyze(read_json(args.facts)), [identity(args.facts)]
    if cmd == "feedback":
        from .feedback import performance_feedback
        source = identity(args.source)
        audit = read_json(args.audit)
        rows = [r for r in audit.get('rows', []) if r.get('operator') == args.operator]
        if not audit.get('evidence_verified') or len(rows) != 1 or rows[0]['source_sha256'] != source['sha256']:
            raise ValueError('Formal audit failed or belongs to different candidate source')
        result = read_json(args.result)
        if result.get('geo_mean') != rows[0].get('geo_mean'):
            raise ValueError('Formal result and audited performance disagree')
        cases = [json.loads(line) for line in args.timing_cases.read_text(encoding='utf8').splitlines() if line.strip()]
        checks = rows[0].get('checks', {})
        checked = len(checks) >= 2 and all(r.get('status') == 'passed' for r in checks.values())
        feedback = performance_feedback(result, cases, threshold=args.threshold, checks_passed=checked)
        feedback.update(source_sha256=source['sha256'], operator=args.operator)
        return feedback, [source,identity(args.result),identity(args.audit),identity(args.timing_cases)]
    if cmd == "kgs":
        from .adapters.kgs import call, evaluate, upload_bundle
        if args.action == "status":
            return call(args.server, "/status"), []
        if args.action == "operation":
            if not args.operation_id or not args.operation_id.isalnum():
                raise ValueError('A valid operation-id is required')
            return call(args.server, "/operations/" + args.operation_id), []
        if args.action == "upload":
            if not args.archive:
                raise ValueError('upload requires --archive')
            return upload_bundle(args.server, args.archive), [identity(args.archive)]
        if not all([args.request, args.review, args.run_directory]):
            raise ValueError('evaluate requires --request, --review, and a new --run-directory')
        return evaluate(args.server, args.request, args.review, args.run_directory), [identity(args.request), identity(args.review)]
    if cmd == "collect":
        from .adapters.msprof import collect
        return collect(args.config, args.run_directory), [identity(args.config)]
    if cmd == "hardware":
        from .adapters.hg_profiler import collect as collect_hardware
        return collect_hardware(args.config, args.run_directory), [identity(args.config)]
    if cmd == "curate":
        from .curation import organize
        return organize(read_json(args.records), root=args.root), [identity(args.records)]
    if cmd == "retrieve":
        from .curation import retrieve
        if args.max_chars <= 0:
            raise ValueError('max-chars must be a positive integer')
        return retrieve(unwrap(read_json(args.index)), args.operator_type, read_json(args.scope),
                        max_chars=args.max_chars), [identity(args.index), identity(args.scope)]
    raise ValueError('Unsupported command')


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.output and args.output.exists():
            raise FileExistsError('Output already exists: ' + str(args.output))
        result, inputs = dispatch(args)
        text = emit(envelope(args.command, result, inputs), args.output)
        if args.output:
            print(json.dumps({"status": "completed", "output": str(args.output)}, ensure_ascii=False))
        else:
            print(text, end="")
        return 0
    except (OSError, ValueError, KeyError, TypeError, SyntaxError) as error:
        print(json.dumps(envelope(args.command, {"error_type": type(error).__name__, "message": str(error)},
                                  status="failed"), ensure_ascii=False), file=sys.stderr)
        return 2

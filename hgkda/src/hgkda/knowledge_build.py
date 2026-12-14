"""Build and verify the structured HG-KDA knowledge index.

Canonical inputs:
- normative/*.md and normative/rules/*.md
- backends/<name>/backend.json
- mechanisms/<type>/<id>.json
- operators/index.json + operators/<name>/manifest.json (when run from the repository)

Generated outputs:
- index.json
- mechanisms.json (compatibility aggregate; the original bytes stay in mechanisms/legacy/)
- operators/<name>.md and operators/README.md
"""
from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import sys
from pathlib import Path

KINDS = ("normative", "backend", "mechanism", "operator")
STATUSES = {"draft", "validated", "historically_observed", "observed_failure", "deprecated"}
SHA256 = re.compile(r"^[0-9a-f]{64}$")
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path: Path):
    return json.loads(path.read_text(encoding="utf8"))


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def default_root() -> Path:
    try:
        from importlib.resources import files
        return Path(str(files("hgkda").joinpath("data", "knowledge")))
    except Exception:
        return Path(__file__).resolve().parent / "data" / "knowledge"


def repo_root(root: Path) -> Path | None:
    # hgkda/src/hgkda/data/knowledge -> repository root
    candidate = root.parents[4] if len(root.parents) > 4 else None
    return candidate if candidate and (candidate / "operators/index.json").is_file() else None


def title_of(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def summary_of(text: str, fallback: str = "") -> str:
    for line in text.splitlines():
        value = line.strip()
        if value and not value.startswith("#") and not value.startswith("```"):
            return value[:240]
    return fallback


def mechanism_files(root: Path) -> list[Path]:
    return sorted(path for path in (root / "mechanisms").glob("*/*.json")
                  if path.parent.name != "legacy")


def validate_inputs(root: Path) -> list[str]:
    """Reject malformed or dangling mechanism records before generating anything."""
    errors: list[str] = []
    order_path = root / "mechanisms/order.json"
    order: list[str] = []
    if order_path.is_file():
        try:
            value = read(order_path)
        except (OSError, ValueError) as error:
            errors.append(f"mechanisms/order.json: cannot read JSON: {error}")
            value = {}
        ids = value.get("ids") if isinstance(value, dict) else None
        if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
            errors.append("mechanisms/order.json: ids must be a non-empty list of ids")
        else:
            order = ids
    records: dict[str, tuple[dict, Path]] = {}
    for path in mechanism_files(root):
        relative = path.relative_to(root).as_posix()
        try:
            record = read(path)
        except (OSError, ValueError) as error:
            errors.append(f"{relative}: cannot read JSON: {error}")
            continue
        if not isinstance(record, dict):
            errors.append(f"{relative}: mechanism record must be an object")
            continue
        record_id = record.get("id")
        if not isinstance(record_id, str) or not record_id:
            errors.append(f"{relative}: mechanism without id")
            continue
        if record_id in records:
            errors.append(f"{relative}: duplicate mechanism id {record_id!r}")
            continue
        records[record_id] = (record, path)
        for key in ("operators", "types", "status", "signal", "mechanism", "action", "constraints", "source_sha256"):
            if key not in record:
                errors.append(f"{relative}: missing {key}")
        if record.get("status") not in STATUSES:
            errors.append(f"{relative}: status must be one of {', '.join(sorted(STATUSES))}")
        if not SHA256.fullmatch(str(record.get("source_sha256") or "")):
            errors.append(f"{relative}: source_sha256 must be 64 lowercase hex characters")
        version = record.get("version", 1)
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            errors.append(f"{relative}: version must be a positive integer")
        if "title" in record and (not isinstance(record["title"], str) or not record["title"].strip()):
            errors.append(f"{relative}: title must be a non-empty string")
        for key in ("operators", "types", "constraints"):
            value = record.get(key)
            if not isinstance(value, list) or not value:
                errors.append(f"{relative}: {key} must be a non-empty list")
            elif not all(isinstance(item, str) and item.strip() for item in value):
                errors.append(f"{relative}: {key} must contain non-empty strings")
        types = record.get("types")
        if isinstance(types, list) and path.parent.name not in types:
            errors.append(f"{relative}: types must include its directory name {path.parent.name!r}")
        backends = record.get("backends")
        if backends is not None and (not isinstance(backends, list) or not backends
                                     or not all(isinstance(item, str) and item.strip() for item in backends)):
            errors.append(f"{relative}: backends must be a non-empty list of names")
        triage = record.get("triage")
        if triage is not None and (not isinstance(triage, list) or not triage
                                   or not all(isinstance(item, str) and item.strip() for item in triage)):
            errors.append(f"{relative}: triage must be a non-empty list of decision ids")
        if path.stem != record_id:
            errors.append(f"{relative}: file name must equal mechanism id {record_id!r}")
        evidence = record.get("evidence", [])
        if not isinstance(evidence, list):
            errors.append(f"{relative}: evidence must be a list")
        else:
            for index, item in enumerate(evidence):
                if isinstance(item, str):
                    if not item.strip():
                        errors.append(f"{relative}: evidence[{index}] is empty")
                elif isinstance(item, dict):
                    if not isinstance(item.get("path"), str) or not item["path"].strip():
                        errors.append(f"{relative}: evidence[{index}] needs a path")
                    if "sha256" in item and not SHA256.fullmatch(str(item["sha256"])):
                        errors.append(f"{relative}: evidence[{index}].sha256 must be 64 lowercase hex characters")
                else:
                    errors.append(f"{relative}: evidence[{index}] must be a string or object")
        for key, one in (("supersedes", False), ("superseded_by", True)):
            value = record.get(key)
            if value is None:
                continue
            if one:
                if not isinstance(value, str) or not value:
                    errors.append(f"{relative}: {key} must be a mechanism id")
            elif (not isinstance(value, list)
                  or not all(isinstance(item, str) and item for item in value)):
                errors.append(f"{relative}: {key} must be a list of mechanism ids")
    ids = set(records)
    for record_id, (record, path) in records.items():
        relative = path.relative_to(root).as_posix()
        for item in record.get("supersedes") or []:
            if item == record_id:
                errors.append(f"{relative}: supersedes cannot reference itself")
            elif item not in ids:
                errors.append(f"{relative}: supersedes unknown id {item!r}")
        target = record.get("superseded_by")
        if target == record_id:
            errors.append(f"{relative}: superseded_by cannot reference itself")
        elif target and target not in ids:
            errors.append(f"{relative}: superseded_by unknown id {target!r}")
    if order:
        if len(order) != len(set(order)):
            errors.append("mechanisms/order.json: duplicate ids")
        unknown = sorted(set(order) - ids)
        if unknown:
            errors.append("mechanisms/order.json: unknown ids " + ", ".join(unknown))
        missing = sorted(ids - set(order))
        if missing:
            errors.append("mechanisms/order.json: missing ids " + ", ".join(missing))
    return errors


def validate_links(root: Path, outputs: dict[str, str]) -> list[str]:
    known = set(outputs) | {path.relative_to(root).as_posix()
                            for path in root.rglob("*") if path.is_file()}
    errors: list[str] = []
    for relative, text in outputs.items():
        if not relative.endswith(".md"):
            continue
        base = posixpath.dirname(relative)
        for target in LINK.findall(text):
            target = target.split("#", 1)[0].strip()
            if not target or "://" in target or target.startswith("mailto:"):
                continue
            resolved = posixpath.normpath(posixpath.join(base, target))
            if resolved in {".", ".."} or resolved.startswith("../"):
                errors.append(f"{relative}: link escapes knowledge root: {target}")
            elif resolved not in known:
                errors.append(f"{relative}: broken link: {target}")
    return errors


def load_records(root: Path) -> list[dict]:
    order_path = root / "mechanisms/order.json"
    order = read(order_path)["ids"] if order_path.is_file() else []
    records = {}
    for path in mechanism_files(root):
        record = read(path)
        record_id = record.get("id")
        if not record_id:
            raise SystemExit(f"mechanism without id: {path}")
        if record_id in records:
            raise SystemExit(f"duplicate mechanism id: {record_id}")
        required = ["operators", "types", "status", "signal", "mechanism", "action", "constraints", "source_sha256"]
        missing = [key for key in required if key not in record]
        if missing:
            raise SystemExit(f"{record_id}: missing {', '.join(missing)}")
        records[record_id] = (record, path)
    ordered = [records[item] for item in order if item in records]
    ordered += [records[item] for item in sorted(records) if item not in order]
    return ordered


def backend_entries(root: Path) -> list[dict]:
    entries = []
    for path in sorted((root / "backends").glob("*/backend.json")):
        value = read(path)
        for key in ("schema", "name", "device_family", "capabilities", "environment", "actions", "reference_kind"):
            if key not in value:
                raise SystemExit(f"{path}: missing {key}")
        entries.append({
            "id": "backend/" + value["name"],
            "kind": "backend",
            "title": value["name"] + " · " + value["device_family"],
            "summary": value["reference_kind"],
            "path": path.relative_to(root).as_posix(),
            "sha256": sha(path),
            "status": "declared",
            "tags": ["backend", value["name"]],
            "applies_to": {"backends": [value["name"]]},
            "version": 1,
        })
    return entries


def normative_entries(root: Path) -> list[dict]:
    entries = []
    for path in sorted((root / "normative").rglob("*.md")):
        text = path.read_text(encoding="utf8")
        relative = path.relative_to(root).as_posix()
        stem = relative.removeprefix("normative/").removesuffix(".md")
        tags = ["rule"]
        if stem == "contract":
            tags = ["contract"]
        elif stem == "evidence":
            tags = ["evidence"]
        backends = []
        for line in text.splitlines():
            match = re.match(r"^Backends:\s*(.+)$", line.strip())
            if match:
                backends = [item.strip() for item in match.group(1).split(",") if item.strip()]
                break
        entries.append({
            "id": "normative/" + stem,
            "kind": "normative",
            "title": title_of(text, stem),
            "summary": summary_of(text, stem),
            "path": relative,
            "sha256": sha(path),
            "status": "stable",
            "tags": sorted(set(tags + backends)),
            "applies_to": {"operators": [], "operator_types": [], "backends": backends},
            "version": 1,
        })
    return entries


def mechanism_entries(root: Path) -> list[dict]:
    entries = []
    for record, path in load_records(root):
        primary = record["types"][0]
        entries.append({
            "id": "mechanism/" + primary + "/" + record["id"],
            "kind": "mechanism",
            "title": record.get("title") or record["id"],
            "summary": (" · ".join(part for part in (record.get("mechanism"), record.get("action")) if part)
                        or str(record.get("signal") or ""))[:240],
            "path": path.relative_to(root).as_posix(),
            "sha256": sha(path),
            "status": record.get("status"),
            "tags": sorted(set(list(record.get("types") or []) + [str(record.get("status"))]
                                + ["triage/" + item for item in (record.get("triage") or [])])),
            "applies_to": {
                "operators": record.get("operators") or [],
                "operator_types": record.get("types") or [],
                "backends": record.get("backends") or [],
            },
            "version": int(record.get("version") or 1),
        })
    return entries


def operator_pages(root: Path) -> tuple[dict[str, str], list[dict]]:
    repo = repo_root(root)
    index_path = (repo / "operators/index.json") if repo else None
    rows = read(index_path).get("rows", []) if index_path and index_path.is_file() else []
    by_operator: dict[str, dict] = {row.get("operator"): row for row in rows if row.get("operator")}
    mechanisms: dict[str, list[tuple[dict, Path]]] = {}
    for record, path in load_records(root):
        for operator in record.get("operators") or []:
            mechanisms.setdefault(operator, []).append((record, path))
    names = sorted(set(by_operator) | set(mechanisms))
    pages: dict[str, str] = {}
    entries: list[dict] = []
    for name in names:
        row = by_operator.get(name) or {}
        manifest = {}
        source = {}
        if repo and (repo / "operators" / name / "manifest.json").is_file():
            manifest = read(repo / "operators" / name / "manifest.json")
            selected = manifest.get("selected") or {}
            if selected.get("path"):
                source_path = (repo / selected["path"]).resolve()
                source = {"path": selected["path"],
                          "sha256": selected.get("sha256"),
                          "matches": source_path.is_file() and sha(source_path) == selected.get("sha256")}
        lines = [f"# {name}", "",
                 "> Generated from operators/index.json, manifest.json, and the mechanism index. Do not edit by hand.", ""]
        if row:
            lines += [f"- Status: `{row.get('status')}`",
                      f"- Accepted: `{bool(row.get('accepted'))}`",
                      f"- CANN score: `{row.get('cann_score')}`"]
        if manifest:
            lines += [f"- Reference kind: `{manifest.get('reference_kind')}`",
                      f"- Formal cases: `{manifest.get('formal_cases')}`"]
        if source:
            lines += [f"- Selected source: `{source.get('path')}`",
                      f"- Source SHA-256: `{source.get('sha256')}`",
                      f"- Manifest match: `{source.get('matches')}`"]
        lines += ["", "## Mechanisms", ""]
        for record, path in mechanisms.get(name, []):
            relative = "../" + path.relative_to(root).as_posix()
            lines.append(f"- [{record['id']}]({relative}) · `{record.get('status')}` · {str(record.get('signal'))[:180]}")
        if not mechanisms.get(name):
            lines.append("- No mechanism records yet.")
        lines += ["", "## Unknowns", "",
                  "Read each mechanism's constraints before applying it; missing evidence stays missing.", ""]
        content = "\n".join(lines) + "\n"
        pages[name] = content
        entries.append({
            "id": "operator/" + name,
            "kind": "operator",
            "title": name,
            "summary": (f"{row.get('status')} · CANN {row.get('cann_score')}" if row else "mechanism-only operator"),
            "path": f"operators/{name}.md",
            "sha256": hashlib.sha256(content.encode("utf8")).hexdigest(),
            "status": row.get("status") or "observed",
            "tags": ["operator"] + sorted({type_name for record, _ in mechanisms.get(name, [])
                                           for type_name in (record.get("types") or [])}),
            "applies_to": {"operators": [name]},
            "version": 1,
        })
    readme_lines = ["# Operators", "",
                    "> Generated from operators/index.json and the mechanism index. Do not edit by hand.", "",
                    "| Operator | Status | Mechanisms |", "| --- | --- | --- |"]
    for name in names:
        readme_lines.append(f"| [{name}]({name}.md) | {by_operator.get(name, {}).get('status') or 'observed'} | {len(mechanisms.get(name, []))} |")
    pages["README.md"] = "\n".join(readme_lines) + "\n"
    return pages, entries


def build(root: Path) -> dict[str, str]:
    entries = normative_entries(root) + backend_entries(root) + mechanism_entries(root)
    pages, operator_entries = operator_pages(root)
    entries += operator_entries
    kind_order = {kind: index for index, kind in enumerate(KINDS)}
    entries.sort(key=lambda item: (kind_order.get(item["kind"], 99), item["id"]))
    legacy = root / "mechanisms/legacy/mechanisms.json"
    legacy_data = read(legacy) if legacy.is_file() else {}
    index = {
        "schema": "hgkda.knowledge-index/v1",
        "source_checkpoint": legacy_data.get("source_checkpoint", ""),
        "entries": entries,
    }
    ordered = load_records(root)
    aggregate = {
        "schema_version": legacy_data.get("schema_version", "hgkda.knowledge/v1"),
        "source_checkpoint": legacy_data.get("source_checkpoint", ""),
        "records": [record for record, _ in ordered],
    }
    outputs = {
        "index.json": dump(index),
        "mechanisms.json": dump(aggregate),
        "operators/README.md": pages.pop("README.md"),
    }
    for name, content in pages.items():
        outputs[f"operators/{name}.md"] = content
    return outputs


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--check", action="store_true", help="fail if generated files are stale")
    args = parser.parse_args(argv)
    root = (args.root or default_root()).resolve()
    errors = validate_inputs(root)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    outputs = build(root)
    link_errors = validate_links(root, outputs)
    if link_errors:
        for error in link_errors:
            print(error, file=sys.stderr)
        return 1
    stale = []
    for relative, expected in outputs.items():
        path = root / relative
        current = path.read_text(encoding="utf8") if path.is_file() else None
        if current != expected:
            stale.append(relative)
            if not args.check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(expected, encoding="utf8")
    if args.check:
        if stale:
            print("stale knowledge files: " + ", ".join(stale), file=sys.stderr)
            return 1
        print(f"knowledge index ok: {len(outputs)} generated files")
        return 0
    print(f"knowledge build: wrote {len(stale)} of {len(outputs)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

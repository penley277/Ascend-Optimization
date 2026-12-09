#!/usr/bin/env python3
"""Fail when the plugin version diverges across manifests and the runtime constant."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

plugin = Path(__file__).resolve().parents[1]
repo = plugin.parents[1]


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf8"))


values = {
    "package.json": read(plugin / "package.json")["version"],
    ".claude-plugin/plugin.json": read(plugin / ".claude-plugin/plugin.json")["version"],
    "server/kda_core.py": re.search(
        r'^PLUGIN_VERSION = "([^"]+)"', (plugin / "server/kda_core.py").read_text(encoding="utf8"), re.M
    ).group(1),
}
for name in (".omp-plugin/marketplace.json", ".claude-plugin/marketplace.json"):
    catalog = read(repo / name)
    values[name + " metadata"] = catalog["metadata"]["version"]
    values[name + " plugin"] = catalog["plugins"][0]["version"]

versions = sorted(set(values.values()))
if len(versions) != 1:
    print("version mismatch:", json.dumps(values, indent=2, ensure_ascii=False), file=sys.stderr)
    raise SystemExit(1)
print("plugin version:", versions[0])

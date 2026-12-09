"""NVIDIA native preflight: pinned harness verify for the current candidate."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from hgkda.runtime import nvidia_native as native_runtime

read = native_runtime.read
sha = native_runtime.sha
save = native_runtime.save


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    config = read(args.config)
    run = Path(config["run_directory"]).resolve()
    workspace = run / "workspace"
    source = args.source.resolve()
    assert source.is_relative_to(workspace) and source.suffix == ".py", "source must be inside the run workspace"
    digest = sha(source)
    attempt = run / "attempts" / digest
    previous = attempt / "preflight.json"
    if previous.is_file():
        result = read(previous)
    else:
        attempt.mkdir(parents=True, exist_ok=False)
        frozen = attempt / "candidate.py"
        frozen.write_bytes(source.read_bytes())
        with native_runtime.device_lock(config):
            code, verify, command, log_path = native_runtime.verify_source(config, frozen, attempt / "verify.json")
        total = verify.get("total")
        passed = verify.get("passed")
        qualified = (code == 0 and verify.get("source_sha256") == digest
                     and isinstance(total, int) and isinstance(passed, int) and total > 0 and passed == total)
        block = native_runtime.native(config)
        result = dict(
            status="passed" if qualified else "failed",
            backend="nvidia",
            reference_kind=config.get("reference_kind"),
            source_sha256=digest,
            frozen_source=str(frozen),
            device=verify.get("device"),
            harness=dict(version=block.get("harness_version"), sha256=block.get("harness_sha256"),
                         path=block.get("harness")),
            supplementary=dict(passed=passed, total=total) if isinstance(total, int) else None,
            groups=verify.get("groups") or [],
            failed_cases=[dict(case=row.get("case"), error=row.get("error"))
                          for row in (verify.get("cases") or []) if not row.get("passed")][:4],
            command=command,
            log=log_path,
            log_tail=(Path(log_path).read_text(errors="replace")[-1800:]
                      if code and Path(log_path).is_file() else ""),
            formal_evaluation='Run kda_advance(action="evaluate") after the source review binds this exact SHA',
        )
        save(previous, result)
        save(workspace / "latest-preflight.json", result)
        if not qualified:
            print(json.dumps(result, ensure_ascii=False))
            raise SystemExit(1)
    save(workspace / "latest-preflight.json", result)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    from hgkda.runtime.trace import traced_main
    traced_main(main, "preflight")

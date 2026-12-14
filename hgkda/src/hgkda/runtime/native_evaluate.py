"""Native formal evaluation for NVIDIA GPU and Hygon DCU.

Runs pinned harness verify plus full-call timing. Scores are relative to the
delivered PyTorch reference on that backend only; they never enter CANN/Ascend
records and are not comparable across backends.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

from hgkda.feedback import performance_feedback
from hgkda.gate import admit, inspect_portability
from hgkda.runtime import native_harness as native_runtime

read = native_runtime.read
sha = native_runtime.sha
save = native_runtime.save
read_jsonl = native_runtime.read_jsonl


def _verify(config, source, digest, formal):
    """Reuse a source-bound preflight verify, otherwise run one inside formal/.

    A remote transport also re-pushes the frozen tree and pinned harness before
    the action, so a formal run never reuses a stale remote copy.
    """
    attempt = Path(config["run_directory"]) / "attempts" / digest / "verify.json"
    if attempt.is_file():
        value = read(attempt)
        if (value.get("source_sha256") == digest and isinstance(value.get("total"), int)
                and value.get("total", 0) > 0 and value.get("passed") == value.get("total")):
            return "passed", value, str(attempt)
    code, value, command, log = native_runtime.verify_source(config, source, formal / "verify.json")
    passed = code == 0 and value.get("source_sha256") == digest and value.get("passed") == value.get("total")
    return ("passed" if passed else "failed"), value, log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    args = parser.parse_args()
    config = read(args.config)
    run = Path(config["run_directory"]).resolve()
    source = args.source.resolve()
    digest = sha(source)
    text = source.read_text(encoding="utf8")
    admit(text, read(args.review))
    portability = inspect_portability(text, native_runtime.backend(config))
    if portability["required"]:
        raise SystemExit("candidate still uses Ascend-only launch/runtime paths: "
                         + json.dumps(portability["findings"], ensure_ascii=False))
    formal = run / ("formal-" + digest[:12])
    formal.mkdir(parents=True, exist_ok=False)
    candidate = formal / "candidate.py"
    candidate.write_bytes(source.read_bytes())
    save(formal / "review.json", read(args.review))
    block = native_runtime.native(config)
    request = copy.deepcopy(read(block["request"]))
    request["implementation"]["sources"][0]["content"] = source.read_text(encoding="utf8")
    save(formal / "request.json", request)
    with native_runtime.device_lock(config):
        if native_runtime.remote_transport(config):
            setup, _ = native_runtime.setup_remote(config, formal / "transport-setup.log")
            assert setup == 0, "remote transport setup failed; see " + str(formal / "transport-setup.log")
        verify_status, verify, verify_log = _verify(config, candidate, digest, formal)
        code, result, command, log = native_runtime.evaluate_source(config, formal / "request.json",
                                                                    formal / "evaluation")
    assert result, "native harness produced no result.json; see " + log
    assert result.get("source_sha256") == digest, "harness result is not bound to the submitted source"
    timing = read_jsonl(Path(block["reference"]) / "timing.jsonl")
    checks_passed = verify_status == "passed"
    feedback = performance_feedback(result, timing, threshold=float(config.get("threshold", .8)),
                                    checks_passed=checks_passed)
    feedback.update(
        source_sha256=digest,
        operator=config["operator"],
        backend=native_runtime.backend(config),
        reference_kind=config.get("reference_kind"),
        reference=str(block["reference"]),
        harness=dict(version=block.get("harness_version"), sha256=block.get("harness_sha256"),
                     path=block.get("harness")),
        device=native_runtime.device_identity(config, result.get("device")),
    )
    save(formal / "performance-feedback.json", dict(schema_version="hgkda.result/v1",
                                                    status="completed", result=feedback))
    full_passed = (result.get("status") == "PASSED"
                   and result.get("num_passed") == result.get("num_workloads"))
    checks = {"native_verify": dict(
        status=verify_status,
        passed=verify.get("passed"),
        total=verify.get("total"),
        harness_version=block.get("harness_version"),
        harness_sha256=block.get("harness_sha256"),
        log=verify_log,
    )}
    audit = dict(
        evidence_verified=True,
        backend=native_runtime.backend(config),
        reference_kind=config.get("reference_kind"),
        rows=[dict(
            operator=config["operator"],
            source_sha256=digest,
            full_passed=full_passed,
            formal_cases=len(timing),
            total_cases=result.get("num_workloads"),
            geo_mean=result.get("geo_mean"),
            accepted=feedback["accepted"],
            checks=checks,
            harness=dict(version=block.get("harness_version"), sha256=block.get("harness_sha256")),
            device=native_runtime.device_identity(config, result.get("device")),
        )],
        log=log,
        command=command,
    )
    save(formal / "audit-final.json", audit)
    save(run / "workspace/performance-feedback.json", feedback)
    config["active_source"] = "candidate.py"
    save(Path(config["run_directory"]) / "config.json", config)
    print(json.dumps(dict(status="completed", directory=str(formal), decision=feedback["decision"],
                          score=feedback.get("geo_mean"), accepted=feedback["accepted"],
                          reference_kind=config.get("reference_kind"),
                          harness_version=block.get("harness_version")), ensure_ascii=False))


if __name__ == "__main__":
    from hgkda.runtime.trace import traced_main
    traced_main(main, "evaluate")

"""NVIDIA native formal evaluation: pinned harness verify + full-call timing.

Scores are relative to the delivered CUDA/PyTorch reference only. They never
enter CANN/Ascend records and are not comparable to CANN scores.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

from hgkda.feedback import performance_feedback
from hgkda.gate import admit
from hgkda.runtime import nvidia_native as native_runtime

read = native_runtime.read
sha = native_runtime.sha
save = native_runtime.save
read_jsonl = native_runtime.read_jsonl


def _verify(config, source, digest, formal):
    """Reuse a source-bound preflight verify, otherwise run one inside formal/."""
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
    admit(source.read_text(encoding="utf8"), read(args.review))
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
        backend="nvidia",
        reference_kind=config.get("reference_kind"),
        reference=str(block["reference"]),
        harness=dict(version=block.get("harness_version"), sha256=block.get("harness_sha256"),
                     path=block.get("harness")),
        device=result.get("device"),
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
        backend="nvidia",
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
            device=result.get("device"),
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

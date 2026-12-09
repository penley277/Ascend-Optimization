# Generic task mode

Use a task directory when the operator is not in `operators/`.

```text
my-task/
├── task.json
├── starter.py
├── reference.py        # optional; used by the evaluator
└── eval.py
```

```json
{
  "schema": "hgkda.task/v1",
  "operator": "my_op",
  "source": "starter.py",
  "backend": "generic",
  "gate": "none",
  "reference": {"kind": "pytorch", "path": "reference.py"},
  "threshold": 0.8,
  "preflight": {
    "command": ["python3", "eval.py", "preflight", "--source", "{source}", "--output", "{output}"],
    "result": "preflight.json"
  },
  "evaluate": {
    "command": ["python3", "eval.py", "evaluate", "--source", "{source}", "--output", "{output}"],
    "result": "result.json",
    "formal_cases": 12
  },
  "baseline": {"score": 1.0, "label": "reference", "reference_kind": "pytorch"}
}
```

Rules:

- `kda_start(task="/path/to/task", trusted=True)`; the user must confirm the task
  directory and commands. Untrusted tasks are rejected.
- The task tree is snapshotted into `task-snapshot/`. Caches, VCS metadata,
  virtualenvs, `.env` and common credential files are excluded. Override with
  `snapshot.exclude`, `snapshot.max_files`, `snapshot.max_bytes`.
- Commands run in the snapshot with placeholders `{source}`, `{output}`, `{run}`,
  `{workspace}`, `{config}`, `{operator}`.
- `preflight` output needs `status`; optional `passed`/`total`.
- `evaluate` output needs a finite `score`; optional `status`, `full_passed`,
  `cases`, `checks`. If `source_sha256` is present it must match.
- `gate: "none"` skips HG-KDA static screening but a path review is still required.
  `gate: "strict_triton"` keeps the static check.
- Scores compare only within the same `reference_kind`; the task baseline never
  mixes with `operators/index.json` CANN scores.
- Current limits: single-file `source`; `pair`, `simulate`, and `generate` return
  blocked; multi-file packages and custom collectors need a task adapter extension.

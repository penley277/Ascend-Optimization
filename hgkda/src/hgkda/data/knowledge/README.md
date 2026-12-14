# HG-KDA knowledge

This directory is the canonical knowledge tree. It separates normative rules,
backend capability contracts, operator pages, and evidence-bound mechanism records.

```text
knowledge/
├── index.json                 # generated retrieval index
├── schema/                    # JSON schemas for records/contracts/index
├── normative/                 # contracts, evidence rules, metric/type rules
├── backends/<name>/backend.json
├── operators/<name>.md        # generated operator pages
└── mechanisms/<type>/<id>.json
```

Authority order:

1. `normative/` — stable contracts and rules.
2. `backends/<name>/backend.json` — machine-readable capability/environment matrix.
3. `operators/<name>.md` — generated delivery/mechanism index for one operator.
4. `mechanisms/<type>/<id>.json` — evidence-bound observations and failures.

Rules:

- One mechanism per file. Do not edit the root `mechanisms.json` or `index.json` by hand.
- Evidence remains in run/development directories; knowledge records store paths and SHA-256 only.
- Backend prose stays in `hgkda/skills/hgkda/references/backends/`; `backend.json` is the
  machine contract. Do not duplicate capability facts in prose.
- A normative rule that applies to specific backends declares `Backends: nvidia, dcu`
  (or `Backends: dcu`) on its own line; the generated index exposes it through
  `applies_to.backends` and `kda_wiki_search(backend=...)`.
- Backend-specific mechanism records set `"backends": ["dcu"]` and start as `draft`
  until a source-bound capture and formal evaluation exist.
- `mechanisms/legacy/mechanisms.json` preserves the pre-migration bytes; see
  `migration-manifest.json`.
- Statuses: `draft`, `validated`, `historically_observed`, `observed_failure`, `deprecated`.
  Keep failures and deprecations; use `superseded_by` rather than deleting history.

Build and verify:

```bash
cd hgkda
PYTHONPATH=src python3 -m hgkda.knowledge_build
PYTHONPATH=src python3 -m hgkda.knowledge_build --check
```

Retrieval:

- `hgkda.context.knowledge(operator)` selects exact operator records first, then records
  explicitly marked `transferable_by_type`, and includes normative documents.
- The MCP plugin exposes the index through `kda_wiki_search` and `kda://wiki/...` resources.
  Search filters metadata first, then scans at most 64 KiB of each candidate body with
  whole-token matching (prefix for 3+ characters) and a small alias map (`ub`/`mte`/`ptr`).
  Results report `matched_in` and a bounded snippet, rank `validated` above
  `observed_failure` and `historically_observed`, and support `offset` paging.

Validation:

- `knowledge_build --check` rejects invalid status values, malformed `source_sha256`,
  dangling `supersedes`/`superseded_by`, incomplete `mechanisms/order.json`, filename/id
  mismatches, type-directory mismatches, malformed evidence entries, and broken generated
  Markdown links. It also fails when generated files are stale.

# Development and research

The November 2026 presentation phase is complete. Current engineering work covers
repository organization, English source/comments/runtime text, and maintainable
documentation. Documentation can be English or bilingual English/Chinese.

## Directory map

| Directory | Contents |
| --- | --- |
| `tests/hgkda/` | Offline package, runtime, identity, and distribution tests |
| `tests/` | Remaining research-tool regression checks |
| `tools/maintenance/` | Repository inventory, integrity, and maintenance checks |
| `tools/backends/`, `tools/operators/` | Internal reference-building and operator support |
| `data/` | Current and archived specification/metric spreadsheets |
| `runbooks/` | Host, container, device, and evaluation procedures |
| `manifests/` | Source identities, relocation maps, and maintenance inventories |
| `dependencies/` | Pinned third-party snapshots; preserve upstream contents |

See the [tool index](tools/README.md) for entry points.

## Software workflow

Run from the repository root:

```sh
python -m pip install ./hgkda
python -m unittest discover -s development/tests/hgkda -v
python -m unittest discover -s development/tests -p 'test_*.py' -v
python -m development.tools.maintenance.audit_language
python -m development.tools.maintenance.verify_layout --repository . --output /path/new-layout-audit.json
python -m hgkda.runtime --help
```

Software tests are independent of device acceptance and normal skill calls.
NPU experiments require the configured Linux environment; see the
[910B runbook](runbooks/910b-testing.md). The runtime must not import or require this
directory. `tests/hgkda/test_public_distribution.py` checks isolated distribution.

## Results and entry points

- [Operator index](../operators/index.json): 26/30 main-line deliveries and nine
  earlier records, with separate noncompliant, strict historical, and independent versions.
- [Spreadsheet index](data/README.md).
- [Architecture](docs/architecture.md) and [language policy](docs/language-policy.md).

Research reports, frozen experiments, and presentation archives are intentionally
absent from this branch; their bytes remain available in the repository history on
`main`. Operator scores, evidence, and provenance stay with the deliveries under
`operators/<name>/`.

Resolve recorded relocations with `manifests/three-part-migration-20261111.json` and
`manifests/engineering-relocations-20261124.json`;
`python -m development.tools.maintenance.resolve_path --path <old-path>` verifies and
resolves recorded paths that still exist on this branch. Do not rewrite raw requests,
snapshots, or measured results to look current.

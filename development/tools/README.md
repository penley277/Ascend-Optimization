# Engineering tools

| Directory | Purpose | Entry points |
| --- | --- | --- |
| `maintenance/` | Layout, identity, language, and repository checks | `inventory.py`, `verify_layout.py`, `audit_language.py`, `resolve_path.py` |
| `backends/`, `operators/` | Optional native references and operator-specific checks | [Backend guide](backends/README.md) |

Research, trace, lineage, regression, and presentation tooling is absent from this
branch together with the result records it consumed. Operator scores and evidence
live with the deliveries in `operators/`.

Run module entry points from the repository root. Public device/model actions use
`python -m hgkda.runtime`; internal tools are not dependencies of installed users.
Offline tests use the standard library. Optional rendering/workbook dependencies
include Playwright/Edge, python-pptx, openpyxl, xlsxwriter, Pillow, and lxml;
install them only for the relevant internal workflow.

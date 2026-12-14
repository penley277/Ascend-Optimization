# scatter_add

> Generated from operators/index.json, manifest.json, and the mechanism index. Do not edit by hand.

- Status: `accepted`
- Accepted: `True`
- CANN score: `1.8918747719680011`
- Reference kind: `CANN_native_single_api`
- Formal cases: `18`
- Selected source: `operators/scatter_add/versions/independent_strict/retained/kernel.py`
- Source SHA-256: `72c4d40d831f72028f60e079ac9aae9cf921c33f32b515c2c042c43cc795d97e`
- Manifest match: `True`

## Mechanisms

- [scatter-scalarized-lowering](../mechanisms/scatter/scatter-scalarized-lowering.json) · `historically_observed` · Conflict-free writes remain slow, with per-element loops appearing after TTIR lowering
- [dcu-atomic-contention](../mechanisms/scatter/dcu-atomic-contention.json) · `draft` · A delivered Ascend scatter kernel is measured on DCU without re-deriving the write path; conflict-free and contended indices behave differently from the Ascend capture.

## Unknowns

Read each mechanism's constraints before applying it; missing evidence stays missing.


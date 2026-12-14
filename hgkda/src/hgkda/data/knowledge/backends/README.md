# Backend knowledge

`backend.json` is the machine-readable capability and environment contract for each
backend. The operational prose remains in the agent-facing skill references:

- `hgkda/skills/hgkda/references/backends/README.md`
- `hgkda/skills/hgkda/references/backends/ascend.md`
- `hgkda/skills/hgkda/references/backends/nvidia.md`
- `hgkda/skills/hgkda/references/backends/dcu.md`
- `hgkda/skills/hgkda/references/backends/template.md`

The split is intentional: `backend.json` is stable metadata used by retrieval and
validation, while the skill pages explain collection, IR semantics, references, and
evaluation boundaries. Do not duplicate capability facts in the prose; link here.

# Skill deployment and usage

The HG-KDA skill can be used from `hgkda/skills/hgkda/` in two ways:

- **Persistent omp plugin (recommended).** Package the skill as a local plugin and
  register it with omp. It is then available in later sessions by name.
- **Per-session load.** Pass the skill directory to omp with `--skill` for one run.

The installed skill is guidance only. The calling host supplies the model; the skill
does not generate candidates or collect evidence by itself.

## Prerequisites

- Python 3.10 or newer.
- The `hgkda` package installed from `hgkda/`:

  ```sh
  cd hgkda
  python -m pip install .
  python -m hgkda doctor
  ```

- omp 19 or newer for the plugin workflow. The commands below were verified with
  omp 19.4.7.
- Device-specific tools only when that backend is used: Ascend CANN/`msprof`,
  NVIDIA CUDA/`ncu`/`nsys`, or Hygon DCU DTK/`rocprof`/`rocprof-sys`, plus a pinned
  FlagGems workspace for upstream work.

Installing the skill does not install the device stack, a model client, KGS, or
FlagGems. Keep environments, caches, run directories, and credentials outside the
repository.

## Persistent omp plugin

### Directory layout

Create a plugin outside the repository. The skill payload is a copy so the plugin is
self-contained.

```text
hgkda-skill-plugin/
├── package.json
├── .claude-plugin/
│   └── plugin.json
└── skills/
    └── hgkda/
        ├── SKILL.md
        ├── agents/
        ├── references/
        └── scripts/
```

```sh
PLUGIN=/path/to/hgkda-skill-plugin
mkdir -p "$PLUGIN/.claude-plugin" "$PLUGIN/skills"
cp -a /path/to/Ascend-Optimization/hgkda/skills/hgkda "$PLUGIN/skills/hgkda"
```

### Required manifests

`package.json` must be at the plugin root. The `omp` field is required for omp to treat
the package as an omp plugin; without it `omp plugin doctor` reports "not an omp plugin"
and the skill is not exposed.

```json
{
  "name": "hgkda-skill",
  "version": "0.1.0",
  "private": true,
  "description": "HG-KDA operator diagnosis and optimization skill",
  "files": [".claude-plugin/plugin.json", "skills/"],
  "omp": {
    "extensions": []
  }
}
```

`.claude-plugin/plugin.json` describes the skill package:

```json
{
  "name": "hgkda-skill",
  "version": "0.1.0",
  "description": "HG-KDA operator diagnosis and optimization skill for Ascend NPU, NVIDIA GPU, and additional backends",
  "author": {"name": "HG-KDA"},
  "keywords": ["hgkda", "triton", "kernel", "performance", "nvidia", "ascend"]
}
```

### Install and verify

```sh
omp plugin install --scope user /path/to/hgkda-skill-plugin
omp plugin list
omp plugin doctor
```

`--scope user` makes the plugin available in later sessions. Use `--scope project` only
when the plugin path is valid for the project workspace.

Verify that omp loaded the skill. The skill body is exposed through tools, so do not
combine this check with `--no-tools`:

```sh
omp -p --skills hgkda --auto-approve --max-time 60 \
  "Use the loaded hgkda skill. Reply with its first Markdown heading."
```

Expected output starts with:

```text
# HG-KDA operator diagnosis and optimization
```

### Refresh after repository edits

A local plugin install links to the plugin directory; a new session reads the current
plugin contents. The skill payload is a copy, so refresh it after editing the
repository:

```sh
rm -rf /path/to/hgkda-skill-plugin/skills/hgkda
cp -a /path/to/Ascend-Optimization/hgkda/skills/hgkda \
  /path/to/hgkda-skill-plugin/skills/hgkda
```

Start a new omp session to pick up the refreshed files.

### Uninstall

```sh
omp plugin uninstall hgkda-skill
```

Because local installs use a link, deleting or moving the plugin source also breaks the
installed plugin. Uninstall before removing the source directory.

## Per-session load

To load the skill for one session without installing a plugin:

```sh
omp --skill /path/to/Ascend-Optimization/hgkda/skills/hgkda \
  -p "Use the hgkda skill to diagnose the current operator."
```

`--skill` loads a skill file or directory outside normal discovery and can be repeated.
The persistent plugin is preferred when the same skill is used repeatedly.

`--skills <glob>` filters discovered skills by name; it is not an installer. Use
`--skills hgkda` together with an installed plugin or an explicit `--skill` path.

## Usage

### First run

```sh
cd /path/to/Ascend-Optimization/hgkda
python -m pip install .
python -m hgkda doctor
```

Start omp in the project or workspace that owns the candidate, contract, and evidence:

```sh
omp --skills hgkda
```

Then describe the operator, backend, case, and deliverable. Examples:

```text
Use the hgkda skill. Diagnose expm1_ on Ascend with the frozen case and source SHA,
collect paired evidence, and propose one testable change.
```

```text
Use the hgkda skill. Select the NVIDIA backend, profile a complex FlagGems operator on
the local GPU, and preserve raw reports and source identity.
```

```text
Use the hgkda skill. Read the backend contract, add a new vendor template entry, and do
not relabel another backend's artifacts.
```

### Workflow inside the skill

1. Read [the backend contract](../skills/hgkda/references/backends/README.md) and choose
   exactly one backend.
2. Run the packaged `doctor`, then bind operator, input, source SHA, contract, reference,
   backend, and device.
3. Collect paired evidence and actual IR for that source. Keep raw artifacts.
4. Resolve the mechanism with the backend's instruction/source/timeline evidence.
5. Record a pre-change decision, make one mechanism change, review every path, and run
   the full formal contract plus supplementary checks.
6. Return full results to the host; accept, retain, or continue based on evidence.

The packaged CLI parsers currently target Ascend `msprof` formats. NVIDIA, Hygon DCU,
and new backends use their own collectors and must follow the normalized evidence
contract; do not feed `ncu`/`nsys` or `rocprof` exports into Ascend parsers. See
[Ascend](../skills/hgkda/references/backends/ascend.md),
[NVIDIA](../skills/hgkda/references/backends/nvidia.md),
[Hygon DCU](../skills/hgkda/references/backends/dcu.md), and
[template](../skills/hgkda/references/backends/template.md).

## Caveats

### omp loading

- **`--no-tools` hides the skill body.** In omp 19.4.7, skill instructions are loaded
  through tools. `omp --skills hgkda --no-tools ...` filters the skill but does not
  provide its content to the model. Use tools for real work.
- **`--auto-approve` executes tools without prompts.** Use it only in a trusted
  workspace; review generated commands, candidate edits, and device actions.
- **The `omp` manifest is required.** A plugin with only `skills/` and a Claude manifest
  may install but not expose the skill. Add `"omp": {"extensions": []}` to
  `package.json`.
- **Local install is a link.** The plugin path must remain valid. Refresh the copied
  skill payload after repository edits.
- **Version differences.** Discovery and plugin behavior can change between omp
  releases. The verified workflow above uses omp 19.4.7; re-run `omp plugin doctor` and
  the load check after upgrading.

### Evidence and backend boundaries

- The skill is not an autonomous optimizer and does not replace host review. The model
  writes candidates; evidence, source SHA, and formal results remain separate.
- Use one backend per experiment and bind its device, tool versions, source, case, and
  reference provenance. Never mix candidate and reference from different vendors.
- The packaged `compare`, `hotspots`, `regions`, and `timeline` commands decode Ascend
  schemas. Do not relabel NVIDIA SASS, `nsys` lanes, CUDA artifacts, AMDGPU ISA, or
  `rocprof` lanes as Ascend simulator evidence.
- Profiler support is environment-specific. For example, Nsight Compute 2024.1 does not
  support RTX 5090 `sm_120`; record the unsupported capability and use an available
  evidence path instead of inventing counters.
- Preserve immutable raw reports and source snapshots. Missing evidence remains
  unknown; do not estimate it to satisfy a template.
- Device collection and evaluation use exclusive device access and configured locks.
  Do not restart shared services or containers.

### Repository hygiene

- Keep the plugin, virtual environments, run directories, caches, credentials, and
  profiler reports outside the repository.
- Do not commit a machine-specific plugin path or install state.
- Do not modify frozen third-party snapshots. Apply candidate patches in an explicit
  pinned external workspace.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `omp plugin install` rejects the directory | missing root `package.json` | add `package.json` with `name`, `version`, and `omp` |
| `plugin doctor` says "not an omp plugin" | `package.json` lacks the `omp` field | add `"omp": {"extensions": []}` and reinstall |
| Skill not available by name | plugin not installed or wrong skill name | run `omp plugin list`, then `omp --skills hgkda` |
| Skill loads but the model cannot see it | `--no-tools` disables skill content | run with tools enabled |
| Repository edits are not reflected | plugin payload is a copy | refresh `skills/hgkda` and start a new session |
| `ncu` reports "No kernels were profiled" | unsupported GPU/tool combination or launch filter | record the failure; use `nsys`/CUDA events or another declared capability |
| `compare` rejects imported NVIDIA evidence | Ascend-only packaged parser | keep NVIDIA evidence separate and follow the backend contract |

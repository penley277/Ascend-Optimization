# New backend template

Copy this page to `<vendor>.md` and replace every field. A backend that cannot fill a
field must declare the capability unsupported; it must not invent a substitute.

## Declaration

| Item | Value |
| --- | --- |
| Device family | `<vendor and architecture>` |
| Paired profiling | `<collector and raw artifact>` |
| Instruction/source | `<SASS/ISA/IR plus source correlation>` |
| Timeline | `<trace collector and lane model>` |
| Simulator | `<collector or not supported>` |
| Compiled IR | `<IR kinds>` |
| Reference | `<vendor libraries or frameworks, reference-only>` |
| Formal evaluation | `<service or pinned native contract>` |
| Upstream FlagGems | `<packaged adapter or native commands>` |

## Identity

Record operator, input case, source SHA, contract, reference provenance, device,
toolchain versions, driver/runtime versions, backend name, and clock state. State the
scope of every measurement and the exact collection commands.

## Collection

Describe the collector entry point, exclusive-device rules, output directory, raw file
formats, and failure modes. Keep raw reports immutable. Do not start shared services or
change device clocks without authorization.

## Evidence mapping

| Normalized evidence | Raw source | Adapter/command |
| --- | --- | --- |
| Paired | `<file>` | `<adapter>` |
| Instruction listing | `<file>` | `<adapter>` |
| Timeline | `<file>` | `<adapter>` |
| Compiled IR | `<file>` | `<adapter>` |
| Roofline | `<file>` | `<adapter>` |
| Evaluation | `<file>` | `<adapter>` |

State which fields are absent and why. Sampled or replayed values must be labeled and
must not become formal timing.

## Analysis semantics

Define pipeline/unit names, wait tokens, PC/source fields, clock unit, grouping policy,
and which intervals may overlap. Define what idle means and what it does not prove. If
the backend has no instruction timeline, say so and use its native source/stall evidence.

## Formal evaluation

Bind the formal evaluator to the same source and contract. List correctness, special
value, layout, in-place, and performance checks separately. Define when a result is
complete and when it is unknown. Keep native benchmark scores separate from any external
acceptance service.

## Artifacts

```text
<run>/<backend>/<case>/<side>/
  identity.json
  raw/...
  normalized/...
```

Keep SHA-256 for every raw and normalized file. Never overwrite a failed collection or a
frozen result.

## Conformance gate

- Raw fixture exists for every declared capability.
- Normalized fixture validates against the shared schema.
- Unsupported capabilities fail explicitly.
- Core analyzers run without importing the vendor adapter.
- Existing backends and frozen evidence are unchanged.
- The skill, capability matrix, and command boundary are updated.

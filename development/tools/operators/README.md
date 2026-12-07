# Operator-specific support

Generic analysis/runtime lives in `hgkda/src/hgkda/`. This directory holds targeted
checks and native reference adapters, not separate per-operator optimization controllers.

| Directory | Purpose |
| --- | --- |
| `negative_/` | Actual cached Triton artifacts and dynamic inputs |
| `uniform/` | Native composed Uniform+Clamp reference builder |
| `expm1_/` | Official precision modes and small-value qualification |

Checks are separate from full KGS acceptance. Run NPU actions only in the matching
Linux/CANN environment on allocated project devices. Public CLI actions are listed
by `python -m hgkda.runtime --help`. CC/DeepSeek owns future candidate and
launch-wrapper changes.

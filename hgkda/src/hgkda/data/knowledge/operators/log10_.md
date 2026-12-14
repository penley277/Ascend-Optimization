# log10_

> Generated from operators/index.json, manifest.json, and the mechanism index. Do not edit by hand.

- Status: `accepted`
- Accepted: `True`
- CANN score: `0.9409112764624419`
- Reference kind: `CANN_native_single_api`
- Formal cases: `36`
- Selected source: `operators/log10_/versions/independent_strict/retained/kernel.py`
- Source SHA-256: `d5ba772425b156c2f9377b8c07ceb338c5045024f81169042d76690645c5f049`
- Manifest match: `True`

## Mechanisms

- [log10-regions-wait-transfer](../mechanisms/pointwise/log10-regions-wait-transfer.json) · `observed_failure` · For the large FP16 input, adjacent double-block prefetch reduced Vector idle and MTE3 waits, but device-task latency rose from 39.26 to 49.64 us and the full score fell from 0.9152
- [log10-layout-and-streaming](../mechanisms/pointwise/log10-layout-and-streaming.json) · `historically_observed` · The fixed FlagGems starter falls back to PyTorch on non-CUDA devices and uses contiguous/copy_ for strided paths; the historical strict-Triton version passed all 36 formal cases an
- [dcu-launch-and-wavefront](../mechanisms/pointwise/dcu-launch-and-wavefront.json) · `draft` · A delivered Ascend pointwise kernel is copied to a DCU run; its stream bridge, launcher ABI, and 40-program/32768-element geometry execute poorly before any target measurement.

## Unknowns

Read each mechanism's constraints before applying it; missing evidence stays missing.


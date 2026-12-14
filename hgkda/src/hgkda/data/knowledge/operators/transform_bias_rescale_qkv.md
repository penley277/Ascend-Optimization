# transform_bias_rescale_qkv

> Generated from operators/index.json, manifest.json, and the mechanism index. Do not edit by hand.

- Status: `accepted`
- Accepted: `True`
- CANN score: `0.941332756642375`
- Reference kind: `CANN_native_single_api`
- Formal cases: `21`
- Selected source: `operators/transform_bias_rescale_qkv/versions/independent_strict/retained/kernel.py`
- Source SHA-256: `e6510dd6b1aa67096ca1bcfdcc9650bfe49cbe9e187cc9f799e1917754b466af`
- Manifest match: `True`

## Mechanisms

- [qkv-layout-precision](../mechanisms/fused_pointwise/qkv-layout-precision.json) · `historically_observed` · Flat indexing produces scattered read/write loops and many output instructions
- [dcu-lds-and-matrix-layout](../mechanisms/fused_pointwise/dcu-lds-and-matrix-layout.json) · `draft` · A delivered Ascend fused QKV kernel is copied to DCU; its Cube/UB reuse direction and tile constants do not describe wavefront-level LDS or MFMA use.

## Unknowns

Read each mechanism's constraints before applying it; missing evidence stays missing.


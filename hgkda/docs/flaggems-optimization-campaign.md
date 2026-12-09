# FlagGems full-operator optimization campaign

This document defines how to work toward "all FlagGems operators" without claiming
that every operator has already been optimized. The current delivered results cover
seven operators; the rest is a staged campaign.

## Inventory

The frozen FlagGems snapshot contains:

| Item | Count |
| --- | ---: |
| Operator entries in `conf/operators.yaml` | 1599 |
| Operator source files in `src/flag_gems/ops/` | 913 |
| Accuracy test files in `tests/` | 998 |
| Benchmark files in `benchmark/` | 980 |
| Stable entries | 356 |
| Beta entries | 243 |
| Alpha entries | 1000 |
| Stable entries with test + benchmark + op file | 153 |

Many entries are `_out`, in-place, alias, or functional variants that reuse a base
kernel. The full inventory is available as
[flaggems-operator-inventory.csv](assets/flaggems-operator-inventory.csv), with
`has_test`, `has_benchmark`, and `has_op_file` flags.

## Why this is a campaign, not one patch

- A single operator change must pass its accuracy suite, preserve dtypes/strides/
  in-place semantics, and improve a measured baseline. The seven delivered operators
  already required separate kernels or launch heuristics.
- 675 entries have no exact `tests/test_<id>.py` file and 692 have no exact benchmark
  file. Alpha entries are especially incomplete; many cannot be accepted without new
  contracts.
- Pointwise, reduction, scan, sort, indexing, GEMM, attention, and quantization classes
  need different evidence and optimization strategies. A blanket edit would mix
  mechanisms and hide regressions.
- The local Nsight Compute 2026.3 supports sm_120 and is used for screening
  counters; accepted timings remain CUDA-event medians. The older 2024.1 install
  cannot profile this device.

## Campaign phases

### Phase 0 — inventory and screening

1. Filter the inventory to entries with a test, a benchmark, and an op file.
2. Run the existing scheduler on a small batch:

   ```sh
   cd /path/to/FlagGems
   PYTHONPATH=src python tools/run_tests.py \
     --ops "softmax,log_softmax,layer_norm,group_norm,cumsum,cumprod,argsort,scatter_add" \
     --quick --gpus 0 --output-dir /path/to/new-output
   ```

3. Preserve `accuracy_result.json`, `performance_result.json`, and raw logs.
4. Rank failures and losses by `-log(speedup)` and by absolute latency; include small
   and largest inputs instead of only the most expensive case.

### Phase 1 — stable shared kernels

Start with the 153 stable entries that have a test, benchmark, and op file. Group them
by shared implementation or operator class, because one kernel change can cover several
`_out`/in-place/alias entries.

Suggested order:

1. Reduction/normalization: `softmax`, `log_softmax`, `layer_norm`, `group_norm`,
   `batch_norm`, `rms_norm` variants.
2. Scan/sort/selection: `cumsum`, `cumprod`, `cummax`, `cummin`, `topk`, `sort`,
   `argsort`, `unique`.
3. Indexing/scatter: `scatter_add`, `index`, `index_select`, `index_put`, `embedding`,
   `embedding_bag`.
4. GEMM/attention/convolution: `matmul`, `bmm`, `attention`, `conv2d`, pooling.
5. Pointwise and dispatch-heavy paths: launch wrappers, pointwise codegen, common
   metadata caches.

### Phase 2 — beta entries

Apply the same gates to beta entries with tests. Do not inherit a stable acceptance
record; each source change gets a new identity and a fresh evaluation.

### Phase 3 — alpha entries

Alpha entries need an explicit contract before performance work. If a test or benchmark
is missing, record the operator as `not_evaluable`; do not invent a case or a score.

### Phase 4 — variants

After a base kernel is accepted, validate `_out`, in-place, alias, and functional
variants against the same source identity. They may reuse the base kernel, but their
semantics and tests remain separate.

## Acceptance gates

Every candidate must satisfy:

- The operator's accuracy suite passes, including special values, dtypes, layouts,
  in-place/out identity, and noncontiguous paths where applicable.
- The candidate is measured against the original source in the same process, input,
  dtype, device, and clock state.
- The change is one testable mechanism; the before/after row is preserved.
- No existing accepted operator regresses.
- The source SHA, raw benchmark, test log, and patch are retained.
- Profiler claims match the available evidence. If `ncu` cannot profile the device,
  say so and use CUDA-event/native measurements.

## Delivered so far

| Operator | Mechanism | Geomean vs original | Correctness |
| --- | --- | ---: | --- |
| `topk` | packed-key stage-1/stage-2 `tl.topk` | 9.40x | 61 passed / 10 skipped |
| `log_softmax` | row-block launch heuristic | 1.12x | 36 passed |
| `layer_norm` | multi-row threshold extended to `N<=256` | 1.07x | 123 passed |
| `batch_norm` | inference elementwise fast path for `B*S>=16384` | 1.30x | 10 passed |
| `index_select` | contiguous direct-offset gather; no `dim_compress`/permute copies | 4.31x | 1 passed |
| `sort` | stable bitonic small-row path (N<=4096); radix for larger rows | 11.62x | 256 passed |
| `conv2d` | NHWC transform + existing implicit-GEMM kernel; fallback for groups/dilation/noncontiguous | 3.00x | 1 passed + edge checks |

See [optimization results](optimization-results.md) for the chart and per-case table.

## Current screening observations

These are candidates, not accepted optimizations:

- Attention launch fix: on Triton 3.8, `_attn_fwd` through LibEntry failed on its second invocation because the cache hit dropped constexpr arguments; launching through the LibTuner now succeeds. This is a correctness fix, not a speedup claim.
- `scatter_add` is about 0.80-1.00x PyTorch on the tested fp16/bf16 large-index cases;
  fp32 is close to PyTorch. Nsight Compute 2026.3 on the fp16 large case reports
  577.8 us, 94.8% achieved occupancy, 54.9% memory throughput, and 74% MIO-throttle
  stalls; the kernel is atomic/memory-pipeline bound, so a small block-size change
  is not enough to claim an optimization.
- `cumsum` and `cumprod` are already faster than PyTorch on large multidimensional
  cases; the 1D fp32 case is about 0.82x. Nsight Compute reports 4.54/1.95/5.92 us
  for block-sum/root-scan/block-scan with 0.25/0.00/0.50 waves per SM; smaller tile
  and cap sweeps produced no measurable gain in the tested configuration.
- `softmax` is at or above PyTorch for large reduction sizes; the small-N block-row
  prototype only helped bf16 slightly and regressed larger N, so it was not accepted.
- `group_norm` and `argsort` are already well above PyTorch on the tested cases.

## Status policy

Do not mark the campaign complete because a batch passed. Report each batch with its
scope, source identities, before/after data, and remaining `not_evaluable` entries.
"All operators" means the phased backlog is exhausted with evidence, not that every
entry was edited blindly.

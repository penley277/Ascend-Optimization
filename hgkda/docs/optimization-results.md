# FlagGems optimization results on RTX 5090

Environment: NVIDIA GeForce RTX 5090 (sm_120, 170 SMs), driver 580.173.02,
CUDA 13.0, PyTorch 2.14.1+cu130, Triton 3.8.0. Timing uses CUDA-event medians
(`triton.testing.do_bench`, 10 warmup / 20 rep). Nsight Compute 2026.3 supports
sm_120 and is used for screening counters; accepted numbers remain event-based.
The older 2024.1 installation does not profile this device.

![FlagGems optimization summary](assets/optimization-summary.svg)

## Geometric mean by operator

| Operator | Cases | vs original FlagGems | vs PyTorch (final) |
| --- | ---: | ---: | ---: |
| `topk` | 4 | **9.40×** | 1.53× |
| `log_softmax` | 15 | **1.12×** | 1.20× |
| `layer_norm` | 9 | **1.07×** | 1.19× |
| `batch_norm` | 15 | **1.30×** | 1.92× |
| `index_select` | 18 | **4.31×** | 1.26× |
| `sort` | 10 | **11.62×** | 0.77× |
| `conv2d` | 5 | **3.00×** | 0.93× |

The baseline is the original FlagGems source; `vs PyTorch` is measured in the same
process and on the same input. `sort` and `topk` include the largest improvements;
`index_select` and `batch_norm` improve mainly by removing layout copies or
under-parallelized inference loops; `log_softmax` and `layer_norm` are narrower but
still improve over the original FlagGems. `sort` is still below PyTorch for the
largest rows.

## Selected cases

| Operator | Case | k | dtype | Baseline ms | Final ms | vs baseline | vs PyTorch |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: |
| `topk` | (64, 8192) | 128 | float16 | 0.1147 | 0.0102 | **11.20×** | 5.17× |
| `topk` | (128, 32768) | 256 | float16 | 0.9810 | 0.0758 | **12.95×** | 1.09× |
| `topk` | (10000, 256) | 5 | float16 | 0.0547 | 0.0192 | **2.85×** | 3.41× |
| `topk` | (4, 65536) | 256 | float16 | 3.7222 | 0.1966 | **18.93×** | 0.29× |
| `log_softmax` | (4096, 256) | - | float16 | 0.0082 | 0.0074 | **1.11×** | 1.11× |
| `log_softmax` | (4096, 256) | - | float32 | 0.0102 | 0.0082 | **1.25×** | 0.90× |
| `log_softmax` | (4096, 256) | - | bfloat16 | 0.0082 | 0.0061 | **1.33×** | 1.21× |
| `log_softmax` | (4096, 4096) | - | float16 | 0.0644 | 0.0539 | **1.19×** | 1.08× |
| `log_softmax` | (4096, 4096) | - | float32 | 0.1441 | 0.1057 | **1.36×** | 0.85× |
| `log_softmax` | (4096, 4096) | - | bfloat16 | 0.0635 | 0.0532 | **1.19×** | 1.09× |
| `layer_norm` | (4096, 256) | - | float16 | 0.0082 | 0.0062 | **1.31×** | 1.19× |
| `layer_norm` | (4096, 256) | - | float32 | 0.0088 | 0.0082 | **1.07×** | 1.25× |
| `layer_norm` | (4096, 256) | - | bfloat16 | 0.0082 | 0.0067 | **1.22×** | 1.32× |
| `batch_norm` | (20, 6, 65536) | - | float16 | 0.0840 | 0.0205 | **4.09×** | 3.29× |
| `batch_norm` | (20, 6, 65536) | - | bfloat16 | 0.0819 | 0.0212 | **3.87×** | 3.19× |
| `batch_norm` | (20, 6, 65536) | - | float32 | 0.1331 | 0.0451 | **2.95×** | 1.59× |
| `index_select` | (4096, 4096), dim 0 | - | float32 | 0.3140 | 0.0451 | **6.97×** | 1.16× |
| `index_select` | (4096, 4096), dim 1 | - | float32 | 0.1529 | 0.0873 | **1.75×** | 1.13× |
| `index_select` | (8192, 1024), dim 0 | - | float16 | 0.1486 | 0.0124 | **11.97×** | 1.00× |
| `sort` | (4096, 256) | - | float16 | 2.1386 | 0.0266 | **80.33×** | 1.88× |
| `sort` | (4096, 256) | - | float32 | 4.2076 | 0.0266 | **158.42×** | 2.88× |
| `sort` | (1024, 2048) | - | float32 | 0.5864 | 0.1474 | **3.98×** | 0.45× |
| `conv2d` | (8, 256, 32, 32), 256×3×3 | - | float16 | 0.2868 | 0.0812 | **3.53×** | 1.03× |
| `conv2d` | (32, 64, 128, 128), 64×3×3, stride 2 | - | float32 | 1.9533 | 0.4014 | **4.87×** | 0.85× |
| `conv2d` | (32, 64, 128, 128), 64×3×3 | - | float16 | 1.8934 | 0.3799 | **4.98×** | 1.11× |

## What changed

- `topk`: replaced the O(k) per-chunk `tl.max`/`tl.argmin` selection with packed-key
  stage-1/stage-2 `tl.topk`; guarded by dtype, shape, candidate count, and device.
- `log_softmax`: replaced the fixed `BLOCK_M=8`, `BLOCK_N=256`, 8-warp row kernel
  launch with a row-block heuristic: `BLOCK_M=4` for `N<=512`, `BLOCK_M=1` for
  `N>=4096`, and the previous launch for the middle range.
- `layer_norm`: extended the multi-row persistent path from `N<=128` to `N<=256`,
  using `TILE_M=4` for the common `N=256` shape.
- `batch_norm`: added an inference-only elementwise kernel over feature and flattened
  batch/spatial tiles when `B*S>=16384`; training and small inference keep the
  original per-feature loop kernel.
- `index_select`: for contiguous input, gather directly into the output layout from
  flattened outer/select/inner offsets; this removes the `dim_compress` copy and the
  final `permute().contiguous()` copy. Noncontiguous input keeps the original path.
- `sort`: for rows up to 4096 elements and 8/16/32-bit dtypes, use a stable bitonic
  kernel on sortable unsigned keys with an index tie-break. Larger rows, 64-bit dtypes,
  and bool keep the existing radix sort. The small-row path is 80-158× over the original
  for 2-D `N=256` cases and remains below PyTorch for the largest rows.
- `conv2d`: for groups=1, dilation=1, contiguous, and outputs ≥1M elements, transpose
  NCHW→NHWC and weight→[KH,KW,C,OC] with Triton kernels, reuse the implicit-GEMM kernel
  with NHWC strides, then transpose the result back. Groups, dilation, noncontiguous,
  and small outputs keep the original path.
- `scaled_dot_product_attention`: launch `_attn_fwd` through its LibTuner instead of the
  LibEntry cache wrapper. On Triton 3.8 the cache hit dropped constexpr arguments and
  the second invocation failed in the CUDA launcher. This is a correctness/startup fix,
  not a speedup claim.

## Correctness

- `topk`: `tests/test_topk.py` — 61 passed, 10 skipped.
- `log_softmax`: `tests/test_log_softmax.py` — 36 passed.
- `layer_norm`: `tests/test_layer_norm.py` — 123 passed.
- `batch_norm`: `tests/test_batch_norm.py` — 10 passed; direct checks cover training
  and inference, noncontiguous input, and no-affine input.
- `index_select`: `tests/test_index_select.py` — 1 passed; direct checks cover
  dim 0/1/2, 2-D/3-D/4-D, fp16/fp32/bfloat16, noncontiguous input, and empty index.
- `sort`: `tests/test_sort.py` — 256 passed; direct checks cover fp16/bf16/fp32,
  int8/int16, `N=128..2048`, ascending/descending, and stable-index equality.
- `conv2d`: `tests/test_conv2d.py` — 1 passed; direct checks cover groups, dilation,
  noncontiguous input, no bias, stride/padding, and backward.
- `scaled_dot_product_attention`: forward/backward tests — 2 passed; four repeated
  forward calls and repeated causal calls succeed.

## Artifact files

- [optimization-summary.svg](assets/optimization-summary.svg)
- [optimization-summary.png](assets/optimization-summary.png)
- [optimization-summary.csv](assets/optimization-summary.csv)
- [optimization-results.pptx](assets/optimization-results.pptx)

The raw run records, before/after JSONL, patches, and test logs are retained with the
NVIDIA run workspace, outside the repository.

For the full 1599-entry operator inventory, phase ordering, acceptance gates, and
current screening backlog, see the
[FlagGems optimization campaign](flaggems-optimization-campaign.md).

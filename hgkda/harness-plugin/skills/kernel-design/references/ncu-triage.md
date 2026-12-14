# NVIDIA NCU triage: from one capture to one testable change

Read this on an NVIDIA backend when the bottleneck is not already established by
source-bound evidence for the current candidate. The goal is not a pretty report;
it is to choose the next single change, and to know which claim the next capture
must confirm or refute. Formal scores still come only from the pinned harness.

## 0. Confirm the profiler can see this GPU

- `ncu --list-chips` must include the current chip (for RTX 5090 / sm_120 that is
  `gb202` / `gb20b`). An older CUDA-bundled Nsight Compute reports
  `Profiling is not supported on device 0`; use a newer installation, for example
  `/usr/local/NVIDIA-Nsight-Compute-2026.3/ncu`.
- The device interpreter is `device_python` in the run's `config.json`, not
  whatever `python` happens to be active. Keep `CUDA_VISIBLE_DEVICES` as the run
  has it.
- Do not report durations measured under `ncu` as operator latency. ncu replays
  launches; the formal full-call time comes from the harness.

## 1. Write a one-call driver

Profiling needs one launch with representative inputs. Use the contract's largest
timing case, then a small case when host overhead is suspected.

```python
# /tmp/profile_rms.py
import importlib.util, torch
spec = importlib.util.spec_from_file_location("cand", "/path/to/workspace/candidate.py")
cand = importlib.util.module_from_spec(spec); spec.loader.exec_module(cand)

x = torch.randn(32768, 4096, device="cuda", dtype=torch.float16)
w = torch.randn(4096, device="cuda", dtype=torch.float16)
for _ in range(2):            # JIT compile outside the profiled launch
    cand.rms_norm(x, w)
torch.cuda.synchronize()
cand.rms_norm(x, w)           # the launch ncu replays
torch.cuda.synchronize()
```

Do not put a timing loop in the driver: ncu would net only one launch, and the
loop would distort what you think you measured.

## 2. Capture

The bundled helper runs ncu with the triage metric set, writes `facts.json`, and
routes it through the packaged map:

```bash
<device_python> <skill>/scripts/ncu_triage.py \
  --driver /tmp/profile_rms.py \
  --kernel regex:_scale_kernel \
  --python <device_python> \
  --ncu /usr/local/NVIDIA-Nsight-Compute-2026.3/ncu \
  --out <run>/workspace/probes/ncu-r2 \
  --distribution <distribution root from kda_doctor>
```

Notes:

- `--clock-control none --cache-control none` is the default here so the numbers
  describe system-representative behavior. Keep settings identical when comparing
  two candidates. For SOL-vs-roof comparisons the default locked-clock capture is
  also defensible, but say which one you used.
- Profile each kernel separately. A multi-kernel candidate (stats + scale) needs
  one capture per kernel; the filter selects one launch.
- If the launch is tiny and dominated by host work, ncu is the wrong tool: use
  `nsys` (or `torch.profiler`) and pass the wall time as `--nsys-ms` so Decision 0
  can compare it with the kernel duration.

## 3. Route Decisions 0-2

`triage.json` returns exactly one of:

| status | meaning |
| --- | --- |
| `recollect` | collection is suspect; fix it before reading anything |
| `route` | one decision owns the next investigation |
| `needs_evidence` | a required metric is missing; collect it, do not guess |
| `ambiguous` | top-level throughputs are close; use occupancy vs utilization |
| `stop` | near architectural limit for this algorithm (decision-7) |

Thresholds are heuristics, not laws: low `< 60%`, high `>= 80%`, issue-starved
`< 20%`, occupancy-low `< 60%`, dispatch/idle `>= 10%`, duration ratio outside
`0.5..2.0` is suspect.

## 4. Finish Decisions 3-7 from the counters

The packaged router stops at the branch; the source-level decision is yours.

| Decision | Look at | Typical Triton change |
| --- | --- | --- |
| 3 latency | issue/cycle, eligible warps, stall reasons, bytes in flight | more warps or ILP, prefetch the next tile, fewer barriers, avoid a serial dependency chain |
| 4 compute | `sm__pipe_*` activity, SASS opcode mix | remove special-function or conversion pressure, keep tensor-core paths tensor-core, restructure the inner math |
| 5 memory | sectors/request, bytes/sector, L1TEX wavefronts, L2 hit rate, spills, atomics | coalesce and vectorize (128-bit), remove a redundant pass over the input, widen stores, change cache policy, remap shared-memory indexing |
| 6 source | top lines by absolute stall or excess-sector counts | localize to the few lines that actually carry the cost, then change one |
| 7 near limit | dominant tier near ~80% of peak, SM max/avg imbalance | stop micro-tuning this design; change algorithm, tiling strategy, or decomposition |

For source lines, capture once with `--set full` (or `--section SourceCounters`)
and inspect `ncu --import report.ncu-rep --page source`. Line-level samples are
attribution, not proof of cause; confirm with the mechanism counter and duration.

## 5. Write the decision before editing

Record the capture as evidence, not as a score:

```text
kda_record(kind="decision", ...,
  evidence=[{"path": "<run>/workspace/probes/ncu-r2/facts.json",
             "category": "probe", "role": "disambiguation",
             "finding": "scale kernel: memory 82% SOL, compute 9%, issue 22%, waves 12,
                         bytes/sector 100%, L2 hit 35%"}],
  hypothesis="the second pass over X is the limiter; fusing stats and scale removes it",
  change="single kernel, load the row once into registers, store once",
  expected="DRAM read volume drops ~2x; duration falls; memory SOL rises or stays",
  validation="re-run ncu on the new kernel, then preflight and formal evaluate")
```

Then change one mechanism, re-capture, and keep or revert by measured duration.
If the capture no longer has a diagnostic role after the change, say so instead of
citing the old numbers.

## 6. Guardrails

- Kernel duration is ground truth; a correct optimization can lower SOL percentages
  by doing less total work.
- One metric never establishes a cause. Duration + dominant limiter + source
  localization is the minimum chain.
- Do not sum overlapping queues, kernels, or streams into latency.
- Do not carry another backend's channels, tiles, or ideal numbers into an NVIDIA
  decision. ncu counters have no Ascend equivalent, and vice versa.
- A missing metric stays missing (`needs_evidence`), never estimated.

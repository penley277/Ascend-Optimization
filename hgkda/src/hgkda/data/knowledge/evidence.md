# Evidence layers

First verify source, contract, device, software environment, and collection scope.
Paired profiling compares actual candidate/reference device work for the same input.
Formal performance uses the active backend's full-call contract; profiling, simulator
time, and profiler replay are separate.

Movement counters use totals across valid samples. Pipeline activity and latency retain
per-core distributions. Missing, negative, or non-finite metrics remain invalid/unknown.
Average movement granularity equals total bytes divided by total counts. Ratios are
observations, not causes; differing program counts require scope inspection.

Hotspot rankings use cumulative instruction time, cycles, counts, or sampled profiler
metrics, then expand source regions. Source maps rely on compiler positions and actual IR
bound to the candidate. Overlapping pipelines or kernels cannot be summed into kernel
time. Visible idle intervals or profiler stalls do not by themselves establish a cause.

Roofline needs contract-matched work, traffic, timing, and reference bounds. Separate
same-environment microbenchmark envelopes from physical peaks, and interface traffic
from physical memory traffic. State missing inputs rather than substituting pipeline
activity or a modeled peak for measured utilization.

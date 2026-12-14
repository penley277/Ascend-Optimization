"""Ascend-only launch and stream paths must not become a native target baseline."""
import unittest

from hgkda.gate import inspect_portability

ASCEND_SOURCE = """
import torch
import torch_npu
import triton
from triton.backends.ascend import driver

@triton.jit
def k(x):
    pass

def run(A):
    stream = torch.npu.current_stream().npu_stream
    stream = torch_npu._C._npu_getCurrentRawStreamNoWait(0)
    compiled = k.warmup(A, grid=(1,))
    launcher = compiled.run
    if launcher.enable_msprof_register_tensor:
        return A
    launcher.launch((1,), 1, 1, stream, None, None)
    return A
"""

NATIVE_SOURCE = """
import torch
import triton
import triton.language as tl

@triton.jit
def k(x, BLOCK: tl.constexpr):
    offs = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
    tl.store(x + offs, tl.load(x + offs))

def run(A):
    stream = torch.cuda.current_stream()
    k[(1,)](A, BLOCK=1024)
    return A
"""

GUARDED_SOURCE = """
import torch
try:
    import torch_npu
except Exception:
    torch_npu = None
import triton
import triton.language as tl

@triton.jit
def k(x):
    pass

def run(A):
    stream = torch.cuda.current_stream()
    k[(1,)](A)
    return A
"""


class PortabilityTests(unittest.TestCase):
    def test_ascend_launcher_blocks_native_target(self):
        result = inspect_portability(ASCEND_SOURCE, "dcu")
        self.assertTrue(result["required"])
        kinds = {item["kind"] for item in result["findings"] if item["severity"] == "blocking"}
        self.assertIn("ascend_launcher_internal", kinds)
        self.assertIn("ascend_runtime", kinds)

    def test_target_native_source_passes(self):
        result = inspect_portability(NATIVE_SOURCE, "nvidia")
        self.assertFalse(result["required"])
        self.assertEqual(result["findings"], [])
        self.assertTrue(result["target_native"])

    def test_guarded_import_is_not_blocking(self):
        result = inspect_portability(GUARDED_SOURCE, "nvidia")
        self.assertFalse(result["required"])
        self.assertTrue(any(item["kind"] == "ascend_import" for item in result["findings"]))
        self.assertFalse(any(item["severity"] == "blocking" for item in result["findings"]))

    def test_ascend_target_is_not_screened(self):
        result = inspect_portability(ASCEND_SOURCE, "ascend")
        self.assertFalse(result["required"])
        self.assertEqual(result["findings"], [])


if __name__ == "__main__":
    unittest.main()

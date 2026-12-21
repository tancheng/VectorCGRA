"""
=========================================================================
yosys_synth.py
=========================================================================
Test helper: synthesizes a PyMTL3-translated SystemVerilog file with the
yosys-slang frontend, the same flow CI uses (.github/synth/synth.ys).
Skips the calling test when yosys or the slang plugin is unavailable.

Author : Cheng Tan
"""

import shutil
import subprocess

import pytest


def synth_with_yosys_slang(sv_file, top):
  yosys_bin = shutil.which("yosys")
  if yosys_bin is None:
    pytest.skip("yosys not found on PATH; Verilog translation succeeded.")
  probe = subprocess.run([yosys_bin, "-m", "slang", "-q", "-p", "help read_slang"],
                         capture_output = True, text = True)
  if probe.returncode != 0:
    pytest.skip("yosys-slang plugin not available; Verilog translation succeeded.")

  yosys_script = (
      f"read_slang -D SYNTHESIS --keep-hierarchy --compat=vcs "
      f"--ignore-assertions --top {top} {sv_file}; "
      f"setattr -unset init; "
      f"synth -top {top}; "
      f"stat"
  )
  res = subprocess.run([yosys_bin, "-m", "slang", "-p", yosys_script],
                       capture_output = True, text = True, check = True)
  assert "cells" in res.stdout
  return res.stdout

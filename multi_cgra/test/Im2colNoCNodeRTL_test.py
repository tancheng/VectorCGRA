"""
=========================================================================
Im2colNoCNodeRTL_test.py
=========================================================================
End-to-end Multi-CGRA + Im2colNoCNodeRTL tests (stride 1, stride 2,
--test-verilog, and Yosys synthesis).

Author : Cheng Tan
"""

import shutil
import subprocess

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..Im2colNoCNodeRTL import Im2colNoCNodeRTL
from ..MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.single.NahRTL import NahRTL
from ...lib.cmd_type import (CMD_COMPLETE, CMD_CONFIG, CMD_LAUNCH,
                             CMD_LOAD_REQUEST, CMD_LOAD_RESPONSE,
                             CMD_STORE_REQUEST)
from ...lib.messages import (mk_cgra_payload, mk_ctrl, mk_data,
                             mk_inter_cgra_pkt, mk_intra_cgra_pkt)
from ...lib.util.cgra.DataSPM import DataSPM
from ...lib.util.cgra.Tile import Tile
from ...lib.util.cgra.cgra_helper import configure_boundary_ports, get_links
from .MeshMultiCgraHeteroNode_test import send_cpu_pkts_and_wait


def reference_im2col(image, H, W, kH, kW, stride):
  Hout = (H - kH) // stride + 1
  Wout = (W - kW) // stride + 1
  out = []
  for ky in range(kH):
    for kx in range(kW):
      for oy in range(Hout):
        for ox in range(Wout):
          out.append(image[(oy * stride + ky) * W + (ox * stride + kx)])
  return out


def run_im2col_noc_e2e(image, H, W, kH, kW, log2_stride, cmdline_opts):
  cgra_rows, cgra_cols = 1, 2
  per_cgra_rows, per_cgra_cols = 2, 2
  accel_node_id = 1
  ctrl_mem_size = 16
  data_mem_size_per_bank = 32
  num_banks_per_cgra = 2
  data_mem_size_per_cgra = data_mem_size_per_bank * num_banks_per_cgra  # 64
  data_mem_size_global = data_mem_size_per_cgra * 2  # 128
  num_registers_per_reg_bank = 4

  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType     = mk_ctrl(4, 2, 8, 8, num_registers_per_reg_bank)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  FuList       = [AdderRTL, MemUnitRTL, NahRTL]

  controller2addr_map = {
      0: [0, data_mem_size_per_cgra - 1],
      1: [data_mem_size_per_cgra, data_mem_size_global - 1],
  }
  shape_map = {0: (per_cgra_rows, per_cgra_cols), 1: (0, 0)}

  tiles_2d = [[Tile(c, r, num_registers_per_reg_bank, ["add", "mem"])
               for c in range(per_cgra_cols)]
              for r in range(per_cgra_rows)]
  links = get_links(tiles_2d)
  tiles_flat = [t for row in tiles_2d for t in row]
  configure_boundary_ports(0, tiles_flat, cgra_rows, cgra_cols, shape_map)

  dut = MeshMultiCgraTemplateRTL(
      PayloadType,
      cgra_rows, cgra_cols,
      ctrl_mem_size, data_mem_size_global,
      data_mem_size_per_bank, num_banks_per_cgra,
      num_registers_per_reg_bank,
      4, 16, FlexibleFuRTL, FuList,
      controller2addr_map,
      {0: ctrl_mem_size},
      {0: [per_cgra_rows, per_cgra_cols]},
      {0: tiles_flat},
      {0: links},
      {0: DataSPM(per_cgra_rows + per_cgra_cols - 1,
                  per_cgra_rows + per_cgra_cols - 1)},
      mem_access_is_combinational = True,
      is_multi_cgra = True,
      id2node_factory = {accel_node_id: Im2colNoCNodeRTL},
  )

  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  CtrlPktType = mk_intra_cgra_pkt(cgra_cols, cgra_rows,
                                  per_cgra_rows * per_cgra_cols, PayloadType)
  src_base = 0
  dst_base = 32
  expected = reference_im2col(image, H, W, kH, kW, 1 << log2_stride)

  # Preload input image into CGRA 0 SPM, configure Im2col CSRs on Node 1, launch.
  pkts = []
  for i, px in enumerate(image):
    pkts.append(
        CtrlPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                    PayloadType(CMD_STORE_REQUEST, DataType(px, 1),
                                src_base + i, CtrlType(), 0, 0)))

  csrs = [
      (0, H),
      (1, W),
      (2, kH),
      (3, kW),
      (4, log2_stride),
      (5, src_base),
      (6, dst_base),
  ]
  for reg_addr, val in csrs:
    pkts.append(
        CtrlPktType(0, 0, 0, accel_node_id, 0, 0, 0, 0, 0, 0,
                    PayloadType(CMD_CONFIG, DataType(val, 1),
                                reg_addr, CtrlType(), 0, 0)))

  pkts.append(
      CtrlPktType(0, 0, 0, accel_node_id, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_LAUNCH, DataType(0, 0),
                              0, CtrlType(), 0, 0)))

  send_cpu_pkts_and_wait(dut, pkts, CMD_COMPLETE, 1, max_cycles = 600)

  # Read lowered im2col matrix back from CGRA 0 SPM.
  readback = [
      CtrlPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_LOAD_REQUEST, DataType(0, 0),
                              dst_base + i, CtrlType(), 0, 0))
      for i in range(len(expected))
  ]
  got = send_cpu_pkts_and_wait(dut, readback, CMD_LOAD_RESPONSE,
                               len(expected), max_cycles = 600)
  assert got == expected, f"Im2col mismatch:\n expected={expected}\n got     ={got}"


def test_im2col_noc_node_stride1_e2e(cmdline_opts):
  """3x3 image, 2x2 kernel, stride=1 -> 4x4 lowered matrix over NoC."""
  image = [1, 2, 3,
           4, 5, 6,
           7, 8, 9]
  run_im2col_noc_e2e(image, H = 3, W = 3, kH = 2, kW = 2, log2_stride = 0,
                     cmdline_opts = cmdline_opts)


def test_im2col_noc_node_stride2_e2e(cmdline_opts):
  """4x4 image, 2x2 kernel, stride=2 -> 4x4 lowered matrix over NoC."""
  image = list(range(1, 17))
  run_im2col_noc_e2e(image, H = 4, W = 4, kH = 2, kW = 2, log2_stride = 1,
                     cmdline_opts = cmdline_opts)


def test_im2col_noc_node_yosys_synth(tmp_path, cmdline_opts):
  """Translates Im2colNoCNodeRTL to Verilog and synthesizes with sv2v + Yosys."""
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType     = mk_ctrl(4, 2, 8, 8, 4)
  CtrlAddrType = mk_bits(4)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(2, 1, 4, 3, PayloadType)

  controller2addr_map = {0: [0, 63], 1: [64, 127]}
  idTo2d_map = {0: (0, 0), 1: (1, 0)}

  sv_file = tmp_path / "Im2colNoCNodeRTL_synth__pickled.v"
  dut = Im2colNoCNodeRTL(PktType, 1, 2, controller2addr_map, idTo2d_map)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "Im2colNoCNodeRTL_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())

  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"

  sv2v_bin  = shutil.which("sv2v")
  yosys_bin = shutil.which("yosys")
  if sv2v_bin is None or yosys_bin is None:
    pytest.skip("sv2v or yosys not found on PATH; Verilog translation succeeded.")

  v_file = tmp_path / "Im2colNoCNodeRTL_synth_sv2v.v"
  with open(v_file, "w") as out_f:
    subprocess.run([sv2v_bin, str(sv_file)], stdout = out_f, check = True)

  yosys_script = (
      f"read_verilog {v_file}; "
      f"hierarchy -check -top Im2colNoCNodeRTL_synth; "
      f"synth -top Im2colNoCNodeRTL_synth; "
      f"stat"
  )
  res = subprocess.run([yosys_bin, "-p", yosys_script],
                       capture_output = True, text = True, check = True)
  assert "cells" in res.stdout

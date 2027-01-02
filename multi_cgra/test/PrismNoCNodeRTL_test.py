"""
=========================================================================
PrismNoCNodeRTL_test.py
=========================================================================
End-to-end Multi-CGRA + PrismNoCNodeRTL tests over NoCAccelWrapperRTL:
  - W4A8 packed dot product (inline INT4/INT8 unpacker)
  - Multiplier-free 1.58-bit ternary accumulation
  - Signed 32-bit elementwise ReLU
  - Signed 32-bit gated Mul-ReLU
  - VerilogTranslationPass translatability check

Author : Cheng Tan
"""

from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL
from ..PrismNoCNodeRTL import (MODE_MUL_RELU, MODE_RELU_ACT,
                               MODE_TERNARY_ADD, MODE_W4A8_DOT,
                               PrismNoCNodeRTL)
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
from ...lib.util.common import NOC_NUM_VCS
from .MeshMultiCgraHeteroNode_test import send_cpu_pkts_and_wait


def pack_i8x4(vals):
  assert len(vals) == 4
  word = 0
  for i, v in enumerate(vals):
    word |= (v & 0xFF) << (8 * i)
  return word


def pack_i4x4(vals):
  assert len(vals) == 4
  word = 0
  for i, v in enumerate(vals):
    word |= (v & 0xF) << (4 * i)
  return word


def pack_tritx4(vals):
  assert len(vals) == 4
  enc = {0: 0, 1: 1, -1: 3}
  word = 0
  for i, v in enumerate(vals):
    word |= enc[v] << (2 * i)
  return word


def u32(v):
  return v & 0xFFFFFFFF


def run_prism_noc_e2e(mode, words_a, words_b, expected, cmdline_opts):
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
      id2node_factory = {accel_node_id: PrismNoCNodeRTL},
  )

  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  CtrlPktType = mk_intra_cgra_pkt(cgra_cols, cgra_rows,
                                  per_cgra_rows * per_cgra_cols, PayloadType)
  src_a_base = 0
  src_b_base = 16
  dst_base   = 32

  pkts = []
  for i, w in enumerate(words_a):
    pkts.append(
        CtrlPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                    PayloadType(CMD_STORE_REQUEST, DataType(u32(w), 1),
                                src_a_base + i, CtrlType(), 0, 0)))
  for i, w in enumerate(words_b):
    pkts.append(
        CtrlPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                    PayloadType(CMD_STORE_REQUEST, DataType(u32(w), 1),
                                src_b_base + i, CtrlType(), 0, 0)))

  csrs = [
      (0, mode),
      (1, len(words_a)),
      (2, src_a_base),
      (3, src_b_base),
      (4, dst_base),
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

  readback = [
      CtrlPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_LOAD_REQUEST, DataType(0, 0),
                              dst_base + i, CtrlType(), 0, 0))
      for i in range(len(expected))
  ]
  got = send_cpu_pkts_and_wait(dut, readback, CMD_LOAD_RESPONSE,
                               len(expected), max_cycles = 600)
  want = [u32(v) for v in expected]
  assert got == want, f"PrismNoCNodeRTL mismatch:\n want={want}\n got ={got}"


def test_prism_noc_node_w4a8_dot_e2e(cmdline_opts):
  """Packed 4x INT8 activations dot 4x INT4 weights over 3 beats (12 MACs)."""
  acts = [[-128, 127, -5, 10], [3, -4, 7, -8], [12, 0, -1, 64]]
  wgts = [[-8, 7, -1, 2], [3, -3, 4, -5], [-2, 7, -8, 1]]
  expected = [sum(a * w for av, wv in zip(acts, wgts) for a, w in zip(av, wv))]
  run_prism_noc_e2e(MODE_W4A8_DOT,
                    [pack_i8x4(v) for v in acts],
                    [pack_i4x4(v) for v in wgts],
                    expected, cmdline_opts)


def test_prism_noc_node_ternary_add_e2e(cmdline_opts):
  """Multiplier-free 1.58-bit ternary accumulation over 3 beats."""
  acts  = [[-128, 50, -17, 127], [10, -20, 30, -40], [1, 2, 3, 4]]
  trits = [[-1, 1, 0, -1], [1, -1, 1, 0], [0, -1, 1, -1]]
  expected = [sum(a * t for av, tv in zip(acts, trits) for a, t in zip(av, tv))]
  run_prism_noc_e2e(MODE_TERNARY_ADD,
                    [pack_i8x4(v) for v in acts],
                    [pack_tritx4(v) for v in trits],
                    expected, cmdline_opts)


def test_prism_noc_node_relu_e2e(cmdline_opts):
  """Signed 32-bit elementwise ReLU over remote CGRA SPM."""
  xs = [-2147483648, -1000, -1, 0, 1, 42, 32767, -55]
  expected = [max(x, 0) for x in xs]
  run_prism_noc_e2e(MODE_RELU_ACT, xs, [], expected, cmdline_opts)


def test_prism_noc_node_mul_relu_e2e(cmdline_opts):
  """Signed 32-bit gated Mul-ReLU: max(a, 0) * b over remote CGRA SPM."""
  xs = [-10, 0, 5, -1, 12, 7]
  bs = [3, 99, -4, 8, 6, -2]
  expected = [max(a, 0) * b for a, b in zip(xs, bs)]
  run_prism_noc_e2e(MODE_MUL_RELU, xs, bs, expected, cmdline_opts)


def test_prism_noc_node_verilog_translation(tmp_path):
  """Translates PrismNoCNodeRTL to synthesizable SystemVerilog via PyMTL3."""
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType     = mk_ctrl(4, 2, 8, 8, 4)
  CtrlAddrType = mk_bits(4)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(2, 1, 4, 3, PayloadType)

  controller2addr_map = {0: [0, 63], 1: [64, 127]}
  idTo2d_map = {0: (0, 0), 1: (1, 0)}

  sv_file = tmp_path / "PrismNoCNodeRTL_synth__pickled.v"
  dut = PrismNoCNodeRTL(PktType, 1, 2, controller2addr_map, idTo2d_map,
                        cpu_node_id = 0, num_noc_vcs = NOC_NUM_VCS)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_file_name,
                   str(sv_file.with_suffix("")))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())
  assert sv_file.is_file() and sv_file.stat().st_size > 0

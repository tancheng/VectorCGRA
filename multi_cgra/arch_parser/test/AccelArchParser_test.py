"""
=========================================================================
AccelArchParser_test.py
=========================================================================
Tests ArchParser `node_overrides` for NoC-native accelerator nodes,
factory resolution into MeshMultiCgraTemplateRTL, and Yosys synthesis
of the YAML-resolved accelerator node.

Author : Cheng Tan
"""

import os
import shutil
import subprocess

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass

from ..ArchParser import ArchParser
from ...Im2colNoCNodeRTL import Im2colNoCNodeRTL
from ...MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL
from ....fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ....fu.single.AdderRTL import AdderRTL
from ....fu.single.MemUnitRTL import MemUnitRTL
from ....fu.single.NahRTL import NahRTL
from ....lib.messages import (mk_cgra_payload, mk_ctrl, mk_data,
                              mk_inter_cgra_pkt)
from ....lib.util.common import PORT_INDEX_EAST


YAML_PATH = os.path.join(os.path.dirname(__file__), "arch_hetero_accel.yaml")


def test_parse_accel_nodes_and_boundary_disable():
  """Parses node_overrides and verifies CGRA 0 disables east boundary facing Node 1."""
  parser = ArchParser(YAML_PATH)
  accel_nodes = parser.parse_accel_nodes()
  assert 1 in accel_nodes
  assert accel_nodes[1]["accel_kind"] == "im2col"
  assert accel_nodes[1]["ops"] == ["neura.im2col"]
  assert accel_nodes[1]["csr_map"]["dst_sram_base"] == 6
  assert accel_nodes[1]["data_mode"] == "noc_spm"

  factories = parser.build_node_factories()
  assert factories == {1: Im2colNoCNodeRTL}

  multi_param = parser.parse_multi_cgra_param()
  cgra0 = multi_param.cgras[0][0]
  # East-edge tiles of CGRA 0 (dimX == 1) must have EAST boundary port disabled.
  for tile in cgra0.tiles:
    if tile.dimX == cgra0.columns - 1:
      assert PORT_INDEX_EAST in tile.invalidOutPorts


def test_build_mesh_from_yaml_with_accel_node():
  """Instantiates MeshMultiCgraTemplateRTL directly from ArchParser + YAML."""
  parser = ArchParser(YAML_PATH)
  multi_param = parser.parse_multi_cgra_param()
  id2node_factory = parser.build_node_factories()

  cgra_rows = multi_param.rows
  cgra_cols = multi_param.cols
  cgra0 = multi_param.cgras[0][0]

  ctrl_mem_size = cgra0.configMemSize
  data_mem_size_per_bank = 16
  num_banks_per_cgra = 2
  data_mem_size_per_cgra = data_mem_size_per_bank * num_banks_per_cgra
  data_mem_size_global = data_mem_size_per_cgra * (cgra_rows * cgra_cols)

  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType     = mk_ctrl(4, 2, 8, 8, 4)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)

  controller2addr_map = {
      0: [0, data_mem_size_per_cgra - 1],
      1: [data_mem_size_per_cgra, data_mem_size_global - 1],
  }

  dut = MeshMultiCgraTemplateRTL(
      PayloadType,
      cgra_rows, cgra_cols,
      ctrl_mem_size, data_mem_size_global,
      data_mem_size_per_bank, num_banks_per_cgra,
      4, 4, 16, FlexibleFuRTL, [AdderRTL, MemUnitRTL, NahRTL],
      controller2addr_map,
      {0: ctrl_mem_size},
      {0: [cgra0.rows, cgra0.columns]},
      {0: cgra0.tiles},
      {0: cgra0.links},
      {0: cgra0.dataSPM},
      mem_access_is_combinational = True,
      is_multi_cgra = True,
      id2node_factory = id2node_factory,
  )
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.sim_tick()


def test_yaml_resolved_accel_node_yosys_synth(tmp_path, cmdline_opts):
  """Synthesizes the YAML-resolved accelerator node with sv2v + Yosys."""
  parser = ArchParser(YAML_PATH)
  factory = parser.build_node_factories()[1]

  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType     = mk_ctrl(4, 2, 8, 8, 4)
  CtrlAddrType = mk_bits(4)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(2, 1, 4, 3, PayloadType)

  sv_file = tmp_path / "YamlAccelNode_synth__pickled.v"
  dut = factory(PktType, 1, 2, {0: [0, 63], 1: [64, 127]},
                {0: (0, 0), 1: (1, 0)})
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "YamlAccelNode_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())

  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"

  sv2v_bin  = shutil.which("sv2v")
  yosys_bin = shutil.which("yosys")
  if sv2v_bin is None or yosys_bin is None:
    pytest.skip("sv2v or yosys not found on PATH; Verilog translation succeeded.")

  v_file = tmp_path / "YamlAccelNode_synth_sv2v.v"
  with open(v_file, "w") as out_f:
    subprocess.run([sv2v_bin, str(sv_file)], stdout = out_f, check = True)

  yosys_script = (
      f"read_verilog {v_file}; "
      f"hierarchy -check -top YamlAccelNode_synth; "
      f"synth -top YamlAccelNode_synth; "
      f"stat"
  )
  res = subprocess.run([yosys_bin, "-p", yosys_script],
                       capture_output = True, text = True, check = True)
  assert "cells" in res.stdout

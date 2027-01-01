"""
=========================================================================
AccelArchParser_test.py
=========================================================================
Tests ArchParser `node_overrides` for NoC-native accelerator nodes,
factory resolution into MeshMultiCgraTemplateRTL, Yosys synthesis
of the YAML-resolved accelerator node, `data_mode: local_spm`
memory-home accelerators (#411), and meshes whose every slot is an
accelerator (#412).

Author : Cheng Tan
"""

import os

import pytest
import yaml
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass

from ..ArchParser import ArchParser
from ...Im2colNoCNodeRTL import Im2colNoCNodeRTL
from ...MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL
from ...test.MeshMultiCgraHeteroNode_test import VecAddConstNoCNodeRTL
from ...test.NoCAccelMemHome_test import HostDriver, elaborate_for_sim
from ....fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ....fu.single.AdderRTL import AdderRTL
from ....fu.single.MemUnitRTL import MemUnitRTL
from ....fu.single.NahRTL import NahRTL
from ....lib.cmd_type import CMD_COMPLETE, CMD_LOAD_RESPONSE
from ....lib.messages import (mk_cgra_payload, mk_ctrl, mk_data,
                              mk_inter_cgra_pkt)
from ....lib.util.common import NOC_NUM_VCS, PORT_INDEX_EAST
from ....lib.util.yosys_synth import synth_with_yosys_slang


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

  # Node 1 is an accelerator: it owns no SPM, so it has no address range.
  controller2addr_map = {
      0: [0, data_mem_size_per_cgra - 1],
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
  """Synthesizes the YAML-resolved accelerator node with yosys-slang."""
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
                {0: (0, 0), 1: (1, 0)}, num_noc_vcs = NOC_NUM_VCS)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "YamlAccelNode_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())

  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"

  synth_with_yosys_slang(sv_file, "YamlAccelNode_synth")


#-------------------------------------------------------------------------
# data_mode: local_spm (memory-home accelerators, #411)
#-------------------------------------------------------------------------

LOCAL_SPM_YAML_PATH = os.path.join(os.path.dirname(__file__),
                                   "arch_hetero_accel_local_spm.yaml")
LOCAL_SPM_REGISTRY = {"vec_add_const": VecAddConstNoCNodeRTL}


def _yaml_with_override(tmp_path, **override):
  with open(LOCAL_SPM_YAML_PATH) as f:
    data = yaml.safe_load(f)
  data["node_overrides"][0].update(override)
  path = tmp_path / "arch.yaml"
  with open(path, "w") as f:
    yaml.safe_dump(data, f)
  return str(path)


def test_parse_local_spm_accel_node():
  """data_mode: local_spm resolves to a memory-home factory and puts the
  node in the generated controller2addr_map; noc_spm nodes stay out."""
  parser = ArchParser(LOCAL_SPM_YAML_PATH)
  spec = parser.parse_accel_nodes()[1]
  assert spec["data_mode"] == "local_spm"
  assert spec["spm_words"] == 32

  factory = parser.build_node_factories(LOCAL_SPM_REGISTRY)[1]
  assert factory.func is VecAddConstNoCNodeRTL
  assert factory.keywords == {"local_spm_words": 32}
  assert parser.build_controller2addr_map(32) == {0: [0, 31], 1: [32, 63]}

  # The #368 noc_spm YAML: the accelerator has no address range.
  noc_parser = ArchParser(YAML_PATH)
  assert noc_parser.parse_accel_nodes()[1]["spm_words"] == 0
  assert noc_parser.build_controller2addr_map(32) == {0: [0, 31]}


@pytest.mark.parametrize("override, msg", [
    (dict(data_mode = "dram"), "expected one of"),
    (dict(spm_words = None), "needs spm_words"),
    (dict(spm_words = 24), "needs spm_words"),
])
def test_local_spm_yaml_rejects_bad_spec(tmp_path, override, msg):
  parser = ArchParser(_yaml_with_override(tmp_path, **override))
  with pytest.raises(ValueError, match = msg):
    parser.parse_accel_nodes()


@pytest.mark.parametrize("spm_words, accel_range", [
    (32, [32, 63]),    # same size: node 1's own slot
    (16, [32, 47]),    # smaller: start of node 1's own slot
    (2,  [32, 33]),
    (64, [64, 127]),   # larger: above every slot, aligned to 64
    (256, [256, 511]),
])
def test_local_spm_regions_of_any_size(tmp_path, spm_words, accel_range):
  """A local_spm node may own a region of a different size than a CGRA's
  (#415 follow-up). CGRA 0 keeps [0, 31] whatever the accelerator size."""
  parser = ArchParser(_yaml_with_override(tmp_path, spm_words = spm_words))
  addr_map = parser.build_controller2addr_map(32)
  assert addr_map == {0: [0, 31], 1: accel_range}
  assert ArchParser.addr_space_words(addr_map) == \
      max(64, accel_range[1] + 1)


@pytest.mark.parametrize("spm_words", [32, 16, 64])
def test_mesh_from_yaml_with_local_spm_accel_e2e(tmp_path, cmdline_opts,
                                                 spm_words):
  """Builds the mesh from the local_spm YAML; the memory-home accelerator
  reads CGRA 0's SPM, writes into its own SPM, and the host reads the
  result back from the accelerator over the NoC. The accelerator's SPM
  may be smaller or larger than a CGRA's (#415 follow-up)."""
  parser = ArchParser(_yaml_with_override(tmp_path, spm_words = spm_words))
  multi_param = parser.parse_multi_cgra_param()
  id2node_factory = parser.build_node_factories(LOCAL_SPM_REGISTRY)
  words = 32
  controller2addr_map = parser.build_controller2addr_map(words)
  accel_base = controller2addr_map[1][0]
  dst = accel_base + spm_words - 4  # near the top of the accelerator SPM

  cgra0 = multi_param.cgras[0][0]
  ctrl_mem_size = cgra0.configMemSize
  data_mem_size_global = ArchParser.addr_space_words(controller2addr_map)
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType     = mk_ctrl(4, 2, 8, 8, 4)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)

  dut = MeshMultiCgraTemplateRTL(
      PayloadType, multi_param.rows, multi_param.cols,
      ctrl_mem_size, data_mem_size_global, 16, 2,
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
  dut = elaborate_for_sim(dut, cmdline_opts)
  host = HostDriver(dut, multi_param.rows, multi_param.cols,
                    cgra0.rows * cgra0.columns, DataType, CtrlType,
                    PayloadType)
  inputs = [2, 4, 6]
  host.run([host.store(0, i, v) for i, v in enumerate(inputs)] +
           host.vec_add_job(1, 0, dst, len(inputs), 1),
           CMD_COMPLETE, 1)
  results = host.run([host.load(1, dst + i)
                      for i in range(len(inputs))],
                     CMD_LOAD_RESPONSE, len(inputs))
  assert results == [v + 1 for v in inputs]


#-------------------------------------------------------------------------
# Every slot an accelerator (#412)
#-------------------------------------------------------------------------

ALL_ACCEL_YAML_PATH = os.path.join(os.path.dirname(__file__),
                                   "arch_all_accel_local_spm.yaml")


def test_mesh_from_all_accel_yaml_e2e(cmdline_opts):
  """Every slot, node 0 included, is a memory-home accelerator. The mesh
  takes its packet widths from cgra_defaults (2x2 tiles, 3 read ports).
  Accelerator 0 reads its own SPM and writes into accelerator 1's SPM;
  the host reads the result from accelerator 1 through the tap."""
  parser = ArchParser(ALL_ACCEL_YAML_PATH)
  assert sorted(parser.parse_accel_nodes()) == [0, 1]
  parser.parse_multi_cgra_param()  # still parses with no CGRA slot
  id2node_factory = parser.build_node_factories(LOCAL_SPM_REGISTRY)
  words = 32
  controller2addr_map = parser.build_controller2addr_map(words)
  assert controller2addr_map == {0: [0, 31], 1: [32, 63]}

  rows, cols = parser.cgra_rows, parser.cgra_columns
  num_tiles = parser.per_cgra_rows * parser.per_cgra_columns
  num_rd_tiles = parser.per_cgra_rows + parser.per_cgra_columns - 1
  ctrl_mem_size = parser.yaml_data["cgra_defaults"]["configMemSize"]
  data_mem_size_global = words * rows * cols
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType     = mk_ctrl(4, 2, 8, 8, 4)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)

  dut = MeshMultiCgraTemplateRTL(
      PayloadType, rows, cols,
      ctrl_mem_size, data_mem_size_global, 16, 2,
      4, 4, 16, FlexibleFuRTL, [AdderRTL, MemUnitRTL, NahRTL],
      controller2addr_map, {}, {}, {}, {}, {},
      mem_access_is_combinational = True,
      is_multi_cgra = True,
      id2node_factory = id2node_factory,
      max_num_tiles = num_tiles,
      max_num_rd_tiles = num_rd_tiles,
  )
  dut = elaborate_for_sim(dut, cmdline_opts)
  host = HostDriver(dut, rows, cols, num_tiles, DataType, CtrlType,
                    PayloadType)
  inputs = [9, 8, 7]
  host.run([host.store(0, i, v) for i, v in enumerate(inputs)] +
           host.vec_add_job(0, 0, words + 4, len(inputs), 3),
           CMD_COMPLETE, 1)
  results = host.run([host.load(1, words + 4 + i)
                      for i in range(len(inputs))],
                     CMD_LOAD_RESPONSE, len(inputs))
  assert results == [v + 3 for v in inputs]

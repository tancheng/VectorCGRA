"""
=========================================================================
MeshAllAccel_test.py
=========================================================================
Meshes with no CGRA at all (#412): every non-host slot is a NoC
accelerator and memory-home accelerators (#411) provide the global
memory. Packet widths come from max_num_tiles / max_num_rd_tiles.

  - e2e 1x2 and 2x2 (3-VC, 2-VC, legacy 1-VC; tap mode and a dedicated
    host slot): host -> accelerator A writes a memory-home accelerator's
    SPM -> accelerator B reads it -> CMD_COMPLETE returns to the host.
  - Regression: with CGRAs the widths are still derived from them, and
    explicit widths must match.
  - Clear error when no CGRA exists and no widths are given.
  - Yosys synthesis of an all-accelerator mesh.

Author : Cheng Tan
"""

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass

from .MeshMultiCgraHeteroNode_test import build_hetero_multi_cgra
from ..MeshMultiCgraTemplateRTL import (kAccelOnlyNumRdTiles,
                                        kAccelOnlyNumTiles)
from .NoCAccelMemHome_test import (HostDriver, build_mesh,
                                   elaborate_for_sim, kVcConfigs,
                                   kWordsPerNode)
from ...lib.cmd_type import CMD_COMPLETE, CMD_LOAD_RESPONSE
from ...lib.messages import mk_inter_cgra_pkt, mk_intra_cgra_pkt
from ...lib.util.yosys_synth import synth_with_yosys_slang


# Packet shape of an all-accelerator mesh: the same widths a mesh of 2x2
# CGRAs (4 tiles, 3 SPM read ports) would derive, so packets look alike.
kNumTiles   = 4
kNumRdTiles = 3
kShape      = dict(max_num_tiles = kNumTiles, max_num_rd_tiles = kNumRdTiles)


def build_all_accel(rows, cols, accel_ids = (), mem_home_ids = (),
                    host_node_ids = None, **kwargs):
  ids = set(accel_ids) | set(mem_home_ids) | set(host_node_ids or [])
  assert ids == set(range(rows * cols)), 'every slot must be a non-CGRA'
  return build_mesh(rows, cols, accel_ids = accel_ids,
                    mem_home_ids = mem_home_ids,
                    host_node_ids = host_node_ids,
                    template_kwargs = kShape, **kwargs)


def run_pipeline(dut, rows, cols, DataType, CtrlType, PayloadType,
                 src_node, a_id, mid_node, b_id, dst_node, inputs,
                 num_hosts = 1, host = 0, num_tiles = kNumTiles):
  """Host fills src_node's SPM, A computes src -> mid (+5), B computes
  mid -> dst (+10), each job ending in CMD_COMPLETE at the host, then the
  host reads dst back."""
  drv = HostDriver(dut, rows, cols, num_tiles, DataType, CtrlType,
                   PayloadType, num_hosts = num_hosts, host = host)
  src = src_node * kWordsPerNode
  mid = mid_node * kWordsPerNode + 4
  dst = dst_node * kWordsPerNode + 16
  n   = len(inputs)
  drv.run([drv.store(src_node, src + i, v) for i, v in enumerate(inputs)] +
          drv.vec_add_job(a_id, src, mid, n, 5), CMD_COMPLETE, 1)
  drv.run(drv.vec_add_job(b_id, mid, dst, n, 10), CMD_COMPLETE, 1)
  results = drv.run([drv.load(dst_node, dst + i) for i in range(n)],
                    CMD_LOAD_RESPONSE, n)
  assert results == [v + 15 for v in inputs], results


#-------------------------------------------------------------------------
# e2e
#-------------------------------------------------------------------------

@pytest.mark.parametrize('use_vc_mesh, num_noc_vcs', kVcConfigs)
def test_1x2_all_accel_mesh_e2e(cmdline_opts, use_vc_mesh, num_noc_vcs):
  """1x2, no CGRA, tap mode: memory-home accelerators A (slot 0, shared
  with the host tap) and B (slot 1). A reads its own SPM and writes into
  B's SPM over the NoC; B reads it locally and writes the result back
  into A's SPM over the NoC; the host reads A."""
  dut, DataType, CtrlType, PayloadType = build_all_accel(
      1, 2, mem_home_ids = {0, 1},
      use_vc_mesh = use_vc_mesh, num_noc_vcs = num_noc_vcs)
  dut = elaborate_for_sim(dut, cmdline_opts)
  run_pipeline(dut, 1, 2, DataType, CtrlType, PayloadType,
               src_node = 0, a_id = 0, mid_node = 1, b_id = 1,
               dst_node = 0, inputs = [1, 2, 3, 4])


@pytest.mark.parametrize('use_vc_mesh, num_noc_vcs', kVcConfigs)
def test_2x2_all_accel_mesh_e2e(cmdline_opts, use_vc_mesh, num_noc_vcs):
  """2x2, no CGRA, tap mode: default accelerators A (slot 0, shared with
  the host tap) and B (slot 2), memory-home M (slot 1) and buffer node
  M2 (slot 3). A: M2 -> M over the NoC, B: M -> M2 over the NoC."""
  dut, DataType, CtrlType, PayloadType = build_all_accel(
      2, 2, accel_ids = {0, 2}, mem_home_ids = {1, 3},
      use_vc_mesh = use_vc_mesh, num_noc_vcs = num_noc_vcs)
  dut = elaborate_for_sim(dut, cmdline_opts)
  run_pipeline(dut, 2, 2, DataType, CtrlType, PayloadType,
               src_node = 3, a_id = 0, mid_node = 1, b_id = 2,
               dst_node = 3, inputs = [11, 22, 33])


def test_1x2_all_accel_mesh_default_widths_e2e(cmdline_opts):
  """Same 1x2 pipeline with no max_num_tiles / max_num_rd_tiles: the
  template falls back to 4 / 2 and the host uses tile id 4 as its
  marker."""
  dut, DataType, CtrlType, PayloadType = build_mesh(
      1, 2, mem_home_ids = {0, 1})
  dut = elaborate_for_sim(dut, cmdline_opts)
  run_pipeline(dut, 1, 2, DataType, CtrlType, PayloadType,
               src_node = 0, a_id = 0, mid_node = 1, b_id = 1,
               dst_node = 0, inputs = [1, 2, 3, 4],
               num_tiles = kAccelOnlyNumTiles)


def test_2x2_all_accel_dedicated_host_e2e(cmdline_opts):
  """2x2, no CGRA, dedicated host slot 0: memory-home M (slot 1),
  default A (slot 2), memory-home B (slot 3). A: M -> B's SPM, B: its own
  SPM -> M."""
  dut, DataType, CtrlType, PayloadType = build_all_accel(
      2, 2, accel_ids = {2}, mem_home_ids = {1, 3}, host_node_ids = [0])
  dut = elaborate_for_sim(dut, cmdline_opts)
  run_pipeline(dut, 2, 2, DataType, CtrlType, PayloadType,
               src_node = 1, a_id = 2, mid_node = 3, b_id = 3,
               dst_node = 1, inputs = [5, 6, 7, 8])


#-------------------------------------------------------------------------
# Packet widths
#-------------------------------------------------------------------------

def _pkt_types(dut):
  return (dut.recv_from_cpu_pkt.msg._dsl.Type,
          dut.mesh.recv[1][0].msg._dsl.Type)


def test_widths_unchanged_when_cgras_exist():
  """With CGRAs the packet types are still derived from the largest CGRA
  (2x2 tiles, 3 read ports), exactly as before #412; passing the same
  numbers explicitly changes nothing, and different ones are rejected."""
  dut, _, _, PayloadType, _ = build_hetero_multi_cgra(2, 2, accel_node_id = 3)
  dut.elaborate()
  expected = (mk_intra_cgra_pkt(2, 2, 4, PayloadType),
              mk_inter_cgra_pkt(2, 2, 4, 3, PayloadType))
  assert _pkt_types(dut) == expected

  dut2, *_ = build_mesh(2, 2, accel_ids = {3}, template_kwargs = kShape)
  dut2.elaborate()
  assert _pkt_types(dut2) == expected
  assert [f.nbits for f in _pkt_types(dut2)] == \
         [f.nbits for f in expected]

  for bad in [dict(max_num_tiles = 9), dict(max_num_rd_tiles = 4)]:
    dut3, *_ = build_mesh(2, 2, accel_ids = {3}, template_kwargs = bad)
    with pytest.raises(AssertionError, match = 'must match'):
      dut3.elaborate()


def test_all_accel_widths_from_explicit_shape():
  dut, _, _, PayloadType = build_all_accel(1, 2, mem_home_ids = {0, 1})
  dut.elaborate()
  assert dut.num_cgras == 0 and dut.cgra == []
  assert _pkt_types(dut) == (
      mk_intra_cgra_pkt(2, 1, kNumTiles, PayloadType),
      mk_inter_cgra_pkt(2, 1, kNumTiles, kNumRdTiles, PayloadType))


def test_all_accel_mesh_default_widths():
  """No CGRA and no shape given: widths default to 4 tiles / 2 read
  ports; one given number overrides only its own default."""
  dut, _, _, PayloadType = build_mesh(1, 2, mem_home_ids = {0, 1})
  dut.elaborate()
  assert (kAccelOnlyNumTiles, kAccelOnlyNumRdTiles) == (4, 2)
  assert _pkt_types(dut) == (
      mk_intra_cgra_pkt(2, 1, 4, PayloadType),
      mk_inter_cgra_pkt(2, 1, 4, 2, PayloadType))

  dut2, _, _, PayloadType = build_mesh(1, 2, mem_home_ids = {0, 1},
                                       template_kwargs = dict(
                                           max_num_tiles = 16))
  dut2.elaborate()
  assert _pkt_types(dut2) == (
      mk_intra_cgra_pkt(2, 1, 16, PayloadType),
      mk_inter_cgra_pkt(2, 1, 16, 2, PayloadType))


def test_host_only_mesh_rejected():
  """Hosts alone are not a mesh: some slot must hold a CGRA or an
  accelerator."""
  dut, *_ = build_mesh(1, 2, host_node_ids = [0, 1],
                       template_kwargs = kShape)
  with pytest.raises(AssertionError, match = 'CGRA or an accelerator'):
    dut.elaborate()


#-------------------------------------------------------------------------
# Synthesis
#-------------------------------------------------------------------------

def test_all_accel_mesh_yosys_synth(tmp_path, cmdline_opts):
  """Translates a 1x2 all-accelerator mesh (two memory-home nodes, host
  tap on slot 0, 3-VC credit mesh) and synthesizes it with yosys-slang."""
  dut, *_ = build_all_accel(1, 2, mem_home_ids = {0, 1})
  sv_file = tmp_path / "AllAccelMesh_synth__pickled.v"
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "AllAccelMesh_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())
  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"
  synth_with_yosys_slang(sv_file, "AllAccelMesh_synth")

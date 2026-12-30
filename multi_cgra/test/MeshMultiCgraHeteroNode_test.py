"""
=========================================================================
MeshMultiCgraHeteroNode_test.py
=========================================================================
End-to-end tests for heterogeneous NoC nodes (CGRA + NoC-attached
accelerator via NoCAccelWrapperRTL) inside MeshMultiCgraTemplateRTL,
covering a 1x2 and a 2x2 mesh (3-VC, 2-VC, and legacy 1-VC), dedicated
host slots (#404 host_node_ids, including two hosts where CMD_COMPLETE
must return to the launching one), --test-verilog, and Yosys synthesis.

Author : Cheng Tan
"""


import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL
from ..NoCAccelWrapperRTL import NoCAccelWrapperRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.single.NahRTL import NahRTL
from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ...lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ...lib.cmd_type import (CMD_COMPLETE, CMD_CONFIG, CMD_LAUNCH,
                             CMD_LOAD_REQUEST, CMD_LOAD_RESPONSE,
                             CMD_STORE_REQUEST)
from ...lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                             mk_accel_mem_wr_req, mk_cgra_id_type,
                             mk_cgra_payload, mk_ctrl, mk_data,
                             mk_inter_cgra_pkt, mk_intra_cgra_pkt)
from ...lib.util.cgra.DataSPM import DataSPM
from ...lib.util.cgra.Tile import Tile
from ...lib.util.cgra.cgra_helper import configure_boundary_ports, get_links
from ...lib.util.common import NOC_NUM_VCS
from ...lib.util.data_struct_attr import (kAttrData, kAttrDataAddr,
                                          kAttrPayload)
from ...lib.util.yosys_synth import synth_with_yosys_slang


#-------------------------------------------------------------------------
# Minimal NoC-agnostic Accelerator: out[dst + i] = in[src + i] + add_val
#-------------------------------------------------------------------------

class VecAddConstAccelRTL(Component):

  def construct(s, DataAddrType, DataType):
    AccelCfgType   = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)
    PayloadBits    = DataType.get_field_type(kAttrPayload)

    StateType = mk_bits(3)
    S_IDLE    = StateType(0)
    S_RD_REQ  = StateType(1)
    S_RD_WAIT = StateType(2)
    S_WR_REQ  = StateType(3)
    S_DONE    = StateType(4)

    s.recv_cfg_write   = RecvIfcRTL(AccelCfgType)
    s.recv_launch      = RecvIfcRTL(b1)
    s.send_done        = SendIfcRTL(b1)
    s.send_mem_rd_req  = SendIfcRTL(DataAddrType)
    s.recv_mem_rd_resp = RecvIfcRTL(AccelMemRdType)
    s.send_mem_wr_req  = SendIfcRTL(AccelMemWrType)

    s.state       = Wire(StateType)
    s.cfg_src     = Wire(DataAddrType)
    s.cfg_dst     = Wire(DataAddrType)
    s.cfg_count   = Wire(DataAddrType)
    s.cfg_add_val = Wire(PayloadBits)
    s.idx         = Wire(DataAddrType)
    s.rd_data     = Wire(DataType)

    s.zero_data = Wire(DataType)
    s.zero_data //= DataType()

    @update
    def comb_outputs():
      s.recv_cfg_write.rdy   @= (s.state == S_IDLE)
      s.recv_launch.rdy      @= (s.state == S_IDLE)
      s.send_mem_rd_req.val  @= (s.state == S_RD_REQ)
      s.send_mem_rd_req.msg  @= s.cfg_src + s.idx
      s.recv_mem_rd_resp.rdy @= (s.state == S_RD_WAIT)
      s.send_mem_wr_req.val  @= (s.state == S_WR_REQ)
      s.send_mem_wr_req.msg  @= AccelMemWrType(
          s.cfg_dst + s.idx,
          DataType(s.rd_data.payload + s.cfg_add_val,
                   s.rd_data.predicate, 0, 0))
      s.send_done.val        @= (s.state == S_DONE)
      s.send_done.msg        @= b1(1)

    @update_ff
    def fsm():
      if s.reset:
        s.state       <<= S_IDLE
        s.cfg_src     <<= DataAddrType(0)
        s.cfg_dst     <<= DataAddrType(0)
        s.cfg_count   <<= DataAddrType(0)
        s.cfg_add_val <<= PayloadBits(0)
        s.idx         <<= DataAddrType(0)
        s.rd_data     <<= s.zero_data
      elif s.state == S_IDLE:
        if s.recv_cfg_write.val & s.recv_cfg_write.rdy:
          if s.recv_cfg_write.msg.reg_addr == DataAddrType(0):
            s.cfg_src     <<= trunc(s.recv_cfg_write.msg.data.payload, DataAddrType)
          elif s.recv_cfg_write.msg.reg_addr == DataAddrType(1):
            s.cfg_dst     <<= trunc(s.recv_cfg_write.msg.data.payload, DataAddrType)
          elif s.recv_cfg_write.msg.reg_addr == DataAddrType(2):
            s.cfg_count   <<= trunc(s.recv_cfg_write.msg.data.payload, DataAddrType)
          elif s.recv_cfg_write.msg.reg_addr == DataAddrType(3):
            s.cfg_add_val <<= s.recv_cfg_write.msg.data.payload
        elif s.recv_launch.val & s.recv_launch.rdy:
          s.idx <<= DataAddrType(0)
          if s.cfg_count == DataAddrType(0):
            s.state <<= S_DONE
          else:
            s.state <<= S_RD_REQ
      elif s.state == S_RD_REQ:
        if s.send_mem_rd_req.val & s.send_mem_rd_req.rdy:
          s.state <<= S_RD_WAIT
      elif s.state == S_RD_WAIT:
        if s.recv_mem_rd_resp.val & s.recv_mem_rd_resp.rdy:
          s.rd_data <<= s.recv_mem_rd_resp.msg.data
          s.state   <<= S_WR_REQ
      elif s.state == S_WR_REQ:
        if s.send_mem_wr_req.val & s.send_mem_wr_req.rdy:
          if s.idx + DataAddrType(1) == s.cfg_count:
            s.state <<= S_DONE
          else:
            s.idx   <<= s.idx + DataAddrType(1)
            s.state <<= S_RD_REQ
      elif s.state == S_DONE:
        if s.send_done.val & s.send_done.rdy:
          s.state <<= S_IDLE


class VecAddConstNoCNodeRTL(Component):
  """Pluggable NoC node combining NoCAccelWrapperRTL + VecAddConstAccelRTL.
  With local_spm_words > 0 it is a memory-home node (#411): it owns an
  SPM, serves NoC LOAD/STORE requests, and the template drives its
  address_lower / address_upper ports."""

  def construct(s,
                InterCgraPktType,
                multi_cgra_rows,
                multi_cgra_columns,
                controller2addr_map,
                idTo2d_map,
                num_noc_vcs = 1,
                local_spm_words = 0):

    CgraPayloadType = InterCgraPktType.get_field_type(kAttrPayload)
    DataType        = CgraPayloadType.get_field_type(kAttrData)
    DataAddrType    = CgraPayloadType.get_field_type(kAttrDataAddr)
    CgraIdType      = mk_cgra_id_type(multi_cgra_columns, multi_cgra_rows)

    s.node_id = InPort(CgraIdType)
    # Same NoC interface shape as ControllerRTL / NoCAccelWrapperRTL:
    # scalar for 1 VC, per-VC list otherwise.
    if num_noc_vcs == 1:
      s.recv_from_inter_cgra_noc = RecvIfcRTL(InterCgraPktType)
      s.send_to_inter_cgra_noc   = SendIfcRTL(InterCgraPktType)
    else:
      s.recv_from_inter_cgra_noc = [RecvIfcRTL(InterCgraPktType)
                                    for _ in range(num_noc_vcs)]
      s.send_to_inter_cgra_noc   = [SendIfcRTL(InterCgraPktType)
                                    for _ in range(num_noc_vcs)]

    s.wrapper = NoCAccelWrapperRTL(InterCgraPktType,
                                   multi_cgra_rows,
                                   multi_cgra_columns,
                                   controller2addr_map,
                                   idTo2d_map,
                                   num_noc_vcs = num_noc_vcs,
                                   local_spm_words = local_spm_words)
    s.accel = VecAddConstAccelRTL(DataAddrType, DataType)

    # Memory-home contract read by MeshMultiCgraTemplateRTL.
    s.serves_mem_req  = local_spm_words > 0
    s.local_spm_words = local_spm_words
    if s.serves_mem_req:
      s.address_lower = InPort(DataAddrType)
      s.address_upper = InPort(DataAddrType)
      s.wrapper.address_lower //= s.address_lower
      s.wrapper.address_upper //= s.address_upper

    s.wrapper.node_id                  //= s.node_id
    if num_noc_vcs == 1:
      s.wrapper.recv_from_inter_cgra_noc //= s.recv_from_inter_cgra_noc
      s.wrapper.send_to_inter_cgra_noc   //= s.send_to_inter_cgra_noc
    else:
      for v in range(num_noc_vcs):
        s.wrapper.recv_from_inter_cgra_noc[v] //= s.recv_from_inter_cgra_noc[v]
        s.wrapper.send_to_inter_cgra_noc[v]   //= s.send_to_inter_cgra_noc[v]

    s.wrapper.send_cfg_write   //= s.accel.recv_cfg_write
    s.wrapper.send_launch      //= s.accel.recv_launch
    s.accel.send_done          //= s.wrapper.recv_done
    s.accel.send_mem_rd_req    //= s.wrapper.recv_mem_rd_req
    s.wrapper.send_mem_rd_resp //= s.accel.recv_mem_rd_resp
    s.accel.send_mem_wr_req    //= s.wrapper.recv_mem_wr_req

  def line_trace(s):
    return s.wrapper.line_trace()


#-------------------------------------------------------------------------
# Helper to build a heterogeneous Multi-CGRA + run CPU packet sequence
#-------------------------------------------------------------------------

def build_hetero_multi_cgra(cgra_rows, cgra_cols, accel_node_id,
                            per_cgra_rows = 2, per_cgra_cols = 2,
                            use_vc_mesh = True, num_noc_vcs = NOC_NUM_VCS,
                            host_node_ids = None):
  num_nodes = cgra_rows * cgra_cols
  non_cgra_ids = {accel_node_id} | set(host_node_ids or [])
  ctrl_mem_size = 16
  data_mem_size_per_bank = 16
  num_banks_per_cgra = 2
  data_mem_size_per_cgra = data_mem_size_per_bank * num_banks_per_cgra
  data_mem_size_global = data_mem_size_per_cgra * num_nodes
  num_registers_per_reg_bank = 4

  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType     = mk_ctrl(4, 2, 8, 8, num_registers_per_reg_bank)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  FuList       = [AdderRTL, MemUnitRTL, NahRTL]

  controller2addr_map = {}
  id2ctrlMemSize_map  = {}
  id2cgraSize_map     = {}
  id2validTiles       = {}
  id2validLinks       = {}
  id2dataSPM          = {}

  shape_map = {
      i: (0, 0) if i in non_cgra_ids else (per_cgra_rows, per_cgra_cols)
      for i in range(num_nodes)
  }

  for node_id in range(num_nodes):
    # Accelerator and host slots own no SPM, so they have no address
    # range (#404 applies the same rule to host slots).
    if node_id in non_cgra_ids:
      continue
    base = node_id * data_mem_size_per_cgra
    controller2addr_map[node_id] = [base, base + data_mem_size_per_cgra - 1]
    id2ctrlMemSize_map[node_id] = ctrl_mem_size
    id2cgraSize_map[node_id]    = [per_cgra_rows, per_cgra_cols]
    tiles_2d = [[Tile(c, r, num_registers_per_reg_bank, ["add", "mem"])
                 for c in range(per_cgra_cols)]
                for r in range(per_cgra_rows)]
    links = get_links(tiles_2d)
    tiles_flat = [t for row in tiles_2d for t in row]
    configure_boundary_ports(node_id, tiles_flat, cgra_rows, cgra_cols,
                             shape_map)
    id2validTiles[node_id] = tiles_flat
    id2validLinks[node_id] = links
    id2dataSPM[node_id]    = DataSPM(per_cgra_rows + per_cgra_cols - 1,
                                     per_cgra_rows + per_cgra_cols - 1)

  dut = MeshMultiCgraTemplateRTL(
      PayloadType,
      cgra_rows, cgra_cols,
      ctrl_mem_size, data_mem_size_global,
      data_mem_size_per_bank, num_banks_per_cgra,
      num_registers_per_reg_bank,
      4, 16, FlexibleFuRTL, FuList,
      controller2addr_map, id2ctrlMemSize_map, id2cgraSize_map,
      id2validTiles, id2validLinks, id2dataSPM,
      mem_access_is_combinational = True,
      is_multi_cgra = True,
      use_vc_mesh = use_vc_mesh,
      num_noc_vcs = num_noc_vcs,
      id2node_factory = {accel_node_id: VecAddConstNoCNodeRTL},
      host_node_ids = host_node_ids,
  )

  max_num_tiles = per_cgra_rows * per_cgra_cols
  CtrlPktType = mk_intra_cgra_pkt(cgra_cols, cgra_rows, max_num_tiles, PayloadType)
  return dut, DataType, CtrlType, PayloadType, CtrlPktType


def cpu_ports(dut, num_hosts):
  """Returns [(recv_from_cpu_pkt, send_to_cpu_pkt)] per host."""
  if num_hosts > 1:
    return list(zip(dut.recv_from_cpu_pkt, dut.send_to_cpu_pkt))
  return [(dut.recv_from_cpu_pkt, dut.send_to_cpu_pkt)]


def send_cpu_pkts_and_wait(dut, pkts, wait_cmd, expected_count,
                           max_cycles = 300, num_hosts = 1, host = 0):
  """Drives CPU packets into host `host` and collects its responses. Any
  wait_cmd packet seen at another host fails the test."""
  ports = cpu_ports(dut, num_hosts)
  recv_from_cpu, send_to_cpu = ports[host]
  idx = 0
  collected = []
  cycles = 0
  while len(collected) < expected_count and cycles < max_cycles:
    for k, (r, snd) in enumerate(ports):
      snd.rdy @= 1
      if k != host:
        r.val @= 0
    if idx < len(pkts):
      recv_from_cpu.val @= 1
      recv_from_cpu.msg @= pkts[idx]
    else:
      recv_from_cpu.val @= 0
    dut.sim_eval_combinational()
    if idx < len(pkts) and recv_from_cpu.rdy:
      idx += 1
    for k, (_, snd) in enumerate(ports):
      if snd.val and snd.msg.payload.cmd == wait_cmd:
        assert k == host, \
            f"cmd {wait_cmd} went to host {k}, expected host {host}"
        collected.append(int(snd.msg.payload.data.payload))
    dut.sim_tick()
    cycles += 1

  recv_from_cpu.val @= 0
  assert len(collected) == expected_count, \
      f"Timed out waiting for {expected_count} responses (got {len(collected)})."
  return collected


def run_hetero_e2e(cgra_rows, cgra_cols, accel_node_id, cmdline_opts,
                   use_vc_mesh = True, num_noc_vcs = NOC_NUM_VCS,
                   host_node_ids = None, spm_node_id = 0, host = 0):
  """Host `host` (index into host_node_ids) preloads CGRA spm_node_id's
  SPM, launches the accelerator, waits for its CMD_COMPLETE, and reads the
  results back."""
  dut, DataType, CtrlType, PayloadType, CtrlPktType = build_hetero_multi_cgra(
      cgra_rows, cgra_cols, accel_node_id,
      use_vc_mesh = use_vc_mesh, num_noc_vcs = num_noc_vcs,
      host_node_ids = host_node_ids)
  num_hosts = len(host_node_ids) if host_node_ids else 1
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  input_vals = [10, 20, 30, 40]
  add_const  = 5
  # Each CGRA in build_hetero_multi_cgra owns 32 words.
  src_base   = spm_node_id * 32
  dst_base   = src_base + 4

  # Phase 1: Preload the SPM, configure accel node CSRs, and launch.
  setup_and_launch_pkts = []
  for i, v in enumerate(input_vals):
    setup_and_launch_pkts.append(
        CtrlPktType(0, 0, 0, spm_node_id, 0, 0, 0, 0, 0, 0,
                    PayloadType(CMD_STORE_REQUEST, DataType(v, 1),
                                src_base + i, CtrlType(), 0, 0)))

  csr_writes = [
      (0, src_base),
      (1, dst_base),
      (2, len(input_vals)),
      (3, add_const),
  ]
  for reg_addr, val in csr_writes:
    setup_and_launch_pkts.append(
        CtrlPktType(0, 0, 0, accel_node_id, 0, 0, 0, 0, 0, 0,
                    PayloadType(CMD_CONFIG, DataType(val, 1),
                                reg_addr, CtrlType(), 0, 0)))

  setup_and_launch_pkts.append(
      CtrlPktType(0, 0, 0, accel_node_id, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_LAUNCH, DataType(0, 0),
                              0, CtrlType(), 0, 0)))

  send_cpu_pkts_and_wait(dut, setup_and_launch_pkts, CMD_COMPLETE, 1,
                         num_hosts = num_hosts, host = host)

  # Phase 2: Read back the outputs and verify them.
  readback_pkts = [
      CtrlPktType(0, 0, 0, spm_node_id, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_LOAD_REQUEST, DataType(0, 0),
                              dst_base + i, CtrlType(), 0, 0))
      for i in range(len(input_vals))
  ]
  results = send_cpu_pkts_and_wait(dut, readback_pkts, CMD_LOAD_RESPONSE,
                                   len(input_vals),
                                   num_hosts = num_hosts, host = host)
  assert results == [v + add_const for v in input_vals], \
      f"Expected {[v + add_const for v in input_vals]}, got {results}"


#-------------------------------------------------------------------------
# Tests
#-------------------------------------------------------------------------

def test_1x2_cgra_plus_noc_accel_e2e(cmdline_opts):
  """1x2 3-VC credit mesh: CGRA 0 + NoC-attached VecAddConst accelerator at node 1."""
  run_hetero_e2e(1, 2, accel_node_id = 1, cmdline_opts = cmdline_opts)


@pytest.mark.parametrize('use_vc_mesh, num_noc_vcs', [
    (True, 3),   # default: Ctrl / Req / Resp on separate VCs
    (True, 2),   # Ctrl + Req / Resp
    (False, 1),  # legacy single-channel MeshNetworkRTL
])
def test_2x2_mesh_cgra_plus_noc_accel_e2e(cmdline_opts, use_vc_mesh, num_noc_vcs):
  """2x2 Mesh: CGRAs 0..2 + NoC-attached VecAddConst accelerator at node 3."""
  run_hetero_e2e(2, 2, accel_node_id = 3, cmdline_opts = cmdline_opts,
                 use_vc_mesh = use_vc_mesh, num_noc_vcs = num_noc_vcs)


def test_2x2_dedicated_host_slot_plus_noc_accel_e2e(cmdline_opts):
  """2x2 Mesh with a dedicated host slot (#404): host 0, CGRAs 1 and 2,
  VecAddConst accelerator at node 3."""
  run_hetero_e2e(2, 2, accel_node_id = 3, cmdline_opts = cmdline_opts,
                 host_node_ids = [0], spm_node_id = 1)


def test_2x2_two_hosts_complete_returns_to_launch_host_e2e(cmdline_opts):
  """2x2 Mesh with host slots 0 and 3, CGRA 1, accelerator at node 2. The
  second host (node 3) launches the accelerator, so its CMD_COMPLETE must
  reach host 1's port and never host 0's."""
  run_hetero_e2e(2, 2, accel_node_id = 2, cmdline_opts = cmdline_opts,
                 host_node_ids = [0, 3], spm_node_id = 1, host = 1)


def test_accel_slot_rejected_on_host_slot():
  """An accelerator may not take a slot listed in host_node_ids. (Node 0
  in tap mode is allowed since #412; see test_2x2_accel_on_tap_slot_e2e.)"""
  dut, *_ = build_hetero_multi_cgra(2, 2, accel_node_id = 3,
                                    host_node_ids = [3])
  with pytest.raises(AssertionError, match = 'overlap host_node_ids'):
    dut.elaborate()


def test_2x2_accel_on_tap_slot_e2e(cmdline_opts):
  """2x2 Mesh in the default tap mode with the accelerator in slot 0
  (#412): NoCHostTapRTL shares router 0 with the accelerator, CGRAs 1..3
  hold the data."""
  run_hetero_e2e(2, 2, accel_node_id = 0, cmdline_opts = cmdline_opts,
                 spm_node_id = 1)


def test_vec_add_const_noc_node_yosys_synth(tmp_path, cmdline_opts):
  """Translates VecAddConstNoCNodeRTL to Verilog and synthesizes with Yosys."""
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType     = mk_ctrl(4, 2, 5, 5, 16)
  CtrlAddrType = mk_bits(4)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(2, 2, 4, 4, PayloadType)

  controller2addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95], 3: [96, 127]}
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  sv_file = tmp_path / "VecAddConstNoCNodeRTL_synth__pickled.v"
  dut = VecAddConstNoCNodeRTL(PktType, 2, 2, controller2addr_map, idTo2d_map,
                              num_noc_vcs = NOC_NUM_VCS)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "VecAddConstNoCNodeRTL_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())

  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"

  synth_with_yosys_slang(sv_file, "VecAddConstNoCNodeRTL_synth")

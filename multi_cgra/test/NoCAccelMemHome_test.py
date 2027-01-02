"""
=========================================================================
NoCAccelMemHome_test.py
=========================================================================
Tests for memory-home NoC accelerators (#411): NoCAccelWrapperRTL with
local_spm_words > 0 owns a globally addressable SPM, serves NoC
LOAD/STORE requests for its controller2addr_map range, and short-cuts
its own accesses to that range.

  - Unit: NoC LOAD/STORE service, local-path steering, CMD_COMPLETE held
    behind a local store that waits on NoC stores, default build keeps
    the memory-master NI profile, parameter checks.
  - Mesh e2e (MeshMultiCgraTemplateRTL): a second accelerator loads from
    and stores to the memory-home SPM over the NoC; a memory-home
    accelerator computes into its own SPM and the host reads it back.
  - Template checks: non-serving accelerators are still rejected from
    controller2addr_map; memory-home nodes need a matching entry.
  - Yosys synthesis of the memory-home node.

Author : Cheng Tan
"""

import functools

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from .MeshMultiCgraHeteroNode_test import (VecAddConstNoCNodeRTL,
                                           send_cpu_pkts_and_wait)
from ..MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL
from ..NoCAccelWrapperRTL import NoCAccelWrapperRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.single.NahRTL import NahRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.cmd_type import (CMD_COMPLETE, CMD_CONFIG, CMD_LAUNCH,
                             CMD_LOAD_REQUEST, CMD_LOAD_RESPONSE,
                             CMD_STORE_ACK, CMD_STORE_REQUEST,
                             CMD_STREAM_DATA, STORE_ACK_OPAQUE_BIT)
from ...lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                             mk_accel_mem_wr_req, mk_cgra_payload, mk_ctrl,
                             mk_data, mk_inter_cgra_pkt, mk_intra_cgra_pkt)
from ...lib.util.cgra.DataSPM import DataSPM
from ...lib.util.cgra.Tile import Tile
from ...lib.util.cgra.cgra_helper import configure_boundary_ports, get_links
from ...lib.util.common import NOC_NUM_VCS
from ...lib.util.yosys_synth import synth_with_yosys_slang


#-------------------------------------------------------------------------
# Unit-level harness: one memory-home wrapper on a 1-VC NoC port
#-------------------------------------------------------------------------

# 2x2 address map, 32 words per node; the DUT is node 1 ([32, 63]).
kAddrMap   = {0: [0, 31], 1: [32, 63], 2: [64, 95], 3: [96, 127]}
kIdTo2d    = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}
kNodeId    = 1
kSpmWords  = 32


def mk_unit_types():
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType     = mk_ctrl(4, 2, 5, 5, 16)
  CtrlAddrType = mk_bits(4)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType,
                                 CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(2, 2, 4, 4, PayloadType)
  return DataType, DataAddrType, CtrlType, PayloadType, PktType


class MemHomeHarness(Component):

  def construct(s, PktType, from_noc_pkts, expected_to_noc_pkts,
                rd_req_msgs = [], expected_rd_resps = [],
                wr_req_msgs = [], done_msgs = [],
                rd_delay = 0, wr_delay = 0, done_delay = 0,
                from_noc_delay = 0, expected_stream_msgs = None,
                stream_sink_delay = 0):

    CgraPayloadType = PktType.get_field_type('payload')
    DataType        = CgraPayloadType.get_field_type('data')
    DataAddrType    = CgraPayloadType.get_field_type('data_addr')
    AccelCfgType    = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrType  = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdType  = mk_accel_mem_rd_resp(DataAddrType, DataType)

    s.src_from_noc = TestSrcRTL(PktType, from_noc_pkts,
                                initial_delay = from_noc_delay)
    s.src_rd_req   = TestSrcRTL(DataAddrType, rd_req_msgs,
                                initial_delay = rd_delay)
    s.src_wr_req   = TestSrcRTL(AccelMemWrType, wr_req_msgs,
                                initial_delay = wr_delay)
    s.src_done     = TestSrcRTL(b1, done_msgs, initial_delay = done_delay)

    s.sink_cfg_write = TestSinkRTL(AccelCfgType, [])
    s.sink_launch    = TestSinkRTL(b1, [])
    s.sink_rd_resp   = TestSinkRTL(AccelMemRdType, expected_rd_resps)
    s.sink_to_noc    = TestSinkRTL(PktType, expected_to_noc_pkts)

    # expected_stream_msgs is not None: also enable the stream ports (#367),
    # so the NI's Req ingress is shared by CMD_STREAM_DATA and LOAD/STORE.
    s.with_stream = expected_stream_msgs is not None
    s.dut = NoCAccelWrapperRTL(PktType, 2, 2, kAddrMap, kIdTo2d,
                               enable_stream_ports = s.with_stream,
                               local_spm_words = kSpmWords)
    if s.with_stream:
      s.src_stream  = TestSrcRTL(DataType, [])
      s.sink_stream = TestSinkRTL(DataType, expected_stream_msgs,
                                  initial_delay = stream_sink_delay)
      s.src_stream.send     //= s.dut.recv_stream_data
      s.dut.send_stream_data //= s.sink_stream.recv
    s.dut.node_id       //= kNodeId
    s.dut.address_lower //= DataAddrType(kAddrMap[kNodeId][0])
    s.dut.address_upper //= DataAddrType(kAddrMap[kNodeId][1])

    s.src_from_noc.send          //= s.dut.recv_from_inter_cgra_noc
    s.dut.send_to_inter_cgra_noc //= s.sink_to_noc.recv
    s.dut.send_cfg_write         //= s.sink_cfg_write.recv
    s.dut.send_launch            //= s.sink_launch.recv
    s.dut.send_mem_rd_resp       //= s.sink_rd_resp.recv
    s.src_rd_req.send            //= s.dut.recv_mem_rd_req
    s.src_wr_req.send            //= s.dut.recv_mem_wr_req
    s.src_done.send              //= s.dut.recv_done

  def done(s):
    return (s.src_from_noc.done() and s.src_rd_req.done() and
            s.src_wr_req.done() and s.src_done.done() and
            s.sink_rd_resp.done() and s.sink_to_noc.done() and
            (not s.with_stream or s.sink_stream.done()))

  def line_trace(s):
    return s.dut.line_trace()


def run_unit(th, cmdline_opts, max_cycles = 200, on_cycle = None):
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  th.apply(DefaultPassGroup())
  th.sim_reset()
  ncycles = 0
  while not th.done() and ncycles < max_cycles:
    if on_cycle:
      th.sim_eval_combinational()
      on_cycle(th, ncycles)
    th.sim_tick()
    ncycles += 1
  assert ncycles < max_cycles, f"Simulation timed out after {max_cycles} cycles."
  # Nothing beyond the expected packets may leave the node.
  for _ in range(4):
    th.sim_tick()
    assert not th.dut.send_to_inter_cgra_noc.val, \
        "unexpected extra packet on the NoC"
  return th


def mk_req(PktType, PayloadType, CtrlType, cmd, src, addr, data,
           src_tile_id = 0, remote_src_port = 0):
  return PktType(src, kNodeId, 0, 0, 0, 0, src_tile_id, 0, remote_src_port,
                 0, 0, PayloadType(cmd, data, addr, CtrlType(), 0, 0))


#-------------------------------------------------------------------------
# Unit tests
#-------------------------------------------------------------------------

def test_mem_home_serves_noc_load_store(cmdline_opts):
  """NoC STOREs write the SPM; NoC LOADs return CMD_LOAD_RESPONSE to the
  requester with dst_tile_id / remote_src_port echoed, the way
  DataMemControllerRTL answers for a CGRA."""
  DataType, DataAddrType, CtrlType, PayloadType, PktType = mk_unit_types()
  from_noc = [
      mk_req(PktType, PayloadType, CtrlType, CMD_STORE_REQUEST, 0, 33,
             DataType(7, 1)),
      mk_req(PktType, PayloadType, CtrlType, CMD_STORE_REQUEST, 3, 34,
             DataType(8, 1)),
      # CGRA 2 tile 3 through read port 2.
      mk_req(PktType, PayloadType, CtrlType, CMD_LOAD_REQUEST, 2, 33,
             DataType(), src_tile_id = 3, remote_src_port = 2),
      # Host load (src_tile_id = num_tiles marks the host).
      mk_req(PktType, PayloadType, CtrlType, CMD_LOAD_REQUEST, 0, 34,
             DataType(), src_tile_id = 4),
  ]
  # src, dst, src_x, src_y, dst_x, dst_y, src_tile, dst_tile, port, opq, vc
  expected = [
      PktType(1, 2, 1, 0, 0, 1, 0, 3, 2, 0, 0,
              PayloadType(CMD_LOAD_RESPONSE, DataType(7, 1), 33,
                          CtrlType(), 0, 0)),
      PktType(1, 0, 1, 0, 0, 0, 0, 4, 0, 0, 0,
              PayloadType(CMD_LOAD_RESPONSE, DataType(8, 1), 34,
                          CtrlType(), 0, 0)),
  ]
  run_unit(MemHomeHarness(PktType, from_noc, expected), cmdline_opts)


def test_mem_home_local_access_and_complete(cmdline_opts):
  """Accelerator accesses inside the node's own range hit the local SPM
  and never reach the NoC; an access outside it still goes to the NoC.
  CMD_COMPLETE follows the remote store."""
  DataType, DataAddrType, CtrlType, PayloadType, PktType = mk_unit_types()
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)
  AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)
  store_ack_opq = 1 << STORE_ACK_OPAQUE_BIT
  th = MemHomeHarness(
      PktType,
      from_noc_pkts = [
          PktType(0, 1, 0, 0, 1, 0, 0, 0, 0, store_ack_opq, 0,
                  PayloadType(CMD_STORE_ACK, DataType(), 2, CtrlType(), 0, 0)),
      ],
      from_noc_delay = 6,
      expected_to_noc_pkts = [
          PktType(1, 0, 1, 0, 0, 0, 0, 0, 0, store_ack_opq, 1,
                  PayloadType(CMD_STORE_REQUEST, DataType(9, 1), 2,
                              CtrlType(), 0, 0)),
          PktType(1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_COMPLETE, DataType(), 0, CtrlType(), 0, 0)),
      ],
      wr_req_msgs = [AccelMemWrType(40, DataType(5, 1)),
                     AccelMemWrType(63, DataType(6, 1)),
                     AccelMemWrType(2, DataType(9, 1))],
      done_msgs = [b1(1)], done_delay = 8,
      rd_req_msgs = [DataAddrType(40), DataAddrType(63)], rd_delay = 12,
      expected_rd_resps = [AccelMemRdType(40, DataType(5, 1)),
                           AccelMemRdType(63, DataType(6, 1))],
  )
  run_unit(th, cmdline_opts)


@pytest.mark.parametrize('stream_sink_delay', [0, 6])
def test_mem_home_with_stream_ports_shares_req_ingress(cmdline_opts,
                                                       stream_sink_delay):
  """Memory-home and stream ports together: CMD_STREAM_DATA goes to
  send_stream_data, LOAD/STORE are served by the SPM, in arrival order.
  With a slow stream sink the queued requests behind a token wait for it,
  and nothing is lost or reordered."""
  DataType, DataAddrType, CtrlType, PayloadType, PktType = mk_unit_types()
  from_noc = [
      mk_req(PktType, PayloadType, CtrlType, CMD_STORE_REQUEST, 0, 33,
             DataType(7, 1)),
      mk_req(PktType, PayloadType, CtrlType, CMD_STREAM_DATA, 2, 0,
             DataType(21, 1)),
      mk_req(PktType, PayloadType, CtrlType, CMD_LOAD_REQUEST, 0, 33,
             DataType(), src_tile_id = 4),
      mk_req(PktType, PayloadType, CtrlType, CMD_STREAM_DATA, 2, 0,
             DataType(22, 1)),
      mk_req(PktType, PayloadType, CtrlType, CMD_STORE_REQUEST, 3, 34,
             DataType(8, 1)),
      mk_req(PktType, PayloadType, CtrlType, CMD_LOAD_REQUEST, 0, 34,
             DataType(), src_tile_id = 4),
  ]
  expected = [
      PktType(1, 0, 1, 0, 0, 0, 0, 4, 0, 0, 0,
              PayloadType(CMD_LOAD_RESPONSE, DataType(7, 1), 33,
                          CtrlType(), 0, 0)),
      PktType(1, 0, 1, 0, 0, 0, 0, 4, 0, 0, 0,
              PayloadType(CMD_LOAD_RESPONSE, DataType(8, 1), 34,
                          CtrlType(), 0, 0)),
  ]
  th = MemHomeHarness(PktType, from_noc, expected,
                      expected_stream_msgs = [DataType(21, 1),
                                              DataType(22, 1)],
                      stream_sink_delay = stream_sink_delay)
  run_unit(th, cmdline_opts)


def test_mem_home_complete_waits_for_local_store(cmdline_opts):
  """NoC stores own the SPM write port, so a local store issued during a
  burst of NoC stores waits. CMD_COMPLETE must not leave before that
  local store commits, i.e. not before the last NoC store got in."""
  DataType, DataAddrType, CtrlType, PayloadType, PktType = mk_unit_types()
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)
  AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)
  num_noc_stores = 12
  from_noc = [
      mk_req(PktType, PayloadType, CtrlType, CMD_STORE_REQUEST, 0, 48 + i,
             DataType(100 + i, 1))
      for i in range(num_noc_stores)
  ]
  th = MemHomeHarness(
      PktType, from_noc,
      expected_to_noc_pkts = [
          PktType(1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_COMPLETE, DataType(), 0, CtrlType(), 0, 0)),
      ],
      # Issued while the NoC store burst is streaming in.
      wr_req_msgs = [AccelMemWrType(40, DataType(55, 1))], wr_delay = 3,
      done_msgs = [b1(1)], done_delay = 4,
      rd_req_msgs = [DataAddrType(40), DataAddrType(48 + num_noc_stores - 1)],
      rd_delay = 40,
      expected_rd_resps = [
          AccelMemRdType(40, DataType(55, 1)),
          AccelMemRdType(48 + num_noc_stores - 1,
                         DataType(100 + num_noc_stores - 1, 1)),
      ],
  )

  events = {'last_noc_store': None, 'complete': None}

  def on_cycle(th, cyc):
    if th.src_from_noc.send.val and th.src_from_noc.send.rdy:
      events['last_noc_store'] = cyc
    noc = th.dut.send_to_inter_cgra_noc
    if noc.val and noc.rdy and noc.msg.payload.cmd == CMD_COMPLETE:
      events['complete'] = cyc

  run_unit(th, cmdline_opts, on_cycle = on_cycle)
  assert events['complete'] is not None
  assert events['complete'] > events['last_noc_store'], events


def test_default_wrapper_keeps_memory_master_profile():
  """local_spm_words = 0 (the default) builds no SPM, no address ports and
  the #364 NI profile (serve_req = False, no response egress)."""
  _, _, _, _, PktType = mk_unit_types()
  dut = NoCAccelWrapperRTL(PktType, 2, 2, kAddrMap, kIdTo2d)
  dut.elaborate()
  assert dut.serves_mem_req is False
  assert not hasattr(dut, 'address_lower')
  assert not hasattr(dut, 'spm')
  assert not hasattr(dut.ni, 'send_req')
  assert len(dut.ni.recv_resp) == 0


@pytest.mark.parametrize('words', [1, 3, 24])
def test_mem_home_rejects_bad_spm_size(words):
  _, _, _, _, PktType = mk_unit_types()
  dut = NoCAccelWrapperRTL(PktType, 2, 2, kAddrMap, kIdTo2d,
                           local_spm_words = words)
  with pytest.raises(AssertionError, match = 'power of 2'):
    dut.elaborate()


#-------------------------------------------------------------------------
# Mesh-level builder: any mix of CGRA, host and accelerator slots
#-------------------------------------------------------------------------

kWordsPerNode = 32


def build_mesh(rows, cols, accel_ids = (), mem_home_ids = (),
               host_node_ids = None, use_vc_mesh = True,
               num_noc_vcs = NOC_NUM_VCS, addr_map_extra = (),
               addr_map_skip = (), spm_words = kWordsPerNode,
               template_kwargs = None):
  """Builds a MeshMultiCgraTemplateRTL in which `accel_ids` hold default
  VecAddConst accelerators, `mem_home_ids` hold memory-home ones, the
  host slots hold hosts, and every other slot holds a 2x2 CGRA. CGRAs and
  memory-home slots own kWordsPerNode words at node_id * kWordsPerNode;
  `addr_map_extra` adds map entries for other slots and `addr_map_skip`
  drops entries (negative tests)."""
  num_nodes = rows * cols
  host_ids  = set(host_node_ids or [])
  accel_ids, mem_home_ids = set(accel_ids), set(mem_home_ids)
  non_cgra  = host_ids | accel_ids | mem_home_ids
  per_rows = per_cols = 2
  ctrl_mem_size = 16
  data_mem_size_per_bank = 16
  num_banks_per_cgra = 2
  data_mem_size_global = kWordsPerNode * num_nodes
  num_registers_per_reg_bank = 4

  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType     = mk_ctrl(4, 2, 8, 8, num_registers_per_reg_bank)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType,
                                 CtrlAddrType)

  shape_map = {i: (0, 0) if i in non_cgra else (per_rows, per_cols)
               for i in range(num_nodes)}
  controller2addr_map = {}
  id2ctrlMemSize_map, id2cgraSize_map = {}, {}
  id2validTiles, id2validLinks, id2dataSPM = {}, {}, {}
  for nid in range(num_nodes):
    base = nid * kWordsPerNode
    if (nid in mem_home_ids or nid in addr_map_extra or
        nid not in non_cgra) and nid not in addr_map_skip:
      controller2addr_map[nid] = [base, base + kWordsPerNode - 1]
    if nid in non_cgra:
      continue
    id2ctrlMemSize_map[nid] = ctrl_mem_size
    id2cgraSize_map[nid]    = [per_rows, per_cols]
    tiles_2d = [[Tile(c, r, num_registers_per_reg_bank, ["add", "mem"])
                 for c in range(per_cols)] for r in range(per_rows)]
    tiles_flat = [t for row in tiles_2d for t in row]
    id2validLinks[nid] = get_links(tiles_2d)
    configure_boundary_ports(nid, tiles_flat, rows, cols, shape_map)
    id2validTiles[nid] = tiles_flat
    id2dataSPM[nid]    = DataSPM(per_rows + per_cols - 1,
                                 per_rows + per_cols - 1)

  id2node_factory = {aid: VecAddConstNoCNodeRTL for aid in accel_ids}
  for mid in mem_home_ids:
    id2node_factory[mid] = functools.partial(VecAddConstNoCNodeRTL,
                                             local_spm_words = spm_words)

  dut = MeshMultiCgraTemplateRTL(
      PayloadType, rows, cols,
      ctrl_mem_size, data_mem_size_global,
      data_mem_size_per_bank, num_banks_per_cgra,
      num_registers_per_reg_bank,
      4, 16, FlexibleFuRTL, [AdderRTL, MemUnitRTL, NahRTL],
      controller2addr_map, id2ctrlMemSize_map, id2cgraSize_map,
      id2validTiles, id2validLinks, id2dataSPM,
      mem_access_is_combinational = True,
      is_multi_cgra = True,
      use_vc_mesh = use_vc_mesh,
      num_noc_vcs = num_noc_vcs,
      id2node_factory = id2node_factory,
      host_node_ids = host_node_ids,
      **(template_kwargs or {}),
  )
  return dut, DataType, CtrlType, PayloadType


class HostDriver:
  """Builds host packets for a mesh whose CPU packets carry
  `max_num_tiles` tile ids and drives them through host `host`."""

  def __init__(s, dut, rows, cols, max_num_tiles, DataType, CtrlType,
               PayloadType, num_hosts = 1, host = 0):
    s.dut, s.DataType, s.CtrlType, s.PayloadType = \
        dut, DataType, CtrlType, PayloadType
    s.CtrlPktType = mk_intra_cgra_pkt(cols, rows, max_num_tiles,
                                      PayloadType)
    s.num_hosts, s.host = num_hosts, host

  def pkt(s, dst, cmd, addr = 0, val = 0, pred = 0):
    return s.CtrlPktType(0, 0, 0, dst, 0, 0, 0, 0, 0, 0,
                         s.PayloadType(cmd, s.DataType(val, pred), addr,
                                       s.CtrlType(), 0, 0))

  def store(s, dst, addr, val):
    return s.pkt(dst, CMD_STORE_REQUEST, addr, val, 1)

  def load(s, dst, addr):
    return s.pkt(dst, CMD_LOAD_REQUEST, addr)

  def vec_add_job(s, accel, src, dst, count, add_val):
    """CSR writes and CMD_LAUNCH for a VecAddConst accelerator."""
    return [s.pkt(accel, CMD_CONFIG, reg, val, 1)
            for reg, val in [(0, src), (1, dst), (2, count), (3, add_val)]] + \
           [s.pkt(accel, CMD_LAUNCH)]

  def run(s, pkts, wait_cmd, count, max_cycles = 400):
    return send_cpu_pkts_and_wait(s.dut, pkts, wait_cmd, count,
                                  max_cycles = max_cycles,
                                  num_hosts = s.num_hosts, host = s.host)


def elaborate_for_sim(dut, cmdline_opts):
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  return dut


#-------------------------------------------------------------------------
# Mesh e2e tests
#-------------------------------------------------------------------------

kVcConfigs = [
    (True, 3),   # default: Ctrl / Req / Resp on separate VCs
    (True, 2),   # Ctrl + Req / Resp
    (False, 1),  # legacy single-channel MeshNetworkRTL
]


@pytest.mark.parametrize('use_vc_mesh, num_noc_vcs', kVcConfigs)
def test_2x2_accel_uses_mem_home_spm_over_noc_e2e(cmdline_opts, use_vc_mesh,
                                                  num_noc_vcs):
  """2x2: CGRAs 0 and 1, default accelerator A at node 2, memory-home
  accelerator M at node 3. The host fills M's SPM over the NoC, then A
  LOADs from and STOREs to M's SPM over the NoC; the host reads the
  results back from M."""
  dut, DataType, CtrlType, PayloadType = build_mesh(
      2, 2, accel_ids = {2}, mem_home_ids = {3},
      use_vc_mesh = use_vc_mesh, num_noc_vcs = num_noc_vcs)
  dut = elaborate_for_sim(dut, cmdline_opts)
  host = HostDriver(dut, 2, 2, 4, DataType, CtrlType, PayloadType)

  inputs, add_val = [10, 20, 30, 40], 5
  m_base = 3 * kWordsPerNode
  src, dst = m_base, m_base + 8
  host.run([host.store(3, src + i, v) for i, v in enumerate(inputs)] +
           host.vec_add_job(2, src, dst, len(inputs), add_val),
           CMD_COMPLETE, 1)
  results = host.run([host.load(3, dst + i) for i in range(len(inputs))],
                     CMD_LOAD_RESPONSE, len(inputs))
  assert results == [v + add_val for v in inputs]


@pytest.mark.parametrize('use_vc_mesh, num_noc_vcs', kVcConfigs)
def test_1x2_mem_home_accel_computes_into_own_spm_e2e(cmdline_opts,
                                                      use_vc_mesh,
                                                      num_noc_vcs):
  """1x2: CGRA 0 + memory-home accelerator M at node 1. M reads its input
  from CGRA 0's SPM over the NoC and writes the result into its own SPM
  through the local port; the host reads the result back from M over the
  NoC. A second job then works entirely inside M's SPM."""
  dut, DataType, CtrlType, PayloadType = build_mesh(
      1, 2, mem_home_ids = {1},
      use_vc_mesh = use_vc_mesh, num_noc_vcs = num_noc_vcs)
  dut = elaborate_for_sim(dut, cmdline_opts)
  host = HostDriver(dut, 1, 2, 4, DataType, CtrlType, PayloadType)

  inputs = [3, 1, 4, 1]
  m_base = kWordsPerNode
  # Job 1: CGRA 0 SPM [0..3] -> M SPM [m_base + 4 ..].
  host.run([host.store(0, i, v) for i, v in enumerate(inputs)] +
           host.vec_add_job(1, 0, m_base + 4, len(inputs), 100),
           CMD_COMPLETE, 1)
  results = host.run([host.load(1, m_base + 4 + i)
                      for i in range(len(inputs))],
                     CMD_LOAD_RESPONSE, len(inputs))
  assert results == [v + 100 for v in inputs]

  # Job 2: in place inside M, M SPM [m_base + 4 ..] -> [m_base + 16 ..].
  host.run(host.vec_add_job(1, m_base + 4, m_base + 16, len(inputs), 1),
           CMD_COMPLETE, 1)
  results = host.run([host.load(1, m_base + 16 + i)
                      for i in range(len(inputs))],
                     CMD_LOAD_RESPONSE, len(inputs))
  assert results == [v + 101 for v in inputs]


def test_2x2_dedicated_host_mem_home_accel_e2e(cmdline_opts):
  """2x2 with a dedicated host slot 0, CGRA 1, memory-home accelerator M
  at node 2 and a default accelerator A at node 3: M computes CGRA 1 ->
  M, then A computes M -> CGRA 1."""
  dut, DataType, CtrlType, PayloadType = build_mesh(
      2, 2, accel_ids = {3}, mem_home_ids = {2}, host_node_ids = [0])
  dut = elaborate_for_sim(dut, cmdline_opts)
  host = HostDriver(dut, 2, 2, 4, DataType, CtrlType, PayloadType)

  inputs = [7, 8, 9]
  c1, m = 1 * kWordsPerNode, 2 * kWordsPerNode
  host.run([host.store(1, c1 + i, v) for i, v in enumerate(inputs)] +
           host.vec_add_job(2, c1, m, len(inputs), 10),
           CMD_COMPLETE, 1)
  host.run(host.vec_add_job(3, m, c1 + 8, len(inputs), 20),
           CMD_COMPLETE, 1)
  results = host.run([host.load(1, c1 + 8 + i) for i in range(len(inputs))],
                     CMD_LOAD_RESPONSE, len(inputs))
  assert results == [v + 30 for v in inputs]


#-------------------------------------------------------------------------
# Template checks
#-------------------------------------------------------------------------

def test_non_serving_accel_in_addr_map_rejected():
  """A default (memory-master) accelerator must stay out of
  controller2addr_map: requests routed to it would never be answered."""
  dut, *_ = build_mesh(2, 2, accel_ids = {3}, addr_map_extra = {3})
  with pytest.raises(AssertionError,
                     match = 'must not contain accelerator slots'):
    dut.elaborate()


def test_mem_home_accel_needs_addr_map_entry():
  """A memory-home accelerator without an address range is rejected."""
  dut, *_ = build_mesh(2, 2, mem_home_ids = {3}, addr_map_skip = {3})
  with pytest.raises(AssertionError, match = 'need a controller2addr_map'):
    dut.elaborate()


def test_mem_home_spm_size_must_match_addr_range():
  """The SPM must hold exactly the words of the node's address range."""
  dut, *_ = build_mesh(2, 2, mem_home_ids = {3}, spm_words = 16)
  with pytest.raises(AssertionError, match = 'its SPM has 16'):
    dut.elaborate()


#-------------------------------------------------------------------------
# Synthesis
#-------------------------------------------------------------------------

def test_mem_home_noc_node_yosys_synth(tmp_path, cmdline_opts):
  """Translates the memory-home VecAddConstNoCNodeRTL (32-word SPM, 3 VCs)
  and synthesizes it with yosys-slang."""
  _, _, _, _, PktType = mk_unit_types()
  sv_file = tmp_path / "MemHomeNoCNodeRTL_synth__pickled.v"
  dut = VecAddConstNoCNodeRTL(PktType, 2, 2, kAddrMap, kIdTo2d,
                              num_noc_vcs = NOC_NUM_VCS,
                              local_spm_words = kSpmWords)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "MemHomeNoCNodeRTL_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())
  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"
  synth_with_yosys_slang(sv_file, "MemHomeNoCNodeRTL_synth")

"""
=========================================================================
NoCAccelStream_test.py
=========================================================================
Tests direct zero-copy NoC streaming (CMD_STREAM_DATA, Req class) and
runtime stream route configuration (CMD_CONFIG to the NI-reserved CSR) across
NoCAccelWrapperRTL nodes on the legacy single-channel RingNetworkRTL and on
the 3-VC credit-based MeshNetworkCreditRTL, including --test-verilog and
Yosys synthesis.

Author : Cheng Tan
"""


import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from pymtl3_net.meshnet import MeshNetworkCreditRTL
from pymtl3_net.ocnlib.ifcs.positions import mk_mesh_pos, mk_ring_pos
from pymtl3_net.ringnet.RingNetworkRTL import RingNetworkRTL

from ..NoCAccelWrapperRTL import NoCAccelWrapperRTL, ni_stream_route_reg
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.cmd_type import CMD_CONFIG, CMD_STREAM_DATA
from ...lib.messages import (mk_accel_mem_wr_req, mk_cgra_payload, mk_ctrl,
                             mk_data, mk_inter_cgra_pkt)
from ...lib.util.common import NOC_NUM_VCS, kVcCtrl
from ...lib.util.yosys_synth import synth_with_yosys_slang


class StreamTwoNodeHarness(Component):
  """3 nodes in a row: Node 0 (Host injector) -> Node 1 (Producer) ->
  Node 2 (Consumer), on a single-channel ring (num_noc_vcs == 1) or a
  1x3 credit-based VC mesh (num_noc_vcs > 1)."""

  def construct(s, PktType, DataType, DataAddrType,
                host_pkts, producer_stream_msgs, expected_consumer_msgs,
                num_noc_vcs = 1):

    AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)
    controller2addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95]}
    idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (2, 0)}

    s.prod = NoCAccelWrapperRTL(PktType, 1, 3, controller2addr_map, idTo2d_map,
                                enable_stream_ports = True,
                                num_noc_vcs = num_noc_vcs)
    s.cons = NoCAccelWrapperRTL(PktType, 1, 3, controller2addr_map, idTo2d_map,
                                enable_stream_ports = True,
                                num_noc_vcs = num_noc_vcs)
    s.prod.node_id //= 1
    s.cons.node_id //= 2

    if num_noc_vcs == 1:
      RingPos = mk_ring_pos(3)
      s.ring = RingNetworkRTL(PktType, RingPos, 3, 1)

      # Node 0: Host injects the stream-route CSR write (CMD_CONFIG) to Node 1.
      s.host_src  = TestSrcRTL(PktType, host_pkts)
      s.host_sink = TestSinkRTL(PktType, [])
      s.host_src.send //= s.ring.recv[0]
      s.ring.send[0]  //= s.host_sink.recv

      s.ring.send[1] //= s.prod.recv_from_inter_cgra_noc
      s.prod.send_to_inter_cgra_noc //= s.ring.recv[1]
      s.ring.send[2] //= s.cons.recv_from_inter_cgra_noc
      s.cons.send_to_inter_cgra_noc //= s.ring.recv[2]
    else:
      MeshPos = mk_mesh_pos(3, 1)
      s.mesh = MeshNetworkCreditRTL(PktType, MeshPos, 3, 1,
                                    vc = num_noc_vcs, credit_line = 2)

      # Node 0: Host injects the CSR write on the Ctrl VC; other VCs idle.
      s.host_src  = TestSrcRTL(PktType, host_pkts)
      s.host_sink = [TestSinkRTL(PktType, []) for _ in range(num_noc_vcs)]
      for v in range(num_noc_vcs):
        s.mesh.send[0][v] //= s.host_sink[v].recv
        if v == kVcCtrl:
          s.host_src.send //= s.mesh.recv[0][v]
        else:
          s.mesh.recv[0][v].val //= 0
          s.mesh.recv[0][v].msg //= PktType()

      for v in range(num_noc_vcs):
        s.mesh.send[1][v] //= s.prod.recv_from_inter_cgra_noc[v]
        s.prod.send_to_inter_cgra_noc[v] //= s.mesh.recv[1][v]
        s.mesh.send[2][v] //= s.cons.recv_from_inter_cgra_noc[v]
        s.cons.send_to_inter_cgra_noc[v] //= s.mesh.recv[2][v]

    # Node 1: Producer wrapper (stream_out -> NoC Req class -> Node 2).

    # Delay producer stream slightly so the stream-route CSR write arrives first.
    s.prod_src = TestSrcRTL(DataType, producer_stream_msgs, initial_delay = 10)
    s.prod_src.send //= s.prod.recv_stream_data

    # Tie off unused producer ports.
    s.prod.send_cfg_write.rdy   //= 1
    s.prod.send_launch.rdy      //= 1
    s.prod.send_mem_rd_resp.rdy //= 1
    s.prod.send_stream_data.rdy //= 1
    s.prod.recv_mem_rd_req.val  //= 0
    s.prod.recv_mem_rd_req.msg  //= DataAddrType(0)
    s.prod.recv_mem_wr_req.val  //= 0
    s.prod.recv_mem_wr_req.msg  //= AccelMemWrType(DataAddrType(0), DataType())
    s.prod.recv_done.val        //= 0
    s.prod.recv_done.msg        //= b1(0)

    # Node 2: Consumer wrapper (NoC Req class -> send_stream_data -> sink).
    s.cons_sink = TestSinkRTL(DataType, expected_consumer_msgs)
    s.cons.send_stream_data //= s.cons_sink.recv

    # Tie off unused consumer ports.
    s.cons.send_cfg_write.rdy   //= 1
    s.cons.send_launch.rdy      //= 1
    s.cons.send_mem_rd_resp.rdy //= 1
    s.cons.recv_mem_rd_req.val  //= 0
    s.cons.recv_mem_rd_req.msg  //= DataAddrType(0)
    s.cons.recv_mem_wr_req.val  //= 0
    s.cons.recv_mem_wr_req.msg  //= AccelMemWrType(DataAddrType(0), DataType())
    s.cons.recv_done.val        //= 0
    s.cons.recv_done.msg        //= b1(0)
    s.cons.recv_stream_data.val //= 0
    s.cons.recv_stream_data.msg //= DataType()

  def done(s):
    return s.host_src.done() and s.prod_src.done() and s.cons_sink.done()


@pytest.mark.parametrize('num_noc_vcs', [1, NOC_NUM_VCS])
def test_noc_accel_stream_producer_consumer_e2e(cmdline_opts, num_noc_vcs):
  """Configures Node 1 -> Node 2 stream route and streams tokens."""
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType     = mk_ctrl(4, 2, 5, 5, 16)
  CtrlAddrType = mk_bits(4)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(3, 1, 4, 4, PayloadType)

  # Host sets Node 1's outbound stream destination to Node 2 by writing
  # the NI-reserved CSR (data_addr = all ones) with data = 2.
  host_pkts = [
      PktType(0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
              PayloadType(CMD_CONFIG, DataType(2, 1),
                          ni_stream_route_reg(DataAddrType), CtrlType(), 0, 0)),
  ]
  stream_vals = [DataType(11, 1), DataType(22, 1), DataType(33, 1), DataType(44, 1)]

  th = StreamTwoNodeHarness(PktType, DataType, DataAddrType,
                            host_pkts, stream_vals, stream_vals,
                            num_noc_vcs = num_noc_vcs)
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['prod', 'cons'])
  th.elaborate()
  th.apply(DefaultPassGroup())
  th.sim_reset()

  ncycles = 0
  while not th.done() and ncycles < 150:
    th.sim_tick()
    ncycles += 1
  assert ncycles < 150, "Stream E2E simulation timed out."


@pytest.mark.parametrize('num_noc_vcs', [1, NOC_NUM_VCS])
def test_noc_accel_stream_wrapper_yosys_synth(tmp_path, cmdline_opts, num_noc_vcs):
  """Translates streaming NoCAccelWrapperRTL to Verilog and synthesizes with Yosys."""
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType     = mk_ctrl(4, 2, 5, 5, 16)
  CtrlAddrType = mk_bits(4)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(3, 1, 4, 4, PayloadType)

  controller2addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95]}
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (2, 0)}

  sv_file = tmp_path / "NoCAccelWrapperStreamRTL_synth__pickled.v"
  dut = NoCAccelWrapperRTL(PktType, 1, 3, controller2addr_map, idTo2d_map,
                           enable_stream_ports = True,
                           num_noc_vcs = num_noc_vcs)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "NoCAccelWrapperStreamRTL_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())

  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"

  synth_with_yosys_slang(sv_file, "NoCAccelWrapperStreamRTL_synth")

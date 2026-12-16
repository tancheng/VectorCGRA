"""
=========================================================================
NoCAccelStream_test.py
=========================================================================
Tests direct zero-copy NoC streaming (CMD_STREAM_DATA on VC 3) and
runtime stream route configuration (CMD_CONFIG to the NI-reserved CSR) across
NoCAccelWrapperRTL nodes on RingNetworkRTL, including --test-verilog
and Yosys synthesis.

Author : Cheng Tan
"""

import shutil
import subprocess

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from pymtl3_net.ocnlib.ifcs.positions import mk_ring_pos
from pymtl3_net.ringnet.RingNetworkRTL import RingNetworkRTL

from ..NoCAccelWrapperRTL import NoCAccelWrapperRTL, ni_stream_route_reg
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.cmd_type import CMD_CONFIG, CMD_STREAM_DATA
from ...lib.messages import (mk_accel_mem_wr_req, mk_cgra_payload, mk_ctrl,
                             mk_data, mk_inter_cgra_pkt)


class StreamTwoNodeHarness(Component):
  """3-node Ring: Node 0 (Host injector) -> Node 1 (Producer) -> Node 2 (Consumer)."""

  def construct(s, PktType, DataType, DataAddrType,
                host_pkts, producer_stream_msgs, expected_consumer_msgs):

    AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)
    controller2addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95]}
    idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (2, 0)}

    RingPos = mk_ring_pos(3)
    s.ring = RingNetworkRTL(PktType, RingPos, 3, 1)

    # Node 0: Host injects the stream-route CSR write (CMD_CONFIG) to Node 1.
    s.host_src  = TestSrcRTL(PktType, host_pkts)
    s.host_sink = TestSinkRTL(PktType, [])
    s.host_src.send //= s.ring.recv[0]
    s.ring.send[0]  //= s.host_sink.recv

    # Node 1: Producer wrapper (stream_out -> NoC VC 3 -> Node 2).
    s.prod = NoCAccelWrapperRTL(PktType, 1, 3, controller2addr_map, idTo2d_map,
                                enable_stream_ports = True)
    s.prod.node_id //= 1
    s.ring.send[1] //= s.prod.recv_from_inter_cgra_noc
    s.prod.send_to_inter_cgra_noc //= s.ring.recv[1]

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

    # Node 2: Consumer wrapper (NoC VC 3 -> send_stream_data -> sink).
    s.cons = NoCAccelWrapperRTL(PktType, 1, 3, controller2addr_map, idTo2d_map,
                                enable_stream_ports = True)
    s.cons.node_id //= 2
    s.ring.send[2] //= s.cons.recv_from_inter_cgra_noc
    s.cons.send_to_inter_cgra_noc //= s.ring.recv[2]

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


def test_noc_accel_stream_producer_consumer_e2e(cmdline_opts):
  """Configures Node 1 -> Node 2 stream route and streams tokens over VC 3."""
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
                            host_pkts, stream_vals, stream_vals)
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['prod', 'cons'])
  th.elaborate()
  th.apply(DefaultPassGroup())
  th.sim_reset()

  ncycles = 0
  while not th.done() and ncycles < 150:
    th.sim_tick()
    ncycles += 1
  assert ncycles < 150, "Stream E2E simulation timed out."


def test_noc_accel_stream_wrapper_yosys_synth(tmp_path, cmdline_opts):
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
                           enable_stream_ports = True)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "NoCAccelWrapperStreamRTL_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())

  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"

  sv2v_bin  = shutil.which("sv2v")
  yosys_bin = shutil.which("yosys")
  if sv2v_bin is None or yosys_bin is None:
    pytest.skip("sv2v or yosys not found on PATH; Verilog translation succeeded.")

  v_file = tmp_path / "NoCAccelWrapperStreamRTL_synth_sv2v.v"
  with open(v_file, "w") as out_f:
    subprocess.run([sv2v_bin, str(sv_file)], stdout = out_f, check = True)

  yosys_script = (
      f"read_verilog {v_file}; "
      f"hierarchy -check -top NoCAccelWrapperStreamRTL_synth; "
      f"synth -top NoCAccelWrapperStreamRTL_synth; "
      f"stat"
  )
  res = subprocess.run([yosys_bin, "-p", yosys_script],
                       capture_output = True, text = True, check = True)
  assert "cells" in res.stdout

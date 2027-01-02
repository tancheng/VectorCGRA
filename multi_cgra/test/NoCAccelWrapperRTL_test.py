"""
=========================================================================
NoCAccelWrapperRTL_test.py
=========================================================================
Unit, Verilog translation, and Yosys synthesis tests for
NoCAccelWrapperRTL.

Author : Cheng Tan
"""

import os

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..NoCAccelWrapperRTL import NoCAccelWrapperRTL, ni_stream_route_reg
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.cmd_type import (CMD_CONFIG, CMD_LAUNCH,
                             CMD_COMPLETE, CMD_LOAD_REQUEST,
                             CMD_LOAD_RESPONSE, CMD_PAUSE,
                             CMD_STORE_ACK, CMD_STORE_REQUEST,
                             STORE_ACK_OPAQUE_BIT)

STORE_ACK_OPQ = 1 << STORE_ACK_OPAQUE_BIT
from ...lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                             mk_accel_mem_wr_req, mk_cgra_payload, mk_ctrl,
                             mk_data, mk_inter_cgra_pkt)
from ...lib.util.yosys_synth import synth_with_yosys_slang


#-------------------------------------------------------------------------
# TestHarness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s,
                InterCgraPktType,
                multi_cgra_rows,
                multi_cgra_columns,
                controller2addr_map,
                idTo2d_map,
                node_id,
                from_noc_pkts,
                expected_cfg_writes,
                expected_launches,
                expected_rd_resps,
                rd_req_msgs,
                wr_req_msgs,
                done_msgs,
                expected_to_noc_pkts):

    CgraPayloadType = InterCgraPktType.get_field_type('payload')
    DataType        = CgraPayloadType.get_field_type('data')
    DataAddrType    = CgraPayloadType.get_field_type('data_addr')
    AccelCfgType    = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrType  = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdType  = mk_accel_mem_rd_resp(DataAddrType, DataType)

    s.src_from_noc = TestSrcRTL(InterCgraPktType, from_noc_pkts)
    s.src_rd_req   = TestSrcRTL(DataAddrType, rd_req_msgs)
    s.src_wr_req   = TestSrcRTL(AccelMemWrType, wr_req_msgs)
    s.src_done     = TestSrcRTL(b1, done_msgs)

    s.sink_cfg_write = TestSinkRTL(AccelCfgType, expected_cfg_writes)
    s.sink_launch    = TestSinkRTL(b1, expected_launches)
    s.sink_rd_resp   = TestSinkRTL(AccelMemRdType, expected_rd_resps)
    s.sink_to_noc    = TestSinkRTL(InterCgraPktType, expected_to_noc_pkts)

    s.dut = NoCAccelWrapperRTL(InterCgraPktType,
                               multi_cgra_rows,
                               multi_cgra_columns,
                               controller2addr_map,
                               idTo2d_map)

    s.dut.node_id //= node_id

    s.src_from_noc.send //= s.dut.recv_from_inter_cgra_noc
    s.dut.send_to_inter_cgra_noc //= s.sink_to_noc.recv

    s.dut.send_cfg_write   //= s.sink_cfg_write.recv
    s.dut.send_launch      //= s.sink_launch.recv
    s.dut.send_mem_rd_resp //= s.sink_rd_resp.recv

    s.src_rd_req.send //= s.dut.recv_mem_rd_req
    s.src_wr_req.send //= s.dut.recv_mem_wr_req
    s.src_done.send   //= s.dut.recv_done

  def done(s):
    return (s.src_from_noc.done() and
            s.src_rd_req.done() and
            s.src_wr_req.done() and
            s.src_done.done() and
            s.sink_cfg_write.done() and
            s.sink_launch.done() and
            s.sink_rd_resp.done() and
            s.sink_to_noc.done())

  def line_trace(s):
    return s.dut.line_trace()


#-------------------------------------------------------------------------
# Helper
#-------------------------------------------------------------------------

def run_sim(test_harness, max_cycles = 100):
  test_harness.elaborate()
  test_harness.apply(DefaultPassGroup())
  test_harness.sim_reset()

  ncycles = 0
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1

  assert ncycles < max_cycles, f"Simulation timed out after {max_cycles} cycles."
  test_harness.sim_tick()
  test_harness.sim_tick()


def mk_common_types(cgra_rows = 2, cgra_cols = 2, num_tiles = 4,
                    data_mem_size_global = 128, ctrl_mem_size = 16):
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType     = mk_ctrl(4, 2, 5, 5, 16)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(cgra_cols, cgra_rows, num_tiles, 4, PayloadType)
  return DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType


#-------------------------------------------------------------------------
# Tests
#-------------------------------------------------------------------------

def test_noc_accel_wrapper_inbound(cmdline_opts):
  """Tests inbound NoC decoding: CMD_CONFIG (CSR write), CMD_LAUNCH, LOAD_RESPONSE, and drop."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelCfgType   = mk_accel_cfg_write(DataAddrType, DataType)
  AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)

  controller2addr_map = {
      0: [0, 31],
      1: [32, 63],
      2: [64, 95],
      3: [96, 127],
  }
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  from_noc_pkts = [
      # CSR[0] = 16
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_CONFIG, DataType(16, 1), 0, CtrlType(), 0, 0)),
      # CSR[3] = 256
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_CONFIG, DataType(256, 1), 3, CtrlType(), 0, 0)),
      # NI-reserved CSR (all ones): consumed by the NI, never forwarded to
      # the accelerator (expected_cfg_writes below excludes it).
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_CONFIG, DataType(2, 1),
                          ni_stream_route_reg(DataAddrType), CtrlType(), 0, 0)),
      # Launch
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_LAUNCH, DataType(0, 0), 0, CtrlType(), 0, 0)),
      # Unrecognized command (must be safely drained without stalling)
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_PAUSE, DataType(0, 0), 0, CtrlType(), 0, 0)),
      # Remote load response
      PktType(2, 3, 0, 1, 1, 1, 0, 0, 0, 0, 2,
              PayloadType(CMD_LOAD_RESPONSE, DataType(42, 1), 70, CtrlType(), 0, 0)),
  ]

  th = TestHarness(
      PktType, 2, 2, controller2addr_map, idTo2d_map, node_id = 3,
      from_noc_pkts       = from_noc_pkts,
      expected_cfg_writes = [AccelCfgType(0, DataType(16, 1)),
                             AccelCfgType(3, DataType(256, 1))],
      expected_launches   = [b1(1)],
      expected_rd_resps   = [AccelMemRdType(70, DataType(42, 1))],
      rd_req_msgs         = [],
      wr_req_msgs         = [],
      done_msgs           = [],
      expected_to_noc_pkts = [],
  )
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


def test_noc_accel_wrapper_outbound_load_store_done(cmdline_opts):
  """Tests outbound address-routed LOAD/STORE requests and COMPLETE to CPU."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  controller2addr_map = {
      0: [0, 31],
      1: [32, 63],
      2: [64, 95],
      3: [96, 127],
  }
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  # Test remote load requests routed to CGRA 0 (addr=5) and CGRA 2 (addr=70).
  th_rd = TestHarness(
      PktType, 2, 2, controller2addr_map, idTo2d_map, node_id = 3,
      from_noc_pkts       = [],
      expected_cfg_writes = [],
      expected_launches   = [],
      expected_rd_resps   = [],
      rd_req_msgs         = [DataAddrType(5), DataAddrType(70)],
      wr_req_msgs         = [],
      done_msgs           = [],
      expected_to_noc_pkts = [
          PktType(3, 0, 1, 1, 0, 0, 0, 0, 0, 0, 1,
                  PayloadType(CMD_LOAD_REQUEST, DataType(), 5, CtrlType(), 0, 0)),
          PktType(3, 2, 1, 1, 0, 1, 0, 0, 0, 0, 1,
                  PayloadType(CMD_LOAD_REQUEST, DataType(), 70, CtrlType(), 0, 0)),
      ],
  )
  th_rd = config_model_with_cmdline_opts(th_rd, cmdline_opts, duts = ['dut'])
  run_sim(th_rd)

  # Test remote store request routed to CGRA 1 (addr=40).
  th_wr = TestHarness(
      PktType, 2, 2, controller2addr_map, idTo2d_map, node_id = 3,
      from_noc_pkts       = [],
      expected_cfg_writes = [],
      expected_launches   = [],
      expected_rd_resps   = [],
      rd_req_msgs         = [],
      wr_req_msgs         = [AccelMemWrType(40, DataType(123, 1))],
      done_msgs           = [],
      expected_to_noc_pkts = [
          PktType(3, 1, 1, 1, 1, 0, 0, 0, 0, STORE_ACK_OPQ, 1,
                  PayloadType(CMD_STORE_REQUEST, DataType(123, 1), 40, CtrlType(), 0, 0)),
      ],
  )
  th_wr = config_model_with_cmdline_opts(th_wr, cmdline_opts, duts = ['dut'])
  run_sim(th_wr)

  # Test completion notification routed back to CPU node (node 0 at (0, 0), VC 0).
  th_done = TestHarness(
      PktType, 2, 2, controller2addr_map, idTo2d_map, node_id = 3,
      from_noc_pkts       = [],
      expected_cfg_writes = [],
      expected_launches   = [],
      expected_rd_resps   = [],
      rd_req_msgs         = [],
      wr_req_msgs         = [],
      done_msgs           = [b1(1)],
      expected_to_noc_pkts = [
          PktType(3, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_COMPLETE, DataType(), 0, CtrlType(), 0, 0)),
      ],
  )
  th_done = config_model_with_cmdline_opts(th_done, cmdline_opts, duts = ['dut'])
  run_sim(th_done)


def test_noc_accel_wrapper_single_spm_node(cmdline_opts):
  """Tests 1x2 topology where only node 0 has SPM (single entry addr map)."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types(cgra_rows = 1, cgra_cols = 2, data_mem_size_global = 32)
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  controller2addr_map = {0: [0, 31]}
  idTo2d_map = {0: (0, 0), 1: (1, 0)}

  th = TestHarness(
      PktType, 1, 2, controller2addr_map, idTo2d_map, node_id = 1,
      from_noc_pkts       = [],
      expected_cfg_writes = [],
      expected_launches   = [],
      expected_rd_resps   = [],
      rd_req_msgs         = [],
      wr_req_msgs         = [AccelMemWrType(12, DataType(77, 1))],
      done_msgs           = [],
      expected_to_noc_pkts = [
          PktType(1, 0, 1, 0, 0, 0, 0, 0, 0, STORE_ACK_OPQ, 1,
                  PayloadType(CMD_STORE_REQUEST, DataType(77, 1), 12, CtrlType(), 0, 0)),
      ],
  )
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


@pytest.mark.parametrize('num_noc_vcs', [1, 3])
def test_noc_accel_wrapper_yosys_synth(tmp_path, cmdline_opts, num_noc_vcs):
  """Translates NoCAccelWrapperRTL to Verilog and synthesizes with yosys-slang."""
  _, _, _, _, _, PktType = mk_common_types()
  controller2addr_map = {
      0: [0, 31],
      1: [32, 63],
      2: [64, 95],
      3: [96, 127],
  }
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  sv_file = tmp_path / "NoCAccelWrapperRTL_synth__pickled.v"
  dut = NoCAccelWrapperRTL(PktType, 2, 2, controller2addr_map, idTo2d_map,
                           num_noc_vcs = num_noc_vcs)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "NoCAccelWrapperRTL_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())

  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"

  synth_with_yosys_slang(sv_file, "NoCAccelWrapperRTL_synth")


def test_noc_accel_wrapper_invalid_addr_map():
  """Rejects misaligned or overlapping controller2addr_map regions.
  Regions of different sizes are allowed (#415 follow-up)."""
  _, _, _, _, _, PktType = mk_common_types()
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  # Misaligned start address (16 is not a multiple of 32).
  with pytest.raises(AssertionError, match = "not aligned"):
    dut = NoCAccelWrapperRTL(PktType, 2, 2, {0: [16, 47], 1: [48, 79]}, idTo2d_map)
    dut.elaborate()

  # A 64-word region overlapping a 32-word one.
  with pytest.raises(AssertionError, match = "overlaps"):
    dut = NoCAccelWrapperRTL(PktType, 2, 2, {0: [0, 31], 1: [0, 63]}, idTo2d_map)
    dut.elaborate()

  # Mixed region lengths (32 vs 64) now elaborate.
  NoCAccelWrapperRTL(PktType, 2, 2, {0: [0, 31], 1: [64, 127]},
                     idTo2d_map).elaborate()


def test_noc_accel_wrapper_no_hol_deadlock(cmdline_opts):
  """Filling ctrl_in_q (CMD_CONFIG + CMD_LAUNCH) must not stall a following CMD_LOAD_RESPONSE."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  controller2addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95], 3: [96, 127]}
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  dut = NoCAccelWrapperRTL(PktType, 2, 2, controller2addr_map, idTo2d_map)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  cfg_pkt    = PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
                       PayloadType(CMD_CONFIG, DataType(16, 1), 0, CtrlType(), 0, 0))
  launch_pkt = PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
                       PayloadType(CMD_LAUNCH, DataType(), 0, CtrlType(), 0, 0))
  resp_pkt   = PktType(2, 3, 0, 1, 1, 1, 0, 0, 0, 0, 2,
                       PayloadType(CMD_LOAD_RESPONSE, DataType(99, 1), 70, CtrlType(), 0, 0))

  # Tie off outbound ports and keep both control consumers backpressured
  # (simulating a busy accelerator waiting on a remote load response).
  dut.node_id                    @= 3
  dut.send_cfg_write.rdy         @= 0
  dut.send_launch.rdy            @= 0
  dut.send_mem_rd_resp.rdy       @= 1
  dut.send_to_inter_cgra_noc.rdy @= 1
  dut.recv_mem_rd_req.val        @= 0
  dut.recv_mem_wr_req.val        @= 0
  dut.recv_mem_wr_req.msg        @= AccelMemWrType(DataAddrType(0), DataType())
  dut.recv_done.val              @= 0

  # Fill ctrl_in_q to capacity (depth 2: CMD_CONFIG + CMD_LAUNCH), then inject
  # LOAD_RESPONSE. Even with ctrl_in_q full, LOAD_RESPONSE enters resp_in_q.
  for pkt in [cfg_pkt, launch_pkt, resp_pkt]:
    dut.recv_from_inter_cgra_noc.val @= 1
    dut.recv_from_inter_cgra_noc.msg @= pkt
    dut.sim_eval_combinational()
    assert dut.recv_from_inter_cgra_noc.rdy == 1
    dut.sim_tick()

  dut.recv_from_inter_cgra_noc.val @= 0
  # LOAD_RESPONSE must emerge even though ctrl_in_q is full and blocked!
  got_resp = None
  for _ in range(5):
    dut.sim_eval_combinational()
    if dut.send_mem_rd_resp.val:
      got_resp = (int(dut.send_mem_rd_resp.msg.addr),
                  int(dut.send_mem_rd_resp.msg.data.payload))
      break
    dut.sim_tick()

  assert got_resp == (70, 99), f"Expected (70, 99), got {got_resp}"
  assert dut.send_cfg_write.val == 1, "Blocked CMD_CONFIG should still be at head of ctrl_in_q."


def test_noc_accel_wrapper_store_before_complete_under_stall(cmdline_opts):
  """CMD_COMPLETE must not overtake a store buffered inside XbarRTL under NoC stall."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  controller2addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95], 3: [96, 127]}
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  dut = NoCAccelWrapperRTL(PktType, 2, 2, controller2addr_map, idTo2d_map)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  dut.node_id                    @= 3
  dut.recv_from_inter_cgra_noc.val @= 0
  dut.send_cfg_write.rdy         @= 1
  dut.send_launch.rdy            @= 1
  dut.send_mem_rd_resp.rdy       @= 1
  dut.recv_mem_rd_req.val        @= 0

  # Stall NoC output while injecting a store followed by done.
  dut.send_to_inter_cgra_noc.rdy @= 0
  dut.recv_mem_wr_req.val        @= 1
  dut.recv_mem_wr_req.msg        @= AccelMemWrType(40, DataType(123, 1))
  dut.recv_done.val              @= 0
  dut.sim_eval_combinational()
  assert dut.recv_mem_wr_req.rdy == 1
  dut.sim_tick()

  dut.recv_mem_wr_req.val @= 0
  dut.recv_done.val       @= 1
  dut.recv_done.msg       @= b1(1)
  dut.sim_eval_combinational()
  assert dut.recv_done.rdy == 1
  dut.sim_tick()

  dut.recv_done.val @= 0
  # Keep NoC stalled for 3 cycles so store enters XbarRTL's internal FIFO.
  for _ in range(3):
    dut.sim_tick()

  # Release NoC backpressure and collect emitted packet commands.
  # CMD_COMPLETE must stay held even after CMD_STORE_REQUEST leaves, until
  # CMD_STORE_ACK returns (#382).
  dut.send_to_inter_cgra_noc.rdy @= 1
  emitted_cmds = []
  ack_sent = False
  for _ in range(25):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc.val:
      cmd = int(dut.send_to_inter_cgra_noc.msg.payload.cmd)
      emitted_cmds.append(cmd)
    if (emitted_cmds == [CMD_STORE_REQUEST]) and not ack_sent:
      # Verify CMD_COMPLETE does not fire before CMD_STORE_ACK arrives.
      dut.sim_tick()
      for _ in range(3):
        dut.sim_eval_combinational()
        assert not dut.send_to_inter_cgra_noc.val, \
            "CMD_COMPLETE must wait for CMD_STORE_ACK"
        dut.sim_tick()
      dut.recv_from_inter_cgra_noc.val @= 1
      dut.recv_from_inter_cgra_noc.msg @= PktType(
          1, 3, 1, 0, 1, 1, 0, 0, 0, STORE_ACK_OPQ, 0,
          PayloadType(CMD_STORE_ACK, DataType(), 40, CtrlType(), 0, 0))
      dut.sim_eval_combinational()
      assert dut.recv_from_inter_cgra_noc.rdy == 1
      dut.sim_tick()
      dut.recv_from_inter_cgra_noc.val @= 0
      ack_sent = True
      continue
    dut.sim_tick()
    if len(emitted_cmds) == 2:
      break

  assert emitted_cmds == [CMD_STORE_REQUEST, CMD_COMPLETE], \
      f"Expected [STORE, COMPLETE], got {emitted_cmds}"


def _run_same_cycle_store_and_done(cmdline_opts, stall_cycles, num_prior_stores):
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  controller2addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95], 3: [96, 127]}
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  dut = NoCAccelWrapperRTL(PktType, 2, 2, controller2addr_map, idTo2d_map)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  dut.node_id                      @= 3
  dut.recv_from_inter_cgra_noc.val @= 0
  dut.send_cfg_write.rdy           @= 1
  dut.send_launch.rdy              @= 1
  dut.send_mem_rd_resp.rdy         @= 1
  dut.recv_mem_rd_req.val          @= 0
  dut.send_to_inter_cgra_noc.rdy   @= 1 if stall_cycles == 0 else 0

  emitted_cmds = []
  acks_to_send = []
  def tick():
    has_ack = len(acks_to_send) > 0
    if has_ack:
      dut.recv_from_inter_cgra_noc.val @= 1
      dut.recv_from_inter_cgra_noc.msg @= acks_to_send[0]
    else:
      dut.recv_from_inter_cgra_noc.val @= 0
    dut.sim_eval_combinational()
    ack_consumed = has_ack and bool(dut.recv_from_inter_cgra_noc.rdy)
    if dut.send_to_inter_cgra_noc.val & dut.send_to_inter_cgra_noc.rdy:
      cmd = int(dut.send_to_inter_cgra_noc.msg.payload.cmd)
      emitted_cmds.append(cmd)
      if cmd == CMD_STORE_REQUEST:
        acks_to_send.append(PktType(
            1, 3, 1, 0, 1, 1, 0, 0, 0, STORE_ACK_OPQ, 0,
            PayloadType(CMD_STORE_ACK, DataType(),
                        dut.send_to_inter_cgra_noc.msg.payload.data_addr,
                        CtrlType(), 0, 0)))
    if ack_consumed:
      acks_to_send.pop(0)
    dut.sim_tick()

  # Optionally back up the store path first so the final store sits behind
  # earlier ones while done becomes eligible.
  for i in range(num_prior_stores):
    dut.recv_mem_wr_req.val @= 1
    dut.recv_mem_wr_req.msg @= AccelMemWrType(32 + i, DataType(i, 1))
    dut.recv_done.val       @= 0
    dut.sim_eval_combinational()
    assert dut.recv_mem_wr_req.rdy == 1
    tick()

  # The final store and done handshake in the SAME cycle (allowed by the
  # accelerator-side contract).
  dut.recv_mem_wr_req.val @= 1
  dut.recv_mem_wr_req.msg @= AccelMemWrType(40, DataType(123, 1))
  dut.recv_done.val       @= 1
  dut.recv_done.msg       @= b1(1)
  dut.sim_eval_combinational()
  assert dut.recv_mem_wr_req.rdy == 1
  assert dut.recv_done.rdy == 1
  tick()
  dut.recv_mem_wr_req.val @= 0
  dut.recv_done.val       @= 0

  num_expected = num_prior_stores + 2
  for cycle in range(30):
    if cycle >= stall_cycles:
      dut.send_to_inter_cgra_noc.rdy @= 1
    tick()
    if len(emitted_cmds) == num_expected:
      break

  expected = [CMD_STORE_REQUEST] * (num_prior_stores + 1) + [CMD_COMPLETE]
  assert emitted_cmds == expected, \
      f"Expected {expected}, got {emitted_cmds}"


def test_noc_accel_wrapper_same_cycle_store_and_done(cmdline_opts):
  """A store handshaken in the same cycle as done must still precede
  CMD_COMPLETE, with and without NoC backpressure."""
  for stall_cycles in [0, 3]:
    for num_prior_stores in [0, 2]:
      _run_same_cycle_store_and_done(cmdline_opts, stall_cycles,
                                     num_prior_stores)


def test_noc_accel_wrapper_val_independent_of_rdy(cmdline_opts):
  """Forward val/msg must not depend on downstream rdy (no val <- rdy path).

  Checks both directions: the accelerator-facing send_cfg_write and the
  NoC-facing send_to_inter_cgra_noc keep the same val/msg whether the
  consumer is ready or not.
  """
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  controller2addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95], 3: [96, 127]}
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  dut = NoCAccelWrapperRTL(PktType, 2, 2, controller2addr_map, idTo2d_map)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  dut.node_id                    @= 3
  dut.send_cfg_write.rdy         @= 0
  dut.send_launch.rdy            @= 0
  dut.send_mem_rd_resp.rdy       @= 0
  dut.send_to_inter_cgra_noc.rdy @= 0
  dut.recv_mem_wr_req.val        @= 0
  dut.recv_mem_wr_req.msg        @= AccelMemWrType(DataAddrType(0), DataType())
  dut.recv_done.val              @= 0
  dut.recv_done.msg              @= 0

  # Enqueue one CMD_CONFIG (CSR[5] = 7) and one remote load request (addr 70).
  dut.recv_from_inter_cgra_noc.val @= 1
  dut.recv_from_inter_cgra_noc.msg @= PktType(
      0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
      PayloadType(CMD_CONFIG, DataType(7, 1), 5, CtrlType(), 0, 0))
  dut.recv_mem_rd_req.val @= 1
  dut.recv_mem_rd_req.msg @= DataAddrType(70)
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc.rdy == 1
  assert dut.recv_mem_rd_req.rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc.val @= 0
  dut.recv_mem_rd_req.val          @= 0

  # Let the load request reach the crossbar output.
  for _ in range(4):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc.val:
      break
    dut.sim_tick()

  for rdy in [0, 1, 0]:
    dut.send_cfg_write.rdy         @= rdy
    dut.send_to_inter_cgra_noc.rdy @= rdy
    dut.sim_eval_combinational()
    assert dut.send_cfg_write.val == 1
    assert int(dut.send_cfg_write.msg.reg_addr) == 5
    assert int(dut.send_cfg_write.msg.data.payload) == 7
    assert dut.send_to_inter_cgra_noc.val == 1
    assert dut.send_to_inter_cgra_noc.msg.payload.cmd == CMD_LOAD_REQUEST
    assert int(dut.send_to_inter_cgra_noc.msg.payload.data_addr) == 70
    assert int(dut.send_to_inter_cgra_noc.msg.dst) == 2


#-------------------------------------------------------------------------
# Per-VC NoC interface (#397)
#-------------------------------------------------------------------------

class VcTestHarness(Component):
  """Drives each NoC VC from its own source and checks each VC's egress
  in its own sink, so class -> VC placement is verified exactly."""

  def construct(s, InterCgraPktType, num_noc_vcs,
                controller2addr_map, idTo2d_map, node_id,
                from_noc_pkts, to_noc_pkts,
                expected_cfg_writes, expected_launches, expected_rd_resps,
                rd_req_msgs, wr_req_msgs, done_msgs,
                cfg_sink_initial_delay = 0,
                done_initial_delay = 0):

    CgraPayloadType = InterCgraPktType.get_field_type('payload')
    DataType        = CgraPayloadType.get_field_type('data')
    DataAddrType    = CgraPayloadType.get_field_type('data_addr')
    AccelCfgType    = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrType  = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdType  = mk_accel_mem_rd_resp(DataAddrType, DataType)

    s.dut = NoCAccelWrapperRTL(InterCgraPktType, 2, 2,
                               controller2addr_map, idTo2d_map,
                               num_noc_vcs = num_noc_vcs)
    s.dut.node_id //= node_id

    s.src_from_noc = [TestSrcRTL(InterCgraPktType, from_noc_pkts[v])
                      for v in range(num_noc_vcs)]
    s.sink_to_noc  = [TestSinkRTL(InterCgraPktType, to_noc_pkts[v])
                      for v in range(num_noc_vcs)]
    for v in range(num_noc_vcs):
      s.src_from_noc[v].send         //= s.dut.recv_from_inter_cgra_noc[v]
      s.dut.send_to_inter_cgra_noc[v] //= s.sink_to_noc[v].recv

    s.src_rd_req = TestSrcRTL(DataAddrType, rd_req_msgs)
    s.src_wr_req = TestSrcRTL(AccelMemWrType, wr_req_msgs)
    s.src_done   = TestSrcRTL(b1, done_msgs,
                              initial_delay = done_initial_delay)
    s.src_rd_req.send //= s.dut.recv_mem_rd_req
    s.src_wr_req.send //= s.dut.recv_mem_wr_req
    s.src_done.send   //= s.dut.recv_done

    s.sink_cfg_write = TestSinkRTL(AccelCfgType, expected_cfg_writes,
                                   initial_delay = cfg_sink_initial_delay)
    s.sink_launch    = TestSinkRTL(b1, expected_launches)
    s.sink_rd_resp   = TestSinkRTL(AccelMemRdType, expected_rd_resps)
    s.dut.send_cfg_write   //= s.sink_cfg_write.recv
    s.dut.send_launch      //= s.sink_launch.recv
    s.dut.send_mem_rd_resp //= s.sink_rd_resp.recv

  def done(s):
    return (all(src.done() for src in s.src_from_noc) and
            all(sink.done() for sink in s.sink_to_noc) and
            s.src_rd_req.done() and s.src_wr_req.done() and
            s.src_done.done() and s.sink_cfg_write.done() and
            s.sink_launch.done() and s.sink_rd_resp.done())

  def line_trace(s):
    return s.dut.line_trace()


VC_ADDR_MAP = {0: [0, 31], 1: [32, 63], 2: [64, 95], 3: [96, 127]}
VC_ID_TO_2D = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}


def test_noc_accel_wrapper_3vc_class_routing(cmdline_opts):
  """With 3 VCs, Ctrl rides VC0, Req VC1, Resp VC2, and a stray memory
  request on VC1 is drained."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelCfgType   = mk_accel_cfg_write(DataAddrType, DataType)
  AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  from_noc = [
      # VC0: control.
      [PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
               PayloadType(CMD_CONFIG, DataType(16, 1), 2, CtrlType(), 0, 0)),
       PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
               PayloadType(CMD_LAUNCH, DataType(0, 0), 0, CtrlType(), 0, 0))],
      # VC1: a memory request an accelerator never serves (drained).
      [PktType(1, 3, 1, 0, 1, 1, 0, 0, 0, 0, 1,
               PayloadType(CMD_LOAD_REQUEST, DataType(), 9, CtrlType(), 0, 0))],
      # VC2: load response + store ack for the outbound store (#382).
      [PktType(2, 3, 0, 1, 1, 1, 0, 0, 0, 0, 2,
               PayloadType(CMD_LOAD_RESPONSE, DataType(42, 1), 70, CtrlType(), 0, 0)),
       PktType(1, 3, 1, 0, 1, 1, 0, 0, 0, STORE_ACK_OPQ, 2,
               PayloadType(CMD_STORE_ACK, DataType(), 40, CtrlType(), 0, 0))],
  ]
  to_noc = [
      # VC0: CMD_COMPLETE to the CPU node, after CMD_STORE_ACK returns.
      [PktType(3, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0,
               PayloadType(CMD_COMPLETE, DataType(), 0, CtrlType(), 0, 0))],
      # VC1: load then store, address-routed, vc_id = 1.
      [PktType(3, 2, 1, 1, 0, 1, 0, 0, 0, 0, 1,
               PayloadType(CMD_LOAD_REQUEST, DataType(), 70, CtrlType(), 0, 0)),
       PktType(3, 1, 1, 1, 1, 0, 0, 0, 0, STORE_ACK_OPQ, 1,
               PayloadType(CMD_STORE_REQUEST, DataType(123, 1), 40, CtrlType(), 0, 0))],
      # VC2: an accelerator never sends responses.
      [],
  ]
  th = VcTestHarness(
      PktType, 3, VC_ADDR_MAP, VC_ID_TO_2D, 3, from_noc, to_noc,
      expected_cfg_writes = [AccelCfgType(2, DataType(16, 1))],
      expected_launches   = [b1(1)],
      expected_rd_resps   = [AccelMemRdType(70, DataType(42, 1))],
      rd_req_msgs         = [DataAddrType(70)],
      wr_req_msgs         = [AccelMemWrType(40, DataType(123, 1))],
      done_msgs           = [b1(1)],
  )
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


def test_noc_accel_wrapper_complete_returns_to_launch_host(cmdline_opts):
  """CMD_COMPLETE goes back to the src of the latest CMD_LAUNCH (here a
  host bridge at node 2), not to the cpu_node_id reset default (0), the
  same policy as ControllerRTL.launch_host_id (#404)."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()

  from_noc = [
      # VC0: CMD_LAUNCH from host node 2 at (0, 1).
      [PktType(2, 3, 0, 1, 1, 1, 0, 0, 0, 0, 0,
               PayloadType(CMD_LAUNCH, DataType(0, 0), 0, CtrlType(), 0, 0))],
      [],
      [],
  ]
  to_noc = [
      # VC0: CMD_COMPLETE routed back to node 2 at (0, 1).
      [PktType(3, 2, 1, 1, 0, 1, 0, 0, 0, 0, 0,
               PayloadType(CMD_COMPLETE, DataType(), 0, CtrlType(), 0, 0))],
      [],
      [],
  ]
  th = VcTestHarness(
      PktType, 3, VC_ADDR_MAP, VC_ID_TO_2D, 3, from_noc, to_noc,
      expected_cfg_writes = [],
      expected_launches   = [b1(1)],
      expected_rd_resps   = [],
      rd_req_msgs         = [],
      wr_req_msgs         = [],
      done_msgs           = [b1(1)],
      # The accelerator finishes well after CMD_LAUNCH was accepted.
      done_initial_delay  = 10,
  )
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


def test_noc_accel_wrapper_2vc_class_routing(cmdline_opts):
  """With 2 VCs, Ctrl and Req share VC0 and Resp rides VC1 (the
  ControllerRTL 2-VC mapping)."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  from_noc = [
      [PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
               PayloadType(CMD_LAUNCH, DataType(0, 0), 0, CtrlType(), 0, 0))],
      [PktType(2, 3, 0, 1, 1, 1, 0, 0, 0, 0, 1,
               PayloadType(CMD_LOAD_RESPONSE, DataType(7, 1), 66, CtrlType(), 0, 0)),
       PktType(1, 3, 1, 0, 1, 1, 0, 0, 0, STORE_ACK_OPQ, 1,
               PayloadType(CMD_STORE_ACK, DataType(), 33, CtrlType(), 0, 0))],
  ]
  to_noc = [
      # Store first (it gates CMD_COMPLETE until CMD_STORE_ACK returns), then COMPLETE; both on VC0.
      [PktType(3, 1, 1, 1, 1, 0, 0, 0, 0, STORE_ACK_OPQ, 0,
               PayloadType(CMD_STORE_REQUEST, DataType(5, 1), 33, CtrlType(), 0, 0)),
       PktType(3, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0,
               PayloadType(CMD_COMPLETE, DataType(), 0, CtrlType(), 0, 0))],
      [],
  ]
  th = VcTestHarness(
      PktType, 2, VC_ADDR_MAP, VC_ID_TO_2D, 3, from_noc, to_noc,
      expected_cfg_writes = [],
      expected_launches   = [b1(1)],
      expected_rd_resps   = [AccelMemRdType(66, DataType(7, 1))],
      rd_req_msgs         = [],
      wr_req_msgs         = [AccelMemWrType(33, DataType(5, 1))],
      done_msgs           = [b1(1)],
  )
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


def test_noc_accel_wrapper_3vc_resp_bypasses_blocked_ctrl(cmdline_opts):
  """A stalled CSR sink backs up the Ctrl VC only: load responses on the
  Resp VC are still delivered long before the CSR writes drain."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelCfgType   = mk_accel_cfg_write(DataAddrType, DataType)
  AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)

  num_cfg  = 6
  cfg_wait = 80
  from_noc = [
      [PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
               PayloadType(CMD_CONFIG, DataType(i, 1), i, CtrlType(), 0, 0))
       for i in range(num_cfg)],
      [],
      [PktType(2, 3, 0, 1, 1, 1, 0, 0, 0, 0, 2,
               PayloadType(CMD_LOAD_RESPONSE, DataType(100 + i, 1), 64 + i,
                           CtrlType(), 0, 0))
       for i in range(4)],
  ]
  th = VcTestHarness(
      PktType, 3, VC_ADDR_MAP, VC_ID_TO_2D, 3, from_noc, [[], [], []],
      expected_cfg_writes = [AccelCfgType(i, DataType(i, 1)) for i in range(num_cfg)],
      expected_launches   = [],
      expected_rd_resps   = [AccelMemRdType(64 + i, DataType(100 + i, 1))
                             for i in range(4)],
      rd_req_msgs         = [],
      wr_req_msgs         = [],
      done_msgs           = [],
      cfg_sink_initial_delay = cfg_wait,
  )
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  th.elaborate()
  th.apply(DefaultPassGroup())
  th.sim_reset()

  resp_done_cycle = None
  ncycles = 0
  while not th.done() and ncycles < 300:
    th.sim_tick()
    ncycles += 1
    if resp_done_cycle is None and th.sink_rd_resp.done():
      resp_done_cycle = ncycles
  assert ncycles < 300, "Simulation timed out."
  assert resp_done_cycle is not None and resp_done_cycle < cfg_wait // 2, \
      f"Resp VC was blocked by the Ctrl VC (responses done at {resp_done_cycle})."

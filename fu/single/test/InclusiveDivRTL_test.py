"""
==========================================================================
InclusiveDivRTL_test.py
==========================================================================
Test cases for Divider.

Author : Jiajun Qin
  Date : May 2, 2025
"""


import pytest
import hypothesis
from hypothesis import strategies as st
from itertools import product
from pymtl3 import *
from pymtl3.stdlib.test_utils import (run_sim,
                                      config_model_with_cmdline_opts)
from ...flexible.FlexibleFuRTL import FlexibleFuRTL
from ..AdderRTL import AdderRTL
from ..ExclusiveDivRTL import ExclusiveDivRTL
from ..InclusiveDivRTL import InclusiveDivRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.messages import *
from ....lib.opt_type import *
from ....mem.const.ConstQueueRTL import ConstQueueRTL

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, ConfigType,
                data_bitwidth,
                num_inports, num_outports, data_mem_size,
                src0_msgs, src1_msgs, src_const, ctrl_msgs,
                sink_msgs):

    s.src_in0 = TestSrcRTL(DataType, src0_msgs)
    s.src_in1 = TestSrcRTL(DataType, src1_msgs)
    s.src_in2 = TestSrcRTL(DataType, src1_msgs)
    s.src_opt = TestSrcRTL(ConfigType, ctrl_msgs)
    s.sink_out = TestSinkRTL(DataType, sink_msgs)

    s.const_queue = ConstQueueRTL(DataType, src_const)
    s.dut = FunctionUnit(IntraCgraPktType, num_inports, num_outports, latency=4)
    s.dut.shared_step //= 0

    connect(s.src_in0.send, s.dut.recv_in[0])
    connect(s.src_in1.send, s.dut.recv_in[1])
    connect(s.src_in2.send, s.dut.recv_in[2])
    connect(s.dut.recv_const, s.const_queue.send_const)
    connect(s.src_opt.send, s.dut.recv_opt)
    connect(s.dut.send_out[0], s.sink_out.recv)

  def done(s):
    return s.sink_out.done()

  def line_trace(s):
    return s.dut.line_trace()

@pytest.mark.parametrize('data_bitwidth', [8, 16, 32])
def test_div(data_bitwidth, cmdline_opts):
  FU = InclusiveDivRTL
  DataType = mk_data(data_bitwidth, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 4
  num_outports = 2
  ConfigType = mk_ctrl(num_inports, num_outports)
  FuInType = mk_bits(clog2(num_inports + 1))
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType) 
  PredType      = mk_predicate(1, 1)
  src_in0       = [DataType(13, 1), DataType(9, 1), DataType(7, 1), DataType(2, 1), DataType(0, 1), DataType(0, 1)]
  src_in1       = [                 DataType(3, 1)                                                                ]
  src_const     = [DataType(1,  1), DataType(1, 1), DataType(1, 1), DataType(2, 1), DataType(0, 1), DataType(0, 1)]
  sink_out      = [DataType(0,  1), DataType(0, 1), DataType(0, 1), DataType(4, 1), DataType(3, 1), DataType(2, 1)] 
  pick_register = [FuInType(x + 1) for x in range(num_inports)]
  src_opt       = [ConfigType(OPT_DIV_INCLUSIVE_START, pick_register),
                   ConfigType(OPT_DIV_INCLUSIVE_START, pick_register),
                   ConfigType(OPT_DIV_INCLUSIVE_START, pick_register),
                   ConfigType(OPT_DIV_INCLUSIVE_END,   pick_register),
                   ConfigType(OPT_DIV_INCLUSIVE_END,   pick_register),
                   ConfigType(OPT_DIV_INCLUSIVE_END,   pick_register)]
  th = TestHarness(FU, IntraCgraPktType, DataType, ConfigType,
                   data_bitwidth,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_const, src_opt,
                   sink_out)
  run_sim(th, cmdline_opts, duts=["dut"])


@pytest.mark.parametrize("width, latency", [(8, 1), (8, 3), (32, 3)])
@pytest.mark.parametrize("start, end", [
  (OPT_DIV_INCLUSIVE_START, OPT_DIV_INCLUSIVE_END),
  (OPT_REM_INCLUSIVE_START, OPT_REM_INCLUSIVE_END),
])
def test_inclusive_stalls(width, latency, start, end, cmdline_opts):
  Data = mk_data(width, 1)
  Ctrl = mk_ctrl(2, 1)
  Payload = mk_cgra_payload(Data, b3, Ctrl, b3)
  Packet = mk_intra_cgra_pkt(1, 1, 1, Payload)
  dut = InclusiveDivRTL(Packet, 2, 1, latency=latency)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.shared_step @= 0
  dut.recv_in[1].msg @= Data(3, 1)
  dut.recv_in[1].val @= 1
  dut.recv_in[0].val @= 1
  dut.recv_opt.val @= 1

  def transfer(op, value, expected):
    dut.recv_opt.msg @= Ctrl(op, [b2(1), b2(2)], vector_factor_power=1, is_last_ctrl=1)
    dut.recv_in[0].msg @= Data(value, 1)
    for ready in (0, 0, 1):
      dut.send_out[0].rdy @= ready
      dut.sim_eval_combinational()
      handshake = (dut.recv_opt.rdy, dut.recv_in[0].rdy, dut.recv_in[1].rdy, dut.send_out[0].val)
      if tuple(map(int, handshake)) != (ready, ready, 0, 1):
        pytest.fail(f"Unexpected handshake for {op} with ready={ready}: {handshake}")
      if dut.send_out[0].msg != expected:
        pytest.fail(f"Expected {expected} for {op}, got {dut.send_out[0].msg}")
      dut.sim_tick()

  if latency == 1:
    # END must return the accepted START result even though its operands differ.
    transfer(start, 13, Data(0, 0))
    transfer(end, 0, Data(4 if end == OPT_DIV_INCLUSIVE_END else 1, 1))
    return

  # Keep two distinct results in flight while both START and END stall.
  first = (1 << width) - 2
  transfer(start, first, Data(0, 0))
  transfer(start, 9, Data(0, 1))
  transfer(end, 0, Data(first // 3 if end == OPT_DIV_INCLUSIVE_END else first % 3, 0))
  transfer(end, 0, Data(3 if end == OPT_DIV_INCLUSIVE_END else 0, 1))


def test_stalled_add_between_div_slots(cmdline_opts):
  Data = mk_data(8, 1)
  Ctrl = mk_ctrl(2, 1)
  Packet = mk_intra_cgra_pkt(1, 1, 1, mk_cgra_payload(Data, b3, Ctrl, b3))
  # Both divider implementations must coexist in the same translated tile.
  dut = FlexibleFuRTL(Packet, 2, 1, 1, [InclusiveDivRTL, AdderRTL, ExclusiveDivRTL])
  dut.set_param("top.div_0.construct", latency=3)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.recv_opt.val @= 1
  dut.recv_in[0].val @= 1
  dut.recv_in[1].val @= 1
  dut.recv_in[1].msg @= Data(3, 1)

  # The ADD occupies one pipeline slot even when its result stalls for a cycle.
  for op, value, ready, result in [
      (OPT_DIV_INCLUSIVE_START, 13, 1, 0),
      (OPT_ADD, 2, 0, 5),
      (OPT_ADD, 2, 1, 5),
      (OPT_DIV_INCLUSIVE_END, 0, 1, 4),
  ]:
    dut.recv_opt.msg @= Ctrl(op, [b2(1), b2(2)])
    dut.recv_in[0].msg @= Data(value, 1)
    dut.send_out[0].rdy @= ready
    dut.sim_eval_combinational()
    if dut.recv_opt.rdy != ready or not dut.send_out[0].val or dut.send_out[0].msg != Data(result, 1):
      pytest.fail(f"Expected {result} with ready={ready} for {op}, got {dut.send_out[0]}")
    dut.sim_tick()

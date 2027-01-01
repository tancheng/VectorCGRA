"""
==========================================================================
ExclusiveDivRTL_test.py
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
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import (run_sim,
                                      config_model_with_cmdline_opts)
from ..ExclusiveDivRTL import ExclusiveDivRTL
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
    s.dut = FunctionUnit(IntraCgraPktType, num_inports, num_outports)

    s.dut.clear //= 0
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
  FU = ExclusiveDivRTL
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
  src_in0       = [DataType(4, 1), DataType(7, 1), DataType(12, 1)]
  src_in1       = [DataType(3, 0), DataType(3, 0), DataType( 3, 0)]
  src_const     = [DataType(1, 1),                 DataType( 2, 1)]
  sink_out      = [DataType(1, 0), DataType(2, 0), DataType( 4, 0)] 
  pick_register = [FuInType(x + 1) for x in range(num_inports)]
  src_opt       = [ConfigType(OPT_DIV, pick_register),
                   ConfigType(OPT_DIV, pick_register),
                   ConfigType(OPT_DIV, pick_register)]
  th = TestHarness(FU, IntraCgraPktType, DataType, ConfigType,
                   data_bitwidth,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_const, src_opt,
                   sink_out)
  run_sim(th, cmdline_opts, duts=["dut"])


@pytest.mark.parametrize("width, latency", [(32, 4), (8, 4), (32, 5)])
@pytest.mark.parametrize("pipelined", [False, True])
def test_div_handshake(cmdline_opts, width, latency, pipelined):
  DataType = mk_data(width, 1)
  CtrlType = mk_ctrl(2, 1)
  Payload = mk_cgra_payload(DataType, mk_bits(3), CtrlType, mk_bits(3))
  Packet = mk_intra_cgra_pkt(1, 1, 1, Payload)
  dut = ExclusiveDivRTL(Packet, 2, 1, latency=latency, pipelined=pipelined)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name, f"ExclusiveDivW{width}L{latency}P{int(pipelined)}")
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.shared_step @= 0
  ports = [b2(1), b2(2)]
  dut.recv_opt.val @= 1
  dut.recv_opt.msg @= CtrlType(OPT_DIV, ports)
  dut.recv_in[0].val @= 1
  dut.recv_in[0].msg @= DataType(0, 1)
  dut.recv_in[1].val @= 0
  dut.recv_in[1].msg @= DataType(3, 1)
  dut.send_out[0].rdy @= 1

  def check(valid, fire, uses_const):
    dut.sim_eval_combinational()
    observed = tuple(int(signal) for signal in (
        dut.send_out[0].val, dut.recv_opt.rdy, dut.recv_in[0].rdy,
        dut.recv_in[1].rdy, dut.recv_const.rdy))
    expected = (valid, fire, fire, fire and not uses_const, fire and uses_const)
    if observed != expected:
      pytest.fail(f"Expected (valid, ctrl, dividend, divisor, const) {expected}, got {observed}")

  # Control arriving before the divisor must not start the iteration.
  for _ in range(latency + 1):
    check(False, False, False)
    dut.sim_tick()

  # Cancel a partially computed request and immediately reuse the divider.
  dut.recv_in[1].val @= 1
  dut.sim_tick()
  dut.clear @= 1
  dut.sim_tick()
  dut.clear @= 0

  def divide(opcode, dividend, divisor, expected, const_pred=1, vector_power=0):
    uses_const = opcode == OPT_DIV_CONST
    dut.recv_opt.msg @= CtrlType(opcode, ports, vector_factor_power=vector_power, is_last_ctrl=1)
    dut.recv_in[0].msg @= DataType(dividend, 1)
    dut.recv_in[1].msg @= DataType(divisor, 1)
    dut.recv_in[1].val @= int(not uses_const)
    dut.recv_const.msg @= DataType(divisor, const_pred)
    dut.recv_const.val @= int(uses_const)
    dut.send_out[0].rdy @= 0
    for cycle in range(latency - 1):
      if cycle == 1:
        # An operand bubble must hold the partial result and cycle count.
        dut.recv_in[0].val @= 0
        dut.recv_in[0].msg @= DataType()
        check(False, False, uses_const)
        dut.sim_tick()
        dut.recv_in[0].val @= 1
        dut.recv_in[0].msg @= DataType(dividend, 1)
      check(False, False, uses_const)
      dut.sim_tick()
    for ready in (0, 0, 1):
      dut.send_out[0].rdy @= ready
      check(True, ready, uses_const)
      if dut.send_out[0].msg != expected:
        pytest.fail(f"Expected {expected} for opcode {opcode}, got {dut.send_out[0].msg}")
      dut.sim_tick()

  largest = (1 << width) - 1
  divide(OPT_DIV, largest, 3, DataType(largest // 3, 1))
  divide(OPT_REM, largest, 37, DataType(largest % 37, 1))
  divide(OPT_REM, largest, 0, DataType(largest, 1))
  divide(OPT_DIV_CONST, 17, 3, DataType(5, 0), const_pred=0)
  # A factor of two enables only the second completed division, even under stalls.
  for pred in (0, 1):
    divide(OPT_DIV_CONST, 19, 3, DataType(6, pred), vector_power=1)

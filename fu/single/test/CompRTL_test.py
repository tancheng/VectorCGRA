"""
==========================================================================
CompRTL_test.py
==========================================================================
Test cases for functional unit Comp.

Author : Cheng Tan
  Date : November 27, 2019
"""

import pytest
from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CompRTL import CompRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.messages import *
from ....lib.opt_type import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, CtrlType,
                num_inports, num_outports, data_mem_size, src_data,
                src_ref, src_opt, sink_msgs):

    s.src_data = TestSrcRTL(DataType, src_data)
    s.src_ref = TestSrcRTL(DataType, src_ref)
    s.src_opt = TestSrcRTL(CtrlType, src_opt)
    s.sink_out = TestSinkRTL(DataType, sink_msgs)

    s.dut = FunctionUnit(IntraCgraPktType, num_inports, num_outports)

    s.src_data.send //= s.dut.recv_in[0]
    s.src_ref.send //= s.dut.recv_in[1]
    s.src_opt.send //= s.dut.recv_opt
    s.dut.send_out[0] //= s.sink_out.recv

  def done(s):
    return s.src_data.done() and s.sink_out.done()

  def line_trace(s):
    return s.dut.line_trace()

class TestHarnessConst(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, CtrlType,
                num_inports, num_outports, data_mem_size, src_data,
                src_const, src_opt, sink_msgs):

    s.src_data = TestSrcRTL(DataType, src_data)
    s.src_const = TestSrcRTL(DataType, src_const)
    s.src_opt = TestSrcRTL(CtrlType, src_opt)
    s.sink_out = TestSinkRTL(DataType, sink_msgs)

    s.dut = FunctionUnit(IntraCgraPktType, num_inports, num_outports)

    s.src_data.send //= s.dut.recv_in[0]
    s.src_const.send //= s.dut.recv_const
    s.src_opt.send //= s.dut.recv_opt
    s.dut.send_out[0] //= s.sink_out.recv

  def done(s):
    return s.src_data.done() and s.sink_out.done()

  def line_trace(s):
    return s.dut.line_trace()

def run_sim(test_harness, max_cycles = 20):
  test_harness.elaborate()
  test_harness.apply(DefaultPassGroup())
  test_harness.sim_reset()

  # Run simulation
  ncycles = 0
  print()
  print("{}:{}".format( ncycles, test_harness.line_trace()))
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print("{}:{}".format( ncycles, test_harness.line_trace()))

  # Check timeout
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

def test_Comp():
  FU = CompRTL
  DataType = mk_data(32, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 1
  CtrlType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]
  src_data = [DataType(9, 1), DataType(3, 1), DataType(3, 1)]
  src_ref =  [DataType(9, 1), DataType(5, 1), DataType(2, 1)]
  src_opt =  [CtrlType(OPT_EQ, pickRegister),
              CtrlType(OPT_LT, pickRegister),
              CtrlType(OPT_EQ, pickRegister)]
  sink_out = [DataType(1, 1), DataType(1, 1), DataType(0, 1)]
  th = TestHarness(FU, IntraCgraPktType, DataType, CtrlType, num_inports,
                   num_outports, data_mem_size, src_data, src_ref,
                   src_opt, sink_out)
  run_sim(th)

def test_Comp_const():
  FU = CompRTL
  DataType = mk_data(32, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 1
  CtrlType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]
  src_data = [DataType(5, 1), DataType(3, 1), DataType(3, 1)]
  src_const =  [DataType(4, 1), DataType(5, 1), DataType(3, 1)]
  src_opt =  [CtrlType(OPT_GTE_CONST, pickRegister),
              CtrlType(OPT_GTE_CONST, pickRegister),
              CtrlType(OPT_GTE_CONST, pickRegister)]
  sink_out = [DataType(1, 1), DataType(0, 1), DataType(1, 1)]
  th = TestHarnessConst(FU, IntraCgraPktType, DataType, CtrlType, num_inports,
                   num_outports, data_mem_size, src_data, src_const,
                   src_opt, sink_out)
  run_sim(th)

# Concrete example: EQ_CONST compares payload 7 with const 7 on the
# terminal iteration. The comparison result is true, but the output predicate
# still follows the input predicates.
def test_Comp_const_terminal_predicate():
  FU = CompRTL
  DataType = mk_data(32, 1)
  num_inports = 2
  num_outports = 1
  CtrlType = mk_ctrl(num_inports, num_outports)
  DataAddrType = mk_bits(3)
  CtrlAddrType = mk_bits(3)
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType,
                                    CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pick_register = [FuInType(x + 1) for x in range(num_inports)]

  th = TestHarnessConst(
      FU, IntraCgraPktType, DataType, CtrlType, num_inports, num_outports, 8,
      [DataType(7, 0)], [DataType(7, 1)],
      [CtrlType(OPT_EQ_CONST, pick_register)], [DataType(1, 0)],
  )
  run_sim(th)

def test_Comp_const_predicate_depends_on_const():
  FU = CompRTL
  DataType = mk_data(32, 1)
  num_inports = 2
  num_outports = 1
  CtrlType = mk_ctrl(num_inports, num_outports)
  DataAddrType = mk_bits(3)
  CtrlAddrType = mk_bits(3)
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType,
                                    CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pick_register = [FuInType(x + 1) for x in range(num_inports)]

  th = TestHarnessConst(
      FU, IntraCgraPktType, DataType, CtrlType, num_inports, num_outports, 8,
      [DataType(7, 1)], [DataType(7, 0)],
      [CtrlType(OPT_GTE_CONST, pick_register)], [DataType(1, 0)],
  )
  run_sim(th)


def test_comparison_operands(cmdline_opts):
  Data = mk_data(16, 1)
  Ctrl = mk_ctrl(2, 1)
  Payload = mk_cgra_payload(Data, b3, Ctrl, b3)
  Packet = mk_intra_cgra_pkt(1, 1, 1, Payload)
  dut = config_model_with_cmdline_opts(CompRTL(Packet, 2, 1), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.recv_opt.val @= 1
  dut.recv_in[0].val @= 1
  dut.recv_in[0].msg @= Data(0x8000, 1)
  dut.recv_in[1].msg @= Data(0x8000, 0)
  dut.recv_const.msg @= Data(0x7fff, 1)
  dut.send_out[0].rdy @= 1

  cases = ((OPT_EQ, 0, 1), (OPT_NE, 0, 0), (OPT_LT, 0, 0), (OPT_EQ_CONST, 1, 0),
           (OPT_NE_CONST, 1, 1), (OPT_LT_CONST, 1, 1), (OPT_GTE_CONST, 1, 0), (OPT_GT_CONST, 1, 0))
  for op, use_const, result in cases:
    dut.recv_opt.msg @= Ctrl(op, [b2(1), b2(2)])
    dut.recv_in[1].val @= 1 - use_const
    dut.recv_const.val @= use_const
    dut.sim_eval_combinational()
    expected = Data(result, use_const)
    handshake = (dut.recv_in[0].rdy, dut.recv_in[1].rdy, dut.recv_const.rdy, dut.recv_opt.rdy, dut.send_out[0].val)
    if tuple(map(int, handshake)) != (1, 1 - use_const, use_const, 1, 1) or dut.send_out[0].msg != expected:
      pytest.fail(f"Opcode {op}: handshake {handshake}, expected {expected}, got {dut.send_out[0].msg}")
    dut.sim_tick()

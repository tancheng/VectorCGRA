"""
==========================================================================
MulRTL_test.py
==========================================================================
Test cases for Muliplier.

Author : Cheng Tan
  Date : November 27, 2019
"""

import pytest
import hypothesis
from hypothesis import strategies as st
from itertools import product
from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..MulRTL import MulRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.opt_type import *
from ....lib.messages import *
from ....mem.const.ConstQueueRTL import ConstQueueRTL

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, ConfigType,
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

    connect(s.src_in0.send, s.dut.recv_in[0])
    connect(s.src_in1.send, s.dut.recv_in[1])
    connect(s.src_in2.send, s.dut.recv_in[2])
    connect(s.dut.recv_const, s.const_queue.send_const)
    connect(s.src_opt.send, s.dut.recv_opt)
    connect(s.dut.send_out[0], s.sink_out.recv)

  def done(s):
    return s.src_in0.done() and s.src_in2.done() and \
           s.src_opt.done() and s.sink_out.done()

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

@pytest.mark.parametrize(
  'input_a, input_b',
  product(range(3, 5), range(2, 4))
)
def test_mul0(input_a, input_b):
  FU = MulRTL
  DataType = mk_data(32, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 4
  num_outports = 1
  ConfigType = mk_ctrl(num_inports, num_outports)
  FuInType = mk_bits(clog2(num_inports + 1))
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  src_in0 =   [DataType(input_a, 1)]
  src_in1 =   [DataType(input_b, 1)]
  src_const = [DataType(0, 1) ]
  sink_out =  [DataType(input_a * input_b, 1)]
  src_opt =   [ConfigType(OPT_MUL,
               [FuInType(1), FuInType(3), FuInType(0), FuInType(0)])]
  th = TestHarness(FU, IntraCgraPktType, DataType, ConfigType,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_const, src_opt,
                   sink_out)
  run_sim(th)


def test_mul_rhs(cmdline_opts):
  DataType = mk_data(32, 1)
  CtrlType = mk_ctrl(2, 1)
  Payload = mk_cgra_payload(DataType, mk_bits(3), CtrlType, mk_bits(3))
  Packet = mk_intra_cgra_pkt(1, 1, 1, Payload)
  dut = config_model_with_cmdline_opts(MulRTL(Packet, 2, 1), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.recv_opt.val @= 1
  dut.recv_in[0].val @= 1
  dut.recv_in[0].msg @= DataType(7, 1)
  dut.recv_in[1].msg @= DataType(3, 0)
  dut.recv_const.msg @= DataType(5, 0)

  for opcode, result in ((OPT_MUL, DataType(21, 0)), (OPT_MUL_CONST, DataType(35, 1))):
    dut.recv_opt.msg @= CtrlType(opcode, [b2(1), b2(2)])
    rhs, unused = (dut.recv_const, dut.recv_in[1]) if opcode == OPT_MUL_CONST else (dut.recv_in[1], dut.recv_const)
    unused.val @= 1
    for valid, ready in ((0, 1), (1, 0), (1, 1)):
      rhs.val @= valid
      dut.send_out[0].rdy @= ready
      dut.sim_eval_combinational()
      fire = valid & ready
      observed = tuple(int(bit) for bit in (dut.send_out[0].val, dut.recv_opt.rdy, dut.recv_in[0].rdy, rhs.rdy, unused.rdy))
      if observed != (valid, fire, fire, fire, 0):
        pytest.fail(f"Unexpected handshake for opcode {opcode}: {observed}")
      if valid and dut.send_out[0].msg != result:
        pytest.fail(f"Expected {result}, got {dut.send_out[0].msg}")
      dut.sim_tick()

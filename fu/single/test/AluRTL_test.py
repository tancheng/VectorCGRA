"""
==========================================================================
AluRTL_test.py
==========================================================================
Test cases for all functional units.

Author : Cheng Tan
  Date : November 27, 2019
"""

import pytest
from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..AdderRTL import AdderRTL
from ..LogicRTL import LogicRTL
from ..MulRTL import MulRTL
from ..ShifterRTL import ShifterRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.messages import *
from ....lib.opt_type import *
from ....mem.const.ConstQueueRTL import ConstQueueRTL

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, ConfigType,
                num_inports, num_outports, data_mem_size, src0_msgs,
                src1_msgs, src_const, ctrl_msgs, sink_msgs):

    s.src_in0 = TestSrcRTL(DataType, src0_msgs)
    s.src_in1 = TestSrcRTL(DataType, src1_msgs)
    s.src_opt = TestSrcRTL(ConfigType, ctrl_msgs)
    s.sink_out = TestSinkRTL(DataType, sink_msgs)

    s.const_queue = ConstQueueRTL(DataType, src_const)
    s.dut = FunctionUnit(IntraCgraPktType, num_inports, num_outports)

    s.src_in0.send //= s.dut.recv_in[0]
    s.src_in1.send //= s.dut.recv_in[1]
    s.dut.recv_const //= s.const_queue.send_const
    s.src_opt.send //= s.dut.recv_opt
    s.dut.send_out[0] //= s.sink_out.recv

  def done(s):
    return s.src_in0.done() and \
           s.src_opt.done() and \
           s.sink_out.done()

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

def test_add_sub():
  FU = AdderRTL
  DataType = mk_data(16, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 1
  ConfigType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]
  src_in0 =   [DataType(1, 1), DataType(7, 1), DataType(4, 1)]
  src_in1 =   [                DataType(2, 1)                ]
  src_const = [DataType(5, 1),                 DataType(3, 0)]
  sink_out =  [DataType(6, 1), DataType(5, 1), DataType(7, 0)]
  src_opt =   [ConfigType(OPT_ADD_CONST, pickRegister),
               ConfigType(OPT_SUB,       pickRegister),
               ConfigType(OPT_ADD_CONST, pickRegister)]
  th = TestHarness(FU, IntraCgraPktType, DataType, ConfigType, num_inports,
                   num_outports, data_mem_size, src_in0, src_in1,
                   src_const, src_opt, sink_out)
  run_sim(th)

def test_logic():
  FU = LogicRTL
  DataType = mk_data(16, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 1
  ConfigType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister  = [FuInType(x + 1) for x in range(num_inports)]
  src_in0       = [DataType(1, 1), DataType(2, 1), DataType(4, 1),      DataType(1, 1)]
  src_in1       = [DataType(2, 1), DataType(3, 1),                      DataType(3, 1)]
  src_const     = [DataType(1, 1)]
  sink_out      = [DataType(3, 1), DataType(2, 1), DataType(0xfffb, 1), DataType(2, 1)]
  src_opt       = [ConfigType(OPT_OR , pickRegister),
                   ConfigType(OPT_AND, pickRegister),
                   ConfigType(OPT_BIT_NOT, pickRegister),
                   ConfigType(OPT_XOR, pickRegister)]
  th = TestHarness(FU, IntraCgraPktType, DataType, ConfigType,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_const, src_opt,
                   sink_out)
  run_sim(th)

def test_shifter():
  FU = ShifterRTL
  DataType = mk_data(16, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 1
  ConfigType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]
  src_in0 =   [DataType(1, 1), DataType(2, 1),  DataType(4, 1)]
  src_in1 =   [DataType(2, 1), DataType(3, 1),  DataType(1, 1)]
  src_const = [DataType(2, 1), DataType(3, 1),  DataType(1, 1)]
  sink_out =  [DataType(4, 1), DataType(16, 1), DataType(2, 1)]
  src_opt =   [ConfigType(OPT_LLS, pickRegister),
               ConfigType(OPT_LLS, pickRegister),
               ConfigType(OPT_LRS, pickRegister)]
  th = TestHarness(FU, IntraCgraPktType, DataType, ConfigType,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_const, src_opt,
                   sink_out)
  run_sim(th)

def test_shifter_operands(cmdline_opts):
  Data = mk_data(32, 1)
  Ctrl = mk_ctrl(2, 1)
  Payload = mk_cgra_payload(Data, b3, Ctrl, b3)
  Packet = mk_intra_cgra_pkt(1, 1, 1, Payload)
  dut = config_model_with_cmdline_opts(ShifterRTL(Packet, 2, 1), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.recv_opt.val @= 1
  dut.recv_in[0].val @= 1
  dut.recv_in[0].msg @= Data(0x81234003, 1)
  dut.recv_in[1].msg @= Data(1, 1)

  cases = (
    (OPT_LLS, Data(3, 0), Data(0x02468006, 1)),
    (OPT_LLS_CONST, Data(3, 0), Data(0x091a0018, 0)),
    (OPT_LLS_CONST, Data(32, 1), Data(0, 1)),
    (OPT_LRS, Data(3, 0), Data(0x4091a001, 1)),
  )
  for opcode, constant, expected in cases:
    dut.recv_const.msg @= constant
    dut.recv_opt.msg @= Ctrl(opcode, [b2(1), b2(2)])
    selected, unused = (dut.recv_const, dut.recv_in[1]) if opcode == OPT_LLS_CONST else (dut.recv_in[1], dut.recv_const)
    for valid, ready in ((0, 1), (1, 0), (1, 1)):
      selected.val @= valid
      unused.val @= 1 - valid
      dut.send_out[0].rdy @= ready
      dut.sim_eval_combinational()
      fire = valid & ready
      handshake = (dut.send_out[0].val, dut.recv_opt.rdy, dut.recv_in[0].rdy, selected.rdy, unused.rdy)
      if tuple(map(int, handshake)) != (valid, fire, fire, fire, 0):
        pytest.fail(f"Unexpected handshake for opcode {opcode}: {handshake}")
      if valid and dut.send_out[0].msg != expected:
        pytest.fail(f"Expected {expected}, got {dut.send_out[0].msg}")
      dut.sim_tick()

def test_mul():
  FU = MulRTL
  DataType = mk_data(16, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 1
  ConfigType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]
  src_in0 =   [DataType(1, 1), DataType(2, 1), DataType(4, 1)]
  src_in1 =   [DataType(2, 1), DataType(3, 1), DataType(3, 1)]
  src_const = [DataType(1, 1)]
  sink_out =  [DataType(2, 1), DataType(6, 1), DataType(12, 1)]
  src_opt =   [ConfigType(OPT_MUL, pickRegister),
               ConfigType(OPT_MUL, pickRegister),
               ConfigType(OPT_MUL, pickRegister)]
  th = TestHarness(FU, IntraCgraPktType, DataType, ConfigType,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_const, src_opt,
                   sink_out)
  run_sim(th)

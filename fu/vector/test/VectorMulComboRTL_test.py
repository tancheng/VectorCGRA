"""
==========================================================================
VectorMulComboRTL_test.py
==========================================================================
Test case for VectorMulComboRTL functional unit.

Author : Cheng Tan
  Date : April 17, 2022
"""

from pymtl3 import *
from ..VectorMulComboRTL import VectorMulComboRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.opt_type import *
from ....lib.messages import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, CtrlType,
                num_inports, num_outports, data_mem_size, src0_msgs,
                src1_msgs, ctrl_msgs, sink_msgs0, src1_inport = 1):

    s.src_in0   = TestSrcRTL (DataType, src0_msgs )
    s.src_in1   = TestSrcRTL (DataType, src1_msgs )
    s.src_opt   = TestSrcRTL (CtrlType, ctrl_msgs )
    s.sink_out0 = TestSinkRTL(DataType, sink_msgs0)

    s.dut = FunctionUnit(IntraCgraPktType,
                         num_inports, num_outports,
                         0, 4)

    connect(s.src_in0.send,    s.dut.recv_in[0])
    connect(s.src_in1.send,    s.dut.recv_in[src1_inport])
    connect(s.src_opt.send,    s.dut.recv_opt  )
    connect(s.dut.send_out[0], s.sink_out0.recv)

  def done(s):
    return s.src_in0.done() and s.src_in1.done()   and \
           s.src_opt.done() and s.sink_out0.done()

  def line_trace(s):
    return s.dut.line_trace()

def run_sim(test_harness, max_cycles = 10):
  test_harness.elaborate()
  test_harness.apply(DefaultPassGroup())
  test_harness.sim_reset()

  # Run simulation
  ncycles = 0
  print()
  print("{}:{}".format(ncycles, test_harness.line_trace()))
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print("{}:{}".format( ncycles, test_harness.line_trace()))

  # Check timeout
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

def test_vector_mul_combo():
  FU            = VectorMulComboRTL
  bw            = 64
  DataType      = mk_data(bw, 1)
  PredType      = mk_predicate(1, 1)
  num_inports   = 4
  num_outports  = 1
  CtrlType      = mk_ctrl(num_inports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType      = mk_bits(clog2(num_inports + 1))
  pickRegister  = [FuInType(x + 1) for x in range(num_inports)]

  src_in0  = [DataType(0x3402,    1), DataType(0x77,   1), DataType(0x0002, 1)]
  src_in1  = [DataType(0x32f3,    1), DataType(0x89,   1), DataType(0x0003, 1)]
  sink_out = [DataType(0xc1e6,    1), DataType(0x3faf, 1), DataType(0x6,    1)]
  src_opt  = [CtrlType(OPT_VEC_MUL,          pickRegister),
              CtrlType(OPT_VEC_MUL_COMBINED, pickRegister),
              CtrlType(OPT_VEC_MUL,          pickRegister)]

  th = TestHarness(FU, IntraCgraPktType, DataType, CtrlType,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_opt, sink_out)
  run_sim(th)

def test_vector_mul_combo_picks_operands_by_fu_in():
  FU            = VectorMulComboRTL
  bw            = 64
  DataType      = mk_data(bw, 1)
  num_inports   = 4
  num_outports  = 1
  CtrlType      = mk_ctrl(num_inports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType      = mk_bits(clog2(num_inports + 1))

  # The second source drives inport 2, and inport 1 never gets data.
  src1_inport = 2
  src_in0  = [DataType(0x3402,    1), DataType(0x77,   1)]
  src_in1  = [DataType(0x32f3,    1), DataType(0x89,   1)]
  sink_out = [DataType(0xc1e6,    1), DataType(0x3faf, 1)]
  src_opt  = [CtrlType(OPT_VEC_MUL,          [FuInType(1), FuInType(3), FuInType(0), FuInType(0)]),
              CtrlType(OPT_VEC_MUL_COMBINED, [FuInType(3), FuInType(1), FuInType(0), FuInType(0)])]

  th = TestHarness(FU, IntraCgraPktType, DataType, CtrlType,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_opt, sink_out, src1_inport)
  run_sim(th)

def test_vector_mul_combo_keeps_negative_products_in_their_lane():
  FU            = VectorMulComboRTL
  bw            = 64
  DataType      = mk_data(bw, 1)
  num_inports   = 4
  num_outports  = 1
  CtrlType      = mk_ctrl(num_inports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType      = mk_bits(clog2(num_inports + 1))
  pickRegister  = [FuInType(x + 1) for x in range(num_inports)]

  # Lane 0 is the lowest 16 bits.
  vector = lambda lanes: DataType(sum((v & 0xffff) << (16 * i) for i, v in enumerate(lanes)), 1)
  src_in0  = [vector([-1, -2, 3, 4])]
  src_in1  = [vector([-1,  3, 2, 5])]
  sink_out = [vector([ 1, -6, 6, 20])]
  src_opt  = [CtrlType(OPT_VEC_MUL, pickRegister)]

  th = TestHarness(FU, IntraCgraPktType, DataType, CtrlType,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_opt, sink_out)
  run_sim(th)

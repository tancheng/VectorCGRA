"""
==========================================================================
VectorMulComboRTL_test.py
==========================================================================
Test case for VectorMulComboRTL functional unit.

Author : Cheng Tan
  Date : April 17, 2022
"""

from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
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

# With --test-verilog this checks the generated Verilog.
def test_vector_mul_combo_places_every_product(cmdline_opts):
  DataType         = mk_data(64, 1)
  CtrlType         = mk_ctrl(4)
  CgraPayloadType  = mk_cgra_payload(DataType, b3, CtrlType, b3)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)

  dut = VectorMulComboRTL(IntraCgraPktType, 4, 1, 0, 4)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.recv_opt.val @= 1
  dut.recv_in[0].val @= 1
  dut.recv_in[1].val @= 1
  dut.send_out[0].rdy @= 1

  # Lane 0 is the lowest 16 bits.
  vector = lambda lanes: sum((v & 0xffff) << (16 * i) for i, v in enumerate(lanes))
  word   = lambda value: value & 0xffffffff
  dword  = lambda value: value & 0xffffffffffffffff
  cases = (
    # operation,           in0,                       in1,                       product
    (OPT_VEC_MUL,          vector([-1, -2, 3, 4]),    vector([-1, 3, 2, 5]),     vector([1, -6, 6, 20])),
    (OPT_VEC_MUL,          vector([0x3402, 2, 3, 4]), vector([0x32f3, 3, 2, 5]), vector([0xc1e6, 6, 6, 20])),
    (OPT_VEC_MUL_COMBINED, 70000,                     70000,                     4900000000),
    (OPT_VEC_MUL_COMBINED, word(-1),                  word(2),                   dword(-2)),
    (OPT_VEC_MUL_COMBINED, word(2),                   word(-1),                  dword(-2)),
    (OPT_VEC_MUL_COMBINED, word(-3),                  word(-70000),              dword(210000)),
    (OPT_VEC_MUL_COMBINED, word(-2**31),              word(-2**31),              dword(2**62)),
    (OPT_VEC_MUL_COMBINED, word(2**31 - 1),           word(-2**31),              dword(-2**62 + 2**31)),
    (OPT_VEC_MUL_COMBINED, word(0),                   word(-5),                  dword(0)),
  )
  for operation, in0, in1, product in cases:
    dut.recv_opt.msg @= CtrlType(operation, [b3(1), b3(2), b3(0), b3(0)])
    dut.recv_in[0].msg @= DataType(in0, 1)
    dut.recv_in[1].msg @= DataType(in1, 1)
    dut.sim_eval_combinational()
    assert dut.send_out[0].val
    assert dut.send_out[0].msg == DataType(product, 1)
    dut.sim_tick()

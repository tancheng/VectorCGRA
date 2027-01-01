"""
==========================================================================
VectorAllReduceRTL_test.py
==========================================================================
Test case for VectorAllReduceRTL functional unit.

Author : Cheng Tan
  Date : April 23, 2022
"""

from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..VectorAllReduceRTL import VectorAllReduceRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.opt_type import *
from ....lib.messages import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, CtrlType,
                num_inports, num_outports, data_mem_size,
                src0_msgs, src1_msgs, ctrl_msgs, sink_msgs0):

    s.src_in0       = TestSrcRTL (DataType, src0_msgs )
    s.src_in1       = TestSrcRTL (DataType, src1_msgs )
    s.src_opt       = TestSrcRTL (CtrlType, ctrl_msgs )
    s.sink_out0     = TestSinkRTL(DataType, sink_msgs0)

    s.dut = FunctionUnit(IntraCgraPktType,
                         num_inports, num_outports)

    connect(s.src_in0.send,    s.dut.recv_in[0])
    connect(s.src_in1.send,    s.dut.recv_in[1])
    connect(s.src_opt.send,    s.dut.recv_opt  )
    connect(s.dut.send_out[0], s.sink_out0.recv)

  def done(s):
    return s.src_in0.done() and s.src_opt.done() and s.sink_out0.done()

  def line_trace(s):
    return s.dut.line_trace()

def run_sim(test_harness, max_cycles = 10):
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
    print("{}:{}".format(ncycles, test_harness.line_trace()))

  # Check timeout
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

def test_vector_all_reduce():
  FU            = VectorAllReduceRTL
  data_width    = 16
  DataType      = mk_data(data_width, 1)
  PredType      = mk_predicate(1, 1)
  num_inports   = 2
  num_outports  = 1
  CtrlType      = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)

  FuInType      = mk_bits(clog2(num_inports + 1))
  pickRegister  = [FuInType(x + 1) for x in range(num_inports)]

  src_in0  = [DataType(0x3402,1), DataType(0x1177,1), DataType(0x0002,1)]
  src_in1  = [DataType(0x32f3,1), DataType(0x89,  1), DataType(0x0003,1)]
  sink_out = [DataType(0x9,   1), DataType(0x31,  1), DataType(0x0,   1)]
  src_opt  = [CtrlType(OPT_VEC_REDUCE_ADD, pickRegister),
              CtrlType(OPT_VEC_REDUCE_MUL, pickRegister),
              CtrlType(OPT_VEC_REDUCE_MUL, pickRegister)]

  th = TestHarness(FU, IntraCgraPktType, DataType, CtrlType,
                   num_inports, num_outports,
                   data_mem_size,
                   src_in0, src_in1, src_opt, sink_out)
  run_sim(th)

def test_vector_all_reduce_picks_operands_by_fu_in():
  FU            = VectorAllReduceRTL
  data_width    = 16
  DataType      = mk_data(data_width, 1)
  num_inports   = 2
  num_outports  = 1
  CtrlType      = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)

  FuInType      = mk_bits(clog2(num_inports + 1))

  # The vector arrives on inport 1. The first op must leave the base on
  # inport 0 untouched for the second op.
  src_in0  = [                     DataType(3,      1)]
  src_in1  = [DataType(0x1234, 1), DataType(0x1234, 1)]
  sink_out = [DataType(10,     1), DataType(10 + 3, 1)]
  src_opt  = [CtrlType(OPT_VEC_REDUCE_ADD,      [FuInType(2), FuInType(0)]),
              CtrlType(OPT_VEC_REDUCE_ADD_BASE, [FuInType(2), FuInType(1)])]

  th = TestHarness(FU, IntraCgraPktType, DataType, CtrlType,
                   num_inports, num_outports,
                   data_mem_size,
                   src_in0, src_in1, src_opt, sink_out)
  run_sim(th)

# With --test-verilog this checks the generated Verilog.
def test_vector_all_reduce_negative_lanes(cmdline_opts):
  DataType         = mk_data(64, 1)
  CtrlType         = mk_ctrl(4)
  CgraPayloadType  = mk_cgra_payload(DataType, b3, CtrlType, b3)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)

  dut = VectorAllReduceRTL(IntraCgraPktType, 4, 1)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.recv_opt.val @= 1
  dut.recv_in[0].val @= 1
  dut.recv_in[1].val @= 1
  dut.send_out[0].rdy @= 1
  dut.send_to_ctrl_mem.rdy @= 1

  scalar = lambda value: value & 0xffffffffffffffff
  # Lane 0 is the lowest 16 bits.
  vector = lambda lanes: sum((v & 0xffff) << (16 * i) for i, v in enumerate(lanes))
  cases = (
    # operation,                lanes,            base, result
    (OPT_VEC_REDUCE_ADD,        [ 1, -6,  6, 20],    0,   21),
    (OPT_VEC_REDUCE_ADD,        [-1, -2, -3, -4],    0,  -10),
    (OPT_VEC_REDUCE_ADD_BASE,   [ 1, -6,  6, 20], -100,  -79),
    (OPT_VEC_REDUCE_MUL,        [ 1, -6,  6, 20],    0, -720),
    (OPT_VEC_REDUCE_ADD_GLOBAL, [ 1, -6,  6, 20],    0,   21),
  )
  for operation, lanes, base, result in cases:
    dut.recv_opt.msg @= CtrlType(operation, [b3(1), b3(2), b3(0), b3(0)])
    dut.recv_in[0].msg @= DataType(vector(lanes), 1)
    dut.recv_in[1].msg @= DataType(scalar(base), 1)
    dut.sim_eval_combinational()
    # A global reduce sends the sum of this tile to the controller.
    if operation == OPT_VEC_REDUCE_ADD_GLOBAL:
      assert dut.send_to_ctrl_mem.msg.data.payload == scalar(result)
    else:
      assert dut.send_out[0].msg.payload == scalar(result)
    dut.sim_tick()

class GlobalTestHarness(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, CtrlType,
                CgraPayloadType, num_inports, num_outports,
                src0_msg, src1_msg, ctrl_msg, sink_msg0,
                response_msg, response_delay, hold_inputs, sink_delay):

    s.hold_inputs = hold_inputs
    s.src_opt = TestSrcRTL(CtrlType, [ctrl_msg])
    s.sink_out0 = TestSinkRTL(DataType, [sink_msg0],
                              initial_delay = sink_delay)
    s.src_response = TestSrcRTL(CgraPayloadType, [response_msg],
                                initial_delay = response_delay)

    s.dut = FunctionUnit(IntraCgraPktType,
                         num_inports, num_outports)

    connect(s.src_opt.send, s.dut.recv_opt)
    connect(s.src_response.send, s.dut.recv_from_ctrl_mem)
    s.dut.send_to_ctrl_mem.rdy //= 1

    if hold_inputs:
      # Register-sourced operands stay valid for the whole ctrl step and
      # ignore rdy.
      @update
      def hold_operands():
        s.dut.recv_in[0].val @= 1
        s.dut.recv_in[0].msg @= src0_msg
        s.dut.recv_in[1].val @= 1
        s.dut.recv_in[1].msg @= src1_msg
    else:
      s.src_in0 = TestSrcRTL(DataType, [src0_msg])
      s.src_in1 = TestSrcRTL(DataType, [src1_msg])
      connect(s.src_in0.send, s.dut.recv_in[0])
      connect(s.src_in1.send, s.dut.recv_in[1])

    # Like the FU crossbar, only accepts the output once it is valid, since
    # the FU derives recv_opt.rdy from send_out.rdy.
    @update
    def drive_sink():
      s.sink_out0.recv.val @= s.dut.send_out[0].val
      s.sink_out0.recv.msg @= s.dut.send_out[0].msg
      s.dut.send_out[0].rdy @= s.sink_out0.recv.rdy & s.dut.send_out[0].val

  def done(s):
    inputs_done = s.hold_inputs or (s.src_in0.done() and s.src_in1.done())
    return inputs_done and s.src_opt.done() and \
           s.src_response.done() and s.sink_out0.done()

  def line_trace(s):
    return s.dut.line_trace()

def run_global_test(operation, reduce_id, hold_inputs, expected_cmd,
                    expected_partial, response_cmd, response_value,
                    expected_out, response_predicate = 1, sink_delay = 0):
  FU            = VectorAllReduceRTL
  data_width    = 16
  DataType      = mk_data(data_width, 1)
  num_inports   = 2
  num_outports  = 1
  CtrlType      = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)

  FuInType      = mk_bits(clog2(num_inports + 1))
  pickRegister  = [FuInType(x + 1) for x in range(num_inports)]
  ctrl          = CtrlType(operation, pickRegister, reduce_id = reduce_id)

  # Lanes of src_in0 (low to high): 4, 3, 2, 1.
  src_in0  = DataType(0x1234, 1)
  src_in1  = DataType(3, 1)
  response = CgraPayloadType(response_cmd, DataType(response_value, response_predicate))
  response_delay = 4
  #                                    cmd,          data,                          data addr, ctrl, ctrl addr, reduce id
  expected_partials = [CgraPayloadType(expected_cmd, DataType(expected_partial, 1), 0,         ctrl, 0,         reduce_id)]

  th = GlobalTestHarness(FU, IntraCgraPktType, DataType, CtrlType,
                         CgraPayloadType, num_inports, num_outports,
                         src_in0, src_in1, ctrl, DataType(expected_out, response_predicate),
                         response, response_delay, hold_inputs, sink_delay)
  th.elaborate()
  th.apply(DefaultPassGroup())
  th.sim_reset()

  max_cycles = 20
  partials = []
  ncycles = 0
  print()
  while not th.done() and ncycles < max_cycles:
    if th.dut.send_to_ctrl_mem.val:
      partials.append(th.dut.send_to_ctrl_mem.msg.clone())
    th.sim_tick()
    ncycles += 1
    print("{}:{}".format(ncycles, th.line_trace()))

  assert ncycles < max_cycles
  assert partials == expected_partials

def test_vector_all_reduce_add_global():
  #               operation,                 reduce id, hold inputs, partial cmd,           partial, response cmd,                   response, output
  run_global_test(OPT_VEC_REDUCE_ADD_GLOBAL, 2,         True,        CMD_GLOBAL_REDUCE_ADD, 10,      CMD_GLOBAL_REDUCE_ADD_RESPONSE, 100,      100)

def test_vector_all_reduce_mul_global():
  #               operation,                 reduce id, hold inputs, partial cmd,           partial, response cmd,                   response, output
  run_global_test(OPT_VEC_REDUCE_MUL_GLOBAL, 3,         True,        CMD_GLOBAL_REDUCE_MUL, 24,      CMD_GLOBAL_REDUCE_MUL_RESPONSE, 7,        7)

def test_vector_all_reduce_global_takes_predicate_from_response():
  #               operation,                 reduce id, hold inputs, partial cmd,           partial, response cmd,                   response, output, response predicate
  run_global_test(OPT_VEC_REDUCE_ADD_GLOBAL, 2,         True,        CMD_GLOBAL_REDUCE_ADD, 10,      CMD_GLOBAL_REDUCE_ADD_RESPONSE, 100,      100,    0)

def test_vector_all_reduce_add_base_global():
  #               operation,                      reduce id, hold inputs, partial cmd,           partial, response cmd,                   response, output
  run_global_test(OPT_VEC_REDUCE_ADD_BASE_GLOBAL, 1,         False,       CMD_GLOBAL_REDUCE_ADD, 10,      CMD_GLOBAL_REDUCE_ADD_RESPONSE, 100,      100 + 3)

def test_vector_all_reduce_mul_base_global():
  #               operation,                      reduce id, hold inputs, partial cmd,           partial, response cmd,                   response, output
  run_global_test(OPT_VEC_REDUCE_MUL_BASE_GLOBAL, 3,         False,       CMD_GLOBAL_REDUCE_MUL, 24,      CMD_GLOBAL_REDUCE_MUL_RESPONSE, 7,        7 * 3)

# Operands held valid while the response is pending must not be sent again.
def test_vector_all_reduce_base_global_sends_once():
  #               operation,                      reduce id, hold inputs, partial cmd,           partial, response cmd,                   response, output
  run_global_test(OPT_VEC_REDUCE_ADD_BASE_GLOBAL, 0,         True,        CMD_GLOBAL_REDUCE_ADD, 10,      CMD_GLOBAL_REDUCE_ADD_RESPONSE, 100,      100 + 3)

# The response arrives while the consumer of the output is not ready yet, and
# is only offered once.
def test_vector_all_reduce_global_holds_response_until_output_is_taken():
  #               operation,                 reduce id, hold inputs, partial cmd,           partial, response cmd,                   response, output, response predicate, sink delay
  run_global_test(OPT_VEC_REDUCE_ADD_GLOBAL, 2,         True,        CMD_GLOBAL_REDUCE_ADD, 10,      CMD_GLOBAL_REDUCE_ADD_RESPONSE, 100,      100,    1,                  8)

def test_vector_all_reduce_global_starts_over_when_terminated():
  DataType = mk_data(16, 1)
  CtrlType = mk_ctrl(2, 1)
  CgraPayloadType = mk_cgra_payload(DataType, mk_bits(3), CtrlType, mk_bits(3))
  dut = VectorAllReduceRTL(mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType), 2, 1)
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  dut.recv_opt.msg @= CtrlType(OPT_VEC_REDUCE_ADD_GLOBAL, [mk_bits(2)(1), mk_bits(2)(2)])
  dut.recv_in[0].msg @= DataType(0x1234, 1)
  dut.recv_in[0].val @= 1
  dut.send_to_ctrl_mem.rdy @= 1
  # The output is never taken. Each terminate withdraws the op, and the next
  # kernel issues it again: once after the total arrived, once before.
  #                                     op val, cmd from the ctrl memory,        partial val, output val
  for op_val, cmd, partial_val, out_val in [(1, None,                            1,           0),
                                            (1, CMD_UPDATE_COUNTER_SHADOW_VALUE, 0,           0),
                                            (1, CMD_GLOBAL_REDUCE_ADD_RESPONSE,  0,           1),
                                            (1, None,                            0,           1),
                                            (0, None,                            0,           0),
                                            (1, None,                            1,           0),
                                            (0, None,                            0,           0),
                                            (1, None,                            1,           0),
                                            (1, CMD_GLOBAL_REDUCE_ADD_RESPONSE,  0,           1)]:
    dut.recv_opt.val @= op_val
    dut.recv_from_ctrl_mem.val @= cmd is not None
    dut.recv_from_ctrl_mem.msg @= CgraPayloadType(cmd or 0, DataType(100, 1))
    dut.sim_eval_combinational()
    assert dut.send_to_ctrl_mem.val == partial_val
    assert dut.send_out[0].val == out_val
    if out_val:
      assert dut.send_out[0].msg == DataType(100, 1)
    dut.sim_tick()

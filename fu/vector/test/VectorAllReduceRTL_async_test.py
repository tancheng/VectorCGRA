"""
==========================================================================
VectorAllReduceRTL_async_test.py
==========================================================================
Test cases for VectorAllReduceRTL with is_async: the global reduce sends its
partial once and outputs that partial without waiting for the total.
"""

import pytest
from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..VectorAllReduceRTL import VectorAllReduceRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.cmd_type import *
from ....lib.opt_type import *
from ....lib.messages import *

class AsyncTestHarness(Component):

  def construct(s, IntraCgraPktType, DataType, CtrlType, CgraPayloadType,
                num_inports, num_outports, operands, ctrl_msgs,
                expected_outputs, expected_partials, response_msgs,
                operand_delay, out_delays, ctrl_delays):

    s.src_opt = TestSrcRTL(CtrlType, ctrl_msgs)
    s.src_in0 = TestSrcRTL(DataType, operands,
                           initial_delay = operand_delay[0],
                           interval_delay = operand_delay[1])
    s.src_response = TestSrcRTL(CgraPayloadType, response_msgs)
    s.sink_out = TestSinkRTL(DataType, expected_outputs,
                             initial_delay = out_delays[0],
                             interval_delay = out_delays[1])
    s.sink_partial = TestSinkRTL(CgraPayloadType, expected_partials,
                                 initial_delay = ctrl_delays[0],
                                 interval_delay = ctrl_delays[1])

    s.dut = VectorAllReduceRTL(IntraCgraPktType,
                               num_inports, num_outports,
                               is_async = True)

    connect(s.src_opt.send, s.dut.recv_opt)
    connect(s.src_in0.send, s.dut.recv_in[0])
    connect(s.src_response.send, s.dut.recv_from_ctrl_mem)
    connect(s.dut.send_out[0], s.sink_out.recv)
    connect(s.dut.send_to_ctrl_mem, s.sink_partial.recv)

    @update
    def idle_operand_1():
      s.dut.recv_in[1].val @= 0
      s.dut.recv_in[1].msg @= DataType(0, 0, 0, 0)

  def done(s):
    return s.src_opt.done() and s.src_in0.done() and \
           s.sink_out.done() and s.sink_partial.done()

  def line_trace(s):
    return s.dut.line_trace()

# Lanes of 0x1234 (low to high): 4, 3, 2, 1, so the partial is 10 for ADD and
# 24 for MUL.
def run_async(operation, operand_predicates, reduce_id = 2,
              operand_delay = (0, 0), out_delays = (0, 0),
              ctrl_delays = (0, 0), response_msgs_value = None,
              cmdline_opts = None):
  DataType      = mk_data(16, 1)
  num_inports   = 2
  num_outports  = 1
  CtrlType      = mk_ctrl(num_inports, num_outports)
  DataAddrType  = mk_bits(clog2(8))
  CtrlAddrType  = mk_bits(clog2(8))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]
  ctrl = CtrlType(operation, pickRegister, reduce_id = reduce_id)

  is_add = operation == OPT_VEC_REDUCE_ADD_GLOBAL
  partial = 10 if is_add else 24
  cmd = CMD_GLOBAL_REDUCE_ADD_TO_CPU if is_add else CMD_GLOBAL_REDUCE_MUL_TO_CPU

  operands = [DataType(0x1234, p) for p in operand_predicates]
  # An operand with predicate 0 is released with predicate 0 and payload 0.
  expected_outputs = [DataType(partial, 1) if p else DataType(0, 0)
                      for p in operand_predicates]
                                     # cmd  data                  data addr  ctrl  ctrl addr  reduce id
  expected_partials = [CgraPayloadType(cmd, DataType(partial, 1), 0,         ctrl, 0,         reduce_id)
                       for p in operand_predicates if p]
  # A response that nothing may consume.
  response_msgs = [] if response_msgs_value is None else \
      [CgraPayloadType(CMD_GLOBAL_REDUCE_ADD_RESPONSE, DataType(response_msgs_value, 1))]

  th = AsyncTestHarness(IntraCgraPktType, DataType, CtrlType,
                        CgraPayloadType, num_inports, num_outports,
                        operands, [ctrl] * len(operands),
                        expected_outputs, expected_partials, response_msgs,
                        operand_delay, out_delays, ctrl_delays)
  th.elaborate()
  if cmdline_opts is not None:
    th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  th.apply(DefaultPassGroup())
  th.sim_reset()

  max_cycles = 60
  ncycles = 0
  partials_sent = 0
  outputs_sent = 0
  print()
  while not th.done() and ncycles < max_cycles:
    assert not th.dut.recv_from_ctrl_mem.rdy
    partials_sent += int(th.dut.send_to_ctrl_mem.val & th.dut.send_to_ctrl_mem.rdy)
    outputs_sent += int(th.dut.send_out[0].val & th.dut.send_out[0].rdy)
    th.sim_tick()
    ncycles += 1
    print("{}:{}".format(ncycles, th.line_trace()))
  assert ncycles < max_cycles

  # Nothing more may come out once everything expected has been received.
  for _ in range(5):
    assert not th.dut.send_to_ctrl_mem.val
    assert not th.dut.send_out[0].val
    th.sim_tick()
  assert partials_sent == len(expected_partials)
  assert outputs_sent == len(expected_outputs)
  assert th.src_response.idx == 0

stalls = [
  pytest.param((0, 0), (0, 0), id = "no_stall"),
  pytest.param((5, 3), (0, 0), id = "output_port_stalled"),
  pytest.param((0, 0), (5, 3), id = "ctrl_mem_port_stalled"),
  pytest.param((5, 3), (7, 2), id = "both_ports_stalled"),
]

@pytest.mark.parametrize("operation", [OPT_VEC_REDUCE_ADD_GLOBAL,
                                       OPT_VEC_REDUCE_MUL_GLOBAL])
@pytest.mark.parametrize("out_delays, ctrl_delays", stalls)
def test_sends_partial_once_and_outputs_it(operation, out_delays, ctrl_delays, cmdline_opts):
  run_async(operation, [1], out_delays = out_delays,
            ctrl_delays = ctrl_delays, cmdline_opts = cmdline_opts)

@pytest.mark.parametrize("operation", [OPT_VEC_REDUCE_ADD_GLOBAL,
                                       OPT_VEC_REDUCE_MUL_GLOBAL])
@pytest.mark.parametrize("out_delays, ctrl_delays", stalls)
def test_sends_each_partial_once_for_back_to_back_operands(operation, out_delays, ctrl_delays, cmdline_opts):
  run_async(operation, [1, 1, 1], out_delays = out_delays,
            ctrl_delays = ctrl_delays, cmdline_opts = cmdline_opts)

@pytest.mark.parametrize("out_delays, ctrl_delays", stalls)
def test_predicate_0_sends_nothing_and_does_not_block(out_delays, ctrl_delays, cmdline_opts):
  run_async(OPT_VEC_REDUCE_ADD_GLOBAL, [0], out_delays = out_delays,
            ctrl_delays = ctrl_delays, cmdline_opts = cmdline_opts)

# The accumulator of a loop is 0, 0, then 1 on its last iteration.
@pytest.mark.parametrize("out_delays, ctrl_delays", stalls)
def test_loop_pattern_0_0_1_sends_one_partial(out_delays, ctrl_delays, cmdline_opts):
  run_async(OPT_VEC_REDUCE_ADD_GLOBAL, [0, 0, 1], out_delays = out_delays,
            ctrl_delays = ctrl_delays, operand_delay = (2, 1),
            cmdline_opts = cmdline_opts)

def test_loop_pattern_1_0_0_sends_one_partial(cmdline_opts):
  run_async(OPT_VEC_REDUCE_MUL_GLOBAL, [1, 0, 0], cmdline_opts = cmdline_opts)

def test_never_consumes_a_response(cmdline_opts):
  run_async(OPT_VEC_REDUCE_ADD_GLOBAL, [1], response_msgs_value = 99,
            cmdline_opts = cmdline_opts)

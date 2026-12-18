'''
=========================================================================
GlobalReduceUnitRTL_test.py
=========================================================================
Simple test for GlobalReduceUnitRTL.

Author : Cheng Tan
  Date : Sep 8, 2025
'''

from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..GlobalReduceUnitRTL import GlobalReduceUnitRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.cmd_type import *
from ...lib.messages import *
from ...lib.opt_type import *

#-------------------------------------------------------------------------
# TestHarness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, InterCgraPktType,
                input_count, input_data, expected_output,
                num_tiles = 4, send_delay = (0, 0)):

    ControllerXbarPktType = mk_controller_noc_xbar_pkt(InterCgraPktType)
    s.src_count = TestSrcRTL(InterCgraPktType, input_count)
    s.src_data = TestSrcRTL(InterCgraPktType, input_data)

    s.sink = TestSinkRTL(ControllerXbarPktType, expected_output,
                         initial_delay = send_delay[0],
                         interval_delay = send_delay[1])

    s.dut = GlobalReduceUnitRTL(InterCgraPktType, num_tiles)

    # Connections
    s.dut.recv_count //= s.src_count.send
    s.dut.recv_data //= s.src_data.send
    s.dut.send //= s.sink.recv
    # The reduce unit sits on CGRA 0, the one that the CPU is connected to.
    s.dut.cgra_id //= 0
    s.dut.cgra_x //= 0
    s.dut.cgra_y //= 0

  def done(s):
    return s.src_count.done()  and \
           s.src_data.done() and \
           s.sink.done()

  def line_trace(s):
    return s.dut.line_trace()

#-------------------------------------------------------------------------
# run_rtl_sim
#-------------------------------------------------------------------------

def run_sim(test_harness, max_cycles = 100):

  # Creates a simulator.
  test_harness.elaborate()
  test_harness.apply(DefaultPassGroup())
  test_harness.sim_reset()

  # Runs simulation.
  ncycles = 0
  print()
  print("{}:{}".format(ncycles, test_harness.line_trace()))
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print("{}:{}".format(ncycles, test_harness.line_trace()))

  # Checks timeout.
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

#-------------------------------------------------------------------------
# Test cases
#-------------------------------------------------------------------------

def test_simple(cmdline_opts):
  data_nbits = 32
  predicate_nbits = 1

  num_cgra_columns = 4
  num_cgra_rows = 1
  num_cgras = num_cgra_columns * num_cgra_rows
  num_tiles = 4
  num_rd_tiles = 3
  cgra_id_nbits = clog2(num_cgras)
  ControllerIdType = mk_bits(cgra_id_nbits)
  ctrl_mem_size = 16
  num_fu_inports = 2
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  data_mem_size_global = 16
  addr_nbits = clog2(data_mem_size_global)
  num_registers_per_reg_bank = 16
  cgra_id = 0

  idTo2d_map = {
          0: [0, 0],
          1: [1, 0],
          2: [2, 0],
          3: [3, 0]
  }

  controller2addr_map = {
          0: [0, 3],
          1: [4, 7],
          2: [8, 11],
          3: [12, 15],
  }

  DataType = mk_data(data_nbits, predicate_nbits)
  DataAddrType = mk_bits(addr_nbits)
  
  CtrlType = mk_ctrl(num_fu_inports,
                  num_fu_outports,
                  num_tile_inports,
                  num_tile_outports,
                  num_registers_per_reg_bank)

  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)

  InterCgraPktType = mk_inter_cgra_pkt(num_cgra_columns,
                                       num_cgra_rows,
                                       num_tiles,
                                       num_rd_tiles,
                                       CgraPayloadType)

  ControllerXbarPktType = mk_controller_noc_xbar_pkt(InterCgraPktType)

  input_count = [
    InterCgraPktType(payload = CgraPayloadType(CMD_GLOBAL_REDUCE_COUNT, data = DataType(3, 0, 0, 0))),
  ]

  input_data = [
                   # src dst src_x src_y dst_x dst_y src_tile_id dst_tile_id
    InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD,   data = DataType(2, 1, 0, 0))),
    InterCgraPktType(0, 1, 0, 0, 1, 0, 2, 4, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD,   data = DataType(4, 1, 0, 0))),
    InterCgraPktType(0, 2, 0, 0, 2, 0, 3, 4, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD,   data = DataType(6, 1, 0, 0))),
    InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD,   data = DataType(3, 1, 0, 0))),
    InterCgraPktType(0, 1, 0, 0, 1, 0, 2, 4, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD,   data = DataType(5, 1, 0, 0))),
    InterCgraPktType(0, 2, 0, 0, 2, 0, 3, 4, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD,   data = DataType(7, 1, 0, 0))),
    InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_MUL,   data = DataType(3, 1, 0, 0))),
    InterCgraPktType(0, 1, 0, 0, 1, 0, 2, 4, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_MUL,   data = DataType(5, 1, 0, 0))),
    InterCgraPktType(0, 2, 0, 0, 2, 0, 3, 4, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_MUL,   data = DataType(7, 1, 0, 0))),
  ]

  expected_output = [
                                                          # Reversed src/dst.
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD_RESPONSE, data = DataType(12,  1, 0, 0)))),
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(1, 0, 1, 0, 0, 0, 4, 2, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD_RESPONSE, data = DataType(12,  1, 0, 0)))),
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(2, 0, 2, 0, 0, 0, 4, 3, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD_RESPONSE, data = DataType(12,  1, 0, 0)))),
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD_RESPONSE, data = DataType(15,  1, 0, 0)))),
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(1, 0, 1, 0, 0, 0, 4, 2, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD_RESPONSE, data = DataType(15,  1, 0, 0)))),
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(2, 0, 2, 0, 0, 0, 4, 3, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_ADD_RESPONSE, data = DataType(15,  1, 0, 0)))),
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_MUL_RESPONSE, data = DataType(105, 1, 0, 0)))),
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(1, 0, 1, 0, 0, 0, 4, 2, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_MUL_RESPONSE, data = DataType(105, 1, 0, 0)))),
    ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(2, 0, 2, 0, 0, 0, 4, 3, payload = CgraPayloadType(CMD_GLOBAL_REDUCE_MUL_RESPONSE, data = DataType(105, 1, 0, 0)))),
  ]

  th = TestHarness(InterCgraPktType,
                   input_count,
                   input_data,
                   expected_output)
  th.elaborate()
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)

#-------------------------------------------------------------------------
# Concurrent reductions, distinguished by payload.reduce_id
#-------------------------------------------------------------------------

def mk_reduce_pkt_types():
  num_cgra_columns = 4
  num_cgra_rows = 1
  num_tiles = 4
  num_rd_tiles = 3
  ctrl_mem_size = 16
  data_mem_size_global = 16

  DataType = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType = mk_ctrl(2, 2, 4, 4, 16)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType,
                                    CtrlAddrType)
  InterCgraPktType = mk_inter_cgra_pkt(num_cgra_columns, num_cgra_rows,
                                       num_tiles, num_rd_tiles,
                                       CgraPayloadType)
  return DataType, CgraPayloadType, InterCgraPktType

def mk_count_pkt(InterCgraPktType, CgraPayloadType, DataType,
                 reduce_id, count):
  return InterCgraPktType(
      payload = CgraPayloadType(CMD_GLOBAL_REDUCE_COUNT,
                                data = DataType(count, 0, 0, 0),
                                reduce_id = reduce_id))

def mk_partial_pkt(InterCgraPktType, CgraPayloadType, DataType,
                   cmd, reduce_id, src_cgra, src_tile, value):
  #                       src       dst src_x     src_y dst_x dst_y src_tile_id dst_tile_id
  return InterCgraPktType(src_cgra, 0,  src_cgra, 0,    0,    0,    src_tile,   0,
                          payload = CgraPayloadType(cmd,
                                                    data = DataType(value, 1, 0, 0),
                                                    reduce_id = reduce_id))

def mk_response_pkt(InterCgraPktType, CgraPayloadType, DataType,
                    cmd, reduce_id, src_cgra, src_tile, value):
  ControllerXbarPktType = mk_controller_noc_xbar_pkt(InterCgraPktType)
  # The response goes back to the tile that sent the partial value.
  return ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(
      0, src_cgra, 0, 0, src_cgra, 0, 0, src_tile,
      payload = CgraPayloadType(cmd,
                                data = DataType(value, 1, 0, 0),
                                reduce_id = reduce_id)))

def test_interleaved_reductions(cmdline_opts):
  DataType, CgraPayloadType, InterCgraPktType = mk_reduce_pkt_types()
  count = lambda *a: mk_count_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)
  partial = lambda *a: mk_partial_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)
  response = lambda *a: mk_response_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)

  input_count = [count(0, 3), count(1, 3)]

  # Partial sums of reduction 0 (sumA) and reduction 1 (sumB) arrive interleaved.
  input_data = [
    # Up to num_entries (4 by default) reductions can be in flight at the same time.
    #       operation,             reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_ADD, 0,         0,        1,         2),
    partial(CMD_GLOBAL_REDUCE_ADD, 1,         0,        2,        10),
    partial(CMD_GLOBAL_REDUCE_ADD, 0,         1,        1,         4),
    partial(CMD_GLOBAL_REDUCE_ADD, 1,         1,        2,        20),
    partial(CMD_GLOBAL_REDUCE_ADD, 0,         2,        1,         6),
    partial(CMD_GLOBAL_REDUCE_ADD, 1,         2,        2,        30),
  ]

  expected_output = [
    #        operation,                      reduce_id, src CGRA, src tile, value
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         0,        1,        12),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         1,        1,        12),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         2,        1,        12),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 1,         0,        2,        60),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 1,         1,        2,        60),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 1,         2,        2,        60),
  ]

  th = TestHarness(InterCgraPktType, input_count, input_data, expected_output)
  th.elaborate()
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)

def test_later_reduction_completes_first(cmdline_opts):
  DataType, CgraPayloadType, InterCgraPktType = mk_reduce_pkt_types()
  count = lambda *a: mk_count_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)
  partial = lambda *a: mk_partial_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)
  response = lambda *a: mk_response_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)

  # Reduction 0 is an ADD over 3 CGRAs; reduction 3 is a MUL over 2 CGRAs
  # that collects all of its inputs before reduction 0 does.
  input_count = [count(0, 3), count(3, 2)]

  input_data = [
    #       operation,             reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_ADD, 0,         0,        1,        2),
    partial(CMD_GLOBAL_REDUCE_MUL, 3,         0,        3,        5),
    partial(CMD_GLOBAL_REDUCE_MUL, 3,         1,        3,        7),
    partial(CMD_GLOBAL_REDUCE_ADD, 0,         1,        1,        4),
    partial(CMD_GLOBAL_REDUCE_ADD, 0,         2,        1,        6),
  ]

  expected_output = [
    #        operation,                      reduce_id, src CGRA, src tile, value
    response(CMD_GLOBAL_REDUCE_MUL_RESPONSE, 3,         0,        3,        35),
    response(CMD_GLOBAL_REDUCE_MUL_RESPONSE, 3,         1,        3,        35),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         0,        1,        12),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         1,        1,        12),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         2,        1,        12),
  ]

  th = TestHarness(InterCgraPktType, input_count, input_data, expected_output)
  th.elaborate()
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)

#-------------------------------------------------------------------------
# Reductions whose total goes to the CPU
#-------------------------------------------------------------------------

def mk_to_cpu_total_pkt(InterCgraPktType, CgraPayloadType, DataType,
                        cmd, reduce_id, value, num_tiles = 4):
  ControllerXbarPktType = mk_controller_noc_xbar_pkt(InterCgraPktType)
  # Addressed from and to the CPU-facing endpoint of CGRA 0.
  return ControllerXbarPktType(inter_cgra_pkt = InterCgraPktType(
    # src dst src_x src_y dst_x dst_y src_tile_id dst_tile_id
      0,  0,  0,    0,    0,    0,    num_tiles,  num_tiles,
      payload = CgraPayloadType(cmd,
                                data = DataType(value, 1, 0, 0),
                                reduce_id = reduce_id)))

def run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output,
                    send_delay = (0, 0), max_cycles = 100):
  DataType, CgraPayloadType, InterCgraPktType = mk_reduce_pkt_types()
  th = TestHarness(InterCgraPktType, input_count, input_data, expected_output,
                   send_delay = send_delay)
  th.elaborate()
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th, max_cycles)

def to_cpu_pkt_helpers():
  DataType, CgraPayloadType, InterCgraPktType = mk_reduce_pkt_types()
  count = lambda *a: mk_count_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)
  partial = lambda *a: mk_partial_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)
  total = lambda *a: mk_to_cpu_total_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)
  return count, partial, total

def test_to_cpu_add_sends_one_total_for_2_partials(cmdline_opts):
  count, partial, total = to_cpu_pkt_helpers()
  input_count = [count(0, 2)]
  input_data = [
    #       operation,                    reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         0,        1,        36),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         1,        1,        100),
  ]
  expected_output = [
    #     response,                       reduce_id, value
    total(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         136),
  ]
  run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output)

def test_to_cpu_add_sends_one_total_for_4_partials(cmdline_opts):
  count, partial, total = to_cpu_pkt_helpers()
  input_count = [count(1, 4)]
  input_data = [
    #       operation,                    reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 1,         0,        1,        1),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 1,         1,        1,        20),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 1,         2,        1,        300),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 1,         3,        1,        4000),
  ]
  expected_output = [
    #     response,                       reduce_id, value
    total(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 1,         4321),
  ]
  run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output)

def test_to_cpu_mul_sends_one_total(cmdline_opts):
  count, partial, total = to_cpu_pkt_helpers()
  input_count = [count(3, 3)]
  input_data = [
    #       operation,                    reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 3,         0,        1,        3),
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 3,         1,        1,        5),
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 3,         2,        1,        7),
  ]
  expected_output = [
    #     response,                       reduce_id, value
    total(CMD_GLOBAL_REDUCE_MUL_RESPONSE, 3,         105),
  ]
  run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output)

def test_to_cpu_mul_same_id_used_twice_restarts_from_1(cmdline_opts):
  count, partial, total = to_cpu_pkt_helpers()
  input_count = [count(0, 2)]
  input_data = [
    #       operation,                    reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 0,         0,        1,        2),
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 0,         1,        1,        3),
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 0,         0,        1,        5),
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 0,         1,        1,        7),
  ]
  expected_output = [
    #     response,                       reduce_id, value
    total(CMD_GLOBAL_REDUCE_MUL_RESPONSE, 0,         6),
    total(CMD_GLOBAL_REDUCE_MUL_RESPONSE, 0,         35),
  ]
  run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output)

# The send port is stalled for a long time while the next round's partials
# are already arriving: they wait, and none is lost or added to the old total.
def test_to_cpu_next_round_partial_arrives_while_send_port_is_stalled(cmdline_opts):
  count, partial, total = to_cpu_pkt_helpers()
  input_count = [count(0, 2)]
  input_data = [
    #       operation,                    reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         0,        1,        2),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         1,        1,        4),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         0,        1,        10),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         1,        1,        20),
  ]
  expected_output = [
    #     response,                       reduce_id, value
    total(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         6),
    total(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         30),
  ]
  # Each total is accepted only 12 cycles after it is offered.
  run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output,
                  send_delay = (12, 12))

def test_to_cpu_two_entries_complete_together(cmdline_opts):
  count, partial, total = to_cpu_pkt_helpers()
  input_count = [count(0, 2), count(1, 2)]
  input_data = [
    #       operation,                    reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         0,        1,        36),
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 1,         0,        2,        2),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         1,        1,        100),
    partial(CMD_GLOBAL_REDUCE_MUL_TO_CPU, 1,         1,        2,        8),
  ]
  expected_output = [
    #     response,                       reduce_id, value
    total(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         136),
    total(CMD_GLOBAL_REDUCE_MUL_RESPONSE, 1,         16),
  ]
  # Both totals are ready while the send port is stalled.
  run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output,
                  send_delay = (15, 3))

# Entry 0 sends totals to the CPU and entry 2 responds to the senders, at the
# same time.
def test_to_cpu_entry_and_waiting_entry_are_active_together(cmdline_opts):
  DataType, CgraPayloadType, InterCgraPktType = mk_reduce_pkt_types()
  count, partial, total = to_cpu_pkt_helpers()
  response = lambda *a: mk_response_pkt(InterCgraPktType, CgraPayloadType, DataType, *a)
  input_count = [count(0, 2), count(2, 2)]
  input_data = [
    #       operation,                    reduce_id, src CGRA, src tile, value
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         0,        1,        36),
    partial(CMD_GLOBAL_REDUCE_ADD,        2,         0,        2,        5),
    partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         1,        1,        100),
    partial(CMD_GLOBAL_REDUCE_ADD,        2,         1,        2,        6),
  ]
  expected_output = [
    #     response,                       reduce_id, value
    total(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         136),
    #        operation,                      reduce_id, src CGRA, src tile, value
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 2,         0,        2,        11),
    response(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 2,         1,        2,        11),
  ]
  run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output)

# More partials than the entry queue holds: they must not be queued, or the
# entry stops accepting after queue_depth (16) of them.
def test_to_cpu_partials_are_not_queued_over_many_rounds(cmdline_opts):
  count, partial, total = to_cpu_pkt_helpers()
  rounds = 12
  input_count = [count(0, 2)]
  input_data = []
  expected_output = []
  for r in range(rounds):
    input_data += [
      #       operation,                    reduce_id, src CGRA, src tile, value
      partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         0,        1,        r),
      partial(CMD_GLOBAL_REDUCE_ADD_TO_CPU, 0,         1,        1,        10 * r),
    ]
                               # response,                       reduce_id, value
    expected_output.append(total(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0,         11 * r))
  run_to_cpu_test(cmdline_opts, input_count, input_data, expected_output,
                  max_cycles = 300)

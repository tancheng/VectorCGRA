"""
==========================================================================
CtrlMemDynamicRTL_test.py
==========================================================================
Test cases for control memory with command-based action handling.

Author : Cheng Tan
  Date : Dec 21, 2024
"""
import pytest
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..CtrlMemDynamicRTL import CtrlMemDynamicRTL
from ....fu.single.AdderRTL import AdderRTL
from ....fu.single.RetRTL import RetRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.cmd_type import *
from ....lib.messages import *
from ....lib.opt_type import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------
class TestHarness(Component):
  def construct(s, MemUnit, CtrlPktType,
                ctrl_mem_size,
                data_mem_size, num_fu_inports, num_fu_outports,
                num_tile_inports, num_tile_outports, src0_msgs,
                src1_msgs, ctrl_pkts, sink_msgs, num_tiles,
                complete_signal_sink_out, ctrl_count_per_iter,
                total_ctrl_steps_val, FuType):

    CgraPayloadType = CtrlPktType.get_field_type(kAttrPayload)
    CtrlSignalType = CgraPayloadType.get_field_type(kAttrCtrl)
    DataType = CgraPayloadType.get_field_type(kAttrData)
    s.src_data0 = TestSrcRTL(DataType, src0_msgs)
    s.src_data1 = TestSrcRTL(DataType, src1_msgs)
    s.src_pkt = TestSrcRTL(CtrlPktType, ctrl_pkts)
    s.sink_out = TestSinkRTL(DataType, sink_msgs)
    s.complete_signal_sink_out = TestSinkRTL(CtrlPktType, complete_signal_sink_out)

    s.fu = FuType(CtrlPktType, 2, 2)
    s.ctrl_mem = MemUnit(CtrlPktType,
                         ctrl_mem_size, num_fu_inports, num_fu_outports,
                         num_tile_inports, num_tile_outports, 1, num_tiles,
                         ctrl_count_per_iter, total_ctrl_steps_val)

    # Connections.
    s.fu.send_to_ctrl_mem //= s.ctrl_mem.recv_from_element
    s.fu.recv_opt //= s.ctrl_mem.send_ctrl
    s.src_pkt.send //= s.ctrl_mem.recv_pkt_from_controller
    s.complete_signal_sink_out.recv //= s.ctrl_mem.send_pkt_to_controller
    s.src_data0.send //= s.fu.recv_in[0]
    s.src_data1.send //= s.fu.recv_in[1]
    s.fu.send_out[0] //= s.sink_out.recv

  def done(s):
    return s.src_data0.done() and s.src_data1.done() and \
           s.src_pkt.done() and s.sink_out.done() and s.complete_signal_sink_out.done()

  def line_trace(s):
    return s.fu.line_trace() + " || " +s.ctrl_mem.line_trace()

def run_sim(test_harness, max_cycles = 20):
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
    print( "{}:{}".format(ncycles, test_harness.line_trace()))

  # Checks timeout.
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

def test_ctrl():
  MemUnit = CtrlMemDynamicRTL
  data_nbits = 16
  DataType = mk_data(data_nbits, 1)
  PredicateType = mk_predicate(1, 1)
  ctrl_mem_size = 16
  num_fu_inports = 2
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  num_tiles = 4

  cgra_id_nbits = 4
  data_mem_size_global = 16
  addr_nbits = clog2(data_mem_size_global)
  DataAddrType = mk_bits(addr_nbits)
  predicate_nbits = 1
  num_registers_per_reg_bank = 16
  num_cgra_columns = 1
  num_cgra_rows = 1

  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

  CtrlType = mk_ctrl(num_fu_inports,
                     num_fu_outports,
                     num_tile_inports,
                     num_tile_outports,
                     num_registers_per_reg_bank)

  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)

  IntraCgraPktType = mk_intra_cgra_pkt(num_cgra_columns,
                                       num_cgra_rows,
                                       num_tiles,
                                       CgraPayloadType)

  FuInType = mk_bits(clog2(num_fu_inports + 1))
  pick_register = [FuInType(x + 1) for x in range(num_fu_inports)]
  src_data0 = [DataType(1, 1), DataType(5, 1), DataType(7, 1), DataType(6, 1)]
  src_data1 = [DataType(6, 1), DataType(1, 1), DataType(2, 1), DataType(3, 1)]
                                 # src dst src/dst x/y       opq vc ctrl_action ctrl_addr ctrl_operation ctrl_predicate ctrl_fu_in...
  src_ctrl_pkt = [IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_ADD, pick_register), ctrl_addr = 0)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_SUB, pick_register), ctrl_addr = 1)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_SUB, pick_register), ctrl_addr = 2)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_ADD, pick_register), ctrl_addr = 3)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_LAUNCH, ctrl = CtrlType(OPT_NAH, pick_register), ctrl_addr = 0))]

  sink_out = [DataType(7, 1), DataType(4, 1), DataType(5, 1), DataType(9, 1)]
  complete_signal_sink_out = [
      IntraCgraPktType(0,  num_tiles,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_COMPLETE))]
  
  ctrl_count_per_iter = len(src_ctrl_pkt) - 1
  total_ctrl_steps_val = len(src_ctrl_pkt) - 1

  th = TestHarness(MemUnit,
                   IntraCgraPktType,
                   ctrl_mem_size,
                   data_mem_size_global,
                   num_fu_inports,
                   num_fu_outports,
                   num_tile_inports,
                   num_tile_outports,
                   src_data0,
                   src_data1,
                   src_ctrl_pkt,
                   sink_out,
                   num_tiles,
                   complete_signal_sink_out,
                   ctrl_count_per_iter,
                   total_ctrl_steps_val,
                   AdderRTL)
  run_sim(th)

def test_ctrl_bound():
  MemUnit = CtrlMemDynamicRTL
  data_nbits = 16
  DataType = mk_data(data_nbits, 1)
  ctrl_mem_size = 16
  num_fu_inports = 2
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  num_tiles = 4

  cgra_id_nbits = 4
  data_mem_size_global = 16
  addr_nbits = clog2(data_mem_size_global)
  DataAddrType = mk_bits(addr_nbits)
  predicate_nbits = 1
  num_registers_per_reg_bank = 16
  num_cgra_columns = 1
  num_cgra_rows = 1

  # 1 iter has 2 ctrl signals.
  ctrl_count_per_iter = 2
  # Only executes for 1 iter.
  total_ctrl_steps_val = 2


  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

  CtrlType = mk_ctrl(num_fu_inports,
                     num_fu_outports,
                     num_tile_inports,
                     num_tile_outports,
                     num_registers_per_reg_bank)

  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)

  IntraCgraPktType = mk_intra_cgra_pkt(num_cgra_columns,
                                       num_cgra_rows,
                                       num_tiles,
                                       CgraPayloadType)

  FuInType = mk_bits(clog2(num_fu_inports + 1))
  pick_register = [FuInType(x + 1) for x in range(num_fu_inports)]
  src_data0 = [DataType(1, 1), DataType(5, 1)]
  src_data1 = [DataType(6, 1), DataType(1, 1)]
                                 # src dst src/dst x/y       opq vc ctrl_action ctrl_addr ctrl_operation ctrl_predicate ctrl_fu_in...
  src_ctrl_pkt = [IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_ADD, pick_register), ctrl_addr = 0)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_SUB, pick_register), ctrl_addr = 1)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_SUB, pick_register), ctrl_addr = 2)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_ADD, pick_register), ctrl_addr = 3)),
                  # Although there are 4 ctrl signals shown above, this testcase only selects 2 of them by specifying CMD_CONFIG_COUNT_PER_ITER = 2 (predicate = 1).
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG_COUNT_PER_ITER, data = DataType(ctrl_count_per_iter, 1))),
                  # Then specifies the start address of the selected ctrl signals using CMD_CONFIG_CTRL_LOWER_BOUND.
                  # Here, CMD_CONFIG_CTRL_LOWER_BOUND = 1 represents that ctrl signals whose ctrl_addr among
                  # [CMD_CONFIG_CTRL_LOWER_BOUND, CMD_CONFIG_CTRL_LOWER_BOUND + CMD_CONFIG_COUNT_PER_ITER), i.e., [1, 3) in this case
                  # are selected and send to the tile iteratively.
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG_CTRL_LOWER_BOUND, data = DataType(1, 1))),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_LAUNCH, ctrl = CtrlType(OPT_NAH, pick_register), ctrl_addr = 0))]

  # As ctrl signals with ctrl_addr = 1 and ctrl_addr = 2 are both OPT_SUB,
  # The outputs are    1-6              5-1
  sink_out = [DataType(-5, 1), DataType(4, 1)]
  complete_signal_sink_out = [
      IntraCgraPktType(0,  num_tiles,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_COMPLETE))]
  
  th = TestHarness(MemUnit,
                   IntraCgraPktType,
                   ctrl_mem_size,
                   data_mem_size_global,
                   num_fu_inports,
                   num_fu_outports,
                   num_tile_inports,
                   num_tile_outports,
                   src_data0,
                   src_data1,
                   src_ctrl_pkt,
                   sink_out,
                   num_tiles,
                   complete_signal_sink_out,
                   ctrl_count_per_iter,
                   total_ctrl_steps_val,
                   AdderRTL)
  run_sim(th)

def test_return():
  MemUnit = CtrlMemDynamicRTL
  data_nbits = 16
  DataType = mk_data(data_nbits, 1)
  ctrl_mem_size = 16
  num_fu_inports = 2
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  num_tiles = 4

  cgra_id_nbits = 4
  data_mem_size_global = 16
  addr_nbits = clog2(data_mem_size_global)
  DataAddrType = mk_bits(addr_nbits)
  predicate_nbits = 1
  num_registers_per_reg_bank = 16
  num_cgra_columns = 1
  num_cgra_rows = 1

  # 1 iter has 3 ctrl signals.
  ctrl_count_per_iter = 3
  # Only executes for 1 iter.
  total_ctrl_steps_val = 3


  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

  CtrlType = mk_ctrl(num_fu_inports,
                     num_fu_outports,
                     num_tile_inports,
                     num_tile_outports,
                     num_registers_per_reg_bank)

  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)

  IntraCgraPktType = mk_intra_cgra_pkt(num_cgra_columns,
                                       num_cgra_rows,
                                       num_tiles,
                                       CgraPayloadType)

  FuInType = mk_bits(clog2(num_fu_inports + 1))
  pick_register = [FuInType(x + 1) for x in range(num_fu_inports)]
  src_data0 = [DataType(5, 0), DataType(6, 1)]
  src_data1 = []
                                 # src dst src/dst x/y       opq vc ctrl_action ctrl_addr ctrl_operation ctrl_predicate ctrl_fu_in...
  src_ctrl_pkt = [IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_ADD, pick_register), ctrl_addr = 0)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_RET, pick_register), ctrl_addr = 1)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_RET, pick_register), ctrl_addr = 2)),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG, ctrl = CtrlType(OPT_ADD, pick_register), ctrl_addr = 3)),
                  # Although there are 4 ctrl signals shown above, this testcase only selects 2 of them by specifying CMD_CONFIG_COUNT_PER_ITER = 3 (predicate = 1).
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG_COUNT_PER_ITER, data = DataType(ctrl_count_per_iter, 1))),
                  # Then specifies the start address of the selected ctrl signals using CMD_CONFIG_CTRL_LOWER_BOUND.
                  # Here, CMD_CONFIG_CTRL_LOWER_BOUND = 1 represents that ctrl signals whose ctrl_addr among
                  # [CMD_CONFIG_CTRL_LOWER_BOUND, CMD_CONFIG_CTRL_LOWER_BOUND + CMD_CONFIG_COUNT_PER_ITER), i.e., [1, 4) in this case
                  # are selected and send to the tile iteratively.
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_CONFIG_CTRL_LOWER_BOUND, data = DataType(1, 1))),
                  IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_LAUNCH, ctrl = CtrlType(OPT_NAH, pick_register), ctrl_addr = 0))]

  # This test only has RetRTL is connected to ctrl mem, so cannot
  # perform other functionalities.
  sink_out = []
  # Though we have two RET opcodes/instructions need to be executed,
  # only the second one has the predicate as true, leadint to single
  # expected output.
  complete_signal_sink_out = [
      IntraCgraPktType(0,  num_tiles,  0, 0, 0, 0, 0, 0, 0,  0, CgraPayloadType(CMD_COMPLETE, DataType(6, 1, 0, 0), ctrl = CtrlType(OPT_RET)))]

  th = TestHarness(MemUnit,
                   IntraCgraPktType,
                   ctrl_mem_size,
                   data_mem_size_global,
                   num_fu_inports,
                   num_fu_outports,
                   num_tile_inports,
                   num_tile_outports,
                   src_data0,
                   src_data1,
                   src_ctrl_pkt,
                   sink_out,
                   num_tiles,
                   complete_signal_sink_out,
                   ctrl_count_per_iter,
                   total_ctrl_steps_val,
                   RetRTL)
  run_sim(th)

def test_terminate_clears_prologue_count():
  data_nbits = 16
  DataType = mk_data(data_nbits, 1)
  ctrl_mem_size = 4
  num_fu_inports = 2
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  num_tiles = 4
  data_mem_size_global = 16
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  num_registers_per_reg_bank = 16

  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  CtrlType = mk_ctrl(num_fu_inports,
                     num_fu_outports,
                     num_tile_inports,
                     num_tile_outports,
                     num_registers_per_reg_bank)
  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, num_tiles, CgraPayloadType)

  FuInType = mk_bits(clog2(num_fu_inports + 1))
  TileInType = mk_bits(clog2(num_tile_inports + num_fu_inports + 1))
  FuOutType = mk_bits(clog2(num_fu_outports + 1))
  num_routing_outports = num_tile_outports + num_fu_inports
  no_fu_in = [FuInType(0)] * num_fu_inports
  no_routing = [TileInType(0)] * num_routing_outports
  no_fu_xbar = [FuOutType(0)] * num_routing_outports
  # The first routing xbar outport of 2 selects routing xbar input 1; the first fu xbar outport of 1 selects fu xbar input 1.
  routing_xbar_sel = [TileInType(2)] + no_routing[1:]
  fu_xbar_sel = [FuOutType(1)] + no_fu_xbar[1:]

  def ctrl_pkt(cmd, ctrl_addr, count, ctrl = CtrlType(OPT_NAH, no_fu_in, no_routing, no_fu_xbar)):
    #                       src  dst  src cgra  dst cgra  src x  src y  dst x  dst y  opq  vc
    return IntraCgraPktType(0,   1,   0,        0,        0,     0,     0,     0,     0,   0,
                            CgraPayloadType(cmd, data = DataType(count, 1), ctrl = ctrl, ctrl_addr = ctrl_addr))

  def send(dut, pkt):
    dut.recv_pkt_from_controller.msg @= pkt
    dut.recv_pkt_from_controller.val @= 1
    dut.sim_eval_combinational()
    assert dut.recv_pkt_from_controller.rdy
    dut.sim_tick()
    dut.recv_pkt_from_controller.val @= 0

  def counts(dut):
    return (int(dut.prologue_count_outport_fu),
            int(dut.prologue_count_outport_fu_crossbar[0][1]),
            int(dut.prologue_count_outport_routing_crossbar[0][1]))

  dut = CtrlMemDynamicRTL(IntraCgraPktType,
                          ctrl_mem_size, num_fu_inports, num_fu_outports,
                          num_tile_inports, num_tile_outports, 1, num_tiles)
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.sim_tick()

  # Slot 0 is read: fu prologue count, fu xbar prologue count, routing xbar prologue count.
  send(dut, ctrl_pkt(CMD_CONFIG_PROLOGUE_FU, 0, 3))
  send(dut, ctrl_pkt(CMD_CONFIG_PROLOGUE_FU_CROSSBAR, 0, 2, CtrlType(OPT_NAH, no_fu_in, no_routing, fu_xbar_sel)))
  send(dut, ctrl_pkt(CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR, 0, 5, CtrlType(OPT_NAH, no_fu_in, routing_xbar_sel, no_fu_xbar)))
  dut.sim_tick()
  assert counts(dut) == (3, 2, 5)

  # A prologue packet right behind the terminate is kept.
  send(dut, ctrl_pkt(CMD_TERMINATE, 0, 0))
  send(dut, ctrl_pkt(CMD_CONFIG_PROLOGUE_FU, 1, 4))
  dut.sim_tick()
  assert counts(dut) == (0, 0, 0)
  assert int(dut.prologue_count_reg_fu[1]) == 4

def test_reduce_response_after_terminate_does_not_block_later_packets():
  data_nbits = 16
  DataType = mk_data(data_nbits, 1)
  ctrl_mem_size = 4
  num_fu_inports = 2
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  num_tiles = 4
  data_mem_size_global = 16
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  num_registers_per_reg_bank = 16

  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  CtrlType = mk_ctrl(num_fu_inports,
                     num_fu_outports,
                     num_tile_inports,
                     num_tile_outports,
                     num_registers_per_reg_bank)
  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, num_tiles, CgraPayloadType)

  FuInType = mk_bits(clog2(num_fu_inports + 1))
  TileInType = mk_bits(clog2(num_tile_inports + num_fu_inports + 1))
  FuOutType = mk_bits(clog2(num_fu_outports + 1))
  num_routing_outports = num_tile_outports + num_fu_inports
  no_fu_in = [FuInType(0)] * num_fu_inports
  no_routing = [TileInType(0)] * num_routing_outports
  no_fu_xbar = [FuOutType(0)] * num_routing_outports

  def ctrl_pkt(cmd, ctrl_addr, count, ctrl = CtrlType(OPT_NAH, no_fu_in, no_routing, no_fu_xbar)):
    #                       src  dst  src cgra  dst cgra  src x  src y  dst x  dst y  opq  vc
    return IntraCgraPktType(0,   1,   0,        0,        0,     0,     0,     0,     0,   0,
                            CgraPayloadType(cmd, data = DataType(count, 1), ctrl = ctrl, ctrl_addr = ctrl_addr))

  def send(dut, pkt):
    dut.recv_pkt_from_controller.msg @= pkt
    dut.recv_pkt_from_controller.val @= 1
    dut.sim_eval_combinational()
    assert dut.recv_pkt_from_controller.rdy
    dut.sim_tick()
    dut.recv_pkt_from_controller.val @= 0

  dut = CtrlMemDynamicRTL(IntraCgraPktType,
                          ctrl_mem_size, num_fu_inports, num_fu_outports,
                          num_tile_inports, num_tile_outports, 1, num_tiles)
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  dut.sim_tick()

  # The kernel is terminated while its global reduce is pending, so the FU
  # never takes the total.
  dut.send_to_element.rdy @= 0
  send(dut, ctrl_pkt(CMD_LAUNCH, 0, 0))
  send(dut, ctrl_pkt(CMD_TERMINATE, 0, 0))
  dut.sim_tick()
  send(dut, ctrl_pkt(CMD_GLOBAL_REDUCE_ADD_RESPONSE, 0, 100))
  send(dut, ctrl_pkt(CMD_CONFIG_PROLOGUE_FU, 1, 4))
  dut.sim_tick()
  dut.sim_tick()
  assert int(dut.prologue_count_reg_fu[1]) == 4

class ResponseTestHarness(Component):
  def construct(s, MemUnit, CtrlPktType, ctrl_mem_size, num_fu_inports,
                num_fu_outports, num_tile_inports, num_tile_outports,
                num_tiles, ctrl_pkts, element_sink_msgs, element_sink_delay):

    CgraPayloadType = CtrlPktType.get_field_type(kAttrPayload)
    s.src_pkt = TestSrcRTL(CtrlPktType, ctrl_pkts)
    s.sink_element = TestSinkRTL(CgraPayloadType, element_sink_msgs,
                                 initial_delay = element_sink_delay)

    s.ctrl_mem = MemUnit(CtrlPktType,
                         ctrl_mem_size, num_fu_inports, num_fu_outports,
                         num_tile_inports, num_tile_outports, 1, num_tiles)

    s.src_pkt.send //= s.ctrl_mem.recv_pkt_from_controller
    s.ctrl_mem.send_to_element //= s.sink_element.recv
    s.ctrl_mem.recv_from_element.val //= 0
    s.ctrl_mem.recv_from_element.msg //= CgraPayloadType()
    s.ctrl_mem.send_pkt_to_controller.rdy //= 0
    s.ctrl_mem.send_ctrl.rdy //= 0

  def done(s):
    return s.src_pkt.done() and s.sink_element.done()

  def line_trace(s):
    return s.ctrl_mem.line_trace()

# The FU is not ready when the reduce response reaches the head of the queue.
def test_reduce_response_waits_for_element():
  MemUnit = CtrlMemDynamicRTL
  data_nbits = 16
  DataType = mk_data(data_nbits, 1)
  ctrl_mem_size = 16
  num_fu_inports = 2
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  num_tiles = 4

  data_mem_size_global = 16
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  num_registers_per_reg_bank = 16
  num_cgra_columns = 1
  num_cgra_rows = 1

  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

  CtrlType = mk_ctrl(num_fu_inports,
                     num_fu_outports,
                     num_tile_inports,
                     num_tile_outports,
                     num_registers_per_reg_bank)

  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)

  IntraCgraPktType = mk_intra_cgra_pkt(num_cgra_columns,
                                       num_cgra_rows,
                                       num_tiles,
                                       CgraPayloadType)

  responses = [CgraPayloadType(CMD_GLOBAL_REDUCE_ADD_RESPONSE, DataType(100, 1)),
               CgraPayloadType(CMD_GLOBAL_REDUCE_MUL_RESPONSE, DataType(7, 1))]
                                 # src dst src/dst x/y       opq vc payload
  src_ctrl_pkt = [IntraCgraPktType(0,  1,  0, 0, 0, 0, 0, 0, 0,  0, payload)
                  for payload in [CgraPayloadType(CMD_LAUNCH)] + responses]
  element_sink_delay = 5

  th = ResponseTestHarness(MemUnit,
                           IntraCgraPktType,
                           ctrl_mem_size,
                           num_fu_inports,
                           num_fu_outports,
                           num_tile_inports,
                           num_tile_outports,
                           num_tiles,
                           src_ctrl_pkt,
                           responses,
                           element_sink_delay)
  run_sim(th)

@pytest.mark.parametrize("data_bits,addr_bits", [(8, 7), (32, 7), (64, 40)])
def test_config_fifo(data_bits, addr_bits, cmdline_opts):
  Data = mk_data(data_bits, 1)
  Ctrl = mk_ctrl(4, 2, 4, 4, 8)
  Payload = mk_cgra_payload(Data, mk_bits(addr_bits), Ctrl, mk_bits(5))
  Packet = mk_intra_cgra_pkt(1, 1, 16, Payload)
  dut = config_model_with_cmdline_opts(
      CtrlMemDynamicRTL(Packet, 17, 4, 2, 4, 4, 1, 16, 1, 0), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.recv_pkt_from_controller.val @= 0
  dut.recv_pkt_from_controller.msg @= Packet()
  dut.recv_from_element.val @= 0
  dut.recv_from_element.msg @= Payload()
  dut.send_ctrl.rdy @= 0
  dut.send_to_element.rdy @= 1
  dut.send_pkt_to_controller.rdy @= 1
  dut.cgra_id @= 0
  dut.tile_id @= 3
  dut.sim_reset()

  def enqueue(payload):
    dut.recv_pkt_from_controller.msg @= Packet(src=16, dst=3, opaque=0xa5, payload=payload)
    dut.recv_pkt_from_controller.val @= 1
    dut.sim_eval_combinational()
    if not dut.recv_pkt_from_controller.rdy:
      pytest.fail("Configuration FIFO unexpectedly stalled")
    dut.sim_tick()
    dut.recv_pkt_from_controller.val @= 0
    dut.sim_eval_combinational()

  ctrl = Ctrl(operation=OPT_ADD, vector_factor_power=3, is_last_ctrl=1, reduce_id=1)
  fields = {
    "fu_in": [4, 3, 2, 1],
    "routing_xbar_outport": [8, 7, 6, 5, 4, 3, 2, 1],
    "fu_xbar_outport": [2, 1, 0, 2, 1, 0, 2, 1],
    "write_reg_from": [1, 2, 3, 0],
    "write_reg_idx": [7, 6, 5, 4],
    "read_reg_towards": [3, 2, 1, 0],
    "read_reg_idx": [0, 1, 2, 3],
    "read_reg_retain": [1, 1, 0, 1],
  }
  for name, values in fields.items():
    setattr(ctrl, name, [Type(value) for Type, value in zip(Ctrl.get_field_type(name), values)])
  enqueue(Payload(CMD_CONFIG, ctrl=ctrl, ctrl_addr=16))

  selectors = Ctrl()
  selectors.routing_xbar_outport[0] = mk_bits(4)(8)
  selectors.fu_xbar_outport[0] = mk_bits(2)(1)
  for cmd, count in ((CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR, 3),
                     (CMD_CONFIG_PROLOGUE_FU_CROSSBAR, 2),
                     (CMD_CONFIG_PROLOGUE_FU, 1)):
    enqueue(Payload(cmd, Data(count, 1), 0, selectors, 15))

  # Parameter commands follow CONFIG back-to-back; their data must not be
  # confused with the control word, even for wider payloads.
  for cmd in (CMD_CONFIG_LOOP_LOWER, CMD_CONFIG_GEP_STRIDE,
              CMD_GLOBAL_REDUCE_ADD_RESPONSE, CMD_GLOBAL_REDUCE_MUL_RESPONSE):
    payload = Payload(cmd, Data((1 << (data_bits - 1)) + cmd, 1, 1, 1),
                      (1 << addr_bits) - 1, Ctrl(), 16, 2)
    enqueue(payload)
    if not dut.send_to_element.val or dut.send_to_element.msg != payload:
      pytest.fail(f"Parameter command lost fields or gained a cycle: {dut.send_to_element}")

  enqueue(Payload(CMD_CONFIG_CTRL_LOWER_BOUND, Data(16, 1)))
  enqueue(Payload(CMD_CONFIG_TOTAL_CTRL_COUNT, Data(2, 1)))
  enqueue(Payload(CMD_LAUNCH))
  dut.sim_tick()
  if int(dut.prologue_count_outport_routing_crossbar[15][7]) != 3:
    pytest.fail("Routing prologue selector/count changed")
  if int(dut.prologue_count_outport_fu_crossbar[15][1]) != 2:
    pytest.fail("FU prologue selector/count changed")

  # Stalling execution must keep the complete configured word intact.
  for _ in range(3):
    if not dut.send_ctrl.val or dut.send_ctrl.msg != ctrl:
      pytest.fail(f"Configured control word changed: {dut.send_ctrl}")
    dut.sim_tick()

  dut.send_ctrl.rdy @= 1
  for _ in range(2):
    if not dut.send_ctrl.val or dut.send_pkt_to_controller.val:
      pytest.fail("Stopped before the programmed number of steps")
    dut.sim_tick()
  if not dut.send_pkt_to_controller.val or dut.send_pkt_to_controller.msg.payload.cmd != CMD_COMPLETE:
    pytest.fail("Missing completion after the programmed number of steps")

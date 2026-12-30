"""
==========================================================================
RetRTL_test.py
==========================================================================
Test cases for functional unit Ret.

Author : Cheng Tan
  Date : September 21, 2021
"""

from pymtl3 import *
import pytest
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..RetRTL import RetRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.opt_type import *
from ....lib.messages import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, FunctionUnit, IntraCgraPktType, DataType, CtrlType,
                CgraPayloadType,
                num_inports, num_outports,
                data_mem_size,
                ctrl_mem_size,
                data_nbits,
                src_in,
                src_opt,
                sink):
    CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
   
    s.src_in = TestSrcRTL(DataType, src_in)
    s.src_opt = TestSrcRTL(CtrlType, src_opt)
    s.sink = TestSinkRTL(CgraPayloadType, sink)

    s.dut = FunctionUnit(IntraCgraPktType, num_inports, num_outports)

    s.src_in.send //= s.dut.recv_in[0]
    s.src_opt.send //= s.dut.recv_opt
    s.dut.send_to_ctrl_mem //= s.sink.recv
    s.dut.ctrl_addr_inport //= CtrlAddrType(0)

  def done(s):
    return s.src_opt.done() and s.src_in.done() and s.sink.done()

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
    print("{}:{}".format(ncycles, test_harness.line_trace()))

  # Check timeout
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

def test_Ret():
  FU = RetRTL
  data_nbits = 16
  DataType = mk_data(data_nbits, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 2
  CtrlType = mk_ctrl(num_inports, num_outports)
  ctrl_mem_size = 4
  data_mem_size = 16

  DataAddrType = mk_bits(clog2(data_mem_size))

  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)

  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)

  FuInType = mk_bits(clog2(num_inports + 1))
  src_in =  [DataType(1, 0), DataType(2, 1), DataType(3, 1)]
  src_opt = [CtrlType(OPT_RET, [FuInType(1), FuInType(0)]),
             CtrlType(OPT_RET, [FuInType(1), FuInType(0)]),
             CtrlType(OPT_RET, [FuInType(1), FuInType(0)])]
  sink = [CgraPayloadType(CMD_COMPLETE, data = DataType(2, 1), ctrl = CtrlType(OPT_RET))]
  th = TestHarness(FU, IntraCgraPktType, DataType, CtrlType, CgraPayloadType,
                   num_inports, num_outports, data_mem_size, ctrl_mem_size,
                   data_nbits, src_in, src_opt, sink)
  run_sim(th)

def test_Ret_Void():
  FU = RetRTL
  data_nbits = 16
  DataType = mk_data(data_nbits, 1)
  num_inports = 2
  num_outports = 2
  CtrlType = mk_ctrl(num_inports, num_outports)
  ctrl_mem_size = 4
  data_mem_size = 16

  DataAddrType = mk_bits(clog2(data_mem_size))
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

  CgraPayloadType = mk_cgra_payload(DataType,
                                    DataAddrType,
                                    CtrlType,
                                    CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))

  # Test inputs: first with predicate=0 (should be ignored),
  # then with predicate=1 (should trigger counting)
  src_in =  [DataType(1, 0), DataType(2, 1), DataType(3, 1)]
  src_opt = [CtrlType(OPT_RET_VOID, [FuInType(1), FuInType(0)]),
             CtrlType(OPT_RET_VOID, [FuInType(1), FuInType(0)]),
             CtrlType(OPT_RET_VOID, [FuInType(1), FuInType(0)])]

  # Expected output: CMD_COMPLETE with void data (i.e., 0) after.
  sink = [CgraPayloadType(CMD_COMPLETE,
                          data = 0,
                          ctrl = CtrlType(OPT_RET_VOID))]

  th = TestHarness(FU, IntraCgraPktType, DataType, CtrlType, CgraPayloadType,
                   num_inports, num_outports, data_mem_size, ctrl_mem_size,
                   data_nbits, src_in, src_opt, sink)
  run_sim(th)


@pytest.mark.parametrize("operation", [OPT_RET, OPT_RET_VOID])
@pytest.mark.parametrize("vector_power", [0, 1])
def test_return_packet(operation, vector_power, cmdline_opts):
  Data = mk_data(32, 1, 1)
  Ctrl = mk_ctrl(4, 2, 4, 4, 8)
  Payload = mk_cgra_payload(Data, mk_bits(7), Ctrl, mk_bits(5))
  Packet = mk_intra_cgra_pkt(1, 1, 16, Payload)
  dut = config_model_with_cmdline_opts(RetRTL(Packet, 4, 2), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  # Exercise real input selection with all execution-control fields nonzero.
  ctrl = Ctrl(operation, [4, 3, 2, 1], [1, 2, 3, 4, 5, 6, 7, 8],
              [1, 2, 1, 2, 1, 2, 1, 2], vector_power, 1,
              [1, 2, 3, 1], [7, 6, 5, 4], [3, 2, 1, 3], [4, 5, 6, 7])
  data = Data(0x87654321, 1, 1, 1)
  expected = Payload(CMD_COMPLETE, data if operation == OPT_RET else Data(),
                     0, Ctrl(operation), 0)
  dut.clear @= 0
  dut.ctrl_addr_inport @= 3
  dut.recv_opt.msg @= ctrl
  dut.recv_opt.val @= 1
  dut.recv_const.msg @= Data()
  dut.recv_const.val @= 0
  dut.recv_from_ctrl_mem.msg @= Payload()
  dut.recv_from_ctrl_mem.val @= 0
  dut.from_mem_rdata.msg @= Data()
  dut.from_mem_rdata.val @= 0
  dut.to_mem_raddr.rdy @= 0
  dut.to_mem_waddr.rdy @= 0
  dut.to_mem_wdata.rdy @= 0
  for port in dut.send_out:
    port.rdy @= 1
  for index, port in enumerate(dut.recv_in):
    port.msg @= data if index == 3 else Data(index, 1)
    port.val @= 1
  dut.send_to_ctrl_mem.rdy @= 0
  if vector_power:
    dut.sim_eval_combinational()
    if dut.send_to_ctrl_mem.val or dut.recv_opt.rdy:
      pytest.fail("Return issued before the vector factor was reached")
    dut.sim_tick()

  # Preserve result/opcode and backpressure across the existing vector cadence.
  for cycle, ready in enumerate((0, 0, 1)):
    valid = int(not vector_power or cycle % 2 == 0)
    dut.send_to_ctrl_mem.rdy @= ready
    dut.sim_eval_combinational()
    if int(dut.send_to_ctrl_mem.val) != valid or dut.send_to_ctrl_mem.msg != expected:
      pytest.fail(f"Unexpected return packet: {dut.send_to_ctrl_mem.msg}")
    if int(dut.recv_opt.rdy) != ready or [int(port.rdy) for port in dut.recv_in] != [0, 0, 0, ready]:
      pytest.fail("Return consumed the wrong input or ignored backpressure")
    dut.sim_tick()

  dut.sim_eval_combinational()
  if dut.send_to_ctrl_mem.val:
    pytest.fail("Completed control slot returned twice")

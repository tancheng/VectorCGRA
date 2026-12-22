"""
==========================================================================
RegisterBankRTL_test.py
==========================================================================
Test cases for RegisterBankRTL.

Author : Cheng Tan, Yanghui Ou
  Date : Feb 7, 2025; Dec 8, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.SinkRTL import SinkRTL as TestSinkRTL
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..RegisterBankRTL import RegisterBankRTL
from ....lib.messages import *
from ....lib.opt_type import *
from ....lib.util.common import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, DataType, ConfigType, reg_bank_id, num_registers,
                src_opt, src_msgs, sink_msgs):

    s.sink = TestSinkRTL(DataType, sink_msgs)

    s.reg_bank = RegisterBankRTL(DataType, ConfigType, reg_bank_id,
                                 num_registers)

    s.reg_bank.inport_wdata[PORT_INDEX_ROUTING_CROSSBAR] //= src_msgs[PORT_INDEX_ROUTING_CROSSBAR]
    s.reg_bank.inport_wdata[PORT_INDEX_FU_CROSSBAR] //= src_msgs[PORT_INDEX_FU_CROSSBAR]
    s.reg_bank.inport_wdata[PORT_INDEX_CONST] //= src_msgs[PORT_INDEX_CONST]
    s.reg_bank.inport_valid[PORT_INDEX_ROUTING_CROSSBAR] //= 1
    s.reg_bank.inport_valid[PORT_INDEX_FU_CROSSBAR] //= 1
    s.reg_bank.inport_valid[PORT_INDEX_CONST] //= 1
    s.reg_bank.inport_opt //= src_opt
    s.reg_bank.send_data_to_fu //= s.sink.recv
    # The routing-crossbar read path is unused in this test.
    s.reg_bank.send_data_to_xbar.rdy //= 0
    s.reg_bank.clear //= 0

    # Mimics the tile's per-step completion for this FU-only read
    # config: the step completes as soon as the FU path accepts,
    # consuming the token and committing any parked skid-buffer write.
    s.ctrl_proceed = Wire(1)
    s.reg_bank.inport_ctrl_proceed //= s.ctrl_proceed

    @update
    def emulate_step_completion():
      s.ctrl_proceed @= s.reg_bank.send_data_to_fu.val & s.reg_bank.send_data_to_fu.rdy

  def done(s):
    return s.sink.done()

  def line_trace(s):
    return s.reg_bank.line_trace()

def run_sim(test_harness, cmdline_opts = None, max_cycles = 10):
  test_harness.elaborate()
  if cmdline_opts is not None:
    test_harness = config_model_with_cmdline_opts(
        test_harness, cmdline_opts, duts = ['reg_bank'])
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

def test_reg_bank(cmdline_opts):
  DataType = mk_data(16, 1)
  num_fu_inports = 4
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  num_registers_per_reg_bank = 16
  reg_bank_id = 1

  ConfigType = mk_ctrl(num_fu_inports,
                       num_fu_outports,
                       num_tile_inports,
                       num_tile_outports,
                       num_registers_per_reg_bank)
  FuInType = mk_bits(clog2(num_fu_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_fu_inports)]

  src_opt = ConfigType(OPT_ADD_CONST, pickRegister)
  src_opt.write_reg_from[reg_bank_id] = b2(2)
  # Writes data into reg[15].
  src_opt.write_reg_idx[reg_bank_id] = b4(15)
  # read_reg_towards: 0=nothing, 1=FU, 2=routing_xbar, 3=both
  src_opt.read_reg_towards[reg_bank_id] = b2(1)
  # Reads data from reg[15].
  src_opt.read_reg_idx[reg_bank_id] = b4(15) # read after write

  write_data = [DataType(10, 1), DataType(11, 1), DataType(12, 1)]
  expected_read_data = [DataType(0, 0), DataType(11, 1), DataType(11, 1)]

  th = TestHarness(DataType, ConfigType, reg_bank_id, num_registers_per_reg_bank,
                   src_opt, write_data, expected_read_data)
  run_sim(th, cmdline_opts)


def test_skid_occupied_blocks_direct_write_no_collision(cmdline_opts):
  # Regression test: while a parked write occupies the skid buffer
  # (skid_valid == 1), outport_wr_rdy must be 0 even if a new write targets
  # a different free register. Otherwise wr_en and skid_commit both assert
  # on the same cycle, skid_commit wins the single RegisterFile write port,
  # and the direct write's data is silently lost while its token_valid bit
  # is still set.
  DataType = mk_data(16, 1)
  num_fu_inports = 4
  num_fu_outports = 2
  num_tile_inports = 4
  num_tile_outports = 4
  num_registers_per_reg_bank = 4
  reg_bank_id = 0

  ConfigType = mk_ctrl(num_fu_inports,
                       num_fu_outports,
                       num_tile_inports,
                       num_tile_outports,
                       num_registers_per_reg_bank)
  FuInType = mk_bits(clog2(num_fu_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_fu_inports)]

  dut = RegisterBankRTL(DataType, ConfigType, reg_bank_id,
                        num_registers_per_reg_bank)
  dut.elaborate()
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  def make_opt(wr_from, wr_idx, rd_towards, rd_idx):
    opt = ConfigType(OPT_ADD_CONST, pickRegister)
    opt.write_reg_from[reg_bank_id] = b2(wr_from)
    opt.write_reg_idx[reg_bank_id] = b2(wr_idx)
    opt.read_reg_towards[reg_bank_id] = b2(rd_towards)
    opt.read_reg_idx[reg_bank_id] = b2(rd_idx)
    return opt

  dut.clear @= 0
  dut.send_data_to_fu.rdy @= 1
  dut.send_data_to_xbar.rdy @= 0
  for p in range(3):
    dut.inport_wdata[p] @= DataType(0, 0)
    dut.inport_valid[p] @= 0

  # Cycle 0: read reg[0] (unarmed) and write 99 to reg[0] with
  # ctrl_proceed = 0 -> parks (reg[0]=99) into skid buffer.
  dut.inport_opt @= make_opt(PORT_FU_CROSSBAR, 0, READ_TOWARDS_FU, 0)
  dut.inport_wdata[PORT_INDEX_FU_CROSSBAR] @= DataType(99, 1)
  dut.inport_valid[PORT_INDEX_FU_CROSSBAR] @= 1
  dut.inport_ctrl_proceed @= 0
  dut.sim_eval_combinational()
  assert dut.outport_wr_rdy == 1
  dut.sim_tick()

  # Cycle 1: skid holds (reg[0]=99) and commits on ctrl_proceed = 1.
  # Simultaneously offer a direct write (77) to a DIFFERENT free register
  # reg[1]. outport_wr_rdy MUST be 0 so 77 is backpressured rather than
  # colliding with skid_commit on the single write port.
  dut.inport_opt @= make_opt(PORT_FU_CROSSBAR, 1, READ_TOWARDS_FU, 0)
  dut.inport_wdata[PORT_INDEX_FU_CROSSBAR] @= DataType(77, 1)
  dut.inport_valid[PORT_INDEX_FU_CROSSBAR] @= 1
  dut.inport_ctrl_proceed @= 1
  dut.sim_eval_combinational()
  assert dut.outport_wr_rdy == 0
  dut.sim_tick()

  # Cycle 2: skid is now empty; reg[0] holds 99 and reg[1] accepts 77.
  dut.inport_opt @= make_opt(PORT_FU_CROSSBAR, 1, READ_TOWARDS_FU, 0)
  dut.inport_wdata[PORT_INDEX_FU_CROSSBAR] @= DataType(77, 1)
  dut.inport_valid[PORT_INDEX_FU_CROSSBAR] @= 1
  dut.inport_ctrl_proceed @= 1
  dut.sim_eval_combinational()
  assert dut.outport_wr_rdy == 1
  assert dut.send_data_to_fu.val == 1
  assert dut.send_data_to_fu.msg == DataType(99, 1)
  dut.sim_tick()

  # Cycle 3: verify reg[1] received 77 intact (not lost to collision).
  dut.inport_opt @= make_opt(0, 0, READ_TOWARDS_FU, 1)
  dut.inport_valid[PORT_INDEX_FU_CROSSBAR] @= 0
  dut.inport_ctrl_proceed @= 1
  dut.sim_eval_combinational()
  assert dut.send_data_to_fu.val == 1
  assert dut.send_data_to_fu.msg == DataType(77, 1)

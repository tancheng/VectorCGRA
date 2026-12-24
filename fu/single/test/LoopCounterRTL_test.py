"""
==========================================================================
LoopCounterRTL_test.py
==========================================================================
Test cases for functional unit LoopCounterRTL.

Author : Shangkun Li, Yanghui Ou
  Date : Jan 21, 2026; Dec 18, 2026
"""

from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogVerilatorImportPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..LoopCounterRTL import LoopCounterRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.cmd_type import *
from ....lib.messages import *
from ....lib.opt_type import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness( Component ):

  def construct( s, FunctionUnit, IntraCgraPktType, DataType, CtrlType,
                 CgraPayloadType, num_inports, num_outports,
                 src_const, src_opt, src_from_ctrl, sink_out, sink_to_ctrl,
                 ctrl_addrs, opt_initial_delay = 0,
                 sink_out_interval_delay  = 0,
                 sink_ctrl_interval_delay = 0 ):

    s.src_const     = TestSrcRTL( DataType, src_const )
    s.src_opt       = TestSrcRTL(
      CtrlType, src_opt, initial_delay = opt_initial_delay
    )
    s.src_from_ctrl = TestSrcRTL( CgraPayloadType, src_from_ctrl )
    s.sink_out      = TestSinkRTL(
      DataType, sink_out, interval_delay = sink_out_interval_delay
    )
    s.sink_to_ctrl  = TestSinkRTL(
      CgraPayloadType, sink_to_ctrl,
      interval_delay = sink_ctrl_interval_delay,
    )

    s.dut = FunctionUnit( IntraCgraPktType, num_inports, num_outports )

    s.ctrl_addrs  = ctrl_addrs
    s.cycle_count = Wire( mk_bits( 32 ) )

    s.src_const.send        //= s.dut.recv_const
    s.src_opt.send          //= s.dut.recv_opt
    s.src_from_ctrl.send    //= s.dut.recv_from_ctrl_mem
    s.dut.send_out[0]       //= s.sink_out.recv
    s.dut.send_to_ctrl_mem  //= s.sink_to_ctrl.recv

    @update_ff
    def update_cycle():
      if s.reset:
        s.cycle_count <<= 0
      else:
        s.cycle_count <<= s.cycle_count + 1

    @update
    def set_ctrl_addr():
      if s.cycle_count < len( s.ctrl_addrs ):
        s.dut.ctrl_addr_inport @= s.ctrl_addrs[ s.cycle_count ]
      else:
        s.dut.ctrl_addr_inport @= s.ctrl_addrs[-1] if s.ctrl_addrs else 0

  def done( s ):
    return (
      s.src_const.done() and
      s.src_opt.done() and
      s.src_from_ctrl.done() and
      s.sink_out.done() and
      s.sink_to_ctrl.done()
    )

  def line_trace( s ):
    return s.dut.line_trace()

#-------------------------------------------------------------------------
# Helper functions
#-------------------------------------------------------------------------

def mk_loop_counter_types( num_inports = 4, num_outports = 2,
                           data_mem_size = 8, ctrl_mem_size = 8 ):
  DataType        = mk_data( 32, 1 )
  CtrlType        = mk_ctrl(
    num_inports, num_outports, num_inports, num_outports
  )
  AddrType        = mk_bits( clog2( data_mem_size ) )
  CtrlAddrType    = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType = mk_cgra_payload(
    DataType, AddrType, CtrlType, CtrlAddrType
  )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  return DataType, CtrlType, CgraPayloadType, IntraCgraPktType

def mk_ctrl_cmd( CgraPayloadType, DataType, CtrlType, cmd, val, pred, addr ):
  return CgraPayloadType( cmd, DataType( val, pred ), 0, CtrlType( 0 ), addr )

def run_sim( test_harness, cmdline_opts, max_cycles = 100 ):
  test_harness.elaborate()
  test_harness.dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'WIDTH', 'WIDTHCONCAT' ],
  )
  test_harness = config_model_with_cmdline_opts(
    test_harness, cmdline_opts, duts = [ 'dut' ]
  )
  test_harness.apply( DefaultPassGroup() )
  test_harness.sim_reset()

  ncycles = 0
  print()
  print( f"{ncycles}:{test_harness.line_trace()}" )
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print( f"{ncycles}:{test_harness.line_trace()}" )

  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

#-------------------------------------------------------------------------
# Test cases
#-------------------------------------------------------------------------

def test_leaf_counter_basic( cmdline_opts ):
  # Basic counter: for (i = 0; i < 5; i++) at ctrl_addr = 0
  DataType, CtrlType, CgraPayloadType, IntraCgraPktType = (
    mk_loop_counter_types()
  )

  src_const     = []
  src_opt       = [ CtrlType( OPT_LOOP_COUNT ) ] * 10
  src_from_ctrl = [
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_LOWER, 0, 1, 0
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_UPPER, 5, 1, 0
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_STEP,  1, 1, 0
    ),
  ]

  sink_out = [
    DataType( 0, 1 ),
    DataType( 1, 1 ),
    DataType( 2, 1 ),
    DataType( 3, 1 ),
    DataType( 4, 1 ),
    DataType( 5, 0 ),
    DataType( 5, 0 ),
    DataType( 5, 0 ),
    DataType( 5, 0 ),
    DataType( 5, 0 ),
  ]
  sink_to_ctrl = [
    CgraPayloadType(
      CMD_LEAF_COUNTER_COMPLETE, DataType( 0, 0 ), 0,
      CtrlType( OPT_LOOP_COUNT ), 0,
    )
  ]
  ctrl_addrs = [ 0 ] * 10

  th = TestHarness(
    LoopCounterRTL, IntraCgraPktType, DataType, CtrlType, CgraPayloadType,
    4, 2, src_const, src_opt, src_from_ctrl, sink_out, sink_to_ctrl,
    ctrl_addrs, opt_initial_delay = 3,
  )
  run_sim( th, cmdline_opts )

def test_loop_counter_with_step( cmdline_opts ):
  # Counter with step: for (i = 0; i < 10; i += 2) at ctrl_addr = 1
  DataType, CtrlType, CgraPayloadType, IntraCgraPktType = (
    mk_loop_counter_types()
  )

  src_const     = []
  src_opt       = [ CtrlType( OPT_LOOP_COUNT ) ] * 8
  src_from_ctrl = [
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_LOWER, 0,  1, 1
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_UPPER, 10, 1, 1
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_STEP,  2,  1, 1
    ),
  ]

  sink_out = [
    DataType( 0, 1 ),
    DataType( 2, 1 ),
    DataType( 4, 1 ),
    DataType( 6, 1 ),
    DataType( 8, 1 ),
    DataType( 10, 0 ),
    DataType( 10, 0 ),
    DataType( 10, 0 ),
  ]
  sink_to_ctrl = [
    CgraPayloadType(
      CMD_LEAF_COUNTER_COMPLETE, DataType( 0, 0 ), 0,
      CtrlType( OPT_LOOP_COUNT ), 1,
    )
  ]
  ctrl_addrs = [ 1 ] * 20

  th = TestHarness(
    LoopCounterRTL, IntraCgraPktType, DataType, CtrlType, CgraPayloadType,
    4, 2, src_const, src_opt, src_from_ctrl, sink_out, sink_to_ctrl,
    ctrl_addrs, opt_initial_delay = 3,
  )
  run_sim( th, cmdline_opts )

def test_shadow_register_basic( cmdline_opts ):
  # Shadow register delivery at ctrl_addr = 2
  DataType, CtrlType, CgraPayloadType, IntraCgraPktType = (
    mk_loop_counter_types()
  )

  src_const     = []
  src_opt       = [ CtrlType( OPT_LOOP_DELIVERY ) ] * 4
  src_from_ctrl = [
    CgraPayloadType(
      CMD_UPDATE_COUNTER_SHADOW_VALUE, DataType( 5, 1 ),  0, CtrlType( 0 ), 2
    ),
    CgraPayloadType(
      CMD_UPDATE_COUNTER_SHADOW_VALUE, DataType( 10, 1 ), 0, CtrlType( 0 ), 2
    ),
  ]

  sink_out = [
    DataType( 5, 1 ),
    DataType( 10, 1 ),
    DataType( 10, 1 ),
    DataType( 10, 1 ),
  ]
  sink_to_ctrl = []
  ctrl_addrs   = [ 2 ] * 20

  th = TestHarness(
    LoopCounterRTL, IntraCgraPktType, DataType, CtrlType, CgraPayloadType,
    4, 2, src_const, src_opt, src_from_ctrl, sink_out, sink_to_ctrl,
    ctrl_addrs,
  )
  run_sim( th, cmdline_opts )

def test_counter_reset( cmdline_opts ):
  # Reset leaf counter at ctrl_addr = 0 mid-execution
  DataType, CtrlType, CgraPayloadType, IntraCgraPktType = (
    mk_loop_counter_types()
  )

  src_const     = []
  src_opt       = [ CtrlType( OPT_LOOP_COUNT ) ] * 12
  src_from_ctrl = [
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_LOWER,  0, 1, 0
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_UPPER,  5, 1, 0
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_STEP,   1, 1, 0
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, 0,                      0, 0, 0
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, 0,                      0, 0, 0
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, 0,                      0, 0, 0
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_RESET_LEAF_COUNTER, 0, 0, 0
    ),
  ]

  sink_out = [
    DataType( 0, 1 ),
    DataType( 1, 1 ),
    DataType( 2, 1 ),
    DataType( 3, 1 ),
    DataType( 0, 1 ),
    DataType( 1, 1 ),
    DataType( 2, 1 ),
    DataType( 3, 1 ),
    DataType( 4, 1 ),
    DataType( 5, 0 ),
    DataType( 5, 0 ),
    DataType( 5, 0 ),
  ]
  sink_to_ctrl = [
    CgraPayloadType(
      CMD_LEAF_COUNTER_COMPLETE, DataType( 0, 0 ), 0,
      CtrlType( OPT_LOOP_COUNT ), 0,
    )
  ]
  ctrl_addrs = [ 0 ] * 20

  th = TestHarness(
    LoopCounterRTL, IntraCgraPktType, DataType, CtrlType, CgraPayloadType,
    4, 2, src_const, src_opt, src_from_ctrl, sink_out, sink_to_ctrl,
    ctrl_addrs, opt_initial_delay = 3,
  )
  run_sim( th, cmdline_opts )

def test_leaf_counter_backpressure( cmdline_opts ):
  # Backpressure on both send_out[0] and send_to_ctrl_mem
  DataType, CtrlType, CgraPayloadType, IntraCgraPktType = (
    mk_loop_counter_types()
  )

  src_const     = []
  src_opt       = [ CtrlType( OPT_LOOP_COUNT ) ] * 5
  src_from_ctrl = [
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_LOWER, 1, 1, 3
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_UPPER, 7, 1, 3
    ),
    mk_ctrl_cmd(
      CgraPayloadType, DataType, CtrlType, CMD_CONFIG_LOOP_STEP,  2, 1, 3
    ),
  ]

  sink_out = [
    DataType( 1, 1 ),
    DataType( 3, 1 ),
    DataType( 5, 1 ),
    DataType( 7, 0 ),
    DataType( 7, 0 ),
  ]
  sink_to_ctrl = [
    CgraPayloadType(
      CMD_LEAF_COUNTER_COMPLETE, DataType( 0, 0 ), 0,
      CtrlType( OPT_LOOP_COUNT ), 3,
    )
  ]
  ctrl_addrs = [ 3 ] * 40

  th = TestHarness(
    LoopCounterRTL, IntraCgraPktType, DataType, CtrlType, CgraPayloadType,
    4, 2, src_const, src_opt, src_from_ctrl, sink_out, sink_to_ctrl,
    ctrl_addrs, opt_initial_delay = 3,
    sink_out_interval_delay = 2, sink_ctrl_interval_delay = 2,
  )
  run_sim( th, cmdline_opts, max_cycles = 120 )

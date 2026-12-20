"""
==========================================================================
LoopControlRTL_test.py
==========================================================================
Test cases for functional unit LoopControlRTL.

Author : Shiran Guo, Yanghui Ou
  Date : Nov 7, 2025; Dec 18, 2026
"""

from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogVerilatorImportPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..LoopControlRTL import LoopControlRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.messages import *
from ....lib.opt_type import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness( Component ):

  def construct( s, FunctionUnit, IntraCgraPktType, DataType, CtrlType,
                 num_inports, num_outports,
                 src_parent_valid, src_start, src_end, src_step, src_opt,
                 sink_index, sink_valid,
                 sink_index_init_delay = 0, sink_index_interval_delay = 0,
                 sink_valid_init_delay = 0, sink_valid_interval_delay = 0 ):

    s.src_parent_valid = TestSrcRTL( DataType, src_parent_valid )
    s.src_start        = TestSrcRTL( DataType, src_start )
    s.src_end          = TestSrcRTL( DataType, src_end )
    s.src_step         = TestSrcRTL( DataType, src_step )
    s.src_opt          = TestSrcRTL( CtrlType, src_opt )
    s.sink_index       = TestSinkRTL(
      DataType, sink_index,
      initial_delay  = sink_index_init_delay,
      interval_delay = sink_index_interval_delay,
    )
    s.sink_valid       = TestSinkRTL(
      DataType, sink_valid,
      initial_delay  = sink_valid_init_delay,
      interval_delay = sink_valid_interval_delay,
    )

    s.dut = FunctionUnit( IntraCgraPktType, num_inports, num_outports )

    s.src_parent_valid.send //= s.dut.recv_in[0]
    s.src_start.send        //= s.dut.recv_in[1]
    s.src_end.send          //= s.dut.recv_in[2]
    s.src_step.send         //= s.dut.recv_in[3]
    s.src_opt.send          //= s.dut.recv_opt
    s.dut.send_out[0]       //= s.sink_index.recv
    s.dut.send_out[1]       //= s.sink_valid.recv

  def done( s ):
    return (
      s.src_parent_valid.done() and
      s.src_opt.done() and
      s.sink_index.done() and
      s.sink_valid.done()
    )

  def line_trace( s ):
    return s.dut.line_trace()

#-------------------------------------------------------------------------
# Helper functions
#-------------------------------------------------------------------------

def mk_loop_control_types( num_inports = 4, num_outports = 2 ):
  DataType        = mk_data( 32, 1 )
  CtrlType        = mk_ctrl( num_inports, num_outports )
  DataAddrType    = mk_bits( clog2( 8 ) )
  CtrlAddrType    = mk_bits( clog2( 8 ) )
  CgraPayloadType = mk_cgra_payload(
    DataType, DataAddrType, CtrlType, CtrlAddrType
  )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pick_register    = [ FuInType( x + 1 ) for x in range( num_inports ) ]
  return DataType, CtrlType, IntraCgraPktType, pick_register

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

def test_loop_control_basic( cmdline_opts ):
  DataType, CtrlType, IntraCgraPktType, pick_reg = mk_loop_control_types()

  # Loop: for i = 0; i < 5; i += 1
  num_iterations   = 5
  src_parent_valid = [ DataType( 1, 1 ) for _ in range( num_iterations + 1 ) ]
  src_start        = [ DataType( 0, 1 ) for _ in range( num_iterations + 1 ) ]
  src_end          = [ DataType( 5, 1 ) for _ in range( num_iterations + 1 ) ]
  src_step         = [ DataType( 1, 1 ) for _ in range( num_iterations + 1 ) ]
  src_opt          = [
    CtrlType( OPT_LOOP_CONTROL, pick_reg )
    for _ in range( num_iterations + 1 )
  ]

  sink_index = (
    [ DataType( i, 1 ) for i in range( num_iterations ) ] +
    [ DataType( num_iterations, 0 ) ]
  )
  sink_valid = (
    [ DataType( 1, 1 ) for _ in range( num_iterations ) ] +
    [ DataType( 0, 1 ) ]
  )

  th = TestHarness(
    LoopControlRTL, IntraCgraPktType, DataType, CtrlType, 4, 2,
    src_parent_valid, src_start, src_end, src_step, src_opt,
    sink_index, sink_valid,
  )
  run_sim( th, cmdline_opts )

def test_loop_control_step( cmdline_opts ):
  DataType, CtrlType, IntraCgraPktType, pick_reg = mk_loop_control_types()

  # Loop: for i = 0; i < 10; i += 2
  num_iterations   = 5
  src_parent_valid = [ DataType( 1, 1 )  for _ in range( num_iterations + 1 ) ]
  src_start        = [ DataType( 0, 1 )  for _ in range( num_iterations + 1 ) ]
  src_end          = [ DataType( 10, 1 ) for _ in range( num_iterations + 1 ) ]
  src_step         = [ DataType( 2, 1 )  for _ in range( num_iterations + 1 ) ]
  src_opt          = [
    CtrlType( OPT_LOOP_CONTROL, pick_reg )
    for _ in range( num_iterations + 1 )
  ]

  expected_indices = [ 0, 2, 4, 6, 8 ]
  sink_index       = (
    [ DataType( i, 1 ) for i in expected_indices ] + [ DataType( 10, 0 ) ]
  )
  sink_valid       = (
    [ DataType( 1, 1 ) for _ in range( num_iterations ) ] +
    [ DataType( 0, 1 ) ]
  )

  th = TestHarness(
    LoopControlRTL, IntraCgraPktType, DataType, CtrlType, 4, 2,
    src_parent_valid, src_start, src_end, src_step, src_opt,
    sink_index, sink_valid,
  )
  run_sim( th, cmdline_opts )

def test_loop_control_nested( cmdline_opts ):
  DataType, CtrlType, IntraCgraPktType, pick_reg = mk_loop_control_types()

  # Inner loop: for j = 0; j < 3; j++
  num_iterations   = 3
  src_parent_valid = [ DataType( 1, 1 ) for _ in range( num_iterations + 1 ) ]
  src_start        = [ DataType( 0, 1 ) for _ in range( num_iterations + 1 ) ]
  src_end          = [ DataType( 3, 1 ) for _ in range( num_iterations + 1 ) ]
  src_step         = [ DataType( 1, 1 ) for _ in range( num_iterations + 1 ) ]
  src_opt          = [
    CtrlType( OPT_LOOP_CONTROL, pick_reg )
    for _ in range( num_iterations + 1 )
  ]

  sink_index = (
    [ DataType( i, 1 ) for i in range( num_iterations ) ] +
    [ DataType( num_iterations, 0 ) ]
  )
  sink_valid = (
    [ DataType( 1, 1 ) for _ in range( num_iterations ) ] +
    [ DataType( 0, 1 ) ]
  )

  th = TestHarness(
    LoopControlRTL, IntraCgraPktType, DataType, CtrlType, 4, 2,
    src_parent_valid, src_start, src_end, src_step, src_opt,
    sink_index, sink_valid,
  )
  run_sim( th, cmdline_opts )

def test_loop_control_asymmetric_backpressure( cmdline_opts ):
  DataType, CtrlType, IntraCgraPktType, pick_reg = mk_loop_control_types()

  num_iterations   = 4
  src_parent_valid = [ DataType( 1, 1 ) for _ in range( num_iterations + 1 ) ]
  src_start        = [ DataType( 1, 1 ) for _ in range( num_iterations + 1 ) ]
  src_end          = [ DataType( 9, 1 ) for _ in range( num_iterations + 1 ) ]
  src_step         = [ DataType( 2, 1 ) for _ in range( num_iterations + 1 ) ]
  src_opt          = [
    CtrlType( OPT_LOOP_CONTROL, pick_reg )
    for _ in range( num_iterations + 1 )
  ]

  sink_index = (
    [ DataType( i, 1 ) for i in [ 1, 3, 5, 7 ] ] + [ DataType( 9, 0 ) ]
  )
  sink_valid = (
    [ DataType( 1, 1 ) for _ in range( num_iterations ) ] +
    [ DataType( 0, 1 ) ]
  )

  th = TestHarness(
    LoopControlRTL, IntraCgraPktType, DataType, CtrlType, 4, 2,
    src_parent_valid, src_start, src_end, src_step, src_opt,
    sink_index, sink_valid,
    sink_index_init_delay = 2, sink_index_interval_delay = 1,
    sink_valid_init_delay = 0, sink_valid_interval_delay = 3,
  )
  run_sim( th, cmdline_opts, max_cycles = 120 )

def test_loop_control_val_independent_of_rdy( cmdline_opts ):
  DataType, CtrlType, IntraCgraPktType, pick_reg = mk_loop_control_types()
  dut = LoopControlRTL( IntraCgraPktType, 4, 2 )
  dut.elaborate()
  dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'WIDTH', 'WIDTHCONCAT' ],
  )
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  # Drive valid inputs while BOTH outputs are stalled (rdy = 0)
  dut.recv_in[0].val  @= b1(1)
  dut.recv_in[0].msg  @= DataType( 1, 1 )
  dut.recv_in[1].val  @= b1(1)
  dut.recv_in[1].msg  @= DataType( 10, 1 )
  dut.recv_in[2].val  @= b1(1)
  dut.recv_in[2].msg  @= DataType( 20, 1 )
  dut.recv_in[3].val  @= b1(1)
  dut.recv_in[3].msg  @= DataType( 3, 1 )
  dut.recv_opt.val    @= b1(1)
  dut.recv_opt.msg    @= CtrlType( OPT_LOOP_CONTROL, pick_reg )
  dut.send_out[0].rdy @= b1(0)
  dut.send_out[1].rdy @= b1(0)
  dut.clear           @= b1(0)
  dut.sim_eval_combinational()

  # val MUST be asserted even when rdy is 0 (no val <- rdy loop)
  assert dut.send_out[0].val         == b1(1)
  assert dut.send_out[1].val         == b1(1)
  assert dut.send_out[0].msg.payload == Bits32( 10 )
  assert dut.recv_opt.rdy            == b1(0)
  assert dut.recv_in[0].rdy          == b1(0)

  # State must not advance while stalled
  dut.sim_tick()
  dut.sim_eval_combinational()
  assert dut.send_out[0].val         == b1(1)
  assert dut.send_out[0].msg.payload == Bits32( 10 )

  # Accept output 0 first, keep output 1 stalled
  dut.send_out[0].rdy @= b1(1)
  dut.send_out[1].rdy @= b1(0)
  dut.sim_eval_combinational()
  assert dut.recv_opt.rdy == b1(0)
  dut.sim_tick()

  # Output 0 must not re-fire; output 1 remains valid with same iteration
  dut.send_out[0].rdy @= b1(1)
  dut.send_out[1].rdy @= b1(1)
  dut.sim_eval_combinational()
  assert dut.send_out[0].val == b1(0)
  assert dut.send_out[1].val == b1(1)
  assert dut.recv_opt.rdy    == b1(1)
  dut.sim_tick()

  # Next iteration produces start + step = 13 on both outputs
  dut.send_out[0].rdy @= b1(0)
  dut.send_out[1].rdy @= b1(0)
  dut.sim_eval_combinational()
  assert dut.send_out[0].val         == b1(1)
  assert dut.send_out[1].val         == b1(1)
  assert dut.send_out[0].msg.payload == Bits32( 13 )

  # Asserting clear resets back to start = 10
  dut.clear @= b1(1)
  dut.sim_tick()
  dut.clear @= b1(0)
  dut.sim_eval_combinational()
  assert dut.send_out[0].msg.payload == Bits32( 10 )

def test_loop_control_holds_vector_pred_across_stall( cmdline_opts ):
  DataType, CtrlType, IntraCgraPktType, pick_reg = mk_loop_control_types()
  dut = LoopControlRTL( IntraCgraPktType, 4, 2, vector_factor_power = 0 )
  dut.elaborate()
  dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'WIDTH', 'WIDTHCONCAT' ],
  )
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  # Control requests vector_factor_power=1 (2 steps) with is_last_ctrl=1.
  # On cycle 0, reached_vector_factor is 0; Fu's vector counter ticks on
  # recv_opt.val so reached_vector_factor becomes 1 on cycle 1.
  vf_opt = CtrlType(
    OPT_LOOP_CONTROL, pick_reg, vector_factor_power = 1, is_last_ctrl = 1
  )

  dut.recv_in[0].val  @= b1(1)
  dut.recv_in[0].msg  @= DataType( 1, 1 )
  dut.recv_in[1].val  @= b1(1)
  dut.recv_in[1].msg  @= DataType( 0, 1 )
  dut.recv_in[2].val  @= b1(1)
  dut.recv_in[2].msg  @= DataType( 5, 1 )
  dut.recv_in[3].val  @= b1(1)
  dut.recv_in[3].msg  @= DataType( 1, 1 )
  dut.recv_opt.val    @= b1(1)
  dut.recv_opt.msg    @= vf_opt
  dut.clear           @= b1(0)

  # Cycle 0: accept output 1 only, stall output 0.
  dut.send_out[0].rdy @= b1(0)
  dut.send_out[1].rdy @= b1(1)
  dut.sim_eval_combinational()
  assert dut.send_out[0].val           == b1(1)
  assert dut.send_out[1].val           == b1(1)
  assert dut.send_out[0].msg.predicate == b1(0)
  assert dut.send_out[1].msg.predicate == b1(0)
  assert dut.recv_opt.rdy              == b1(0)
  dut.sim_tick()

  # Cycle 1: output 0 is still pending; its predicate MUST remain 0
  # (matching output 1) even though live reached_vector_factor is now 1.
  dut.send_out[0].rdy @= b1(0)
  dut.send_out[1].rdy @= b1(0)
  dut.sim_eval_combinational()
  assert dut.send_out[0].val           == b1(1)
  assert dut.send_out[1].val           == b1(0)
  assert dut.send_out[0].msg.payload   == Bits32( 0 )
  assert dut.send_out[0].msg.predicate == b1(0)

  # Accept output 0 to complete iteration 0.
  dut.send_out[0].rdy @= b1(1)
  dut.sim_eval_combinational()
  assert dut.send_out[0].msg.predicate == b1(0)
  assert dut.recv_opt.rdy              == b1(1)
  dut.sim_tick()

  # Next iteration uses live reached_vector_factor and advances index.
  dut.send_out[0].rdy @= b1(1)
  dut.send_out[1].rdy @= b1(1)
  dut.sim_eval_combinational()
  assert dut.send_out[0].val         == b1(1)
  assert dut.send_out[1].val         == b1(1)
  assert dut.send_out[0].msg.payload == Bits32( 1 )

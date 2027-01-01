"""
==========================================================================
CrossbarRTL_test.py
==========================================================================
Test cases for CrossbarRTL.

Author : Cheng Tan, Yanghui Ou
  Date : Dec 9, 2019; Dec 25, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CrossbarRTL import CrossbarRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.opt_type import *
from ...lib.messages import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness( Component ):

  def construct( s, CrossbarUnit, DataType, CtrlType,
                 num_inports, num_outports, src_data, src_routing,
                 sink_out, sink_intervals=None ):

    num_tiles      = 1
    ctrl_mem_size  = 6
    s.num_inports  = num_inports
    s.num_outports = num_outports

    # Crossbar outport selector width: clog2(num_inports + 1) bits.
    InType = mk_bits( clog2( num_inports + 1 ) )

    if sink_intervals is None:
      sink_intervals = [ 0 ] * num_outports

    s.src_opt  = TestSrcRTL( CtrlType, src_routing )
    s.src_data = [ TestSrcRTL( DataType, src_data[i] )
                   for i in range( num_inports ) ]
    s.sink_out = [ TestSinkRTL( DataType, sink_out[i],
                                initial_delay=0,
                                interval_delay=sink_intervals[i] )
                   for i in range( num_outports ) ]

    s.dut = CrossbarUnit( DataType, CtrlType, num_inports,
                          num_outports, num_tiles, ctrl_mem_size )

    s.dut.cgra_id          //= 0
    s.dut.tile_id          //= 0
    s.dut.crossbar_id      //= 0
    s.dut.compute_done     //= 0
    s.dut.ctrl_addr_inport //= 0
    s.dut.clear            //= 0

    for i in range( num_inports ):
      s.src_data[i].send //= s.dut.recv_data[i]
      for addr in range( ctrl_mem_size ):
        s.dut.prologue_count_inport[addr][i] //= 0
    s.src_opt.send //= s.dut.recv_opt

    # routing_xbar_outport in CtrlType may be wider than InType
    # (mk_ctrl uses clog2(num_tile_inports + num_fu_inports + 1)).
    # Truncate to InType width when connecting to crossbar_outport.
    @update
    def connect_crossbar_outports():
      for i in range( num_outports ):
        s.dut.crossbar_outport[i] @= trunc(
          s.src_opt.send.msg.routing_xbar_outport[i], InType
        )

    for i in range( num_outports ):
      s.dut.send_data[i] //= s.sink_out[i].recv

  def done( s ):
    done = True
    for i in range( s.num_inports ):
      if not s.src_data[i].done():
        done = False
        break
    for i in range( s.num_outports ):
      if not s.sink_out[i].done():
        done = False
        break
    return done

  def line_trace( s ):
    return s.dut.line_trace()

#-------------------------------------------------------------------------
# Simulation helper
#-------------------------------------------------------------------------

def run_sim( test_harness, cmdline_opts=None, max_cycles=30 ):
  test_harness = config_model_with_cmdline_opts(
    test_harness, cmdline_opts, duts=[ 'dut' ]
  )
  test_harness.apply( DefaultPassGroup() )
  test_harness.sim_reset()

  # Run simulation
  ncycles = 0
  print()
  print( "{}:{}".format( ncycles, test_harness.line_trace() ) )
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print( "{}:{}".format( ncycles, test_harness.line_trace() ) )

  # Check timeout
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

#-------------------------------------------------------------------------
# Test parameters and cases
#-------------------------------------------------------------------------

FU                   = CrossbarRTL
num_fu_inports       = 2
num_fu_outports      = 2
num_tile_inports     = 3
num_tile_outports    = 1
num_routing_outports = num_fu_inports + num_tile_outports
num_ctrl_operations  = 64
TileInType           = mk_bits(
  clog2( num_tile_inports + num_fu_inports + 1 )
)
CrossbarInType       = mk_bits( clog2( num_tile_inports + 1 ) )
FuInType             = mk_bits( clog2( num_fu_inports + 1 ) )
FuOutType            = mk_bits( clog2( num_fu_outports + 1 ) )
DataType             = mk_data( 16, 1 )
PredicateType        = mk_predicate( 1, 1 )
CtrlType             = mk_ctrl( num_fu_inports,
                                num_fu_outports,
                                num_tile_inports,
                                num_tile_outports )
pickRegister         = [ FuInType( x + 1 ) for x in range( num_fu_inports ) ]

def test_crossbar( cmdline_opts ):
  src_opt  = [ CtrlType( OPT_ADD, pickRegister,
                         # routing_xbar_output
                         [ TileInType(2), TileInType(3), TileInType(1) ],
                         # fu_xbar_output
                         [ FuOutType(0),  FuOutType(0),  FuOutType(0) ] ) ]
  src_data = [ [ DataType(3, 1) ], [ DataType(2, 1) ], [ DataType(9, 1) ] ]
  sink_out = [ [ DataType(2, 1) ], [ DataType(9, 1) ], [ DataType(3, 1) ] ]
  th = TestHarness( FU, DataType, CtrlType, num_tile_inports,
                    num_routing_outports, src_data, src_opt, sink_out )
  run_sim( th, cmdline_opts )

def test_multi_cast( cmdline_opts ):
  src_opt  = [ CtrlType( OPT_ADD, pickRegister,
                         # routing_xbar_output
                         [ TileInType(2), TileInType(1), TileInType(1) ],
                         # fu_xbar_output
                         [ FuOutType(0),  FuOutType(0),  FuOutType(0) ] ),
               CtrlType( OPT_NAH, pickRegister,
                         # routing_xbar_output
                         [ TileInType(0), TileInType(0), TileInType(3) ],
                         # fu_xbar_output
                         [ FuOutType(0),  FuOutType(0),  FuOutType(0) ] ) ]
  src_data = [ [ DataType(3, 1) ], [ DataType(2, 1) ], [ DataType(9, 1) ] ]
  sink_out = [ [ DataType(2, 1) ],
               [ DataType(3, 1) ],
               [ DataType(3, 1), DataType(9, 1) ] ]
  th = TestHarness( FU, DataType, CtrlType, num_tile_inports,
                    num_routing_outports, src_data, src_opt, sink_out )
  run_sim( th, cmdline_opts )

def test_multi_cast_staggered_backpressure( cmdline_opts ):
  src_opt  = [ CtrlType( OPT_ADD, pickRegister,
                         # routing_xbar_output
                         [ TileInType(1), TileInType(1), TileInType(1) ],
                         # fu_xbar_output
                         [ FuOutType(0),  FuOutType(0),  FuOutType(0) ] ),
               CtrlType( OPT_ADD, pickRegister,
                         # routing_xbar_output
                         [ TileInType(2), TileInType(3), TileInType(2) ],
                         # fu_xbar_output
                         [ FuOutType(0),  FuOutType(0),  FuOutType(0) ] ) ]
  src_data = [ [ DataType(5, 1) ], [ DataType(7, 1) ], [ DataType(11, 1) ] ]
  sink_out = [ [ DataType(5, 1), DataType(7, 1) ],
               [ DataType(5, 1), DataType(11, 1) ],
               [ DataType(5, 1), DataType(7, 1) ] ]
  th = TestHarness( FU, DataType, CtrlType, num_tile_inports,
                    num_routing_outports, src_data, src_opt, sink_out,
                    sink_intervals=[ 0, 2, 1 ] )
  run_sim( th, cmdline_opts )

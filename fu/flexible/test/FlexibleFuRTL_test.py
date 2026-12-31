"""
==========================================================================
FlexibleFuRTL_test.py
==========================================================================
Test cases for flexible functional unit.

Author : Cheng Tan, Yanghui Ou
  Date : Dec 14, 2019; Dec 15, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.test_utils import run_sim

from ..FlexibleFuRTL import FlexibleFuRTL
from ...single.AdderRTL import AdderRTL
from ...single.CompRTL import CompRTL
from ...single.GrantRTL import GrantRTL
from ...single.LogicRTL import LogicRTL
from ...single.LoopCounterRTL import LoopCounterRTL
from ...single.MemUnitRTL import MemUnitRTL
from ...single.MulRTL import MulRTL
from ...single.NahRTL import NahRTL
from ...single.PhiRTL import PhiRTL
from ...single.RetRTL import RetRTL
from ...single.ShifterRTL import ShifterRTL
from ...vector.VectorAllReduceRTL import VectorAllReduceRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.cmd_type import CMD_COMPLETE, CMD_GLOBAL_REDUCE_ADD_RESPONSE
from ....lib.messages import *
from ....lib.opt_type import *


#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness( Component ):

  def construct( s, FunctionUnit, FuList, IntraCgraPktType,
                 DataType, CtrlType, data_mem_size, ctrl_mem_size,
                 num_inports, num_outports, src0_msgs, src1_msgs,
                 ctrl_msgs, sink0_msgs, const_msgs=None,
                 prologue_count=0, ctrl_mem_sink_msgs=None ):

    CgraPayloadType = IntraCgraPktType.get_field_type( kAttrPayload )
    AddrType        = mk_bits( clog2( data_mem_size ) )

    s.src_in0         = TestSrcRTL( DataType, src0_msgs )
    s.src_in1         = TestSrcRTL( DataType, src1_msgs )
    s.wait_for_const  = const_msgs is not None
    s.src_const       = TestSrcRTL(
        DataType, src1_msgs if const_msgs is None else const_msgs )
    s.src_opt         = TestSrcRTL( CtrlType, ctrl_msgs )
    s.sink_out0       = TestSinkRTL( DataType, sink0_msgs )

    s.wait_for_ctrl_sink = ctrl_mem_sink_msgs is not None
    s.sink_ctrl_mem      = TestSinkRTL(
        CgraPayloadType,
        [] if ctrl_mem_sink_msgs is None else ctrl_mem_sink_msgs,
    )

    s.dut = FunctionUnit(
        IntraCgraPktType, num_inports, num_outports, 1, FuList )

    s.src_const.send        //= s.dut.recv_const
    s.src_in0.send          //= s.dut.recv_in[0]
    s.src_in1.send          //= s.dut.recv_in[1]
    s.src_opt.send          //= s.dut.recv_opt
    s.dut.send_out[0]       //= s.sink_out0.recv
    s.dut.send_to_ctrl_mem  //= s.sink_ctrl_mem.recv

    for j in range( 1, num_outports ):
      s.dut.send_out[j].rdy //= b1(0)

    s.to_mem_raddr   = TestSinkRTL( AddrType, [] )
    s.from_mem_rdata = TestSrcRTL ( DataType, [] )
    s.to_mem_waddr   = TestSinkRTL( AddrType, [] )
    s.to_mem_wdata   = TestSinkRTL( DataType, [] )

    s.to_mem_raddr.recv   //= s.dut.to_mem_raddr
    s.from_mem_rdata.send //= s.dut.from_mem_rdata
    s.to_mem_waddr.recv   //= s.dut.to_mem_waddr
    s.to_mem_wdata.recv   //= s.dut.to_mem_wdata

    s.dut.recv_from_ctrl_mem.val       //= b1(0)
    s.dut.recv_from_ctrl_mem.msg       //= CgraPayloadType()
    s.dut.recv_pkt_from_controller.val //= b1(0)
    s.dut.recv_pkt_from_controller.msg //= IntraCgraPktType()
    s.dut.clear                        //= b1(0)
    s.dut.ctrl_addr_inport             //= 0
    s.dut.prologue_count_inport        //= prologue_count
    s.dut.tile_id                      //= 0

  def done( s ):
    return s.src_in0.done() and s.src_in1.done() and \
           s.src_opt.done() and s.sink_out0.done() and \
           ( ( not s.wait_for_const ) or s.src_const.done() ) and \
           ( ( not s.wait_for_ctrl_sink ) or s.sink_ctrl_mem.done() )

  def line_trace( s ):
    return s.dut.line_trace()


#-------------------------------------------------------------------------
# Helper
#-------------------------------------------------------------------------

def run_test( th, cmdline_opts ):
  run_sim( th, cmdline_opts, duts=['dut'] )


#-------------------------------------------------------------------------
# Tests
#-------------------------------------------------------------------------

def test_flexible_alu( cmdline_opts ):
  FU            = FlexibleFuRTL
  FuList        = [ AdderRTL ]
  data_bitwidth = 16
  data_mem_size = 2
  ctrl_mem_size = 2
  DataType      = mk_data( data_bitwidth, 1 )
  DataAddrType  = mk_bits( clog2( data_mem_size ) )
  num_inports   = 2
  num_outports  = 2
  CtrlType      = mk_ctrl( num_inports, num_outports )
  CtrlAddrType  = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType, CtrlType,
                                      CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pickRegister     = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  src_in0   = [ DataType( 1, 1 ), DataType( 2, 1 ), DataType( 9, 1 ) ]
  src_in1   = [ DataType( 2, 1 ), DataType( 3, 0 ), DataType( 1, 1 ) ]
  sink_out0 = [ DataType( 3, 1 ), DataType( 5, 0 ), DataType( 8, 1 ) ]
  src_opt   = [ CtrlType( OPT_ADD, pickRegister ),
                CtrlType( OPT_ADD, pickRegister ),
                CtrlType( OPT_SUB, pickRegister ) ]

  th = TestHarness( FU, FuList, IntraCgraPktType, DataType, CtrlType,
                    data_mem_size, ctrl_mem_size, num_inports,
                    num_outports, src_in0, src_in1, src_opt, sink_out0 )
  run_test( th, cmdline_opts )


def test_flexible_fu_prologue_advances_without_const( cmdline_opts ):
  FuList        = [ AdderRTL ]
  data_bitwidth = 16
  data_mem_size = 2
  ctrl_mem_size = 2
  DataType      = mk_data( data_bitwidth, 1 )
  DataAddrType  = mk_bits( clog2( data_mem_size ) )
  num_inports   = 2
  num_outports  = 2
  CtrlType      = mk_ctrl( num_inports, num_outports )
  CtrlAddrType  = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType, CtrlType,
                                      CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pick_register    = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  # Concrete example: this control word is ADD_CONST and prologue_count=1,
  # so FlexibleFuRTL turns the FU operation into OPT_NAH for this cycle.
  # The control stream still advances, but no real const token is required
  # or consumed during prologue.
  th = TestHarness(
      FlexibleFuRTL, FuList, IntraCgraPktType, DataType, CtrlType,
      data_mem_size, ctrl_mem_size, num_inports, num_outports,
      [], [], [ CtrlType( OPT_ADD_CONST, pick_register ) ], [],
      const_msgs=[], prologue_count=1,
  )
  run_test( th, cmdline_opts )


def test_flexible_mul( cmdline_opts ):
  FU            = FlexibleFuRTL
  FuList        = [ AdderRTL, MulRTL ]
  data_bitwidth = 16
  data_mem_size = 2
  ctrl_mem_size = 2
  DataType      = mk_data( data_bitwidth, 1 )
  DataAddrType  = mk_bits( clog2( data_mem_size ) )
  num_inports   = 2
  num_outports  = 2
  CtrlType      = mk_ctrl( num_inports, num_outports )
  CtrlAddrType  = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType, CtrlType,
                                      CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pickRegister     = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  src_in0   = [ DataType( 1, 1 ), DataType( 2, 1 ), DataType( 9,  1 ) ]
  src_in1   = [ DataType( 2, 1 ), DataType( 3, 0 ), DataType( 2,  1 ) ]
  sink_out0 = [ DataType( 2, 1 ), DataType( 6, 0 ), DataType( 18, 1 ) ]
  src_opt   = [ CtrlType( OPT_MUL, pickRegister ),
                CtrlType( OPT_MUL, pickRegister ),
                CtrlType( OPT_MUL, pickRegister ) ]

  th = TestHarness( FU, FuList, IntraCgraPktType, DataType, CtrlType,
                    data_mem_size, ctrl_mem_size, num_inports,
                    num_outports, src_in0, src_in1, src_opt, sink_out0 )
  run_test( th, cmdline_opts )


def test_flexible_universal( cmdline_opts ):
  FU            = FlexibleFuRTL
  FuList        = [ AdderRTL, MulRTL, LogicRTL, ShifterRTL,
                    PhiRTL, CompRTL, GrantRTL, MemUnitRTL ]
  data_bitwidth = 16
  data_mem_size = 2
  ctrl_mem_size = 2
  DataType      = mk_data( data_bitwidth, 1 )
  DataAddrType  = mk_bits( clog2( data_mem_size ) )
  num_inports   = 2
  num_outports  = 2
  CtrlType      = mk_ctrl( num_inports, num_outports )
  CtrlAddrType  = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType, CtrlType,
                                      CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pickRegister     = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  src_in0   = [ DataType( 2, 1 ), DataType( 1, 1 ), DataType( 3, 0 ) ]
  src_in1   = [ DataType( 2, 1 ), DataType( 0, 0 ), DataType( 2, 1 ) ]
  sink_out0 = [ DataType( 1, 1 ), DataType( 1, 0 ), DataType( 2, 1 ) ]
  src_opt   = [ CtrlType( OPT_EQ,       pickRegister ),
                CtrlType( OPT_GRT_PRED, pickRegister ),
                CtrlType( OPT_PHI,      pickRegister ) ]

  th = TestHarness( FU, FuList, IntraCgraPktType, DataType, CtrlType,
                    data_mem_size, ctrl_mem_size, num_inports,
                    num_outports, src_in0, src_in1, src_opt, sink_out0 )
  run_test( th, cmdline_opts )


def test_flexible_fu_does_not_mutate_fu_list( cmdline_opts ):
  FuList        = [ AdderRTL, MulRTL ]
  orig_fu_list  = list( FuList )
  data_bitwidth = 16
  data_mem_size = 2
  ctrl_mem_size = 2
  DataType      = mk_data( data_bitwidth, 1 )
  DataAddrType  = mk_bits( clog2( data_mem_size ) )
  num_inports   = 2
  num_outports  = 2
  CtrlType      = mk_ctrl( num_inports, num_outports )
  CtrlAddrType  = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType, CtrlType,
                                      CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pick_register    = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  th = TestHarness(
      FlexibleFuRTL, FuList, IntraCgraPktType, DataType, CtrlType,
      data_mem_size, ctrl_mem_size, num_inports, num_outports,
      [ DataType( 4, 1 ) ], [ DataType( 5, 1 ) ],
      [ CtrlType( OPT_ADD, pick_register ) ], [ DataType( 9, 1 ) ],
  )
  run_test( th, cmdline_opts )
  assert FuList == orig_fu_list


def test_flexible_fu_single_nah_only( cmdline_opts ):
  FuList        = [ NahRTL ]
  data_bitwidth = 16
  data_mem_size = 2
  ctrl_mem_size = 2
  DataType      = mk_data( data_bitwidth, 1 )
  DataAddrType  = mk_bits( clog2( data_mem_size ) )
  num_inports   = 2
  num_outports  = 2
  CtrlType      = mk_ctrl( num_inports, num_outports )
  CtrlAddrType  = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType, CtrlType,
                                      CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pick_register    = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  th = TestHarness(
      FlexibleFuRTL, FuList, IntraCgraPktType, DataType, CtrlType,
      data_mem_size, ctrl_mem_size, num_inports, num_outports,
      [], [], [ CtrlType( OPT_NAH, pick_register ) ], [],
      const_msgs=[],
  )
  run_test( th, cmdline_opts )


def test_flexible_fu_ctrl_mem_return( cmdline_opts ):
  FuList        = [ AdderRTL, RetRTL ]
  data_bitwidth = 16
  data_mem_size = 2
  ctrl_mem_size = 2
  DataType      = mk_data( data_bitwidth, 1 )
  DataAddrType  = mk_bits( clog2( data_mem_size ) )
  num_inports   = 2
  num_outports  = 2
  CtrlType      = mk_ctrl( num_inports, num_outports )
  CtrlAddrType  = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType, CtrlType,
                                      CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pick_register    = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  ret_data    = DataType( 42, 1 )
  ret_opt     = CtrlType( OPT_RET, pick_register )
  exp_payload = CgraPayloadType( CMD_COMPLETE, ret_data, 0, CtrlType( OPT_RET ), 0, 0 )
  th = TestHarness(
      FlexibleFuRTL, FuList, IntraCgraPktType, DataType, CtrlType,
      data_mem_size, ctrl_mem_size, num_inports, num_outports,
      [ ret_data ], [],
      [ ret_opt ], [],
      const_msgs=[], ctrl_mem_sink_msgs=[ exp_payload ],
  )
  run_test( th, cmdline_opts )

# LoopCounterRTL answers ready to every packet from the ctrl memory, so the
# total is offered for one cycle even when the output cannot be taken yet.
def test_flexible_fu_holds_reduce_total():
  DataType         = mk_data( 16, 1 )
  CtrlType         = mk_ctrl( 2, 1 )
  CgraPayloadType  = mk_cgra_payload( DataType, mk_bits( 1 ), CtrlType,
                                      mk_bits( 1 ) )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( 2 )

  dut = FlexibleFuRTL( IntraCgraPktType, 2, 1, 1,
                       [ VectorAllReduceRTL, LoopCounterRTL ] )
  dut.elaborate()
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  dut.recv_opt.msg @= CtrlType( OPT_VEC_REDUCE_ADD_GLOBAL,
                                [ FuInType( 1 ), FuInType( 2 ) ] )
  dut.recv_opt.val @= 1
  dut.recv_in[0].msg @= DataType( 0x1234, 1 )
  dut.recv_in[0].val @= 1
  dut.send_to_ctrl_mem.rdy @= 1
  dut.sim_tick()

  dut.recv_from_ctrl_mem.msg @= CgraPayloadType(
      CMD_GLOBAL_REDUCE_ADD_RESPONSE, DataType( 100, 1 ) )
  dut.recv_from_ctrl_mem.val @= 1
  dut.sim_eval_combinational()
  assert dut.recv_from_ctrl_mem.rdy
  dut.sim_tick()
  dut.recv_from_ctrl_mem.val @= 0
  dut.sim_tick()

  dut.send_out[0].rdy @= 1
  dut.sim_eval_combinational()
  assert dut.send_out[0].val
  assert dut.send_out[0].msg == DataType( 100, 1 )

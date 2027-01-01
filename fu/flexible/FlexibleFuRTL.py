"""
==========================================================================
FlexibleFuRTL.py
==========================================================================
A flexible functional unit whose functionality can be parameterized by a
list of sub-FUs. Structurally broadcasts inputs and backward ready signals
to all sub-FUs, selects active outputs via parameterized FuOutMuxRTL
instances, and separates backward ready reductions into directional update
blocks to eliminate block-level combinational loops.

Author : Cheng Tan, Yanghui Ou
  Date : Dec 24, 2019; Dec 15, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL

from ...fu.single.ExclusiveDivRTL import ExclusiveDivRTL
from ...fu.single.InclusiveDivRTL import InclusiveDivRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.single.NahRTL import NahRTL
from ...fu.single.StreamingMemUnitRTL import StreamingMemUnitRTL
from ...lib.opt_type import OPT_NAH, OPT_SYMBOL_DICT
from ...lib.util.common import PROLOGUE_MAX_COUNT
from ...lib.util.data_struct_attr import (
  kAttrCtrl,
  kAttrCtrlAddr,
  kAttrData,
  kAttrDataAddr,
  kAttrPayload,
)
from .FuOutMuxRTL import FuOutMuxRTL


#-------------------------------------------------------------------------
# FlexibleFuRTL
#-------------------------------------------------------------------------

class FlexibleFuRTL( Component ):

  def construct( s,
    CtrlPktType,
    num_inports,
    num_outports,
    num_tiles,
    FuList,
  ):

    # Local parameters (do not mutate caller's FuList)

    fu_list = list( FuList )
    if NahRTL not in fu_list:
      fu_list.append( NahRTL )

    s.fu_list_size    = len( fu_list )
    s.CgraPayloadType = CtrlPktType.get_field_type( kAttrPayload )
    s.DataType        = s.CgraPayloadType.get_field_type( kAttrData )
    s.AddrType        = s.CgraPayloadType.get_field_type( kAttrDataAddr )
    s.CtrlType        = s.CgraPayloadType.get_field_type( kAttrCtrl )
    s.CtrlAddrType    = s.CgraPayloadType.get_field_type( kAttrCtrlAddr )
    PrologueCountType = mk_bits( clog2( PROLOGUE_MAX_COUNT + 1 ) )

    # Interface

    s.recv_in    = [ RecvIfcRTL( s.DataType ) for _ in range( num_inports  ) ]
    s.recv_const = RecvIfcRTL( s.DataType )
    s.recv_opt   = RecvIfcRTL( s.CtrlType )
    s.send_out   = [ SendIfcRTL( s.DataType ) for _ in range( num_outports ) ]

    s.send_to_ctrl_mem         = SendIfcRTL( s.CgraPayloadType )
    s.recv_from_ctrl_mem       = RecvIfcRTL( s.CgraPayloadType )
    s.recv_pkt_from_controller = RecvIfcRTL( CtrlPktType       )

    s.to_mem_raddr   = SendIfcRTL( s.AddrType )
    s.from_mem_rdata = RecvIfcRTL( s.DataType )
    s.to_mem_waddr   = SendIfcRTL( s.AddrType )
    s.to_mem_wdata   = SendIfcRTL( s.DataType )

    s.clear                 = InPort( b1 )
    s.ctrl_addr_inport      = InPort( s.CtrlAddrType )
    s.prologue_count_inport = InPort( PrologueCountType )
    s.tile_id               = InPort( mk_bits( clog2( num_tiles + 1 ) ) )

    # Components

    # PyMTL component arrays require identical ports. Instantiate dividers
    # separately because only they need the shared control handshake.
    dividers = ( ExclusiveDivRTL, InclusiveDivRTL )
    s.fu = [ fu_cls( CtrlPktType, num_inports, num_outports )
             for fu_cls in fu_list if fu_cls not in dividers ]

    s.send_out_mux         = [ FuOutMuxRTL( s.DataType, s.fu_list_size )
                               for _ in range( num_outports ) ]
    s.send_to_ctrl_mem_mux = FuOutMuxRTL( s.CgraPayloadType, s.fu_list_size )

    # Internal wires

    s.effective_opt_msg = Wire( s.CtrlType )

    s.fu_recv_in_rdy_vec = [ Wire( s.fu_list_size )
                             for _ in range( num_inports ) ]

    s.fu_recv_const_rdy_vec         = Wire( s.fu_list_size )
    s.fu_recv_opt_rdy_vec           = Wire( s.fu_list_size )
    s.fu_recv_from_ctrl_mem_rdy_vec = Wire( s.fu_list_size )

    #---------------------------------------------------------------------
    # Effective operation decode (prologue forces OPT_NAH)
    #---------------------------------------------------------------------

    @update
    def up_effective_opt():
      s.effective_opt_msg @= s.recv_opt.msg
      if s.prologue_count_inport != 0:
        s.effective_opt_msg.operation @= OPT_NAH

    #---------------------------------------------------------------------
    # Structural input broadcast & output mux connections
    #---------------------------------------------------------------------

    mem_fu_indices       = []
    streaming_fu_indices = []
    regular_fus          = enumerate( s.fu )

    for i, fu_cls in enumerate( fu_list ):
      if fu_cls in dividers:
        fu = fu_cls( CtrlPktType, num_inports, num_outports )
        setattr( s, f'div_{i}', fu )
        # A stalled operation in any FU must hold the divider pipeline.
        fu.shared_step //= lambda: s.recv_opt.val & s.recv_opt.rdy
      else:
        fu_idx, fu = next( regular_fus )

      # Broadcast data, constant, control, and clear inputs
      for p in range( num_inports ):
        fu.recv_in[p].msg           //= s.recv_in[p].msg
        fu.recv_in[p].val           //= s.recv_in[p].val
        s.fu_recv_in_rdy_vec[p][i]  //= fu.recv_in[p].rdy

      fu.recv_const.msg             //= s.recv_const.msg
      fu.recv_const.val             //= s.recv_const.val
      s.fu_recv_const_rdy_vec[i]    //= fu.recv_const.rdy

      fu.recv_opt.msg               //= s.effective_opt_msg
      fu.recv_opt.val               //= s.recv_opt.val
      s.fu_recv_opt_rdy_vec[i]      //= fu.recv_opt.rdy

      fu.ctrl_addr_inport           //= s.ctrl_addr_inport
      fu.clear                      //= s.clear

      fu.recv_from_ctrl_mem.msg           //= s.recv_from_ctrl_mem.msg
      fu.recv_from_ctrl_mem.val           //= s.recv_from_ctrl_mem.val
      s.fu_recv_from_ctrl_mem_rdy_vec[i]  //= fu.recv_from_ctrl_mem.rdy

      # Forward outputs into structural FuOutMuxRTL & broadcast rdy back
      for j in range( num_outports ):
        s.send_out_mux[j].in_val[i] //= fu.send_out[j].val
        s.send_out_mux[j].in_msg[i] //= fu.send_out[j].msg
        fu.send_out[j].rdy          //= s.send_out[j].rdy

      s.send_to_ctrl_mem_mux.in_val[i] //= fu.send_to_ctrl_mem.val
      s.send_to_ctrl_mem_mux.in_msg[i] //= fu.send_to_ctrl_mem.msg
      fu.send_to_ctrl_mem.rdy          //= s.send_to_ctrl_mem.rdy

      # Memory & streaming controller ports
      if fu_cls in ( MemUnitRTL, StreamingMemUnitRTL ):
        mem_fu_indices.append( fu_idx )
      else:
        fu.to_mem_raddr.rdy   //= b1(0)
        fu.from_mem_rdata.val //= b1(0)
        fu.from_mem_rdata.msg //= s.DataType()
        fu.to_mem_waddr.rdy   //= b1(0)
        fu.to_mem_wdata.rdy   //= b1(0)

      if fu_cls == StreamingMemUnitRTL:
        streaming_fu_indices.append( fu_idx )

    # Connect muxed outputs
    for j in range( num_outports ):
      s.send_out[j].val //= s.send_out_mux[j].out_val
      s.send_out[j].msg //= s.send_out_mux[j].out_msg

    s.send_to_ctrl_mem.val //= s.send_to_ctrl_mem_mux.out_val
    s.send_to_ctrl_mem.msg //= s.send_to_ctrl_mem_mux.out_msg

    # Connect single external memory interface (or tie off if no MemUnit)
    assert len( mem_fu_indices ) <= 1, \
        "FlexibleFuRTL supports at most one memory FU per tile."
    if len( mem_fu_indices ) == 1:
      mem_fu = s.fu[ mem_fu_indices[0] ]
      s.to_mem_raddr   //= mem_fu.to_mem_raddr
      s.from_mem_rdata //= mem_fu.from_mem_rdata
      s.to_mem_waddr   //= mem_fu.to_mem_waddr
      s.to_mem_wdata   //= mem_fu.to_mem_wdata
    else:
      s.to_mem_raddr.val   //= b1(0)
      s.to_mem_raddr.msg   //= s.AddrType()
      s.from_mem_rdata.rdy //= b1(0)
      s.to_mem_waddr.val   //= b1(0)
      s.to_mem_waddr.msg   //= s.AddrType()
      s.to_mem_wdata.val   //= b1(0)
      s.to_mem_wdata.msg   //= s.DataType()

    # Connect streaming-load controller interface (or tie off rdy)
    assert len( streaming_fu_indices ) <= 1, \
        "FlexibleFuRTL supports at most one StreamingMemUnitRTL per tile."
    if len( streaming_fu_indices ) == 1:
      s.recv_pkt_from_controller //= \
          s.fu[ streaming_fu_indices[0] ].recv_from_controller_pkt
    else:
      s.recv_pkt_from_controller.rdy //= b1(0)

    #---------------------------------------------------------------------
    # Backward ready reductions (decoupled from forward paths)
    #---------------------------------------------------------------------

    @update
    def up_recv_in_rdy():
      for p in range( num_inports ):
        s.recv_in[p].rdy @= reduce_or( s.fu_recv_in_rdy_vec[p] )

    @update
    def up_recv_const_rdy():
      s.recv_const.rdy @= reduce_or( s.fu_recv_const_rdy_vec )

    @update
    def up_recv_opt_rdy():
      # Operation (especially mem access) won't perform more than once,
      # because once recv_opt.rdy fires, tile-level element_done latches.
      s.recv_opt.rdy @= reduce_or( s.fu_recv_opt_rdy_vec ) | \
                        ( s.prologue_count_inport != 0 )

    @update
    def up_recv_from_ctrl_mem_rdy():
      s.recv_from_ctrl_mem.rdy @= \
          reduce_or( s.fu_recv_from_ctrl_mem_rdy_vec )

  def line_trace( s ):
    opt_str = " #"
    if s.recv_opt.val:
      opt_str = OPT_SYMBOL_DICT[ s.recv_opt.msg.operation ]
    out_str = " | ".join(
        [ f"{x.msg}, val: {x.val}, rdy: {x.rdy}" for x in s.send_out ] )
    recv_str = " | ".join( [ str( x.msg ) for x in s.recv_in ] )
    return (
      f"[recv: {recv_str}] {opt_str} "
      f"(const: {s.recv_const.msg}, val: {s.recv_const.val}, "
      f"rdy: {s.recv_const.rdy}) ] = [out: {out_str}] "
      f"(recv_opt.rdy: {s.recv_opt.rdy}, "
      f"recv_in[0].rdy: {s.recv_in[0].rdy}, "
      f"recv_in[1].rdy: {s.recv_in[1].rdy}, "
      f"{OPT_SYMBOL_DICT[ s.recv_opt.msg.operation ]}, "
      f"recv_opt.val: {s.recv_opt.val}, "
      f"send[0].val: {s.send_out[0].val}) "
    )

"""
==========================================================================
StreamingMemUnitRTL.py
==========================================================================
Scratchpad memory streaming load unit for CGRA tiles.

Configured via controller commands (CMD_CONFIG_STREAMING_LD_START_ADDR,
CMD_CONFIG_STREAMING_LD_STRIDE, CMD_CONFIG_STREAMING_LD_END_ADDR). When
OPT_STREAM_LD enters a new control slot (ctrl_addr change), issues
strided scratchpad load requests [start, start + stride, ..., end] and
blocks recv_opt.rdy until the final response is consumed.

Author : Yufei Yang, Yanghui Ou
  Date : Jan 21, 2026; Dec 25, 2026
"""

from pymtl3 import *

from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL, ValRdySendIfcRTL
from ...lib.messages import *
from ...lib.opt_type import *


#-------------------------------------------------------------------------
# StreamingMemUnitRTL
#-------------------------------------------------------------------------

class StreamingMemUnitRTL( Component ):

  def construct( s, CtrlPktType, num_inports, num_outports,
                 vector_factor_power = 0 ):

    #---------------------------------------------------------------------
    # Derived types and constants
    #---------------------------------------------------------------------

    CgraPayloadType       = CtrlPktType.get_field_type( kAttrPayload )
    DataType              = CgraPayloadType.get_field_type( kAttrData )
    AddrType              = CgraPayloadType.get_field_type( kAttrDataAddr )
    CtrlType              = CgraPayloadType.get_field_type( kAttrCtrl )
    CtrlAddrType          = CgraPayloadType.get_field_type( kAttrCtrlAddr )
    VectorFactorPowerType = mk_bits( 3 )
    VectorFactorType      = mk_bits( 8 )
    s.CgraPayloadType     = mk_cgra_payload(
      DataType, AddrType, CtrlType, CtrlAddrType,
    )

    #---------------------------------------------------------------------
    # Interfaces
    #---------------------------------------------------------------------

    s.recv_in                  = [ ValRdyRecvIfcRTL( DataType )
                                   for _ in range( num_inports ) ]
    s.recv_const               = ValRdyRecvIfcRTL( DataType )
    s.recv_opt                 = ValRdyRecvIfcRTL( CtrlType )
    s.send_out                 = [ ValRdySendIfcRTL( DataType )
                                   for _ in range( num_outports ) ]
    s.send_to_ctrl_mem         = ValRdySendIfcRTL( s.CgraPayloadType )
    s.recv_from_ctrl_mem       = ValRdyRecvIfcRTL( s.CgraPayloadType )
    s.recv_from_controller_pkt = ValRdyRecvIfcRTL( CtrlPktType )
    s.ctrl_addr_inport         = InPort( CtrlAddrType )

    # Scratchpad memory ports wired to DataMemControllerRTL at top level.
    s.to_mem_raddr   = ValRdySendIfcRTL( AddrType )
    s.from_mem_rdata = ValRdyRecvIfcRTL( DataType )
    s.to_mem_waddr   = ValRdySendIfcRTL( AddrType )
    s.to_mem_wdata   = ValRdySendIfcRTL( DataType )

    # Shared FU interface port (used by PhiRTL during context switch).
    s.clear = InPort( b1 )

    # Structural tie-offs for unused ports (OPT_STREAM_LD reads no inputs
    # and never writes memory).
    for i in range( num_inports ):
      s.recv_in[i].rdy //= b1(0)
    for j in range( 1, num_outports ):
      s.send_out[j].val //= b1(0)
      s.send_out[j].msg //= DataType()
    s.recv_const.rdy               //= b1(0)
    s.send_to_ctrl_mem.val         //= b1(0)
    s.send_to_ctrl_mem.msg         //= s.CgraPayloadType( 0, 0, 0, 0, 0, 0 )
    s.recv_from_ctrl_mem.rdy       //= b1(0)
    s.recv_from_controller_pkt.rdy //= b1(1)
    s.to_mem_waddr.val             //= b1(0)
    s.to_mem_waddr.msg             //= AddrType(0)
    s.to_mem_wdata.val             //= b1(0)
    s.to_mem_wdata.msg             //= DataType()

    #---------------------------------------------------------------------
    # Internal state and control wires
    #---------------------------------------------------------------------

    s.vector_factor_power   = Wire( VectorFactorPowerType )
    s.vector_factor_counter = Wire( VectorFactorType )
    s.next_vector_count     = Wire( VectorFactorType )
    s.reached_vector_factor = Wire( b1 )
    s.vector_factor_power //= vector_factor_power

    # Streaming configuration registers.
    s.streaming_start_raddr = Wire( AddrType )
    s.streaming_stride      = Wire( AddrType )
    s.streaming_end_raddr   = Wire( AddrType )

    # Streaming FSM registers.
    s.ctrl_addr_reg    = Wire( CtrlAddrType )
    s.streaming_active = Wire( b1 )
    s.req_done         = Wire( b1 )
    s.req_addr         = Wire( AddrType )
    s.resp_addr        = Wire( AddrType )

    # Combinational status/handshake wires.
    s.is_stream_ld   = Wire( b1 )
    s.stream_start   = Wire( b1 )
    s.req_fire       = Wire( b1 )
    s.resp_fire      = Wire( b1 )
    s.req_is_last    = Wire( b1 )
    s.resp_is_last   = Wire( b1 )
    s.streaming_done = Wire( b1 )

    #---------------------------------------------------------------------
    # Plane 1: Decode, memory issue, and output handshaking
    #---------------------------------------------------------------------

    @update
    def up_stream_ctrl():
      s.is_stream_ld @= (
        s.recv_opt.val & ( s.recv_opt.msg.operation == OPT_STREAM_LD )
      )
      s.stream_start @= (
        s.is_stream_ld & ( s.ctrl_addr_reg != s.ctrl_addr_inport )
      )

      # Issue strided reads while active and remaining requests exist.
      s.to_mem_raddr.val   @= (
        s.is_stream_ld & s.streaming_active & ~s.req_done
      )
      s.to_mem_raddr.msg   @= s.req_addr
      s.from_mem_rdata.rdy @= s.is_stream_ld & s.send_out[0].rdy

      # Overflow-safe last-beat detection (handles end == 2^N - 1).
      s.req_is_last  @= (
        ( s.req_addr >= s.streaming_end_raddr ) |
        ( ( s.streaming_end_raddr - s.req_addr ) < s.streaming_stride ) |
        ( s.streaming_stride == AddrType(0) )
      )
      s.resp_is_last @= (
        ( s.resp_addr >= s.streaming_end_raddr ) |
        ( ( s.streaming_end_raddr - s.resp_addr ) < s.streaming_stride ) |
        ( s.streaming_stride == AddrType(0) )
      )

    @update
    def up_stream_out():
      s.req_fire  @= s.to_mem_raddr.val & s.to_mem_raddr.rdy
      s.resp_fire @= s.from_mem_rdata.val & s.from_mem_rdata.rdy

      if s.is_stream_ld:
        s.streaming_done @= s.streaming_active & s.resp_fire & s.resp_is_last
      else:
        s.streaming_done @= b1(1)

      if s.is_stream_ld:
        s.send_out[0].val           @= s.from_mem_rdata.val
        s.send_out[0].msg           @= s.from_mem_rdata.msg
        s.send_out[0].msg.predicate @= (
          s.from_mem_rdata.msg.predicate & s.reached_vector_factor
        )
        s.recv_opt.rdy              @= s.send_out[0].rdy & s.streaming_done
      else:
        s.send_out[0].val           @= b1(0)
        s.send_out[0].msg           @= DataType()
        s.recv_opt.rdy              @= b1(0)

    #---------------------------------------------------------------------
    # Plane 2: Vector-factor tracking
    #---------------------------------------------------------------------

    @update
    def up_reached_vector_factor():
      step   = VectorFactorType(1) << zext( s.vector_factor_power,
                                            VectorFactorType )
      target = VectorFactorType(1) << zext(
        s.recv_opt.msg.vector_factor_power, VectorFactorType,
      )
      s.next_vector_count     @= s.vector_factor_counter + step
      s.reached_vector_factor @= (
        s.recv_opt.val & ( s.next_vector_count >= target )
      )

    #---------------------------------------------------------------------
    # Plane 3: Registered configuration and streaming FSM state
    #---------------------------------------------------------------------

    s.cfg_addr = Wire( AddrType )

    @update
    def up_cfg_decode():
      s.cfg_addr @= trunc(
        s.recv_from_controller_pkt.msg.payload.data.payload, AddrType,
      )

    @update_ff
    def up_cfg_regs_ff():
      if s.reset:
        s.streaming_start_raddr <<= AddrType(0)
        s.streaming_stride      <<= AddrType(0)
        s.streaming_end_raddr   <<= AddrType(0)
      elif s.recv_from_controller_pkt.val:
        if ( s.recv_from_controller_pkt.msg.payload.cmd ==
             CMD_CONFIG_STREAMING_LD_START_ADDR ):
          s.streaming_start_raddr <<= s.cfg_addr
        elif ( s.recv_from_controller_pkt.msg.payload.cmd ==
               CMD_CONFIG_STREAMING_LD_STRIDE ):
          s.streaming_stride      <<= s.cfg_addr
        elif ( s.recv_from_controller_pkt.msg.payload.cmd ==
               CMD_CONFIG_STREAMING_LD_END_ADDR ):
          s.streaming_end_raddr   <<= s.cfg_addr

    @update_ff
    def up_stream_fsm_ff():
      if s.reset:
        s.ctrl_addr_reg         <<= CtrlAddrType(0)
        s.streaming_active      <<= b1(0)
        s.req_done              <<= b1(0)
        s.req_addr              <<= AddrType(0)
        s.resp_addr             <<= AddrType(0)
        s.vector_factor_counter <<= VectorFactorType(0)
      else:
        s.ctrl_addr_reg <<= s.ctrl_addr_inport

        if ( s.recv_opt.val & s.recv_opt.msg.is_last_ctrl &
             ( s.recv_opt.rdy | ~s.is_stream_ld ) ):
          if s.reached_vector_factor:
            s.vector_factor_counter <<= VectorFactorType(0)
          else:
            s.vector_factor_counter <<= s.next_vector_count

        if s.stream_start:
          s.streaming_active <<= b1(1)
          s.req_done         <<= (
            s.streaming_start_raddr > s.streaming_end_raddr
          )
          s.req_addr         <<= s.streaming_start_raddr
          s.resp_addr        <<= s.streaming_start_raddr
        elif s.streaming_done:
          s.streaming_active <<= b1(0)
          s.req_done         <<= b1(0)
          s.req_addr         <<= AddrType(0)
          s.resp_addr        <<= AddrType(0)
        else:
          if s.req_fire:
            if s.req_is_last:
              s.req_done <<= b1(1)
            else:
              s.req_addr <<= s.req_addr + s.streaming_stride
          if s.resp_fire:
            s.resp_addr <<= s.resp_addr + s.streaming_stride

  def line_trace( s ):
    opt_str = ' #'
    if s.recv_opt.val:
      opt_str = OPT_SYMBOL_DICT[s.recv_opt.msg.operation]
    out_str  = ','.join( [ str( x.msg ) for x in s.send_out ] )
    recv_str = ','.join( [ str( x.msg ) for x in s.recv_in ] )
    op_sym   = OPT_SYMBOL_DICT[s.recv_opt.msg.operation]
    return (
      f'[recv: {recv_str}] {opt_str} (const: {s.recv_const.msg}) ] = '
      f'[out: {out_str}] (s.recv_opt.rdy: {s.recv_opt.rdy}, {op_sym}, '
      f'send[0].val: {s.send_out[0].val}) '
      f'<{s.recv_const.val}|{s.recv_const.msg}>'
    )

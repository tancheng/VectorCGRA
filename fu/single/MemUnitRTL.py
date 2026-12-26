"""
==========================================================================
MemUnitRTL.py
==========================================================================
Scratchpad memory access functional unit for CGRA tiles.

Supports predicated scratchpad loads (OPT_LD, OPT_ADD_CONST_LD,
OPT_LD_CONST) and stores (OPT_STR, OPT_STR_CONST), separated into:
  - Plane 1: Opcode and operand-port decode + effective address/data mux
  - Plane 2: Unified load/store memory-request and output handshaking
  - Plane 3: In-flight load-request guard and vector-factor tracking

Author : Cheng Tan, Yanghui Ou
  Date : Nov 29, 2019; Dec 25, 2026
"""

from pymtl3 import *

from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL, ValRdySendIfcRTL
from ...lib.messages import *
from ...lib.opt_type import *


#-------------------------------------------------------------------------
# MemUnitRTL
#-------------------------------------------------------------------------

class MemUnitRTL( Component ):

  def construct( s, CtrlPktType, num_inports, num_outports,
                 vector_factor_power = 0 ):

    #---------------------------------------------------------------------
    # Derived types and constants
    #---------------------------------------------------------------------

    CgraPayloadType       = CtrlPktType.get_field_type( kAttrPayload )
    DataType              = CgraPayloadType.get_field_type( kAttrData )
    PayloadType           = DataType.get_field_type( kAttrPayload )
    AddrType              = CgraPayloadType.get_field_type( kAttrDataAddr )
    CtrlType              = CgraPayloadType.get_field_type( kAttrCtrl )
    CtrlAddrType          = CgraPayloadType.get_field_type( kAttrCtrlAddr )
    FuInType              = mk_bits( clog2( num_inports + 1 ) )
    idx_nbits             = clog2( num_inports )
    VectorFactorPowerType = mk_bits( 3 )
    VectorFactorType      = mk_bits( 8 )
    s.CgraPayloadType     = mk_cgra_payload(
      DataType, AddrType, CtrlType, CtrlAddrType,
    )

    #---------------------------------------------------------------------
    # Interfaces
    #---------------------------------------------------------------------

    s.recv_in            = [ ValRdyRecvIfcRTL( DataType )
                             for _ in range( num_inports ) ]
    s.recv_const         = ValRdyRecvIfcRTL( DataType )
    s.recv_opt           = ValRdyRecvIfcRTL( CtrlType )
    s.send_out           = [ ValRdySendIfcRTL( DataType )
                             for _ in range( num_outports ) ]
    s.send_to_ctrl_mem   = ValRdySendIfcRTL( s.CgraPayloadType )
    s.recv_from_ctrl_mem = ValRdyRecvIfcRTL( s.CgraPayloadType )
    s.ctrl_addr_inport   = InPort( CtrlAddrType )

    # Scratchpad memory ports wired to DataMemControllerRTL at top level.
    s.to_mem_raddr   = ValRdySendIfcRTL( AddrType )
    s.from_mem_rdata = ValRdyRecvIfcRTL( DataType )
    s.to_mem_waddr   = ValRdySendIfcRTL( AddrType )
    s.to_mem_wdata   = ValRdySendIfcRTL( DataType )

    # Shared FU interface port (used by PhiRTL during context switch).
    s.clear = InPort( b1 )

    # Tie-offs for unused control-memory and extra output ports.
    s.send_to_ctrl_mem.val   //= b1(0)
    s.send_to_ctrl_mem.msg   //= s.CgraPayloadType( 0, 0, 0, 0, 0, 0 )
    s.recv_from_ctrl_mem.rdy //= b1(0)
    for j in range( 1, num_outports ):
      s.send_out[j].val //= b1(0)
      s.send_out[j].msg //= DataType()

    #---------------------------------------------------------------------
    # Internal signals and state
    #---------------------------------------------------------------------

    s.in0     = Wire( FuInType )
    s.in1     = Wire( FuInType )
    s.in0_idx = Wire( idx_nbits )
    s.in1_idx = Wire( idx_nbits )
    s.in0_idx //= s.in0[0:idx_nbits]
    s.in1_idx //= s.in1[0:idx_nbits]

    s.in0_val = Wire( b1 )
    s.in1_val = Wire( b1 )
    s.in0_msg = Wire( DataType )
    s.in1_msg = Wire( DataType )

    s.is_ld           = Wire( b1 )
    s.is_add_const_ld = Wire( b1 )
    s.is_ld_const     = Wire( b1 )
    s.is_str          = Wire( b1 )
    s.is_str_const    = Wire( b1 )
    s.is_any_ld       = Wire( b1 )
    s.is_any_str      = Wire( b1 )

    s.in0_addr     = Wire( AddrType )
    s.const_addr   = Wire( AddrType )
    s.eff_raddr    = Wire( AddrType )
    s.eff_waddr    = Wire( AddrType )
    s.eff_wdata    = Wire( DataType )
    s.recv_all_val = Wire( b1 )
    s.ld_pred_zero = Wire( b1 )
    s.str_pred     = Wire( b1 )

    # Guard against duplicate load-address requests while awaiting rdata.
    s.already_sent_raddr    = Wire( b1 )
    s.vector_factor_power   = Wire( VectorFactorPowerType )
    s.vector_factor_counter = Wire( VectorFactorType )
    s.next_vector_count     = Wire( VectorFactorType )
    s.reached_vector_factor = Wire( b1 )
    s.vector_factor_power //= vector_factor_power

    #---------------------------------------------------------------------
    # Plane 1: Opcode / operand decode and effective address/data mux
    #---------------------------------------------------------------------

    @update
    def up_decode():
      opt_val = s.recv_opt.val
      op      = s.recv_opt.msg.operation

      s.is_ld           @= opt_val & ( op == OPT_LD )
      s.is_add_const_ld @= opt_val & ( op == OPT_ADD_CONST_LD )
      s.is_ld_const     @= opt_val & ( op == OPT_LD_CONST )
      s.is_str          @= opt_val & ( op == OPT_STR )
      s.is_str_const    @= opt_val & ( op == OPT_STR_CONST )
      s.is_any_ld       @= s.is_ld | s.is_add_const_ld | s.is_ld_const
      s.is_any_str      @= s.is_str | s.is_str_const

      s.in0 @= FuInType(0)
      s.in1 @= FuInType(0)
      if opt_val:
        if s.recv_opt.msg.fu_in[0] != FuInType(0):
          s.in0 @= zext( s.recv_opt.msg.fu_in[0] - FuInType(1), FuInType )
        if s.recv_opt.msg.fu_in[1] != FuInType(0):
          s.in1 @= zext( s.recv_opt.msg.fu_in[1] - FuInType(1), FuInType )

    @update
    def up_operand_select():
      s.in0_val @= s.recv_in[s.in0_idx].val
      s.in1_val @= s.recv_in[s.in1_idx].val
      s.in0_msg @= s.recv_in[s.in0_idx].msg
      s.in1_msg @= s.recv_in[s.in1_idx].msg

    if PayloadType.nbits < AddrType.nbits:
      @update
      def up_cast_addr_zext():
        s.in0_addr   @= zext( s.in0_msg.payload, AddrType )
        s.const_addr @= zext( s.recv_const.msg.payload, AddrType )
    else:
      @update
      def up_cast_addr_trunc():
        s.in0_addr   @= trunc( s.in0_msg.payload, AddrType )
        s.const_addr @= trunc( s.recv_const.msg.payload, AddrType )

    @update
    def up_eff_operands():
      if s.is_ld:
        s.eff_raddr    @= s.in0_addr
        s.eff_waddr    @= AddrType(0)
        s.eff_wdata    @= DataType()
        s.recv_all_val @= s.in0_val
        s.ld_pred_zero @= s.in0_val & ~s.in0_msg.predicate
        s.str_pred     @= b1(0)
      elif s.is_add_const_ld:
        s.eff_raddr    @= AddrType( s.in0_addr + s.const_addr )
        s.eff_waddr    @= AddrType(0)
        s.eff_wdata    @= DataType()
        s.recv_all_val @= s.in0_val & s.recv_const.val
        s.ld_pred_zero @= (
          s.in0_val & s.recv_const.val & ~s.in0_msg.predicate
        )
        s.str_pred     @= b1(0)
      elif s.is_ld_const:
        s.eff_raddr    @= s.const_addr
        s.eff_waddr    @= AddrType(0)
        s.eff_wdata    @= DataType()
        s.recv_all_val @= s.recv_const.val
        s.ld_pred_zero @= b1(0)
        s.str_pred     @= b1(0)
      elif s.is_str:
        s.eff_raddr    @= AddrType(0)
        s.eff_waddr    @= s.in0_addr
        s.eff_wdata    @= s.in1_msg
        s.recv_all_val @= s.in0_val & s.in1_val
        s.ld_pred_zero @= b1(0)
        s.str_pred     @= s.in0_msg.predicate & s.in1_msg.predicate
      elif s.is_str_const:
        s.eff_raddr    @= AddrType(0)
        s.eff_waddr    @= s.const_addr
        s.eff_wdata    @= s.in0_msg
        s.recv_all_val @= s.in0_val & s.recv_const.val
        s.ld_pred_zero @= b1(0)
        s.str_pred     @= s.in0_msg.predicate & s.recv_const.msg.predicate
      else:
        s.eff_raddr    @= AddrType(0)
        s.eff_waddr    @= AddrType(0)
        s.eff_wdata    @= DataType()
        s.recv_all_val @= b1(0)
        s.ld_pred_zero @= b1(0)
        s.str_pred     @= b1(0)

    #---------------------------------------------------------------------
    # Plane 2: Unified load / store memory and output handshaking
    #---------------------------------------------------------------------

    @update
    def up_mem_and_out():
      # Read request & response channel.
      s.to_mem_raddr.val   @= (
        s.is_any_ld & s.recv_all_val &
        ~s.ld_pred_zero & ~s.already_sent_raddr
      )
      s.to_mem_raddr.msg   @= s.eff_raddr
      s.from_mem_rdata.rdy @= s.is_any_ld & s.send_out[0].rdy

      # Write request channel (suppressed when predicate is 0).
      s.to_mem_waddr.val           @= (
        s.is_any_str & s.recv_all_val & s.str_pred
      )
      s.to_mem_waddr.msg           @= s.eff_waddr
      s.to_mem_wdata.val           @= (
        s.is_any_str & s.recv_all_val & s.str_pred
      )
      s.to_mem_wdata.msg           @= s.eff_wdata
      s.to_mem_wdata.msg.predicate @= (
        s.str_pred & s.reached_vector_factor
      )

      # Output port 0: predicated-off load synthesizes a predicate-0 token
      # without touching memory so downstream consumers drain cleanly.
      if s.ld_pred_zero:
        s.send_out[0].val           @= b1(1)
        s.send_out[0].msg           @= DataType()
        s.send_out[0].msg.predicate @= b1(0)
      elif s.is_any_ld:
        s.send_out[0].val           @= s.from_mem_rdata.val
        s.send_out[0].msg           @= s.from_mem_rdata.msg
        s.send_out[0].msg.predicate @= (
          s.from_mem_rdata.msg.predicate &
          s.reached_vector_factor &
          ( ~s.is_ld_const | s.recv_const.msg.predicate )
        )
      else:
        s.send_out[0].val           @= b1(0)
        s.send_out[0].msg           @= DataType()

    @update
    def up_input_rdy():
      str_fire   = s.recv_all_val & s.to_mem_waddr.rdy & s.to_mem_wdata.rdy
      ld_in0_rdy = (
        ( s.is_ld | s.is_add_const_ld ) &
        s.recv_all_val & s.to_mem_raddr.rdy
      )
      in0_take = ld_in0_rdy | ( s.is_any_str & str_fire )
      in1_take = s.is_str & str_fire

      for i in range( num_inports ):
        s.recv_in[i].rdy @= (
          ( ( i == s.in0_idx ) & in0_take ) |
          ( ( i == s.in1_idx ) & in1_take )
        )

      # Const queue advances on ctrl_proceed, so const loads keep rdy=1.
      s.recv_const.rdy @= (
        s.is_add_const_ld | s.is_ld_const | ( s.is_str_const & str_fire )
      )

      if s.ld_pred_zero:
        s.recv_opt.rdy @= s.send_out[0].rdy
      elif s.is_any_ld:
        s.recv_opt.rdy @= s.send_out[0].rdy & s.from_mem_rdata.val
      elif s.is_any_str:
        s.recv_opt.rdy @= str_fire
      else:
        s.recv_opt.rdy @= b1(0)

    #---------------------------------------------------------------------
    # Plane 3: Vector-factor counter and in-flight load-request guard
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

    @update_ff
    def up_state_ff():
      if s.reset:
        s.vector_factor_counter <<= VectorFactorType(0)
        s.already_sent_raddr    <<= b1(0)
      else:
        # Advance vector_factor_counter on handshake completion for memory
        # ops (so stalls do not prematurely advance it), while still
        # tracking is_last_ctrl when another FU in FlexibleFuRTL owns the
        # last-control op (where this FU's own recv_opt.rdy is 0).
        if ( s.recv_opt.val & s.recv_opt.msg.is_last_ctrl &
             ( s.recv_opt.rdy | ~( s.is_any_ld | s.is_any_str ) ) ):
          if s.reached_vector_factor:
            s.vector_factor_counter <<= VectorFactorType(0)
          else:
            s.vector_factor_counter <<= s.next_vector_count

        if ~s.recv_opt.val:
          s.already_sent_raddr <<= b1(0)
        elif s.from_mem_rdata.val & s.from_mem_rdata.rdy:
          s.already_sent_raddr <<= b1(0)
        elif s.to_mem_raddr.val & s.to_mem_raddr.rdy & ~s.already_sent_raddr:
          s.already_sent_raddr <<= b1(1)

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

"""
==========================================================================
LoopControlRTL.py
==========================================================================
Loop control functional unit for CGRA tile.

This FU generates loop indices and valid predicates with minimal
recurrence cycle length, combining bounds comparison and index increment
into a single operation. Operand index decode, forward datapath, backward
ready handshaking, and sequential index state are cleanly separated into
directional blocks so that `send_out[*].val` never depends on
`send_out[*].rdy` and no inferred latches or sequential blocking
assignments exist.

Author : Shiran Guo, Yanghui Ou
  Date : Nov 7, 2025; Dec 18, 2026
"""

from pymtl3 import *
from ..basic.Fu import Fu
from ...lib.opt_type import OPT_LOOP_CONTROL, OPT_SYMBOL_DICT
from ...lib.util.data_struct_attr import *

#-------------------------------------------------------------------------
# LoopControlRTL
#-------------------------------------------------------------------------

class LoopControlRTL( Fu ):

  def construct( s, CtrlPktType, num_inports, num_outports,
                 vector_factor_power = 0 ):

    # LoopControl needs at least 4 inputs and 2 outputs:
    # - recv_in[in0]: parent_valid (predicate from parent loop)
    # - recv_in[in1]: start value
    # - recv_in[in2]: end value
    # - recv_in[in3]: step value
    # - send_out[0] : current loop index with predicate
    # - send_out[1] : loop_valid boolean (whether loop should continue)
    assert num_inports  >= 4, "LoopControlRTL requires at least 4 input ports"
    assert num_outports >= 2, "LoopControlRTL requires at least 2 output ports"

    super( LoopControlRTL, s ).construct(
      CtrlPktType, num_inports, num_outports, 1, vector_factor_power,
    )

    # Local parameter types

    PayloadType   = s.DataType.get_field_type( kAttrPayload )
    PredicateType = s.DataType.get_field_type( kAttrPredicate )
    FuInType      = mk_bits( clog2( num_inports + 1 ) )
    RecvInIdxType = mk_bits( clog2( num_inports ) )

    # Structural tie-offs for unused interfaces

    s.recv_const.rdy         //= b1(0)
    s.recv_from_ctrl_mem.rdy //= b1(0)
    s.send_to_ctrl_mem.val   //= b1(0)
    s.send_to_ctrl_mem.msg   //= s.CgraPayloadType()

    for i in range( 2, num_outports ):
      s.send_out[i].val //= b1(0)
      s.send_out[i].msg //= s.const_zero

    # Decoded input operand port indices

    s.in0_idx = Wire( RecvInIdxType )  # parent_valid
    s.in1_idx = Wire( RecvInIdxType )  # start
    s.in2_idx = Wire( RecvInIdxType )  # end
    s.in3_idx = Wire( RecvInIdxType )  # step

    # Sequential loop state registers

    s.current_index        = Wire( PayloadType )
    s.loop_initialized_reg = Wire( b1 )
    s.out0_accepted        = Wire( b1 )
    s.out1_accepted        = Wire( b1 )
    s.vf_held              = Wire( b1 )
    s.held_reached_vf      = Wire( b1 )

    # Combinational datapath & handshake signals

    s.inputs_valid   = Wire( b1 )
    s.eff_reached_vf = Wire( b1 )
    s.next_index     = Wire( PayloadType )
    s.loop_valid     = Wire( PredicateType )
    s.fire           = Wire( b1 )

    #---------------------------------------------------------------------
    # Operand index decode
    #---------------------------------------------------------------------

    @update
    def up_operand_idx():
      s.in0_idx @= RecvInIdxType(0)
      s.in1_idx @= RecvInIdxType(0)
      s.in2_idx @= RecvInIdxType(0)
      s.in3_idx @= RecvInIdxType(0)

      if s.recv_opt.val:
        if s.recv_opt.msg.fu_in[0] != FuInType(0):
          s.in0_idx @= trunc(
            s.recv_opt.msg.fu_in[0] - FuInType(1), RecvInIdxType
          )
        if s.recv_opt.msg.fu_in[1] != FuInType(0):
          s.in1_idx @= trunc(
            s.recv_opt.msg.fu_in[1] - FuInType(1), RecvInIdxType
          )
        if s.recv_opt.msg.fu_in[2] != FuInType(0):
          s.in2_idx @= trunc(
            s.recv_opt.msg.fu_in[2] - FuInType(1), RecvInIdxType
          )
        if s.recv_opt.msg.fu_in[3] != FuInType(0):
          s.in3_idx @= trunc(
            s.recv_opt.msg.fu_in[3] - FuInType(1), RecvInIdxType
          )

    #---------------------------------------------------------------------
    # Forward datapath (strictly independent of send_out[*].rdy)
    #---------------------------------------------------------------------

    @update
    def up_datapath():
      s.send_out[0].val @= b1(0)
      s.send_out[0].msg @= s.const_zero
      s.send_out[1].val @= b1(0)
      s.send_out[1].msg @= s.const_zero

      s.loop_valid @= PredicateType(0)
      s.next_index @= PayloadType(0)

      if s.vf_held:
        s.eff_reached_vf @= s.held_reached_vf
      else:
        s.eff_reached_vf @= s.reached_vector_factor

      s.inputs_valid @= (
        s.recv_opt.val &
        ( s.recv_opt.msg.operation == OPT_LOOP_CONTROL ) &
        s.recv_in[ s.in0_idx ].val &
        s.recv_in[ s.in1_idx ].val &
        s.recv_in[ s.in2_idx ].val &
        s.recv_in[ s.in3_idx ].val
      )

      if s.inputs_valid:
        parent_valid = s.recv_in[ s.in0_idx ].msg.predicate
        start_val    = s.recv_in[ s.in1_idx ].msg.payload
        end_val      = s.recv_in[ s.in2_idx ].msg.payload
        step_val     = s.recv_in[ s.in3_idx ].msg.payload

        if ~s.loop_initialized_reg:
          output_idx = start_val
        else:
          output_idx = s.current_index

        s.next_index @= output_idx + step_val

        if output_idx < end_val:
          s.loop_valid @= parent_valid
        else:
          s.loop_valid @= PredicateType(0)

        # Output 0: current loop index with predicate
        s.send_out[0].msg.payload   @= output_idx
        s.send_out[0].msg.predicate @= s.loop_valid & s.eff_reached_vf
        s.send_out[0].val           @= ~s.out0_accepted

        # Output 1: loop_valid boolean predicate
        s.send_out[1].msg.payload   @= zext( s.loop_valid, PayloadType )
        s.send_out[1].msg.predicate @= s.eff_reached_vf
        s.send_out[1].val           @= ~s.out1_accepted

    #---------------------------------------------------------------------
    # Backward ready & completion handshake
    #---------------------------------------------------------------------

    @update
    def up_rdy():
      for i in range( num_inports ):
        s.recv_in[i].rdy @= b1(0)
      s.recv_opt.rdy @= b1(0)

      out0_done = s.out0_accepted | s.send_out[0].rdy
      out1_done = s.out1_accepted | s.send_out[1].rdy
      s.fire   @= s.inputs_valid & out0_done & out1_done

      if s.fire:
        s.recv_in[ s.in0_idx ].rdy @= b1(1)
        s.recv_in[ s.in1_idx ].rdy @= b1(1)
        s.recv_in[ s.in2_idx ].rdy @= b1(1)
        s.recv_in[ s.in3_idx ].rdy @= b1(1)
        s.recv_opt.rdy             @= b1(1)

    #---------------------------------------------------------------------
    # Sequential loop state registers
    #---------------------------------------------------------------------

    @update_ff
    def up_state():
      if s.reset | s.clear:
        s.current_index        <<= PayloadType(0)
        s.loop_initialized_reg <<= b1(0)
        s.out0_accepted        <<= b1(0)
        s.out1_accepted        <<= b1(0)
        s.vf_held              <<= b1(0)
        s.held_reached_vf      <<= b1(0)
      elif s.fire:
        s.current_index        <<= s.next_index
        s.loop_initialized_reg <<= b1(1)
        s.out0_accepted        <<= b1(0)
        s.out1_accepted        <<= b1(0)
        s.vf_held              <<= b1(0)
        s.held_reached_vf      <<= b1(0)
      elif s.inputs_valid:
        if ~s.vf_held:
          s.vf_held         <<= b1(1)
          s.held_reached_vf <<= s.reached_vector_factor
        if s.send_out[0].rdy:
          s.out0_accepted <<= b1(1)
        if s.send_out[1].rdy:
          s.out1_accepted <<= b1(1)

  #-----------------------------------------------------------------------
  # Line trace
  #-----------------------------------------------------------------------

  def line_trace( s ):
    opt_str = " #"
    if s.recv_opt.val:
      opt_str = OPT_SYMBOL_DICT.get(
        s.recv_opt.msg.operation, f"(op:{s.recv_opt.msg.operation})"
      )
    out_str = ",".join(
      [ f"{x.msg.payload}:{x.msg.predicate}" for x in s.send_out if x.val ]
    )
    return (
      f"[LC: idx={s.current_index}, nxt={s.next_index}, "
      f"valid={s.loop_valid}] {opt_str} -> [{out_str}]"
    )

"""
==========================================================================
LoopCounterRTL.py
==========================================================================
Loop Counter (DCU) functional unit for CGRA tile.

Manages per-ctrl_addr leaf loop counters and shadow registers for loop
delivery:
  1. OPT_LOOP_COUNT   : Loop-driven mode (leaf counter execution)
  2. OPT_LOOP_DELIVERY: Loop-delivery mode (shadow register output)

Command decoding, forward output generation, backward ready/enable logic,
and sequential state arrays are cleanly separated into directional blocks
with zero blocking assignments in sequential blocks and full Verilog
translation compatibility.

Author : Shangkun Li, Yanghui Ou
  Date : Jan 27, 2026; Dec 18, 2026
"""

from pymtl3 import *
from ..basic.Fu import Fu
from ...lib.cmd_type import *
from ...lib.messages import *
from ...lib.opt_type import *

#-------------------------------------------------------------------------
# LoopCounterRTL
#-------------------------------------------------------------------------

class LoopCounterRTL( Fu ):

  def construct( s, CtrlPktType, num_inports, num_outports,
                 vector_factor_power = 0 ):

    super( LoopCounterRTL, s ).construct(
      CtrlPktType, num_inports, num_outports, 1, vector_factor_power,
    )

    n_ctx = 2 ** s.CtrlAddrType.nbits

    # Structural tie-offs for unused interfaces

    for i in range( num_inports ):
      s.recv_in[i].rdy //= b1(0)

    s.recv_const.rdy //= b1(0)

    for i in range( 1, num_outports ):
      s.send_out[i].val //= b1(0)
      s.send_out[i].msg //= s.const_zero

    s.zero_ctrl_payload = Wire( s.CgraPayloadType )
    s.zero_ctrl_payload //= s.CgraPayloadType()

    # Per-ctrl_addr leaf counter state arrays

    s.leaf_lower_bound   = [ Wire( s.DataType ) for _ in range( n_ctx ) ]
    s.leaf_upper_bound   = [ Wire( s.DataType ) for _ in range( n_ctx ) ]
    s.leaf_step          = [ Wire( s.DataType ) for _ in range( n_ctx ) ]
    s.leaf_current_value = [ Wire( s.DataType ) for _ in range( n_ctx ) ]

    # Per-ctrl_addr shadow registers and completion tracking

    s.shadow_regs  = [ Wire( s.DataType ) for _ in range( n_ctx ) ]
    s.shadow_valid = [ Wire( b1 )         for _ in range( n_ctx ) ]
    s.already_done = [ Wire( b1 )         for _ in range( n_ctx ) ]

    # Decoded command signals from control memory / loop controller

    s.cmd_reset_counter = Wire( b1 )
    s.cmd_update_shadow = Wire( b1 )
    s.cmd_config_lower  = Wire( b1 )
    s.cmd_config_upper  = Wire( b1 )
    s.cmd_config_step   = Wire( b1 )
    s.target_ctrl_addr  = Wire( s.CtrlAddrType )
    s.target_ctrl_data  = Wire( s.DataType )

    # Combinational execution & handshake control signals

    s.is_loop_count     = Wire( b1 )
    s.is_loop_delivery  = Wire( b1 )
    s.loop_terminated   = Wire( b1 )
    s.send_complete_req = Wire( b1 )
    s.leaf_next_value   = Wire( s.DataType )
    s.leaf_inc_en       = Wire( b1 )
    s.done_set_en       = Wire( b1 )

    #---------------------------------------------------------------------
    # Command decode (recv_from_ctrl_mem -> config/reset/shadow triggers)
    #---------------------------------------------------------------------

    @update
    def up_cmd_decode():
      s.recv_from_ctrl_mem.rdy @= b1(0)
      s.cmd_reset_counter      @= b1(0)
      s.cmd_update_shadow      @= b1(0)
      s.cmd_config_lower       @= b1(0)
      s.cmd_config_upper       @= b1(0)
      s.cmd_config_step        @= b1(0)
      s.target_ctrl_addr       @= s.CtrlAddrType(0)
      s.target_ctrl_data       @= s.const_zero

      if s.recv_from_ctrl_mem.val:
        s.recv_from_ctrl_mem.rdy @= b1(1)
        s.target_ctrl_addr       @= s.recv_from_ctrl_mem.msg.ctrl_addr
        s.target_ctrl_data       @= s.recv_from_ctrl_mem.msg.data

        if s.recv_from_ctrl_mem.msg.cmd == CMD_RESET_LEAF_COUNTER:
          s.cmd_reset_counter @= b1(1)
        elif s.recv_from_ctrl_mem.msg.cmd == CMD_UPDATE_COUNTER_SHADOW_VALUE:
          s.cmd_update_shadow @= b1(1)
        elif s.recv_from_ctrl_mem.msg.cmd == CMD_CONFIG_LOOP_LOWER:
          s.cmd_config_lower  @= b1(1)
        elif s.recv_from_ctrl_mem.msg.cmd == CMD_CONFIG_LOOP_UPPER:
          s.cmd_config_upper  @= b1(1)
        elif s.recv_from_ctrl_mem.msg.cmd == CMD_CONFIG_LOOP_STEP:
          s.cmd_config_step   @= b1(1)

    #---------------------------------------------------------------------
    # Forward datapath (strictly independent of *.rdy)
    #---------------------------------------------------------------------

    @update
    def up_send_out():
      s.send_out[0].val      @= b1(0)
      s.send_out[0].msg      @= s.const_zero
      s.send_to_ctrl_mem.val @= b1(0)
      s.send_to_ctrl_mem.msg @= s.zero_ctrl_payload
      s.send_complete_req    @= b1(0)

      s.is_loop_count    @= s.recv_opt.val & \
                            ( s.recv_opt.msg.operation == OPT_LOOP_COUNT )
      s.is_loop_delivery @= s.recv_opt.val & \
                            ( s.recv_opt.msg.operation == OPT_LOOP_DELIVERY )

      s.loop_terminated @= (
        s.leaf_current_value[ s.ctrl_addr_inport ].payload >=
        s.leaf_upper_bound[ s.ctrl_addr_inport ].payload
      )

      s.leaf_next_value           @= s.const_zero
      s.leaf_next_value.payload   @= (
        s.leaf_current_value[ s.ctrl_addr_inport ].payload +
        s.leaf_step[ s.ctrl_addr_inport ].payload
      )
      s.leaf_next_value.predicate @= b1(1)

      if s.is_loop_count:
        s.send_out[0].val         @= b1(1)
        s.send_out[0].msg.payload @= (
          s.leaf_current_value[ s.ctrl_addr_inport ].payload
        )

        if s.loop_terminated:
          s.send_out[0].msg.predicate @= b1(0)
          if ~s.already_done[ s.ctrl_addr_inport ]:
            s.send_complete_req              @= b1(1)
            s.send_to_ctrl_mem.val           @= b1(1)
            s.send_to_ctrl_mem.msg.cmd       @= CMD_LEAF_COUNTER_COMPLETE
            s.send_to_ctrl_mem.msg.ctrl      @= s.recv_opt.msg
            s.send_to_ctrl_mem.msg.ctrl_addr @= s.ctrl_addr_inport
        else:
          s.send_out[0].msg.predicate @= b1(1)

      elif s.is_loop_delivery:
        if s.shadow_valid[ s.ctrl_addr_inport ]:
          s.send_out[0].val @= b1(1)
          s.send_out[0].msg @= s.shadow_regs[ s.ctrl_addr_inport ]

    #---------------------------------------------------------------------
    # Backward ready & sequential write-enable triggers
    #---------------------------------------------------------------------

    @update
    def up_rdy_and_en():
      s.recv_opt.rdy @= b1(0)
      s.leaf_inc_en  @= b1(0)
      s.done_set_en  @= b1(0)

      if s.is_loop_count:
        if s.send_complete_req:
          s.recv_opt.rdy @= s.send_to_ctrl_mem.rdy & s.send_out[0].rdy
          s.done_set_en  @= s.send_to_ctrl_mem.rdy
        else:
          s.recv_opt.rdy @= s.send_out[0].rdy
          if ~s.loop_terminated:
            s.leaf_inc_en @= s.send_out[0].rdy

      elif s.is_loop_delivery:
        if s.shadow_valid[ s.ctrl_addr_inport ]:
          s.recv_opt.rdy @= s.send_out[0].rdy

    #---------------------------------------------------------------------
    # Sequential leaf counter state
    #---------------------------------------------------------------------

    @update_ff
    def up_leaf_counters():
      if s.reset | s.clear:
        for i in range( n_ctx ):
          s.leaf_lower_bound[i]   <<= s.const_zero
          s.leaf_upper_bound[i]   <<= s.const_zero
          s.leaf_step[i]          <<= s.const_zero
          s.leaf_current_value[i] <<= s.const_zero
      else:
        if s.cmd_config_lower:
          s.leaf_lower_bound[ s.target_ctrl_addr ]   <<= s.target_ctrl_data
          s.leaf_current_value[ s.target_ctrl_addr ] <<= s.target_ctrl_data

        if s.cmd_config_upper:
          s.leaf_upper_bound[ s.target_ctrl_addr ] <<= s.target_ctrl_data

        if s.cmd_config_step:
          s.leaf_step[ s.target_ctrl_addr ] <<= s.target_ctrl_data

        if s.leaf_inc_en:
          s.leaf_current_value[ s.ctrl_addr_inport ] <<= s.leaf_next_value

        # Runtime reset takes priority over same-cycle increment
        if s.cmd_reset_counter:
          s.leaf_current_value[ s.target_ctrl_addr ] <<= (
            s.leaf_lower_bound[ s.target_ctrl_addr ]
          )

    #---------------------------------------------------------------------
    # Sequential shadow registers
    #---------------------------------------------------------------------

    @update_ff
    def up_shadow_regs():
      if s.reset | s.clear:
        for i in range( n_ctx ):
          s.shadow_regs[i]  <<= s.const_zero
          s.shadow_valid[i] <<= b1(0)
      else:
        if s.cmd_update_shadow:
          s.shadow_regs[ s.target_ctrl_addr ]  <<= s.target_ctrl_data
          s.shadow_valid[ s.target_ctrl_addr ] <<= b1(1)

    #---------------------------------------------------------------------
    # Sequential completion tracking
    #---------------------------------------------------------------------

    @update_ff
    def up_already_done():
      if s.reset | s.clear:
        for i in range( n_ctx ):
          s.already_done[i] <<= b1(0)
      else:
        if s.done_set_en:
          s.already_done[ s.ctrl_addr_inport ] <<= b1(1)

        if s.cmd_reset_counter:
          s.already_done[ s.target_ctrl_addr ] <<= b1(0)

  #-----------------------------------------------------------------------
  # Line trace
  #-----------------------------------------------------------------------

  def line_trace( s ):
    addr    = s.ctrl_addr_inport
    opt_str = " #"
    if s.recv_opt.val:
      opt_str = OPT_SYMBOL_DICT[ s.recv_opt.msg.operation ]

    if s.recv_opt.val and s.recv_opt.msg.operation == OPT_LOOP_COUNT:
      return (
        f"[DCU|addr={addr}|{opt_str}|"
        f"cnt={s.leaf_current_value[addr].payload}/"
        f"{s.leaf_upper_bound[addr].payload}|"
        f"step={s.leaf_step[addr].payload}|"
        f"rdy={s.recv_opt.rdy}/{s.send_out[0].rdy}|"
        f"cmd={s.cmd_config_lower}{s.cmd_config_upper}{s.cmd_config_step}|"
        f"pred={s.send_out[0].msg.predicate}|val={s.send_out[0].val}|"
        f"done={s.already_done[addr]}]"
      )
    elif s.recv_opt.val and s.recv_opt.msg.operation == OPT_LOOP_DELIVERY:
      return (
        f"[DCU|addr={addr}|{opt_str}|"
        f"shadow={s.shadow_regs[addr].payload}|"
        f"valid={s.shadow_valid[addr]}|val={s.send_out[0].val}]"
      )
    else:
      return f"[DCU|addr={addr}|IDLE]"

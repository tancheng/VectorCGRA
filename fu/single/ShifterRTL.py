"""
==========================================================================
ShifterRTL.py
==========================================================================
Simple generic Shifter for CGRA tile.

Author : Cheng Tan
  Date : November 28, 2019
"""

from pymtl3 import *
from ..basic.Fu import Fu
from ...lib.opt_type import *

class ShifterRTL(Fu):

  def construct(s, CtrlPktType, num_inports, num_outports, vector_factor_power = 0):

    super(ShifterRTL, s).construct(CtrlPktType, num_inports, num_outports, 1, vector_factor_power)

    num_entries = 2
    FuInType = mk_bits(clog2(num_inports + 1))
    CountType = mk_bits(clog2(num_entries + 1))

    s.in0 = Wire(FuInType)
    s.in1 = Wire(FuInType)

    idx_nbits = clog2(num_inports)
    s.in0_idx = Wire(idx_nbits)
    s.in1_idx = Wire(idx_nbits)

    s.in0_idx //= s.in0[0:idx_nbits]
    s.in1_idx //= s.in1[0:idx_nbits]

    s.recv_all_val = Wire(1)
    PayloadType = s.DataType.get_field_type("payload")
    width = PayloadType.nbits

    last_bit = width - 1

    @update
    def comb_logic():

      s.recv_all_val @= 0
      # For pick input register
      s.in0 @= FuInType(0)
      s.in1 @= FuInType(0)
      for i in range(num_inports):
        s.recv_in[i].rdy @= b1(0)
      for i in range(num_outports):
        s.send_out[i].val @= 0
        s.send_out[i].msg @= s.DataType()

      s.recv_const.rdy @= 0
      s.recv_opt.rdy @= 0

      s.send_to_ctrl_mem.val @= 0
      s.send_to_ctrl_mem.msg @= s.CgraPayloadType(0, 0, 0, 0, 0, 0)
      s.recv_from_ctrl_mem.rdy @= 0

      if s.recv_opt.val:
        if s.recv_opt.msg.fu_in[0] != FuInType(0):
          s.in0 @= s.recv_opt.msg.fu_in[0] - FuInType(1)
        if s.recv_opt.msg.fu_in[1] != FuInType(0):
          s.in1 @= s.recv_opt.msg.fu_in[1] - FuInType(1)

      op = s.recv_opt.msg.operation
      use_const = op == OPT_LLS_CONST
      shift_right = op == OPT_LRS
      amount = s.recv_const.msg if use_const else s.recv_in[s.in1_idx].msg
      value = s.recv_in[s.in0_idx].msg.payload
      # Reversing bit order on both sides turns a left shift into a logical right shift.
      reversed_value = PayloadType(0)
      for i in range(width):
        reversed_value[i] = value[last_bit - i]
      operand = reversed_value if shift_right else value
      shifted = operand << amount.payload
      reversed_result = PayloadType(0)
      for i in range(width):
        reversed_result[i] = shifted[last_bit - i]
      if s.recv_opt.val & ((op == OPT_LLS) | use_const | shift_right):
        s.send_out[0].msg.payload @= reversed_result if shift_right else shifted
        s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate & amount.predicate & s.reached_vector_factor
        s.recv_all_val @= s.recv_in[s.in0_idx].val & (s.recv_const.val if use_const else s.recv_in[s.in1_idx].val)
        s.send_out[0].val @= s.recv_all_val
        s.recv_in[s.in0_idx].rdy @= s.recv_all_val & s.send_out[0].rdy
        if use_const:
          s.recv_const.rdy @= s.recv_all_val & s.send_out[0].rdy
        else:
          s.recv_in[s.in1_idx].rdy @= s.recv_all_val & s.send_out[0].rdy
        s.recv_opt.rdy @= s.recv_all_val & s.send_out[0].rdy

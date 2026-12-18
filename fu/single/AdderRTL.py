"""
==========================================================================
AdderRTL.py
==========================================================================
Adder for CGRA tile.

Author : Cheng Tan
  Date : November 27, 2019
"""

from pymtl3 import *
from ..basic.Fu import Fu
from ...lib.opt_type import *

class AdderRTL(Fu):

  def construct(s, CtrlPktType, num_inports, num_outports, vector_factor_power = 0):

    super(AdderRTL, s).construct(CtrlPktType, num_inports, num_outports, 1, vector_factor_power)

    PayloadType = s.DataType.get_field_type('payload')
    FuInType = mk_bits(clog2(num_inports + 1))
    num_entries = 2
    CountType = mk_bits(clog2(num_entries + 1))

    s.in0 = Wire(FuInType)
    s.in1 = Wire(FuInType)

    idx_nbits = clog2(num_inports)
    s.in0_idx = Wire(idx_nbits)
    s.in1_idx = Wire(idx_nbits)

    s.in0_idx //= s.in0[0:idx_nbits]
    s.in1_idx //= s.in1[0:idx_nbits]

    s.recv_all_val = Wire(1)

    @update
    def comb_logic():

      s.recv_all_val @= 0
      s.in0 @= 0
      s.in1 @= 0
      # For pick input register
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

      # Though different operations might not need to consume
      # all the operands, as long as the opcode indicating it
      # is an operand, the data would disappear from the register.
      if s.recv_opt.val:
        if s.recv_opt.msg.fu_in[0] != 0:
          s.in0 @= zext(s.recv_opt.msg.fu_in[0] - 1, FuInType)
        if s.recv_opt.msg.fu_in[1] != 0:
          s.in1 @= zext(s.recv_opt.msg.fu_in[1] - 1, FuInType)

      op = s.recv_opt.msg.operation
      use_const = (op == OPT_ADD_CONST) | (op == OPT_SUB_CONST)
      subtract = (op == OPT_SUB) | (op == OPT_SUB_CONST)
      unary = (op == OPT_INC) | (op == OPT_PAS)
      lhs = s.recv_in[s.in0_idx].msg
      rhs = s.recv_const.msg if use_const else s.recv_in[s.in1_idx].msg

      # Subtraction adds the complement with carry-in. Increment adds only the carry.
      addend = ~rhs.payload if subtract else rhs.payload
      if op == OPT_INC:
        addend = PayloadType(0)
      rhs_valid = s.recv_const.val if use_const else s.recv_in[s.in1_idx].val
      fire = b1(0)
      if s.recv_opt.val & ((op == OPT_ADD) | use_const | subtract | unary):
        if op == OPT_PAS:
          s.send_out[0].msg.payload @= lhs.payload
        else:
          s.send_out[0].msg.payload @= lhs.payload + addend + zext(subtract | (op == OPT_INC), PayloadType)

        s.send_out[0].msg.predicate @= lhs.predicate & (unary | rhs.predicate) & s.reached_vector_factor
        s.recv_all_val @= s.recv_in[s.in0_idx].val & (unary | rhs_valid)
        s.send_out[0].val @= s.recv_all_val
        fire = s.recv_all_val & s.send_out[0].rdy
        s.recv_opt.rdy @= fire
        s.recv_in[s.in0_idx].rdy @= fire
        if use_const:
          s.recv_const.rdy @= fire
        elif ~unary:
          s.recv_in[s.in1_idx].rdy @= fire

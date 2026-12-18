"""
==========================================================================
CompRTL.py
==========================================================================
Functional unit for performing comparison.

Author : Cheng Tan
  Date : December 2, 2019
"""

from pymtl3 import *
from ..basic.Fu import Fu
from ...lib.opt_type import *

class CompRTL(Fu):

  def construct(s, CtrlPktType, num_inports, num_outports, vector_factor_power = 0):

    super(CompRTL, s).construct(CtrlPktType, num_inports, num_outports, 1, vector_factor_power)
    
    num_entries = 2
    FuInType = mk_bits(clog2(num_inports + 1))
    CountType = mk_bits(clog2(num_entries + 1))

    # For signed comparison: XOR with MSB flips signed to unsigned order
    PayloadBitsType = s.DataType.get_field_type('payload')
    payload_nbits = PayloadBitsType.nbits
    sign_flip = PayloadBitsType(1 << (payload_nbits - 1))

    # data:      s.recv_in[0]
    # reference: s.recv_in[1] (or recv_const)

    s.in0 = Wire(FuInType)
    s.in1 = Wire(FuInType)

    idx_nbits = clog2(num_inports)
    s.in0_idx = Wire(idx_nbits)
    s.in1_idx = Wire(idx_nbits)

    s.in0_idx //= s.in0[0:idx_nbits]
    s.in1_idx //= s.in1[0:idx_nbits]

    s.recv_all_val = Wire(1)

    @update
    def read_reg():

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
        if s.recv_opt.msg.fu_in[0] != FuInType( 0 ):
          s.in0 @= s.recv_opt.msg.fu_in[0] - FuInType(1)
        if s.recv_opt.msg.fu_in[1] != FuInType(0):
          s.in1 @= s.recv_opt.msg.fu_in[1] - FuInType(1)

      op = s.recv_opt.msg.operation
      use_const = (op == OPT_EQ_CONST) | (op == OPT_NE_CONST) | (op == OPT_LT_CONST) | (op == OPT_GTE_CONST) | (op == OPT_GT_CONST)
      if s.recv_opt.val & (use_const | (op == OPT_EQ) | (op == OPT_NE) | (op == OPT_LT)):
        lhs = s.recv_in[s.in0_idx].msg
        rhs = s.recv_const.msg if use_const else s.recv_in[s.in1_idx].msg
        equal = lhs.payload == rhs.payload
        less = (lhs.payload ^ sign_flip) < (rhs.payload ^ sign_flip)
        if (op == OPT_LT) | (op == OPT_LT_CONST):
          result = less
        elif op == OPT_GTE_CONST:
          result = ~less
        elif op == OPT_GT_CONST:
          result = ~(less | equal)
        else:
          result = equal ^ ((op == OPT_NE) | (op == OPT_NE_CONST))

        s.send_out[0].msg.payload @= zext(result, PayloadBitsType)
        s.send_out[0].msg.predicate @= lhs.predicate & rhs.predicate & s.reached_vector_factor
        rhs_valid = s.recv_const.val if use_const else s.recv_in[s.in1_idx].val
        s.recv_all_val @= s.recv_in[s.in0_idx].val & rhs_valid
        s.send_out[0].val @= s.recv_all_val
        fire = s.recv_all_val & s.send_out[0].rdy
        s.recv_opt.rdy @= fire
        s.recv_in[s.in0_idx].rdy @= fire
        if use_const:
          s.recv_const.rdy @= fire
        else:
          s.recv_in[s.in1_idx].rdy @= fire

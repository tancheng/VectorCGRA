"""
==========================================================================
FpAddRTL.py
==========================================================================
Floating point add unit.

Rounding mode:
round_near_even   = 0b000
round_minMag      = 0b001
round_min         = 0b010
round_max         = 0b011
round_near_maxMag = 0b100
round_odd         = 0b110

Author : Yanghui Ou
  Date : Aug 8, 2023
"""

from pymtl3 import *
from ..basic.Fu import Fu
from ..pymtl3_hardfloat.HardFloat.AddFNRTL import AddFN
from ...lib.opt_type import *
from ...lib.util.data_struct_attr import *

class FpAddRTL(Fu):

  # Default (exp_nbits, sig_nbits) per payload bitwidth, where HardFloat
  # receives (expWidth = exp_nbits + 1, sigWidth = sig_nbits).
  # Note: Berkeley HardFloat AddRecFN requires sigWidth >= 5 (alignDistWidth >= 3),
  # so 8-bit uses FP8 E3M4 (expWidth=3, sigWidth=5):
  #   32-bit -> (8, 23) -> AddFN(9, 23)
  #   16-bit -> (4, 11) -> AddFN(5, 11) (IEEE-754 FP16)
  #    8-bit -> (2,  5) -> AddFN(3,  5) (FP8 E3M4)
  _FP_FORMATS = {
      32: (8, 23),
      16: (4, 11),
       8: (2,  5),
  }

  def construct(s, CtrlPktType,
                num_inports, num_outports,
                exp_nbits = None,
                sig_nbits = None):

    super(FpAddRTL, s).construct(CtrlPktType, num_inports, num_outports)

    # Local parameters
    payload_nbits = s.DataType.get_field_type(kAttrPayload).nbits
    if exp_nbits is None and sig_nbits is None:
      if payload_nbits not in FpAddRTL._FP_FORMATS:
        raise ValueError(
            f"Unsupported floating-point payload width {payload_nbits}; "
            f"expected one of {sorted(FpAddRTL._FP_FORMATS)} or explicit (exp_nbits, sig_nbits)."
        )
      exp_nbits, sig_nbits = FpAddRTL._FP_FORMATS[payload_nbits]
    elif exp_nbits is None:
      exp_nbits = payload_nbits - 1 - sig_nbits
    elif sig_nbits is None:
      sig_nbits = payload_nbits - 1 - exp_nbits

    assert exp_nbits > 0 and sig_nbits > 0
    assert payload_nbits == exp_nbits + sig_nbits + 1

    num_entries = 2
    FuInType    = mk_bits(clog2(num_inports + 1))
    CountType   = mk_bits(clog2(num_entries + 1))

    # TODO: parameterize rounding mode
    s.rounding_mode = 0b000
    s.FLOATING_ONE = concat(
        b1(0), mk_bits(exp_nbits)(2**(exp_nbits-1)-1),
        mk_bits(sig_nbits)() )

    # Components
    s.fadd = AddFN(exp_nbits + 1, sig_nbits)
    s.fadd.roundingMode //= s.rounding_mode
    s.fadd.subOp //= lambda: s.recv_opt.msg.operation == OPT_FSUB

    # Wires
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
      # For pick input register
      s.in0 @= 0
      s.in1 @= 0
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

      s.fadd.a @= 0
      s.fadd.b @= 0
  
      if s.recv_opt.val:
        if s.recv_opt.msg.fu_in[0] != 0:
          s.in0 @= zext(s.recv_opt.msg.fu_in[0] - 1, FuInType)
        if s.recv_opt.msg.fu_in[1] != 0:
          s.in1 @= zext(s.recv_opt.msg.fu_in[1] - 1, FuInType)

      if s.recv_opt.val:
        if s.recv_opt.msg.operation == OPT_FADD:
          s.fadd.a @= s.recv_in[s.in0_idx].msg.payload
          s.fadd.b @= s.recv_in[s.in1_idx].msg.payload
          s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate & \
                                         s.recv_in[s.in1_idx].msg.predicate
          s.recv_all_val @= s.recv_in[s.in0_idx].val & s.recv_in[s.in1_idx].val
          s.send_out[0].val @= s.recv_all_val
          s.recv_in[s.in0_idx].rdy @= s.recv_all_val & s.send_out[0].rdy
          s.recv_in[s.in1_idx].rdy @= s.recv_all_val & s.send_out[0].rdy
          s.recv_opt.rdy @= s.recv_all_val & s.send_out[0].rdy

        elif s.recv_opt.msg.operation == OPT_FADD_CONST:
          s.fadd.a @= s.recv_in[s.in0_idx].msg.payload
          s.fadd.b @= s.recv_const.msg.payload
          s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate
          s.recv_all_val @= s.recv_in[s.in0_idx].val & s.recv_const.val
          s.send_out[0].val @= s.recv_all_val
          s.recv_in[s.in0_idx].rdy @= s.recv_all_val & s.send_out[0].rdy
          s.recv_const.rdy @= s.recv_all_val & s.send_out[0].rdy
          s.recv_opt.rdy @= s.recv_all_val & s.send_out[0].rdy

        elif s.recv_opt.msg.operation == OPT_FINC:
          s.fadd.a @= s.recv_in[s.in0_idx].msg.payload
          s.fadd.b @= s.FLOATING_ONE
          s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate
          s.recv_all_val @= s.recv_in[s.in0_idx].val
          s.send_out[0].val @= s.recv_all_val & s.send_out[0].rdy
          s.recv_in[s.in0_idx].rdy @= s.recv_all_val & s.send_out[0].rdy
          s.recv_opt.rdy @= s.recv_all_val & s.send_out[0].rdy

        elif s.recv_opt.msg.operation == OPT_FSUB:
          s.fadd.a @= s.recv_in[s.in0_idx].msg.payload
          s.fadd.b @= s.recv_in[s.in1_idx].msg.payload
          s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate & \
                                         s.recv_in[s.in1_idx].msg.predicate
          s.recv_all_val @= s.recv_in[s.in0_idx].val & s.recv_in[s.in1_idx].val
          s.send_out[0].val @= s.recv_all_val
          s.recv_in[s.in0_idx].rdy @= s.recv_all_val & s.send_out[0].rdy
          s.recv_in[s.in1_idx].rdy @= s.recv_all_val & s.send_out[0].rdy
          s.recv_opt.rdy @= s.recv_all_val & s.send_out[0].rdy
        else:
          for j in range( num_outports ):
            s.send_out[j].val @= b1(0)
          s.recv_opt.rdy @= 0
          s.recv_in[s.in0_idx].rdy @= 0
          s.recv_in[s.in1_idx].rdy @= 0

        s.send_out[0].msg.payload @= s.fadd.out

"""
==========================================================================
InclusiveDivRTL.py
==========================================================================
Inclusive integer divisor for CGRA tile.

Author : Jiajun Qin
  Date : May 2, 2025
"""

from pymtl3 import *
from ..basic.Fu import Fu
from ...lib.opt_type import *
from .PipelineDiv import PipelineDiv
from ...lib.util.data_struct_attr import kAttrPayload

class InclusiveDivRTL(Fu):

  def connect_vector_control(s):
    s.shared_step = InPort(b1)
    s.vector_step //= lambda: (s.recv_opt.val & s.recv_opt.rdy) | s.shared_step
    s.vector_reset //= s.reset

  def construct(s, CtrlPktType, num_inports, num_outports, latency = 2, vector_factor_power = 0):

    super(InclusiveDivRTL, s).construct(CtrlPktType, num_inports, num_outports, latency, vector_factor_power)

    FuInType = mk_bits(clog2(num_inports + 1))
    s.in0 = Wire(FuInType)
    s.in1 = Wire(FuInType)

    # Divider width follows the datapath width (e.g., 8/16/32-bit).
    data_nbits = s.DataType.get_field_type(kAttrPayload).nbits
    s.div = PipelineDiv(WIDTH = data_nbits, CYCLE = latency)
    s.div.advance //= s.vector_step

    s.result = Wire(mk_bits(data_nbits))
    if latency == 1:
      # A single stage has no pipeline register. Save the accepted START result for END.
      @update_ff
      def save_result():
        if s.reset:
          s.result <<= 0
        elif s.recv_opt.val & s.recv_opt.rdy:
          if s.recv_opt.msg.operation == OPT_DIV_INCLUSIVE_START:
            s.result <<= s.div.quotient
          elif s.recv_opt.msg.operation == OPT_REM_INCLUSIVE_START:
            s.result <<= s.div.remainder
    else:
      s.result //= lambda: s.div.quotient if s.recv_opt.msg.operation == OPT_DIV_INCLUSIVE_END else s.div.remainder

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

      if s.recv_opt.val:
        if s.recv_opt.msg.fu_in[0] != 0:
          s.in0 @= zext(s.recv_opt.msg.fu_in[0] - 1, FuInType)
        if s.recv_opt.msg.fu_in[1] != 0:
          s.in1 @= zext(s.recv_opt.msg.fu_in[1] - 1, FuInType)

      s.div.dividend @= 0
      s.div.divisor @= 0
      op = s.recv_opt.msg.operation
      start = (op == OPT_DIV_INCLUSIVE_START) | (op == OPT_REM_INCLUSIVE_START)
      end = (op == OPT_DIV_INCLUSIVE_END) | (op == OPT_REM_INCLUSIVE_END)
      if s.recv_opt.val & (start | end):
        if start:
          s.div.dividend @= s.recv_in[s.in0_idx].msg.payload
          s.div.divisor @= s.recv_in[s.in1_idx].msg.payload
        else:
          s.send_out[0].msg.payload @= s.result
        s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate & \
                                       s.recv_in[s.in1_idx].msg.predicate & \
                                       s.reached_vector_factor
        s.recv_all_val @= s.recv_in[s.in0_idx].val & s.recv_in[s.in1_idx].val
        s.send_out[0].val @= s.recv_all_val

        # Reuse the divisor across the batch.
        s.recv_opt.rdy @= s.recv_all_val & s.send_out[0].rdy
        s.recv_in[s.in0_idx].rdy @= s.recv_opt.rdy

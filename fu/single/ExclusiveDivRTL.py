"""
==========================================================================
ExclusiveDivRTL.py
==========================================================================
Exclusive integer divisor for CGRA tile.

Author : Jiajun Qin
  Date : May 2, 2025
"""

from os import path
from pymtl3 import *
from .PipelineDiv import PipelineDiv
from ..basic.Fu import Fu
from ...lib.opt_type import *
from pymtl3.passes.backends.verilog import *
from ...lib.util.data_struct_attr import kAttrPayload

class ExclusiveDivRTL(Fu):

  def connect_vector_control(s):
    s.shared_step = InPort(b1)
    s.vector_step //= lambda: (s.recv_opt.val & s.recv_opt.rdy) | s.shared_step
    s.vector_reset //= lambda: s.reset | s.clear

  def construct(s, CtrlPktType, num_inports, num_outports, latency = 4, vector_factor_power = 0, pipelined = False):

    super(ExclusiveDivRTL, s).construct(CtrlPktType, num_inports, num_outports, latency, vector_factor_power)

    FuInType = mk_bits(clog2(num_inports + 1))

    s.in0 = Wire(FuInType)
    s.in1 = Wire(FuInType)

    # Divider width follows the datapath width (e.g., 8/16/32-bit).
    data_nbits = s.DataType.get_field_type(kAttrPayload).nbits
    Divider = PipelineDiv if pipelined else IterativeDiv
    s.div = Divider(WIDTH = data_nbits, CYCLE = latency)

    idx_nbits = clog2(num_inports)
    s.in0_idx = Wire(idx_nbits)
    s.in1_idx = Wire(idx_nbits)
    last_cycle = latency - 1
    LatencyType = mk_bits(max(1, clog2(latency)))
    s.cur_cycle = Wire(LatencyType)

    s.in0_idx //= s.in0[0:idx_nbits]
    s.in1_idx //= s.in1[0:idx_nbits]

    s.recv_all_val = Wire(1)
    if not pipelined:
      s.div.first //= lambda: s.cur_cycle == 0
    s.div.advance //= lambda: s.recv_all_val & (s.cur_cycle != last_cycle)

    @update_ff
    def count_cycles():
      if s.reset | s.clear:
        s.cur_cycle <<= 0
      elif s.recv_all_val:
        if s.cur_cycle != last_cycle:
          s.cur_cycle <<= s.cur_cycle + 1
        elif s.send_out[0].rdy:
          s.cur_cycle <<= 0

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

      # Other operations share the PE inputs. Keep the divider idle for them.
      s.div.dividend @= 0
      s.div.divisor @= 0
      op = s.recv_opt.msg.operation
      if s.recv_opt.val & ((op == OPT_DIV) | (op == OPT_REM) | (op == OPT_DIV_CONST)):
        s.div.dividend @= s.recv_in[s.in0_idx].msg.payload
        s.div.divisor @= s.recv_in[s.in1_idx].msg.payload
        divisor_valid = s.recv_in[s.in1_idx].val
        divisor_pred = s.recv_in[s.in1_idx].msg.predicate
        if op == OPT_DIV_CONST:
          s.div.divisor @= s.recv_const.msg.payload
          divisor_valid = s.recv_const.val
          divisor_pred = s.recv_const.msg.predicate

        s.recv_all_val @= s.recv_in[s.in0_idx].val & divisor_valid
        s.send_out[0].msg.payload @= s.div.remainder if op == OPT_REM else s.div.quotient
        s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate & divisor_pred & s.reached_vector_factor
        s.send_out[0].val @= s.recv_all_val & (s.cur_cycle == last_cycle) & ~s.clear & ~s.reset
        s.recv_opt.rdy @= s.send_out[0].val & s.send_out[0].rdy
        s.recv_in[s.in0_idx].rdy @= s.recv_opt.rdy
        if op == OPT_DIV_CONST:
          s.recv_const.rdy @= s.recv_opt.rdy
        else:
          s.recv_in[s.in1_idx].rdy @= s.recv_opt.rdy


class IterativeDiv(VerilogPlaceholder, Component):

  def construct(s, WIDTH = 32, CYCLE = 4):
    s.first = InPort(b1)
    s.advance = InPort(b1)
    s.dividend = InPort(WIDTH)
    s.divisor = InPort(WIDTH)
    s.quotient = OutPort(WIDTH)
    s.remainder = OutPort(WIDTH)

    s.set_metadata(VerilogPlaceholderPass.params, {'WIDTH': WIDTH, 'CYCLE': CYCLE})
    s.set_metadata(VerilogPlaceholderPass.src_file, path.join(path.dirname(__file__), 'iterative_division.v'))
    s.set_metadata(VerilogPlaceholderPass.top_module, 'iterative_division')
    s.set_metadata(VerilogPlaceholderPass.has_clk, True)
    s.set_metadata(VerilogPlaceholderPass.has_reset, True)
    s.set_metadata(VerilogVerilatorImportPass.vl_Wno_list, ['WIDTH'])

"""
==========================================================================
ExclusiveDivRTL.py
==========================================================================
Exclusive integer divisor for CGRA tile.

Author : Jiajun Qin
  Date : May 2, 2025
"""

from pymtl3 import *
from ..basic.Fu import Fu
from ...lib.opt_type import *
from pymtl3.passes.backends.verilog import *

class ExclusiveDivRTL(Fu):

  def construct(s, CtrlPktType, num_inports, num_outports, latency = 4, vector_factor_power = 0, pipelined = False):

    super(ExclusiveDivRTL, s).construct(CtrlPktType, num_inports, num_outports, latency, vector_factor_power)

    FuInType = mk_bits(clog2(num_inports + 1))

    s.in0 = Wire(FuInType)
    s.in1 = Wire(FuInType)

    # TODO: how to parameterize the bit widths
    s.div = Div(WIDTH = 32, CYCLE = latency, pipelined = pipelined)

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
      s.send_to_ctrl_mem.msg @= s.CgraPayloadType(0, 0, 0, 0, 0)
      s.recv_from_ctrl_mem.rdy @= 0

      if s.recv_opt.val:
        if s.recv_opt.msg.fu_in[0] != 0:
          s.in0 @= zext(s.recv_opt.msg.fu_in[0] - 1, FuInType)
        if s.recv_opt.msg.fu_in[1] != 0:
          s.in1 @= zext(s.recv_opt.msg.fu_in[1] - 1, FuInType)

      s.div.dividend @= 0
      s.div.divisor @= 0

      if s.recv_opt.val:
        if (s.recv_opt.msg.operation == OPT_DIV) | (s.recv_opt.msg.operation == OPT_REM):
          s.div.dividend @= s.recv_in[s.in0_idx].msg.payload
          s.div.divisor @= s.recv_in[s.in1_idx].msg.payload
          if s.recv_opt.msg.operation == OPT_DIV:
            s.send_out[0].msg.payload @= s.div.quotient
          else:
            s.send_out[0].msg.payload @= s.div.remainder
          s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate & \
                                         s.recv_in[s.in1_idx].msg.predicate & \
                                         s.reached_vector_factor
          s.recv_all_val @= s.recv_in[s.in0_idx].val & s.recv_in[s.in1_idx].val
          s.send_out[0].val @= s.recv_all_val & (s.cur_cycle == last_cycle) & ~s.clear & ~s.reset
          s.recv_in[s.in0_idx].rdy @= s.send_out[0].val & s.send_out[0].rdy
          s.recv_in[s.in1_idx].rdy @= s.send_out[0].val & s.send_out[0].rdy
          s.recv_opt.rdy @= s.send_out[0].val & s.send_out[0].rdy
        elif s.recv_opt.msg.operation == OPT_DIV_CONST:
          s.div.dividend @= s.recv_in[s.in0_idx].msg.payload
          s.div.divisor @= s.recv_const.msg.payload
          s.send_out[0].msg.payload @= s.div.quotient
          s.send_out[0].msg.predicate @= s.recv_in[s.in0_idx].msg.predicate & \
                                         s.reached_vector_factor
          s.recv_all_val @= s.recv_in[s.in0_idx].val & s.recv_const.val
          s.send_out[0].val @= s.recv_all_val & (s.cur_cycle == last_cycle) & ~s.clear & ~s.reset
          s.recv_in[s.in0_idx].rdy @= s.send_out[0].val & s.send_out[0].rdy
          s.recv_const.rdy @= s.send_out[0].val & s.send_out[0].rdy
          s.recv_opt.rdy @= s.send_out[0].val & s.send_out[0].rdy
        else:
          for j in range(num_outports):
            s.send_out[j].val @= b1(0)
          s.recv_opt.rdy @= 0
          s.recv_in[s.in0_idx].rdy @= 0
          s.recv_in[s.in1_idx].rdy @= 0

class Div( VerilogPlaceholder, Component ):

  # Constructor
  def construct( s, WIDTH = 32, CYCLE = 8, pipelined = True ):

    # Interface
    s.dividend              = InPort ( WIDTH )
    s.divisor              = InPort ( WIDTH )

    s.quotient            = OutPort ( WIDTH )
    s.remainder            = OutPort ( WIDTH )

    # Configurations
    from os import path
    if pipelined:
      module = 'pipeline_division'
      filename = 'division.v'
    else:
      s.first = InPort(b1)
      s.advance = InPort(b1)
      module = 'iterative_division'
      filename = 'iterative_division.v'
    s.set_metadata( VerilogPlaceholderPass.params, {'WIDTH': WIDTH, 'CYCLE': CYCLE} )
    s.set_metadata( VerilogPlaceholderPass.src_file, path.join(path.dirname(__file__), filename) )
    s.set_metadata( VerilogPlaceholderPass.top_module, module )
    s.set_metadata( VerilogPlaceholderPass.has_clk, True )
    s.set_metadata( VerilogPlaceholderPass.has_reset, True )

    s.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, ['WIDTH'] )

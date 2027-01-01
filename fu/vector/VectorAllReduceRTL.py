"""
==========================================================================
VectorAllReduceRTL.py
==========================================================================
AllReduce functional unit.

Author : Cheng Tan
  Date : April 23, 2022
"""

from pymtl3 import *
from ..basic.SumUnit import SumUnit
from ..basic.ReduceMulUnit import ReduceMulUnit
from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ...lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ...lib.cmd_type import *
from ...lib.messages import *
from ...lib.opt_type import *

class VectorAllReduceRTL(Component):

  def construct(s, CtrlPktType,
                num_inports, num_outports,
                vector_factor_power = 0,
                num_lanes = 4,
                data_bitwidth = 64):

    # Constants.
    # currently only support 4 due to the shift logic.
    assert(num_lanes % 4 == 0)
    num_entries = 4
    s.DataType = CtrlPktType.get_field_type(kAttrPayload).get_field_type(kAttrData)
    s.DataAddrType = CtrlPktType.get_field_type(kAttrPayload).get_field_type(kAttrDataAddr)
    s.CtrlType = CtrlPktType.get_field_type(kAttrPayload).get_field_type(kAttrCtrl)
    s.CtrlAddrType = CtrlPktType.get_field_type(kAttrPayload).get_field_type(kAttrCtrlAddr)
    s.CgraPayloadType = CtrlPktType.get_field_type(kAttrPayload)

    data_bitwidth = s.DataType.get_field_type(kAttrPayload).nbits
    assert(data_bitwidth % num_lanes == 0)

    CountType = mk_bits(clog2(num_entries + 1))
    FuInType = mk_bits(clog2(num_inports + 1))
    idx_nbits = clog2(num_inports)
    s.ctrl_addr_inport = InPort(s.CtrlAddrType)
    sub_bw = data_bitwidth // num_lanes
    s.const_zero = s.DataType(0, 0, 0, 0)

    # Interfaces.
    s.recv_in = [RecvIfcRTL(s.DataType) for _ in range(num_inports)]
    s.recv_const = RecvIfcRTL(s.DataType)
    s.recv_opt = RecvIfcRTL(s.CtrlType)
    s.send_out = [SendIfcRTL(s.DataType) for _ in range(num_outports)]
    s.send_to_ctrl_mem = SendIfcRTL(s.CgraPayloadType)
    s.recv_from_ctrl_mem = RecvIfcRTL(s.CgraPayloadType)
    TempDataType = mk_bits(data_bitwidth)
    s.temp_result = [Wire(TempDataType) for _ in range(num_lanes)]

    # Redundant interface, only used by PhiRTL.
    s.clear = InPort(b1)

    # Redundant interfaces for MemUnit.
    s.to_mem_raddr = SendIfcRTL(s.DataAddrType)
    s.from_mem_rdata = RecvIfcRTL(s.DataType)
    s.to_mem_waddr = SendIfcRTL(s.DataAddrType)
    s.to_mem_wdata = SendIfcRTL(s.DataType)

    # Components.
    s.already_sent_to_controller = Wire(1)
    s.waits_for_total = Wire(1)
    s.total = Wire(s.DataType)
    s.total_val = Wire(1)
    s.held_total = Wire(s.DataType)
    s.held_total_val = Wire(1)
    s.in0 = Wire(FuInType)
    s.in1 = Wire(FuInType)
    s.in0_idx = Wire(idx_nbits)
    s.in1_idx = Wire(idx_nbits)
    s.in0_msg = Wire(s.DataType)
    s.in1_msg = Wire(s.DataType)

    # Connections.
    s.in0_idx //= s.in0[0:idx_nbits]
    s.in1_idx //= s.in1[0:idx_nbits]
  
    # Reduction units.
    s.reduce_add = SumUnit(TempDataType, num_lanes)
    for i in range(num_lanes):
      s.reduce_add.in_[i] //= lambda: (s.temp_result[i]
          if (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD) | \
             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE) | \
             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) else 0)

    s.reduce_mul = ReduceMulUnit(TempDataType, num_lanes)
    for i in range(num_lanes):
      s.reduce_mul.in_[i] //= lambda: (s.temp_result[i]
          if (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL) | \
             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE) | \
             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL) | \
             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL) else 0)


    for i in range( num_lanes ):
      # Calculate the constant bounds for each specific connection
      low  = i * sub_bw
      high = (i + 1) * sub_bw
      # s.connect() works with slice objects directly during elaboration.
      s.temp_result[i][0:sub_bw] //= s.in0_msg.payload[low:high]
      # Extends the sign bit by hand, because PyMTL3 translates sext() of a
      # list element to wrong Verilog.
      for bit in range(sub_bw, data_bitwidth):
        s.temp_result[i][bit] //= s.in0_msg.payload[high - 1]

    s.recv_const.rdy //= b1(0)
    for j in range(1, num_outports):
      s.send_out[j].val //= b1(0)
      s.send_out[j].msg //= s.DataType()

    @update
    def update_operand_idx():
      # For pick input register
      s.in0 @= 0
      s.in1 @= 0
      if s.recv_opt.val:
        if s.recv_opt.msg.fu_in[0] != FuInType(0):
          s.in0 @= s.recv_opt.msg.fu_in[0] - FuInType(1)
        if s.recv_opt.msg.fu_in[1] != FuInType(0):
          s.in1 @= s.recv_opt.msg.fu_in[1] - FuInType(1)

    @update
    def update_operand():
      s.in0_msg @= s.recv_in[s.in0_idx].msg
      s.in1_msg @= s.recv_in[s.in1_idx].msg

    @update
    def update_total():
      s.waits_for_total @= s.recv_opt.val & s.already_sent_to_controller & \
                           ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
                            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
                            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL) | \
                            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL))
      s.total @= s.recv_from_ctrl_mem.msg.data
      s.total_val @= s.recv_from_ctrl_mem.val & \
                     ((s.recv_from_ctrl_mem.msg.cmd == CMD_GLOBAL_REDUCE_ADD_RESPONSE) | \
                      (s.recv_from_ctrl_mem.msg.cmd == CMD_GLOBAL_REDUCE_MUL_RESPONSE))
      if s.held_total_val:
        s.total @= s.held_total
        s.total_val @= 1

    @update_ff
    def update_held_total():
      # The ctrl memory offers the total for one cycle, because a total that
      # waits there would block the packets behind it, such as CMD_TERMINATE.
      # A terminate withdraws the op, and the held total is dropped with it.
      if s.reset | ~s.waits_for_total | (s.send_out[0].val & s.send_out[0].rdy):
        s.held_total_val <<= 0
      elif s.total_val:
        s.held_total <<= s.total
        s.held_total_val <<= 1

    @update
    def update_result():
      # Connection: splits data into vectorized wires.
      s.send_out[0].msg.payload @= 0

      if s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.reduce_add.out
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.reduce_add.out + s.in1_msg.payload
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.reduce_mul.out
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.reduce_mul.out * s.in1_msg.payload
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.total.payload[0:data_bitwidth]
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.total.payload[0:data_bitwidth]
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.total.payload[0:data_bitwidth] + s.in1_msg.payload
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.total.payload[0:data_bitwidth] * s.in1_msg.payload

    @update
    def update_signal():
      for i in range(num_inports):
        s.recv_in[i].rdy @= b1(0)

      s.send_to_ctrl_mem.val @= 0
      s.send_to_ctrl_mem.msg @= s.CgraPayloadType(0, 0, 0, 0, 0, 0)

      s.recv_from_ctrl_mem.rdy @= 0

      if (((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD) | \
           (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL) | \
           (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE) | \
           (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE)) & \
          s.send_out[0].rdy) | \
         (((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
           (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL) | \
           (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
           (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)) & \
          s.send_to_ctrl_mem.rdy):
        s.recv_in[s.in0_idx].rdy @= b1(1)
      s.recv_opt.rdy @= s.send_out[0].rdy
      # The global base is only applied once the response arrives, so it is
      # consumed together with the output rather than when the partial is sent.
      if ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE) | \
          (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE) | \
          (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
          (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)) & \
         s.send_out[0].rdy:
        s.recv_in[s.in1_idx].rdy @= b1(1)
      s.send_out[0].val @= (s.recv_in[s.in0_idx].val & \
                            s.recv_opt.val & \
                            ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD) | \
                             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL))) | \
                           (s.recv_in[s.in0_idx].val & \
                            s.recv_in[s.in1_idx].val & \
                            s.recv_opt.val & \
                            ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE) | \
                             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE))) | \
                           (s.recv_opt.val & \
                            s.total_val & \
                            ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
                             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL))) | \
                           (s.recv_opt.val & \
                            s.total_val & \
                            s.recv_in[s.in1_idx].val & \
                            ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
                             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)))

      if s.recv_opt.val & \
         ~s.already_sent_to_controller & \
         ((s.recv_in[s.in0_idx].val & \
           ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL))) | \
          (s.recv_in[s.in0_idx].val & \
           s.recv_in[s.in1_idx].val & \
           ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)))):
        s.send_to_ctrl_mem.val @= 1
        if (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
           (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL):
          s.send_to_ctrl_mem.msg @= \
              s.CgraPayloadType(CMD_GLOBAL_REDUCE_ADD,
                                s.DataType(s.reduce_add.out,
                                         s.in0_msg.predicate, 0, 0),
                                0,
                                s.recv_opt.msg,
                                0,
                                s.recv_opt.msg.reduce_id)
        if (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL) | \
           (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL):
          s.send_to_ctrl_mem.msg @= \
              s.CgraPayloadType(CMD_GLOBAL_REDUCE_MUL,
                                s.DataType(s.reduce_mul.out,
                                         s.in0_msg.predicate, 0, 0),
                                0,
                                s.recv_opt.msg,
                                0,
                                s.recv_opt.msg.reduce_id)

      if s.recv_opt.val & s.already_sent_to_controller:
        s.recv_from_ctrl_mem.rdy @= 1

    @update
    def update_predicate():
      s.send_out[0].msg.predicate @= 0
      if ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD) | \
          (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL)):
        s.send_out[0].msg.predicate @= s.in0_msg.predicate
      elif ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE)):
        s.send_out[0].msg.predicate @= s.in0_msg.predicate & \
                                       s.in1_msg.predicate
      elif ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL)):
        s.send_out[0].msg.predicate @= s.total.predicate
      elif ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)):
        s.send_out[0].msg.predicate @= s.total.predicate & \
                                       s.in1_msg.predicate

    @update_ff
    def update_already_sent_to_controller():
      # CMD_TERMINATE withdraws the op while it still waits for its total. The
      # next kernel on this tile has to send its own partial.
      if s.reset | ~s.recv_opt.val:
        s.already_sent_to_controller <<= 0
      else:
        if s.recv_opt.val & \
           ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)) & \
            ~s.already_sent_to_controller & \
            s.send_to_ctrl_mem.val & \
            s.send_to_ctrl_mem.rdy:
          s.already_sent_to_controller <<= 1
        # Recovers already_sent_to_controller once the ctrl proceeds to the next one.
        elif s.recv_opt.val & \
             ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
              (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
              (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL) | \
              (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)) & \
             s.already_sent_to_controller & \
             s.recv_opt.rdy:
          s.already_sent_to_controller <<= 0

    @update
    def update_mem():
      s.to_mem_waddr.val @= b1(0)
      s.to_mem_wdata.val @= b1(0)
      s.to_mem_wdata.msg @= s.const_zero
      s.to_mem_waddr.msg @= s.DataAddrType(0)
      s.to_mem_raddr.msg @= s.DataAddrType(0)
      s.to_mem_raddr.val @= b1(0)
      s.from_mem_rdata.rdy @= b1(0)

  def line_trace(s):
    return str(s.in0_msg) + OPT_SYMBOL_DICT[s.recv_opt.msg.operation] + " -> " + str(s.send_out[0].msg)


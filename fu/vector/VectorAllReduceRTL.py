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
                data_bitwidth = 64,
                is_async = False):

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
      s.temp_result[i][sub_bw:data_bitwidth] //= 0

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

    # With is_async, ADD_GLOBAL and MUL_GLOBAL hand their partial to the
    # controller once and output that same partial without waiting for a
    # response; the total goes to the CPU. The partial and the output are
    # accepted in the same cycle, so no state is needed to avoid sending twice.
    # The output must have one destination: with several, the crossbar can hand
    # the value to an early destination before the controller takes the partial.
    # The BASE_GLOBAL variants are not covered and keep waiting for a response.
    s.async_enabled = Wire(1)
    s.async_enabled //= int(is_async)
    s.async_op = Wire(1)

    @update
    def update_async_op():
      s.async_op @= s.async_enabled & \
                    ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
                     (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL))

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
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.recv_from_ctrl_mem.msg.data.payload[0:data_bitwidth]
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.recv_from_ctrl_mem.msg.data.payload[0:data_bitwidth]
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.recv_from_ctrl_mem.msg.data.payload[0:data_bitwidth] + s.in1_msg.payload
      elif s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL:
        s.send_out[0].msg.payload[0:data_bitwidth] @= s.recv_from_ctrl_mem.msg.data.payload[0:data_bitwidth] * s.in1_msg.payload

      if s.async_op:
        s.send_out[0].msg.payload @= 0
        if s.in0_msg.predicate:
          if s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL:
            s.send_out[0].msg.payload[0:data_bitwidth] @= s.reduce_add.out
          else:
            s.send_out[0].msg.payload[0:data_bitwidth] @= s.reduce_mul.out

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
                            s.recv_from_ctrl_mem.val & \
                            ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
                             (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL))) | \
                           (s.recv_opt.val & \
                            s.recv_from_ctrl_mem.val & \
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

      if s.async_op:
        s.recv_from_ctrl_mem.rdy @= 0
        s.send_to_ctrl_mem.val @= 0
        s.send_out[0].val @= 0
        s.recv_opt.rdy @= 0
        s.recv_in[s.in0_idx].rdy @= 0
        if s.recv_opt.val & s.recv_in[s.in0_idx].val:
          if s.in0_msg.predicate:
            s.send_out[0].val @= s.send_to_ctrl_mem.rdy
            s.send_to_ctrl_mem.val @= s.send_out[0].rdy
            if s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL:
              s.send_to_ctrl_mem.msg.cmd @= CMD_GLOBAL_REDUCE_ADD_TO_CPU
            else:
              s.send_to_ctrl_mem.msg.cmd @= CMD_GLOBAL_REDUCE_MUL_TO_CPU
            s.recv_opt.rdy @= s.send_out[0].rdy & s.send_to_ctrl_mem.rdy
            s.recv_in[s.in0_idx].rdy @= s.send_out[0].rdy & s.send_to_ctrl_mem.rdy
          else:
            # Predicate 0 sends nothing and releases the operand.
            s.send_out[0].val @= 1
            s.recv_opt.rdy @= s.send_out[0].rdy
            s.recv_in[s.in0_idx].rdy @= s.send_out[0].rdy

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
        s.send_out[0].msg.predicate @= s.recv_from_ctrl_mem.msg.data.predicate
      elif ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)):
        s.send_out[0].msg.predicate @= s.recv_from_ctrl_mem.msg.data.predicate & \
                                       s.in1_msg.predicate

      if s.async_op:
        s.send_out[0].msg.predicate @= s.in0_msg.predicate

    @update_ff
    def update_already_sent_to_controller():
      if s.reset:
        s.already_sent_to_controller <<= 0
      else:
        if s.recv_opt.val & \
           ((s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_ADD_BASE_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_GLOBAL) | \
            (s.recv_opt.msg.operation == OPT_VEC_REDUCE_MUL_BASE_GLOBAL)) & \
            ~s.already_sent_to_controller & \
            ~s.async_op & \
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


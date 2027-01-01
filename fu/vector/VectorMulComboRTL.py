"""
==========================================================================
VectorMulCombRTL.py
==========================================================================
Multiple parallelly combined multipliers to enable vectorization.
The result is same for both multi-FU and combo.
The vectorized Mul works at different vectorization granularities.

Author : Cheng Tan
  Date : April 17, 2022
"""

from pymtl3 import *
from .VectorMulRTL import VectorMulRTL
from ..basic.SumUnit import SumUnit
from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ...lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ...lib.messages import *
from ...lib.opt_type import *

class VectorMulComboRTL(Component):

  def construct(s, CtrlPktType,
                num_inports, num_outports,
                vector_factor_power = 0,
                num_lanes = 4):

    # Constants
    # currently only support 4 due to the shift logic
    assert(num_lanes % 4 == 0)
    num_entries   = 2
    s.DataType = CtrlPktType.get_field_type(kAttrPayload).get_field_type(kAttrData)
    s.DataAddrType = CtrlPktType.get_field_type(kAttrPayload).get_field_type(kAttrDataAddr)
    s.CtrlType = CtrlPktType.get_field_type(kAttrPayload).get_field_type(kAttrCtrl)
    s.CtrlAddrType = CtrlPktType.get_field_type(kAttrPayload).get_field_type(kAttrCtrlAddr)
    s.CgraPayloadType = CtrlPktType.get_field_type(kAttrPayload)
    s.const_zero = s.DataType(0, 0)
    s.ctrl_addr_inport = InPort(s.CtrlAddrType)
    CountType = mk_bits(clog2(num_entries + 1))
    data_bitwidth = s.DataType.get_field_type(kAttrPayload).nbits
    assert(data_bitwidth % num_lanes == 0)

    # By default 16-bit indicates both input and output. For a Mul,
    # if output is no longer than 16-bit, it means the
    # input is no longer than 8-bit. Here, the sub_bw is by default
    # 4, which will be times by 2 to make it 8-bit to compensate
    # the longer output in the subFU.
    sub_bw = data_bitwidth // num_lanes
    sub_bw_2 = 2 * data_bitwidth // num_lanes
    sub_bw_3 = 3 * data_bitwidth // num_lanes
    sub_bw_4 = 4 * data_bitwidth // num_lanes
    FuInType = mk_bits(clog2(num_inports + 1))
    idx_nbits = clog2(num_inports)

    # Interface
    s.recv_in = [RecvIfcRTL(s.DataType) for _ in range(num_inports)]
    s.recv_const = RecvIfcRTL(s.DataType)
    s.recv_opt = RecvIfcRTL(s.CtrlType)
    s.send_out = [SendIfcRTL(s.DataType) for _ in range(num_outports)]
    s.send_to_ctrl_mem = SendIfcRTL(s.CgraPayloadType)
    s.recv_from_ctrl_mem = RecvIfcRTL(s.CgraPayloadType)
    TempDataType = mk_bits(data_bitwidth)
    FuDataType = mk_bits(sub_bw)
    s.temp_result = [Wire(TempDataType) for _ in range(num_lanes)]
    s.sign_correction = [Wire(TempDataType) for _ in range(2)]

    # Components
    s.Fu = [VectorMulRTL(sub_bw, CtrlPktType, 4, 2)
            for _ in range(num_lanes)]
    s.in0 = Wire(FuInType)
    s.in1 = Wire(FuInType)
    s.in0_idx = Wire(idx_nbits)
    s.in1_idx = Wire(idx_nbits)
    s.in0_msg = Wire(s.DataType)
    s.in1_msg = Wire(s.DataType)

    # Connections.
    s.in0_idx //= s.in0[0:idx_nbits]
    s.in1_idx //= s.in1[0:idx_nbits]
    for j in range(1, num_outports):
      s.send_out[j].msg //= s.DataType()

    # Redundant interface, only used by PhiRTL.
    s.clear = InPort(b1)

    # Redundant interfaces for MemUnit
    s.to_mem_raddr = SendIfcRTL(s.DataAddrType)
    s.from_mem_rdata = RecvIfcRTL(s.DataType)
    s.to_mem_waddr = SendIfcRTL(s.DataAddrType)
    s.to_mem_wdata = SendIfcRTL(s.DataType)

    @update
    def update_input_output():

      # Initialization to avoid latches
      for j in range(num_outports):
        s.send_out[j].val @= b1(0)

      s.send_out[0].val @= s.Fu[0].send_out[0].val & \
                           s.recv_opt.val
      s.send_out[0].msg.payload @= 0

      s.send_to_ctrl_mem.val @= 0
      s.send_to_ctrl_mem.msg @= s.CgraPayloadType(0, 0, 0, 0, 0, 0)

      s.recv_from_ctrl_mem.rdy @= 0

      for i in range(num_lanes):
        s.temp_result[i] @= TempDataType(0)
        s.Fu[i].recv_in[0].msg @= 0
        s.Fu[i].recv_in[1].msg @= 0

      # A negative x is read as x + 2^sub_bw_2, which adds the other operand to
      # the high half of the product.
      s.sign_correction[0] @= 0
      s.sign_correction[1] @= 0
      if s.in0_msg.payload[sub_bw_2 - 1]:
        s.sign_correction[0][sub_bw_2:data_bitwidth] @= s.in1_msg.payload[0:sub_bw_2]
      if s.in1_msg.payload[sub_bw_2 - 1]:
        s.sign_correction[1][sub_bw_2:data_bitwidth] @= s.in0_msg.payload[0:sub_bw_2]

      if s.recv_opt.msg.operation == OPT_VEC_MUL:
        # Connection: split into vectorized FUs
        s.Fu[0].recv_in[0].msg[0:sub_bw] @= s.in0_msg.payload[0:sub_bw]
        s.Fu[0].recv_in[1].msg[0:sub_bw] @= s.in1_msg.payload[0:sub_bw]
        s.Fu[1].recv_in[0].msg[0:sub_bw] @= s.in0_msg.payload[sub_bw:sub_bw_2]
        s.Fu[1].recv_in[1].msg[0:sub_bw] @= s.in1_msg.payload[sub_bw:sub_bw_2]
        s.Fu[2].recv_in[0].msg[0:sub_bw] @= s.in0_msg.payload[sub_bw_2:sub_bw_3]
        s.Fu[2].recv_in[1].msg[0:sub_bw] @= s.in1_msg.payload[sub_bw_2:sub_bw_3]
        s.Fu[3].recv_in[0].msg[0:sub_bw] @= s.in0_msg.payload[sub_bw_3:sub_bw_4]
        s.Fu[3].recv_in[1].msg[0:sub_bw] @= s.in1_msg.payload[sub_bw_3:sub_bw_4]

        # Keeps the low half of each product. The high half is not 0 when an
        # operand is negative or the product does not fit in the lane, and
        # would be added to the next lane.
        for i in range(num_lanes):
          s.temp_result[i] @= zext(s.Fu[i].send_out[0].msg[0:sub_bw], TempDataType)

        # In Verilog a product such as sub_bw * 3 is only as wide as sub_bw, so
        # the shift amounts are constants.
        s.send_out[0].msg.payload[0:data_bitwidth] @= \
          (s.temp_result[3] << sub_bw_3) + \
          (s.temp_result[2] << sub_bw_2) + \
          (s.temp_result[1] << sub_bw) + \
          s.temp_result[0]

      elif s.recv_opt.msg.operation == OPT_VEC_MUL_COMBINED: # with highest precision
        s.Fu[0].recv_in[0].msg[0:sub_bw] @= s.in0_msg.payload[0:sub_bw]
        s.Fu[0].recv_in[1].msg[0:sub_bw] @= s.in1_msg.payload[0:sub_bw]
        s.Fu[1].recv_in[0].msg[0:sub_bw] @= s.in0_msg.payload[0:sub_bw]
        s.Fu[1].recv_in[1].msg[0:sub_bw] @= s.in1_msg.payload[sub_bw:sub_bw_2]
        s.Fu[2].recv_in[0].msg[0:sub_bw] @= s.in0_msg.payload[sub_bw:sub_bw_2]
        s.Fu[2].recv_in[1].msg[0:sub_bw] @= s.in1_msg.payload[0:sub_bw]
        s.Fu[3].recv_in[0].msg[0:sub_bw] @= s.in0_msg.payload[sub_bw:sub_bw_2]
        s.Fu[3].recv_in[1].msg[0:sub_bw] @= s.in1_msg.payload[sub_bw:sub_bw_2]

        for i in range(num_lanes):
          s.temp_result[i] @= TempDataType(0)
          s.temp_result[i][0:sub_bw_2] @= s.Fu[i].send_out[0].msg[0:sub_bw_2]

        s.send_out[0].msg.payload[0:data_bitwidth] @= \
            s.temp_result[0] + \
            (s.temp_result[1] << sub_bw) + \
            (s.temp_result[2] << sub_bw) + \
            (s.temp_result[3] << sub_bw_2) - \
            s.sign_correction[0] - s.sign_correction[1]

      else:
        for j in range(num_outports):
          s.send_out[j].val @= b1(0)

    @update
    def update_operand_idx():
      # Picks input register.
      s.in0 @= 0
      s.in1 @= 0
      if s.recv_opt.val:
        if s.recv_opt.msg.fu_in[0] != FuInType(0):
          s.in0 @= s.recv_opt.msg.fu_in[0] - FuInType(1)
        if s.recv_opt.msg.fu_in[1] != FuInType(0):
          s.in1 @= s.recv_opt.msg.fu_in[1] - FuInType(1)

    @update
    def update_signal():
      s.in0_msg @= s.recv_in[s.in0_idx].msg
      s.in1_msg @= s.recv_in[s.in1_idx].msg

      for i in range(num_inports):
        s.recv_in[i].rdy @= b1(0)
      if s.Fu[0].recv_in[0].rdy:
        s.recv_in[s.in0_idx].rdy @= b1(1)
      if s.Fu[0].recv_in[1].rdy:
        s.recv_in[s.in1_idx].rdy @= b1(1)

      for i in range(num_lanes):
        s.Fu[i].recv_opt.val @= s.recv_opt.val

        # Note that the predication for a combined FU should be identical/shareable,
        # which means the computation in different basic block cannot be combined.
        # s.Fu[i].recv_opt.msg.predicate = s.recv_opt.msg.predicate

        s.Fu[i].recv_in[0].val @= s.recv_in[s.in0_idx].val
        s.Fu[i].recv_in[1].val @= s.recv_in[s.in1_idx].val
        s.Fu[i].recv_const.val @= s.recv_const.val

        for j in range(num_outports):
          s.Fu[i].send_out[j].rdy @= s.send_out[j].rdy

      s.recv_const.rdy @= s.Fu[0].recv_const.rdy
      s.recv_opt.rdy @= s.send_out[0].rdy

    @update
    def update_opt():
      s.send_out[0].msg.predicate @= b1(0)

      for i in range(num_lanes):
        s.Fu[i].recv_opt.msg.fu_in[0] @= 1
        s.Fu[i].recv_opt.msg.fu_in[1] @= 2
        s.Fu[i].recv_opt.msg.operation @= OPT_NAH

      if (s.recv_opt.msg.operation == OPT_VEC_MUL) | \
         (s.recv_opt.msg.operation == OPT_VEC_MUL_COMBINED):
        for i in range(num_lanes):
          s.Fu[i].recv_opt.msg.operation @= OPT_MUL
        s.send_out[0].msg.predicate @= s.in0_msg.predicate & s.in1_msg.predicate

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
    return str(s.in0_msg) + OPT_SYMBOL_DICT[s.recv_opt.msg.operation] + str(s.in1_msg) + " -> " + str(s.send_out[0].msg)


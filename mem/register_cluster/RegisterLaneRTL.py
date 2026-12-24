"""
==========================================================================
RegisterLaneRTL.py
==========================================================================
Single physical FU-input lane of RegisterClusterRTL. Wraps one
RegisterBankRTL together with the structural 2-to-1 bypass mux between
the routing crossbar and the register bank towards the FU, keeping
forward data/val paths strictly decoupled from backward rdy paths.

Author : Cheng Tan, Yanghui Ou
  Date : Feb 7, 2025; Dec 8, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.basic_rtl import Mux
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from .RegisterBankRTL import RegisterBankRTL
from ...lib.opt_type import OPT_NAH
from ...lib.util.common import (
  PORT_INDEX_ROUTING_CROSSBAR,
  PORT_INDEX_FU_CROSSBAR,
  PORT_INDEX_CONST,
  PORT_ROUTING_CROSSBAR,
  PORT_FU_CROSSBAR,
  PORT_CONST,
  READ_TOWARDS_FU,
  READ_TOWARDS_BOTH,
)


class RegisterLaneRTL(Component):

  def construct(s, DataType, CtrlType, reg_bank_id, num_reg_banks,
                num_registers = 4):

    # Constants.
    FuInType = mk_bits(clog2(num_reg_banks + 1))

    # Interfaces.
    s.inport_opt = InPort(CtrlType)
    s.inport_ctrl_proceed = InPort(b1)
    s.clear = InPort(b1)

    s.recv_data_from_routing_crossbar = RecvIfcRTL(DataType)
    s.recv_data_from_fu_crossbar = RecvIfcRTL(DataType)
    s.recv_data_from_const = RecvIfcRTL(DataType)
    s.send_data_to_fu = SendIfcRTL(DataType)
    s.send_data_to_routing_crossbar = SendIfcRTL(DataType)

    # Components.
    s.reg_bank = RegisterBankRTL(DataType, CtrlType, reg_bank_id,
                                 num_registers)
    # Register bank has priority over routing crossbar for the FU operand.
    s.fu_data_mux = Mux(DataType, 2)

    # Structural connections.
    s.reg_bank.inport_opt //= s.inport_opt
    s.reg_bank.inport_ctrl_proceed //= s.inport_ctrl_proceed
    s.reg_bank.clear //= s.clear

    s.reg_bank.inport_wdata[PORT_INDEX_ROUTING_CROSSBAR] //= \
        s.recv_data_from_routing_crossbar.msg
    s.reg_bank.inport_wdata[PORT_INDEX_FU_CROSSBAR] //= \
        s.recv_data_from_fu_crossbar.msg
    s.reg_bank.inport_wdata[PORT_INDEX_CONST] //= \
        s.recv_data_from_const.msg

    s.reg_bank.inport_valid[PORT_INDEX_ROUTING_CROSSBAR] //= \
        s.recv_data_from_routing_crossbar.val
    s.reg_bank.inport_valid[PORT_INDEX_FU_CROSSBAR] //= \
        s.recv_data_from_fu_crossbar.val
    s.reg_bank.inport_valid[PORT_INDEX_CONST] //= \
        s.recv_data_from_const.val

    s.reg_bank.send_data_to_xbar //= s.send_data_to_routing_crossbar
    s.reg_bank.send_data_to_fu.rdy //= s.send_data_to_fu.rdy

    s.fu_data_mux.in_[0] //= s.recv_data_from_routing_crossbar.msg
    s.fu_data_mux.in_[1] //= s.reg_bank.send_data_to_fu.msg
    s.fu_data_mux.sel //= s.reg_bank.send_data_to_fu.val
    s.fu_data_mux.out //= s.send_data_to_fu.msg

    #---------------------------------------------------------------------
    # Forward FU val path (decoupled from backward rdy paths)
    #---------------------------------------------------------------------

    @update
    def up_send_to_fu_val():
      s.send_data_to_fu.val @= s.recv_data_from_routing_crossbar.val | \
                               s.reg_bank.send_data_to_fu.val

    #---------------------------------------------------------------------
    # Backward write-ready paths (depend only on inport_opt + wr_rdy)
    #---------------------------------------------------------------------

    @update
    def up_fu_const_wr_rdy():
      s.recv_data_from_fu_crossbar.rdy @= \
          (s.inport_opt.write_reg_from[reg_bank_id] != PORT_FU_CROSSBAR) | \
          s.reg_bank.outport_wr_rdy
      s.recv_data_from_const.rdy @= \
          (s.inport_opt.write_reg_from[reg_bank_id] != PORT_CONST) | \
          s.reg_bank.outport_wr_rdy

    #---------------------------------------------------------------------
    # Backward routing-crossbar ready path
    #---------------------------------------------------------------------

    @update
    def up_routing_xbar_rdy():
      # fu_in[] is indexed by operand slot, and each non-zero value is a
      # one-based physical FU-input lane.
      lane_used_by_fu = b1(0)
      for operand_slot in range(num_reg_banks):
        lane_used_by_fu = lane_used_by_fu | \
            (s.inport_opt.fu_in[operand_slot] == FuInType(reg_bank_id + 1))

      read_towards = s.inport_opt.read_reg_towards[reg_bank_id]
      reg_towards_fu = (read_towards == READ_TOWARDS_FU) | \
                       (read_towards == READ_TOWARDS_BOTH)

      routing_selected_for_write = \
          (s.inport_opt.write_reg_from[reg_bank_id] == PORT_ROUTING_CROSSBAR) & \
          ((s.inport_opt.operation == OPT_NAH) | reg_towards_fu)

      s.recv_data_from_routing_crossbar.rdy @= \
          (routing_selected_for_write & s.reg_bank.outport_wr_rdy) | \
          (~routing_selected_for_write & \
           ((s.inport_opt.operation == OPT_NAH) | ~lane_used_by_fu | \
            reg_towards_fu | s.send_data_to_fu.rdy))

  def line_trace(s):
    return s.reg_bank.line_trace()

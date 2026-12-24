"""
==========================================================================
RegisterClusterRTL.py
==========================================================================
Register cluster containing multiple structural RegisterLaneRTL banks.

Author : Cheng Tan, Yanghui Ou
  Date : Feb 7, 2025; Dec 8, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from .RegisterLaneRTL import RegisterLaneRTL


class RegisterClusterRTL(Component):

  def construct(s, DataType, CtrlType, num_reg_banks,
                num_registers_per_reg_bank = 4):

    # Interfaces.
    s.inport_opt = InPort(CtrlType)
    s.inport_ctrl_proceed = InPort(b1)
    s.clear = InPort(b1)
    s.recv_data_from_routing_crossbar = [RecvIfcRTL(DataType)
                                         for _ in range(num_reg_banks)]
    s.recv_data_from_fu_crossbar = [RecvIfcRTL(DataType)
                                    for _ in range(num_reg_banks)]
    s.recv_data_from_const = [RecvIfcRTL(DataType)
                              for _ in range(num_reg_banks)]
    s.send_data_to_fu = [SendIfcRTL(DataType)
                         for _ in range(num_reg_banks)]
    s.send_data_to_routing_crossbar = [SendIfcRTL(DataType)
                                       for _ in range(num_reg_banks)]

    # Components.
    s.lane = [RegisterLaneRTL(DataType, CtrlType, i, num_reg_banks,
                              num_registers_per_reg_bank)
              for i in range(num_reg_banks)]

    # Structural connections.
    for i in range(num_reg_banks):
      s.lane[i].inport_opt //= s.inport_opt
      s.lane[i].inport_ctrl_proceed //= s.inport_ctrl_proceed
      s.lane[i].clear //= s.clear
      s.lane[i].recv_data_from_routing_crossbar //= \
          s.recv_data_from_routing_crossbar[i]
      s.lane[i].recv_data_from_fu_crossbar //= \
          s.recv_data_from_fu_crossbar[i]
      s.lane[i].recv_data_from_const //= s.recv_data_from_const[i]
      s.lane[i].send_data_to_fu //= s.send_data_to_fu[i]
      s.lane[i].send_data_to_routing_crossbar //= \
          s.send_data_to_routing_crossbar[i]

  def line_trace(s):
    reg_bank_str = "reg_banks: " + "|".join(
        [lane.line_trace() for lane in s.lane])
    return f'{reg_bank_str}'

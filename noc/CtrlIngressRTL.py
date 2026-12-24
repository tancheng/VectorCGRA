"""
=========================================================================
CtrlIngressRTL.py
=========================================================================
Val/rdy to credit adapter for packets entering the ring on VC0.
"""

from pymtl3 import *
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from .ifcs import CreditSendIfcRTL


class CtrlIngressRTL(Component):

  def construct(s, PacketType):
    s.recv = RecvIfcRTL(PacketType)
    s.send = CreditSendIfcRTL(PacketType)
    s.credit = Wire(2)
    s.recv.msg //= s.send.msg

    # No packet buffer here: the local router owns two VC0 input slots.
    # VC1 is only assigned at the ring boundary, never at injection.
    @update
    def send_packet():
      s.send.en @= s.recv.val & (s.recv.msg.vc_id == 0) & (s.credit > 0)
      s.recv.rdy @= s.send.en

    @update_ff
    def update_credit():
      if s.reset:
        s.credit <<= 2
      elif s.send.yum[0] & ~s.send.en:
        s.credit <<= s.credit + 1
      elif s.send.en & ~s.send.yum[0]:
        s.credit <<= s.credit - 1
      # A simultaneous send and return leaves the credit count unchanged.

  def line_trace(s):
    return f"{s.recv}({s.credit}){s.send}"

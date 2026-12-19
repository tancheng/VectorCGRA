"""
=========================================================================
CtrlSwitchRTL.py
=========================================================================
Credit-aware arbitration for one control-router output.
"""

from pymtl3 import *
from pymtl3.stdlib.basic_rtl.arbiters import RoundRobinArbiterEn
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from .ifcs import CreditSendIfcRTL


class CtrlSwitchRTL(Component):

  def construct(s, PacketType, num_inputs, vcs):
    s.recv = [RecvIfcRTL(PacketType) for _ in range(num_inputs)]
    s.send = CreditSendIfcRTL(PacketType)
    s.credit = [Wire(2) for _ in range(2)]
    s.active = [Wire() for _ in range(2)]
    s.available = Wire(2)
    s.requests = Wire(num_inputs)
    s.grants = Wire(num_inputs)
    s.bits = [Wire(PacketType.nbits) for _ in range(num_inputs)]
    s.selected = Wire(PacketType.nbits)
    for vc in range(2):
      s.active[vc] //= int(vc in vcs)

    if num_inputs > 1:
      s.arbiter = RoundRobinArbiterEn(num_inputs)
      s.arbiter.reqs //= s.requests
      s.arbiter.grants //= s.grants
      s.arbiter.en //= s.send.en
    else:
      s.grants //= s.requests

    @update
    def select_packet():
      for vc in range(2):
        s.available[vc] @= s.credit[vc] > 0
      for i in range(num_inputs):
        # Routing has already applied the dateline VC transition.
        s.requests[i] @= s.recv[i].val & s.available[s.recv[i].msg.vc_id]
        s.bits[i] @= s.recv[i].msg
        s.recv[i].rdy @= s.grants[i]
      # Use the one-hot grant directly instead of encoding and decoding it.
      s.selected @= 0
      for i in range(num_inputs):
        s.selected @= s.selected | (s.bits[i] & sext(s.grants[i], PacketType.nbits))
      s.send.msg @= s.selected
      s.send.en @= s.grants != 0

    @update_ff
    def update_credit():
      for vc in range(2):
        if s.reset:
          s.credit[vc] <<= 2 if s.active[vc] else 0
        else:
          sent = s.send.en & (s.send.msg.vc_id == vc)
          if s.send.yum[vc] & ~sent:
            s.credit[vc] <<= s.credit[vc] + 1
          elif sent & ~s.send.yum[vc]:
            s.credit[vc] <<= s.credit[vc] - 1

  def line_trace(s):
    return f"{s.requests}>{s.grants}:{s.send}"

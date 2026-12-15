"""
==========================================================================
CtrlEgressRTL.py
==========================================================================
Control-ring egress with sparse VC storage and a shared bypass path.
"""

from pymtl3 import *
from pymtl3.stdlib.primitive import Mux, RoundRobinArbiterEn
from ..lib.basic.val_rdy.ifcs import SendIfcRTL
from ..lib.basic.val_rdy.queues import BypassQueueCtrlRTL, NormalQueueDpathRTL
from .ifcs import CreditRecvIfcRTL


class CtrlEgressRTL(Component):

  def construct(s, PacketType, vcs):
    count = len(vcs)
    VcType = PacketType.get_field_type("vc_id")
    s.recv = CreditRecvIfcRTL(PacketType)
    s.send = SendIfcRTL(PacketType)

    s.ctrl = [BypassQueueCtrlRTL(2) for _ in vcs]
    s.data = [NormalQueueDpathRTL(PacketType, 2) for _ in vcs]
    s.vc = [Wire(VcType) for _ in vcs]
    s.pending = Wire(count)
    s.empty = Wire(count)
    s.returned = Wire(count)
    s.selected = Wire(Bits1)
    s.head = Wire(PacketType)

    for i, vc in enumerate(vcs):
      s.vc[i] //= vc
      s.data[i].recv_msg //= s.recv.msg
      s.data[i].waddr //= s.ctrl[i].waddr
      s.data[i].raddr //= s.ctrl[i].raddr
      s.pending[i] //= s.ctrl[i].send_val
      s.empty[i] //= s.ctrl[i].mux_sel
      s.recv.yum[vc] //= s.returned[i]
    for vc in range(2):
      if vc not in vcs:
        s.recv.yum[vc] //= 0

    if count == 1:
      s.selected //= 0
      s.head //= s.data[0].send_msg
    else:
      s.arbiter = RoundRobinArbiterEn(2)
      s.arbiter.reqs //= s.pending
      s.arbiter.en //= lambda: s.send.val & s.send.rdy
      s.selected //= s.arbiter.grants[1]
      s.mux = Mux(PacketType, 2)
      s.mux.sel //= s.selected
      s.head //= s.mux.out
      for i in range(count):
        s.mux.in_[i] //= s.data[i].send_msg

    @update
    def update_queues():
      for i in range(count):
        s.ctrl[i].recv_val @= s.recv.en & (s.recv.msg.vc_id == s.vc[i])
        s.ctrl[i].send_rdy @= s.send.rdy & (s.selected == i)
        s.returned[i] @= s.ctrl[i].send_val & s.ctrl[i].send_rdy
        # An accepted empty bypass advances both pointers without storing data.
        s.data[i].wen @= s.ctrl[i].wen & ~(s.ctrl[i].mux_sel & s.ctrl[i].send_rdy)

    @update
    def update_send():
      s.send.val @= s.pending != 0
      s.send.msg @= s.head
      # All VCs see the same input packet, so one bypass mux is sufficient.
      if s.empty[s.selected]:
        s.send.msg @= s.recv.msg

  def line_trace(s):
    return f"{s.recv}({s.pending}){s.send}"

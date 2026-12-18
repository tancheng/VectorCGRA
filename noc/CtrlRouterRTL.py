"""
=========================================================================
CtrlRouterRTL.py
=========================================================================
Sparse control router for controller-to-PE commands and PE-to-controller replies.
"""

from pymtl3 import *
from ..lib.basic.val_rdy.queues import NormalQueueRTL
from .CtrlSwitchRTL import CtrlSwitchRTL
from .ifcs import CreditRecvIfcRTL, CreditSendIfcRTL


class CtrlRouterRTL(Component):

  def construct(s, PacketType, position, num_routers, controller_id, turns):
    # A turn records (input port, input VC, output port, output VC).
    # Ports 0/1/2 are left/right/local. Only reachable queues are instantiated.
    inputs = sorted({(port, vc) for port, vc, _, _ in turns})
    num_inputs = len(inputs)
    s.recv = [CreditRecvIfcRTL(PacketType) for _ in range(3)]
    s.send = [CreditSendIfcRTL(PacketType) for _ in range(3)]
    # A small active array may leave entire nodes outside every shortest path.
    if not inputs:
      for port in range(3):
        s.send[port].en //= 0
        s.send[port].msg //= PacketType()
        for vc in range(2):
          s.recv[port].yum[vc] //= 0
      return
    s.queues = [NormalQueueRTL(PacketType, num_entries=2) for _ in inputs]
    s.port = [Wire(2) for _ in inputs]
    s.head = [Wire(PacketType) for _ in inputs]
    s.head_val = [Wire() for _ in inputs]
    s.direction = [Wire(2) for _ in inputs]
    s.routed = [Wire(PacketType) for _ in inputs]
    s.ready = [Wire(3) for _ in inputs]

    for i, (port, vc) in enumerate(inputs):
      s.port[i] //= port
      s.queues[i].recv.msg //= s.recv[port].msg
      s.queues[i].recv.val //= lambda: s.recv[port].en & (s.recv[port].msg.vc_id == vc)
      s.head[i] //= s.queues[i].send.msg
      s.head_val[i] //= s.queues[i].send.val
      s.queues[i].send.rdy //= lambda: s.ready[i][s.direction[i]]
      s.recv[port].yum[vc] //= lambda: s.queues[i].send.val & s.queues[i].send.rdy
    for port in range(3):
      for vc in range(2):
        if (port, vc) not in inputs:
          s.recv[port].yum[vc] //= 0

    # Destination intervals replace repeated left/right distance arithmetic.
    # An even-sized ring resolves equal distances to the right, as before.
    left_start = (position - (num_routers - 1) // 2) % num_routers
    # A local worker can only inject replies to the controller.
    return_dir = 0 if (position - controller_id) % num_routers < (controller_id - position) % num_routers else 1
    pe_node = position != controller_id
    left_interval = left_start <= position
    at_left = position == 0
    at_right = position == num_routers - 1

    @update
    def route_heads():
      for i in range(num_inputs):
        s.direction[i] @= 2
        if s.head[i].dst != position:
          if s.port[i] == 0:
            s.direction[i] @= 1
          elif s.port[i] == 1:
            s.direction[i] @= 0
          elif pe_node:
            s.direction[i] @= return_dir
          elif left_interval:
            s.direction[i] @= 0 if (s.head[i].dst >= left_start) & (s.head[i].dst < position) else 1
          else:
            s.direction[i] @= 0 if (s.head[i].dst >= left_start) | (s.head[i].dst < position) else 1
        s.routed[i] @= s.head[i]
        if (at_left & (s.direction[i] == 0)) | (at_right & (s.direction[i] == 1)):
          s.routed[i].vc_id @= 1

    candidates_by_port = [[i for i, (port, vc) in enumerate(inputs)
                           if any(p == port and v == vc and out == outport for p, v, out, _ in turns)]
                          for outport in range(3)]
    for outport in range(3):
      candidates = candidates_by_port[outport]
      if candidates:
        switch = CtrlSwitchRTL(PacketType, len(candidates), sorted({v for _, _, out, v in turns if out == outport}))
        setattr(s, f"switch_{outport}", switch)
        switch.send //= s.send[outport]
        for index, i in enumerate(candidates):
          switch.recv[index].msg //= s.routed[i]
          switch.recv[index].val //= lambda: s.head_val[i] & (s.direction[i] == outport)
          switch.recv[index].rdy //= s.ready[i][outport]
      else:
        s.send[outport].en //= 0
        s.send[outport].msg //= PacketType()
      for i in range(num_inputs):
        if i not in candidates:
          s.ready[i][outport] //= 0

  def line_trace(s):
    return " | ".join(str(port) for port in s.send)

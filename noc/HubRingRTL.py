"""
=========================================================================
HubRingRTL.py
=========================================================================
Credit ring for one controller and its workers, independent of CGRA commands.
The controller sends to workers or itself; workers return to the controller.
The sparse routers omit all worker-to-worker turns and all transit endpoints.
Active ports discard unreachable destinations before spending a VC0 credit.
Simulation harnesses call check_injections before each tick to catch invalid
offers, including those that would never see ready. Packets need dst and a
one-bit vc_id. Other fields pass unchanged.
"""

from pymtl3 import *
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from .CtrlRouterRTL import CtrlRouterRTL
from .CtrlIngressRTL import CtrlIngressRTL
from .CtrlEgressRTL import CtrlEgressRTL


class HubRingRTL(Component):

  def construct(s, PacketType, num_routers, controller_id):
    # Workers occupy [0, controller_id); higher indices are transit-only.
    # New packets use VC0. Crossing the last/first link changes the VC to 1.
    s.recv = [RecvIfcRTL(PacketType) for _ in range(num_routers)]
    s.send = [SendIfcRTL(PacketType) for _ in range(num_routers)]
    turns = ring_turns(num_routers, controller_id)
    # Named instances preserve different queue counts in PyMTL translation.
    routers = []
    for i in range(num_routers):
      router = CtrlRouterRTL(PacketType, i, num_routers, controller_id, turns[i])
      setattr(s, f"router_{i}", router)
      routers.append(router)
    s.ingress = [CtrlIngressRTL(PacketType) for _ in range(controller_id + 1)]
    egress = []
    for i in range(controller_id + 1):
      endpoint = CtrlEgressRTL(PacketType, sorted({vc for _, _, port, vc in turns[i] if port == 2}))
      setattr(s, f"egress_{i}", endpoint)
      egress.append(endpoint)

    # Link latency comes from router input queues, with no extra link register.
    for i in range(num_routers):
      next_id = (i + 1) % num_routers
      routers[i].send[1] //= routers[next_id].recv[0]
      routers[next_id].send[0] //= routers[i].recv[1]

    # An unreachable packet in a shared FIFO would block the packets behind it.
    s.unreachable = [Wire(1) for _ in range(controller_id + 1)]
    for i in range(controller_id + 1):
      if i != controller_id:
        s.unreachable[i] //= lambda: s.recv[i].msg.dst != controller_id
      elif controller_id < (1 << PacketType.get_field_type("dst").nbits) - 1:
        s.unreachable[i] //= lambda: s.recv[i].msg.dst > controller_id
      else:
        s.unreachable[i] //= 0
      s.ingress[i].recv.msg //= s.recv[i].msg
      s.ingress[i].recv.val //= lambda: s.recv[i].val & ~s.unreachable[i]
      s.recv[i].rdy //= lambda: s.ingress[i].recv.rdy | (s.recv[i].val & s.unreachable[i])
      s.ingress[i].send //= routers[i].recv[2]
      routers[i].send[2] //= egress[i].recv
      egress[i].send //= s.send[i]

    for i in range(controller_id + 1, num_routers):
      s.recv[i].rdy //= 0
      s.send[i].val //= 0
      s.send[i].msg //= PacketType()
      routers[i].recv[2].en //= 0
      routers[i].recv[2].msg //= PacketType()
      for vc in range(2):
        routers[i].send[2].yum[vc] //= 0

  def line_trace(s):
    return " | ".join(str(port) for port in s.send)


def check_injections(recv, controller):
  # Check the physical injection port, regardless of the packet's src field.
  for src, port in enumerate(recv):
    if not port.val:
      continue
    dst = int(port.msg.dst)
    if src > controller or dst > controller or (src != controller and dst != controller):
      raise ValueError(f"Unsupported ring route {src} -> {dst} with controller {controller}")
    if port.msg.vc_id:
      raise ValueError(f"Endpoint {src} must inject on VC0")


def ring_turns(num_routers, controller):
  # Compute reachability in Python at elaboration, not in synthesized logic.
  # Keep shortest paths, rightward ties, and both sides of the VC dateline.
  turns = [set() for _ in range(num_routers)]
  pairs = [(controller, dst) for dst in range(controller + 1)]
  pairs += [(src, controller) for src in range(controller)]
  for src, dst in pairs:
    position, port, vc = src, 2, 0
    while True:
      out = 2 if position == dst else 0 if (position - dst) % num_routers < (dst - position) % num_routers else 1
      out_vc = 1 if (position == 0 and out == 0) or (position == num_routers - 1 and out == 1) else vc
      turns[position].add((port, vc, out, out_vc))
      if out == 2:
        break
      position = (position + (1 if out == 1 else -1)) % num_routers
      port, vc = (0 if out == 1 else 1), out_vc
  return turns

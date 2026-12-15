"""
=========================================================================
CtrlRingRTL.py
=========================================================================
CGRA control-packet encoding around the command-independent HubRingRTL.
Packing and unpacking are combinational; all buffering belongs to the ring.
"""

from pymtl3 import *
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from .CtrlPayloadRTL import CtrlPayloadRTL, mk_ctrl_payload
from .HubRingRTL import HubRingRTL


def mk_ring_pkt(PacketType, has_reduce=False):
  Payload = mk_ctrl_payload(PacketType, has_reduce)
  body_bits = Payload.get_field_type("body").nbits
  fields = dict(PacketType.__bitstruct_fields__)
  fields["payload"] = Payload
  return mk_bitstruct(f"RingPacket_{PacketType.__name__}_{body_bits}", fields)


class CtrlRingRTL(Component):

  def construct(s, PacketType, PositionType, num_routers=4, chl_lat=0,
                has_reduce=False, controller_id=None):
    # Heterogeneous arrays retain the shared ring shape, but their controller
    # follows the last active PE. Higher-numbered nodes are transit-only.
    controller = num_routers - 1 if controller_id is None else controller_id
    Packed = mk_ring_pkt(PacketType, has_reduce)
    s.recv = [RecvIfcRTL(PacketType) for _ in range(num_routers)]
    s.send = [SendIfcRTL(PacketType) for _ in range(num_routers)]
    # PositionType and chl_lat remain in the existing CGRA-facing signature.
    # As before, router input queues determine latency; chl_lat adds no stage.
    s.ring = HubRingRTL(Packed, num_routers, controller)
    s.codec = [CtrlPayloadRTL(PacketType, has_reduce) for _ in range(controller + 1)]

    for i in range(controller + 1):
      s.recv[i].rdy //= s.ring.recv[i].rdy
      s.ring.recv[i].val //= s.recv[i].val
      s.ring.send[i].rdy //= s.send[i].rdy
      s.send[i].val //= s.ring.send[i].val

      # Keeps routing headers intact while the network stores packed payloads.
      for name in PacketType.__bitstruct_fields__:
        if name != "payload":
          connect(getattr(s.recv[i].msg, name), getattr(s.ring.recv[i].msg, name))
          connect(getattr(s.ring.send[i].msg, name), getattr(s.send[i].msg, name))

      # Packs at network ingress and restores payload fields at network egress.
      s.recv[i].msg.payload //= s.codec[i].recv_payload
      s.codec[i].send_packed //= s.ring.recv[i].msg.payload
      s.ring.send[i].msg.payload //= s.codec[i].recv_packed
      s.codec[i].send_payload //= s.send[i].msg.payload

    for i in range(controller + 1, num_routers):
      s.recv[i].rdy //= s.ring.recv[i].rdy
      s.ring.recv[i].val //= 0
      s.ring.recv[i].msg //= Packed()
      s.ring.send[i].rdy //= s.send[i].rdy
      s.send[i].val //= s.ring.send[i].val
      s.send[i].msg //= PacketType()

  def line_trace(s):
    return " | ".join(str(port) for port in s.send)

"""
=========================================================================
CtrlRingRTL.py
=========================================================================
Control ring with shared configuration/data storage inside the routers.
The endpoint interfaces retain the public intra-CGRA packet format.
"""

from pymtl3 import *
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from .CtrlPayloadRTL import CtrlPayloadRTL, mk_ctrl_payload
from .PyOCN.pymtl3_net.ringnet.RingNetworkRTL import RingNetworkRTL


def mk_ring_pkt(PacketType, has_reduce=False):
  Payload = mk_ctrl_payload(PacketType, has_reduce)
  body_bits = Payload.get_field_type("body").nbits
  fields = dict(PacketType.__bitstruct_fields__)
  fields["payload"] = Payload
  return mk_bitstruct(f"RingPacket_{PacketType.__name__}_{body_bits}", fields)


class CtrlRingRTL(Component):

  def construct(s, PacketType, PositionType, num_routers=4, chl_lat=0,
                has_reduce=False):
    Packed = mk_ring_pkt(PacketType, has_reduce)
    s.recv = [RecvIfcRTL(PacketType) for _ in range(num_routers)]
    s.send = [SendIfcRTL(PacketType) for _ in range(num_routers)]
    s.codec = [CtrlPayloadRTL(PacketType, has_reduce) for _ in range(num_routers)]
    s.network = RingNetworkRTL(Packed, PositionType, num_routers, chl_lat)
    for i in range(num_routers):
      # Payload conversion is combinational; handshake signals pass through.
      s.recv[i].rdy //= s.network.recv[i].rdy
      s.network.recv[i].val //= s.recv[i].val
      s.network.send[i].rdy //= s.send[i].rdy
      s.send[i].val //= s.network.send[i].val

      # Keeps routing headers intact while the network stores packed payloads.
      for name in PacketType.__bitstruct_fields__:
        if name != "payload":
          connect(getattr(s.recv[i].msg, name), getattr(s.network.recv[i].msg, name))
          connect(getattr(s.network.send[i].msg, name), getattr(s.send[i].msg, name))

      # Packs at network ingress and restores payload fields at network egress.
      s.recv[i].msg.payload //= s.codec[i].recv_payload
      s.codec[i].send_packed //= s.network.recv[i].msg.payload
      s.network.send[i].msg.payload //= s.codec[i].recv_packed
      s.codec[i].send_payload //= s.send[i].msg.payload

  def line_trace(s):
    return s.network.line_trace()

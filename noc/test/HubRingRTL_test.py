"""
=========================================================================
HubRingRTL_test.py
=========================================================================
Opaque worker/controller traffic without CGRA packet fields or a payload codec.
"""

from collections import defaultdict, deque

import pytest
from pymtl3 import Bits1, Bits16, DefaultPassGroup, clog2, mk_bits, mk_bitstruct
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..HubRingRTL import HubRingRTL, check_injections


@pytest.mark.parametrize("count,controller", [(2, 1), (6, 3)])
def test_opaque_packets(count, controller, cmdline_opts):
  Packet = mk_bitstruct(f"HubTestPacket_{count}", {
    "dst": mk_bits(clog2(count)), "vc_id": Bits1, "tag": Bits16,
  })
  dut = config_model_with_cmdline_opts(HubRingRTL(Packet, count, controller), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  sources = [[] for _ in range(count)]
  expected = defaultdict(deque)
  for src in range(controller + 1):
    for sequence in range(24):
      dst = sequence % (controller + 1) if src == controller else controller
      sources[src].append(Packet(dst, 0, (src << 8) | sequence))
  sent = [0] * count
  received = 0
  total = sum(map(len, sources))
  for cycle in range(2000):
    for src in range(count):
      available = sent[src] < len(sources[src])
      dut.recv[src].val @= available
      dut.recv[src].msg @= sources[src][sent[src]] if available else Packet()
      dut.send[src].rdy @= cycle >= 32 and (cycle + src) % 4 == 0
    dut.sim_eval_combinational()
    check_injections(dut.recv, controller)
    for src in range(count):
      if dut.recv[src].val & dut.recv[src].rdy:
        packet = sources[src][sent[src]]
        dst = int(packet.dst)
        # Shortest paths tie right; the dateline is the last/first link.
        right = (dst - src) % count <= (src - dst) % count
        vc = int(dst < src if right else dst > src)
        expected[src, dst].append(Packet(dst, vc, packet.tag))
        sent[src] += 1
    for dst in range(count):
      if dut.send[dst].val & dut.send[dst].rdy:
        actual = dut.send[dst].msg
        flow = int(actual.tag) >> 8, dst
        if not expected[flow] or actual != expected[flow].popleft():
          pytest.fail(f"Wrong packet, VC, destination, or order at endpoint {dst}: {actual}")
        received += 1
    dut.sim_tick()
    if received == total:
      break
  if received != total or sum(sent) != total:
    pytest.fail(f"Ring did not drain: sent={sum(sent)}, received={received}/{total}")
  for _ in range(4 * count):
    for endpoint in range(count):
      dut.recv[endpoint].val @= 0
      dut.send[endpoint].rdy @= 1
    dut.sim_eval_combinational()
    if any(port.val for port in dut.send):
      pytest.fail("Ring produced another packet after all expected deliveries")
    dut.sim_tick()


def test_invalid_routes():
  Packet = mk_bitstruct("RouteTestPacket", {"dst": mk_bits(2), "vc_id": Bits1})
  dut = HubRingRTL(Packet, 4, 2)
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  for src, dst in [(0, 1), (2, 3), (3, 2)]:
    dut.recv[src].msg @= Packet(dst, 0)
    dut.recv[src].val @= 1
    with pytest.raises(ValueError, match=f"{src} -> {dst}"):
      check_injections(dut.recv, 2)
    dut.recv[src].val @= 0


@pytest.mark.parametrize("src,invalid,dst", [(2, 3, 1), (0, 1, 2)])
def test_unreachable_destination(src, invalid, dst, cmdline_opts):
  Packet = mk_bitstruct("RouteTestPacket", {"dst": mk_bits(2), "vc_id": Bits1})
  dut = config_model_with_cmdline_opts(HubRingRTL(Packet, 4, 2), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  for port in dut.send:
    port.rdy @= 1
  # Two bad offers must not consume the two VC0 credits or block the next packet.
  received = []
  for cycle in range(16):
    dut.recv[src].val @= cycle < 3
    dut.recv[src].msg @= Packet(invalid if cycle < 2 else dst, 0)
    dut.sim_eval_combinational()
    if cycle < 3 and not dut.recv[src].rdy:
      pytest.fail(f"Injection stalled on cycle {cycle}")
    for i, port in enumerate(dut.send):
      if port.val:
        received.append((i, port.msg.clone()))
    dut.sim_tick()
  if received != [(dst, Packet(dst, 0))]:
    pytest.fail(f"Expected only the valid packet at {dst}, got {received}")

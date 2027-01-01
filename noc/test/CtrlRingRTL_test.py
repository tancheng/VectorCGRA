"""
==========================================================================
CtrlRingRTL_test.py
==========================================================================
Controller/PE traffic with endpoint stalls and preserved flow order.
"""

from collections import defaultdict, deque
from copy import deepcopy

import pytest
from pymtl3 import DefaultPassGroup
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CtrlRingRTL import CtrlRingRTL, mk_ring_pkt
from ..HubRingRTL import check_injections
from ...lib.cmd_type import *
from .CtrlPayloadRTL_test import packet_type, make_packet, expected_packet


@pytest.mark.parametrize("count,controller_id,data_bits,addr_bits,has_reduce", [
  (5, None, 8, 7, False),
  (5, None, 32, 7, False),
  (5, None, 32, 7, True),
  (5, None, 64, 40, False),
  (10, None, 32, 7, False),
  (17, None, 32, 7, False),
  (9, 4, 32, 7, False),
  (17, 12, 32, 7, False),
])
def test_mixed_traffic(count, controller_id, data_bits, addr_bits, has_reduce, cmdline_opts):
  controller = count - 1 if controller_id is None else controller_id
  Packet = packet_type(data_bits, addr_bits, tiles=count - 1, columns=2, rows=2)
  params = {} if controller_id is None else {"controller_id": controller_id}
  dut = config_model_with_cmdline_opts(
      CtrlRingRTL(Packet, count, has_reduce, **params), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  commands = [CMD_CONFIG, CMD_CONFIG_PROLOGUE_FU,
              CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR, CMD_CONFIG_PROLOGUE_FU_CROSSBAR,
              CMD_CONST,
              CMD_RECORD_PHI_ADDR, CMD_PAUSE, CMD_PRESERVE, CMD_RESUME]
  replies = [CMD_COMPLETE, CMD_LEAF_COUNTER_COMPLETE]
  if has_reduce:
    replies += [CMD_GLOBAL_REDUCE_ADD, CMD_GLOBAL_REDUCE_MUL]
  sources = [[] for _ in range(count)]
  for src in range(controller + 1):
    traffic = commands if src == controller else replies
    length = max(3 * len(commands), 2 * (controller + 1)) if src == controller else 6 * len(replies)
    for sequence in range(length):
      cmd = traffic[sequence % len(traffic)]
      packet = make_packet(Packet, cmd, sequence)
      packet.src = Packet.get_field_type("src")(src)
      dst = (sequence - 1) % (controller + 1) if src == controller else controller
      packet.dst = Packet.get_field_type("dst")(dst)
      packet.vc_id = Packet.get_field_type("vc_id")(0)
      sources[src].append(packet)
  run_traffic(dut, Packet, sources, controller, has_reduce)


def test_periodic_ready(cmdline_opts):
  count = 5
  controller = count - 1
  Packet = packet_type(tiles=count - 1)
  dut = config_model_with_cmdline_opts(
      CtrlRingRTL(Packet, count), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  sources = [[] for _ in range(count)]
  # Both adjacent PEs remain backlogged while the controller accepts sparsely.
  for src in (0, controller - 1):
    for sequence in range(32):
      packet = make_packet(Packet, CMD_COMPLETE, sequence)
      packet.src = Packet.get_field_type("src")(src)
      packet.dst = Packet.get_field_type("dst")(controller)
      packet.vc_id = Packet.get_field_type("vc_id")(0)
      sources[src].append(packet)
  run_traffic(dut, Packet, sources, controller, False, fair_sources=(0, controller - 1))


def test_single_pe(cmdline_opts):
  Packet = packet_type(tiles=1)
  dut = config_model_with_cmdline_opts(
      CtrlRingRTL(Packet, 2), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  sources = [[], []]
  # Both directions have equal distance in a two-node ring and must go right.
  for sequence in range(32):
    sources[0].append(Packet(src=0, dst=1, opaque=sequence))
    sources[1].append(Packet(src=1, dst=sequence % 2, opaque=sequence))
  run_traffic(dut, Packet, sources, 1, False)


def run_traffic(dut, Packet, sources, controller, has_reduce, fair_sources=()):
  count = len(sources)
  expected = defaultdict(deque)
  sent = [0] * count
  received = 0
  loopback = 0
  replies = defaultdict(int)
  needs_loopback = any(int(packet.dst) == controller for packet in sources[controller])
  total = sum(map(len, sources))
  stalled = False
  for cycle in range(12 * total + 12 * count):
    for src in range(count):
      available = sent[src] < len(sources[src])
      dut.recv[src].val @= available
      dut.recv[src].msg @= sources[src][sent[src]] if available else Packet()
      if src == controller:
        # Sparse acceptance exposes arbitration that advances on blocked offers.
        dut.send[src].rdy @= cycle >= 64 and cycle % 4 == 0 and not 160 <= cycle < 192
      else:
        dut.send[src].rdy @= cycle >= 32 + 7 * (src % 3) and (cycle + src) % 5 >= 2
    dut.sim_eval_combinational()
    check_injections(dut.recv, controller)
    for src in range(count):
      if dut.recv[src].val:
        stalled |= not bool(dut.recv[src].rdy)
        if dut.recv[src].rdy:
          packet = sources[src][sent[src]]
          expected[src, int(packet.dst)].append(expected_packet(packet, has_reduce))
          sent[src] += 1
    for dst in range(count):
      if dst > controller and dut.send[dst].val:
        pytest.fail(f"Transit-only endpoint {dst} received a packet")
      if dut.send[dst].val & dut.send[dst].rdy:
        actual = deepcopy(dut.send[dst].msg)
        # VC belongs to internal transport rather than the endpoint payload.
        actual.vc_id = Packet.get_field_type("vc_id")(0)
        flow = int(actual.src), dst
        if not expected[flow] or actual != expected[flow].popleft():
          pytest.fail(f"Wrong destination, order, or packet fields at endpoint {dst}: {actual}")
        received += 1
        loopback += flow == (controller, controller)
        if dst == controller:
          replies[int(actual.src)] += 1
          if fair_sources and sum(replies.values()) == 8 and any(replies[src] == 0 for src in fair_sources):
            pytest.fail(f"Periodic readiness starved a backlogged controller input: {dict(replies)}")
    dut.sim_tick()
    if received == total:
      break
  if received != total or sum(sent) != total or any(expected.values()) or not stalled or (needs_loopback and not loopback):
    pytest.fail(f"Ring did not drain under backpressure: sent={sum(sent)}, received={received}/{total}, stalled={stalled}")
  for _ in range(4 * count + 16):
    for endpoint in range(count):
      dut.recv[endpoint].val @= 0
      dut.recv[endpoint].msg @= Packet()
      dut.send[endpoint].rdy @= 1
    dut.sim_eval_combinational()
    for endpoint in range(count):
      if dut.send[endpoint].val:
        pytest.fail(f"Unexpected packet after all {total} deliveries at endpoint {endpoint}: {dut.send[endpoint].msg}")
    dut.sim_tick()


@pytest.mark.parametrize("has_reduce", [False, True])
def test_packet_width(has_reduce):
  Packet = packet_type()
  Payload = Packet.get_field_type("payload")
  # The default control word is wider than the data record.
  saved = Payload.get_field_type("data_addr").nbits
  if not has_reduce:
    saved += Payload.get_field_type("data").nbits
  if Packet.nbits - mk_ring_pkt(Packet, has_reduce).nbits != saved:
    pytest.fail("Ring payload did not overlay data and control storage")

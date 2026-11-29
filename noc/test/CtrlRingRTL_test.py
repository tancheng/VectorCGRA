"""
==========================================================================
CtrlRingRTL_test.py
==========================================================================
Mixed control-ring traffic with endpoint stalls and preserved flow order.
"""

from collections import defaultdict, deque
from copy import deepcopy

import pytest
from pymtl3 import DefaultPassGroup
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CtrlRingRTL import CtrlRingRTL, mk_ring_pkt
from ..PyOCN.pymtl3_net.ocnlib.ifcs.positions import mk_ring_pos
from ...lib.cmd_type import *
from .CtrlPayloadRTL_test import packet_type, make_packet, expected_packet


@pytest.mark.parametrize("data_bits,addr_bits,has_reduce", [
  (32, 7, False),
  (32, 7, True),
  (64, 40, False),
])
def test_mixed_traffic(data_bits, addr_bits, has_reduce, cmdline_opts):
  count = 5
  Packet = packet_type(data_bits, addr_bits, tiles=count - 1, columns=2, rows=2)
  dut = config_model_with_cmdline_opts(
      CtrlRingRTL(Packet, mk_ring_pos(count), count, 1, has_reduce), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  commands = [CMD_CONFIG, CMD_CONFIG_PROLOGUE_FU,
              CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR, CMD_CONFIG_PROLOGUE_FU_CROSSBAR,
              CMD_CONST, CMD_COMPLETE, CMD_LEAF_COUNTER_COMPLETE,
              CMD_RECORD_PHI_ADDR, CMD_PAUSE, CMD_PRESERVE, CMD_RESUME]
  if has_reduce:
    commands += [CMD_GLOBAL_REDUCE_ADD, CMD_GLOBAL_REDUCE_MUL]
  sources = [[] for _ in range(count)]
  expected = defaultdict(deque)
  for src in range(count):
    for sequence, cmd in enumerate(commands):
      packet = make_packet(Packet, cmd, sequence)
      packet.src = Packet.get_field_type("src")(src)
      packet.dst = Packet.get_field_type("dst")((src + sequence % 3 + 1) % count)
      packet.vc_id = Packet.get_field_type("vc_id")(0)
      sources[src].append(packet)
      expected[src, int(packet.dst)].append(expected_packet(packet, has_reduce))
  sent = [0] * count
  received = 0
  total = sum(map(len, sources))
  stalled = False
  for cycle in range(1000):
    for src in range(count):
      available = sent[src] < len(sources[src])
      dut.recv[src].val @= available
      dut.recv[src].msg @= sources[src][sent[src]] if available else Packet()
      dut.send[src].rdy @= cycle >= 30 and (cycle + src) % 4 != 0
    dut.sim_eval_combinational()
    for src in range(count):
      if dut.recv[src].val:
        stalled |= not bool(dut.recv[src].rdy)
        if dut.recv[src].rdy:
          sent[src] += 1
    for dst in range(count):
      if dut.send[dst].val & dut.send[dst].rdy:
        actual = deepcopy(dut.send[dst].msg)
        # VC is ring-internal routing state and may change at the dateline.
        actual.vc_id = Packet.get_field_type("vc_id")(0)
        flow = int(actual.src), dst
        if not expected[flow] or actual != expected[flow].popleft():
          pytest.fail(f"Wrong destination, order, or packet fields at endpoint {dst}: {actual}")
        received += 1
    dut.sim_tick()
    if received == total:
      break
  if received != total or sum(sent) != total or not stalled:
    pytest.fail(f"Ring did not drain under backpressure: sent={sum(sent)}, received={received}/{total}, stalled={stalled}")


@pytest.mark.parametrize("has_reduce,expected_width", [(False, 147), (True, 182)])
def test_packet_width(has_reduce, expected_width):
  Packet = packet_type()
  if Packet.nbits != 189 or mk_ring_pkt(Packet, has_reduce).nbits != expected_width:
    pytest.fail("Default control-ring packet width does not match its field contract")

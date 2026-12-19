"""
==========================================================================
CtrlEgressRTL_test.py
==========================================================================
Credit conservation, bypass, VC ordering, and service under backpressure.
"""

from collections import deque
from copy import deepcopy

import pytest
from pymtl3 import Bits1, Bits32, DefaultPassGroup, mk_bitstruct
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CtrlEgressRTL import CtrlEgressRTL


Packet = mk_bitstruct("CtrlEgressTestPacket", {
  "vc_id": Bits1,
  "payload": Bits32,
})


def make_dut(vcs, cmdline_opts):
  dut = config_model_with_cmdline_opts(CtrlEgressRTL(Packet, vcs), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  return dut


def step(dut, packet, ready, expected, credits):
  dut.recv.en @= packet is not None
  dut.recv.msg @= packet if packet is not None else Packet()
  dut.send.rdy @= ready
  if packet is not None:
    vc = int(packet.vc_id)
    if credits[vc] == 0:
      pytest.fail(f"Test attempted to send without VC{vc} credit")
    credits[vc] -= 1
    expected[vc].append(deepcopy(packet))
  dut.sim_eval_combinational()
  accepted = None
  if dut.send.val & dut.send.rdy:
    accepted = deepcopy(dut.send.msg)
    vc = int(accepted.vc_id)
    if not expected[vc] or accepted != expected[vc].popleft():
      pytest.fail(f"Unexpected or reordered VC{vc} packet: {accepted}")
  for vc in range(2):
    returned = accepted is not None and int(accepted.vc_id) == vc
    if bool(dut.recv.yum[vc]) != returned:
      pytest.fail(f"VC{vc} credit did not match the accepted packet")
    credits[vc] += int(returned)
  dut.sim_tick()
  return accepted


@pytest.mark.parametrize("vcs", [(0,), (1,), (0, 1)])
def test_empty_bypass(vcs, cmdline_opts):
  dut = make_dut(vcs, cmdline_opts)
  expected = [deque(), deque()]
  credits = [2 if vc in vcs else 0 for vc in range(2)]
  for sequence in range(6):
    vc = vcs[sequence % len(vcs)]
    packet = Packet(vc, sequence + 1)
    accepted = step(dut, packet, True, expected, credits)
    if accepted != packet or credits[vc] != 2:
      pytest.fail("Empty bypass did not deliver and return credit in the same cycle")
  if step(dut, None, True, expected, credits) is not None:
    pytest.fail("Consumed bypass packet remained in storage")


@pytest.mark.parametrize("vcs", [(0,), (1,), (0, 1)])
def test_stall_and_drain(vcs, cmdline_opts):
  dut = make_dut(vcs, cmdline_opts)
  expected = [deque(), deque()]
  credits = [2 if vc in vcs else 0 for vc in range(2)]
  # Bypass first, then fill both slots to exercise pointer movement without a write.
  step(dut, Packet(vcs[0], 99), True, expected, credits)
  for sequence in range(2):
    for vc in vcs:
      step(dut, Packet(vc, 10 * vc + sequence), False, expected, credits)
  if any(credits):
    pytest.fail("Both entries of each reachable VC were not occupied")
  for _ in range(3):
    step(dut, None, False, expected, credits)
  for cycle in range(4 * len(vcs)):
    step(dut, None, cycle % 2 == 1, expected, credits)
  if any(expected) or any(credits[vc] != 2 for vc in vcs):
    pytest.fail("Stalled packets did not drain with all credits restored")


def test_periodic_ready_fairness(cmdline_opts):
  dut = make_dut((0, 1), cmdline_opts)
  expected = [deque(), deque()]
  credits = [2, 2]
  sequence = [0, 0]
  delivered = [0, 0]
  for cycle in range(80):
    packet = None
    vc = cycle % 2
    if credits[vc] == 0:
      vc = 1 - vc
    if credits[vc] > 0:
      packet = Packet(vc, sequence[vc])
      sequence[vc] += 1
    accepted = step(dut, packet, cycle >= 4 and cycle % 2 == 1, expected, credits)
    if accepted is not None:
      delivered[int(accepted.vc_id)] += 1
    if abs(delivered[0] - delivered[1]) > 1:
      pytest.fail(f"Periodic backpressure starved a continuously queued VC: {delivered}")
  if min(delivered) < 18:
    pytest.fail(f"Both VCs did not make progress: {delivered}")
  for _ in range(4):
    step(dut, None, True, expected, credits)
  if any(expected) or credits != [2, 2]:
    pytest.fail("Traffic did not drain with per-VC order and credits preserved")

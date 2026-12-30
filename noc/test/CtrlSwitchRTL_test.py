"""
=========================================================================
CtrlSwitchRTL_test.py
=========================================================================
Credit eligibility, bounded buffering, and transfer-based arbitration.
"""

import pytest
from pymtl3 import Bits1, Bits16, DefaultPassGroup, mk_bitstruct
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CtrlSwitchRTL import CtrlSwitchRTL


def test_credit_arbitration(cmdline_opts):
  Packet = mk_bitstruct("CtrlSwitchTestPacket", {"vc_id": Bits1, "data": Bits16})
  dut = config_model_with_cmdline_opts(
      CtrlSwitchRTL(Packet, 2, (0, 1)), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  sent = [0, 0]
  # Each VC starts with exactly two slots; requests remain asserted throughout.
  steps = [
    ((0, 0), 0),
    ((0, 0), 1),
    ((0, 0), 0),
    ((0, 0), 1),
    ((0, 0), None),
    ((0, 0), None),
    ((0, 0), None),
    # VC0 has priority but no credit; returning only VC1 credit must unblock it.
    ((0, 1), None),
    ((0, 0), 1),
    # Restoring both VCs must retain the priority from the last actual transfer.
    ((1, 1), None),
    # A send and return on VC0 cancel, preserving its remaining slot.
    ((1, 0), 0),
    ((0, 0), 1),
    ((0, 0), 0),
    ((0, 0), None),
    # The next winner is VC1 because VC0 made the last transfer before stalling.
    ((1, 1), None),
    ((0, 0), 1),
    ((0, 0), 0),
    ((0, 0), None),
  ]
  for cycle, (returned, winner) in enumerate(steps):
    packets = [Packet(vc, (vc + 1) * 0x1000 + sent[vc]) for vc in range(2)]
    for i in range(2):
      dut.recv[i].val @= 1
      dut.recv[i].msg @= packets[i]
      dut.send.yum[i] @= returned[i]
    dut.sim_eval_combinational()
    ready = [int(port.rdy) for port in dut.recv]
    if bool(dut.send.en) != (winner is not None) or ready != [int(i == winner) for i in range(2)]:
      pytest.fail(f"Cycle {cycle}: expected input {winner}, got en={int(dut.send.en)}, ready={ready}")
    if winner is not None:
      if dut.send.msg != packets[winner]:
        pytest.fail(f"Cycle {cycle}: expected {packets[winner]}, got {dut.send.msg}")
      sent[winner] += 1
    dut.sim_tick()

"""
=========================================================================
CtrlIngressRTL_test.py
=========================================================================
VC0 injection credits, stall recovery, and simultaneous send/return.
"""

import pytest
from pymtl3 import Bits1, Bits16, DefaultPassGroup, mk_bitstruct
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CtrlIngressRTL import CtrlIngressRTL


def test_injection(cmdline_opts):
  Packet = mk_bitstruct("CtrlIngressTestPacket", {"vc_id": Bits1, "data": Bits16})
  dut = config_model_with_cmdline_opts(CtrlIngressRTL(Packet), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  # (input valid, returned credit, transfer). The empty adapter has no latency;
  # an exhausted counter can use a returned credit only on the following cycle.
  steps = [
    (0, 0, 0),
    (1, 0, 1),
    (1, 0, 1),
    (1, 0, 0),
    (1, 1, 0),
    (1, 1, 1),
    (1, 0, 1),
    (1, 0, 0),
    (0, 1, 0),
    (0, 1, 0),
    (0, 0, 0),
    (1, 0, 1),
    (1, 0, 1),
    (1, 0, 0),
  ]
  sequence = 0
  for cycle, (valid, returned, transfer) in enumerate(steps):
    packet = Packet(0, sequence)
    dut.recv.val @= valid
    dut.recv.msg @= packet
    dut.send.yum[0] @= returned
    dut.send.yum[1] @= 0
    dut.sim_eval_combinational()
    if int(dut.recv.rdy) != transfer or int(dut.send.en) != transfer:
      pytest.fail(f"Cycle {cycle}: expected transfer={transfer}, got rdy={dut.recv.rdy}, en={dut.send.en}")
    if transfer and dut.send.msg != packet:
      pytest.fail(f"Cycle {cycle}: packet changed at injection")
    sequence += transfer
    dut.sim_tick()

  # Reset restores the local router's two available slots after exhaustion.
  dut.recv.val @= 0
  dut.sim_reset()
  dut.recv.val @= 1
  dut.sim_eval_combinational()
  if not dut.send.en:
    pytest.fail("Reset did not restore injection credits")

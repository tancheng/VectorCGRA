"""
==========================================================================
CrossbarRTL_prologue_test.py
==========================================================================
Prologue state and multicast backpressure tests for the tile crossbars.
"""

import random

import pytest
from pymtl3 import DefaultPassGroup
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CrossbarRTL import CrossbarRTL
from ...lib.messages import mk_ctrl, mk_data
from ...lib.opt_type import OPT_ADD, OPT_START


class CrossbarCheck:

  def __init__(self, num_inputs, cmdline_opts):
    self.num_inputs = num_inputs
    self.Data = mk_data(32, 1)
    self.Ctrl = mk_ctrl(4, 2, 4, 4, 8)
    self.dut = config_model_with_cmdline_opts(
        CrossbarRTL(self.Data, self.Ctrl, num_inputs, 8, 1, 16, 17, 4),
        cmdline_opts, [])
    self.dut.apply(DefaultPassGroup())
    self.dut.sim_reset()
    self.limits = [[0] * num_inputs for _ in range(17)]
    self.counts = [[0] * num_inputs for _ in range(17)]
    self.accepted = set()
    self.cycles = 0

  def cycle(self, addr, routes, valid=None, ready=None, active=1,
            opcode=OPT_ADD, done=0, clear=0, reset=0):
    dut = self.dut
    valid = [1] * self.num_inputs if valid is None else valid
    ready = [1] * 8 if ready is None else ready
    data = [self.Data((addr << 8) + i, (addr + i) % 2)
            for i in range(self.num_inputs)]
    dut.recv_opt.msg @= self.Ctrl(opcode)
    dut.recv_opt.val @= active
    dut.ctrl_addr_inport @= addr
    dut.compute_done @= done
    dut.clear @= clear
    dut.reset @= reset
    for row in range(17):
      for i in range(self.num_inputs):
        dut.prologue_count_inport[row][i] @= self.limits[row][i]
    for i in range(self.num_inputs):
      dut.recv_data[i].val @= valid[i]
      dut.recv_data[i].msg @= data[i]
    for j in range(8):
      dut.crossbar_outport[j] @= routes[j]
      dut.send_data[j].rdy @= ready[j]
    dut.sim_eval_combinational()

    # A prologued source contributes no token to this control step.
    mapped = {source - 1 for source in routes if source}
    pending = {i for i in mapped if self.counts[addr][i] < self.limits[addr][i]}
    targets = {j for j, source in enumerate(routes) if source and source - 1 not in pending}
    sources = {routes[j] - 1 for j in targets}
    enabled = bool(active and opcode != OPT_START)
    available = all(valid[i] for i in sources)
    sends = targets - self.accepted if enabled and available else set()
    complete = enabled and available and all(
        j in self.accepted or ready[j] or (done and j >= 4) for j in targets)
    expected_ready = [int(complete and i in sources) for i in range(self.num_inputs)]
    observed_ready = [int(port.rdy) for port in dut.recv_data]
    if int(dut.recv_opt.rdy) != int(complete) or observed_ready != expected_ready:
      pytest.fail(f"Cycle {self.cycles}: ctrl/input ready {int(dut.recv_opt.rdy)}, {observed_ready}; expected {int(complete)}, {expected_ready}")
    for j, port in enumerate(dut.send_data):
      expected = data[routes[j] - 1] if j in sends else self.Data()
      if int(port.val) != int(j in sends) or port.msg != expected:
        pytest.fail(f"Cycle {self.cycles}, output {j}: {int(port.val)}, {port.msg}; expected {int(j in sends)}, {expected}")

    if reset or clear:
      self.counts = [[0] * self.num_inputs for _ in range(17)]
      self.accepted = set()
    else:
      if complete:
        # Multiple destinations still represent a single use of each source.
        for i in pending:
          self.counts[addr][i] += 1
      if not enabled or complete:
        self.accepted = set()
      else:
        self.accepted.update(j for j in sends if ready[j])
    dut.sim_tick()
    self.cycles += 1
    return complete


@pytest.mark.parametrize("num_inputs", [8, 2])
def test_prologue_slots(num_inputs, cmdline_opts):
  check = CrossbarCheck(num_inputs, cmdline_opts)
  # Every control slot keeps independent history, including the last slot.
  check.limits = [[7] * num_inputs for _ in range(17)]
  for step in range(9):
    for addr in range(17):
      for source in range(1, num_inputs + 1):
        check.cycle(addr, [source] * 8,
                    valid=[int(step >= 7)] * num_inputs)

  # Updating limits does not reset history or wrap saturated counters.
  check.limits[16] = [0] * num_inputs
  check.cycle(16, [1] * 8)
  check.limits[16] = [7] * num_inputs
  check.cycle(16, [1] * 8)
  check.cycle(16, [1] * 8, clear=1)
  check.cycle(16, [1] * 8, active=0)
  check.cycle(16, [1] * 8, opcode=OPT_START)
  for _ in range(8):
    check.cycle(16, [1] * 8)
  check.cycle(16, [1] * 8, reset=1)
  check.cycle(16, [1] * 8)


@pytest.mark.parametrize("num_inputs", [8, 2])
def test_prologue_backpressure(num_inputs, cmdline_opts):
  check = CrossbarCheck(num_inputs, cmdline_opts)
  routes = [1, 1, 2, 2, 1, 2, 0, 0]
  check.limits[0][0] = 2
  # Input 0 is absent during prologue; the other multicast still must drain.
  for _ in range(2):
    for output in (0, 2, 3, 5):
      ready = [int(j == output) for j in range(8)]
      check.cycle(0, routes, valid=[0] + [1] * (num_inputs - 1), ready=ready)
  for output in (0, 1, 2, 3, 4, 5):
    check.cycle(0, routes, ready=[int(j == output) for j in range(8)])
  check.cycle(0, [0] * 4 + [1] * 4, ready=[0] * 8, done=1)
  check.cycle(0, [1] * 8, ready=[1] + [0] * 7)
  check.cycle(0, [1] * 8, ready=[0] * 8, clear=1)
  check.cycle(0, [1] * 8)

  # Keep each control step stable until retirement, with randomized stalls.
  rng = random.Random(94 + num_inputs)
  for transaction in range(80):
    addr = rng.randrange(17)
    routes = [rng.randrange(num_inputs + 1) for _ in range(8)]
    check.limits[addr] = [rng.randrange(8) for _ in range(num_inputs)]
    done = transaction % 5 == 0
    valid = [0] * num_inputs
    for stall in range(12):
      valid = [value or rng.randrange(2) for value in valid] if stall < 11 else [1] * num_inputs
      ready = [rng.randrange(2) for _ in range(8)] if stall < 11 else [1] * 8
      if check.cycle(addr, routes, valid=valid, ready=ready, done=done):
        break
    else:
      pytest.fail(f"Control step {transaction} did not retire")
    if transaction % 13 == 0:
      check.cycle(addr, routes, clear=1)

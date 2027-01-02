"""
==========================================================================
CompletionBarrier_test.py
==========================================================================
Tests for ControllerRTL's completion barrier (#396):
  1. Lagging store tile vs early RET tile:
     - Tile 0 (RET) and Tile 1 (store) are both configured with
       CMD_CONFIG_TOTAL_CTRL_COUNT > 0 and launched.
     - Tile 0 finishes early and sends CMD_COMPLETE on the ctrl ring while
       Tile 1 is still running its store.
     - Without the barrier (enable_completion_barrier=False), CMD_COMPLETE
       reaches the host immediately (before Tile 1's store commits).
     - With the barrier (enable_completion_barrier=True), Tile 0's early
       CMD_COMPLETE is absorbed; the single CMD_COMPLETE is emitted only
       after Tile 1 finishes AND mem_write_pending drops to 0.
  2. Unbounded (total_ctrl_steps == 0) RET-only kernel compatibility:
     - Even with enable_completion_barrier=True, a kernel that does not
       configure total_ctrl_steps > 0 still emits CMD_COMPLETE on RET
       without hanging.

Author : Cheng Tan
"""

import pytest
from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..ControllerRTL import ControllerRTL
from ...lib.cmd_type import (
  CMD_COMPLETE,
  CMD_CONFIG_TOTAL_CTRL_COUNT,
  CMD_LAUNCH,
)
from ...lib.messages import (
  mk_cgra_payload,
  mk_ctrl,
  mk_data,
  mk_inter_cgra_pkt,
  mk_intra_cgra_pkt,
)


def _mk_types():
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(6)
  CtrlType     = mk_ctrl()
  CtrlAddrType = mk_bits(3)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraPktType = mk_intra_cgra_pkt(2, 1, 4, PayloadType)
  InterPktType = mk_inter_cgra_pkt(2, 1, 4, 2, PayloadType)
  return DataType, DataAddrType, CtrlType, PayloadType, IntraPktType, InterPktType


def _build_controller(cmdline_opts, enable_completion_barrier):
  DataType, _, _, PayloadType, IntraPktType, InterPktType = _mk_types()
  addr_map = {0: [0, 31], 1: [32, 63]}
  id2d     = {0: (0, 0), 1: (1, 0)}
  dut = ControllerRTL(
    InterPktType, 1, 2, 4, addr_map, id2d,
    has_global_reduce = False,
    num_noc_vcs = 3,
    enable_completion_barrier = enable_completion_barrier,
  )
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  dut.cgra_id @= 1
  dut.mem_write_pending @= 0
  dut.send_to_im2col_engine_pkt.rdy @= 0
  dut.recv_from_im2col_pkt.val      @= 0
  dut.recv_from_im2col_pkt.msg      @= IntraPktType()
  dut.recv_from_tile_load_request_pkt.val  @= 0
  dut.recv_from_tile_load_request_pkt.msg  @= InterPktType()
  dut.recv_from_tile_load_response_pkt.val @= 0
  dut.recv_from_tile_load_response_pkt.msg @= InterPktType()
  dut.recv_from_tile_store_request_pkt.val @= 0
  dut.recv_from_tile_store_request_pkt.msg @= InterPktType()
  dut.send_to_sram_load_request_from_noc.rdy  @= 1
  dut.send_to_sram_store_request_from_noc.rdy @= 1
  dut.send_to_tile_load_response.rdy          @= 1
  dut.send_to_ctrl_ring_pkt.rdy               @= 1
  dut.recv_from_ctrl_ring_pkt.val             @= 0
  dut.recv_from_ctrl_ring_pkt.msg             @= IntraPktType()
  for v in range(3):
    dut.recv_from_inter_cgra_noc[v].val @= 0
    dut.recv_from_inter_cgra_noc[v].msg @= InterPktType()
    dut.send_to_inter_cgra_noc[v].rdy   @= 1
  return dut, DataType, PayloadType, IntraPktType, InterPktType


def _send_ctrl(dut, InterPktType, PayloadType, cmd, dst_tile, data):
  dut.recv_from_inter_cgra_noc[0].val @= 1
  dut.recv_from_inter_cgra_noc[0].msg @= InterPktType(
    0, 1, 0, 0, 1, 0, 4, dst_tile, 0, 0, 0,
    PayloadType(cmd, data, 0),
  )
  for _ in range(10):
    dut.sim_eval_combinational()
    if dut.recv_from_inter_cgra_noc[0].rdy:
      dut.sim_tick()
      dut.recv_from_inter_cgra_noc[0].val @= 0
      return
    dut.sim_tick()
  raise AssertionError("Ctrl packet not accepted")


def _send_ring_complete(dut, IntraPktType, PayloadType, src_tile):
  dut.recv_from_ctrl_ring_pkt.val @= 1
  dut.recv_from_ctrl_ring_pkt.msg @= IntraPktType(
    src_tile, 4, 1, 0, 1, 0, 0, 0, 0, 0,
    PayloadType(CMD_COMPLETE),
  )
  saw_noc_complete = False
  for _ in range(10):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc[0].val and \
       int(dut.send_to_inter_cgra_noc[0].msg.payload.cmd) == CMD_COMPLETE:
      saw_noc_complete = True
    if dut.recv_from_ctrl_ring_pkt.rdy:
      dut.sim_tick()
      dut.recv_from_ctrl_ring_pkt.val @= 0
      return saw_noc_complete
    dut.sim_tick()
  raise AssertionError("Ring CMD_COMPLETE not accepted")


@pytest.mark.parametrize("enable_barrier", [False, True])
def test_completion_barrier_lagging_store_tile(cmdline_opts, enable_barrier):
  """Tile 0 (RET) reports CMD_COMPLETE before Tile 1 (lagging store tile).
  Without the barrier, host sees CMD_COMPLETE early; with the barrier,
  Tile 0's completion is absorbed until Tile 1 completes AND mem_write_pending
  drops to 0."""
  dut, DataType, PayloadType, IntraPktType, InterPktType = _build_controller(
    cmdline_opts, enable_completion_barrier = enable_barrier
  )

  # Configure total_ctrl_steps > 0 and launch both Tile 0 and Tile 1.
  _send_ctrl(dut, InterPktType, PayloadType,
             CMD_CONFIG_TOTAL_CTRL_COUNT, 0, DataType(2, 1))
  _send_ctrl(dut, InterPktType, PayloadType,
             CMD_CONFIG_TOTAL_CTRL_COUNT, 1, DataType(8, 1))
  _send_ctrl(dut, InterPktType, PayloadType, CMD_LAUNCH, 0, DataType())
  _send_ctrl(dut, InterPktType, PayloadType, CMD_LAUNCH, 1, DataType())
  dut.sim_tick()

  # Tile 0 finishes early while Tile 1 is still executing its lagging store.
  early_complete = _send_ring_complete(dut, IntraPktType, PayloadType, src_tile = 0)
  for _ in range(3):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc[0].val and \
       int(dut.send_to_inter_cgra_noc[0].msg.payload.cmd) == CMD_COMPLETE:
      early_complete = True
    dut.sim_tick()

  if not enable_barrier:
    # Baseline (master) behavior: premature CMD_COMPLETE sent on Tile 0's RET.
    assert early_complete
    return

  # With barrier: Tile 0's early completion is absorbed (no premature COMPLETE).
  assert not early_complete, \
      "Barrier failed: premature CMD_COMPLETE emitted while Tile 1 still running"

  # Tile 1 finishes while its store is still pending in DataMemControllerRTL.
  dut.mem_write_pending @= 1
  dut.recv_from_ctrl_ring_pkt.val @= 1
  dut.recv_from_ctrl_ring_pkt.msg @= IntraPktType(
    1, 4, 1, 0, 1, 0, 0, 0, 0, 0,
    PayloadType(CMD_COMPLETE),
  )
  for _ in range(4):
    dut.sim_eval_combinational()
    assert not dut.send_to_inter_cgra_noc[0].val, \
        "CMD_COMPLETE must still wait for mem_write_pending == 0"
    dut.sim_tick()

  # Store commits (mem_write_pending drops to 0) -> single CMD_COMPLETE emitted.
  dut.mem_write_pending @= 0
  final_complete = False
  for _ in range(10):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc[0].val and \
       int(dut.send_to_inter_cgra_noc[0].msg.payload.cmd) == CMD_COMPLETE:
      final_complete = True
    if dut.recv_from_ctrl_ring_pkt.val and dut.recv_from_ctrl_ring_pkt.rdy:
      dut.sim_tick()
      dut.recv_from_ctrl_ring_pkt.val @= 0
      continue
    dut.sim_tick()
    if final_complete:
      break
  assert final_complete, "Barrier never emitted final CMD_COMPLETE"


def test_completion_barrier_unbounded_ret_kernel_does_not_hang(cmdline_opts):
  """When total_ctrl_steps == 0 (unbounded RET-only kernel), enabling the
  barrier does not hang: RET's CMD_COMPLETE passes straight through."""
  dut, DataType, PayloadType, IntraPktType, InterPktType = _build_controller(
    cmdline_opts, enable_completion_barrier = True
  )

  # Launch Tile 0 and Tile 1 with total_ctrl_steps == 0 (never configured > 0).
  _send_ctrl(dut, InterPktType, PayloadType, CMD_LAUNCH, 0, DataType())
  _send_ctrl(dut, InterPktType, PayloadType, CMD_LAUNCH, 1, DataType())
  dut.sim_tick()

  got_complete = _send_ring_complete(dut, IntraPktType, PayloadType, src_tile = 0)
  for _ in range(5):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc[0].val and \
       int(dut.send_to_inter_cgra_noc[0].msg.payload.cmd) == CMD_COMPLETE:
      got_complete = True
    dut.sim_tick()
  assert got_complete, "Unbounded RET-only kernel hung under completion barrier"

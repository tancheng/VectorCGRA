"""
==========================================================================
NoCAccelEpoch_test.py
==========================================================================
Tests for job identity / epoch tagging on NoCAccelWrapperRTL (#383):
  - CMD_LAUNCH latches a 7-bit job_epoch from opaque[0:7].
  - Outbound CMD_LOAD_REQUEST, CMD_STORE_REQUEST, and CMD_COMPLETE stamp
    job_epoch in opaque[0:7] (while CMD_STORE_REQUEST keeps bit 7 set for
    CMD_STORE_ACK).
  - Stale CMD_LOAD_RESPONSE packets from a previous epoch (e.g. after
    partial reset) are silently dropped and never delivered to the
    accelerator.
  - Stale CMD_STORE_ACK packets from a previous epoch are silently dropped
    and never decrement pending_stores or prematurely release CMD_COMPLETE.

Author : Cheng Tan
"""

from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..NoCAccelWrapperRTL import NoCAccelWrapperRTL
from ...lib.cmd_type import (
  CMD_COMPLETE,
  CMD_LAUNCH,
  CMD_LOAD_REQUEST,
  CMD_LOAD_RESPONSE,
  CMD_STORE_ACK,
  CMD_STORE_REQUEST,
  STORE_ACK_OPAQUE_BIT,
)
from ...lib.messages import (
  mk_accel_mem_wr_req,
  mk_cgra_payload,
  mk_ctrl,
  mk_data,
  mk_inter_cgra_pkt,
)

STORE_ACK_OPQ = 1 << STORE_ACK_OPAQUE_BIT


def _mk_types():
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType     = mk_ctrl()
  CtrlAddrType = mk_bits(3)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(2, 2, 4, 2, PayloadType)
  return DataType, DataAddrType, CtrlType, PayloadType, PktType


def test_noc_accel_epoch_tag_and_stale_response_drop(cmdline_opts):
  DataType, DataAddrType, CtrlType, PayloadType, PktType = _mk_types()
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  addr_map = {0: [0, 31], 1: [32, 63], 2: [64, 95], 3: [96, 127]}
  id2d     = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  dut = NoCAccelWrapperRTL(PktType, 2, 2, addr_map, id2d, num_noc_vcs = 3)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  dut.node_id              @= 3
  dut.send_cfg_write.rdy   @= 1
  dut.send_launch.rdy      @= 1
  dut.send_mem_rd_resp.rdy @= 1
  dut.recv_mem_rd_req.val  @= 0
  dut.recv_mem_wr_req.val  @= 0
  dut.recv_done.val        @= 0
  for v in range(3):
    dut.recv_from_inter_cgra_noc[v].val @= 0
    dut.send_to_inter_cgra_noc[v].rdy   @= 1

  # 1. Host launches job with epoch = 7 on VC0 (Ctrl).
  EPOCH = 7
  STALE_EPOCH = 3
  dut.recv_from_inter_cgra_noc[0].val @= 1
  dut.recv_from_inter_cgra_noc[0].msg @= PktType(
    0, 3, 0, 0, 1, 1, 0, 0, 0, EPOCH, 0,
    PayloadType(CMD_LAUNCH, DataType(), 0, CtrlType(), 0, 0),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[0].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[0].val @= 0

  # Wait for launch handshake into accelerator.
  saw_launch = False
  for _ in range(5):
    dut.sim_eval_combinational()
    if dut.send_launch.val:
      saw_launch = True
    dut.sim_tick()
    if saw_launch:
      break
  assert saw_launch

  # 2. Accelerator issues 1 remote load + 1 remote store -> verify both
  # carry EPOCH in opaque[0:7].
  dut.recv_mem_rd_req.val @= 1
  dut.recv_mem_rd_req.msg @= DataAddrType(5)
  dut.recv_mem_wr_req.val @= 1
  dut.recv_mem_wr_req.msg @= AccelMemWrType(40, DataType(0x1234, 1))
  dut.sim_eval_combinational()
  assert dut.recv_mem_rd_req.rdy == 1
  assert dut.recv_mem_wr_req.rdy == 1
  dut.sim_tick()
  dut.recv_mem_rd_req.val @= 0
  dut.recv_mem_wr_req.val @= 0

  req_pkts = []
  for _ in range(10):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc[1].val:
      m = dut.send_to_inter_cgra_noc[1].msg
      req_pkts.append((int(m.payload.cmd), int(m.opaque)))
    dut.sim_tick()
    if len(req_pkts) == 2:
      break
  assert (CMD_LOAD_REQUEST, EPOCH) in req_pkts
  assert (CMD_STORE_REQUEST, STORE_ACK_OPQ | EPOCH) in req_pkts

  # 3. Inject a STALE CMD_LOAD_RESPONSE (epoch = 3) on VC2 -> must be
  # drained silently and NOT forwarded to send_mem_rd_resp.
  dut.recv_from_inter_cgra_noc[2].val @= 1
  dut.recv_from_inter_cgra_noc[2].msg @= PktType(
    0, 3, 0, 0, 1, 1, 0, 0, 0, STALE_EPOCH, 2,
    PayloadType(CMD_LOAD_RESPONSE, DataType(0xBAD0, 1), 5, CtrlType(), 0, 0),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[2].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[2].val @= 0

  for _ in range(4):
    dut.sim_eval_combinational()
    assert not dut.send_mem_rd_resp.val, \
        "Stale-epoch CMD_LOAD_RESPONSE leaked to accelerator!"
    dut.sim_tick()

  # 4. Inject a MATCHING CMD_LOAD_RESPONSE (epoch = 7) -> delivered!
  dut.recv_from_inter_cgra_noc[2].val @= 1
  dut.recv_from_inter_cgra_noc[2].msg @= PktType(
    0, 3, 0, 0, 1, 1, 0, 0, 0, EPOCH, 2,
    PayloadType(CMD_LOAD_RESPONSE, DataType(0x600D, 1), 5, CtrlType(), 0, 0),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[2].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[2].val @= 0

  got_rd = None
  for _ in range(5):
    dut.sim_eval_combinational()
    if dut.send_mem_rd_resp.val:
      got_rd = int(dut.send_mem_rd_resp.msg.data.payload)
    dut.sim_tick()
    if got_rd is not None:
      break
  assert got_rd == 0x600D

  # 5. Accelerator signals done while store is still unacked. Inject a
  # STALE CMD_STORE_ACK (epoch = 3) -> must NOT release CMD_COMPLETE!
  dut.recv_done.val @= 1
  dut.recv_done.msg @= b1(1)
  dut.sim_eval_combinational()
  assert dut.recv_done.rdy == 1
  dut.sim_tick()
  dut.recv_done.val @= 0

  dut.recv_from_inter_cgra_noc[2].val @= 1
  dut.recv_from_inter_cgra_noc[2].msg @= PktType(
    1, 3, 1, 0, 1, 1, 0, 0, 0, STORE_ACK_OPQ | STALE_EPOCH, 2,
    PayloadType(CMD_STORE_ACK, DataType(), 40, CtrlType(), 0, 0),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[2].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[2].val @= 0

  for _ in range(5):
    dut.sim_eval_combinational()
    assert not dut.send_to_inter_cgra_noc[0].val, \
        "Stale-epoch CMD_STORE_ACK prematurely released CMD_COMPLETE!"
    dut.sim_tick()

  # 6. Inject MATCHING CMD_STORE_ACK (epoch = 7) -> CMD_COMPLETE is
  # emitted on VC0 with opaque == EPOCH!
  dut.recv_from_inter_cgra_noc[2].val @= 1
  dut.recv_from_inter_cgra_noc[2].msg @= PktType(
    1, 3, 1, 0, 1, 1, 0, 0, 0, STORE_ACK_OPQ | EPOCH, 2,
    PayloadType(CMD_STORE_ACK, DataType(), 40, CtrlType(), 0, 0),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[2].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[2].val @= 0

  got_complete = None
  for _ in range(8):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc[0].val:
      m = dut.send_to_inter_cgra_noc[0].msg
      got_complete = (int(m.payload.cmd), int(m.opaque))
    dut.sim_tick()
    if got_complete is not None:
      break
  assert got_complete == (CMD_COMPLETE, EPOCH), \
      f"Expected (CMD_COMPLETE, {EPOCH}), got {got_complete}"

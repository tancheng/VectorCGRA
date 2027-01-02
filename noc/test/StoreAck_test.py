"""
==========================================================================
StoreAck_test.py
==========================================================================
End-to-end tests for fabric-wide store acknowledgement (#382):
  1. Delayed destination bank: a CGRA controller issues a remote store to
     another CGRA's SPM whose store port is backpressured. CMD_COMPLETE is
     held until the bank commits the write and returns CMD_STORE_ACK, so a
     CPU read right after CMD_COMPLETE always observes the new value.
  2. Memory-home accelerator destination: remote store from an accelerator
     to a memory-home accelerator returns CMD_STORE_ACK on Resp VC and
     gates CMD_COMPLETE.
  3. Host preload store (opaque[STORE_ACK_OPAQUE_BIT] == 0): commits to
     SPM without generating CMD_STORE_ACK traffic.

Author : Cheng Tan
"""

import pytest
from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from pymtl3_net.meshnet import MeshNetworkCreditRTL
from pymtl3_net.ocnlib.ifcs.positions import mk_mesh_pos

from ...controller.ControllerRTL import ControllerRTL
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
  mk_intra_cgra_pkt,
)
from ...mem.data.DataMemControllerRTL import DataMemControllerRTL
from ...multi_cgra.NoCAccelWrapperRTL import NoCAccelWrapperRTL
from ..NoCHostBridgeRTL import NoCHostBridgeRTL


STORE_ACK_OPQ = 1 << STORE_ACK_OPAQUE_BIT


def _mk_types(rows = 1, cols = 3, num_tiles = 4, num_rd_tiles = 2,
              mem_global = 64):
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(mem_global))
  CtrlType     = mk_ctrl()
  CtrlAddrType = mk_bits(3)
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraPktType = mk_intra_cgra_pkt(cols, rows, num_tiles, PayloadType)
  InterPktType = mk_inter_cgra_pkt(cols, rows, num_tiles, num_rd_tiles,
                                   PayloadType)
  return DataType, DataAddrType, CtrlType, PayloadType, IntraPktType, InterPktType


class DelayedBankStoreAckHarness(Component):
  """1x3 3-VC mesh:
     - Node 0: NoCHostBridgeRTL (CPU)
     - Node 1: ControllerRTL (producer CGRA)
     - Node 2: ControllerRTL + DataMemControllerRTL (destination CGRA)
     The store path between Node 2's controller and its DataMemControllerRTL
     is gated by `s.stall_dst_store` so the test can backpressure
     `send_to_sram_store_request_from_noc` for an arbitrary number of cycles.
  """

  def construct(s, InterPktType, IntraPktType, num_tiles = 4,
                mem_global = 64, per_bank = 16, num_banks = 2):
    rows, cols = 1, 3
    addr_map = {1: [0, 31], 2: [32, 63]}
    id2d     = {0: (0, 0), 1: (1, 0), 2: (2, 0)}
    num_vcs  = 3
    AddrType = mk_bits(clog2(mem_global))

    s.stall_dst_store = InPort(b1)
    s.recv_from_cpu_pkt = RecvIfcRTL(IntraPktType)
    s.send_to_cpu_pkt   = SendIfcRTL(IntraPktType)
    s.ctrl1_store_req   = RecvIfcRTL(InterPktType)
    s.ctrl1_ring_in     = RecvIfcRTL(IntraPktType)

    MeshPos = mk_mesh_pos(cols, rows)
    s.mesh = MeshNetworkCreditRTL(InterPktType, MeshPos, cols, rows,
                                  vc = num_vcs, credit_line = 2)

    s.host = NoCHostBridgeRTL(InterPktType, rows, cols, num_tiles,
                              addr_map, id2d, num_noc_vcs = num_vcs)
    s.host.node_id           //= 0
    s.host.recv_from_cpu_pkt //= s.recv_from_cpu_pkt
    s.host.send_to_cpu_pkt   //= s.send_to_cpu_pkt

    s.ctrl1 = ControllerRTL(InterPktType, rows, cols, num_tiles,
                            addr_map, id2d, has_global_reduce = False,
                            num_noc_vcs = num_vcs)
    s.ctrl1.cgra_id           //= 1
    s.ctrl1.mem_write_pending //= 0
    s.ctrl1.recv_from_tile_store_request_pkt //= s.ctrl1_store_req
    s.ctrl1.recv_from_ctrl_ring_pkt          //= s.ctrl1_ring_in
    s.ctrl1.send_to_im2col_engine_pkt.rdy //= 0
    s.ctrl1.recv_from_im2col_pkt.val      //= 0
    s.ctrl1.recv_from_im2col_pkt.msg      //= IntraPktType()
    s.ctrl1.recv_from_tile_load_request_pkt.val  //= 0
    s.ctrl1.recv_from_tile_load_request_pkt.msg  //= InterPktType()
    s.ctrl1.recv_from_tile_load_response_pkt.val //= 0
    s.ctrl1.recv_from_tile_load_response_pkt.msg //= InterPktType()
    s.ctrl1.send_to_sram_load_request_from_noc.rdy  //= 1
    s.ctrl1.send_to_sram_store_request_from_noc.rdy //= 1
    s.ctrl1.send_to_tile_load_response.rdy          //= 1
    s.ctrl1.send_to_ctrl_ring_pkt.rdy               //= 1

    s.ctrl2 = ControllerRTL(InterPktType, rows, cols, num_tiles,
                            addr_map, id2d, has_global_reduce = False,
                            num_noc_vcs = num_vcs)
    s.ctrl2.cgra_id //= 2
    s.ctrl2.send_to_im2col_engine_pkt.rdy //= 0
    s.ctrl2.recv_from_im2col_pkt.val      //= 0
    s.ctrl2.recv_from_im2col_pkt.msg      //= IntraPktType()
    s.ctrl2.send_to_ctrl_ring_pkt.rdy     //= 1
    s.ctrl2.recv_from_ctrl_ring_pkt.val   //= 0
    s.ctrl2.recv_from_ctrl_ring_pkt.msg   //= IntraPktType()

    s.dmem2 = DataMemControllerRTL(
      InterPktType, mem_global, per_bank, num_banks,
      num_rd_tiles = 2, num_wr_tiles = 2,
      multi_cgra_rows = rows, multi_cgra_columns = cols,
      num_tiles = num_tiles, mem_access_is_combinational = False,
      idTo2d_map = id2d,
    )
    s.dmem2.cgra_id       //= 2
    s.dmem2.address_lower //= AddrType(32)
    s.dmem2.address_upper //= AddrType(63)
    s.ctrl2.mem_write_pending //= s.dmem2.write_pending
    for i in range(2):
      s.dmem2.recv_raddr[i].val //= 0
      s.dmem2.recv_raddr[i].msg //= AddrType(0)
      s.dmem2.recv_waddr[i].val //= 0
      s.dmem2.recv_waddr[i].msg //= AddrType(0)
      s.dmem2.recv_wdata[i].val //= 0
      s.dmem2.recv_wdata[i].msg //= InterPktType.get_field_type('payload').get_field_type('data')()
      s.dmem2.send_rdata[i].rdy //= 1

    s.dmem2.recv_from_noc_load_request      //= s.ctrl2.send_to_sram_load_request_from_noc
    s.dmem2.recv_from_noc_load_response_pkt //= s.ctrl2.send_to_tile_load_response
    s.dmem2.send_to_noc_load_request_pkt    //= s.ctrl2.recv_from_tile_load_request_pkt
    s.dmem2.send_to_noc_load_response_pkt   //= s.ctrl2.recv_from_tile_load_response_pkt
    s.dmem2.send_to_noc_store_pkt           //= s.ctrl2.recv_from_tile_store_request_pkt

    # Gate Node 2's store path with `s.stall_dst_store` to simulate a
    # backpressured destination bank.
    s.dmem2.recv_from_noc_store_request.msg //= s.ctrl2.send_to_sram_store_request_from_noc.msg

    @update
    def up_stall_store():
      s.dmem2.recv_from_noc_store_request.val @= (
        s.ctrl2.send_to_sram_store_request_from_noc.val & ~s.stall_dst_store
      )
      s.ctrl2.send_to_sram_store_request_from_noc.rdy @= (
        s.dmem2.recv_from_noc_store_request.rdy & ~s.stall_dst_store
      )

    for v in range(num_vcs):
      s.mesh.send[0][v] //= s.host.recv_from_inter_cgra_noc[v]
      s.mesh.recv[0][v] //= s.host.send_to_inter_cgra_noc[v]
      s.mesh.send[1][v] //= s.ctrl1.recv_from_inter_cgra_noc[v]
      s.mesh.recv[1][v] //= s.ctrl1.send_to_inter_cgra_noc[v]
      s.mesh.send[2][v] //= s.ctrl2.recv_from_inter_cgra_noc[v]
      s.mesh.recv[2][v] //= s.ctrl2.send_to_inter_cgra_noc[v]


def test_store_ack_delayed_dest_bank_cgra_e2e(cmdline_opts):
  """#382 acceptance test: backpressure destination bank store port for 12
  cycles, verify Node 1 holds CMD_COMPLETE until CMD_STORE_ACK returns, and
  CPU load after CMD_COMPLETE reads the newly committed value."""
  DataType, AddrType, CtrlType, PayloadType, IntraPktType, InterPktType = _mk_types()

  th = DelayedBankStoreAckHarness(InterPktType, IntraPktType)
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = [])
  th.elaborate()
  th.apply(DefaultPassGroup())
  th.sim_reset()

  # Default tie-offs for manually driven ports.
  th.recv_from_cpu_pkt.val @= 0
  th.recv_from_cpu_pkt.msg @= IntraPktType()
  th.send_to_cpu_pkt.rdy   @= 1
  th.ctrl1_store_req.val   @= 0
  th.ctrl1_store_req.msg   @= InterPktType()
  th.ctrl1_ring_in.val     @= 0
  th.ctrl1_ring_in.msg     @= IntraPktType()
  th.stall_dst_store       @= 0

  # Step 1: Host preloads addr 40 (on Node 2) with stale value 0x1111
  # (opaque=0 -> no CMD_STORE_ACK emitted) and launches Node 1.
  def send_host(pkt):
    th.recv_from_cpu_pkt.val @= 1
    th.recv_from_cpu_pkt.msg @= pkt
    for _ in range(20):
      th.sim_eval_combinational()
      if th.recv_from_cpu_pkt.rdy:
        th.sim_tick()
        th.recv_from_cpu_pkt.val @= 0
        return
      th.sim_tick()
    raise AssertionError("Host packet not accepted")

  send_host(IntraPktType(0, 0, 0, 2, 0, 0, 2, 0, 0, 0,
                         PayloadType(CMD_STORE_REQUEST, DataType(0x1111, 1), 40)))
  send_host(IntraPktType(0, 0, 0, 1, 0, 0, 1, 0, 0, 0,
                         PayloadType(CMD_LAUNCH, DataType(), 0)))
  for _ in range(10):
    th.sim_eval_combinational()
    # Host preload store must not return anything to CPU.
    assert not th.send_to_cpu_pkt.val
    th.sim_tick()

  # Step 2: Backpressure Node 2's store port, then have Node 1 issue a
  # remote store (0xCAFE -> addr 40, opaque[7]=1) followed immediately by
  # CMD_COMPLETE on its ctrl ring.
  th.stall_dst_store @= 1

  th.ctrl1_store_req.val @= 1
  th.ctrl1_store_req.msg @= InterPktType(
    1, 2, 1, 0, 2, 0, 0, 0, 0, STORE_ACK_OPQ, 0,
    PayloadType(CMD_STORE_REQUEST, DataType(0xCAFE, 1), 40),
  )
  th.sim_eval_combinational()
  assert th.ctrl1_store_req.rdy == 1
  th.sim_tick()
  th.ctrl1_store_req.val @= 0

  # Offer CMD_COMPLETE from Node 1's ctrl ring while Node 2's bank is stalled.
  th.ctrl1_ring_in.val @= 1
  th.ctrl1_ring_in.msg @= IntraPktType(
    0, 0, 1, 0, 1, 0, 0, 0, 0, 0,
    PayloadType(CMD_COMPLETE, DataType(), 0),
  )

  # Hold backpressure for 12 cycles: CMD_COMPLETE must NOT reach host!
  for _ in range(12):
    th.sim_eval_combinational()
    assert not th.send_to_cpu_pkt.val, \
        "CMD_COMPLETE arrived at host while destination bank store was still stalled!"
    th.sim_tick()

  # Step 3: Release destination bank backpressure. Store commits, returns
  # CMD_STORE_ACK on Resp VC, Node 1 releases CMD_COMPLETE to host.
  th.stall_dst_store @= 0
  saw_complete = False
  for _ in range(30):
    th.sim_eval_combinational()
    if th.ctrl1_ring_in.val and th.ctrl1_ring_in.rdy:
      th.sim_tick()
      th.ctrl1_ring_in.val @= 0
      continue
    if th.send_to_cpu_pkt.val:
      assert int(th.send_to_cpu_pkt.msg.payload.cmd) == CMD_COMPLETE
      saw_complete = True
      th.sim_tick()
      break
    th.sim_tick()
  assert saw_complete, "Host never received CMD_COMPLETE after store committed"

  # Step 4: Immediately after CMD_COMPLETE, CPU loads addr 40 from Node 2
  # and MUST observe 0xCAFE (not stale 0x1111).
  send_host(IntraPktType(0, 0, 0, 2, 0, 0, 2, 0, 0, 0,
                         PayloadType(CMD_LOAD_REQUEST, DataType(), 40)))
  got_data = None
  for _ in range(30):
    th.sim_eval_combinational()
    if th.send_to_cpu_pkt.val:
      assert int(th.send_to_cpu_pkt.msg.payload.cmd) == CMD_LOAD_RESPONSE
      got_data = int(th.send_to_cpu_pkt.msg.payload.data.payload)
      th.sim_tick()
      break
    th.sim_tick()
  assert got_data == 0xCAFE, f"Expected 0xCAFE after CMD_COMPLETE, got {hex(got_data or 0)}"


def test_store_ack_mem_home_accel_destination(cmdline_opts):
  """Remote store to a memory-home NoCAccelWrapperRTL returns CMD_STORE_ACK
  when opaque[7]==1, and emits no ack when opaque[7]==0 (host preload)."""
  DataType, AddrType, CtrlType, PayloadType, _, InterPktType = _mk_types(
    rows = 1, cols = 2, num_tiles = 4, num_rd_tiles = 2, mem_global = 32
  )
  addr_map = {0: [0, 15], 1: [16, 31]}
  id2d     = {0: (0, 0), 1: (1, 0)}

  dut = NoCAccelWrapperRTL(
    InterPktType, 1, 2, addr_map, id2d,
    num_noc_vcs = 3, local_spm_words = 16,
  )
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  dut.node_id       @= 1
  dut.address_lower @= 16
  dut.address_upper @= 31
  dut.send_cfg_write.rdy   @= 1
  dut.send_launch.rdy      @= 1
  dut.send_mem_rd_resp.rdy @= 1
  dut.recv_mem_rd_req.val  @= 0
  dut.recv_mem_wr_req.val  @= 0
  dut.recv_done.val        @= 0
  for v in range(3):
    dut.recv_from_inter_cgra_noc[v].val @= 0
    dut.send_to_inter_cgra_noc[v].rdy   @= 1

  # 1. Host preload store (opaque=0) to addr 20: commits, NO ack on VC2.
  dut.recv_from_inter_cgra_noc[1].val @= 1
  dut.recv_from_inter_cgra_noc[1].msg @= InterPktType(
    0, 1, 0, 0, 1, 0, 4, 0, 0, 0, 1,
    PayloadType(CMD_STORE_REQUEST, DataType(0xAAAA, 1), 20),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[1].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[1].val @= 0

  for _ in range(5):
    dut.sim_eval_combinational()
    assert not dut.send_to_inter_cgra_noc[2].val, \
        "Unacked host preload store must not emit CMD_STORE_ACK"
    dut.sim_tick()

  # 2. Producer store (opaque=STORE_ACK_OPQ | 0x2A) to addr 20: commits and
  # returns CMD_STORE_ACK on VC2 echoing opaque.
  opq = STORE_ACK_OPQ | 0x2A
  dut.recv_from_inter_cgra_noc[1].val @= 1
  dut.recv_from_inter_cgra_noc[1].msg @= InterPktType(
    0, 1, 0, 0, 1, 0, 0, 0, 0, opq, 1,
    PayloadType(CMD_STORE_REQUEST, DataType(0xBEEF, 1), 20),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[1].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[1].val @= 0

  saw_ack = False
  for _ in range(10):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc[2].val:
      msg = dut.send_to_inter_cgra_noc[2].msg
      assert int(msg.payload.cmd) == CMD_STORE_ACK
      assert int(msg.dst) == 0
      assert int(msg.opaque) == opq
      saw_ack = True
      dut.sim_tick()
      break
    dut.sim_tick()
  assert saw_ack, "Memory-home accelerator did not return CMD_STORE_ACK"

  # 3. Load addr 20 confirms 0xBEEF is in the SPM.
  dut.recv_from_inter_cgra_noc[1].val @= 1
  dut.recv_from_inter_cgra_noc[1].msg @= InterPktType(
    0, 1, 0, 0, 1, 0, 4, 0, 0, 0, 1,
    PayloadType(CMD_LOAD_REQUEST, DataType(), 20),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[1].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[1].val @= 0

  got = None
  for _ in range(10):
    dut.sim_eval_combinational()
    if dut.send_to_inter_cgra_noc[2].val:
      msg = dut.send_to_inter_cgra_noc[2].msg
      assert int(msg.payload.cmd) == CMD_LOAD_RESPONSE
      got = int(msg.payload.data.payload)
      dut.sim_tick()
      break
    dut.sim_tick()
  assert got == 0xBEEF


def test_store_ack_backpressure_at_max_pending(cmdline_opts):
  """After 255 unacked remote stores, recv_mem_wr_req.rdy drops to 0 so the
  8-bit pending_stores counter can never wrap around to 0; once a single
  CMD_STORE_ACK returns, the 256th store is accepted."""
  DataType, AddrType, CtrlType, PayloadType, _, InterPktType = _mk_types(
    rows = 1, cols = 2, num_tiles = 4, num_rd_tiles = 2, mem_global = 32
  )
  AccelMemWrType = mk_accel_mem_wr_req(AddrType, DataType)
  addr_map = {0: [0, 15]}
  id2d     = {0: (0, 0), 1: (1, 0)}

  dut = NoCAccelWrapperRTL(InterPktType, 1, 2, addr_map, id2d, num_noc_vcs = 3)
  dut = config_model_with_cmdline_opts(dut, cmdline_opts, duts = [])
  dut.elaborate()
  dut.apply(DefaultPassGroup())
  dut.sim_reset()

  dut.node_id              @= 1
  dut.send_cfg_write.rdy   @= 1
  dut.send_launch.rdy      @= 1
  dut.send_mem_rd_resp.rdy @= 1
  dut.recv_mem_rd_req.val  @= 0
  dut.recv_done.val        @= 0
  for v in range(3):
    dut.recv_from_inter_cgra_noc[v].val @= 0
    dut.send_to_inter_cgra_noc[v].rdy   @= 1

  # Issue 255 unacked remote stores back-to-back.
  for i in range(255):
    dut.recv_mem_wr_req.val @= 1
    dut.recv_mem_wr_req.msg @= AccelMemWrType(i % 16, DataType(i, 1))
    dut.sim_eval_combinational()
    assert dut.recv_mem_wr_req.rdy == 1, f"Store {i} unexpectedly stalled"
    dut.sim_tick()

  # At 255 in-flight stores, the 256th must be backpressured (no wraparound!).
  dut.recv_mem_wr_req.val @= 1
  dut.recv_mem_wr_req.msg @= AccelMemWrType(0, DataType(999, 1))
  dut.sim_eval_combinational()
  assert dut.recv_mem_wr_req.rdy == 0, \
      "Expected backpressure at 255 pending stores to prevent 8-bit wraparound"
  dut.sim_tick()

  # Return 1 CMD_STORE_ACK on VC2 -> slot frees up and 256th store is accepted.
  dut.recv_from_inter_cgra_noc[2].val @= 1
  dut.recv_from_inter_cgra_noc[2].msg @= InterPktType(
    0, 1, 0, 0, 1, 0, 0, 0, 0, STORE_ACK_OPQ, 2,
    PayloadType(CMD_STORE_ACK, DataType(), 0),
  )
  dut.sim_eval_combinational()
  assert dut.recv_from_inter_cgra_noc[2].rdy == 1
  dut.sim_tick()
  dut.recv_from_inter_cgra_noc[2].val @= 0

  accepted = False
  for _ in range(5):
    dut.sim_eval_combinational()
    if dut.recv_mem_wr_req.rdy:
      accepted = True
      dut.sim_tick()
      break
    dut.sim_tick()
  assert accepted, "256th store was not accepted after a CMD_STORE_ACK returned"


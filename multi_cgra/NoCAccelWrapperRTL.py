"""
=========================================================================
NoCAccelWrapperRTL.py
=========================================================================
Reusable NoC shell (Network Interface) that adapts any NoC-agnostic
accelerator RTL to the Multi-CGRA inter-CGRA NoC (`InterCgraPktType`).

Inbound (NoC -> Accelerator, separated control & response queues to
prevent head-of-line blocking when an accelerator is busy):
  - CMD_CONFIG          -> send_cfg_write (reg_addr=data_addr, data=data)
  - CMD_LAUNCH          -> send_launch (b1(1))
  CMD_CONFIG / CMD_LAUNCH are the same opcodes CGRA nodes use; the payload
  meaning is defined by the destination node (see lib/cmd_type.py). On an
  accelerator node, CMD_CONFIG carries a CSR write rather than a ctrl word.
  - CMD_LOAD_RESPONSE   -> send_mem_rd_resp (addr=data_addr, data=data)

Outbound (Accelerator -> NoC, arbitrated via XbarRTL):
  - recv_mem_rd_req (addr)        -> CMD_LOAD_REQUEST  (VC 1, addr-routed)
  - recv_mem_wr_req (addr, data)  -> CMD_STORE_REQUEST (VC 1, addr-routed)
  - recv_done (b1)                -> CMD_COMPLETE      (VC 0, to CPU node;
                                     held while wr_req_q has pending stores)

Accelerator-side contract:
  Every recv_mem_wr_req handshake belonging to a job must occur no later
  than that job's recv_done handshake (the same cycle is allowed). A store
  handed off after done is outside the job and may trail CMD_COMPLETE.

CMD_COMPLETE semantics ("injection complete", same as CGRA tiles):
  CMD_COMPLETE is emitted only after every store accepted at
  recv_mem_wr_req has left this node's NoC egress port. It does NOT
  guarantee that the destination DataMemControllerRTL has committed the
  store to its SPM bank: the fabric has no store acknowledgement today,
  and CGRA tiles issuing remote stores provide the same (injection-level)
  guarantee for their own CMD_COMPLETE. A host that must observe the
  results through a different NoC path (e.g. CPU-issued CMD_LOAD_REQUEST)
  is responsible for its own visibility fence. Destination-side store
  acknowledgement is tracked as a fabric-wide follow-up.

Out of scope for this shell (integration responsibilities):
  - Partial reset: resetting only the wrapper/accelerator does not retire
    stores, load responses, or CMD_COMPLETE packets already in the fabric,
    a memory controller, or the CPU queue. Packets carry no job identity,
    so the integration must quiesce the node before reusing it.
  - Configuration-phase pacing: the ctrl_in_q pacing contract below also
    applies before CMD_LAUNCH if the accelerator may issue memory
    reads while still accepting CMD_CONFIG CSR writes.

Author : Cheng Tan
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3.stdlib.stream.queues import NormalQueueRTL
from pymtl3_net.channel.ChannelRTL import ChannelRTL
from pymtl3_net.xbar.XbarRTL import XbarRTL

from ..lib.cmd_type import (CMD_CONFIG, CMD_LAUNCH,
                            CMD_COMPLETE, CMD_LOAD_REQUEST,
                            CMD_LOAD_RESPONSE, CMD_STORE_REQUEST)
from ..lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                            mk_accel_mem_wr_req, mk_cgra_id_type,
                            mk_controller_noc_xbar_pkt)
from ..lib.util.data_struct_attr import (kAttrCmd, kAttrData, kAttrDataAddr,
                                         kAttrPayload, kAttrVcId)


class NoCAccelWrapperRTL(Component):

  def construct(s,
                InterCgraPktType,
                multi_cgra_rows,
                multi_cgra_columns,
                controller2addr_map,
                idTo2d_map,
                cpu_node_id = 0):

    # Derived types from InterCgraPktType.
    CgraPayloadType = InterCgraPktType.get_field_type(kAttrPayload)
    CmdType         = CgraPayloadType.get_field_type(kAttrCmd)
    DataType        = CgraPayloadType.get_field_type(kAttrData)
    DataAddrType    = CgraPayloadType.get_field_type(kAttrDataAddr)
    VcIdType        = InterCgraPktType.get_field_type(kAttrVcId)
    CgraIdType      = mk_cgra_id_type(multi_cgra_columns, multi_cgra_rows)

    XType = mk_bits(max(clog2(multi_cgra_columns), 1))
    YType = mk_bits(max(clog2(multi_cgra_rows), 1))

    AccelCfgWriteType  = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrReqType  = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdRespType = mk_accel_mem_rd_resp(DataAddrType, DataType)
    XbarPktType        = mk_controller_noc_xbar_pkt(InterCgraPktType)

    num_nodes = multi_cgra_rows * multi_cgra_columns
    num_addr_entries = len(controller2addr_map)
    assert num_addr_entries >= 1, "controller2addr_map must be non-empty."
    AddrLutIdxType = mk_bits(max(clog2(num_addr_entries), 1))

    # Outbound crossbar input port indices.
    kLoadReqIdx  = 0
    kStoreReqIdx = 1
    kCompleteIdx = 2
    kNumXbarIn   = 3

    # VC assignments (deadlock-free separation of control, request, response).
    kVcCtrl = VcIdType(0)
    kVcReq  = VcIdType(1)

    #---------------------------------------------------------------------
    # Interfaces
    #---------------------------------------------------------------------
    # Node identity on the Multi-CGRA NoC.
    s.node_id = InPort(CgraIdType)

    # Multi-CGRA NoC side.
    s.recv_from_inter_cgra_noc = RecvIfcRTL(InterCgraPktType)
    s.send_to_inter_cgra_noc   = SendIfcRTL(InterCgraPktType)

    # Pluggable accelerator side (NoC-agnostic val/rdy).
    s.send_cfg_write   = SendIfcRTL(AccelCfgWriteType)
    s.send_launch      = SendIfcRTL(b1)
    s.recv_done        = RecvIfcRTL(b1)
    s.recv_mem_rd_req  = RecvIfcRTL(DataAddrType)
    s.send_mem_rd_resp = SendIfcRTL(AccelMemRdRespType)
    s.recv_mem_wr_req  = RecvIfcRTL(AccelMemWrReqType)

    #---------------------------------------------------------------------
    # Routing LUTs (constant-folded Wire arrays for PyMTL3 RTLIR)
    #---------------------------------------------------------------------
    expected_length = None
    addr_offset_nbits = 0
    s.addr2controller_lut = [Wire(CgraIdType) for _ in range(num_addr_entries)]
    addr2controller_seen = [-1 for _ in range(num_addr_entries)]
    for target_cgra_id, address_range in controller2addr_map.items():
      begin_addr, end_addr = address_range[0], address_range[1]
      address_length = end_addr - begin_addr + 1
      assert address_length > 0 and (address_length & (address_length - 1)) == 0, \
          f"{address_length} is not a positive power of 2."
      assert begin_addr % address_length == 0, \
          f"address range [{begin_addr}, {end_addr}] is not aligned to its size {address_length}."
      if expected_length is None:
        expected_length = address_length
      else:
        assert address_length == expected_length, \
            f"mixed region sizes ({address_length} vs {expected_length}) are not supported by shifted LUT."
      addr_offset_nbits = clog2(address_length)
      addr_base = begin_addr >> addr_offset_nbits
      assert 0 <= addr_base < num_addr_entries, \
          f"LUT slot {addr_base} for [{begin_addr}, {end_addr}] is out of bounds [0, {num_addr_entries})."
      assert addr2controller_seen[addr_base] == -1, \
          f"address range [{begin_addr}, {end_addr}] overlaps with others."
      addr2controller_seen[addr_base] = target_cgra_id
      s.addr2controller_lut[addr_base] //= CgraIdType(target_cgra_id)

    s.idTo2d_x_lut = [Wire(XType) for _ in range(num_nodes)]
    s.idTo2d_y_lut = [Wire(YType) for _ in range(num_nodes)]
    for node_idx in idTo2d_map:
      xy = idTo2d_map[node_idx]
      s.idTo2d_x_lut[node_idx] //= XType(xy[0])
      s.idTo2d_y_lut[node_idx] //= YType(xy[1])

    #---------------------------------------------------------------------
    # Buffering
    # Separate control and load-response ingress queues prevent a blocked
    # CMD_CONFIG / CMD_LAUNCH from stalling in-flight CMD_LOAD_RESPONSE packets.
    # Producer contract: pymtl3-net exposes a single val/rdy ejection port
    # per node without per-VC ready wires. A host job batch consists of
    # zero or more CMD_CONFIG packets followed by one terminal
    # CMD_LAUNCH. After sending CMD_LAUNCH and before receiving
    # CMD_COMPLETE, the host must keep total in-flight/unconsumed control
    # packets (CMD_CONFIG + CMD_LAUNCH combined) strictly
    # <= ctrl_in_q depth (2) (typically 0 by waiting for CMD_COMPLETE
    # before starting the next batch), matching ControllerRTL's contract.
    #---------------------------------------------------------------------
    s.ctrl_in_q = NormalQueueRTL(InterCgraPktType, num_entries = 2)
    s.resp_in_q = NormalQueueRTL(AccelMemRdRespType, num_entries = 2)

    s.rd_req_q = ChannelRTL(DataAddrType, latency = 1)
    s.wr_req_q = ChannelRTL(AccelMemWrReqType, latency = 1)
    s.done_q   = ChannelRTL(b1, latency = 1)

    s.rd_req_q.recv //= s.recv_mem_rd_req
    s.wr_req_q.recv //= s.recv_mem_wr_req
    s.done_q.recv   //= s.recv_done

    s.xbar = XbarRTL(XbarPktType, kNumXbarIn, 1)

    #---------------------------------------------------------------------
    # Plane 1: NoC ingress demux (decode + forward + backward)
    # Forward val/msg never read any rdy; backward rdy never feeds val.
    #---------------------------------------------------------------------
    s.in_is_ctrl = Wire(b1)
    s.in_is_resp = Wire(b1)

    @update
    def up_noc_ingress_decode():
      cmd = s.recv_from_inter_cgra_noc.msg.payload.cmd
      s.in_is_ctrl @= (cmd == CmdType(CMD_CONFIG)) | (cmd == CmdType(CMD_LAUNCH))
      s.in_is_resp @= (cmd == CmdType(CMD_LOAD_RESPONSE))

    s.ctrl_in_q.recv.msg      //= s.recv_from_inter_cgra_noc.msg
    s.resp_in_q.recv.msg.addr //= s.recv_from_inter_cgra_noc.msg.payload.data_addr
    s.resp_in_q.recv.msg.data //= s.recv_from_inter_cgra_noc.msg.payload.data

    @update
    def up_noc_ingress_fwd():
      s.ctrl_in_q.recv.val @= s.recv_from_inter_cgra_noc.val & s.in_is_ctrl
      s.resp_in_q.recv.val @= s.recv_from_inter_cgra_noc.val & s.in_is_resp

    @update
    def up_noc_ingress_rdy():
      # Unrecognized commands are drained so the NoC cannot deadlock.
      s.recv_from_inter_cgra_noc.rdy @= (
          (s.in_is_ctrl & s.ctrl_in_q.recv.rdy) |
          (s.in_is_resp & s.resp_in_q.recv.rdy) |
          (~s.in_is_ctrl & ~s.in_is_resp))

    # Load-response path is completely independent of control backpressure.
    s.resp_in_q.send //= s.send_mem_rd_resp

    #---------------------------------------------------------------------
    # Plane 2: Control decode (CMD_CONFIG -> CSR write, CMD_LAUNCH -> launch)
    #---------------------------------------------------------------------
    s.ctrl_is_cfg    = Wire(b1)
    s.ctrl_is_launch = Wire(b1)

    @update
    def up_ctrl_decode():
      cmd = s.ctrl_in_q.send.msg.payload.cmd
      s.ctrl_is_cfg    @= (cmd == CmdType(CMD_CONFIG))
      s.ctrl_is_launch @= (cmd == CmdType(CMD_LAUNCH))

    s.send_cfg_write.msg.reg_addr //= s.ctrl_in_q.send.msg.payload.data_addr
    s.send_cfg_write.msg.data     //= s.ctrl_in_q.send.msg.payload.data
    s.send_launch.msg             //= b1(1)

    @update
    def up_ctrl_fwd():
      s.send_cfg_write.val @= s.ctrl_in_q.send.val & s.ctrl_is_cfg
      s.send_launch.val    @= s.ctrl_in_q.send.val & s.ctrl_is_launch

    @update
    def up_ctrl_rdy():
      s.ctrl_in_q.send.rdy @= (
          (s.ctrl_is_cfg    & s.send_cfg_write.rdy) |
          (s.ctrl_is_launch & s.send_launch.rdy) |
          (~s.ctrl_is_cfg & ~s.ctrl_is_launch))

    #---------------------------------------------------------------------
    # Plane 3: Egress packet encoding (one pure-forward block per port)
    # Every packet starts from an all-zero InterCgraPktType and only the
    # fields that matter are overridden by name.
    #---------------------------------------------------------------------
    s.zero_noc_pkt = Wire(InterCgraPktType)
    s.zero_noc_pkt //= InterCgraPktType()

    s.src_x     = Wire(XType)
    s.src_y     = Wire(YType)
    s.rd_dst_id = Wire(CgraIdType)
    s.wr_dst_id = Wire(CgraIdType)
    s.ld_pkt    = Wire(InterCgraPktType)
    s.st_pkt    = Wire(InterCgraPktType)
    s.done_pkt  = Wire(InterCgraPktType)

    @update
    def up_src_xy():
      s.src_x @= s.idTo2d_x_lut[s.node_id]
      s.src_y @= s.idTo2d_y_lut[s.node_id]

    @update
    def up_mem_dst():
      if num_addr_entries == 1:
        s.rd_dst_id @= s.addr2controller_lut[0]
        s.wr_dst_id @= s.addr2controller_lut[0]
      else:
        s.rd_dst_id @= s.addr2controller_lut[
            trunc(s.rd_req_q.send.msg >> addr_offset_nbits, AddrLutIdxType)]
        s.wr_dst_id @= s.addr2controller_lut[
            trunc(s.wr_req_q.send.msg.addr >> addr_offset_nbits, AddrLutIdxType)]

    # Port 0: remote SPM load request (VC 1, address-routed).
    @update
    def up_ld_pkt():
      s.ld_pkt                   @= s.zero_noc_pkt
      s.ld_pkt.src               @= s.node_id
      s.ld_pkt.dst               @= s.rd_dst_id
      s.ld_pkt.src_x             @= s.src_x
      s.ld_pkt.src_y             @= s.src_y
      s.ld_pkt.dst_x             @= s.idTo2d_x_lut[s.rd_dst_id]
      s.ld_pkt.dst_y             @= s.idTo2d_y_lut[s.rd_dst_id]
      s.ld_pkt.vc_id             @= kVcReq
      s.ld_pkt.payload.cmd       @= CmdType(CMD_LOAD_REQUEST)
      s.ld_pkt.payload.data_addr @= s.rd_req_q.send.msg

    # Port 1: remote SPM store request (VC 1, address-routed).
    @update
    def up_st_pkt():
      s.st_pkt                   @= s.zero_noc_pkt
      s.st_pkt.src               @= s.node_id
      s.st_pkt.dst               @= s.wr_dst_id
      s.st_pkt.src_x             @= s.src_x
      s.st_pkt.src_y             @= s.src_y
      s.st_pkt.dst_x             @= s.idTo2d_x_lut[s.wr_dst_id]
      s.st_pkt.dst_y             @= s.idTo2d_y_lut[s.wr_dst_id]
      s.st_pkt.vc_id             @= kVcReq
      s.st_pkt.payload.cmd       @= CmdType(CMD_STORE_REQUEST)
      s.st_pkt.payload.data      @= s.wr_req_q.send.msg.data
      s.st_pkt.payload.data_addr @= s.wr_req_q.send.msg.addr

    # Port 2: completion notification to the CPU node (VC 0).
    @update
    def up_done_pkt():
      s.done_pkt             @= s.zero_noc_pkt
      s.done_pkt.src         @= s.node_id
      s.done_pkt.dst         @= CgraIdType(cpu_node_id)
      s.done_pkt.src_x       @= s.src_x
      s.done_pkt.src_y       @= s.src_y
      s.done_pkt.dst_x       @= s.idTo2d_x_lut[cpu_node_id]
      s.done_pkt.dst_y       @= s.idTo2d_y_lut[cpu_node_id]
      s.done_pkt.vc_id       @= kVcCtrl
      s.done_pkt.payload.cmd @= CmdType(CMD_COMPLETE)

    #---------------------------------------------------------------------
    # Plane 4: Egress arbitration (structural //= into XbarRTL)
    #---------------------------------------------------------------------
    for i in range(kNumXbarIn):
      s.xbar.recv[i].msg.dst //= 0

    s.xbar.recv[kLoadReqIdx].msg.inter_cgra_pkt  //= s.ld_pkt
    s.xbar.recv[kLoadReqIdx].val                 //= s.rd_req_q.send.val
    s.rd_req_q.send.rdy                          //= s.xbar.recv[kLoadReqIdx].rdy

    s.xbar.recv[kStoreReqIdx].msg.inter_cgra_pkt //= s.st_pkt
    s.xbar.recv[kStoreReqIdx].val                //= s.wr_req_q.send.val
    s.wr_req_q.send.rdy                          //= s.xbar.recv[kStoreReqIdx].rdy

    s.xbar.recv[kCompleteIdx].msg.inter_cgra_pkt //= s.done_pkt

    s.send_to_inter_cgra_noc.val //= s.xbar.send[0].val
    s.xbar.send[0].rdy           //= s.send_to_inter_cgra_noc.rdy
    s.send_to_inter_cgra_noc.msg //= s.xbar.send[0].msg.inter_cgra_pkt

    #---------------------------------------------------------------------
    # Plane 5: Store-drain gate for CMD_COMPLETE
    # pending_stores counts stores accepted at recv_mem_wr_req that have
    # not yet exited send_to_inter_cgra_noc (across wr_req_q and XbarRTL's
    # internal input FIFO). CMD_COMPLETE is held until it reaches zero, so
    # it never overtakes a buffered store. This is an injection-level
    # guarantee, not destination commit (see the module docstring).
    #---------------------------------------------------------------------
    PendingStoreCntType = mk_bits(4)
    s.pending_stores    = Wire(PendingStoreCntType)
    s.no_pending_stores = Wire(b1)
    s.wr_enq            = Wire(b1)
    s.wr_deq            = Wire(b1)

    @update
    def up_store_events():
      s.wr_enq @= s.recv_mem_wr_req.val & s.recv_mem_wr_req.rdy
      s.wr_deq @= (s.send_to_inter_cgra_noc.val & s.send_to_inter_cgra_noc.rdy &
                   (s.send_to_inter_cgra_noc.msg.payload.cmd ==
                    CmdType(CMD_STORE_REQUEST)))
      s.no_pending_stores @= (s.pending_stores == PendingStoreCntType(0))

    @update
    def up_complete_fwd():
      s.xbar.recv[kCompleteIdx].val @= s.done_q.send.val & s.no_pending_stores

    @update
    def up_complete_rdy():
      s.done_q.send.rdy @= s.xbar.recv[kCompleteIdx].rdy & s.no_pending_stores

    @update_ff
    def up_pending_stores():
      if s.reset:
        s.pending_stores <<= PendingStoreCntType(0)
      elif s.wr_enq & ~s.wr_deq:
        s.pending_stores <<= s.pending_stores + PendingStoreCntType(1)
      elif ~s.wr_enq & s.wr_deq:
        s.pending_stores <<= s.pending_stores - PendingStoreCntType(1)

  def line_trace(s):
    return (f"noc_in:{s.recv_from_inter_cgra_noc} | "
            f"noc_out:{s.send_to_inter_cgra_noc} | "
            f"cfg:{s.send_cfg_write} | "
            f"launch:{s.send_launch} | "
            f"rd_req:{s.recv_mem_rd_req} | "
            f"rd_resp:{s.send_mem_rd_resp} | "
            f"wr_req:{s.recv_mem_wr_req} | "
            f"done:{s.recv_done}")

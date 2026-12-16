"""
=========================================================================
NoCAccelWrapperRTL.py
=========================================================================
Reusable NoC shell (Network Interface) that adapts any NoC-agnostic
accelerator RTL to the Multi-CGRA inter-CGRA NoC (`InterCgraPktType`).

Inbound (NoC -> Accelerator, separated control, response, and optional
stream queues to prevent head-of-line blocking when an accelerator is busy):
  - CMD_CONFIG           -> send_cfg_write (reg_addr=data_addr, data=data)
  - CMD_LAUNCH           -> send_launch (b1(1))
  - CMD_LOAD_RESPONSE    -> send_mem_rd_resp (addr=data_addr, data=data)
  - CMD_STREAM_DATA      -> send_stream_data (when enable_stream_ports=True)
  CMD_CONFIG / CMD_LAUNCH are the same opcodes CGRA nodes use; the payload
  meaning is defined by the destination node (see lib/cmd_type.py). On an
  accelerator node, CMD_CONFIG carries a CSR write rather than a ctrl word.

NI-reserved CSR (never forwarded to the accelerator):
  - data_addr == all ones (see ni_stream_route_reg()): CMD_CONFIG sets the
    outbound stream destination node to data (when enable_stream_ports);
    silently consumed otherwise. Accelerator CSRs therefore use
    data_addr in [0, 2**DataAddrType.nbits - 2].

Outbound (Accelerator -> NoC, arbitrated via XbarRTL):
  - recv_mem_rd_req (addr)        -> CMD_LOAD_REQUEST  (VC 1, addr-routed)
  - recv_mem_wr_req (addr, data)  -> CMD_STORE_REQUEST (VC 1, addr-routed)
  - recv_done (b1)                -> CMD_COMPLETE      (VC 0, to CPU node;
                                     held while wr_req_q has pending stores)
  - recv_stream_data (data)       -> CMD_STREAM_DATA   (when enabled)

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
from pymtl3_net.channel.ChannelRTL import ChannelRTL
from pymtl3_net.xbar.XbarRTL import XbarRTL

from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.basic.val_rdy.queues import NormalQueueRTL
from ..lib.cmd_type import (CMD_COMPLETE, CMD_CONFIG, CMD_LAUNCH,
                            CMD_LOAD_REQUEST, CMD_LOAD_RESPONSE,
                            CMD_STORE_REQUEST, CMD_STREAM_DATA)
from ..lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                            mk_accel_mem_wr_req, mk_cgra_id_type,
                            mk_controller_noc_xbar_pkt)
from ..lib.util.data_struct_attr import (kAttrCmd, kAttrCtrl, kAttrCtrlAddr,
                                         kAttrData, kAttrDataAddr,
                                         kAttrPayload, kAttrReduceId,
                                         kAttrVcId)


def ni_stream_route_reg(DataAddrType):
  """CSR index (data_addr) reserved by the NI for setting the outbound
  stream destination node: the all-ones value of DataAddrType."""
  return (1 << DataAddrType.nbits) - 1


class NoCAccelWrapperRTL(Component):

  def construct(s,
                InterCgraPktType,
                multi_cgra_rows,
                multi_cgra_columns,
                controller2addr_map,
                idTo2d_map,
                cpu_node_id = 0,
                enable_stream_ports = False,
                stream_vc_id = 0):

    # Derived types from InterCgraPktType.
    CgraPayloadType = InterCgraPktType.get_field_type(kAttrPayload)
    CmdType         = CgraPayloadType.get_field_type(kAttrCmd)
    DataType        = CgraPayloadType.get_field_type(kAttrData)
    DataAddrType    = CgraPayloadType.get_field_type(kAttrDataAddr)
    CtrlType        = CgraPayloadType.get_field_type(kAttrCtrl)
    CtrlAddrType    = CgraPayloadType.get_field_type(kAttrCtrlAddr)
    ReduceIdType    = CgraPayloadType.get_field_type(kAttrReduceId)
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
    kLoadReqIdx   = 0
    kStoreReqIdx  = 1
    kCompleteIdx  = 2
    kStreamOutIdx = 3
    kNumXbarIn    = 4 if enable_stream_ports else 3

    # VC assignments (deadlock-free separation of control, request, response, stream).
    kVcCtrl   = VcIdType(0)
    kVcReq    = VcIdType(1)
    kVcStream = VcIdType(stream_vc_id)

    # NI-reserved CSR index (all ones), never forwarded to the accelerator.
    kNiRegStreamRoute = ni_stream_route_reg(DataAddrType)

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

    if enable_stream_ports:
      s.send_stream_data = SendIfcRTL(DataType)
      s.recv_stream_data = RecvIfcRTL(DataType)
      s.stream_dst_node  = Wire(CgraIdType)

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

    s.rd_dst_id = Wire(CgraIdType)
    s.wr_dst_id = Wire(CgraIdType)
    s.zero_data = Wire(DataType)
    s.zero_ctrl = Wire(CtrlType)
    s.zero_data //= DataType()
    s.zero_ctrl //= CtrlType()

    # Tracks stores accepted at recv_mem_wr_req until they exit
    # send_to_inter_cgra_noc (across both wr_req_q and XbarRTL's internal
    # input FIFO), ensuring CMD_COMPLETE never overtakes a buffered store.
    PendingStoreCntType = mk_bits(4)
    s.pending_stores = Wire(PendingStoreCntType)

    #---------------------------------------------------------------------
    # Buffering & Arbitration
    # Separate control, load-response, and stream ingress queues prevent
    # head-of-line blocking when an accelerator backpressures one class.
    # Producer contract: pymtl3-net exposes a single val/rdy ejection port
    # per node without per-VC ready wires. A host job batch consists of
    # zero or more CMD_CONFIG packets (accelerator CSRs and NI-reserved
    # CSRs) followed by one terminal CMD_LAUNCH. After sending CMD_LAUNCH
    # and before receiving
    # CMD_COMPLETE, the host must keep total in-flight/unconsumed control
    # packets combined strictly <= ctrl_in_q depth (2) (typically 0 by
    # waiting for CMD_COMPLETE before starting the next batch), matching
    # ControllerRTL's contract.
    #---------------------------------------------------------------------
    s.ctrl_in_q = NormalQueueRTL(InterCgraPktType, num_entries = 2)
    s.resp_in_q = NormalQueueRTL(AccelMemRdRespType, num_entries = 2)

    s.rd_req_q   = ChannelRTL(DataAddrType, latency = 1)
    s.wr_req_q   = ChannelRTL(AccelMemWrReqType, latency = 1)
    s.done_q     = ChannelRTL(b1, latency = 1)

    s.rd_req_q.recv //= s.recv_mem_rd_req
    s.wr_req_q.recv //= s.recv_mem_wr_req
    s.done_q.recv   //= s.recv_done

    if enable_stream_ports:
      s.stream_in_q  = NormalQueueRTL(DataType, num_entries = 2)
      s.stream_out_q = ChannelRTL(DataType, latency = 1)
      s.stream_in_q.send  //= s.send_stream_data
      s.stream_out_q.recv //= s.recv_stream_data

    s.xbar = XbarRTL(XbarPktType, kNumXbarIn, 1)

    # Load-response path is completely independent of control backpressure.
    s.resp_in_q.send //= s.send_mem_rd_resp

    #---------------------------------------------------------------------
    # Inbound NoC Ingress Demux & Control Decode
    #---------------------------------------------------------------------
    if enable_stream_ports:
      @update_ff
      def update_stream_route():
        if s.reset:
          s.stream_dst_node <<= CgraIdType(cpu_node_id)
        elif (s.ctrl_in_q.send.val & s.ctrl_in_q.send.rdy &
              (s.ctrl_in_q.send.msg.payload.cmd == CmdType(CMD_CONFIG)) &
              (s.ctrl_in_q.send.msg.payload.data_addr ==
               DataAddrType(kNiRegStreamRoute))):
          s.stream_dst_node <<= trunc(s.ctrl_in_q.send.msg.payload.data.payload,
                                      CgraIdType)

      @update
      def demux_inbound_noc_stream():
        s.recv_from_inter_cgra_noc.rdy @= 0
        s.ctrl_in_q.recv.val           @= 0
        s.ctrl_in_q.recv.msg           @= s.recv_from_inter_cgra_noc.msg
        s.resp_in_q.recv.val           @= 0
        s.resp_in_q.recv.msg           @= AccelMemRdRespType(
            s.recv_from_inter_cgra_noc.msg.payload.data_addr,
            s.recv_from_inter_cgra_noc.msg.payload.data)
        s.stream_in_q.recv.val         @= 0
        s.stream_in_q.recv.msg         @= s.recv_from_inter_cgra_noc.msg.payload.data

        if s.recv_from_inter_cgra_noc.val:
          cmd = s.recv_from_inter_cgra_noc.msg.payload.cmd
          if (cmd == CmdType(CMD_CONFIG)) | \
             (cmd == CmdType(CMD_LAUNCH)):
            s.ctrl_in_q.recv.val           @= 1
            s.recv_from_inter_cgra_noc.rdy @= s.ctrl_in_q.recv.rdy
          elif cmd == CmdType(CMD_LOAD_RESPONSE):
            s.resp_in_q.recv.val           @= 1
            s.recv_from_inter_cgra_noc.rdy @= s.resp_in_q.recv.rdy
          elif cmd == CmdType(CMD_STREAM_DATA):
            s.stream_in_q.recv.val         @= 1
            s.recv_from_inter_cgra_noc.rdy @= s.stream_in_q.recv.rdy
          else:
            s.recv_from_inter_cgra_noc.rdy @= 1

      @update
      def decode_inbound_ctrl_stream():
        s.ctrl_in_q.send.rdy @= 0
        s.send_cfg_write.val @= 0
        s.send_cfg_write.msg @= AccelCfgWriteType(DataAddrType(0), s.zero_data)
        s.send_launch.val    @= 0
        s.send_launch.msg    @= b1(0)

        if s.ctrl_in_q.send.val:
          pkt = s.ctrl_in_q.send.msg
          cmd = pkt.payload.cmd
          if cmd == CmdType(CMD_CONFIG):
            if pkt.payload.data_addr == DataAddrType(kNiRegStreamRoute):
              # NI-reserved CSR: consumed here, never forwarded.
              s.ctrl_in_q.send.rdy @= 1
            else:
              s.send_cfg_write.val @= 1
              s.send_cfg_write.msg @= AccelCfgWriteType(pkt.payload.data_addr,
                                                        pkt.payload.data)
              s.ctrl_in_q.send.rdy @= s.send_cfg_write.rdy
          elif cmd == CmdType(CMD_LAUNCH):
            s.send_launch.val    @= 1
            s.send_launch.msg    @= b1(1)
            s.ctrl_in_q.send.rdy @= s.send_launch.rdy
          else:
            s.ctrl_in_q.send.rdy @= 1
    else:
      @update
      def demux_inbound_noc():
        s.recv_from_inter_cgra_noc.rdy @= 0
        s.ctrl_in_q.recv.val           @= 0
        s.ctrl_in_q.recv.msg           @= s.recv_from_inter_cgra_noc.msg
        s.resp_in_q.recv.val           @= 0
        s.resp_in_q.recv.msg           @= AccelMemRdRespType(
            s.recv_from_inter_cgra_noc.msg.payload.data_addr,
            s.recv_from_inter_cgra_noc.msg.payload.data)

        if s.recv_from_inter_cgra_noc.val:
          cmd = s.recv_from_inter_cgra_noc.msg.payload.cmd
          if (cmd == CmdType(CMD_CONFIG)) | \
             (cmd == CmdType(CMD_LAUNCH)):
            s.ctrl_in_q.recv.val           @= 1
            s.recv_from_inter_cgra_noc.rdy @= s.ctrl_in_q.recv.rdy
          elif cmd == CmdType(CMD_LOAD_RESPONSE):
            s.resp_in_q.recv.val           @= 1
            s.recv_from_inter_cgra_noc.rdy @= s.resp_in_q.recv.rdy
          else:
            # Drain unrecognized commands so the NoC cannot deadlock.
            s.recv_from_inter_cgra_noc.rdy @= 1

      @update
      def decode_inbound_ctrl():
        s.ctrl_in_q.send.rdy @= 0
        s.send_cfg_write.val @= 0
        s.send_cfg_write.msg @= AccelCfgWriteType(DataAddrType(0), s.zero_data)
        s.send_launch.val    @= 0
        s.send_launch.msg    @= b1(0)

        if s.ctrl_in_q.send.val:
          pkt = s.ctrl_in_q.send.msg
          cmd = pkt.payload.cmd
          if cmd == CmdType(CMD_CONFIG):
            if pkt.payload.data_addr == DataAddrType(kNiRegStreamRoute):
              # NI-reserved CSR: consumed here, never forwarded.
              s.ctrl_in_q.send.rdy @= 1
            else:
              s.send_cfg_write.val @= 1
              s.send_cfg_write.msg @= AccelCfgWriteType(pkt.payload.data_addr,
                                                        pkt.payload.data)
              s.ctrl_in_q.send.rdy @= s.send_cfg_write.rdy
          elif cmd == CmdType(CMD_LAUNCH):
            s.send_launch.val    @= 1
            s.send_launch.msg    @= b1(1)
            s.ctrl_in_q.send.rdy @= s.send_launch.rdy
          else:
            s.ctrl_in_q.send.rdy @= 1

    #---------------------------------------------------------------------
    # Outbound Address Lookup & Packet Encoding
    #---------------------------------------------------------------------
    @update
    def lookup_mem_dst():
      if num_addr_entries == 1:
        s.rd_dst_id @= s.addr2controller_lut[0]
        s.wr_dst_id @= s.addr2controller_lut[0]
      else:
        s.rd_dst_id @= s.addr2controller_lut[
            trunc(s.rd_req_q.send.msg >> addr_offset_nbits, AddrLutIdxType)]
        s.wr_dst_id @= s.addr2controller_lut[
            trunc(s.wr_req_q.send.msg.addr >> addr_offset_nbits, AddrLutIdxType)]

    @update
    def encode_outbound_noc():
      src_x = s.idTo2d_x_lut[s.node_id]
      src_y = s.idTo2d_y_lut[s.node_id]

      # Port 0: Remote SPM Load Request (VC 1).
      s.xbar.recv[kLoadReqIdx].val @= s.rd_req_q.send.val
      s.rd_req_q.send.rdy          @= s.xbar.recv[kLoadReqIdx].rdy
      s.xbar.recv[kLoadReqIdx].msg @= XbarPktType(
          0,
          InterCgraPktType(
              s.node_id,
              s.rd_dst_id,
              src_x,
              src_y,
              s.idTo2d_x_lut[s.rd_dst_id],
              s.idTo2d_y_lut[s.rd_dst_id],
              0,
              0,
              0,
              0,
              kVcReq,
              CgraPayloadType(
                  CmdType(CMD_LOAD_REQUEST),
                  s.zero_data,
                  s.rd_req_q.send.msg,
                  s.zero_ctrl,
                  CtrlAddrType(0),
                  ReduceIdType(0))))

      # Port 1: Remote SPM Store Request (VC 1).
      s.xbar.recv[kStoreReqIdx].val @= s.wr_req_q.send.val
      s.wr_req_q.send.rdy           @= s.xbar.recv[kStoreReqIdx].rdy
      s.xbar.recv[kStoreReqIdx].msg @= XbarPktType(
          0,
          InterCgraPktType(
              s.node_id,
              s.wr_dst_id,
              src_x,
              src_y,
              s.idTo2d_x_lut[s.wr_dst_id],
              s.idTo2d_y_lut[s.wr_dst_id],
              0,
              0,
              0,
              0,
              kVcReq,
              CgraPayloadType(
                  CmdType(CMD_STORE_REQUEST),
                  s.wr_req_q.send.msg.data,
                  s.wr_req_q.send.msg.addr,
                  s.zero_ctrl,
                  CtrlAddrType(0),
                  ReduceIdType(0))))

      # Port 2: Completion Notification to CPU node (VC 0).
      # Hold CMD_COMPLETE until every store accepted at recv_mem_wr_req has
      # exited send_to_inter_cgra_noc (including XbarRTL's internal FIFO).
      # This is an injection-level guarantee, not destination commit (see
      # the module docstring).
      s.xbar.recv[kCompleteIdx].val @= s.done_q.send.val & (s.pending_stores == PendingStoreCntType(0))
      s.done_q.send.rdy             @= s.xbar.recv[kCompleteIdx].rdy & (s.pending_stores == PendingStoreCntType(0))
      s.xbar.recv[kCompleteIdx].msg @= XbarPktType(
          0,
          InterCgraPktType(
              s.node_id,
              CgraIdType(cpu_node_id),
              src_x,
              src_y,
              s.idTo2d_x_lut[cpu_node_id],
              s.idTo2d_y_lut[cpu_node_id],
              0,
              0,
              0,
              0,
              kVcCtrl,
              CgraPayloadType(
                  CmdType(CMD_COMPLETE),
                  s.zero_data,
                  DataAddrType(0),
                  s.zero_ctrl,
                  CtrlAddrType(0),
                  ReduceIdType(0))))

      # Outbound crossbar -> Inter-CGRA NoC.
      s.send_to_inter_cgra_noc.val @= s.xbar.send[0].val
      s.xbar.send[0].rdy           @= s.send_to_inter_cgra_noc.rdy
      s.send_to_inter_cgra_noc.msg @= s.xbar.send[0].msg.inter_cgra_pkt

    @update_ff
    def track_pending_stores():
      if s.reset:
        s.pending_stores <<= PendingStoreCntType(0)
      else:
        wr_enq = s.recv_mem_wr_req.val & s.recv_mem_wr_req.rdy
        wr_deq = (s.send_to_inter_cgra_noc.val & s.send_to_inter_cgra_noc.rdy &
                  (s.send_to_inter_cgra_noc.msg.payload.cmd == CmdType(CMD_STORE_REQUEST)))
        if wr_enq & (~wr_deq):
          s.pending_stores <<= s.pending_stores + PendingStoreCntType(1)
        elif (~wr_enq) & wr_deq:
          s.pending_stores <<= s.pending_stores - PendingStoreCntType(1)

    if enable_stream_ports:
      @update
      def encode_outbound_stream():
        src_x = s.idTo2d_x_lut[s.node_id]
        src_y = s.idTo2d_y_lut[s.node_id]
        s.xbar.recv[kStreamOutIdx].val @= s.stream_out_q.send.val
        s.stream_out_q.send.rdy        @= s.xbar.recv[kStreamOutIdx].rdy
        s.xbar.recv[kStreamOutIdx].msg @= XbarPktType(
            0,
            InterCgraPktType(
                s.node_id,
                s.stream_dst_node,
                src_x,
                src_y,
                s.idTo2d_x_lut[s.stream_dst_node],
                s.idTo2d_y_lut[s.stream_dst_node],
                0,
                0,
                0,
                0,
                kVcStream,
                CgraPayloadType(
                    CmdType(CMD_STREAM_DATA),
                    s.stream_out_q.send.msg,
                    DataAddrType(0),
                    s.zero_ctrl,
                    CtrlAddrType(0),
                    ReduceIdType(0))))

  def line_trace(s):
    return (f"noc_in:{s.recv_from_inter_cgra_noc} | "
            f"noc_out:{s.send_to_inter_cgra_noc} | "
            f"cfg:{s.send_cfg_write} | "
            f"launch:{s.send_launch} | "
            f"rd_req:{s.recv_mem_rd_req} | "
            f"rd_resp:{s.send_mem_rd_resp} | "
            f"wr_req:{s.recv_mem_wr_req} | "
            f"done:{s.recv_done}")

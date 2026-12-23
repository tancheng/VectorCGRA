"""
=========================================================================
NoCAccelWrapperRTL.py
=========================================================================
Reusable NoC shell (Network Interface) that adapts any NoC-agnostic
accelerator RTL to the Multi-CGRA inter-CGRA NoC (`InterCgraPktType`).

Inbound (NoC -> Accelerator, separated control and response
ingress queues so a busy accelerator cannot head-of-line block
the other classes):
  - CMD_CONFIG           -> send_cfg_write (reg_addr=data_addr, data=data)
  - CMD_LAUNCH           -> send_launch (b1(1))
  - CMD_LOAD_RESPONSE    -> send_mem_rd_resp (addr=data_addr, data=data)
  CMD_CONFIG / CMD_LAUNCH are the same opcodes CGRA nodes use; the payload
  meaning is defined by the destination node (see lib/cmd_type.py). On an
  accelerator node, CMD_CONFIG carries a CSR write rather than a ctrl word.

Outbound (Accelerator -> NoC):
  - recv_mem_rd_req (addr)        -> CMD_LOAD_REQUEST  (Req class, addr-routed)
  - recv_mem_wr_req (addr, data)  -> CMD_STORE_REQUEST (Req class, addr-routed)
  - recv_done (b1)                -> CMD_COMPLETE      (Ctrl class, to CPU node;
                                     held while stores are pending)

Virtual channels (#397):
  The wrapper uses the same message-class -> VC map as ControllerRTL
  (lib/util/common.py: kVcCtrl / kVcReq / kVcResp) and the same
  `num_noc_vcs` parameter:
    - num_noc_vcs == 1: scalar recv/send_to_inter_cgra_noc (legacy
      MeshNetworkRTL / RingNetworkRTL); every class shares one channel.
    - num_noc_vcs == 2: per-VC lists; VC0 = Ctrl + Req, VC1 = Resp.
    - num_noc_vcs == 3: per-VC lists; VC0 = Ctrl, VC1 = Req, VC2 = Resp.
  The VC is selected structurally by port index, never by the packet's
  vc_id field. Each VC has its own ingress decode and its own egress
  arbiter, so a backpressured class never blocks another class's VC.
  An accelerator node never serves memory requests: a CMD_LOAD_REQUEST /
  CMD_STORE_REQUEST that reaches it is drained and dropped.

Accelerator-side contract:
  Every recv_mem_wr_req handshake belonging to a job must occur no later
  than that job's recv_done handshake (the same cycle is allowed). A store
  handed off after done is outside the job and may trail CMD_COMPLETE.

CMD_COMPLETE semantics ("injection complete", same as CGRA tiles):
  CMD_COMPLETE is emitted only after every store accepted at
  recv_mem_wr_req has left this node's NoC egress port. It does NOT
  guarantee that the destination DataMemControllerRTL has committed the
  store to its SPM bank: the fabric has no store acknowledgement today
  (#382), and with num_noc_vcs > 1 CMD_COMPLETE (Ctrl VC) can even
  overtake an injected store (Req VC) in the mesh. CGRA tiles issuing
  remote stores provide the same (injection-level) guarantee for their
  own CMD_COMPLETE. A host that must observe the results through a
  different NoC path is responsible for its own visibility fence.

Out of scope for this shell (integration responsibilities):
  - Partial reset: resetting only the wrapper/accelerator does not retire
    stores, load responses, or CMD_COMPLETE packets already in the fabric,
    a memory controller, or the CPU queue. Packets carry no job identity,
    so the integration must quiesce the node before reusing it (#383).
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

from ..lib.cmd_type import (CMD_COMPLETE, CMD_CONFIG, CMD_LAUNCH,
                            CMD_LOAD_REQUEST, CMD_LOAD_RESPONSE,
                            CMD_STORE_REQUEST)
from ..lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                            mk_accel_mem_wr_req, mk_cgra_id_type,
                            mk_controller_noc_xbar_pkt)
from ..lib.util.common import kVcCtrl, kVcReq, kVcResp
from ..lib.util.data_struct_attr import (kAttrCmd, kAttrData, kAttrDataAddr,
                                         kAttrPayload, kAttrVcId)


def noc_vc_of_class(msg_class, num_noc_vcs):
  """Physical VC index carrying message class `msg_class` (kVcCtrl /
  kVcReq / kVcResp) when the NoC has `num_noc_vcs` VCs. Matches the
  ControllerRTL mapping: 1 VC shares everything, 2 VCs put Ctrl + Req on
  VC0 and Resp on VC1, 3 VCs give each class its own VC."""
  assert num_noc_vcs in (1, 2, 3), \
      "num_noc_vcs must be 1 (legacy), 2 (ctrl+req/resp), or 3 (ctrl/req/resp)"
  if num_noc_vcs == 1:
    return 0
  if num_noc_vcs == 2:
    return 1 if msg_class == kVcResp else 0
  return msg_class


class NoCAccelWrapperRTL(Component):

  def construct(s,
                InterCgraPktType,
                multi_cgra_rows,
                multi_cgra_columns,
                controller2addr_map,
                idTo2d_map,
                cpu_node_id = 0,
                num_noc_vcs = 1):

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

    # Message class -> physical VC (structural port index).
    kPhysCtrl = noc_vc_of_class(kVcCtrl, num_noc_vcs)
    kPhysReq  = noc_vc_of_class(kVcReq,  num_noc_vcs)
    kPhysResp = noc_vc_of_class(kVcResp, num_noc_vcs)

    # vc_id field written into outbound packets. Informational only (the
    # mesh routes by port), except on the legacy 1-VC RingNetworkRTL,
    # which reads it for its dateline; there the historic class values
    # (Ctrl = 0, Req = 1) are kept.
    kFieldVcCtrl   = VcIdType(kVcCtrl if num_noc_vcs == 1 else kPhysCtrl)
    kFieldVcReq    = VcIdType(kVcReq  if num_noc_vcs == 1 else kPhysReq)

    #---------------------------------------------------------------------
    # Interfaces
    #---------------------------------------------------------------------
    # Node identity on the Multi-CGRA NoC.
    s.node_id = InPort(CgraIdType)

    # Multi-CGRA NoC side: scalar when num_noc_vcs == 1 (legacy
    # compatibility), per-VC list otherwise (same as ControllerRTL).
    if num_noc_vcs == 1:
      s.recv_from_inter_cgra_noc = RecvIfcRTL(InterCgraPktType)
      s.send_to_inter_cgra_noc   = SendIfcRTL(InterCgraPktType)
      noc_recv = [s.recv_from_inter_cgra_noc]
      noc_send = [s.send_to_inter_cgra_noc]
    else:
      s.recv_from_inter_cgra_noc = [RecvIfcRTL(InterCgraPktType)
                                    for _ in range(num_noc_vcs)]
      s.send_to_inter_cgra_noc   = [SendIfcRTL(InterCgraPktType)
                                    for _ in range(num_noc_vcs)]
      noc_recv = s.recv_from_inter_cgra_noc
      noc_send = s.send_to_inter_cgra_noc

    # Pluggable accelerator side (NoC-agnostic val/rdy).
    s.send_cfg_write   = SendIfcRTL(AccelCfgWriteType)
    s.send_launch      = SendIfcRTL(b1)
    s.recv_done        = RecvIfcRTL(b1)
    s.recv_mem_rd_req  = RecvIfcRTL(DataAddrType)
    s.send_mem_rd_resp = SendIfcRTL(AccelMemRdRespType)
    s.recv_mem_wr_req  = RecvIfcRTL(AccelMemWrReqType)

    #---------------------------------------------------------------------
    # Per-VC NoC wires (index = physical VC)
    #---------------------------------------------------------------------
    s.noc_in_msg  = [Wire(InterCgraPktType) for _ in range(num_noc_vcs)]
    s.noc_in_val  = [Wire(b1) for _ in range(num_noc_vcs)]
    s.noc_in_rdy  = [Wire(b1) for _ in range(num_noc_vcs)]
    s.noc_out_msg = [Wire(InterCgraPktType) for _ in range(num_noc_vcs)]
    s.noc_out_val = [Wire(b1) for _ in range(num_noc_vcs)]
    s.noc_out_rdy = [Wire(b1) for _ in range(num_noc_vcs)]

    for v in range(num_noc_vcs):
      s.noc_in_msg[v]  //= noc_recv[v].msg
      s.noc_in_val[v]  //= noc_recv[v].val
      noc_recv[v].rdy  //= s.noc_in_rdy[v]
      noc_send[v].msg  //= s.noc_out_msg[v]
      noc_send[v].val  //= s.noc_out_val[v]
      s.noc_out_rdy[v] //= noc_send[v].rdy

    # Which inbound classes each VC carries (constant per VC).
    s.vc_has_ctrl   = [Wire(b1) for _ in range(num_noc_vcs)]
    s.vc_has_resp   = [Wire(b1) for _ in range(num_noc_vcs)]
    for v in range(num_noc_vcs):
      s.vc_has_ctrl[v]   //= b1(1 if v == kPhysCtrl else 0)
      s.vc_has_resp[v]   //= b1(1 if v == kPhysResp else 0)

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
    # Separate control and load-response ingress queues prevent
    # head-of-line blocking when an accelerator backpressures one class.
    # Producer contract (num_noc_vcs == 1 only): every class shares one
    # ejection port, so a full ctrl_in_q would stall responses. A host job
    # batch consists of zero or more CMD_CONFIG packets followed by one
    # terminal CMD_LAUNCH. After sending CMD_LAUNCH and before receiving
    # CMD_COMPLETE, the host must keep total in-flight/unconsumed control
    # packets (CMD_CONFIG + CMD_LAUNCH combined) strictly <= ctrl_in_q
    # depth (2) (typically 0 by waiting for CMD_COMPLETE before starting
    # the next batch), matching ControllerRTL's contract. With
    # num_noc_vcs > 1 control backpressure stays on the Ctrl VC.
    #---------------------------------------------------------------------
    s.ctrl_in_q = NormalQueueRTL(InterCgraPktType, num_entries = 2)
    s.resp_in_q = NormalQueueRTL(AccelMemRdRespType, num_entries = 2)

    s.rd_req_q = ChannelRTL(DataAddrType, latency = 1)
    s.wr_req_q = ChannelRTL(AccelMemWrReqType, latency = 1)
    s.done_q   = ChannelRTL(b1, latency = 1)

    s.rd_req_q.recv //= s.recv_mem_rd_req
    s.wr_req_q.recv //= s.recv_mem_wr_req
    s.done_q.recv   //= s.recv_done

    #---------------------------------------------------------------------
    # Plane 1: Per-VC NoC ingress demux (decode + forward + backward)
    # Each class is accepted only from the VC that carries it. Forward
    # val/msg never read any rdy; backward rdy never feeds val.
    #---------------------------------------------------------------------
    s.in_is_ctrl   = [Wire(b1) for _ in range(num_noc_vcs)]
    s.in_is_resp   = [Wire(b1) for _ in range(num_noc_vcs)]
    s.in_is_stream = [Wire(b1) for _ in range(num_noc_vcs)]
    s.stream_in_rdy = Wire(b1)

    @update
    def up_noc_ingress_decode():
      for v in range(num_noc_vcs):
        cmd = s.noc_in_msg[v].payload.cmd
        s.in_is_ctrl[v] @= s.vc_has_ctrl[v] & (
            (cmd == CmdType(CMD_CONFIG)) | (cmd == CmdType(CMD_LAUNCH)))
        s.in_is_resp[v] @= s.vc_has_resp[v] & (cmd == CmdType(CMD_LOAD_RESPONSE))
        s.in_is_stream[v] @= b1(0)

    s.ctrl_in_q.recv.msg      //= s.noc_in_msg[kPhysCtrl]
    s.resp_in_q.recv.msg.addr //= s.noc_in_msg[kPhysResp].payload.data_addr
    s.resp_in_q.recv.msg.data //= s.noc_in_msg[kPhysResp].payload.data

    @update
    def up_noc_ingress_fwd():
      s.ctrl_in_q.recv.val @= s.noc_in_val[kPhysCtrl] & s.in_is_ctrl[kPhysCtrl]
      s.resp_in_q.recv.val @= s.noc_in_val[kPhysResp] & s.in_is_resp[kPhysResp]
    s.stream_in_rdy //= b1(0)

    @update
    def up_noc_ingress_rdy():
      # Unrecognized commands (including memory requests, which an
      # accelerator never serves) are drained so the NoC cannot deadlock.
      for v in range(num_noc_vcs):
        s.noc_in_rdy[v] @= (
            (s.in_is_ctrl[v]   & s.ctrl_in_q.recv.rdy) |
            (s.in_is_resp[v]   & s.resp_in_q.recv.rdy) |
            (s.in_is_stream[v] & s.stream_in_rdy) |
            (~s.in_is_ctrl[v] & ~s.in_is_resp[v] & ~s.in_is_stream[v]))

    # Load-response path is completely independent of control backpressure.
    s.resp_in_q.send //= s.send_mem_rd_resp

    #---------------------------------------------------------------------
    # Plane 2: Control decode (CMD_CONFIG -> CSR write, CMD_LAUNCH -> launch)
    #---------------------------------------------------------------------
    s.ctrl_is_cfg    = Wire(b1)
    s.ctrl_is_launch = Wire(b1)

    @update
    def up_ctrl_decode():
      cmd    = s.ctrl_in_q.send.msg.payload.cmd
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
      # Anything other than CMD_CONFIG / CMD_LAUNCH is consumed immediately.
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

    # Remote SPM load request (Req class, address-routed).
    @update
    def up_ld_pkt():
      s.ld_pkt                   @= s.zero_noc_pkt
      s.ld_pkt.src               @= s.node_id
      s.ld_pkt.dst               @= s.rd_dst_id
      s.ld_pkt.src_x             @= s.src_x
      s.ld_pkt.src_y             @= s.src_y
      s.ld_pkt.dst_x             @= s.idTo2d_x_lut[s.rd_dst_id]
      s.ld_pkt.dst_y             @= s.idTo2d_y_lut[s.rd_dst_id]
      s.ld_pkt.vc_id             @= kFieldVcReq
      s.ld_pkt.payload.cmd       @= CmdType(CMD_LOAD_REQUEST)
      s.ld_pkt.payload.data_addr @= s.rd_req_q.send.msg

    # Remote SPM store request (Req class, address-routed).
    @update
    def up_st_pkt():
      s.st_pkt                   @= s.zero_noc_pkt
      s.st_pkt.src               @= s.node_id
      s.st_pkt.dst               @= s.wr_dst_id
      s.st_pkt.src_x             @= s.src_x
      s.st_pkt.src_y             @= s.src_y
      s.st_pkt.dst_x             @= s.idTo2d_x_lut[s.wr_dst_id]
      s.st_pkt.dst_y             @= s.idTo2d_y_lut[s.wr_dst_id]
      s.st_pkt.vc_id             @= kFieldVcReq
      s.st_pkt.payload.cmd       @= CmdType(CMD_STORE_REQUEST)
      s.st_pkt.payload.data      @= s.wr_req_q.send.msg.data
      s.st_pkt.payload.data_addr @= s.wr_req_q.send.msg.addr

    # Completion notification to the CPU node (Ctrl class).
    @update
    def up_done_pkt():
      s.done_pkt             @= s.zero_noc_pkt
      s.done_pkt.src         @= s.node_id
      s.done_pkt.dst         @= CgraIdType(cpu_node_id)
      s.done_pkt.src_x       @= s.src_x
      s.done_pkt.src_y       @= s.src_y
      s.done_pkt.dst_x       @= s.idTo2d_x_lut[cpu_node_id]
      s.done_pkt.dst_y       @= s.idTo2d_y_lut[cpu_node_id]
      s.done_pkt.vc_id       @= kFieldVcCtrl
      s.done_pkt.payload.cmd @= CmdType(CMD_COMPLETE)

    #---------------------------------------------------------------------
    # Plane 4: Per-VC egress arbitration (structural //=)
    # Each outbound source belongs to one class and therefore one VC. A VC
    # with several sources gets its own XbarRTL; a single source drives
    # the VC directly; a VC with no source (e.g. Resp, since an
    # accelerator never answers memory requests) is tied off.
    #---------------------------------------------------------------------
    s.done_val = Wire(b1)
    s.done_rdy = Wire(b1)

    # (packet wire, val, rdy, physical VC), in arbitration order.
    egress_srcs = [
      (s.ld_pkt,   s.rd_req_q.send.val, s.rd_req_q.send.rdy, kPhysReq),
      (s.st_pkt,   s.wr_req_q.send.val, s.wr_req_q.send.rdy, kPhysReq),
      (s.done_pkt, s.done_val,          s.done_rdy,          kPhysCtrl),
    ]

    for v in range(num_noc_vcs):
      vc_srcs = [src for src in egress_srcs if src[3] == v]
      if len(vc_srcs) == 0:
        s.noc_out_msg[v] //= InterCgraPktType()
        s.noc_out_val[v] //= b1(0)
      elif len(vc_srcs) == 1:
        pkt, val, rdy, _ = vc_srcs[0]
        s.noc_out_msg[v] //= pkt
        s.noc_out_val[v] //= val
        rdy              //= s.noc_out_rdy[v]
      else:
        xbar = XbarRTL(XbarPktType, len(vc_srcs), 1)
        setattr(s, f"egress_xbar_vc{v}", xbar)
        for j, (pkt, val, rdy, _) in enumerate(vc_srcs):
          xbar.recv[j].msg.dst            //= 0
          xbar.recv[j].msg.inter_cgra_pkt //= pkt
          xbar.recv[j].val                //= val
          rdy                             //= xbar.recv[j].rdy
        s.noc_out_msg[v] //= xbar.send[0].msg.inter_cgra_pkt
        s.noc_out_val[v] //= xbar.send[0].val
        xbar.send[0].rdy //= s.noc_out_rdy[v]

    #---------------------------------------------------------------------
    # Plane 5: Store-drain gate for CMD_COMPLETE
    # pending_stores counts stores accepted at recv_mem_wr_req that have
    # not yet exited the Req VC egress port (across wr_req_q and the
    # egress arbiter's input FIFO). CMD_COMPLETE is held until it reaches
    # zero, so it is never injected ahead of a buffered store. This is an
    # injection-level guarantee, not destination commit (see the module
    # docstring).
    #---------------------------------------------------------------------
    PendingStoreCntType = mk_bits(4)
    s.pending_stores    = Wire(PendingStoreCntType)
    s.no_pending_stores = Wire(b1)
    s.wr_enq            = Wire(b1)
    s.wr_deq            = Wire(b1)

    @update
    def up_store_events():
      s.wr_enq @= s.recv_mem_wr_req.val & s.recv_mem_wr_req.rdy
      s.wr_deq @= (s.noc_out_val[kPhysReq] & s.noc_out_rdy[kPhysReq] &
                   (s.noc_out_msg[kPhysReq].payload.cmd ==
                    CmdType(CMD_STORE_REQUEST)))
      s.no_pending_stores @= (s.pending_stores == PendingStoreCntType(0))

    @update
    def up_complete_fwd():
      s.done_val @= s.done_q.send.val & s.no_pending_stores

    @update
    def up_complete_rdy():
      s.done_q.send.rdy @= s.done_rdy & s.no_pending_stores

    @update_ff
    def up_pending_stores():
      if s.reset:
        s.pending_stores <<= PendingStoreCntType(0)
      elif s.wr_enq & ~s.wr_deq:
        s.pending_stores <<= s.pending_stores + PendingStoreCntType(1)
      elif ~s.wr_enq & s.wr_deq:
        s.pending_stores <<= s.pending_stores - PendingStoreCntType(1)

  def line_trace(s):
    noc_in  = "/".join(f"{v}:{s.noc_in_msg[v]}" if s.noc_in_val[v] else f"{v}:."
                       for v in range(len(s.noc_in_msg)))
    noc_out = "/".join(f"{v}:{s.noc_out_msg[v]}" if s.noc_out_val[v] else f"{v}:."
                       for v in range(len(s.noc_out_msg)))
    return (f"noc_in:[{noc_in}] | "
            f"noc_out:[{noc_out}] | "
            f"cfg:{s.send_cfg_write} | "
            f"launch:{s.send_launch} | "
            f"rd_req:{s.recv_mem_rd_req} | "
            f"rd_resp:{s.send_mem_rd_resp} | "
            f"wr_req:{s.recv_mem_wr_req} | "
            f"done:{s.recv_done}")

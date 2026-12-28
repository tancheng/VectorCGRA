"""
=========================================================================
NoCAccelWrapperRTL.py
=========================================================================
Accelerator personality on top of the shared inter-CGRA NoC network
interface (noc/NoCNiRTL). It adapts any NoC-agnostic accelerator RTL to
the Multi-CGRA inter-CGRA NoC (`InterCgraPktType`), exactly the way
ControllerRTL adapts a CGRA:

  CGRA node        = NoCNiRTL + ControllerRTL personality
  Accelerator node = NoCNiRTL + NoCAccelWrapperRTL personality (this file)

NoCNiRTL owns everything VC-related: the class -> VC map
(lib/util/common.py: noc_vc_of_class), per-VC ingress decode and
queues, per-VC egress arbitration, the address -> node LUT and the 2D
header encoding. This file only translates between NoC packets and the
accelerator's val/rdy ports; only its port shape (scalar vs per-VC
list) and the informational vc_id field depend on num_noc_vcs.

Inbound (NoC -> Accelerator; NoCNiRTL keeps control, response, and
stream in separate ingress queues so a busy accelerator cannot
head-of-line block the other classes):
  - CMD_CONFIG           -> send_cfg_write (reg_addr=data_addr, data=data)
  - CMD_LAUNCH           -> send_launch (b1(1))
  - CMD_LOAD_RESPONSE    -> send_mem_rd_resp (addr=data_addr, data=data)
  - CMD_STREAM_DATA      -> send_stream_data (when enable_stream_ports=True)
  CMD_CONFIG / CMD_LAUNCH are the same opcodes CGRA nodes use; the payload
  meaning is defined by the destination node (see lib/cmd_type.py). On an
  accelerator node, CMD_CONFIG carries a CSR write rather than a ctrl word.
  Any other command is drained and dropped, including memory requests
  (an accelerator never serves them).

NI-reserved CSR (never forwarded to the accelerator):
  - data_addr == all ones (see ni_stream_route_reg()): CMD_CONFIG sets the
    outbound stream destination node to data (when enable_stream_ports);
    silently consumed otherwise. Accelerator CSRs therefore use
    data_addr in [0, 2**DataAddrType.nbits - 2].

Outbound (Accelerator -> NoC):
  - recv_mem_rd_req (addr)        -> CMD_LOAD_REQUEST  (Req class, addr-routed)
  - recv_mem_wr_req (addr, data)  -> CMD_STORE_REQUEST (Req class, addr-routed)
  - recv_done (b1)                -> CMD_COMPLETE      (Ctrl class, to the
                                     launching host; held while stores
                                     are pending)
  - recv_stream_data (data)       -> CMD_STREAM_DATA   (Req class, when enabled)

  Stream tokens are posted writes and belong to the Req class like
  stores. A consumer that stops draining send_stream_data backpressures
  the Req VC toward it; a dedicated stream VC or end-to-end stream
  credits is a follow-up.

  Like ControllerRTL, the wrapper latches the src node of the latest
  accepted CMD_LAUNCH (launch_host_id) and sends CMD_COMPLETE back there,
  so with several host bridges (MeshMultiCgraTemplateRTL host_node_ids)
  the completion returns to whichever host launched the job.
  cpu_node_id is only a reset default: the CMD_COMPLETE destination
  before any CMD_LAUNCH, and the stream destination before the stream
  route CSR is written.

Accelerator-side contract:
  Every recv_mem_wr_req handshake belonging to a job must occur no later
  than that job's recv_done handshake (the same cycle is allowed). A store
  handed off after done is outside the job and may trail CMD_COMPLETE.

CMD_COMPLETE semantics ("injection complete", same as CGRA tiles):
  CMD_COMPLETE is emitted only after every store accepted at
  recv_mem_wr_req has left this node's NoC egress port (NoCNiRTL's
  store_egress_fire). It does NOT guarantee that the destination
  DataMemControllerRTL has committed the store to its SPM bank: the
  fabric has no store acknowledgement today (#382), and with
  num_noc_vcs > 1 CMD_COMPLETE (Ctrl VC) can even overtake an injected
  store (Req VC) in the mesh. CGRA tiles issuing remote stores provide
  the same (injection-level) guarantee for their own CMD_COMPLETE. A host
  that must observe the results through a different NoC path is
  responsible for its own visibility fence.

Out of scope for this shell (integration responsibilities):
  - Partial reset: resetting only the wrapper/accelerator does not retire
    stores, load responses, or CMD_COMPLETE packets already in the fabric,
    a memory controller, or the CPU queue. Packets carry no job identity,
    so the integration must quiesce the node before reusing it (#383).
  - Configuration-phase pacing: the control-queue pacing contract below
    also applies before CMD_LAUNCH if the accelerator may issue memory
    reads while still accepting CMD_CONFIG CSR writes.

Author : Cheng Tan
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3_net.channel.ChannelRTL import ChannelRTL

from ..lib.cmd_type import (CMD_COMPLETE, CMD_CONFIG, CMD_LAUNCH,
                            CMD_LOAD_REQUEST, CMD_LOAD_RESPONSE,
                            CMD_STORE_REQUEST, CMD_STREAM_DATA)
from ..lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                            mk_accel_mem_wr_req, mk_cgra_id_type)
from ..lib.util.common import kVcCtrl, kVcReq, noc_vc_of_class
from ..lib.util.data_struct_attr import (kAttrCmd, kAttrData, kAttrDataAddr,
                                         kAttrPayload, kAttrVcId)
from ..noc.NoCNiRTL import NoCNiRTL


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
                num_noc_vcs = 1):

    # Derived types from InterCgraPktType.
    CgraPayloadType = InterCgraPktType.get_field_type(kAttrPayload)
    CmdType         = CgraPayloadType.get_field_type(kAttrCmd)
    DataType        = CgraPayloadType.get_field_type(kAttrData)
    DataAddrType    = CgraPayloadType.get_field_type(kAttrDataAddr)
    VcIdType        = InterCgraPktType.get_field_type(kAttrVcId)
    CgraIdType      = mk_cgra_id_type(multi_cgra_columns, multi_cgra_rows)

    AccelCfgWriteType  = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrReqType  = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdRespType = mk_accel_mem_rd_resp(DataAddrType, DataType)

    # vc_id field written into outbound packets. Informational only (the
    # mesh routes by port index), except on the legacy 1-VC
    # RingNetworkRTL, which reads it for its dateline; there the historic
    # class values (Ctrl = 0, Req = 1, stream = 0) are kept.
    kFieldVcCtrl   = VcIdType(kVcCtrl if num_noc_vcs == 1 else
                              noc_vc_of_class(kVcCtrl, num_noc_vcs))
    kFieldVcReq    = VcIdType(kVcReq  if num_noc_vcs == 1 else
                              noc_vc_of_class(kVcReq, num_noc_vcs))
    kFieldVcStream = VcIdType(0       if num_noc_vcs == 1 else
                              noc_vc_of_class(kVcReq, num_noc_vcs))

    # NI-reserved CSR index (all ones), never forwarded to the accelerator.
    kNiRegStreamRoute = ni_stream_route_reg(DataAddrType)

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
    else:
      s.recv_from_inter_cgra_noc = [RecvIfcRTL(InterCgraPktType)
                                    for _ in range(num_noc_vcs)]
      s.send_to_inter_cgra_noc   = [SendIfcRTL(InterCgraPktType)
                                    for _ in range(num_noc_vcs)]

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

    #---------------------------------------------------------------------
    # Shared NoC network interface
    #   recv_ctrl: [0] done
    #   recv_req:  [0] ld_req, [1] st_req, ([2] stream)
    #   recv_resp: none (an accelerator never answers memory requests)
    # The 2-entry control and response ingress queues live in the NI.
    # Producer contract (num_noc_vcs == 1 only): every class shares one
    # ejection port, so a full control queue would stall responses. A
    # host job batch consists of zero or more CMD_CONFIG packets followed
    # by one terminal CMD_LAUNCH. After sending CMD_LAUNCH and before
    # receiving CMD_COMPLETE, the host must keep total in-flight/unconsumed
    # control packets (CMD_CONFIG + CMD_LAUNCH combined) strictly <= the
    # control queue depth (2) (typically 0 by waiting for CMD_COMPLETE
    # before starting the next batch), matching ControllerRTL's contract.
    # With num_noc_vcs > 1 control backpressure stays on the Ctrl VC.
    #---------------------------------------------------------------------
    s.ni = NoCNiRTL(InterCgraPktType,
                    multi_cgra_rows,
                    multi_cgra_columns,
                    controller2addr_map,
                    idTo2d_map,
                    num_noc_vcs     = num_noc_vcs,
                    num_ctrl_egress = 1,
                    num_req_egress  = 3 if enable_stream_ports else 2,
                    num_resp_egress = 0,
                    serve_ctrl      = True,
                    serve_req       = enable_stream_ports,
                    serve_resp      = True,
                    ctrl_ingress_q  = 2,
                    req_ingress_q   = 2 if enable_stream_ports else 0,
                    resp_ingress_q  = 2)
    s.ni.node_id //= s.node_id

    if num_noc_vcs == 1:
      s.recv_from_inter_cgra_noc //= s.ni.recv_from_inter_cgra_noc
      s.send_to_inter_cgra_noc   //= s.ni.send_to_inter_cgra_noc
    else:
      for v in range(num_noc_vcs):
        s.recv_from_inter_cgra_noc[v] //= s.ni.recv_from_inter_cgra_noc[v]
        s.send_to_inter_cgra_noc[v]   //= s.ni.send_to_inter_cgra_noc[v]

    # 1-cycle timing-isolation channels on the accelerator's outbound paths.
    s.rd_req_q = ChannelRTL(DataAddrType, latency = 1)
    s.wr_req_q = ChannelRTL(AccelMemWrReqType, latency = 1)
    s.done_q   = ChannelRTL(b1, latency = 1)

    s.rd_req_q.recv //= s.recv_mem_rd_req
    s.wr_req_q.recv //= s.recv_mem_wr_req
    s.done_q.recv   //= s.recv_done

    if enable_stream_ports:
      s.stream_out_q = ChannelRTL(DataType, latency = 1)
      s.stream_out_q.recv //= s.recv_stream_data

    #---------------------------------------------------------------------
    # Plane 1: Response ingress (CMD_LOAD_RESPONSE -> send_mem_rd_resp)
    # Independent of control backpressure. Other response-class commands
    # (e.g. global-reduce responses) are drained.
    #---------------------------------------------------------------------
    s.resp_is_ld = Wire(b1)

    @update
    def up_resp_decode():
      s.resp_is_ld @= (s.ni.send_resp.msg.payload.cmd ==
                       CmdType(CMD_LOAD_RESPONSE))

    s.send_mem_rd_resp.msg.addr //= s.ni.send_resp.msg.payload.data_addr
    s.send_mem_rd_resp.msg.data //= s.ni.send_resp.msg.payload.data

    @update
    def up_resp_fwd():
      s.send_mem_rd_resp.val @= s.ni.send_resp.val & s.resp_is_ld

    @update
    def up_resp_rdy():
      s.ni.send_resp.rdy @= ~s.resp_is_ld | s.send_mem_rd_resp.rdy

    #---------------------------------------------------------------------
    # Plane 1b: Stream ingress (CMD_STREAM_DATA -> send_stream_data)
    # Memory requests that reach an accelerator are drained.
    #---------------------------------------------------------------------
    if enable_stream_ports:
      s.req_is_stream = Wire(b1)

      @update
      def up_stream_in_decode():
        s.req_is_stream @= (s.ni.send_req.msg.payload.cmd ==
                            CmdType(CMD_STREAM_DATA))

      s.send_stream_data.msg //= s.ni.send_req.msg.payload.data

      @update
      def up_stream_in_fwd():
        s.send_stream_data.val @= s.ni.send_req.val & s.req_is_stream

      @update
      def up_stream_in_rdy():
        s.ni.send_req.rdy @= ~s.req_is_stream | s.send_stream_data.rdy

    #---------------------------------------------------------------------
    # Plane 2: Control decode (CMD_CONFIG -> CSR write, CMD_LAUNCH -> launch)
    # A CMD_CONFIG to the NI-reserved CSR (data_addr all ones) is consumed
    # here and never forwarded to the accelerator.
    #---------------------------------------------------------------------
    s.ctrl_is_cfg    = Wire(b1)
    s.ctrl_is_ni_reg = Wire(b1)
    s.ctrl_is_launch = Wire(b1)

    @update
    def up_ctrl_decode():
      cmd    = s.ni.send_ctrl.msg.payload.cmd
      ni_reg = (s.ni.send_ctrl.msg.payload.data_addr ==
                DataAddrType(kNiRegStreamRoute))
      s.ctrl_is_cfg    @= (cmd == CmdType(CMD_CONFIG)) & ~ni_reg
      s.ctrl_is_ni_reg @= (cmd == CmdType(CMD_CONFIG)) & ni_reg
      s.ctrl_is_launch @= (cmd == CmdType(CMD_LAUNCH))

    s.send_cfg_write.msg.reg_addr //= s.ni.send_ctrl.msg.payload.data_addr
    s.send_cfg_write.msg.data     //= s.ni.send_ctrl.msg.payload.data
    s.send_launch.msg             //= b1(1)

    @update
    def up_ctrl_fwd():
      s.send_cfg_write.val @= s.ni.send_ctrl.val & s.ctrl_is_cfg
      s.send_launch.val    @= s.ni.send_ctrl.val & s.ctrl_is_launch

    @update
    def up_ctrl_rdy():
      # NI-reserved CSR writes (and anything else) are consumed immediately.
      s.ni.send_ctrl.rdy @= (
          (s.ctrl_is_cfg    & s.send_cfg_write.rdy) |
          (s.ctrl_is_launch & s.send_launch.rdy) |
          (~s.ctrl_is_cfg & ~s.ctrl_is_launch))

    # Return address for CMD_COMPLETE: src of the latest accepted
    # CMD_LAUNCH (same policy as ControllerRTL.launch_host_id).
    s.launch_host_id = Wire(CgraIdType)

    @update_ff
    def up_launch_host_id():
      if s.reset:
        s.launch_host_id <<= CgraIdType(cpu_node_id)
      elif s.send_launch.val & s.send_launch.rdy:
        s.launch_host_id <<= s.ni.send_ctrl.msg.src

    if enable_stream_ports:
      s.stream_dst_node = Wire(CgraIdType)

      @update_ff
      def up_stream_route():
        if s.reset:
          s.stream_dst_node <<= CgraIdType(cpu_node_id)
        elif s.ni.send_ctrl.val & s.ni.send_ctrl.rdy & s.ctrl_is_ni_reg:
          s.stream_dst_node <<= trunc(s.ni.send_ctrl.msg.payload.data.payload,
                                      CgraIdType)

    #---------------------------------------------------------------------
    # Plane 3: Egress packet encoding (one pure-forward block per port)
    # Every packet starts from an all-zero InterCgraPktType and only the
    # payload, vc_id and (for non-memory packets) dst are set here.
    # NoCNiRTL stamps src / src_x / src_y, resolves dst for address-routed
    # loads and stores, and fills dst_x / dst_y.
    #---------------------------------------------------------------------
    s.zero_noc_pkt = Wire(InterCgraPktType)
    s.zero_noc_pkt //= InterCgraPktType()

    # Remote SPM load request (Req class, address-routed by the NI).
    @update
    def up_ld_pkt():
      s.ni.recv_req[0].msg                   @= s.zero_noc_pkt
      s.ni.recv_req[0].msg.vc_id             @= kFieldVcReq
      s.ni.recv_req[0].msg.payload.cmd       @= CmdType(CMD_LOAD_REQUEST)
      s.ni.recv_req[0].msg.payload.data_addr @= s.rd_req_q.send.msg

    # Remote SPM store request (Req class, address-routed by the NI).
    @update
    def up_st_pkt():
      s.ni.recv_req[1].msg                   @= s.zero_noc_pkt
      s.ni.recv_req[1].msg.vc_id             @= kFieldVcReq
      s.ni.recv_req[1].msg.payload.cmd       @= CmdType(CMD_STORE_REQUEST)
      s.ni.recv_req[1].msg.payload.data      @= s.wr_req_q.send.msg.data
      s.ni.recv_req[1].msg.payload.data_addr @= s.wr_req_q.send.msg.addr

    # Completion notification to the launching host (Ctrl class).
    @update
    def up_done_pkt():
      s.ni.recv_ctrl[0].msg             @= s.zero_noc_pkt
      s.ni.recv_ctrl[0].msg.dst         @= s.launch_host_id
      s.ni.recv_ctrl[0].msg.vc_id       @= kFieldVcCtrl
      s.ni.recv_ctrl[0].msg.payload.cmd @= CmdType(CMD_COMPLETE)

    s.ni.recv_req[0].val //= s.rd_req_q.send.val
    s.rd_req_q.send.rdy  //= s.ni.recv_req[0].rdy
    s.ni.recv_req[1].val //= s.wr_req_q.send.val
    s.wr_req_q.send.rdy  //= s.ni.recv_req[1].rdy

    # Zero-copy stream token to the configured node (Req class).
    if enable_stream_ports:
      @update
      def up_stream_pkt():
        s.ni.recv_req[2].msg              @= s.zero_noc_pkt
        s.ni.recv_req[2].msg.dst          @= s.stream_dst_node
        s.ni.recv_req[2].msg.vc_id        @= kFieldVcStream
        s.ni.recv_req[2].msg.payload.cmd  @= CmdType(CMD_STREAM_DATA)
        s.ni.recv_req[2].msg.payload.data @= s.stream_out_q.send.msg

      s.ni.recv_req[2].val    //= s.stream_out_q.send.val
      s.stream_out_q.send.rdy //= s.ni.recv_req[2].rdy

    #---------------------------------------------------------------------
    # Plane 4: Store-drain gate for CMD_COMPLETE
    # pending_stores counts stores accepted at recv_mem_wr_req that have
    # not yet exited the NI's Req VC egress port (across wr_req_q and the
    # NI egress arbiter). CMD_COMPLETE is held until it reaches zero, so
    # it is never injected ahead of a buffered store. This is an
    # injection-level guarantee, not destination commit (see the module
    # docstring).
    #---------------------------------------------------------------------
    PendingStoreCntType = mk_bits(4)
    s.pending_stores    = Wire(PendingStoreCntType)
    s.no_pending_stores = Wire(b1)
    s.wr_enq            = Wire(b1)
    s.wr_deq            = Wire(b1)

    s.wr_deq //= s.ni.store_egress_fire

    @update
    def up_store_events():
      s.wr_enq @= s.recv_mem_wr_req.val & s.recv_mem_wr_req.rdy
      s.no_pending_stores @= (s.pending_stores == PendingStoreCntType(0))

    @update
    def up_complete_fwd():
      s.ni.recv_ctrl[0].val @= s.done_q.send.val & s.no_pending_stores

    @update
    def up_complete_rdy():
      s.done_q.send.rdy @= s.ni.recv_ctrl[0].rdy & s.no_pending_stores

    @update_ff
    def up_pending_stores():
      if s.reset:
        s.pending_stores <<= PendingStoreCntType(0)
      elif s.wr_enq & ~s.wr_deq:
        s.pending_stores <<= s.pending_stores + PendingStoreCntType(1)
      elif ~s.wr_enq & s.wr_deq:
        s.pending_stores <<= s.pending_stores - PendingStoreCntType(1)

  def line_trace(s):
    return (f"ni:[{s.ni.line_trace()}] | "
            f"cfg:{s.send_cfg_write} | "
            f"launch:{s.send_launch} | "
            f"rd_req:{s.recv_mem_rd_req} | "
            f"rd_resp:{s.send_mem_rd_resp} | "
            f"wr_req:{s.recv_mem_wr_req} | "
            f"done:{s.recv_done}")

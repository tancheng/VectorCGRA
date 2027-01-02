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
  Any other command is drained and dropped. By default this includes
  memory requests: a default accelerator is only a memory master.

Memory-home mode (opt-in, local_spm_words > 0, #411):
  The node owns a globally addressable SPM of local_spm_words words and
  serves the address range the template assigns to it in
  controller2addr_map (address_lower / address_upper, like a CGRA):
  - CMD_LOAD_REQUEST  -> reads the SPM and returns CMD_LOAD_RESPONSE to
                         the requester (dst = src, dst_tile_id =
                         src_tile_id, remote_src_port echoed), exactly
                         like DataMemControllerRTL does for a CGRA
  - CMD_STORE_REQUEST -> writes the SPM
  The accelerator core keeps its single set of memory ports: requests
  whose address falls in [address_lower, address_upper] are served by
  the local SPM without a NoC round trip, all others go to the NoC as
  before. Read responses may therefore return out of order (local
  before remote); each carries its address. NoC stores have priority
  on the single SPM write port, so the Req VC keeps draining; local
  stores wait. CMD_COMPLETE also waits for local stores to commit.
  As for remote memory, the read and write channels are not ordered
  against each other, so within one job a read may overtake an earlier
  write to the same address (a later job, after CMD_COMPLETE, sees it).
  The default (local_spm_words = 0) build is unchanged: no SPM, no
  address ports, and the same NoCNiRTL profile.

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

  In memory-home mode, requests inside the node's own address range are
  served by the local SPM instead (see above).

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
from pymtl3.stdlib.basic_rtl import RegisterFile
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3_net.channel.ChannelRTL import ChannelRTL

from ..lib.cmd_type import (CMD_COMPLETE, CMD_CONFIG, CMD_LAUNCH,
                            CMD_LOAD_REQUEST, CMD_LOAD_RESPONSE,
                            CMD_STORE_ACK, CMD_STORE_REQUEST,
                            CMD_STREAM_DATA, JOB_EPOCH_NBITS,
                            STORE_ACK_OPAQUE_BIT)
from ..lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                            mk_accel_mem_wr_req, mk_cgra_id_type)
from ..lib.util.common import kVcCtrl, kVcReq, kVcResp, noc_vc_of_class
from ..lib.util.data_struct_attr import (kAttrCmd, kAttrData, kAttrDataAddr,
                                         kAttrOpaque, kAttrPayload, kAttrVcId)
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
                cpu_node_id         = 0,
                enable_stream_ports = False,
                num_noc_vcs         = 1,
                local_spm_words     = 0):

    # Derived types from InterCgraPktType.
    CgraPayloadType = InterCgraPktType.get_field_type(kAttrPayload)
    CmdType         = CgraPayloadType.get_field_type(kAttrCmd)
    DataType        = CgraPayloadType.get_field_type(kAttrData)
    DataAddrType    = CgraPayloadType.get_field_type(kAttrDataAddr)
    OpqType         = InterCgraPktType.get_field_type(kAttrOpaque)
    EpochType       = mk_bits(JOB_EPOCH_NBITS)
    kStoreAckOpaque = OpqType(1 << STORE_ACK_OPAQUE_BIT)
    VcIdType        = InterCgraPktType.get_field_type(kAttrVcId)
    CgraIdType      = mk_cgra_id_type(multi_cgra_columns, multi_cgra_rows)

    AccelCfgWriteType  = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrReqType  = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdRespType = mk_accel_mem_rd_resp(DataAddrType, DataType)

    # Memory-home mode (#411). The template reads serves_mem_req to decide
    # whether this node may own an address range in controller2addr_map,
    # and checks that the range holds exactly local_spm_words words.
    mem_home = local_spm_words > 0
    # The NI's Req ingress (send_req) is used by the stream port and/or the
    # memory-home SPM; in the default build it is drained inside the NI.
    serve_req = enable_stream_ports or mem_home
    s.serves_mem_req  = mem_home
    s.local_spm_words = local_spm_words
    if mem_home:
      assert local_spm_words >= 2 and \
          (local_spm_words & (local_spm_words - 1)) == 0, \
          f'local_spm_words ({local_spm_words}) must be a power of 2 >= 2'
      assert local_spm_words <= (1 << DataAddrType.nbits), \
          f'local_spm_words ({local_spm_words}) exceeds the address space'
      spm_idx_nbits = clog2(local_spm_words)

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
    # Load responses (memory-home only). On 1 VC they keep vc_id = 0,
    # the value DataMemControllerRTL leaves in its responses.
    kFieldVcResp   = VcIdType(0 if num_noc_vcs == 1 else
                              noc_vc_of_class(kVcResp, num_noc_vcs))

    #---------------------------------------------------------------------
    # Interfaces
    #---------------------------------------------------------------------
    # Node identity on the Multi-CGRA NoC.
    s.node_id = InPort(CgraIdType)

    # Address range served by the local SPM (memory-home only), driven
    # by the template from controller2addr_map like a CGRA's.
    if mem_home:
      s.address_lower = InPort(DataAddrType)
      s.address_upper = InPort(DataAddrType)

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
    #   recv_resp: none by default; [0] ld_resp in memory-home mode
    #   send_req:  stream and/or memory-home only (CMD_STREAM_DATA to the
    #              stream port, NoC LOAD/STORE into the local SPM), behind
    #              a 2-entry ingress queue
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
                    num_resp_egress = 1 if mem_home else 0,
                    serve_ctrl      = True,
                    serve_req       = serve_req,
                    serve_resp      = True,
                    ctrl_ingress_q  = 2,
                    req_ingress_q   = 2 if serve_req else 0,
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

    s.rd_req_q.recv     //= s.recv_mem_rd_req
    s.wr_req_q.recv.msg //= s.recv_mem_wr_req.msg
    s.done_q.recv       //= s.recv_done

    if enable_stream_ports:
      s.stream_out_q = ChannelRTL(DataType, latency = 1)
      s.stream_out_q.recv //= s.recv_stream_data

    # Memory-home SPM: read port 0 serves the NoC, read port 1 the local
    # accelerator, and the single write port is shared (NoC first).
    if mem_home:
      s.spm        = RegisterFile(DataType, local_spm_words,
                                  rd_ports = 2, wr_ports = 1)
      s.local_rd_q = ChannelRTL(AccelMemRdRespType, latency = 1)

    #---------------------------------------------------------------------
    # Plane 1: Response ingress (CMD_LOAD_RESPONSE -> send_mem_rd_resp,
    # CMD_STORE_ACK -> pending_stores decrement). Independent of control
    # backpressure. Responses whose low 7-bit epoch tag does not match the
    # active job's `job_epoch` (#383) and other response-class commands are
    # silently drained and dropped.
    #---------------------------------------------------------------------
    s.job_epoch        = Wire(EpochType)
    s.resp_epoch_match = Wire(b1)
    s.resp_is_ld       = Wire(b1)
    s.resp_is_st_ack   = Wire(b1)

    @update
    def up_resp_decode():
      cmd = s.ni.send_resp.msg.payload.cmd
      s.resp_epoch_match @= (s.ni.send_resp.msg.opaque[0:JOB_EPOCH_NBITS] ==
                             s.job_epoch)
      s.resp_is_ld       @= ((cmd == CmdType(CMD_LOAD_RESPONSE)) &
                             s.resp_epoch_match)
      s.resp_is_st_ack   @= ((cmd == CmdType(CMD_STORE_ACK)) &
                             s.resp_epoch_match)

    if not mem_home:
      s.send_mem_rd_resp.msg.addr //= s.ni.send_resp.msg.payload.data_addr
      s.send_mem_rd_resp.msg.data //= s.ni.send_resp.msg.payload.data

      @update
      def up_resp_fwd():
        s.send_mem_rd_resp.val @= s.ni.send_resp.val & s.resp_is_ld

      @update
      def up_resp_rdy():
        s.ni.send_resp.rdy @= ~s.resp_is_ld | s.send_mem_rd_resp.rdy

    else:
      # Two read-response sources: remote (NoC) and the local SPM. The
      # NoC response wins so the Resp VC never waits on local reads.
      s.resp_ni_ld = Wire(b1)

      @update
      def up_resp_fwd_mem_home():
        s.resp_ni_ld @= s.ni.send_resp.val & s.resp_is_ld
        s.send_mem_rd_resp.val @= s.resp_ni_ld | s.local_rd_q.send.val
        if s.resp_ni_ld:
          s.send_mem_rd_resp.msg.addr @= s.ni.send_resp.msg.payload.data_addr
          s.send_mem_rd_resp.msg.data @= s.ni.send_resp.msg.payload.data
        else:
          s.send_mem_rd_resp.msg.addr @= s.local_rd_q.send.msg.addr
          s.send_mem_rd_resp.msg.data @= s.local_rd_q.send.msg.data

      @update
      def up_resp_rdy_mem_home():
        s.ni.send_resp.rdy    @= ~s.resp_is_ld | s.send_mem_rd_resp.rdy
        s.local_rd_q.send.rdy @= s.send_mem_rd_resp.rdy & ~s.resp_ni_ld

    #---------------------------------------------------------------------
    # Req ingress ready (stream and/or memory-home). Each consumer of
    # send_req only holds back the commands it owns: STREAM_DATA waits on
    # send_stream_data, LOAD_REQUEST on the Resp egress; stores and any
    # other Req-class command are taken at once.
    #---------------------------------------------------------------------
    if serve_req:
      s.req_rdy_stream = Wire(b1)
      s.req_rdy_mem    = Wire(b1)
      if not enable_stream_ports:
        s.req_rdy_stream //= b1(1)
      if not mem_home:
        s.req_rdy_mem    //= b1(1)

      @update
      def up_req_ingress_rdy():
        s.ni.send_req.rdy @= s.req_rdy_stream & s.req_rdy_mem

    #---------------------------------------------------------------------
    # Plane 1b: Stream ingress (CMD_STREAM_DATA -> send_stream_data)
    # LOAD/STORE requests are served in memory-home mode (Plane 3b) and
    # drained otherwise.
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
        s.req_rdy_stream @= ~s.req_is_stream | s.send_stream_data.rdy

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

    # Return address and 7-bit job/epoch tag (#383) latched from the latest
    # accepted CMD_LAUNCH (same policy as ControllerRTL.launch_host_id).
    s.launch_host_id = Wire(CgraIdType)

    @update_ff
    def up_launch_host_id():
      if s.reset:
        s.launch_host_id <<= CgraIdType(cpu_node_id)
        s.job_epoch      <<= EpochType(0)
      elif s.send_launch.val & s.send_launch.rdy:
        s.launch_host_id <<= s.ni.send_ctrl.msg.src
        s.job_epoch      <<= s.ni.send_ctrl.msg.opaque[0:JOB_EPOCH_NBITS]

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
    # Carries the latched 7-bit job_epoch in opaque[0:7] (#383).
    @update
    def up_ld_pkt():
      s.ni.recv_req[0].msg                   @= s.zero_noc_pkt
      s.ni.recv_req[0].msg.vc_id             @= kFieldVcReq
      s.ni.recv_req[0].msg.opaque            @= zext(s.job_epoch, OpqType)
      s.ni.recv_req[0].msg.payload.cmd       @= CmdType(CMD_LOAD_REQUEST)
      s.ni.recv_req[0].msg.payload.data_addr @= s.rd_req_q.send.msg

    # Remote SPM store request (Req class, address-routed by the NI).
    # Sets opaque[STORE_ACK_OPAQUE_BIT] = 1 (#382) and carries job_epoch
    # in opaque[0:7] (#383).
    @update
    def up_st_pkt():
      s.ni.recv_req[1].msg                   @= s.zero_noc_pkt
      s.ni.recv_req[1].msg.vc_id             @= kFieldVcReq
      s.ni.recv_req[1].msg.opaque            @= (kStoreAckOpaque |
                                                 zext(s.job_epoch, OpqType))
      s.ni.recv_req[1].msg.payload.cmd       @= CmdType(CMD_STORE_REQUEST)
      s.ni.recv_req[1].msg.payload.data      @= s.wr_req_q.send.msg.data
      s.ni.recv_req[1].msg.payload.data_addr @= s.wr_req_q.send.msg.addr

    # Completion notification to the launching host (Ctrl class), carrying
    # the latched job_epoch in opaque[0:7] so the host can match jobs (#383).
    @update
    def up_done_pkt():
      s.ni.recv_ctrl[0].msg             @= s.zero_noc_pkt
      s.ni.recv_ctrl[0].msg.dst         @= s.launch_host_id
      s.ni.recv_ctrl[0].msg.vc_id       @= kFieldVcCtrl
      s.ni.recv_ctrl[0].msg.opaque      @= zext(s.job_epoch, OpqType)
      s.ni.recv_ctrl[0].msg.payload.cmd @= CmdType(CMD_COMPLETE)

    if not mem_home:
      s.ni.recv_req[0].val //= s.rd_req_q.send.val
      s.rd_req_q.send.rdy  //= s.ni.recv_req[0].rdy
      s.ni.recv_req[1].val //= s.wr_req_q.send.val
      s.wr_req_q.send.rdy  //= s.ni.recv_req[1].rdy

    else:
      #-------------------------------------------------------------------
      # Plane 3a (memory-home): steer the accelerator's own requests
      # Addresses inside [address_lower, address_upper] go to the local
      # SPM; everything else goes to the NoC exactly as in default mode.
      #-------------------------------------------------------------------
      s.rd_is_local   = Wire(b1)
      s.wr_is_local   = Wire(b1)
      s.noc_st_val    = Wire(b1)
      s.local_wr_fire = Wire(b1)

      @update
      def up_local_decode():
        s.rd_is_local @= ((s.rd_req_q.send.msg >= s.address_lower) &
                          (s.rd_req_q.send.msg <= s.address_upper))
        s.wr_is_local @= ((s.wr_req_q.send.msg.addr >= s.address_lower) &
                          (s.wr_req_q.send.msg.addr <= s.address_upper))

      # Local read: SPM read port 1 -> 1-cycle response channel.
      s.spm.raddr[1]             //= s.rd_req_q.send.msg[0:spm_idx_nbits]
      s.local_rd_q.recv.msg.addr //= s.rd_req_q.send.msg
      s.local_rd_q.recv.msg.data //= s.spm.rdata[1]

      @update
      def up_req_steer_fwd():
        s.ni.recv_req[0].val  @= s.rd_req_q.send.val & ~s.rd_is_local
        s.local_rd_q.recv.val @= s.rd_req_q.send.val &  s.rd_is_local
        s.ni.recv_req[1].val  @= s.wr_req_q.send.val & ~s.wr_is_local

      @update
      def up_req_steer_rdy():
        if s.rd_is_local:
          s.rd_req_q.send.rdy @= s.local_rd_q.recv.rdy
        else:
          s.rd_req_q.send.rdy @= s.ni.recv_req[0].rdy
        if s.wr_is_local:
          s.wr_req_q.send.rdy @= ~s.noc_st_val
        else:
          s.wr_req_q.send.rdy @= s.ni.recv_req[1].rdy

      #-------------------------------------------------------------------
      # Plane 3b (memory-home): serve NoC LOAD/STORE requests
      # The region is a power-of-2 block aligned to its size (NoCNiRTL
      # checks this), so the SPM index is the low address bits, i.e.
      # addr - address_lower.
      #-------------------------------------------------------------------
      s.req_is_ld      = Wire(b1)
      s.req_is_st      = Wire(b1)
      s.req_st_ack     = Wire(b1)
      s.noc_st_fire    = Wire(b1)

      @update
      def up_req_decode():
        s.req_is_ld  @= (s.ni.send_req.msg.payload.cmd ==
                         CmdType(CMD_LOAD_REQUEST))
        s.req_is_st  @= (s.ni.send_req.msg.payload.cmd ==
                         CmdType(CMD_STORE_REQUEST))
        s.req_st_ack @= (s.req_is_st &
                         s.ni.send_req.msg.opaque[STORE_ACK_OPAQUE_BIT])

      s.spm.raddr[0] //= s.ni.send_req.msg.payload.data_addr[0:spm_idx_nbits]

      # CMD_LOAD_RESPONSE / CMD_STORE_ACK back to the requester (Resp class).
      # The NI stamps src / src_x / src_y and resolves dst_x / dst_y from dst.
      @update
      def up_ld_resp_pkt():
        s.ni.recv_resp[0].msg                   @= s.zero_noc_pkt
        s.ni.recv_resp[0].msg.dst               @= s.ni.send_req.msg.src
        s.ni.recv_resp[0].msg.dst_tile_id       @= \
            s.ni.send_req.msg.src_tile_id
        s.ni.recv_resp[0].msg.remote_src_port   @= \
            s.ni.send_req.msg.remote_src_port
        s.ni.recv_resp[0].msg.opaque            @= s.ni.send_req.msg.opaque
        s.ni.recv_resp[0].msg.vc_id             @= kFieldVcResp
        if s.req_st_ack:
          s.ni.recv_resp[0].msg.payload.cmd     @= CmdType(CMD_STORE_ACK)
        else:
          s.ni.recv_resp[0].msg.payload.cmd     @= CmdType(CMD_LOAD_RESPONSE)
          s.ni.recv_resp[0].msg.payload.data    @= s.spm.rdata[0]
        s.ni.recv_resp[0].msg.payload.data_addr @= \
            s.ni.send_req.msg.payload.data_addr

      @update
      def up_req_serve_fwd():
        s.ni.recv_resp[0].val @= s.ni.send_req.val & (s.req_is_ld | s.req_st_ack)
        s.noc_st_val          @= s.ni.send_req.val & s.req_is_st
        s.noc_st_fire         @= s.noc_st_val & (~s.req_st_ack | s.ni.recv_resp[0].rdy)

      # Loads and ack-requested stores wait for the Resp egress; unacked
      # stores take the write port immediately; other Req packets drain.
      @update
      def up_req_serve_rdy():
        s.req_rdy_mem @= ~(s.req_is_ld | s.req_st_ack) | s.ni.recv_resp[0].rdy

      # Single SPM write port: a NoC store wins over a local store.
      @update
      def up_spm_write():
        s.local_wr_fire @= (s.wr_req_q.send.val & s.wr_is_local &
                            ~s.noc_st_val)
        s.spm.wen[0] @= s.noc_st_fire | s.local_wr_fire
        if s.noc_st_fire:
          s.spm.waddr[0] @= \
              s.ni.send_req.msg.payload.data_addr[0:spm_idx_nbits]
          s.spm.wdata[0] @= s.ni.send_req.msg.payload.data
        else:
          s.spm.waddr[0] @= s.wr_req_q.send.msg.addr[0:spm_idx_nbits]
          s.spm.wdata[0] @= s.wr_req_q.send.msg.data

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
    # Plane 4: Store-commit gate for CMD_COMPLETE (#382)
    # pending_stores counts stores accepted at recv_mem_wr_req that have
    # not yet committed: remote stores leave the count when CMD_STORE_ACK
    # returns on Resp VC, and (in memory-home mode) local stores leave the
    # count when they commit to the local SPM. CMD_COMPLETE is held until
    # pending_stores reaches zero, guaranteeing destination commit before
    # the host observes completion.
    #---------------------------------------------------------------------
    PendingStoreCntType = mk_bits(8)
    s.pending_stores      = Wire(PendingStoreCntType)
    s.no_pending_stores   = Wire(b1)
    s.pending_stores_full = Wire(b1)
    s.wr_enq              = Wire(b1)
    s.wr_deq              = Wire(b1)

    @update
    def up_store_events():
      s.no_pending_stores   @= (s.pending_stores == PendingStoreCntType(0))
      s.pending_stores_full @= (s.pending_stores == PendingStoreCntType(255))
      s.wr_req_q.recv.val   @= s.recv_mem_wr_req.val & ~s.pending_stores_full
      s.recv_mem_wr_req.rdy @= s.wr_req_q.recv.rdy & ~s.pending_stores_full
      s.wr_enq              @= s.recv_mem_wr_req.val & s.recv_mem_wr_req.rdy
      s.wr_deq              @= (s.ni.send_resp.val & s.ni.send_resp.rdy &
                                s.resp_is_st_ack)

    @update
    def up_complete_fwd():
      s.ni.recv_ctrl[0].val @= s.done_q.send.val & s.no_pending_stores

    @update
    def up_complete_rdy():
      s.done_q.send.rdy @= s.ni.recv_ctrl[0].rdy & s.no_pending_stores

    if not mem_home:
      @update_ff
      def up_pending_stores():
        if s.reset:
          s.pending_stores <<= PendingStoreCntType(0)
        elif s.wr_enq & ~s.wr_deq:
          s.pending_stores <<= s.pending_stores + PendingStoreCntType(1)
        elif ~s.wr_enq & s.wr_deq:
          s.pending_stores <<= s.pending_stores - PendingStoreCntType(1)

    else:
      # A store leaves either through the NoC egress or the SPM write
      # port; count both so the gate never opens early.
      s.pending_next = Wire(PendingStoreCntType)

      @update
      def up_pending_next():
        s.pending_next @= (s.pending_stores +
                           zext(s.wr_enq, PendingStoreCntType) -
                           zext(s.wr_deq, PendingStoreCntType) -
                           zext(s.local_wr_fire, PendingStoreCntType))

      @update_ff
      def up_pending_stores_mem_home():
        if s.reset:
          s.pending_stores <<= PendingStoreCntType(0)
        else:
          s.pending_stores <<= s.pending_next

  def line_trace(s):
    return (f"ni:[{s.ni.line_trace()}] | "
            f"cfg:{s.send_cfg_write} | "
            f"launch:{s.send_launch} | "
            f"rd_req:{s.recv_mem_rd_req} | "
            f"rd_resp:{s.send_mem_rd_resp} | "
            f"wr_req:{s.recv_mem_wr_req} | "
            f"done:{s.recv_done}")

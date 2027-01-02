"""
==========================================================================
ControllerRTL.py
==========================================================================
Pure CGRA node controller composing the shared inter-CGRA NoCNiRTL with
the CGRA personality (tile/SRAM queues, intra-CGRA ctrl ring, optional
global reduction unit, optional DMA command/SPM bridge, and optional
Im2col bridge).

Host/CPU traffic is owned by dedicated NoCHostBridgeRTL nodes; per-CGRA
DMA and Im2col commands arrive over the NoC addressed to this CGRA node
(destination-interpreted opcodes), and CMD_DMA_DONE returns over the NoC
Resp VC to the originating host node.

Author : Cheng Tan, Yanghui Ou
  Date : Dec 2, 2024; Dec 25, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3_net.channel.ChannelRTL import ChannelRTL

from .GlobalReduceUnitRTL import GlobalReduceUnitRTL
from ..lib.cmd_type import *
from ..lib.messages import *
from ..lib.opt_type import *
from ..lib.util.common import *
from ..lib.util.data_struct_attr import *
from ..noc.NoCNiRTL import NoCNiRTL


#-------------------------------------------------------------------------
# ControllerRTL
#-------------------------------------------------------------------------

class ControllerRTL( Component ):

  def construct( s,
                 InterCgraPktType,
                 multi_cgra_rows,
                 multi_cgra_columns,
                 num_tiles,
                 controller2addr_map,
                 idTo2d_map,
                 has_dma_ports     = False,
                 DmaDataType       = mk_dma_data(),
                 DmaCmdType        = mk_dma_cmd(),
                 has_im2col_engine         = False,
                 has_global_reduce         = True,
                 num_noc_vcs               = 1,
                 enable_completion_barrier = False ):

    assert num_noc_vcs in ( 1, 2, 3 ), \
        'num_noc_vcs must be 1 (legacy), 2 (ctrl+req/resp), or 3 (ctrl/req/resp)'
    s.num_noc_vcs               = num_noc_vcs
    s.has_global_reduce         = has_global_reduce
    s.enable_completion_barrier = enable_completion_barrier

    #---------------------------------------------------------------------
    # Derived types and parameters
    #---------------------------------------------------------------------

    CgraPayloadType = InterCgraPktType.get_field_type( kAttrPayload )
    DataType        = CgraPayloadType.get_field_type( kAttrData )
    DataPayloadType = DataType.get_field_type( kAttrPayload )
    DataAddrType    = CgraPayloadType.get_field_type( kAttrDataAddr )
    CmdType         = CgraPayloadType.get_field_type( kAttrCmd )
    OpqType         = InterCgraPktType.get_field_type( kAttrOpaque )

    CgraIdType       = mk_cgra_id_type( multi_cgra_columns, multi_cgra_rows )
    IntraCgraPktType = mk_intra_cgra_pkt( multi_cgra_columns,
                                          multi_cgra_rows,
                                          num_tiles,
                                          CgraPayloadType )

    assert multi_cgra_columns >= multi_cgra_rows

    DmaOpcodeType       = DmaCmdType.get_field_type( kAttrOpcode )
    DmaDramAddrType     = DmaCmdType.get_field_type( kAttrDramAddr )
    DmaSpmAddrType      = DmaCmdType.get_field_type( kAttrSpmAddr )
    DmaBytesType        = DmaCmdType.get_field_type( kAttrNBytes )
    DmaTagType          = DmaCmdType.get_field_type( kAttrDmaTag )
    DmaSpmDataType      = DmaDataType.get_field_type( kAttrSpmData )
    DmaDramAddrPartType = mk_bits( DmaDramAddrType.nbits // 2 )
    DmaDoneType         = mk_dma_done( DmaTagType.nbits )
    DmaSpmWriteReqType  = mk_dma_spm_write_req( DmaSpmAddrType.nbits,
                                                DmaSpmDataType.nbits )
    DmaSpmReadReqType   = mk_dma_spm_read_req( DmaSpmAddrType.nbits )
    DmaSpmReadRespType  = mk_dma_spm_read_resp( DmaSpmDataType.nbits )

    if has_dma_ports:
      assert DmaSpmDataType.nbits == 32

    #---------------------------------------------------------------------
    # Interface
    #---------------------------------------------------------------------

    s.cgra_id = InPort( CgraIdType )

    # Inter-CGRA NoC interfaces (scalar when num_noc_vcs == 1 for
    # legacy compatibility; per-VC list when num_noc_vcs > 1).
    if num_noc_vcs == 1:
      s.recv_from_inter_cgra_noc = RecvIfcRTL( InterCgraPktType )
      s.send_to_inter_cgra_noc   = SendIfcRTL( InterCgraPktType )
    else:
      s.recv_from_inter_cgra_noc = [
        RecvIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]
      s.send_to_inter_cgra_noc   = [
        SendIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]

    # Intra-CGRA control-ring interfaces.
    s.send_to_ctrl_ring_pkt   = SendIfcRTL( IntraCgraPktType )
    s.recv_from_ctrl_ring_pkt = RecvIfcRTL( IntraCgraPktType )

    # High while this CGRA's data memory still holds writes that have not
    # landed (DataMemControllerRTL.write_pending). A CMD_COMPLETE coming
    # off the ctrl ring waits until it drops and no NoC store is still
    # heading into this SPM, so the host never sees stale data after
    # COMPLETE.
    s.mem_write_pending = InPort( 1 )

    # Dedicated bidirectional interface with an optional Im2col engine.
    # Unconditionally declared so PyMTL3 static analysis always sees the
    # ports; tied off cleanly when has_im2col_engine is False.
    s.send_to_im2col_engine_pkt = SendIfcRTL( IntraCgraPktType )
    s.recv_from_im2col_pkt      = RecvIfcRTL( IntraCgraPktType )

    # Local data-memory / tile NoC-bridge interfaces.
    s.recv_from_tile_load_request_pkt     = RecvIfcRTL( InterCgraPktType )
    s.recv_from_tile_load_response_pkt    = RecvIfcRTL( InterCgraPktType )
    s.recv_from_tile_store_request_pkt    = RecvIfcRTL( InterCgraPktType )
    s.send_to_sram_load_request_from_noc  = SendIfcRTL( InterCgraPktType )
    s.send_to_tile_load_response          = SendIfcRTL( InterCgraPktType )
    s.send_to_sram_store_request_from_noc = SendIfcRTL( InterCgraPktType )

    # Controller-owned DMA command / completion ports.
    s.dma_cmd  = SendIfcRTL( DmaCmdType )
    s.dma_done = RecvIfcRTL( DmaDoneType )

    # Dedicated DMA <-> DataMemController SPM access bridge ports.
    s.recv_from_dma_spm_wr_req            = RecvIfcRTL( DmaSpmWriteReqType )
    s.recv_from_dma_spm_rd_req            = RecvIfcRTL( DmaSpmReadReqType )
    s.send_to_dma_spm_rd_resp             = SendIfcRTL( DmaSpmReadRespType )
    s.send_to_sram_store_request_from_dma = SendIfcRTL( DmaSpmWriteReqType )
    s.send_to_sram_load_request_from_dma  = SendIfcRTL( DmaSpmReadReqType )
    s.recv_from_sram_load_response        = RecvIfcRTL( DmaSpmReadRespType )

    #---------------------------------------------------------------------
    # Sub-components
    #---------------------------------------------------------------------

    # Shared inter-CGRA NoC Network Interface:
    #   recv_ctrl: [0] ctrl_ring
    #   recv_req:  [0] ld_req, [1] st_req, ([2] im2col)
    #   recv_resp: [0] ld_resp, ([+1] global_reduce_unit), ([+1] dma_done)
    num_resp_egress   = 1
    reduce_resp_idx   = -1
    dma_done_resp_idx = -1
    if has_global_reduce:
      reduce_resp_idx  = num_resp_egress
      num_resp_egress += 1
    if has_dma_ports:
      dma_done_resp_idx = num_resp_egress
      num_resp_egress  += 1

    s.ni = NoCNiRTL(
      InterCgraPktType,
      multi_cgra_rows,
      multi_cgra_columns,
      controller2addr_map,
      idTo2d_map,
      num_noc_vcs     = num_noc_vcs,
      num_ctrl_egress = 1,
      num_req_egress  = 3 if has_im2col_engine else 2,
      num_resp_egress = num_resp_egress,
      serve_ctrl      = True,
      serve_req       = True,
      serve_resp      = True,
    )
    s.ni.node_id //= s.cgra_id

    if num_noc_vcs == 1:
      s.recv_from_inter_cgra_noc //= s.ni.recv_from_inter_cgra_noc
      s.send_to_inter_cgra_noc   //= s.ni.send_to_inter_cgra_noc
    else:
      for v in range( num_noc_vcs ):
        s.recv_from_inter_cgra_noc[v] //= s.ni.recv_from_inter_cgra_noc[v]
        s.send_to_inter_cgra_noc[v]   //= s.ni.send_to_inter_cgra_noc[v]

    # 1-cycle timing-isolation channels on local data-memory paths.
    s.recv_from_tile_load_request_pkt_queue  = ChannelRTL(
      InterCgraPktType, latency = 1 )
    s.recv_from_tile_load_response_pkt_queue = ChannelRTL(
      InterCgraPktType, latency = 1 )
    s.recv_from_tile_store_request_pkt_queue = ChannelRTL(
      InterCgraPktType, latency = 1 )

    s.send_to_mem_load_request_queue   = ChannelRTL(
      InterCgraPktType, latency = 1 )
    s.send_to_tile_load_response_queue = ChannelRTL(
      InterCgraPktType, latency = 1 )
    s.send_to_mem_store_request_queue  = ChannelRTL(
      InterCgraPktType, latency = 1 )

    if has_im2col_engine:
      # 1-cycle channel matches tile request queues and avoids 2-entry
      # leapfrogging under crossbar contention.
      s.recv_from_im2col_pkt_queue = ChannelRTL(
        IntraCgraPktType, latency = 1 )

    # Global reduction unit (TODO: support >1 concurrent reduction; #184).
    # Only VectorAllReduceRTL sends reduce packets, so a fabric without
    # that FU leaves the unit out (~10% of a 3x3 CGRA's area).
    s.reduce_data_rdy  = Wire( b1 )
    s.reduce_count_rdy = Wire( b1 )
    if has_global_reduce:
      s.global_reduce_unit = GlobalReduceUnitRTL( InterCgraPktType )
      s.reduce_data_rdy  //= s.global_reduce_unit.recv_data.rdy
      s.reduce_count_rdy //= s.global_reduce_unit.recv_count.rdy
    else:
      # No FU here sends reduce packets; drain any stray ones instead of
      # stalling the NoC behind them.
      s.reduce_data_rdy  //= b1(1)
      s.reduce_count_rdy //= b1(1)

    #---------------------------------------------------------------------
    # Structural pass-through connections
    #---------------------------------------------------------------------

    s.recv_from_tile_load_request_pkt_queue.recv //= (
      s.recv_from_tile_load_request_pkt )
    s.recv_from_tile_load_response_pkt_queue.recv //= (
      s.recv_from_tile_load_response_pkt )
    s.recv_from_tile_store_request_pkt_queue.recv //= (
      s.recv_from_tile_store_request_pkt )

    s.send_to_mem_load_request_queue.send //= (
      s.send_to_sram_load_request_from_noc )
    s.send_to_tile_load_response_queue.send //= (
      s.send_to_tile_load_response )
    s.send_to_mem_store_request_queue.send //= (
      s.send_to_sram_store_request_from_noc )

    # Dedicated DMA <-> SPM bridge (pure structural //= or tie-off).
    if has_dma_ports:
      s.send_to_sram_store_request_from_dma //= s.recv_from_dma_spm_wr_req
      s.send_to_sram_load_request_from_dma  //= s.recv_from_dma_spm_rd_req
      s.send_to_dma_spm_rd_resp             //= s.recv_from_sram_load_response
    else:
      s.send_to_sram_store_request_from_dma.val //= b1(0)
      s.send_to_sram_store_request_from_dma.msg //= DmaSpmWriteReqType()
      s.send_to_sram_load_request_from_dma.val  //= b1(0)
      s.send_to_sram_load_request_from_dma.msg  //= DmaSpmReadReqType()
      s.send_to_dma_spm_rd_resp.val             //= b1(0)
      s.send_to_dma_spm_rd_resp.msg             //= DmaSpmReadRespType()
      s.recv_from_dma_spm_wr_req.rdy            //= b1(0)
      s.recv_from_dma_spm_rd_req.rdy            //= b1(0)
      s.recv_from_sram_load_response.rdy        //= b1(0)

    #---------------------------------------------------------------------
    # Plane 1: CGRA egress producers -> NoCNiRTL
    #---------------------------------------------------------------------

    s.ni.recv_req[0]  //= s.recv_from_tile_load_request_pkt_queue.send
    s.ni.recv_req[1]  //= s.recv_from_tile_store_request_pkt_queue.send
    s.ni.recv_resp[0] //= s.recv_from_tile_load_response_pkt_queue.send

    if has_global_reduce:
      s.ni.recv_resp[reduce_resp_idx].val //= s.global_reduce_unit.send.val
      s.global_reduce_unit.send.rdy       //= (
        s.ni.recv_resp[reduce_resp_idx].rdy
      )
      s.ni.recv_resp[reduce_resp_idx].msg //= (
        s.global_reduce_unit.send.msg.inter_cgra_pkt
      )

    # Intra-CGRA control ring -> NI Ctrl egress [0].
    # Drive val/rdy inside @update blocks (rather than //=) so callers
    # with has_ctrl_ring = False that leave recv_from_ctrl_ring_pkt
    # unwired elaborate without NoWriterError. A CMD_COMPLETE is held
    # here while local SPM writes are still pending (mem_write_pending).
    # Because tiles emit CMD_COMPLETE with dst_cgra_id == 0, latch the
    # source node of the latest CMD_LAUNCH/CMD_RESUME so completions
    # automatically return to whichever host bridge launched this CGRA.
    s.hold_complete  = Wire( b1 )
    s.launch_host_id = Wire( CgraIdType )

    if enable_completion_barrier:
      # Completion barrier (#396): track which tiles have a finite step bound
      # (CMD_CONFIG_TOTAL_CTRL_COUNT with count > 0) and which of those have
      # been launched and not yet reported CMD_COMPLETE. Intermediate
      # per-tile CMD_COMPLETE packets are absorbed off the ctrl ring while
      # other bounded launched tiles are still running; only the final
      # CMD_COMPLETE is forwarded to the host (after mem_write_pending drops).
      # Tiles with total_ctrl_steps == 0 are excluded so RET-only kernels
      # never hang.
      TileMaskType = mk_bits( num_tiles )
      TileIdxType  = mk_bits( max( 1, clog2( num_tiles ) ) )
      s.tile_mask_lut = [ Wire( TileMaskType ) for _ in range( num_tiles ) ]
      for _ti in range( num_tiles ):
        s.tile_mask_lut[_ti] //= TileMaskType( 1 << _ti )
      s.bounded_tiles         = Wire( TileMaskType )
      s.pending_complete_mask = Wire( TileMaskType )
      s.ring_is_complete      = Wire( b1 )
      s.ring_tile_bit         = Wire( TileMaskType )
      s.remaining_after_ring  = Wire( TileMaskType )
      s.absorb_complete       = Wire( b1 )

      @update
      def up_ring_to_ni_fwd_barrier():
        ring_pkt = s.recv_from_ctrl_ring_pkt.msg
        s.ring_is_complete @= ( ring_pkt.payload.cmd == CMD_COMPLETE )
        if ring_pkt.src < num_tiles:
          s.ring_tile_bit @= s.tile_mask_lut[ trunc( ring_pkt.src, TileIdxType ) ]
        else:
          s.ring_tile_bit @= TileMaskType(0)
        s.remaining_after_ring @= s.pending_complete_mask & ~s.ring_tile_bit
        s.absorb_complete      @= (
          s.ring_is_complete &
          ( s.remaining_after_ring != TileMaskType(0) )
        )
        s.hold_complete @= s.ring_is_complete & ~s.absorb_complete & (
          s.mem_write_pending |
          s.send_to_mem_store_request_queue.send.val
        )
        s.ni.recv_ctrl[0].val @= (
          s.recv_from_ctrl_ring_pkt.val & ~s.hold_complete & ~s.absorb_complete
        )
        s.ni.recv_ctrl[0].msg @= InterCgraPktType(
          s.cgra_id,
          ring_pkt.dst_cgra_id,
          0, 0, 0, 0,
          ring_pkt.src,
          ring_pkt.dst,
          0, 0, 0,
          ring_pkt.payload,
        )
        if ( s.ring_is_complete &
             ( ring_pkt.dst_cgra_id == CgraIdType(0) ) ):
          s.ni.recv_ctrl[0].msg.dst @= s.launch_host_id

      @update
      def up_ring_to_ni_rdy_barrier():
        if s.absorb_complete:
          s.recv_from_ctrl_ring_pkt.rdy @= b1(1)
        else:
          s.recv_from_ctrl_ring_pkt.rdy @= (
            s.ni.recv_ctrl[0].rdy & ~s.hold_complete
          )
    else:
      @update
      def up_ring_to_ni_fwd():
        ring_pkt = s.recv_from_ctrl_ring_pkt.msg
        # Only writes into this CGRA's own SPM are tracked. Tile stores
        # that reach recv_from_tile_store_request_pkt target another CGRA
        # (the data memory forwards only out-of-range addresses), and
        # nothing here can tell when they land there.
        s.hold_complete @= ( ring_pkt.payload.cmd == CMD_COMPLETE ) & (
          s.mem_write_pending |
          s.send_to_mem_store_request_queue.send.val
        )
        s.ni.recv_ctrl[0].val @= s.recv_from_ctrl_ring_pkt.val & ~s.hold_complete
        s.ni.recv_ctrl[0].msg @= InterCgraPktType(
          s.cgra_id,
          ring_pkt.dst_cgra_id,
          0, 0, 0, 0,
          ring_pkt.src,
          ring_pkt.dst,
          0, 0, 0,
          ring_pkt.payload,
        )
        if ( ( ring_pkt.payload.cmd == CMD_COMPLETE ) &
             ( ring_pkt.dst_cgra_id == CgraIdType(0) ) ):
          s.ni.recv_ctrl[0].msg.dst @= s.launch_host_id

      @update
      def up_ring_to_ni_rdy():
        s.recv_from_ctrl_ring_pkt.rdy @= s.ni.recv_ctrl[0].rdy & ~s.hold_complete

    # Optional Im2col preload path -> NI Req egress [2].
    if has_im2col_engine:
      im_q = s.recv_from_im2col_pkt_queue
      s.recv_from_im2col_pkt //= im_q.recv
      s.ni.recv_req[2].val   //= im_q.send.val
      im_q.send.rdy          //= s.ni.recv_req[2].rdy

      @update
      def up_im2col_to_ni_msg():
        im_pkt = s.recv_from_im2col_pkt_queue.send.msg
        s.ni.recv_req[2].msg @= InterCgraPktType(
          s.cgra_id,
          im_pkt.dst_cgra_id,
          0, 0, 0, 0,
          num_tiles,
          im_pkt.dst,
          0, 0, 0,
          im_pkt.payload,
        )
    else:
      s.recv_from_im2col_pkt.rdy //= b1(0)

    #---------------------------------------------------------------------
    # Plane 2: CGRA ingress personality (NoCNiRTL -> SRAM / Ring / DMA)
    #---------------------------------------------------------------------
    # NoCNiRTL delivers three class-separated streams (send_req,
    # send_resp, send_ctrl) identically across num_noc_vcs in (1, 2, 3).
    # Resp has exclusive ownership of send_to_tile_load_response_queue
    # and strict priority over Ctrl on send_to_ctrl_ring_pkt.

    # --- Req ingress -> local SRAM load/store request channels ---

    s.req_is_ld = Wire( b1 )
    s.req_is_st = Wire( b1 )

    @update
    def up_ni_req_decode():
      cmd = s.ni.send_req.msg.payload.cmd
      s.req_is_ld @= ( cmd == CMD_LOAD_REQUEST )
      s.req_is_st @= ( cmd == CMD_STORE_REQUEST )

    @update
    def up_ni_req_fwd():
      req_val = s.ni.send_req.val
      req_msg = s.ni.send_req.msg
      s.send_to_mem_load_request_queue.recv.val  @= req_val & s.req_is_ld
      s.send_to_mem_load_request_queue.recv.msg  @= req_msg
      s.send_to_mem_store_request_queue.recv.val @= req_val & s.req_is_st
      s.send_to_mem_store_request_queue.recv.msg @= req_msg

    @update
    def up_ni_req_rdy():
      s.ni.send_req.rdy @= b1(0)
      if s.ni.send_req.val:
        if s.req_is_ld:
          s.ni.send_req.rdy @= s.send_to_mem_load_request_queue.recv.rdy
        elif s.req_is_st:
          s.ni.send_req.rdy @= s.send_to_mem_store_request_queue.recv.rdy
        else:
          # Drain unrecognized Req-class packets (e.g., stray stream
          # packets) so they cannot stall this CGRA's Req VC.
          s.ni.send_req.rdy @= b1(1)

    # --- Resp ingress -> tile load-response / ctrl-ring (priority) ---

    s.resp_as_intra_pkt = Wire( IntraCgraPktType )
    s.resp_is_ld_tile   = Wire( b1 )
    s.resp_is_red_resp  = Wire( b1 )
    s.resp_to_ring_val  = Wire( b1 )

    @update
    def up_ni_resp_decode():
      pkt = s.ni.send_resp.msg
      cmd = pkt.payload.cmd
      val = s.ni.send_resp.val

      s.resp_as_intra_pkt @= IntraCgraPktType(
        pkt.src_tile_id,
        pkt.dst_tile_id,
        pkt.src,
        pkt.dst,
        pkt.src_x,
        pkt.src_y,
        pkt.dst_x,
        pkt.dst_y,
        pkt.opaque,
        0,
        pkt.payload,
      )
      s.resp_is_ld_tile  @= ( ( cmd == CMD_LOAD_RESPONSE ) &
                              ( pkt.dst_tile_id != num_tiles ) )
      s.resp_is_red_resp @= (
        ( cmd == CMD_GLOBAL_REDUCE_ADD_RESPONSE ) |
        ( cmd == CMD_GLOBAL_REDUCE_MUL_RESPONSE )
      )
      s.resp_to_ring_val @= val & s.resp_is_red_resp

    @update
    def up_ni_resp_tile_fwd():
      s.send_to_tile_load_response_queue.recv.val @= (
        s.ni.send_resp.val & s.resp_is_ld_tile
      )
      s.send_to_tile_load_response_queue.recv.msg @= s.ni.send_resp.msg

    @update
    def up_ni_resp_rdy():
      s.ni.send_resp.rdy @= b1(0)
      if s.ni.send_resp.val:
        if s.resp_is_ld_tile:
          s.ni.send_resp.rdy @= s.send_to_tile_load_response_queue.recv.rdy
        elif s.resp_is_red_resp:
          s.ni.send_resp.rdy @= s.send_to_ctrl_ring_pkt.rdy
        else:
          # Drain unrecognized Resp-class packets instead of stalling VC2.
          s.ni.send_resp.rdy @= b1(1)

    # --- Ctrl ingress -> DMA / Im2col / reduce / ctrl-ring / drain ---

    s.ctrl_cmd           = Wire( CmdType )
    s.ctrl_as_intra_pkt  = Wire( IntraCgraPktType )
    s.ctrl_is_dma_cfg    = Wire( b1 )
    s.ctrl_is_dma_cmd    = Wire( b1 )
    s.ctrl_is_im2col     = Wire( b1 )
    s.ctrl_is_leaf_done  = Wire( b1 )
    s.ctrl_is_reduce_dat = Wire( b1 )
    s.ctrl_is_reduce_cnt = Wire( b1 )
    s.ctrl_is_ring       = Wire( b1 )

    s.ctrl_cmd //= s.ni.send_ctrl.msg.payload.cmd

    @update_ff
    def up_launch_host_id():
      if s.reset:
        s.launch_host_id <<= CgraIdType(0)
      elif ( s.ni.send_ctrl.val & s.ni.send_ctrl.rdy &
             ( ( s.ctrl_cmd == CMD_LAUNCH ) |
               ( s.ctrl_cmd == CMD_RESUME ) ) ):
        s.launch_host_id <<= s.ni.send_ctrl.msg.src

    if enable_completion_barrier:
      s.ctrl_tile_bit      = Wire( TileMaskType )
      s.ctrl_tile_valid    = Wire( b1 )
      s.next_bounded_tiles = Wire( TileMaskType )
      s.next_pending_mask  = Wire( TileMaskType )

      @update
      def up_barrier_next():
        dst_t = s.ni.send_ctrl.msg.dst_tile_id
        s.ctrl_tile_valid @= ( dst_t < num_tiles )
        if dst_t < num_tiles:
          s.ctrl_tile_bit @= s.tile_mask_lut[ trunc( dst_t, TileIdxType ) ]
        else:
          s.ctrl_tile_bit @= TileMaskType(0)

        s.next_bounded_tiles @= s.bounded_tiles
        s.next_pending_mask  @= s.pending_complete_mask

        if ( s.recv_from_ctrl_ring_pkt.val &
             s.recv_from_ctrl_ring_pkt.rdy &
             s.ring_is_complete ):
          s.next_pending_mask @= s.pending_complete_mask & ~s.ring_tile_bit

        if s.ni.send_ctrl.val & s.ni.send_ctrl.rdy & s.ctrl_tile_valid:
          if s.ctrl_cmd == CMD_CONFIG_TOTAL_CTRL_COUNT:
            if s.ni.send_ctrl.msg.payload.data.payload != DataPayloadType(0):
              s.next_bounded_tiles @= s.bounded_tiles | s.ctrl_tile_bit
            else:
              s.next_bounded_tiles @= s.bounded_tiles & ~s.ctrl_tile_bit
          elif ( ( s.ctrl_cmd == CMD_LAUNCH ) |
                 ( s.ctrl_cmd == CMD_RESUME ) ):
            if ( s.bounded_tiles & s.ctrl_tile_bit ) != TileMaskType(0):
              s.next_pending_mask @= s.next_pending_mask | s.ctrl_tile_bit
          elif s.ctrl_cmd == CMD_TERMINATE:
            s.next_pending_mask @= s.next_pending_mask & ~s.ctrl_tile_bit

      @update_ff
      def up_completion_barrier_masks():
        if s.reset:
          s.bounded_tiles         <<= TileMaskType(0)
          s.pending_complete_mask <<= TileMaskType(0)
        else:
          s.bounded_tiles         <<= s.next_bounded_tiles
          s.pending_complete_mask <<= s.next_pending_mask

    @update
    def up_ni_ctrl_decode():
      pkt = s.ni.send_ctrl.msg
      cmd = s.ctrl_cmd

      s.ctrl_as_intra_pkt @= IntraCgraPktType(
        pkt.src_tile_id,
        pkt.dst_tile_id,
        pkt.src,
        pkt.dst,
        pkt.src_x,
        pkt.src_y,
        pkt.dst_x,
        pkt.dst_y,
        pkt.opaque,
        0,
        pkt.payload,
      )
      s.ctrl_is_leaf_done  @= ( cmd == CMD_LEAF_COUNTER_COMPLETE )
      s.ctrl_is_reduce_dat @= ( ( cmd == CMD_GLOBAL_REDUCE_ADD ) |
                                ( cmd == CMD_GLOBAL_REDUCE_MUL ) )
      s.ctrl_is_reduce_cnt @= ( cmd == CMD_GLOBAL_REDUCE_COUNT )
      s.ctrl_is_ring       @= (
        ( cmd == CMD_CONFIG ) |
        ( cmd == CMD_CONFIG_PROLOGUE_FU ) |
        ( cmd == CMD_CONFIG_PROLOGUE_FU_CROSSBAR ) |
        ( cmd == CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR ) |
        ( cmd == CMD_CONFIG_TOTAL_CTRL_COUNT ) |
        ( cmd == CMD_CONFIG_COUNT_PER_ITER ) |
        ( cmd == CMD_CONFIG_CTRL_LOWER_BOUND ) |
        ( cmd == CMD_CONST ) |
        ( cmd == CMD_CONFIG_STREAMING_LD_START_ADDR ) |
        ( cmd == CMD_CONFIG_STREAMING_LD_STRIDE ) |
        ( cmd == CMD_CONFIG_STREAMING_LD_END_ADDR ) |
        ( cmd == CMD_PAUSE ) |
        ( cmd == CMD_PRESERVE ) |
        ( cmd == CMD_RESUME ) |
        ( cmd == CMD_RECORD_PHI_ADDR ) |
        ( cmd == CMD_TERMINATE ) |
        ( cmd == CMD_LAUNCH ) |
        ( cmd == CMD_CONFIG_LOOP_LOWER ) |
        ( cmd == CMD_CONFIG_LOOP_UPPER ) |
        ( cmd == CMD_CONFIG_LOOP_STEP ) |
        ( cmd == CMD_CONFIG_GEP_STRIDE )
      )

    # Optional per-CGRA DMA command decode & CMD_DMA_DONE over NoC.
    if has_dma_ports:
      s.dma_dram_addr_lo = Wire( DmaDramAddrPartType )
      s.dma_dram_addr_hi = Wire( DmaDramAddrPartType )
      s.dma_spm_addr     = Wire( DmaSpmAddrType )
      s.dma_bytes        = Wire( DmaBytesType )
      s.dma_tag          = Wire( DmaTagType )
      s.dma_req_src_id   = Wire( CgraIdType )
      s.dma_cfg_fire     = Wire( b1 )
      s.dma_cmd_fire     = Wire( b1 )
      s.dma_data         = Wire( DataPayloadType )
      s.dma_data_addr    = Wire( DataAddrType )
      s.dma_done_opq     = Wire( OpqType )

      ctrl_pl         = s.ni.send_ctrl.msg.payload
      s.dma_data      //= ctrl_pl.data.payload
      s.dma_data_addr //= ctrl_pl.data_addr

      if DmaTagType.nbits == OpqType.nbits:
        s.dma_done_opq //= s.dma_done.msg.dma_tag
      elif DmaTagType.nbits < OpqType.nbits:
        @update
        def up_dma_opq_zext():
          s.dma_done_opq @= zext( s.dma_done.msg.dma_tag, OpqType )
      else:
        @update
        def up_dma_opq_trunc():
          s.dma_done_opq @= trunc( s.dma_done.msg.dma_tag, OpqType )

      @update
      def up_ctrl_dma_decode():
        s.ctrl_is_dma_cfg @= (
          ( s.ctrl_cmd == CMD_DMA_CONFIG_DRAM_ADDR_LO ) |
          ( s.ctrl_cmd == CMD_DMA_CONFIG_DRAM_ADDR_HI ) |
          ( s.ctrl_cmd == CMD_DMA_CONFIG_SPM_ADDR ) |
          ( s.ctrl_cmd == CMD_DMA_CONFIG_BYTES ) |
          ( s.ctrl_cmd == CMD_DMA_CONFIG_TAG )
        )
        s.ctrl_is_dma_cmd @= (
          ( s.ctrl_cmd == CMD_DMA_MVIN ) |
          ( s.ctrl_cmd == CMD_DMA_MVOUT )
        )
        s.dma_cfg_fire @= s.ni.send_ctrl.val & s.ctrl_is_dma_cfg
        s.dma_cmd_fire @= s.dma_cmd.val & s.dma_cmd.rdy

      @update_ff
      def up_dma_cmd_regs():
        if s.reset:
          s.dma_dram_addr_lo <<= DmaDramAddrPartType(0)
          s.dma_dram_addr_hi <<= DmaDramAddrPartType(0)
          s.dma_spm_addr     <<= DmaSpmAddrType(0)
          s.dma_bytes        <<= DmaBytesType(0)
          s.dma_tag          <<= DmaTagType(0)
          s.dma_req_src_id   <<= CgraIdType(0)
        else:
          if s.dma_cfg_fire:
            if s.ctrl_cmd == CMD_DMA_CONFIG_DRAM_ADDR_LO:
              s.dma_dram_addr_lo <<= DmaDramAddrPartType( s.dma_data )
            elif s.ctrl_cmd == CMD_DMA_CONFIG_DRAM_ADDR_HI:
              s.dma_dram_addr_hi <<= DmaDramAddrPartType( s.dma_data )
            elif s.ctrl_cmd == CMD_DMA_CONFIG_SPM_ADDR:
              s.dma_spm_addr <<= zext( s.dma_data_addr, DmaSpmAddrType )
            elif s.ctrl_cmd == CMD_DMA_CONFIG_BYTES:
              s.dma_bytes <<= DmaBytesType( s.dma_data )
            elif s.ctrl_cmd == CMD_DMA_CONFIG_TAG:
              s.dma_tag <<= trunc( s.dma_data, DmaTagType )
          if s.dma_cmd_fire:
            s.dma_req_src_id <<= s.ni.send_ctrl.msg.src

      @update
      def up_dma_cmd_out():
        s.dma_cmd.val @= s.ni.send_ctrl.val & s.ctrl_is_dma_cmd
        if s.ctrl_cmd == CMD_DMA_MVIN:
          s.dma_cmd.msg @= DmaCmdType(
            DmaOpcodeType( DMA_MVIN ),
            concat( s.dma_dram_addr_hi, s.dma_dram_addr_lo ),
            s.dma_spm_addr,
            s.dma_bytes,
            s.dma_tag,
          )
        else:
          s.dma_cmd.msg @= DmaCmdType(
            DmaOpcodeType( DMA_MVOUT ),
            concat( s.dma_dram_addr_hi, s.dma_dram_addr_lo ),
            s.dma_spm_addr,
            s.dma_bytes,
            s.dma_tag,
          )

      # Return CMD_DMA_DONE over NoC Resp VC to the requesting host node.
      s.ni.recv_resp[dma_done_resp_idx].val //= s.dma_done.val
      s.dma_done.rdy                        //= (
        s.ni.recv_resp[dma_done_resp_idx].rdy
      )

      @update
      def up_dma_done_to_ni_msg():
        s.ni.recv_resp[dma_done_resp_idx].msg @= InterCgraPktType(
          s.cgra_id,
          s.dma_req_src_id,
          0, 0, 0, 0,
          num_tiles,
          num_tiles,
          0,
          s.dma_done_opq,
          0,
          CgraPayloadType(
            CMD_DMA_DONE,
            DataType( zext( s.dma_done.msg.dma_tag, DataPayloadType ),
                      1, 0, 0 ),
            0, 0, 0, 0,
          ),
        )
    else:
      s.ctrl_is_dma_cfg //= b1(0)
      s.ctrl_is_dma_cmd //= b1(0)
      s.dma_cmd.val     //= b1(0)
      s.dma_cmd.msg     //= DmaCmdType()
      s.dma_done.rdy    //= b1(0)

    # Optional Im2col command fork from NoC Ctrl ingress.
    if has_im2col_engine:
      @update
      def up_ctrl_im2col_decode():
        s.ctrl_is_im2col @= (
          ( s.ctrl_cmd == CMD_IM2COL_LAUNCH ) |
          ( s.ctrl_cmd == CMD_IM2COL_H ) |
          ( s.ctrl_cmd == CMD_IM2COL_W ) |
          ( s.ctrl_cmd == CMD_IM2COL_KH ) |
          ( s.ctrl_cmd == CMD_IM2COL_KW ) |
          ( s.ctrl_cmd == CMD_IM2COL_LOG2_STRIDE ) |
          ( s.ctrl_cmd == CMD_IM2COL_DST_SRAM_BASE )
        )

      @update
      def up_im2col_cmd_out():
        s.send_to_im2col_engine_pkt.val @= (
          s.ni.send_ctrl.val & s.ctrl_is_im2col
        )
        s.send_to_im2col_engine_pkt.msg @= s.ctrl_as_intra_pkt
    else:
      s.ctrl_is_im2col                //= b1(0)
      s.send_to_im2col_engine_pkt.val //= b1(0)
      s.send_to_im2col_engine_pkt.msg //= IntraCgraPktType()

    if has_global_reduce:
      @update
      def up_ni_ctrl_reduce():
        ctrl_val = s.ni.send_ctrl.val
        ctrl_msg = s.ni.send_ctrl.msg
        s.global_reduce_unit.recv_data.val  @= ctrl_val & s.ctrl_is_reduce_dat
        s.global_reduce_unit.recv_data.msg  @= ctrl_msg
        s.global_reduce_unit.recv_count.val @= ctrl_val & s.ctrl_is_reduce_cnt
        s.global_reduce_unit.recv_count.msg @= ctrl_msg

    # Shared ctrl-ring egress with strict Resp > Ctrl priority.
    @update
    def up_ctrl_ring_egress_fwd():
      if s.resp_to_ring_val:
        s.send_to_ctrl_ring_pkt.val @= b1(1)
        s.send_to_ctrl_ring_pkt.msg @= s.resp_as_intra_pkt
      else:
        s.send_to_ctrl_ring_pkt.val @= s.ni.send_ctrl.val & s.ctrl_is_ring
        s.send_to_ctrl_ring_pkt.msg @= s.ctrl_as_intra_pkt

    @update
    def up_ni_ctrl_rdy():
      s.ni.send_ctrl.rdy @= b1(0)
      if s.ni.send_ctrl.val:
        if s.ctrl_is_dma_cfg:
          s.ni.send_ctrl.rdy @= b1(1)
        elif s.ctrl_is_dma_cmd:
          s.ni.send_ctrl.rdy @= s.dma_cmd.rdy
        elif s.ctrl_is_im2col:
          s.ni.send_ctrl.rdy @= s.send_to_im2col_engine_pkt.rdy
        elif s.ctrl_is_leaf_done:
          s.ni.send_ctrl.rdy @= b1(1)
        elif s.ctrl_is_reduce_dat:
          s.ni.send_ctrl.rdy @= s.reduce_data_rdy
        elif s.ctrl_is_reduce_cnt:
          s.ni.send_ctrl.rdy @= s.reduce_count_rdy
        elif s.ctrl_is_ring:
          s.ni.send_ctrl.rdy @= (
            s.send_to_ctrl_ring_pkt.rdy & ~s.resp_to_ring_val
          )
        else:
          # Drain unrecognized Ctrl-class packets instead of stalling VC0.
          s.ni.send_ctrl.rdy @= b1(1)

  def line_trace( s ):
    ring_out_str = (
      f"send_to_ctrl_ring_pkt.val:{s.send_to_ctrl_ring_pkt.val} "
      f"send_to_ctrl_ring_pkt: {s.send_to_ctrl_ring_pkt.msg} "
      f"send_to_ctrl_ring_pkt.rdy:{s.send_to_ctrl_ring_pkt.rdy}"
    )
    ld_req_msg   = s.recv_from_tile_load_request_pkt.msg
    ld_resp_msg  = s.recv_from_tile_load_response_pkt.msg
    st_req_msg   = s.recv_from_tile_store_request_pkt.msg
    ld_req_in    = f"recv_from_tile_load_request_pkt: {ld_req_msg}"
    ld_resp_in   = f"recv_from_tile_load_response_pkt: {ld_resp_msg}"
    st_req_in    = f"recv_from_tile_store_request_pkt: {st_req_msg}"
    mem_ld_msg   = s.send_to_sram_load_request_from_noc.msg
    mem_st_msg   = s.send_to_sram_store_request_from_noc.msg
    mem_ld_str   = f"send_to_sram_load_request_from_noc: {mem_ld_msg}"
    mem_st_str   = f"send_to_sram_store_request_from_noc: {mem_st_msg}"
    ni_str       = f"ni: {{{s.ni.line_trace()}}}"
    return (
      f"{ring_out_str} || {ld_req_in} || {ld_resp_in} || {st_req_in} || "
      f"{mem_ld_str} || {mem_st_str} || {ni_str}\n"
    )

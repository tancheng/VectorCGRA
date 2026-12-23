"""
==========================================================================
ControllerRTL.py
==========================================================================
Controller for each CGRA. Multiple controllers are interconnected in a
multi-CGRA system.

Author : Cheng Tan, Yanghui Ou
  Date : Dec 2, 2024; Dec 22, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3.stdlib.stream.queues import NormalQueueRTL
from pymtl3_net.channel.ChannelRTL import ChannelRTL
from pymtl3_net.xbar.XbarRTL import XbarRTL

from .GlobalReduceUnitRTL import GlobalReduceUnitRTL
from ..lib.cmd_type import *
from ..lib.messages import *
from ..lib.opt_type import *
from ..lib.util.common import *
from ..lib.util.data_struct_attr import *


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
                 has_im2col_engine = False,
                 has_global_reduce = True,
                 num_noc_vcs       = 1 ):

    assert num_noc_vcs in ( 1, 2, 3 ), \
        'num_noc_vcs must be 1 (legacy), 2 (ctrl+req/resp), or 3 (ctrl/req/resp)'
    s.num_noc_vcs = num_noc_vcs

    #---------------------------------------------------------------------
    # Derived types and parameters
    #---------------------------------------------------------------------

    CgraPayloadType = InterCgraPktType.get_field_type( kAttrPayload )
    DataType        = CgraPayloadType.get_field_type( kAttrData )
    DataPayloadType = DataType.get_field_type( kAttrPayload )
    DataAddrType    = CgraPayloadType.get_field_type( kAttrDataAddr )
    CmdType         = CgraPayloadType.get_field_type( kAttrCmd )

    CgraIdType       = mk_cgra_id_type( multi_cgra_columns, multi_cgra_rows )
    IntraCgraPktType = mk_intra_cgra_pkt( multi_cgra_columns,
                                          multi_cgra_rows,
                                          num_tiles,
                                          CgraPayloadType )

    assert multi_cgra_columns >= multi_cgra_rows

    XType                 = mk_bits( max( clog2( multi_cgra_columns ), 1 ) )
    YType                 = mk_bits( max( clog2( multi_cgra_rows ), 1 ) )
    ControllerXbarPktType = mk_controller_noc_xbar_pkt( InterCgraPktType )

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

    # CPU and intra-CGRA control-ring interfaces.
    s.recv_from_cpu_pkt       = RecvIfcRTL( IntraCgraPktType )
    s.send_to_ctrl_ring_pkt   = SendIfcRTL( IntraCgraPktType )
    s.recv_from_ctrl_ring_pkt = RecvIfcRTL( IntraCgraPktType )
    s.send_to_cpu_pkt         = SendIfcRTL( IntraCgraPktType )

    # High while this CGRA's data memory still holds writes that have not
    # landed (DataMemControllerRTL.write_pending). A CMD_COMPLETE coming off
    # the ctrl ring waits until it drops, and until no NoC store is still
    # on its way into this SPM, so the CPU, which reads results right after
    # COMPLETE, never sees stale data.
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

    # Per-VC egress crossbars arbitrating local producers onto the NoC.
    # Separate crossbars per VC prevent head-of-line blocking between
    # message classes (e.g., saturated Req VC cannot stall Resp VC).
    if num_noc_vcs == 1:
      s.crossbar = XbarRTL( ControllerXbarPktType,
                            CONTROLLER_CROSSBAR_INPORTS, 1 )
    elif num_noc_vcs == 2:
      # VC0: Ctrl + Req (ld_req, st_req, cpu, ctrl_ring, im2col).
      # VC1: Resp (ld_resp, global_reduce_unit).
      s.ctrl_req_xbar = XbarRTL( ControllerXbarPktType, 5, 1 )
      s.resp_xbar     = XbarRTL( ControllerXbarPktType, 2, 1 )
    else:
      # VC0 (kVcCtrl): Ctrl (cpu_ctrl, ctrl_ring).
      # VC1 (kVcReq):  Req  (ld_req, st_req, cpu_req, im2col).
      # VC2 (kVcResp): Resp (ld_resp, global_reduce_unit).
      s.ctrl_xbar = XbarRTL( ControllerXbarPktType, 2, 1 )
      s.req_xbar  = XbarRTL( ControllerXbarPktType, 4, 1 )
      s.resp_xbar = XbarRTL( ControllerXbarPktType, 2, 1 )

    s.recv_from_cpu_pkt_queue = NormalQueueRTL( IntraCgraPktType )
    s.send_to_cpu_pkt_queue   = NormalQueueRTL( IntraCgraPktType )

    if has_im2col_engine:
      # 1-cycle channel matches tile request queues and avoids 2-entry
      # leapfrogging under crossbar contention.
      s.recv_from_im2col_pkt_queue = ChannelRTL(
        IntraCgraPktType, latency = 1 )

    # Global reduction unit (TODO: support >1 concurrent reduction; #184).
    # Only VectorAllReduceRTL sends reduce packets, so a fabric without that
    # FU leaves the unit out (about a tenth of a 3x3 CGRA's area). Its
    # crossbar input and NoC ingress are then tied off below.
    s.has_global_reduce = has_global_reduce
    s.reduce_data_rdy   = Wire( b1 )
    s.reduce_count_rdy  = Wire( b1 )
    if has_global_reduce:
      s.global_reduce_unit = GlobalReduceUnitRTL( InterCgraPktType )
      s.reduce_data_rdy  //= s.global_reduce_unit.recv_data.rdy
      s.reduce_count_rdy //= s.global_reduce_unit.recv_count.rdy
    else:
      # No FU here sends reduce packets, so none should arrive. Drain any
      # that do instead of stalling the NoC behind them.
      s.reduce_data_rdy  //= b1(1)
      s.reduce_count_rdy //= b1(1)

    #---------------------------------------------------------------------
    # Address-to-controller and 2D-coordinate LUTs
    #---------------------------------------------------------------------

    n_addr_entries         = len( controller2addr_map )
    addr_offset_nbits      = 0
    s.addr2controller_lut  = [ Wire( CgraIdType )
                               for _ in range( n_addr_entries ) ]
    addr2controller_vector = [ -1 for _ in range( n_addr_entries ) ]
    for src_cgra_id, address_range in controller2addr_map.items():
      begin_addr, end_addr = address_range[0], address_range[1]
      address_length = end_addr - begin_addr + 1
      assert ( address_length & ( address_length - 1 ) ) == 0, \
          f"{address_length} is not a power of 2."
      addr_offset_nbits = clog2( address_length )
      addr_base         = begin_addr >> addr_offset_nbits
      assert addr2controller_vector[addr_base] == -1, \
          f"address range [{begin_addr}, {end_addr}] overlaps with others."
      addr2controller_vector[addr_base] = CgraIdType( src_cgra_id )
      s.addr2controller_lut[addr_base] //= CgraIdType( src_cgra_id )

    num_cgras      = multi_cgra_columns * multi_cgra_rows
    s.idTo2d_x_lut = [ Wire( XType ) for _ in range( num_cgras ) ]
    s.idTo2d_y_lut = [ Wire( YType ) for _ in range( num_cgras ) ]
    for cgra_id, xy in idTo2d_map.items():
      s.idTo2d_x_lut[cgra_id] //= XType( xy[0] )
      s.idTo2d_y_lut[cgra_id] //= YType( xy[1] )

    #---------------------------------------------------------------------
    # Structural pass-through connections
    #---------------------------------------------------------------------

    # Tile/SRAM queue endpoints.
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

    # CPU queue endpoints.
    s.recv_from_cpu_pkt //= s.recv_from_cpu_pkt_queue.recv
    s.send_to_cpu_pkt   //= s.send_to_cpu_pkt_queue.send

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
    # Plane 1: Crossbar ingress adapters (Tile / Ring / Reduce / Im2col)
    #---------------------------------------------------------------------

    # Bind logical producer endpoints to the active egress crossbar(s).
    if num_noc_vcs == 1:
      xbar_ld_req   = s.crossbar.recv[kLoadRequestInportIdx]
      xbar_ld_resp  = s.crossbar.recv[kLoadResponseInportIdx]
      xbar_st_req   = s.crossbar.recv[kStoreRequestInportIdx]
      xbar_cpu_ctrl = s.crossbar.recv[kFromCpuCtrlAndDataIdx]
      xbar_cpu_req  = None
      xbar_ring     = s.crossbar.recv[kFromInterTileRingIdx]
      xbar_reduce   = s.crossbar.recv[kFromReduceUnitIdx]
      xbar_im2col   = s.crossbar.recv[kFromIm2colIdx]
    elif num_noc_vcs == 2:
      xbar_ld_req   = s.ctrl_req_xbar.recv[0]
      xbar_st_req   = s.ctrl_req_xbar.recv[1]
      xbar_cpu_ctrl = s.ctrl_req_xbar.recv[2]
      xbar_cpu_req  = None
      xbar_ring     = s.ctrl_req_xbar.recv[3]
      xbar_im2col   = s.ctrl_req_xbar.recv[4]
      xbar_ld_resp  = s.resp_xbar.recv[0]
      xbar_reduce   = s.resp_xbar.recv[1]
    else:
      xbar_cpu_ctrl = s.ctrl_xbar.recv[0]
      xbar_ring     = s.ctrl_xbar.recv[1]
      xbar_ld_req   = s.req_xbar.recv[0]
      xbar_st_req   = s.req_xbar.recv[1]
      xbar_cpu_req  = s.req_xbar.recv[2]
      xbar_im2col   = s.req_xbar.recv[3]
      xbar_ld_resp  = s.resp_xbar.recv[0]
      xbar_reduce   = s.resp_xbar.recv[1]

    # GlobalReduceUnit already emits ControllerXbarPktType directly.
    if has_global_reduce:
      xbar_reduce //= s.global_reduce_unit.send
    else:
      xbar_reduce.val //= b1(0)
      xbar_reduce.msg //= ControllerXbarPktType()

    # Tile load/store/response queues: structural val/rdy + dst=0 pack.
    ld_req_q  = s.recv_from_tile_load_request_pkt_queue
    ld_resp_q = s.recv_from_tile_load_response_pkt_queue
    st_req_q  = s.recv_from_tile_store_request_pkt_queue

    s.xbar_ld_req_msg  = Wire( ControllerXbarPktType )
    s.xbar_ld_resp_msg = Wire( ControllerXbarPktType )
    s.xbar_st_req_msg  = Wire( ControllerXbarPktType )

    xbar_ld_req.val  //= ld_req_q.send.val
    xbar_ld_req.rdy  //= ld_req_q.send.rdy
    xbar_ld_req.msg  //= s.xbar_ld_req_msg
    xbar_ld_resp.val //= ld_resp_q.send.val
    xbar_ld_resp.rdy //= ld_resp_q.send.rdy
    xbar_ld_resp.msg //= s.xbar_ld_resp_msg
    xbar_st_req.val  //= st_req_q.send.val
    xbar_st_req.rdy  //= st_req_q.send.rdy
    xbar_st_req.msg  //= s.xbar_st_req_msg

    @update
    def up_xbar_tile_msgs():
      s.xbar_ld_req_msg @= ControllerXbarPktType(
        0, s.recv_from_tile_load_request_pkt_queue.send.msg )
      s.xbar_ld_resp_msg @= ControllerXbarPktType(
        0, s.recv_from_tile_load_response_pkt_queue.send.msg )
      s.xbar_st_req_msg @= ControllerXbarPktType(
        0, s.recv_from_tile_store_request_pkt_queue.send.msg )

    # Intra-CGRA control ring -> Ctrl crossbar input.
    # Drive val/rdy inside @update blocks (rather than //=) so callers
    # with has_ctrl_ring = False that leave recv_from_ctrl_ring_pkt
    # unwired elaborate without NoWriterError. A CMD_COMPLETE is held
    # here while writes are still pending (see mem_write_pending).
    s.hold_complete = Wire( b1 )
    s.xbar_ring_val = Wire( b1 )
    s.xbar_ring_rdy = Wire( b1 )
    s.xbar_ring_msg = Wire( ControllerXbarPktType )

    xbar_ring.val   //= s.xbar_ring_val
    s.xbar_ring_rdy //= xbar_ring.rdy
    xbar_ring.msg   //= s.xbar_ring_msg

    @update
    def up_xbar_ring_fwd():
      ring_pkt = s.recv_from_ctrl_ring_pkt.msg
      # Only writes into this CGRA's own SPM are tracked. Tile stores
      # that reach recv_from_tile_store_request_pkt target another CGRA
      # (the data memory forwards only out-of-range addresses), and
      # nothing here can tell when they land there.
      s.hold_complete @= ( ring_pkt.payload.cmd == CMD_COMPLETE ) & (
        s.mem_write_pending |
        s.send_to_mem_store_request_queue.send.val
      )
      s.xbar_ring_val @= s.recv_from_ctrl_ring_pkt.val & ~s.hold_complete
      s.xbar_ring_msg @= ControllerXbarPktType(
        0,
        InterCgraPktType(
          s.cgra_id,
          ring_pkt.dst_cgra_id,
          s.idTo2d_x_lut[s.cgra_id],
          s.idTo2d_y_lut[s.cgra_id],
          ring_pkt.dst_cgra_x,
          ring_pkt.dst_cgra_y,
          ring_pkt.src,
          ring_pkt.dst,
          0, 0, 0,
          ring_pkt.payload,
        ),
      )

    @update
    def up_xbar_ring_rdy():
      s.recv_from_ctrl_ring_pkt.rdy @= s.xbar_ring_rdy & ~s.hold_complete

    # Im2col engine preload path -> Req crossbar input.
    if has_im2col_engine:
      im_q              = s.recv_from_im2col_pkt_queue
      s.xbar_im2col_msg = Wire( ControllerXbarPktType )
      s.recv_from_im2col_pkt //= im_q.recv
      xbar_im2col.val        //= im_q.send.val
      xbar_im2col.rdy        //= im_q.send.rdy
      xbar_im2col.msg        //= s.xbar_im2col_msg

      @update
      def up_xbar_im2col_msg():
        im_pkt = s.recv_from_im2col_pkt_queue.send.msg
        s.xbar_im2col_msg @= ControllerXbarPktType(
          0,
          InterCgraPktType(
            s.cgra_id,
            im_pkt.dst_cgra_id,
            0, 0,
            s.idTo2d_x_lut[im_pkt.dst_cgra_id],
            s.idTo2d_y_lut[im_pkt.dst_cgra_id],
            num_tiles,
            im_pkt.dst,
            0, 0, 0,
            im_pkt.payload,
          ),
        )
    else:
      s.recv_from_im2col_pkt.rdy //= b1(0)
      xbar_im2col.val            //= b1(0)
      xbar_im2col.msg            //= ControllerXbarPktType()

    #---------------------------------------------------------------------
    # Plane 2: CPU ingress demux and DMA configuration registers
    #---------------------------------------------------------------------

    s.cpu_cmd        = Wire( CmdType )
    s.cpu_is_dma_cfg = Wire( b1 )
    s.cpu_is_dma_cmd = Wire( b1 )
    s.cpu_is_im2col  = Wire( b1 )

    s.cpu_cmd //= s.recv_from_cpu_pkt_queue.send.msg.payload.cmd

    if has_dma_ports:
      s.dma_dram_addr_lo = Wire( DmaDramAddrPartType )
      s.dma_dram_addr_hi = Wire( DmaDramAddrPartType )
      s.dma_spm_addr     = Wire( DmaSpmAddrType )
      s.dma_bytes        = Wire( DmaBytesType )
      s.dma_tag          = Wire( DmaTagType )
      s.dma_cfg_fire     = Wire( b1 )
      s.cpu_data         = Wire( DataPayloadType )
      s.cpu_data_addr    = Wire( DataAddrType )

      cpu_pl          = s.recv_from_cpu_pkt_queue.send.msg.payload
      s.cpu_data      //= cpu_pl.data.payload
      s.cpu_data_addr //= cpu_pl.data_addr

      @update
      def up_cpu_dma_decode():
        s.cpu_is_dma_cfg @= (
          ( s.cpu_cmd == CMD_DMA_CONFIG_DRAM_ADDR_LO ) |
          ( s.cpu_cmd == CMD_DMA_CONFIG_DRAM_ADDR_HI ) |
          ( s.cpu_cmd == CMD_DMA_CONFIG_SPM_ADDR ) |
          ( s.cpu_cmd == CMD_DMA_CONFIG_BYTES ) |
          ( s.cpu_cmd == CMD_DMA_CONFIG_TAG )
        )
        s.cpu_is_dma_cmd @= (
          ( s.cpu_cmd == CMD_DMA_MVIN ) |
          ( s.cpu_cmd == CMD_DMA_MVOUT )
        )
        s.dma_cfg_fire @= (
          s.recv_from_cpu_pkt_queue.send.val & s.cpu_is_dma_cfg
        )

      @update_ff
      def up_dma_cmd_regs():
        if s.reset:
          s.dma_dram_addr_lo <<= DmaDramAddrPartType(0)
          s.dma_dram_addr_hi <<= DmaDramAddrPartType(0)
          s.dma_spm_addr     <<= DmaSpmAddrType(0)
          s.dma_bytes        <<= DmaBytesType(0)
          s.dma_tag          <<= DmaTagType(0)
        elif s.dma_cfg_fire:
          if s.cpu_cmd == CMD_DMA_CONFIG_DRAM_ADDR_LO:
            s.dma_dram_addr_lo <<= DmaDramAddrPartType( s.cpu_data )
          elif s.cpu_cmd == CMD_DMA_CONFIG_DRAM_ADDR_HI:
            s.dma_dram_addr_hi <<= DmaDramAddrPartType( s.cpu_data )
          elif s.cpu_cmd == CMD_DMA_CONFIG_SPM_ADDR:
            s.dma_spm_addr <<= zext( s.cpu_data_addr, DmaSpmAddrType )
          elif s.cpu_cmd == CMD_DMA_CONFIG_BYTES:
            s.dma_bytes <<= DmaBytesType( s.cpu_data )
          elif s.cpu_cmd == CMD_DMA_CONFIG_TAG:
            s.dma_tag <<= trunc( s.cpu_data, DmaTagType )

      @update
      def up_dma_cmd_out():
        s.dma_cmd.val @= (
          s.recv_from_cpu_pkt_queue.send.val & s.cpu_is_dma_cmd
        )
        if s.cpu_cmd == CMD_DMA_MVIN:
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
    else:
      s.cpu_is_dma_cfg //= b1(0)
      s.cpu_is_dma_cmd //= b1(0)
      s.dma_cmd.val    //= b1(0)
      s.dma_cmd.msg    //= DmaCmdType()

    if has_im2col_engine:
      @update
      def up_cpu_im2col_decode():
        s.cpu_is_im2col @= (
          ( s.cpu_cmd == CMD_IM2COL_LAUNCH ) |
          ( s.cpu_cmd == CMD_IM2COL_H ) |
          ( s.cpu_cmd == CMD_IM2COL_W ) |
          ( s.cpu_cmd == CMD_IM2COL_KH ) |
          ( s.cpu_cmd == CMD_IM2COL_KW ) |
          ( s.cpu_cmd == CMD_IM2COL_LOG2_STRIDE ) |
          ( s.cpu_cmd == CMD_IM2COL_DST_SRAM_BASE )
        )

      @update
      def up_im2col_cmd_out():
        s.send_to_im2col_engine_pkt.val @= (
          s.recv_from_cpu_pkt_queue.send.val & s.cpu_is_im2col
        )
        s.send_to_im2col_engine_pkt.msg @= s.recv_from_cpu_pkt_queue.send.msg
    else:
      s.cpu_is_im2col                 //= b1(0)
      s.send_to_im2col_engine_pkt.val //= b1(0)
      s.send_to_im2col_engine_pkt.msg //= IntraCgraPktType()

    # Forward CPU -> egress crossbar(s) (pure forward).
    s.zero_xbar_pkt     = Wire( ControllerXbarPktType )
    s.zero_xbar_pkt   //= ControllerXbarPktType()
    s.xbar_cpu_msg      = Wire( ControllerXbarPktType )
    s.xbar_cpu_ctrl_val = Wire( b1 )
    s.cpu_ctrl_xbar_rdy = Wire( b1 )

    xbar_cpu_ctrl.val   //= s.xbar_cpu_ctrl_val
    xbar_cpu_ctrl.msg   //= s.xbar_cpu_msg
    s.cpu_ctrl_xbar_rdy //= xbar_cpu_ctrl.rdy

    if num_noc_vcs == 3:
      s.cpu_is_mem_req   = Wire( b1 )
      s.xbar_cpu_req_val = Wire( b1 )
      s.cpu_req_xbar_rdy = Wire( b1 )

      xbar_cpu_req.val   //= s.xbar_cpu_req_val
      xbar_cpu_req.msg   //= s.xbar_cpu_msg
      s.cpu_req_xbar_rdy //= xbar_cpu_req.rdy

      @update
      def up_cpu_to_xbar_fwd_3vc():
        cpu_pkt  = s.recv_from_cpu_pkt_queue.send.msg
        is_local = s.cpu_is_dma_cfg | s.cpu_is_dma_cmd | s.cpu_is_im2col
        is_mem   = ( ( s.cpu_cmd == CMD_LOAD_REQUEST ) |
                     ( s.cpu_cmd == CMD_STORE_REQUEST ) )
        s.cpu_is_mem_req   @= is_mem
        s.xbar_cpu_ctrl_val @= (
          s.recv_from_cpu_pkt_queue.send.val & ~is_local & ~is_mem
        )
        s.xbar_cpu_req_val @= (
          s.recv_from_cpu_pkt_queue.send.val & ~is_local & is_mem
        )
        if is_local:
          s.xbar_cpu_msg @= s.zero_xbar_pkt
        else:
          s.xbar_cpu_msg @= ControllerXbarPktType(
            0,
            InterCgraPktType(
              s.cgra_id,
              cpu_pkt.dst_cgra_id,
              0, 0,
              s.idTo2d_x_lut[cpu_pkt.dst_cgra_id],
              s.idTo2d_y_lut[cpu_pkt.dst_cgra_id],
              num_tiles,
              cpu_pkt.dst,
              0, 0, 0,
              cpu_pkt.payload,
            ),
          )

      # Backward ready mux for recv_from_cpu_pkt_queue (pure backward).
      @update
      def up_cpu_ingress_rdy_3vc():
        if s.cpu_is_dma_cfg:
          s.recv_from_cpu_pkt_queue.send.rdy @= b1(1)
        elif s.cpu_is_dma_cmd:
          s.recv_from_cpu_pkt_queue.send.rdy @= s.dma_cmd.rdy
        elif s.cpu_is_im2col:
          s.recv_from_cpu_pkt_queue.send.rdy @= s.send_to_im2col_engine_pkt.rdy
        elif s.cpu_is_mem_req:
          s.recv_from_cpu_pkt_queue.send.rdy @= s.cpu_req_xbar_rdy
        else:
          s.recv_from_cpu_pkt_queue.send.rdy @= s.cpu_ctrl_xbar_rdy
    else:
      @update
      def up_cpu_to_xbar_fwd():
        cpu_pkt  = s.recv_from_cpu_pkt_queue.send.msg
        is_local = s.cpu_is_dma_cfg | s.cpu_is_dma_cmd | s.cpu_is_im2col
        s.xbar_cpu_ctrl_val @= (
          s.recv_from_cpu_pkt_queue.send.val & ~is_local
        )
        if is_local:
          s.xbar_cpu_msg @= s.zero_xbar_pkt
        else:
          s.xbar_cpu_msg @= ControllerXbarPktType(
            0,
            InterCgraPktType(
              s.cgra_id,
              cpu_pkt.dst_cgra_id,
              0, 0,
              s.idTo2d_x_lut[cpu_pkt.dst_cgra_id],
              s.idTo2d_y_lut[cpu_pkt.dst_cgra_id],
              num_tiles,
              cpu_pkt.dst,
              0, 0, 0,
              cpu_pkt.payload,
            ),
          )

      # Backward ready mux for recv_from_cpu_pkt_queue (pure backward).
      @update
      def up_cpu_ingress_rdy():
        if s.cpu_is_dma_cfg:
          s.recv_from_cpu_pkt_queue.send.rdy @= b1(1)
        elif s.cpu_is_dma_cmd:
          s.recv_from_cpu_pkt_queue.send.rdy @= s.dma_cmd.rdy
        elif s.cpu_is_im2col:
          s.recv_from_cpu_pkt_queue.send.rdy @= s.send_to_im2col_engine_pkt.rdy
        else:
          s.recv_from_cpu_pkt_queue.send.rdy @= s.cpu_ctrl_xbar_rdy

    #---------------------------------------------------------------------
    # Plane 3: NoC egress address-to-controller remapping
    #---------------------------------------------------------------------

    s.addr_dst_id = Wire( CgraIdType )

    if num_noc_vcs == 1:
      s.send_to_inter_cgra_noc.val //= s.crossbar.send[0].val
      s.crossbar.send[0].rdy       //= s.send_to_inter_cgra_noc.rdy

      @update
      def up_noc_egress_addr():
        egress_addr = s.crossbar.send[0].msg.inter_cgra_pkt.payload.data_addr
        s.addr_dst_id @= s.addr2controller_lut[
          trunc( egress_addr >> addr_offset_nbits, CgraIdType )
        ]

      @update
      def up_noc_egress_msg():
        egress_pkt = s.crossbar.send[0].msg.inter_cgra_pkt
        s.send_to_inter_cgra_noc.msg @= egress_pkt
        if ( ( egress_pkt.payload.cmd == CMD_LOAD_REQUEST ) |
             ( egress_pkt.payload.cmd == CMD_STORE_REQUEST ) ):
          s.send_to_inter_cgra_noc.msg.dst   @= s.addr_dst_id
          s.send_to_inter_cgra_noc.msg.dst_x @= s.idTo2d_x_lut[s.addr_dst_id]
          s.send_to_inter_cgra_noc.msg.dst_y @= s.idTo2d_y_lut[s.addr_dst_id]

    elif num_noc_vcs == 2:
      # VC0 (Ctrl + Req): apply address remap for LOAD/STORE requests.
      s.send_to_inter_cgra_noc[0].val //= s.ctrl_req_xbar.send[0].val
      s.ctrl_req_xbar.send[0].rdy     //= s.send_to_inter_cgra_noc[0].rdy

      @update
      def up_noc_egress_addr_2vc():
        egress_addr = (
          s.ctrl_req_xbar.send[0].msg.inter_cgra_pkt.payload.data_addr
        )
        s.addr_dst_id @= s.addr2controller_lut[
          trunc( egress_addr >> addr_offset_nbits, CgraIdType )
        ]

      @update
      def up_noc_egress_msg_2vc():
        egress_pkt = s.ctrl_req_xbar.send[0].msg.inter_cgra_pkt
        s.send_to_inter_cgra_noc[0].msg @= egress_pkt
        if ( ( egress_pkt.payload.cmd == CMD_LOAD_REQUEST ) |
             ( egress_pkt.payload.cmd == CMD_STORE_REQUEST ) ):
          s.send_to_inter_cgra_noc[0].msg.dst   @= s.addr_dst_id
          s.send_to_inter_cgra_noc[0].msg.dst_x @= (
            s.idTo2d_x_lut[s.addr_dst_id]
          )
          s.send_to_inter_cgra_noc[0].msg.dst_y @= (
            s.idTo2d_y_lut[s.addr_dst_id]
          )

      # VC1 (Resp): direct structural passthrough (no address remap).
      s.send_to_inter_cgra_noc[1].val //= s.resp_xbar.send[0].val
      s.send_to_inter_cgra_noc[1].msg //= (
        s.resp_xbar.send[0].msg.inter_cgra_pkt
      )
      s.resp_xbar.send[0].rdy         //= s.send_to_inter_cgra_noc[1].rdy

    else:
      # VC0 (Ctrl): direct structural passthrough (no address remap).
      s.send_to_inter_cgra_noc[kVcCtrl].val //= s.ctrl_xbar.send[0].val
      s.send_to_inter_cgra_noc[kVcCtrl].msg //= (
        s.ctrl_xbar.send[0].msg.inter_cgra_pkt
      )
      s.ctrl_xbar.send[0].rdy //= s.send_to_inter_cgra_noc[kVcCtrl].rdy

      # VC1 (Req): apply address-to-controller remapping.
      s.send_to_inter_cgra_noc[kVcReq].val //= s.req_xbar.send[0].val
      s.req_xbar.send[0].rdy               //= (
        s.send_to_inter_cgra_noc[kVcReq].rdy
      )

      @update
      def up_noc_egress_addr_3vc():
        egress_addr = (
          s.req_xbar.send[0].msg.inter_cgra_pkt.payload.data_addr
        )
        s.addr_dst_id @= s.addr2controller_lut[
          trunc( egress_addr >> addr_offset_nbits, CgraIdType )
        ]

      @update
      def up_noc_egress_msg_3vc():
        egress_pkt = s.req_xbar.send[0].msg.inter_cgra_pkt
        s.send_to_inter_cgra_noc[kVcReq].msg @= egress_pkt
        if ( ( egress_pkt.payload.cmd == CMD_LOAD_REQUEST ) |
             ( egress_pkt.payload.cmd == CMD_STORE_REQUEST ) ):
          s.send_to_inter_cgra_noc[kVcReq].msg.dst   @= s.addr_dst_id
          s.send_to_inter_cgra_noc[kVcReq].msg.dst_x @= (
            s.idTo2d_x_lut[s.addr_dst_id]
          )
          s.send_to_inter_cgra_noc[kVcReq].msg.dst_y @= (
            s.idTo2d_y_lut[s.addr_dst_id]
          )

      # VC2 (Resp): direct structural passthrough (no address remap).
      s.send_to_inter_cgra_noc[kVcResp].val //= s.resp_xbar.send[0].val
      s.send_to_inter_cgra_noc[kVcResp].msg //= (
        s.resp_xbar.send[0].msg.inter_cgra_pkt
      )
      s.resp_xbar.send[0].rdy //= s.send_to_inter_cgra_noc[kVcResp].rdy

    #---------------------------------------------------------------------
    # Plane 4 & 5: NoC ingress demux and CPU egress arbitration
    #---------------------------------------------------------------------

    s.dma_done_win = Wire( b1 )

    if num_noc_vcs == 1:
      s.noc_as_intra_pkt    = Wire( IntraCgraPktType )
      s.noc_is_ld_req       = Wire( b1 )
      s.noc_is_st_req       = Wire( b1 )
      s.noc_is_ld_resp_tile = Wire( b1 )
      s.noc_to_cpu          = Wire( b1 )
      s.noc_is_leaf_done    = Wire( b1 )
      s.noc_is_reduce_data  = Wire( b1 )
      s.noc_is_reduce_cnt   = Wire( b1 )
      s.noc_is_ctrl_ring    = Wire( b1 )

      @update
      def up_noc_ingress_decode():
        pkt = s.recv_from_inter_cgra_noc.msg
        cmd = pkt.payload.cmd

        s.noc_as_intra_pkt @= IntraCgraPktType(
          pkt.src_tile_id,
          pkt.dst_tile_id,
          pkt.src,
          pkt.dst,
          pkt.src_x,
          pkt.src_y,
          pkt.dst_x,
          pkt.dst_y,
          0, 0,
          pkt.payload,
        )

        s.noc_is_ld_req       @= ( cmd == CMD_LOAD_REQUEST )
        s.noc_is_st_req       @= ( cmd == CMD_STORE_REQUEST )
        s.noc_is_ld_resp_tile @= ( ( cmd == CMD_LOAD_RESPONSE ) &
                                   ( pkt.dst_tile_id != num_tiles ) )
        # CPU-bound NoC packets: CMD_COMPLETE and CMD_LOAD_RESPONSE
        # targeting the CPU pseudo-tile (dst_tile_id == num_tiles; #116).
        s.noc_to_cpu          @= ( ( cmd == CMD_COMPLETE ) |
                                   ( ( cmd == CMD_LOAD_RESPONSE ) &
                                     ( pkt.dst_tile_id == num_tiles ) ) )
        s.noc_is_leaf_done    @= ( cmd == CMD_LEAF_COUNTER_COMPLETE )
        s.noc_is_reduce_data  @= ( ( cmd == CMD_GLOBAL_REDUCE_ADD ) |
                                   ( cmd == CMD_GLOBAL_REDUCE_MUL ) )
        s.noc_is_reduce_cnt   @= ( cmd == CMD_GLOBAL_REDUCE_COUNT )
        s.noc_is_ctrl_ring    @= (
          ( cmd == CMD_CONFIG ) |
          ( cmd == CMD_CONFIG_PROLOGUE_FU ) |
          ( cmd == CMD_CONFIG_PROLOGUE_FU_CROSSBAR ) |
          ( cmd == CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR ) |
          ( cmd == CMD_CONFIG_TOTAL_CTRL_COUNT ) |
          ( cmd == CMD_CONFIG_COUNT_PER_ITER ) |
          ( cmd == CMD_CONFIG_CTRL_LOWER_BOUND ) |
          ( cmd == CMD_CONST ) |
          ( cmd == CMD_GLOBAL_REDUCE_ADD_RESPONSE ) |
          ( cmd == CMD_GLOBAL_REDUCE_MUL_RESPONSE ) |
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

      if has_global_reduce:
        @update
        def up_noc_ingress_reduce():
          noc_val = s.recv_from_inter_cgra_noc.val
          noc_msg = s.recv_from_inter_cgra_noc.msg
          s.global_reduce_unit.recv_data.val  @= (
            noc_val & s.noc_is_reduce_data
          )
          s.global_reduce_unit.recv_data.msg  @= noc_msg
          s.global_reduce_unit.recv_count.val @= (
            noc_val & s.noc_is_reduce_cnt
          )
          s.global_reduce_unit.recv_count.msg @= noc_msg

      # Pure forward NoC ingress routing (never reads downstream .rdy).
      @update
      def up_noc_ingress_fwd():
        noc_val = s.recv_from_inter_cgra_noc.val
        noc_msg = s.recv_from_inter_cgra_noc.msg

        s.send_to_mem_load_request_queue.recv.val @= (
          noc_val & s.noc_is_ld_req
        )
        s.send_to_mem_load_request_queue.recv.msg @= noc_msg

        s.send_to_mem_store_request_queue.recv.val @= (
          noc_val & s.noc_is_st_req
        )
        s.send_to_mem_store_request_queue.recv.msg @= noc_msg

        s.send_to_tile_load_response_queue.recv.val @= (
          noc_val & s.noc_is_ld_resp_tile
        )
        s.send_to_tile_load_response_queue.recv.msg @= noc_msg

        s.send_to_ctrl_ring_pkt.val @= noc_val & s.noc_is_ctrl_ring
        s.send_to_ctrl_ring_pkt.msg @= s.noc_as_intra_pkt

      if has_dma_ports:
        s.dma_done_win //= s.dma_done.val
        s.dma_done.rdy //= s.send_to_cpu_pkt_queue.recv.rdy

        @update
        def up_cpu_egress_fwd_dma():
          if s.dma_done_win:
            s.send_to_cpu_pkt_queue.recv.val @= b1(1)
            s.send_to_cpu_pkt_queue.recv.msg @= IntraCgraPktType(
              num_tiles,
              num_tiles,
              s.cgra_id,
              s.cgra_id,
              s.idTo2d_x_lut[s.cgra_id],
              s.idTo2d_y_lut[s.cgra_id],
              s.idTo2d_x_lut[s.cgra_id],
              s.idTo2d_y_lut[s.cgra_id],
              s.dma_done.msg.dma_tag,
              0,
              CgraPayloadType(
                CMD_DMA_DONE,
                DataType( zext( s.dma_done.msg.dma_tag, DataPayloadType ),
                          1, 0, 0 ),
                0, 0, 0, 0,
              ),
            )
          else:
            s.send_to_cpu_pkt_queue.recv.val @= (
              s.recv_from_inter_cgra_noc.val & s.noc_to_cpu
            )
            s.send_to_cpu_pkt_queue.recv.msg @= s.noc_as_intra_pkt
      else:
        s.dma_done_win                   //= b1(0)
        s.dma_done.rdy                   //= b1(0)
        s.send_to_cpu_pkt_queue.recv.msg //= s.noc_as_intra_pkt

        @update
        def up_cpu_egress_fwd_noc():
          s.send_to_cpu_pkt_queue.recv.val @= (
            s.recv_from_inter_cgra_noc.val & s.noc_to_cpu
          )

      # Pure backward ready mux for recv_from_inter_cgra_noc.
      # When dma_done_win is asserted, CPU-bound NoC packets stall
      # (rdy = 0) and retry next cycle instead of being dropped.
      @update
      def up_noc_ingress_rdy():
        s.recv_from_inter_cgra_noc.rdy @= b1(0)
        if s.recv_from_inter_cgra_noc.val:
          if s.noc_is_ld_req:
            s.recv_from_inter_cgra_noc.rdy @= (
              s.send_to_mem_load_request_queue.recv.rdy
            )
          elif s.noc_is_st_req:
            s.recv_from_inter_cgra_noc.rdy @= (
              s.send_to_mem_store_request_queue.recv.rdy
            )
          elif s.noc_is_ld_resp_tile:
            s.recv_from_inter_cgra_noc.rdy @= (
              s.send_to_tile_load_response_queue.recv.rdy
            )
          elif s.noc_to_cpu:
            s.recv_from_inter_cgra_noc.rdy @= (
              s.send_to_cpu_pkt_queue.recv.rdy & ~s.dma_done_win
            )
          elif s.noc_is_leaf_done:
            s.recv_from_inter_cgra_noc.rdy @= b1(1)
          elif s.noc_is_reduce_data:
            s.recv_from_inter_cgra_noc.rdy @= s.reduce_data_rdy
          elif s.noc_is_reduce_cnt:
            s.recv_from_inter_cgra_noc.rdy @= s.reduce_count_rdy
          elif s.noc_is_ctrl_ring:
            s.recv_from_inter_cgra_noc.rdy @= s.send_to_ctrl_ring_pkt.rdy

    else:
      # Multi-VC ingress: each VC decodes and drains independently.
      # Response VC (vc_resp) has strict priority over Ctrl VC on the two
      # shared sinks (send_to_ctrl_ring_pkt, send_to_cpu_pkt_queue) and
      # exclusive ownership of send_to_tile_load_response_queue.
      vc_resp = num_noc_vcs - 1

      s.resp_as_intra_pkt  = Wire( IntraCgraPktType )
      s.resp_is_ld_tile    = Wire( b1 )
      s.resp_is_ld_cpu     = Wire( b1 )
      s.resp_is_red_resp   = Wire( b1 )
      s.resp_to_cpu_val    = Wire( b1 )
      s.resp_to_ring_val   = Wire( b1 )

      s.ctrl_as_intra_pkt  = Wire( IntraCgraPktType )
      s.ctrl_to_cpu        = Wire( b1 )
      s.ctrl_is_leaf_done  = Wire( b1 )
      s.ctrl_is_reduce_dat = Wire( b1 )
      s.ctrl_is_reduce_cnt = Wire( b1 )
      s.ctrl_is_ring       = Wire( b1 )

      @update
      def up_vc_resp_decode():
        pkt = s.recv_from_inter_cgra_noc[vc_resp].msg
        cmd = pkt.payload.cmd
        val = s.recv_from_inter_cgra_noc[vc_resp].val

        s.resp_as_intra_pkt @= IntraCgraPktType(
          pkt.src_tile_id,
          pkt.dst_tile_id,
          pkt.src,
          pkt.dst,
          pkt.src_x,
          pkt.src_y,
          pkt.dst_x,
          pkt.dst_y,
          0, 0,
          pkt.payload,
        )

        s.resp_is_ld_tile  @= ( ( cmd == CMD_LOAD_RESPONSE ) &
                                ( pkt.dst_tile_id != num_tiles ) )
        s.resp_is_ld_cpu   @= ( ( cmd == CMD_LOAD_RESPONSE ) &
                                ( pkt.dst_tile_id == num_tiles ) )
        s.resp_is_red_resp @= (
          ( cmd == CMD_GLOBAL_REDUCE_ADD_RESPONSE ) |
          ( cmd == CMD_GLOBAL_REDUCE_MUL_RESPONSE )
        )
        s.resp_to_cpu_val  @= val & s.resp_is_ld_cpu
        s.resp_to_ring_val @= val & s.resp_is_red_resp

      @update
      def up_vc_resp_tile_fwd():
        s.send_to_tile_load_response_queue.recv.val @= (
          s.recv_from_inter_cgra_noc[vc_resp].val & s.resp_is_ld_tile
        )
        s.send_to_tile_load_response_queue.recv.msg @= (
          s.recv_from_inter_cgra_noc[vc_resp].msg
        )

      @update
      def up_vc_resp_rdy():
        s.recv_from_inter_cgra_noc[vc_resp].rdy @= b1(0)
        if s.recv_from_inter_cgra_noc[vc_resp].val:
          if s.resp_is_ld_tile:
            s.recv_from_inter_cgra_noc[vc_resp].rdy @= (
              s.send_to_tile_load_response_queue.recv.rdy
            )
          elif s.resp_is_ld_cpu:
            s.recv_from_inter_cgra_noc[vc_resp].rdy @= (
              s.send_to_cpu_pkt_queue.recv.rdy & ~s.dma_done_win
            )
          elif s.resp_is_red_resp:
            s.recv_from_inter_cgra_noc[vc_resp].rdy @= (
              s.send_to_ctrl_ring_pkt.rdy
            )

      s.req_is_ld = Wire( b1 )
      s.req_is_st = Wire( b1 )

      if num_noc_vcs == 3:
        @update
        def up_vc_req_decode():
          cmd = s.recv_from_inter_cgra_noc[kVcReq].msg.payload.cmd
          s.req_is_ld @= ( cmd == CMD_LOAD_REQUEST )
          s.req_is_st @= ( cmd == CMD_STORE_REQUEST )

        @update
        def up_vc_req_fwd():
          req_val = s.recv_from_inter_cgra_noc[kVcReq].val
          req_msg = s.recv_from_inter_cgra_noc[kVcReq].msg

          s.send_to_mem_load_request_queue.recv.val  @= req_val & s.req_is_ld
          s.send_to_mem_load_request_queue.recv.msg  @= req_msg
          s.send_to_mem_store_request_queue.recv.val @= req_val & s.req_is_st
          s.send_to_mem_store_request_queue.recv.msg @= req_msg

        @update
        def up_vc_req_rdy():
          s.recv_from_inter_cgra_noc[kVcReq].rdy @= b1(0)
          if s.recv_from_inter_cgra_noc[kVcReq].val:
            if s.req_is_ld:
              s.recv_from_inter_cgra_noc[kVcReq].rdy @= (
                s.send_to_mem_load_request_queue.recv.rdy
              )
            elif s.req_is_st:
              s.recv_from_inter_cgra_noc[kVcReq].rdy @= (
                s.send_to_mem_store_request_queue.recv.rdy
              )
      else:
        @update
        def up_vc0_req_decode():
          cmd = s.recv_from_inter_cgra_noc[0].msg.payload.cmd
          s.req_is_ld @= ( cmd == CMD_LOAD_REQUEST )
          s.req_is_st @= ( cmd == CMD_STORE_REQUEST )

        @update
        def up_vc0_req_fwd():
          req_val = s.recv_from_inter_cgra_noc[0].val
          req_msg = s.recv_from_inter_cgra_noc[0].msg

          s.send_to_mem_load_request_queue.recv.val  @= req_val & s.req_is_ld
          s.send_to_mem_load_request_queue.recv.msg  @= req_msg
          s.send_to_mem_store_request_queue.recv.val @= req_val & s.req_is_st
          s.send_to_mem_store_request_queue.recv.msg @= req_msg

      @update
      def up_vc_ctrl_decode():
        pkt = s.recv_from_inter_cgra_noc[kVcCtrl].msg
        cmd = pkt.payload.cmd

        s.ctrl_as_intra_pkt @= IntraCgraPktType(
          pkt.src_tile_id,
          pkt.dst_tile_id,
          pkt.src,
          pkt.dst,
          pkt.src_x,
          pkt.src_y,
          pkt.dst_x,
          pkt.dst_y,
          0, 0,
          pkt.payload,
        )

        s.ctrl_to_cpu        @= ( cmd == CMD_COMPLETE )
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

      if has_global_reduce:
        @update
        def up_vc_ctrl_reduce():
          ctrl_val = s.recv_from_inter_cgra_noc[kVcCtrl].val
          ctrl_msg = s.recv_from_inter_cgra_noc[kVcCtrl].msg
          s.global_reduce_unit.recv_data.val  @= (
            ctrl_val & s.ctrl_is_reduce_dat
          )
          s.global_reduce_unit.recv_data.msg  @= ctrl_msg
          s.global_reduce_unit.recv_count.val @= (
            ctrl_val & s.ctrl_is_reduce_cnt
          )
          s.global_reduce_unit.recv_count.msg @= ctrl_msg

      # Control VC forward + shared ctrl-ring priority (Resp > Ctrl).
      @update
      def up_vc_ctrl_fwd():
        ctrl_val = s.recv_from_inter_cgra_noc[kVcCtrl].val

        if s.resp_to_ring_val:
          s.send_to_ctrl_ring_pkt.val @= b1(1)
          s.send_to_ctrl_ring_pkt.msg @= s.resp_as_intra_pkt
        else:
          s.send_to_ctrl_ring_pkt.val @= ctrl_val & s.ctrl_is_ring
          s.send_to_ctrl_ring_pkt.msg @= s.ctrl_as_intra_pkt

      # CPU egress priority: dma_done > Resp VC > Ctrl VC.
      if has_dma_ports:
        s.dma_done_win //= s.dma_done.val
        s.dma_done.rdy //= s.send_to_cpu_pkt_queue.recv.rdy

        @update
        def up_vc_cpu_egress_fwd_dma():
          if s.dma_done_win:
            s.send_to_cpu_pkt_queue.recv.val @= b1(1)
            s.send_to_cpu_pkt_queue.recv.msg @= IntraCgraPktType(
              num_tiles,
              num_tiles,
              s.cgra_id,
              s.cgra_id,
              s.idTo2d_x_lut[s.cgra_id],
              s.idTo2d_y_lut[s.cgra_id],
              s.idTo2d_x_lut[s.cgra_id],
              s.idTo2d_y_lut[s.cgra_id],
              s.dma_done.msg.dma_tag,
              0,
              CgraPayloadType(
                CMD_DMA_DONE,
                DataType( zext( s.dma_done.msg.dma_tag, DataPayloadType ),
                          1, 0, 0 ),
                0, 0, 0, 0,
              ),
            )
          elif s.resp_to_cpu_val:
            s.send_to_cpu_pkt_queue.recv.val @= b1(1)
            s.send_to_cpu_pkt_queue.recv.msg @= s.resp_as_intra_pkt
          else:
            s.send_to_cpu_pkt_queue.recv.val @= (
              s.recv_from_inter_cgra_noc[kVcCtrl].val & s.ctrl_to_cpu
            )
            s.send_to_cpu_pkt_queue.recv.msg @= s.ctrl_as_intra_pkt
      else:
        s.dma_done_win //= b1(0)
        s.dma_done.rdy //= b1(0)

        @update
        def up_vc_cpu_egress_fwd():
          if s.resp_to_cpu_val:
            s.send_to_cpu_pkt_queue.recv.val @= b1(1)
            s.send_to_cpu_pkt_queue.recv.msg @= s.resp_as_intra_pkt
          else:
            s.send_to_cpu_pkt_queue.recv.val @= (
              s.recv_from_inter_cgra_noc[kVcCtrl].val & s.ctrl_to_cpu
            )
            s.send_to_cpu_pkt_queue.recv.msg @= s.ctrl_as_intra_pkt

      if num_noc_vcs == 3:
        @update
        def up_vc_ctrl_rdy_3vc():
          s.recv_from_inter_cgra_noc[kVcCtrl].rdy @= b1(0)
          if s.recv_from_inter_cgra_noc[kVcCtrl].val:
            if s.ctrl_to_cpu:
              s.recv_from_inter_cgra_noc[kVcCtrl].rdy @= (
                s.send_to_cpu_pkt_queue.recv.rdy &
                ~s.dma_done_win &
                ~s.resp_to_cpu_val
              )
            elif s.ctrl_is_leaf_done:
              s.recv_from_inter_cgra_noc[kVcCtrl].rdy @= b1(1)
            elif s.ctrl_is_reduce_dat:
              s.recv_from_inter_cgra_noc[kVcCtrl].rdy @= s.reduce_data_rdy
            elif s.ctrl_is_reduce_cnt:
              s.recv_from_inter_cgra_noc[kVcCtrl].rdy @= s.reduce_count_rdy
            elif s.ctrl_is_ring:
              s.recv_from_inter_cgra_noc[kVcCtrl].rdy @= (
                s.send_to_ctrl_ring_pkt.rdy & ~s.resp_to_ring_val
              )
      else:
        @update
        def up_vc_ctrl_rdy_2vc():
          s.recv_from_inter_cgra_noc[0].rdy @= b1(0)
          if s.recv_from_inter_cgra_noc[0].val:
            if s.req_is_ld:
              s.recv_from_inter_cgra_noc[0].rdy @= (
                s.send_to_mem_load_request_queue.recv.rdy
              )
            elif s.req_is_st:
              s.recv_from_inter_cgra_noc[0].rdy @= (
                s.send_to_mem_store_request_queue.recv.rdy
              )
            elif s.ctrl_to_cpu:
              s.recv_from_inter_cgra_noc[0].rdy @= (
                s.send_to_cpu_pkt_queue.recv.rdy &
                ~s.dma_done_win &
                ~s.resp_to_cpu_val
              )
            elif s.ctrl_is_leaf_done:
              s.recv_from_inter_cgra_noc[0].rdy @= b1(1)
            elif s.ctrl_is_reduce_dat:
              s.recv_from_inter_cgra_noc[0].rdy @= s.reduce_data_rdy
            elif s.ctrl_is_reduce_cnt:
              s.recv_from_inter_cgra_noc[0].rdy @= s.reduce_count_rdy
            elif s.ctrl_is_ring:
              s.recv_from_inter_cgra_noc[0].rdy @= (
                s.send_to_ctrl_ring_pkt.rdy & ~s.resp_to_ring_val
              )

  def line_trace( s ):
    cpu_in_str   = f"recv_from_cpu_pkt: {s.recv_from_cpu_pkt.msg}"
    cpu_q_msg    = s.recv_from_cpu_pkt_queue.send.msg
    cpu_q_str    = f"recv_from_cpu_pkt_queue.send: {cpu_q_msg}"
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
    if s.num_noc_vcs == 1:
      xbar_cpu    = s.crossbar.recv[kFromCpuCtrlAndDataIdx]
      xbar_in_str = (
        f"crossbar_recv.val:{xbar_cpu.val} "
        f"crossbar_recv.rdy:{xbar_cpu.rdy} "
        f"crossbar_recv.msg: {xbar_cpu.msg}"
      )
      xbar_str    = f"crossbar: {{{s.crossbar.line_trace()}}}"
      noc_in_str  = (
        f"recv_from_noc_pkt.val: {s.recv_from_inter_cgra_noc.val} "
        f"recv_from_noc_pkt.msg: {s.recv_from_inter_cgra_noc.msg} "
        f"recv_from_noc_pkt.rdy: {s.recv_from_inter_cgra_noc.rdy}"
      )
      noc_out_str = (
        f"send_to_noc_pkt: {s.send_to_inter_cgra_noc.msg}; "
        f"rdy: {s.send_to_inter_cgra_noc.rdy}; "
        f"val: {s.send_to_inter_cgra_noc.val}"
      )
    else:
      xbar_in_str = f"num_noc_vcs:{s.num_noc_vcs}"
      xbar_str    = f"resp_xbar: {{{s.resp_xbar.line_trace()}}}"
      noc_in_str  = ' | '.join([
        f"vc{v}.in(v={p.val},r={p.rdy})"
        for v, p in enumerate( s.recv_from_inter_cgra_noc )
      ])
      noc_out_str = ' | '.join([
        f"vc{v}.out(v={p.val},r={p.rdy})"
        for v, p in enumerate( s.send_to_inter_cgra_noc )
      ])
    return (
      f"{cpu_in_str} || {cpu_q_str} || {xbar_in_str} || {ring_out_str} || "
      f"{ld_req_in} || {ld_resp_in} || {st_req_in} || {xbar_str} || "
      f"{mem_ld_str} || {mem_st_str} || {noc_in_str} || {noc_out_str}\n"
    )

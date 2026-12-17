"""
==========================================================================
ControllerRTL.py
==========================================================================
Controller for each CGRA. Mutiple controllers are interconnected in a
multi-cgra system.

Author : Cheng Tan
  Date : Dec 2, 2024
"""

from ..lib.basic.val_rdy.ifcs import RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import SendIfcRTL
from ..lib.basic.val_rdy.queues import NormalQueueRTL
from ..lib.messages import *
from ..lib.opt_type import *
from ..lib.util.common import *
from pymtl3_net.channel.ChannelRTL import ChannelRTL
from pymtl3_net.xbar.XbarRTL import XbarRTL

from .GlobalReduceUnitRTL import GlobalReduceUnitRTL
from ..lib.util.data_struct_attr import *

class ControllerRTL(Component):

  def construct(s,
                InterCgraPktType,
                multi_cgra_rows,
                multi_cgra_columns,
                num_tiles,
                controller2addr_map,
                idTo2d_map,
                has_dma_ports = False,
                DmaDataType = mk_dma_data(),
                DmaCmdType = mk_dma_cmd(),
                has_im2col_engine = False):

    # Derives types from InterCgraPktType.
    CgraPayloadType = InterCgraPktType.get_field_type(kAttrPayload)
    DataType = CgraPayloadType.get_field_type(kAttrData)
    DataPayloadType = DataType.get_field_type(kAttrPayload)
    DataAddrType = CgraPayloadType.get_field_type(kAttrDataAddr)
    
    # Derives CgraIdType from grid dimensions.
    CgraIdType = mk_cgra_id_type(multi_cgra_columns, multi_cgra_rows)
    
    # Reconstructs IntraCgraPktType.
    IntraCgraPktType = mk_intra_cgra_pkt(multi_cgra_columns,
                                         multi_cgra_rows,
                                         num_tiles,
                                         CgraPayloadType)
    
    assert(multi_cgra_columns >= multi_cgra_rows)

    # Used for calculating the x/y position.
    XType = mk_bits(max(clog2(multi_cgra_columns), 1))
    YType = mk_bits(max(clog2(multi_cgra_rows), 1))
    TileIdType = mk_bits(clog2(num_tiles + 1))
    ControllerXbarPktType = mk_controller_noc_xbar_pkt(InterCgraPktType)
    DmaOpcodeType = DmaCmdType.get_field_type(kAttrOpcode)
    DmaDramAddrType = DmaCmdType.get_field_type(kAttrDramAddr)
    DmaSpmAddrType = DmaCmdType.get_field_type(kAttrSpmAddr)
    DmaBytesType = DmaCmdType.get_field_type(kAttrNBytes)
    DmaTagType = DmaCmdType.get_field_type(kAttrDmaTag)
    DmaSpmDataType = DmaDataType.get_field_type(kAttrSpmData)
    # Lower and higher 32 bits of the DRAM address.
    DmaDramAddrPartType = mk_bits(DmaDramAddrType.nbits // 2)
    DmaDoneType = mk_dma_done(DmaTagType.nbits)
    DmaSpmWriteReqType = mk_dma_spm_write_req(DmaSpmAddrType.nbits,
                                              DmaSpmDataType.nbits)
    DmaSpmReadReqType = mk_dma_spm_read_req(DmaSpmAddrType.nbits)
    DmaSpmReadRespType = mk_dma_spm_read_resp(DmaSpmDataType.nbits)

    if has_dma_ports:
      assert DmaSpmDataType.nbits == 32

    # Interface
    s.cgra_id = InPort(CgraIdType)

    # Request from/to other CGRA via NoC.
    s.recv_from_inter_cgra_noc = RecvIfcRTL(InterCgraPktType)
    s.send_to_inter_cgra_noc = SendIfcRTL(InterCgraPktType)

    s.recv_from_cpu_pkt = RecvIfcRTL(IntraCgraPktType)
    s.send_to_ctrl_ring_pkt = SendIfcRTL(IntraCgraPktType)

    s.recv_from_ctrl_ring_pkt = RecvIfcRTL(IntraCgraPktType)
    s.send_to_cpu_pkt = SendIfcRTL(IntraCgraPktType)

    # DMA-style bidirectional interface with an Im2col engine (or any
    # similar peripheral).
    #  - send_to_im2col_engine_pkt: launch/config packets forwarded
    #    from recv_from_cpu_pkt whose payload carries
    #    cmd == CMD_IM2COL_LAUNCH.
    #  - recv_from_im2col_pkt: preload packets that the engine emits
    #    back into the CGRA (typically CMD_STORE_REQUEST). Kept
    #    separate from recv_from_cpu_pkt so the source of a packet is
    #    obvious from the port name.
    # Both are unconditionally declared so pymtl3's static AST analysis
    # can find the fields. The has_im2col_engine flag only guards
    # whether the @update block actually drives val to a non-zero
    # value; when False the ports stay quiescent (val=0) and the
    # containing CgraRTL ties off the corresponding rdy/val internally.
    s.send_to_im2col_engine_pkt = SendIfcRTL(IntraCgraPktType)
    s.recv_from_im2col_pkt      = RecvIfcRTL(IntraCgraPktType)

    # Request from/to tiles.
    s.recv_from_tile_load_request_pkt = RecvIfcRTL(InterCgraPktType)
    s.recv_from_tile_load_response_pkt = RecvIfcRTL(InterCgraPktType)
    s.recv_from_tile_store_request_pkt = RecvIfcRTL(InterCgraPktType)

    s.send_to_sram_load_request_from_noc = SendIfcRTL(InterCgraPktType)
    s.send_to_tile_load_response = SendIfcRTL(InterCgraPktType)
    s.send_to_sram_store_request_from_noc = SendIfcRTL(InterCgraPktType)

    # Controller-owned command path from CPU packets to the DMA engine.
    # Send the decoded DMA command to the DMA engine.
    s.dma_cmd = SendIfcRTL(DmaCmdType)
    # Receive the DMA done signal from the DMA engine.
    s.dma_done = RecvIfcRTL(DmaDoneType)

    # -------------------------------------------------------
    # SPM (SRAM) access path from the DMA engine.
    # The DMA and the inter-cgra NoC (above) each have their own
    # dedicated SPM access interfaces to the data memory controller.
    # They are kept separate because the DMA can perform burst data
    # movement.
    # -------------------------------------------------------
    # Receive the request of writing into SPM from the DMA.
    s.recv_from_dma_spm_wr_req = RecvIfcRTL(DmaSpmWriteReqType)
    # Receive the request of reading from SPM from the DMA.
    s.recv_from_dma_spm_rd_req  = RecvIfcRTL(DmaSpmReadReqType)
    # Send the response of reading from SPM to the DMA.
    s.send_to_dma_spm_rd_resp   = SendIfcRTL(DmaSpmReadRespType)

    # SRAM data memory side of the SPM access path (DMA).
    # Send the request of writing into SPM to the data_mem controller.
    s.send_to_sram_store_request_from_dma   = SendIfcRTL(DmaSpmWriteReqType)
    # Send the request of reading from SPM to the data_mem controller.
    s.send_to_sram_load_request_from_dma    = SendIfcRTL(DmaSpmReadReqType)
    # Receive the response of reading from SPM from the data_mem controller.
    s.recv_from_sram_load_response = RecvIfcRTL(DmaSpmReadRespType)


    # Component
    s.recv_from_tile_load_request_pkt_queue = ChannelRTL(InterCgraPktType, latency = 1)
    s.recv_from_tile_load_response_pkt_queue = ChannelRTL(InterCgraPktType, latency = 1)
    s.recv_from_tile_store_request_pkt_queue = ChannelRTL(InterCgraPktType, latency = 1)

    s.send_to_mem_load_request_queue = ChannelRTL(InterCgraPktType, latency = 1)
    s.send_to_tile_load_response_queue = ChannelRTL(InterCgraPktType, latency = 1)
    s.send_to_mem_store_request_queue = ChannelRTL(InterCgraPktType, latency = 1)

    # Crossbar with 4 inports (load and store requests towards remote
    # memory, load response from local memory, ctrl&data packet from cpu,
    # and command signal from inter-tile, i.e., intra-cgra, ring) and 1 
    # outport (only allow one request be sent out per cycle).
    s.crossbar = XbarRTL(ControllerXbarPktType, CONTROLLER_CROSSBAR_INPORTS, 1)
    s.recv_from_cpu_pkt_queue = NormalQueueRTL(IntraCgraPktType)
    # Use ChannelRTL for the im2col preload path -- matches how tile
    # load/store request queues are wired and cleanly forwards the
    # packet cycle-by-cycle without the 2-entry buffering that
    # NormalQueueRTL uses (which was letting packets leapfrog under
    # crossbar contention).
    s.recv_from_im2col_pkt_queue = ChannelRTL(IntraCgraPktType, latency = 1)
    s.send_to_cpu_pkt_queue = NormalQueueRTL(IntraCgraPktType)

    # Global reduce unit.
    # TODO: We need multiple GlobalReduceUnitRTL to enable more than 1 reduction
    # across the fabric: https://github.com/tancheng/VectorCGRA/issues/184.
    s.global_reduce_unit = GlobalReduceUnitRTL(InterCgraPktType, num_tiles)

    # LUT for global data address mapping.
    addr_offset_nbits = 0
    s.addr2controller_lut = [Wire(CgraIdType) for _ in range(len(controller2addr_map))]
    # Assumes the address range is contiguous within one CGRA's SPMs.
    addr2controller_vector = [-1 for _ in range(len(controller2addr_map))]
    for src_cgra_id, address_range in controller2addr_map.items():
      begin_addr, end_addr = address_range[0], address_range[1]
      address_length = end_addr - begin_addr + 1
      assert (address_length & (address_length - 1)) == 0, f"{address_length} is not a power of 2."
      addr_offset_nbits = clog2(address_length)
      addr_base = begin_addr >> addr_offset_nbits
      assert addr2controller_vector[addr_base] == -1, f"address range [{begin_addr}, {end_addr}] overlaps with others."
      addr2controller_vector[addr_base] = CgraIdType(src_cgra_id)

      s.addr2controller_lut[addr_base] //= CgraIdType(src_cgra_id)

    # Constructs the idTo2d lut.
    s.idTo2d_x_lut= [Wire(XType) for _ in range(multi_cgra_columns * multi_cgra_rows)]
    s.idTo2d_y_lut= [Wire(YType) for _ in range(multi_cgra_columns * multi_cgra_rows)]
    for cgra_id in idTo2d_map:
      xy = idTo2d_map[cgra_id]
      s.idTo2d_x_lut[cgra_id] //= XType(xy[0])
      s.idTo2d_y_lut[cgra_id] //= YType(xy[1])

    s.addr_dst_id = Wire(CgraIdType)

    s.global_reduce_unit.cgra_id //= s.cgra_id

    @update
    def update_global_reduce_unit_position():
      s.global_reduce_unit.cgra_x @= s.idTo2d_x_lut[s.cgra_id]
      s.global_reduce_unit.cgra_y @= s.idTo2d_y_lut[s.cgra_id]

    s.dma_dram_addr_lo = Wire(DmaDramAddrPartType)
    s.dma_dram_addr_hi = Wire(DmaDramAddrPartType)
    s.dma_spm_addr     = Wire(DmaSpmAddrType)
    s.dma_bytes        = Wire(DmaBytesType)
    s.dma_tag          = Wire(DmaTagType)

    # Connections.
    # Requests towards others, 1 cycle delay to improve timing.
    s.recv_from_tile_load_request_pkt_queue.recv //= s.recv_from_tile_load_request_pkt
    s.recv_from_tile_load_response_pkt_queue.recv //= s.recv_from_tile_load_response_pkt
    s.recv_from_tile_store_request_pkt_queue.recv //= s.recv_from_tile_store_request_pkt

    # Requests towards local from others, 1 cycle delay to improve timing.
    s.send_to_mem_load_request_queue.send //= s.send_to_sram_load_request_from_noc
    s.send_to_tile_load_response_queue.send //= s.send_to_tile_load_response
    s.send_to_mem_store_request_queue.send //= s.send_to_sram_store_request_from_noc

    # For control signals delivery from CPU to tiles.
    s.recv_from_cpu_pkt //= s.recv_from_cpu_pkt_queue.recv
    s.send_to_cpu_pkt //= s.send_to_cpu_pkt_queue.send
    # Im2col engine's preload packets enter their own queue -- kept
    # separate from recv_from_cpu_pkt_queue so the source of every
    # queued packet is obvious. The external recv_from_im2col_pkt is
    # wired to the queue only when has_im2col_engine=True; when False,
    # the queue's recv end is tied off internally (queue.recv is a
    # sub-component port, so pymtl3 allows the enclosing controller
    # to drive it). The controller's own InPorts (recv_from_im2col_pkt.
    # val/msg and send_to_im2col_engine_pkt.rdy) still need to be tied
    # off by the ENCLOSING module (CgraRTL takes care of that).
    if has_im2col_engine:
      s.recv_from_im2col_pkt //= s.recv_from_im2col_pkt_queue.recv
    else:
      s.recv_from_im2col_pkt_queue.recv.val //= 0
      s.recv_from_im2col_pkt_queue.recv.msg //= IntraCgraPktType()

    @update_ff
    def update_dma_cmd_regs():
      if s.reset:
        s.dma_dram_addr_lo <<= DmaDramAddrPartType(0)
        s.dma_dram_addr_hi <<= DmaDramAddrPartType(0)
        s.dma_spm_addr     <<= DmaSpmAddrType(0)
        s.dma_bytes        <<= DmaBytesType(0)
        s.dma_tag          <<= DmaTagType(0)
      elif has_dma_ports:
        cpu_payload = s.recv_from_cpu_pkt_queue.send.msg.payload
        cpu_cmd = cpu_payload.cmd
        cpu_data = cpu_payload.data.payload
        if s.recv_from_cpu_pkt_queue.send.val & s.recv_from_cpu_pkt_queue.send.rdy:
          if cpu_cmd == CMD_DMA_CONFIG_DRAM_ADDR_LO:
            s.dma_dram_addr_lo <<= DmaDramAddrPartType(cpu_data)
          elif cpu_cmd == CMD_DMA_CONFIG_DRAM_ADDR_HI:
            s.dma_dram_addr_hi <<= DmaDramAddrPartType(cpu_data)
          elif cpu_cmd == CMD_DMA_CONFIG_SPM_ADDR:
            s.dma_spm_addr <<= zext(cpu_payload.data_addr, DmaSpmAddrType)
          elif cpu_cmd == CMD_DMA_CONFIG_BYTES:
            s.dma_bytes <<= DmaBytesType(cpu_data)
          elif cpu_cmd == CMD_DMA_CONFIG_TAG:
            s.dma_tag <<= trunc(cpu_data, DmaTagType)

    @update
    def update_dma_spm_forwarding():
      if has_dma_ports:
        s.send_to_sram_store_request_from_dma.val @= s.recv_from_dma_spm_wr_req.val
        s.recv_from_dma_spm_wr_req.rdy @= s.send_to_sram_store_request_from_dma.rdy
        s.send_to_sram_store_request_from_dma.msg @= s.recv_from_dma_spm_wr_req.msg

        s.send_to_sram_load_request_from_dma.val     @= s.recv_from_dma_spm_rd_req.val
        s.recv_from_dma_spm_rd_req.rdy   @= s.send_to_sram_load_request_from_dma.rdy
        s.send_to_sram_load_request_from_dma.msg     @= s.recv_from_dma_spm_rd_req.msg
        s.send_to_dma_spm_rd_resp.val @= s.recv_from_sram_load_response.val
        s.recv_from_sram_load_response.rdy   @= s.send_to_dma_spm_rd_resp.rdy
        s.send_to_dma_spm_rd_resp.msg @= s.recv_from_sram_load_response.msg
      else:
        s.send_to_sram_store_request_from_dma.val @= 0
        s.send_to_sram_store_request_from_dma.msg @= DmaSpmWriteReqType()
        s.send_to_sram_load_request_from_dma.val @= 0
        s.send_to_sram_load_request_from_dma.msg @= DmaSpmReadReqType()
        s.recv_from_sram_load_response.rdy @= 0
        s.recv_from_dma_spm_wr_req.rdy @= 0
        s.recv_from_dma_spm_rd_req.rdy @= 0
        s.send_to_dma_spm_rd_resp.val @= 0
        s.send_to_dma_spm_rd_resp.msg @= DmaSpmReadRespType()

    @update
    def update_received_msg():
      s.send_to_cpu_pkt_queue.recv.val @= 0
      s.send_to_cpu_pkt_queue.recv.msg @= IntraCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
      s.recv_from_ctrl_ring_pkt.rdy @= 0

      s.dma_cmd.val       @= 0
      s.dma_cmd.msg       @= DmaCmdType(
        DmaOpcodeType(DMA_MVIN),
        concat(s.dma_dram_addr_hi, s.dma_dram_addr_lo),
        s.dma_spm_addr,
        s.dma_bytes,
        s.dma_tag)
      s.dma_done.rdy      @= 0

      s.send_to_im2col_engine_pkt.val @= 0
      s.send_to_im2col_engine_pkt.msg @= IntraCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)

      s.recv_from_im2col_pkt_queue.send.rdy @= 0

      for i in range(CONTROLLER_CROSSBAR_INPORTS):
        s.crossbar.recv[i].val @= 0
        s.crossbar.recv[i].msg @= ControllerXbarPktType(0, 0)

      # For the command signal from inter-tile/intra-cgra control ring.
      s.crossbar.recv[kFromInterTileRingIdx].val @= s.recv_from_ctrl_ring_pkt.val
      s.recv_from_ctrl_ring_pkt.rdy @= s.crossbar.recv[kFromInterTileRingIdx].rdy
      s.crossbar.recv[kFromInterTileRingIdx].msg @= \
          ControllerXbarPktType(0, # dst (always 0 to align with the single outport of the crossbar, i.e., NoC)
                                InterCgraPktType(s.cgra_id,
                                                 s.recv_from_ctrl_ring_pkt.msg.dst_cgra_id,
                                                 s.idTo2d_x_lut[s.cgra_id], # src_x
                                                 s.idTo2d_y_lut[s.cgra_id], # src_y
                                                 s.recv_from_ctrl_ring_pkt.msg.dst_cgra_x, # dst_x
                                                 s.recv_from_ctrl_ring_pkt.msg.dst_cgra_y, # dst_y
                                                 s.recv_from_ctrl_ring_pkt.msg.src, # src_tile_id
                                                 s.recv_from_ctrl_ring_pkt.msg.dst, # dst_tile_id
                                                 0, # remote_src_port, only used for inter-cgra remote load request/response.
                                                 0, # opaque
                                                 0, # vc_id. No need to specify vc_id for self produce-consume pkt thanks to the additional VC buffer.
                                                 s.recv_from_ctrl_ring_pkt.msg.payload))

      # For the load request from local tiles.
      s.crossbar.recv[kLoadRequestInportIdx].val @= s.recv_from_tile_load_request_pkt_queue.send.val
      s.recv_from_tile_load_request_pkt_queue.send.rdy @= s.crossbar.recv[kLoadRequestInportIdx].rdy
      s.crossbar.recv[kLoadRequestInportIdx].msg @= \
          ControllerXbarPktType(0, # dst (always 0 to align with the single outport of the crossbar, i.e., NoC)
                                s.recv_from_tile_load_request_pkt_queue.send.msg)

      # For the store request from local tiles.
      s.crossbar.recv[kStoreRequestInportIdx].val @= s.recv_from_tile_store_request_pkt_queue.send.val
      s.recv_from_tile_store_request_pkt_queue.send.rdy @= s.crossbar.recv[kStoreRequestInportIdx].rdy
      s.crossbar.recv[kStoreRequestInportIdx].msg @= \
          ControllerXbarPktType(0, # dst (always 0 to align with the single outport of the crossbar, i.e., NoC)
                                s.recv_from_tile_store_request_pkt_queue.send.msg)

      # For the load response (i.e., the data towards other) from local memory.
      s.crossbar.recv[kLoadResponseInportIdx].val @= \
          s.recv_from_tile_load_response_pkt_queue.send.val
      s.recv_from_tile_load_response_pkt_queue.send.rdy @= s.crossbar.recv[kLoadResponseInportIdx].rdy
      s.crossbar.recv[kLoadResponseInportIdx].msg @= \
          ControllerXbarPktType(0, # dst (always 0 to align with the single outport of the crossbar, i.e., NoC)
                                s.recv_from_tile_load_response_pkt_queue.send.msg)

      # For the load response (i.e., the data towards other) from local memory.
      s.crossbar.recv[kFromReduceUnitIdx].val @= \
          s.global_reduce_unit.send.val
      s.global_reduce_unit.send.rdy @= s.crossbar.recv[kFromReduceUnitIdx].rdy
      s.crossbar.recv[kFromReduceUnitIdx].msg @= s.global_reduce_unit.send.msg

      # For the preload packets from the Im2col engine. The engine
      # produces CMD_STORE_REQUEST packets that carry the lowered
      # activation values; they enter the crossbar the same way a
      # tile-store or CPU-store request would.
      s.crossbar.recv[kFromIm2colIdx].val @= \
          s.recv_from_im2col_pkt_queue.send.val
      s.recv_from_im2col_pkt_queue.send.rdy @= s.crossbar.recv[kFromIm2colIdx].rdy
      s.crossbar.recv[kFromIm2colIdx].msg @= \
          ControllerXbarPktType(0, # dst (always 0 to align with the single outport of the crossbar, i.e., NoC)
                                InterCgraPktType(s.cgra_id, # src
                                                 s.recv_from_im2col_pkt_queue.send.msg.dst_cgra_id, # dst
                                                 0, 0,
                                                 s.idTo2d_x_lut[s.recv_from_im2col_pkt_queue.send.msg.dst_cgra_id],
                                                 s.idTo2d_y_lut[s.recv_from_im2col_pkt_queue.send.msg.dst_cgra_id],
                                                 num_tiles,
                                                 s.recv_from_im2col_pkt_queue.send.msg.dst,
                                                 0, 0, 0,
                                                 s.recv_from_im2col_pkt_queue.send.msg.payload))

      cpu_payload = s.recv_from_cpu_pkt_queue.send.msg.payload
      cpu_cmd = cpu_payload.cmd

      if has_dma_ports & (
          (cpu_cmd == CMD_DMA_CONFIG_DRAM_ADDR_LO) |
          (cpu_cmd == CMD_DMA_CONFIG_DRAM_ADDR_HI) |
          (cpu_cmd == CMD_DMA_CONFIG_SPM_ADDR) |
          (cpu_cmd == CMD_DMA_CONFIG_BYTES) |
          (cpu_cmd == CMD_DMA_CONFIG_TAG)):
        s.recv_from_cpu_pkt_queue.send.rdy @= 1

      elif has_dma_ports & (
          (cpu_cmd == CMD_DMA_MVIN) |
          (cpu_cmd == CMD_DMA_MVOUT)):
        s.dma_cmd.val @= s.recv_from_cpu_pkt_queue.send.val
        if cpu_cmd == CMD_DMA_MVIN:
          s.dma_cmd.msg @= DmaCmdType(
            DmaOpcodeType(DMA_MVIN),
            concat(s.dma_dram_addr_hi, s.dma_dram_addr_lo),
            s.dma_spm_addr,
            s.dma_bytes,
            s.dma_tag)
        else:
          s.dma_cmd.msg @= DmaCmdType(
            DmaOpcodeType(DMA_MVOUT),
            concat(s.dma_dram_addr_hi, s.dma_dram_addr_lo),
            s.dma_spm_addr,
            s.dma_bytes,
            s.dma_tag)
        s.recv_from_cpu_pkt_queue.send.rdy @= s.dma_cmd.rdy

      elif has_im2col_engine & (
          (cpu_cmd == CMD_IM2COL_LAUNCH) |
          (cpu_cmd == CMD_IM2COL_H) |
          (cpu_cmd == CMD_IM2COL_W) |
          (cpu_cmd == CMD_IM2COL_KH) |
          (cpu_cmd == CMD_IM2COL_KW) |
          (cpu_cmd == CMD_IM2COL_LOG2_STRIDE) |
          (cpu_cmd == CMD_IM2COL_DST_SRAM_BASE)):
        # Fork any im2col config/launch packet to the engine outport
        # (DMA-style) instead of feeding it into the crossbar.
        s.send_to_im2col_engine_pkt.val @= s.recv_from_cpu_pkt_queue.send.val
        s.send_to_im2col_engine_pkt.msg @= s.recv_from_cpu_pkt_queue.send.msg
        s.recv_from_cpu_pkt_queue.send.rdy @= s.send_to_im2col_engine_pkt.rdy

      else:
        # For the ctrl and data preloading.
        s.crossbar.recv[kFromCpuCtrlAndDataIdx].val @= \
            s.recv_from_cpu_pkt_queue.send.val
        s.recv_from_cpu_pkt_queue.send.rdy @= s.crossbar.recv[kFromCpuCtrlAndDataIdx].rdy
        s.crossbar.recv[kFromCpuCtrlAndDataIdx].msg @= \
            ControllerXbarPktType(0, # dst (always 0 to align with the single outport of the crossbar, i.e., NoC)
                                  InterCgraPktType(s.cgra_id, # src
                                                   s.recv_from_cpu_pkt_queue.send.msg.dst_cgra_id, # dst
                                                   0, # src_x
                                                   0, # src_y
                                                   s.idTo2d_x_lut[s.recv_from_cpu_pkt_queue.send.msg.dst_cgra_id], # dst_x
                                                   s.idTo2d_y_lut[s.recv_from_cpu_pkt_queue.send.msg.dst_cgra_id], # dst_y
                                                   num_tiles, # src_tile_id, num_tiles is used to indicate the request is from CPU, so the LOAD response can come back.
                                                   s.recv_from_cpu_pkt_queue.send.msg.dst, # dst_tile_id
                                                   0, # remote_src_port, only used for inter-cgra remote load request/response.
                                                   0, # opaque
                                                   0, # vc_id
                                                   s.recv_from_cpu_pkt_queue.send.msg.payload))

      # TODO: For the other cmd types.


    # @update
    # def update_received_msg_from_noc():

      # Initiates the signals.
      s.send_to_mem_load_request_queue.recv.val @= 0
      s.send_to_mem_store_request_queue.recv.val @= 0
      s.send_to_tile_load_response_queue.recv.val @= 0

      s.send_to_mem_load_request_queue.recv.msg @= InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
      s.send_to_mem_store_request_queue.recv.msg @= InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
      s.send_to_tile_load_response_queue.recv.msg @= InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)

      s.recv_from_inter_cgra_noc.rdy @= 0
      s.send_to_ctrl_ring_pkt.val @= 0
      s.send_to_ctrl_ring_pkt.msg @= IntraCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
      s.global_reduce_unit.recv_count.val @= 0
      s.global_reduce_unit.recv_count.msg @= InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
      s.global_reduce_unit.recv_data.val @= 0
      s.global_reduce_unit.recv_data.msg @= InterCgraPktType(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)

      # For the load request from NoC.
      received_pkt = s.recv_from_inter_cgra_noc.msg
      if s.recv_from_inter_cgra_noc.val:
        if s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_LOAD_REQUEST:
          s.send_to_mem_load_request_queue.recv.val @= 1

          if s.send_to_mem_load_request_queue.recv.rdy:
            s.recv_from_inter_cgra_noc.rdy @= 1
            s.send_to_mem_load_request_queue.recv.msg @= received_pkt

        elif s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_STORE_REQUEST:
          s.send_to_mem_store_request_queue.recv.msg @= received_pkt
          s.send_to_mem_store_request_queue.recv.val @= 1

          if s.send_to_mem_store_request_queue.recv.rdy:
            s.recv_from_inter_cgra_noc.rdy @= 1

        elif s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_LOAD_RESPONSE:
          # FIXME: This condition needs to check whether this controller is the
          # one connecting to CPU, and with the help from additional field indicating
          # whether the packet is originally from CPU.
          # https://github.com/tancheng/VectorCGRA/issues/116.
          if s.recv_from_inter_cgra_noc.msg.dst_tile_id == num_tiles:
            s.recv_from_inter_cgra_noc.rdy @= s.send_to_cpu_pkt_queue.recv.rdy
            s.send_to_cpu_pkt_queue.recv.val @= 1
            s.send_to_cpu_pkt_queue.recv.msg @= \
                IntraCgraPktType(s.recv_from_inter_cgra_noc.msg.src_tile_id, # src
                                 s.recv_from_inter_cgra_noc.msg.dst_tile_id, # dst
                                 s.recv_from_inter_cgra_noc.msg.src, # src_cgra_id
                                 s.recv_from_inter_cgra_noc.msg.dst, # src_cgra_id
                                 s.recv_from_inter_cgra_noc.msg.src_x, # src_cgra_x
                                 s.recv_from_inter_cgra_noc.msg.src_y, # src_cgra_y
                                 s.recv_from_inter_cgra_noc.msg.dst_x, # dst_cgra_x
                                 s.recv_from_inter_cgra_noc.msg.dst_y, # dst_cgra_y
                                 0, # opaque
                                 0, # vc_id
                                 s.recv_from_inter_cgra_noc.msg.payload)

          else:
            s.recv_from_inter_cgra_noc.rdy @= s.send_to_tile_load_response_queue.recv.rdy
            s.send_to_tile_load_response_queue.recv.msg @= received_pkt
            s.send_to_tile_load_response_queue.recv.val @= 1

        # CMD_COMPLETE, and the total of a reduction whose partials were sent
        # to the CPU.
        elif (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_COMPLETE) | \
             (((s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_ADD_RESPONSE) | \
               (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_MUL_RESPONSE)) & \
              (s.recv_from_inter_cgra_noc.msg.dst_tile_id == num_tiles)):
          s.recv_from_inter_cgra_noc.rdy @= s.send_to_cpu_pkt_queue.recv.rdy
          s.send_to_cpu_pkt_queue.recv.val @= 1
          s.send_to_cpu_pkt_queue.recv.msg @= \
              IntraCgraPktType(s.recv_from_inter_cgra_noc.msg.src_tile_id, # src
                               s.recv_from_inter_cgra_noc.msg.dst_tile_id, # dst
                               s.recv_from_inter_cgra_noc.msg.src, # src_cgra_id
                               s.recv_from_inter_cgra_noc.msg.dst, # src_cgra_id
                               s.recv_from_inter_cgra_noc.msg.src_x, # src_cgra_x
                               s.recv_from_inter_cgra_noc.msg.src_y, # src_cgra_y
                               s.recv_from_inter_cgra_noc.msg.dst_x, # dst_cgra_x
                               s.recv_from_inter_cgra_noc.msg.dst_y, # dst_cgra_y
                               0, # opaque
                               0, # vc_id
                               s.recv_from_inter_cgra_noc.msg.payload)

        # Consume and discard the leaf counter complete signal (loop termination
        # notification from LoopCounter FU) to avoid blocking the NoC.
        elif s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_LEAF_COUNTER_COMPLETE:
          s.recv_from_inter_cgra_noc.rdy @= 1

        elif (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_ADD) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_MUL) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_ADD_TO_CPU) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_MUL_TO_CPU):
          s.recv_from_inter_cgra_noc.rdy @= s.global_reduce_unit.recv_data.rdy
          s.global_reduce_unit.recv_data.val @= 1
          s.global_reduce_unit.recv_data.msg @= s.recv_from_inter_cgra_noc.msg

        elif s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_COUNT:
          s.recv_from_inter_cgra_noc.rdy @= s.global_reduce_unit.recv_count.rdy
          s.global_reduce_unit.recv_count.val @= 1
          s.global_reduce_unit.recv_count.msg @= s.recv_from_inter_cgra_noc.msg

        elif (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_PROLOGUE_FU) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_PROLOGUE_FU_CROSSBAR) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_TOTAL_CTRL_COUNT) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_COUNT_PER_ITER) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_CTRL_LOWER_BOUND) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONST) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_ADD_RESPONSE) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_GLOBAL_REDUCE_MUL_RESPONSE) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_STREAMING_LD_START_ADDR) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_STREAMING_LD_STRIDE) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_STREAMING_LD_END_ADDR) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_PAUSE) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_PRESERVE) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_RESUME) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_RECORD_PHI_ADDR) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_TERMINATE) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_LAUNCH) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_LOOP_LOWER) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_LOOP_UPPER) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_LOOP_STEP) | \
             (s.recv_from_inter_cgra_noc.msg.payload.cmd == CMD_CONFIG_GEP_STRIDE) :
          s.recv_from_inter_cgra_noc.rdy @= s.send_to_ctrl_ring_pkt.rdy
          s.send_to_ctrl_ring_pkt.val @= s.recv_from_inter_cgra_noc.val
          s.send_to_ctrl_ring_pkt.msg @= \
              IntraCgraPktType(s.recv_from_inter_cgra_noc.msg.src_tile_id, # src
                               s.recv_from_inter_cgra_noc.msg.dst_tile_id, # dst
                               s.recv_from_inter_cgra_noc.msg.src, # src_cgra_id
                               s.recv_from_inter_cgra_noc.msg.dst, # src_cgra_id
                               s.recv_from_inter_cgra_noc.msg.src_x, # src_cgra_x
                               s.recv_from_inter_cgra_noc.msg.src_y, # src_cgra_y
                               s.recv_from_inter_cgra_noc.msg.dst_x, # dst_cgra_x
                               s.recv_from_inter_cgra_noc.msg.dst_y, # dst_cgra_y
                               0, # opaque
                               0, # vc_id
                               s.recv_from_inter_cgra_noc.msg.payload)

        # else:
        #   # TODO: Handle other cmd types.
        #   assert(False)

      # WARNING
      # A possible conflict occurs when dma_done.valis True and the received message is CMD_COMPLETEat the same time,
      # that is, when a DMA command and CMD_COMPLETE appear in the same clock cycle.
      # In this case, both require the CGRA to send a return signal to the CPU, which may causes a conflict.
      # Related discussion: https://github.com/tancheng/VectorCGRA/pull/293#discussion_r3418482217
      if has_dma_ports & s.dma_done.val:
        s.dma_done.rdy @= s.send_to_cpu_pkt_queue.recv.rdy
        s.send_to_cpu_pkt_queue.recv.val @= 1
        s.send_to_cpu_pkt_queue.recv.msg @= \
            IntraCgraPktType(num_tiles, # src_tile_id: controller/DMA sideband source
                             num_tiles, # dst_tile_id: CPU-facing controller endpoint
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
                              DataType(zext(s.dma_done.msg.dma_tag, DataPayloadType), 1, 0, 0),
                               0, 0, 0, 0))

    @update
    def update_sending_to_noc_msg():
      s.send_to_inter_cgra_noc.val @= s.crossbar.send[0].val
      s.crossbar.send[0].rdy @= s.send_to_inter_cgra_noc.rdy
      s.send_to_inter_cgra_noc.msg @= s.crossbar.send[0].msg.inter_cgra_pkt
      # addr_dst_id = 0
      if (s.crossbar.send[0].msg.inter_cgra_pkt.payload.cmd == CMD_LOAD_REQUEST) | \
         (s.crossbar.send[0].msg.inter_cgra_pkt.payload.cmd == CMD_STORE_REQUEST):
        s.send_to_inter_cgra_noc.msg.dst @= s.addr_dst_id
        s.send_to_inter_cgra_noc.msg.dst_x @= s.idTo2d_x_lut[s.addr_dst_id]
        s.send_to_inter_cgra_noc.msg.dst_y @= s.idTo2d_y_lut[s.addr_dst_id]

    @update
    def capture_addr_dst_id():
      s.addr_dst_id @= s.addr2controller_lut[trunc(s.crossbar.send[0].msg.inter_cgra_pkt.payload.data_addr >> addr_offset_nbits, CgraIdType)]

  def line_trace(s):
    recv_from_cpu_pkt_str = "recv_from_cpu_pkt: " + str(s.recv_from_cpu_pkt.msg)
    recv_from_cpu_pkt_queue_str = "recv_from_cpu_pkt_queue.send: " + str(s.recv_from_cpu_pkt_queue.send.msg)
    crossbar_recv_str = "crossbar_recv.val:" + str(s.crossbar.recv[3].val) + " crossbar_recv.rdy:" + str(s.crossbar.recv[3].rdy) + " crossbar_recv.msg: " + str(s.crossbar.recv[3].msg)
    send_to_ctrl_ring_pkt_str = "send_to_ctrl_ring_pkt.val:" + str(s.send_to_ctrl_ring_pkt.val) + " send_to_ctrl_ring_pkt: " + str(s.send_to_ctrl_ring_pkt.msg) + " send_to_ctrl_ring_pkt.rdy:" + str(s.send_to_ctrl_ring_pkt.rdy)
    recv_from_tile_load_request_pkt_str = "recv_from_tile_load_request_pkt: " + str(s.recv_from_tile_load_request_pkt.msg)
    recv_from_tile_load_response_pkt_str = "recv_from_tile_load_response_pkt: " + str(s.recv_from_tile_load_response_pkt.msg)
    recv_from_tile_store_request_pkt_str = "recv_from_tile_store_request_pkt: " + str(s.recv_from_tile_store_request_pkt.msg)
    crossbar_str = "crossbar: {" + s.crossbar.line_trace() + "}"
    send_to_mem_load_request_str = "send_to_sram_load_request_from_noc: " + str(s.send_to_sram_load_request_from_noc.msg)
    send_to_mem_store_request_str = "send_to_sram_store_request_from_noc: " + str(s.send_to_sram_store_request_from_noc.msg)
    recv_from_noc_str ="recv_from_noc_pkt.val: " + str(s.recv_from_inter_cgra_noc.val) + " recv_from_noc_pkt.msg: " + str(s.recv_from_inter_cgra_noc.msg) + " recv_from_noc_pkt.rdy: " + str(s.recv_from_inter_cgra_noc.rdy)
    send_to_noc_str = "send_to_noc_pkt: " + str(s.send_to_inter_cgra_noc.msg) + "; rdy: " + str(s.send_to_inter_cgra_noc.rdy) + "; val: " + str(s.send_to_inter_cgra_noc.val)
    return f'{recv_from_cpu_pkt_str} || {recv_from_cpu_pkt_queue_str} || {crossbar_recv_str} ||  {send_to_ctrl_ring_pkt_str} || {recv_from_tile_load_request_pkt_str} || {recv_from_tile_load_response_pkt_str} || {recv_from_tile_store_request_pkt_str} || {crossbar_str} || {send_to_mem_load_request_str} || {send_to_mem_store_request_str} || {recv_from_noc_str} || {send_to_noc_str}\n'

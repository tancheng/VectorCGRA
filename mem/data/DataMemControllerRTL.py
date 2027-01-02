"""
==========================================================================
DataMemControllerRTL.py
==========================================================================
Multi-banked data SPM controller for single- and multi-CGRA fabrics.

Arbitrates local tile, inter-CGRA NoC, and optional controller-forwarded
DMA memory accesses across local memory banks (`DataMemWrapperRTL`) and
remote NoC ports using three bypass-queued `XbarRTL` crossbars
(`read_crossbar`, `write_crossbar`, and `response_crossbar`).

All address-to-bank range decoding is factored into reusable
`AddrBankDecoderRTL` instances, all `val`/`rdy` handshakes are connected
structurally via `//=`, and message-field packing is isolated per
endpoint so request ingress, bank/NoC egress, and response egress never
share a monolithic `@update` block.

Author : Cheng Tan, Yanghui Ou
  Date : Aug 28, 2025; Dec 17, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.queues import BypassQueueRTL
from pymtl3_net.router.InputUnitRTL import InputUnitRTL
from pymtl3_net.xbar.XbarRTL import XbarRTL

from .AddrBankDecoderRTL import AddrBankDecoderRTL
from .DataMemWrapperRTL import DataMemWrapperRTL
from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ...lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ...lib.cmd_type import (
  CMD_LOAD_REQUEST,
  CMD_LOAD_RESPONSE,
  CMD_STORE_ACK,
  CMD_STORE_REQUEST,
  STORE_ACK_OPAQUE_BIT,
)
from ...lib.messages import (
  mk_dma_cmd,
  mk_dma_data,
  mk_dma_spm_read_req,
  mk_dma_spm_read_resp,
  mk_dma_spm_write_req,
  mk_mem_access_pkt,
)
from ...lib.util.data_struct_attr import (
  kAttrData,
  kAttrOpaque,
  kAttrPayload,
  kAttrRemoteSrcPort,
  kAttrSpmAddr,
  kAttrSpmData,
)


#-------------------------------------------------------------------------
# BypassInputUnitRTL
#-------------------------------------------------------------------------

class BypassInputUnitRTL( InputUnitRTL ):

  def construct( s, PacketType ):
    super().construct( PacketType, BypassQueueRTL )


#-------------------------------------------------------------------------
# DataMemControllerRTL
#-------------------------------------------------------------------------

class DataMemControllerRTL( Component ):

  def construct( s,
                 NocPktType,
                 data_mem_size_global,
                 data_mem_size_per_bank,
                 num_banks_per_cgra          = 4,
                 num_rd_tiles                = 4,
                 num_wr_tiles                = 4,
                 multi_cgra_rows             = 2,
                 multi_cgra_columns          = 2,
                 num_tiles                   = 16,
                 mem_access_is_combinational = True,
                 idTo2d_map                  = {0: [0, 0]},
                 has_dma_ports               = False,
                 DmaCmdType                  = mk_dma_cmd(),
                 DmaDataType                 = mk_dma_data() ):

    # Local types and parameters

    CgraPayloadType = NocPktType.get_field_type( kAttrPayload )
    DataType        = CgraPayloadType.get_field_type( kAttrData )
    PayloadType     = DataType.get_field_type( kAttrPayload )

    global_addr_nbits   = clog2( data_mem_size_global )
    per_bank_addr_nbits = clog2( data_mem_size_per_bank )
    assert ( 1 << global_addr_nbits ) == data_mem_size_global
    assert ( 1 << per_bank_addr_nbits ) == data_mem_size_per_bank

    num_cgras  = multi_cgra_rows * multi_cgra_columns
    CgraIdType = mk_bits( max( 1, clog2( num_cgras ) ) )
    XType      = mk_bits( max( 1, clog2( multi_cgra_columns ) ) )
    YType      = mk_bits( max( 1, clog2( multi_cgra_rows ) ) )
    AddrType   = mk_bits( global_addr_nbits )

    DmaSpmAddrType     = DmaCmdType.get_field_type( kAttrSpmAddr )
    DmaSpmDataType     = DmaDataType.get_field_type( kAttrSpmData )
    DmaSpmWriteReqType = mk_dma_spm_write_req(
      DmaSpmAddrType.nbits, DmaSpmDataType.nbits
    )
    DmaSpmReadReqType  = mk_dma_spm_read_req( DmaSpmAddrType.nbits )
    DmaSpmReadRespType = mk_dma_spm_read_resp( DmaSpmDataType.nbits )

    NocRemoteSrcPortType = NocPktType.get_field_type( kAttrRemoteSrcPort )
    OpqType              = NocPktType.get_field_type( kAttrOpaque )
    kStoreAckOpaque      = OpqType( 1 << STORE_ACK_OPAQUE_BIT )

    s.num_banks_per_cgra = num_banks_per_cgra
    s.has_dma_ports      = has_dma_ports
    s.num_rd_tiles       = num_rd_tiles
    s.num_wr_tiles       = num_wr_tiles

    # Crossbar port layout:
    # - Inputs  : [0..num_*_tiles-1] local tiles,
    #             [num_*_tiles]      inter-CGRA NoC request,
    #             [num_*_tiles + 1]  optional DMA request.
    # - Outputs : [0..num_banks_per_cgra-1] local SRAM banks,
    #             [num_banks_per_cgra]      remote NoC port.

    dma_port_offset       = 1 if has_dma_ports else 0
    num_xbar_in_rd_ports  = num_rd_tiles + 1 + dma_port_offset
    num_xbar_in_wr_ports  = num_wr_tiles + 1 + dma_port_offset
    num_xbar_out_rd_ports = num_banks_per_cgra + 1
    num_xbar_out_wr_ports = num_banks_per_cgra + 1

    XbarOutRdType = mk_bits( clog2( num_xbar_out_rd_ports ) )
    XbarOutWrType = mk_bits( clog2( num_xbar_out_wr_ports ) )
    XbarInRdType  = mk_bits( clog2( num_xbar_in_rd_ports ) )
    XbarInWrType  = mk_bits( clog2( num_xbar_in_wr_ports ) )

    MemReadPktType = mk_mem_access_pkt(
      DataType,
      num_xbar_in_rd_ports,
      num_xbar_out_rd_ports,
      data_mem_size_global,
      num_cgras,
      num_tiles,
      num_rd_tiles,
    )
    MemWritePktType = mk_mem_access_pkt(
      DataType,
      num_xbar_in_wr_ports,
      num_xbar_out_wr_ports,
      data_mem_size_global,
      num_cgras,
      num_tiles,
      num_rd_tiles,
    )

    # Reverses source and destination widths for response packets.

    MemResponsePktType = mk_mem_access_pkt(
      DataType,
      num_xbar_out_rd_ports,
      num_xbar_in_rd_ports,
      data_mem_size_global,
      num_cgras,
      num_tiles,
      num_rd_tiles,
    )

    # Interface

    s.recv_from_noc_load_request      = RecvIfcRTL( NocPktType )
    s.recv_from_noc_store_request     = RecvIfcRTL( NocPktType )

    s.recv_raddr = [
      RecvIfcRTL( AddrType ) for _ in range( num_rd_tiles )
    ]
    s.recv_waddr = [
      RecvIfcRTL( AddrType ) for _ in range( num_wr_tiles )
    ]
    s.recv_wdata = [
      RecvIfcRTL( DataType ) for _ in range( num_wr_tiles )
    ]
    s.send_rdata = [
      SendIfcRTL( DataType ) for _ in range( num_rd_tiles )
    ]

    s.send_to_noc_load_response_pkt   = SendIfcRTL( NocPktType )
    s.recv_from_noc_load_response_pkt = RecvIfcRTL( NocPktType )
    s.send_to_noc_load_request_pkt    = SendIfcRTL( NocPktType )
    s.send_to_noc_store_pkt           = SendIfcRTL( NocPktType )

    s.recv_from_controller_spm_wr_req = RecvIfcRTL( DmaSpmWriteReqType )
    s.recv_from_controller_spm_rd_req = RecvIfcRTL( DmaSpmReadReqType  )
    s.send_to_controller_spm_rd_resp  = SendIfcRTL( DmaSpmReadRespType )

    s.cgra_id       = InPort( CgraIdType )
    s.address_lower = InPort( AddrType   )
    s.address_upper = InPort( AddrType   )

    # High while any accepted (or offered) write has not reached a bank or
    # left towards the NoC yet. The controller holds CMD_COMPLETE on it, so
    # the CPU never reads the SPM before the kernel's last stores land.
    s.write_pending = OutPort( 1 )

    # CGRA ID -> 2D coordinate lookup table (default 0 for unmapped IDs)

    s.idTo2d_x_lut = [ Wire( XType ) for _ in range( num_cgras ) ]
    s.idTo2d_y_lut = [ Wire( YType ) for _ in range( num_cgras ) ]
    for cid in range( num_cgras ):
      if cid in idTo2d_map:
        s.idTo2d_x_lut[cid] //= XType( idTo2d_map[cid][0] )
        s.idTo2d_y_lut[cid] //= YType( idTo2d_map[cid][1] )
      else:
        s.idTo2d_x_lut[cid] //= XType(0)
        s.idTo2d_y_lut[cid] //= YType(0)

    # Subcomponents: bank wrappers and crossbars

    s.memory_wrapper = [
      DataMemWrapperRTL(
        DataType,
        MemReadPktType,
        MemWritePktType,
        MemResponsePktType,
        data_mem_size_global,
        data_mem_size_per_bank,
        mem_access_is_combinational,
        noc_resp_dst = num_rd_tiles,
      )
      for _ in range( num_banks_per_cgra )
    ]

    s.read_crossbar = XbarRTL(
      MemReadPktType,
      num_xbar_in_rd_ports,
      num_xbar_out_rd_ports,
      InputUnitType = BypassInputUnitRTL,
    )

    s.write_crossbar = XbarRTL(
      MemWritePktType,
      num_xbar_in_wr_ports,
      num_xbar_out_wr_ports,
      InputUnitType = BypassInputUnitRTL,
    )

    s.response_crossbar = XbarRTL(
      MemResponsePktType,
      num_xbar_out_rd_ports,
      num_xbar_in_rd_ports,
      InputUnitType = BypassInputUnitRTL,
    )

    # Local bank structural connections

    for i in range( num_banks_per_cgra ):
      s.read_crossbar.send[i]  //= s.memory_wrapper[i].recv_rd
      s.write_crossbar.send[i] //= s.memory_wrapper[i].recv_wr
      s.memory_wrapper[i].send //= s.response_crossbar.recv[i]

    # Every packet waiting in a write-crossbar input unit requests one of
    # the outputs, so the outputs' val covers all queued writes.
    @update
    def up_write_pending():
      s.write_pending @= 0
      for i in range( num_xbar_out_wr_ports ):
        s.write_pending @= s.write_pending | s.write_crossbar.send[i].val
      for i in range( num_banks_per_cgra ):
        s.write_pending @= s.write_pending | s.memory_wrapper[i].write_pending

    #---------------------------------------------------------------------
    # 1. Read request ingress (* -> read_crossbar.recv)
    #---------------------------------------------------------------------

    s.rd_tile_dec = [
      AddrBankDecoderRTL(
        AddrType, XbarOutRdType, per_bank_addr_nbits, num_banks_per_cgra
      )
      for _ in range( num_rd_tiles )
    ]
    s.rd_tile_msg = [ Wire( MemReadPktType ) for _ in range( num_rd_tiles ) ]
    for i in range( num_rd_tiles ):
      s.rd_tile_dec[i].addr          //= s.recv_raddr[i].msg
      s.rd_tile_dec[i].address_lower //= s.address_lower
      s.rd_tile_dec[i].address_upper //= s.address_upper
      s.read_crossbar.recv[i].val    //= s.recv_raddr[i].val
      s.read_crossbar.recv[i].msg    //= s.rd_tile_msg[i]
      s.recv_raddr[i].rdy            //= s.read_crossbar.recv[i].rdy

    @update
    def up_rd_tile_pkt():
      for i in range( num_rd_tiles ):
        s.rd_tile_msg[i]                 @= MemReadPktType()
        s.rd_tile_msg[i].src             @= XbarInRdType(i)
        s.rd_tile_msg[i].dst             @= s.rd_tile_dec[i].out_port
        s.rd_tile_msg[i].addr            @= s.recv_raddr[i].msg
        s.rd_tile_msg[i].src_cgra        @= s.cgra_id
        s.rd_tile_msg[i].remote_src_port @= i

    s.rd_noc_dec = AddrBankDecoderRTL(
      AddrType, XbarOutRdType, per_bank_addr_nbits, num_banks_per_cgra
    )
    s.rd_noc_msg = Wire( MemReadPktType )
    s.rd_noc_dec.addr          //= \
      s.recv_from_noc_load_request.msg.payload.data_addr
    s.rd_noc_dec.address_lower //= s.address_lower
    s.rd_noc_dec.address_upper //= s.address_upper

    s.read_crossbar.recv[num_rd_tiles].val //= s.recv_from_noc_load_request.val
    s.read_crossbar.recv[num_rd_tiles].msg //= s.rd_noc_msg
    s.recv_from_noc_load_request.rdy       //= \
      s.read_crossbar.recv[num_rd_tiles].rdy

    @update
    def up_rd_noc_pkt():
      s.rd_noc_msg                 @= MemReadPktType()
      s.rd_noc_msg.src             @= XbarInRdType( num_rd_tiles )
      s.rd_noc_msg.dst             @= s.rd_noc_dec.out_port
      s.rd_noc_msg.addr            @= \
        s.recv_from_noc_load_request.msg.payload.data_addr
      s.rd_noc_msg.src_cgra        @= s.recv_from_noc_load_request.msg.src
      s.rd_noc_msg.src_tile        @= \
        s.recv_from_noc_load_request.msg.src_tile_id
      s.rd_noc_msg.remote_src_port @= \
        s.recv_from_noc_load_request.msg.remote_src_port
      s.rd_noc_msg.opaque          @= s.recv_from_noc_load_request.msg.opaque

    if has_dma_ports:
      dma_rd_idx = num_xbar_in_rd_ports - 1

      s.rd_dma_dec  = AddrBankDecoderRTL(
        AddrType, XbarOutRdType, per_bank_addr_nbits, num_banks_per_cgra
      )
      s.rd_dma_addr = Wire( AddrType )
      s.rd_dma_msg  = Wire( MemReadPktType )
      if DmaSpmAddrType.nbits == global_addr_nbits:
        s.rd_dma_addr //= s.recv_from_controller_spm_rd_req.msg.addr
      elif DmaSpmAddrType.nbits > global_addr_nbits:
        s.rd_dma_addr //= \
          s.recv_from_controller_spm_rd_req.msg.addr[0:global_addr_nbits]
      else:
        pad_nbits = global_addr_nbits - DmaSpmAddrType.nbits
        s.rd_dma_addr[0:DmaSpmAddrType.nbits] //= \
          s.recv_from_controller_spm_rd_req.msg.addr
        s.rd_dma_addr[DmaSpmAddrType.nbits:global_addr_nbits] //= \
          mk_bits( pad_nbits )(0)

      s.rd_dma_dec.addr          //= s.rd_dma_addr
      s.rd_dma_dec.address_lower //= s.address_lower
      s.rd_dma_dec.address_upper //= s.address_upper

      s.read_crossbar.recv[dma_rd_idx].val  //= \
        s.recv_from_controller_spm_rd_req.val
      s.read_crossbar.recv[dma_rd_idx].msg  //= s.rd_dma_msg
      s.recv_from_controller_spm_rd_req.rdy //= \
        s.read_crossbar.recv[dma_rd_idx].rdy

      @update
      def up_rd_dma_pkt():
        s.rd_dma_msg          @= MemReadPktType()
        s.rd_dma_msg.src      @= XbarInRdType( dma_rd_idx )
        s.rd_dma_msg.dst      @= s.rd_dma_dec.out_port
        s.rd_dma_msg.addr     @= s.rd_dma_addr
        s.rd_dma_msg.src_cgra @= s.cgra_id
    else:
      s.recv_from_controller_spm_rd_req.rdy //= b1(0)

    #---------------------------------------------------------------------
    # 2. Write request ingress (* -> write_crossbar.recv)
    #---------------------------------------------------------------------

    s.wr_tile_dec = [
      AddrBankDecoderRTL(
        AddrType, XbarOutWrType, per_bank_addr_nbits, num_banks_per_cgra
      )
      for _ in range( num_wr_tiles )
    ]
    s.wr_tile_msg = [ Wire( MemWritePktType ) for _ in range( num_wr_tiles ) ]
    for i in range( num_wr_tiles ):
      s.wr_tile_dec[i].addr          //= s.recv_waddr[i].msg
      s.wr_tile_dec[i].address_lower //= s.address_lower
      s.wr_tile_dec[i].address_upper //= s.address_upper
      s.write_crossbar.recv[i].val   //= s.recv_waddr[i].val
      s.write_crossbar.recv[i].msg   //= s.wr_tile_msg[i]
      s.recv_waddr[i].rdy            //= s.write_crossbar.recv[i].rdy
      s.recv_wdata[i].rdy            //= s.write_crossbar.recv[i].rdy

    @update
    def up_wr_tile_pkt():
      for i in range( num_wr_tiles ):
        s.wr_tile_msg[i]                 @= MemWritePktType()
        s.wr_tile_msg[i].src             @= XbarInWrType(i)
        s.wr_tile_msg[i].dst             @= s.wr_tile_dec[i].out_port
        s.wr_tile_msg[i].addr            @= s.recv_waddr[i].msg
        s.wr_tile_msg[i].data            @= s.recv_wdata[i].msg
        s.wr_tile_msg[i].remote_src_port @= i

    s.wr_noc_dec = AddrBankDecoderRTL(
      AddrType, XbarOutWrType, per_bank_addr_nbits, num_banks_per_cgra
    )
    s.wr_noc_msg = Wire( MemWritePktType )
    s.wr_noc_dec.addr          //= \
      s.recv_from_noc_store_request.msg.payload.data_addr
    s.wr_noc_dec.address_lower //= s.address_lower
    s.wr_noc_dec.address_upper //= s.address_upper

    s.write_crossbar.recv[num_wr_tiles].val //= \
      s.recv_from_noc_store_request.val
    s.write_crossbar.recv[num_wr_tiles].msg //= s.wr_noc_msg
    s.recv_from_noc_store_request.rdy       //= \
      s.write_crossbar.recv[num_wr_tiles].rdy

    @update
    def up_wr_noc_pkt():
      s.wr_noc_msg                 @= MemWritePktType()
      s.wr_noc_msg.src             @= XbarInWrType( num_wr_tiles )
      s.wr_noc_msg.dst             @= s.wr_noc_dec.out_port
      s.wr_noc_msg.addr            @= \
        s.recv_from_noc_store_request.msg.payload.data_addr
      s.wr_noc_msg.data            @= \
        s.recv_from_noc_store_request.msg.payload.data
      s.wr_noc_msg.src_cgra        @= s.recv_from_noc_store_request.msg.src
      s.wr_noc_msg.src_tile        @= \
        s.recv_from_noc_store_request.msg.src_tile_id
      s.wr_noc_msg.remote_src_port @= num_wr_tiles
      s.wr_noc_msg.opaque          @= s.recv_from_noc_store_request.msg.opaque
      s.wr_noc_msg.ack             @= \
        s.recv_from_noc_store_request.msg.opaque[STORE_ACK_OPAQUE_BIT]

    if has_dma_ports:
      dma_wr_idx = num_xbar_in_wr_ports - 1

      s.wr_dma_dec  = AddrBankDecoderRTL(
        AddrType, XbarOutWrType, per_bank_addr_nbits, num_banks_per_cgra
      )
      s.wr_dma_addr = Wire( AddrType )
      s.wr_dma_msg  = Wire( MemWritePktType )
      if DmaSpmAddrType.nbits == global_addr_nbits:
        s.wr_dma_addr //= s.recv_from_controller_spm_wr_req.msg.addr
      elif DmaSpmAddrType.nbits > global_addr_nbits:
        s.wr_dma_addr //= \
          s.recv_from_controller_spm_wr_req.msg.addr[0:global_addr_nbits]
      else:
        pad_nbits = global_addr_nbits - DmaSpmAddrType.nbits
        s.wr_dma_addr[0:DmaSpmAddrType.nbits] //= \
          s.recv_from_controller_spm_wr_req.msg.addr
        s.wr_dma_addr[DmaSpmAddrType.nbits:global_addr_nbits] //= \
          mk_bits( pad_nbits )(0)

      s.wr_dma_dec.addr          //= s.wr_dma_addr
      s.wr_dma_dec.address_lower //= s.address_lower
      s.wr_dma_dec.address_upper //= s.address_upper

      # DMA words and the datapath payload can be either width, so fit the
      # word with slices picked at construct time: a zext/trunc in an
      # update block fails translation whenever it narrows (e.g. 32-bit
      # DMA words on a 16-bit CGRA).
      s.wr_dma_payload = Wire( PayloadType )
      if DmaSpmDataType.nbits >= PayloadType.nbits:
        s.wr_dma_payload //= \
          s.recv_from_controller_spm_wr_req.msg.data[0:PayloadType.nbits]
      else:
        s.wr_dma_payload[0:DmaSpmDataType.nbits] //= \
          s.recv_from_controller_spm_wr_req.msg.data
        s.wr_dma_payload[DmaSpmDataType.nbits:PayloadType.nbits] //= \
          mk_bits( PayloadType.nbits - DmaSpmDataType.nbits )(0)

      s.write_crossbar.recv[dma_wr_idx].val //= \
        s.recv_from_controller_spm_wr_req.val
      s.write_crossbar.recv[dma_wr_idx].msg //= s.wr_dma_msg
      s.recv_from_controller_spm_wr_req.rdy //= \
        s.write_crossbar.recv[dma_wr_idx].rdy

      @update
      def up_wr_dma_pkt():
        s.wr_dma_msg                @= MemWritePktType()
        s.wr_dma_msg.src            @= XbarInWrType( dma_wr_idx )
        s.wr_dma_msg.dst            @= s.wr_dma_dec.out_port
        s.wr_dma_msg.addr           @= s.wr_dma_addr
        s.wr_dma_msg.data           @= DataType()
        s.wr_dma_msg.data.payload   @= s.wr_dma_payload
        s.wr_dma_msg.data.predicate @= b1(1)
    else:
      s.recv_from_controller_spm_wr_req.rdy //= b1(0)

    # Zero-initialized packet constant (structural //= supports nested
    # BitStruct array fields cleanly during Verilog translation).

    s.zero_noc_pkt = Wire( NocPktType )
    s.zero_noc_pkt //= NocPktType()

    #---------------------------------------------------------------------
    # 3. Remote NoC request egress (out-of-range xbar port -> NoC)
    #---------------------------------------------------------------------

    s.send_to_noc_load_request_pkt.val            //= \
      s.read_crossbar.send[num_banks_per_cgra].val
    s.read_crossbar.send[num_banks_per_cgra].rdy  //= \
      s.send_to_noc_load_request_pkt.rdy

    @update
    def up_noc_load_req_msg():
      s.send_to_noc_load_request_pkt.msg       @= s.zero_noc_pkt
      s.send_to_noc_load_request_pkt.msg.src   @= s.cgra_id
      s.send_to_noc_load_request_pkt.msg.src_x @= s.idTo2d_x_lut[s.cgra_id]
      s.send_to_noc_load_request_pkt.msg.src_y @= s.idTo2d_y_lut[s.cgra_id]
      s.send_to_noc_load_request_pkt.msg.remote_src_port @= trunc(
        s.read_crossbar.send[num_banks_per_cgra].msg.src,
        NocRemoteSrcPortType,
      )
      s.send_to_noc_load_request_pkt.msg.payload.cmd       @= \
        CMD_LOAD_REQUEST
      s.send_to_noc_load_request_pkt.msg.payload.data_addr @= \
        s.read_crossbar.send[num_banks_per_cgra].msg.addr

    s.send_to_noc_store_pkt.val                   //= \
      s.write_crossbar.send[num_banks_per_cgra].val
    s.write_crossbar.send[num_banks_per_cgra].rdy //= \
      s.send_to_noc_store_pkt.rdy

    @update
    def up_noc_store_req_msg():
      s.send_to_noc_store_pkt.msg       @= s.zero_noc_pkt
      s.send_to_noc_store_pkt.msg.src   @= s.cgra_id
      s.send_to_noc_store_pkt.msg.src_x @= s.idTo2d_x_lut[s.cgra_id]
      s.send_to_noc_store_pkt.msg.src_y @= s.idTo2d_y_lut[s.cgra_id]
      s.send_to_noc_store_pkt.msg.remote_src_port @= trunc(
        s.write_crossbar.send[num_banks_per_cgra].msg.src,
        NocRemoteSrcPortType,
      )
      s.send_to_noc_store_pkt.msg.opaque            @= kStoreAckOpaque
      s.send_to_noc_store_pkt.msg.payload.cmd       @= CMD_STORE_REQUEST
      s.send_to_noc_store_pkt.msg.payload.data      @= \
        s.write_crossbar.send[num_banks_per_cgra].msg.data
      s.send_to_noc_store_pkt.msg.payload.data_addr @= \
        s.write_crossbar.send[num_banks_per_cgra].msg.addr

    #---------------------------------------------------------------------
    # 4. Remote NoC load response ingress (NoC -> response_crossbar.recv)
    #---------------------------------------------------------------------

    s.noc_load_resp_in_msg = Wire( MemResponsePktType )
    s.response_crossbar.recv[num_banks_per_cgra].val //= \
      s.recv_from_noc_load_response_pkt.val
    s.response_crossbar.recv[num_banks_per_cgra].msg //= \
      s.noc_load_resp_in_msg
    s.recv_from_noc_load_response_pkt.rdy            //= \
      s.response_crossbar.recv[num_banks_per_cgra].rdy

    @update
    def up_noc_load_resp_in_msg():
      s.noc_load_resp_in_msg          @= MemResponsePktType()
      s.noc_load_resp_in_msg.src      @= XbarOutRdType( num_banks_per_cgra )
      s.noc_load_resp_in_msg.dst      @= zext(
        s.recv_from_noc_load_response_pkt.msg.remote_src_port,
        XbarInRdType,
      )
      s.noc_load_resp_in_msg.addr     @= \
        s.recv_from_noc_load_response_pkt.msg.payload.data_addr
      s.noc_load_resp_in_msg.data     @= \
        s.recv_from_noc_load_response_pkt.msg.payload.data
      s.noc_load_resp_in_msg.src_cgra @= \
        s.recv_from_noc_load_response_pkt.msg.src
      s.noc_load_resp_in_msg.src_tile @= \
        s.recv_from_noc_load_response_pkt.msg.src_tile_id

    #---------------------------------------------------------------------
    # 5. Response egress (response_crossbar.send -> tiles / NoC / DMA)
    #---------------------------------------------------------------------

    for i in range( num_rd_tiles ):
      s.send_rdata[i].val             //= s.response_crossbar.send[i].val
      s.send_rdata[i].msg             //= s.response_crossbar.send[i].msg.data
      s.response_crossbar.send[i].rdy //= s.send_rdata[i].rdy

    s.send_to_noc_load_response_pkt.val        //= \
      s.response_crossbar.send[num_rd_tiles].val
    s.response_crossbar.send[num_rd_tiles].rdy //= \
      s.send_to_noc_load_response_pkt.rdy

    @update
    def up_noc_load_resp_out_msg():
      from_cgra_id = s.response_crossbar.send[num_rd_tiles].msg.src_cgra
      from_tile_id = s.response_crossbar.send[num_rd_tiles].msg.src_tile
      s.send_to_noc_load_response_pkt.msg             @= s.zero_noc_pkt
      s.send_to_noc_load_response_pkt.msg.src         @= s.cgra_id
      s.send_to_noc_load_response_pkt.msg.dst         @= from_cgra_id
      s.send_to_noc_load_response_pkt.msg.src_x       @= \
        s.idTo2d_x_lut[s.cgra_id]
      s.send_to_noc_load_response_pkt.msg.src_y       @= \
        s.idTo2d_y_lut[s.cgra_id]
      s.send_to_noc_load_response_pkt.msg.dst_x       @= \
        s.idTo2d_x_lut[from_cgra_id]
      s.send_to_noc_load_response_pkt.msg.dst_y       @= \
        s.idTo2d_y_lut[from_cgra_id]
      s.send_to_noc_load_response_pkt.msg.dst_tile_id @= from_tile_id
      s.send_to_noc_load_response_pkt.msg.remote_src_port @= \
        s.response_crossbar.send[num_rd_tiles].msg.remote_src_port
      s.send_to_noc_load_response_pkt.msg.opaque          @= \
        s.response_crossbar.send[num_rd_tiles].msg.opaque
      if s.response_crossbar.send[num_rd_tiles].msg.ack:
        s.send_to_noc_load_response_pkt.msg.payload.cmd   @= CMD_STORE_ACK
      else:
        s.send_to_noc_load_response_pkt.msg.payload.cmd   @= CMD_LOAD_RESPONSE
      s.send_to_noc_load_response_pkt.msg.payload.data      @= \
        s.response_crossbar.send[num_rd_tiles].msg.data
      s.send_to_noc_load_response_pkt.msg.payload.data_addr @= \
        s.response_crossbar.send[num_rd_tiles].msg.addr

    if has_dma_ports:
      dma_rd_idx = num_xbar_in_rd_ports - 1

      s.send_to_controller_spm_rd_resp.val     //= \
        s.response_crossbar.send[dma_rd_idx].val
      s.response_crossbar.send[dma_rd_idx].rdy //= \
        s.send_to_controller_spm_rd_resp.rdy

      # Same width fitting as the DMA write path, in the other direction.
      s.rd_dma_resp_data = Wire( DmaSpmDataType )
      rd_dma_payload = s.response_crossbar.send[dma_rd_idx].msg.data.payload
      if DmaSpmDataType.nbits <= PayloadType.nbits:
        s.rd_dma_resp_data //= rd_dma_payload[0:DmaSpmDataType.nbits]
      else:
        s.rd_dma_resp_data[0:PayloadType.nbits] //= rd_dma_payload
        s.rd_dma_resp_data[PayloadType.nbits:DmaSpmDataType.nbits] //= \
          mk_bits( DmaSpmDataType.nbits - PayloadType.nbits )(0)

      @update
      def up_dma_rd_resp_msg():
        s.send_to_controller_spm_rd_resp.msg      @= DmaSpmReadRespType()
        s.send_to_controller_spm_rd_resp.msg.data @= s.rd_dma_resp_data
    else:
      s.send_to_controller_spm_rd_resp.val //= b1(0)
      s.send_to_controller_spm_rd_resp.msg //= DmaSpmReadRespType()

  def line_trace( s ):
    recv_raddr_str = 'recv_from_tile_read_addr: {'
    recv_waddr_str = 'recv_from_tile_write_addr: {'
    recv_wdata_str = 'recv_from_tile_write_data: {'
    content_str    = 'content: {'
    send_rdata_str = 'send_to_tile_read_data: {'

    for b in range( s.num_banks_per_cgra ):
      recv_raddr_str += (
        f' bank[{b}]: '
        + '|'.join( [ str( data.msg ) for data in s.recv_raddr ] )
        + ';'
      )
      recv_waddr_str += (
        f' bank[{b}]: '
        + '|'.join( [ str( data.msg ) for data in s.recv_waddr ] )
        + ';'
      )
      recv_wdata_str += (
        f' bank[{b}]: '
        + '|'.join( [ str( data.msg ) for data in s.recv_wdata ] )
        + ';'
      )
      content_str += (
        f' bank[{b}]: '
        + '|'.join(
          [ str( data ) for data in s.memory_wrapper[b].memory.regs ]
        )
        + ';'
      )
      send_rdata_str += (
        f' bank[{b}]: '
        + '|'.join( [ str( data.msg ) for data in s.send_rdata ] )
        + ';'
      )

    recv_raddr_str += '}'
    send_rdata_str += '}'
    recv_waddr_str += '}'
    recv_wdata_str += '}'
    content_str    += '}'

    send_to_noc_load_request_pkt_str = (
      'send_to_noc_load_request_pkt: {'
      f'{s.send_to_noc_load_request_pkt.msg};}}'
    )
    send_to_noc_load_response_pkt_str = (
      'send_to_noc_load_response_pkt: { '
      f'{s.send_to_noc_load_response_pkt.msg} }}'
    )
    recv_from_noc_load_response_pkt_str = (
      'recv_from_noc_load_response_pkt: {'
      f'{s.recv_from_noc_load_response_pkt.msg};}}'
    )
    send_to_noc_store_pkt_str = (
      f'send_to_noc_store_pkt: {{{s.send_to_noc_store_pkt.msg}, '
      f'val: {s.send_to_noc_store_pkt.val};}}'
    )
    read_crossbar_str  = 'read_crossbar: '  + s.read_crossbar.line_trace()
    write_crossbar_str = 'write_crossbar: ' + s.write_crossbar.line_trace()

    return (
      f'{recv_raddr_str} || {recv_waddr_str} || {recv_wdata_str} || '
      f'{send_rdata_str} || {send_to_noc_load_request_pkt_str} || '
      f'{send_to_noc_load_response_pkt_str} || '
      f'{recv_from_noc_load_response_pkt_str} || '
      f'{send_to_noc_store_pkt_str} || {read_crossbar_str} || '
      f'{write_crossbar_str} || [{content_str}]'
    )

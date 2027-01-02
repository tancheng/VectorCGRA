"""
==========================================================================
DataMemWrapperRTL.py
==========================================================================
Single-bank data memory wrapper for CGRA.

Wraps a 1R1W RegisterFile with configurable read/write latency channels
(`is_combinational = True` uses 0-cycle latency; `False` uses 1-cycle
latency to model SRAM access delay) and returns MemResponseType packets.

Author : Cheng Tan, Yanghui Ou
  Date : Aug 27, 2025; Dec 17, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.basic_rtl import RegisterFile
from pymtl3_net.channel.ChannelRTL import ChannelRTL

from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ...lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL


#-------------------------------------------------------------------------
# DataMemWrapperRTL
#-------------------------------------------------------------------------

class DataMemWrapperRTL( Component ):

  def construct( s,
                 DataType,
                 MemReadType,
                 MemWriteType,
                 MemResponseType,
                 global_data_mem_size,
                 per_bank_data_mem_size,
                 is_combinational = True,
                 noc_resp_dst     = 0 ):

    # Local parameters

    assert per_bank_data_mem_size >= 1
    per_bank_addr_nbits = clog2( per_bank_data_mem_size )
    is_pow2 = (
      ( per_bank_data_mem_size & ( per_bank_data_mem_size - 1 ) ) == 0
    )
    PerBankAddrType = mk_bits( max( 1, per_bank_addr_nbits ) )
    RespDstType     = MemResponseType.get_field_type( 'dst' )

    # Interface

    s.recv_rd = RecvIfcRTL( MemReadType     )
    s.recv_wr = RecvIfcRTL( MemWriteType    )
    s.send    = SendIfcRTL( MemResponseType )
    s.write_pending = OutPort( 1 )

    # Components
    # Keep 1R1W bank ports since multi-bank arbitration lives in the
    # surrounding crossbars. ChannelRTL models optional 1-cycle SRAM
    # latency (`is_combinational = False`).

    latency = 0 if is_combinational else 1

    s.memory     = RegisterFile( DataType, per_bank_data_mem_size, 1, 1 )
    s.channel_rd = ChannelRTL( MemReadType,  latency = latency )
    s.channel_wr = ChannelRTL( MemWriteType, latency = latency )

    # Structural handshake connections

    s.recv_rd             //= s.channel_rd.recv
    s.recv_wr             //= s.channel_wr.recv

    # A write with `ack == 1` (remote store requesting CMD_STORE_ACK, #382)
    # commits on the same cycle it emits a store-ack packet onto `s.send`,
    # taking priority over a simultaneous read response so write-before-read
    # holds and store acks never stall behind reads. Writes with `ack == 0`
    # commit unconditionally as before.
    s.wr_needs_ack = Wire( b1 )
    s.wr_fire      = Wire( b1 )

    @update
    def up_wr_ack_arb():
      s.wr_needs_ack        @= s.channel_wr.send.val & s.channel_wr.send.msg.ack
      s.send.val            @= s.channel_rd.send.val | s.wr_needs_ack
      s.channel_wr.send.rdy @= ~s.channel_wr.send.msg.ack | s.send.rdy
      s.channel_rd.send.rdy @= s.send.rdy & ~s.wr_needs_ack
      s.wr_fire             @= s.channel_wr.send.val & s.channel_wr.send.rdy

    # High while an accepted write has not been written into the bank yet.
    s.write_pending //= s.channel_wr.send.val

    # Read-port address decode (bit-slice for pow2, modulo otherwise)

    if per_bank_data_mem_size == 1:
      s.memory.raddr[0] //= PerBankAddrType(0)
    elif is_pow2:
      @update
      def up_rd_mem_pow2():
        if s.channel_rd.send.val:
          s.memory.raddr[0] @= trunc( s.channel_rd.send.msg.addr,
                                      PerBankAddrType )
        else:
          s.memory.raddr[0] @= PerBankAddrType(0)
    else:
      @update
      def up_rd_mem_mod():
        if s.channel_rd.send.val:
          s.memory.raddr[0] @= trunc(
            s.channel_rd.send.msg.addr % per_bank_data_mem_size,
            PerBankAddrType,
          )
        else:
          s.memory.raddr[0] @= PerBankAddrType(0)

    # Write-port address, data, and enable

    if per_bank_data_mem_size == 1:
      @update
      def up_wr_mem_1():
        s.memory.waddr[0] @= PerBankAddrType(0)
        if s.wr_fire:
          s.memory.wen[0]   @= b1(1)
          s.memory.wdata[0] @= s.channel_wr.send.msg.data
        else:
          s.memory.wen[0]   @= b1(0)
          s.memory.wdata[0] @= DataType()
    elif is_pow2:
      @update
      def up_wr_mem_pow2():
        if s.wr_fire:
          s.memory.wen[0]   @= b1(1)
          s.memory.waddr[0] @= trunc( s.channel_wr.send.msg.addr,
                                      PerBankAddrType )
          s.memory.wdata[0] @= s.channel_wr.send.msg.data
        else:
          s.memory.wen[0]   @= b1(0)
          s.memory.waddr[0] @= PerBankAddrType(0)
          s.memory.wdata[0] @= DataType()
    else:
      @update
      def up_wr_mem_mod():
        if s.wr_fire:
          s.memory.wen[0]   @= b1(1)
          s.memory.waddr[0] @= trunc(
            s.channel_wr.send.msg.addr % per_bank_data_mem_size,
            PerBankAddrType,
          )
          s.memory.wdata[0] @= s.channel_wr.send.msg.data
        else:
          s.memory.wen[0]   @= b1(0)
          s.memory.waddr[0] @= PerBankAddrType(0)
          s.memory.wdata[0] @= DataType()

    # Compose response packet (swaps src/dst for response crossbar)

    @update
    def up_resp_msg():
      s.send.msg @= MemResponseType()
      if s.wr_needs_ack:
        s.send.msg.src      @= s.channel_wr.send.msg.dst
        s.send.msg.dst      @= RespDstType( noc_resp_dst )
        s.send.msg.addr     @= s.channel_wr.send.msg.addr
        s.send.msg.src_cgra @= s.channel_wr.send.msg.src_cgra
        s.send.msg.src_tile @= s.channel_wr.send.msg.src_tile
        s.send.msg.opaque   @= s.channel_wr.send.msg.opaque
        s.send.msg.ack      @= b1(1)
      elif s.channel_rd.send.val:
        s.send.msg.src             @= s.channel_rd.send.msg.dst
        s.send.msg.dst             @= s.channel_rd.send.msg.src
        s.send.msg.addr            @= s.channel_rd.send.msg.addr
        s.send.msg.data            @= s.memory.rdata[0]
        s.send.msg.src_cgra        @= s.channel_rd.send.msg.src_cgra
        s.send.msg.src_tile        @= s.channel_rd.send.msg.src_tile
        s.send.msg.remote_src_port @= s.channel_rd.send.msg.remote_src_port
        s.send.msg.opaque          @= s.channel_rd.send.msg.opaque
        s.send.msg.ack             @= b1(0)

  def line_trace( s ):
    recv_rd_str = 'recv_rd_msg: ' + str( s.recv_rd.msg )
    recv_wr_str = 'recv_wr_msg: ' + str( s.recv_wr.msg )
    content_str = 'content: ' + '|'.join(
      [ str( data ) for data in s.memory.regs ]
    )
    send_str = 'send_msg: ' + str( s.send.msg )
    return f'{recv_rd_str} || {recv_wr_str} || [{content_str}] || {send_str}'

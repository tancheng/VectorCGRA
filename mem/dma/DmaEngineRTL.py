"""
==========================================================================
DmaEngineRTL.py
==========================================================================
Simple DMA engine for moving opaque words between an abstract external
DRAM-like memory interface and the CGRA dataSPM.

Supports two operations:
  - DMA_MVIN : DRAM -> DMA Engine -> SPM (unpacks beats into SPM words)
  - DMA_MVOUT: SPM -> DMA Engine -> DRAM (packs SPM words into beats)

Structured as a clean Moore FSM + combinational datapath:
  - up_beat_datapath: combinational beat unpack (MVIN) & word pack (MVOUT)
  - up_fsm_outputs  : pure Moore interface outputs (no input-to-output path)
  - up_fsm_next     : combinational next-state & next-register transitions
  - up_regs         : compact pure-<<= sequential register bank (0 BLKSEQ)

Author : Yanghui Ou
  Date : Dec 18, 2026
"""

from pymtl3 import *
from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ...lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ...lib.messages import *
from ...lib.util.common import (
  CHAR_BIT,
  DMA_MVIN,
  DMA_MVOUT,
  STATE_DMA_DONE,
  STATE_DMA_IDLE,
  STATE_DMA_MVIN_REQ,
  STATE_DMA_MVIN_RESP,
  STATE_DMA_MVIN_WRITE,
  STATE_DMA_MVOUT_READ,
  STATE_DMA_MVOUT_RESP,
  STATE_DMA_MVOUT_WAIT,
  STATE_DMA_MVOUT_WRITE,
  StateType,
)

#-------------------------------------------------------------------------
# DmaEngineRTL
#-------------------------------------------------------------------------

class DmaEngineRTL( Component ):

  def construct( s,
                 spm_data_nbits  = 32,   # Bitwidth of a single SPM word
                 dram_data_nbits = 128,  # Bitwidth of an external beat
                 dram_addr_nbits = 64,   # Bitwidth of DRAM byte addresses
                 spm_addr_nbits  = 32,   # Bitwidth of SPM word addresses
                 bytes_nbits     = 32,   # Bitwidth of transfer size
                 tag_nbits       = 8 ):  # Bitwidth of command tags

    assert spm_data_nbits  >= CHAR_BIT
    assert spm_data_nbits  %  CHAR_BIT == 0
    assert dram_data_nbits >= spm_data_nbits
    assert dram_data_nbits %  spm_data_nbits == 0

    words_per_beat = dram_data_nbits // spm_data_nbits

    # Local parameter types

    OpcodeType   = mk_bits( 3 )
    DramAddrType = mk_bits( dram_addr_nbits )
    SpmAddrType  = mk_bits( spm_addr_nbits )
    BytesType    = mk_bits( bytes_nbits )
    TagType      = mk_bits( tag_nbits )
    SpmDataType  = mk_bits( spm_data_nbits )
    MemDataType  = mk_bits( dram_data_nbits )
    WordIdxType  = mk_bits( max( 1, clog2( words_per_beat ) ) )
    ShiftType    = MemDataType
    SpmMaskType  = mk_bits( spm_data_nbits // CHAR_BIT )
    MemMaskType  = mk_bits( dram_data_nbits // CHAR_BIT )

    DmaCmdType         = mk_dma_cmd(
      dram_addr_nbits, spm_addr_nbits, bytes_nbits, tag_nbits
    )
    DmaDoneType        = mk_dma_done( tag_nbits )
    DmaSpmWriteReqType = mk_dma_spm_write_req(
      spm_addr_nbits, spm_data_nbits
    )
    DmaSpmReadReqType  = mk_dma_spm_read_req( spm_addr_nbits )
    DmaSpmReadRespType = mk_dma_spm_read_resp( spm_data_nbits )
    DmaDramWrReqType   = mk_dma_dram_wr_req(
      dram_addr_nbits, dram_data_nbits, dram_data_nbits // CHAR_BIT
    )

    # Command & completion interfaces

    s.dma_cmd  = RecvIfcRTL( DmaCmdType )
    s.dma_done = SendIfcRTL( DmaDoneType )

    # External DRAM-like memory interfaces

    s.send_to_dram_rd_req    = SendIfcRTL( DramAddrType )
    s.recv_from_dram_rd_resp = RecvIfcRTL( MemDataType )
    s.send_to_dram_wr_req    = SendIfcRTL( DmaDramWrReqType )
    s.recv_from_dram_wr_resp = RecvIfcRTL( b1 )

    # On-chip dataSPM interfaces

    s.send_to_spm_wr_req    = SendIfcRTL( DmaSpmWriteReqType )
    s.send_to_spm_rd_req    = SendIfcRTL( DmaSpmReadReqType )
    s.recv_from_spm_rd_resp = RecvIfcRTL( DmaSpmReadRespType )

    # Precomputed construct-time constants & hardware lookup tables

    spm_word_nbytes  = spm_data_nbits // CHAR_BIT
    spm_word_mask    = SpmMaskType( ( 1 << spm_word_nbytes ) - 1 )
    dram_beat_nbytes = dram_data_nbits // CHAR_BIT
    last_word_idx    = WordIdxType( words_per_beat - 1 )
    full_dram_mask   = MemMaskType( ( 1 << dram_beat_nbytes ) - 1 )

    s.word_shift_lut = [ Wire( ShiftType )   for _ in range( words_per_beat ) ]
    s.wr_mask_lut    = [ Wire( MemMaskType ) for _ in range( words_per_beat ) ]
    for i in range( words_per_beat ):
      s.word_shift_lut[i] //= ShiftType( i * spm_data_nbits )
      valid_nbytes          = ( i + 1 ) * spm_word_nbytes
      s.wr_mask_lut[i]    //= MemMaskType( ( 1 << valid_nbytes ) - 1 )

    # FSM & datapath registers

    s.state      = Wire( StateType )     # Active FSM state
    s.dram_addr  = Wire( DramAddrType )  # Current DRAM byte address
    s.spm_addr   = Wire( SpmAddrType )   # Current SPM word address
    s.words_left = Wire( BytesType )     # Remaining 32-bit words
    s.tag        = Wire( TagType )       # Active command tag
    s.beat       = Wire( MemDataType )   # Current DRAM beat buffer
    s.word_idx   = Wire( WordIdxType )   # Lane index within beat
    s.wr_mask    = Wire( MemMaskType )   # Byte mask for DRAM write

    # Combinational next-state & datapath wires

    s.state_next       = Wire( StateType )
    s.dram_addr_next   = Wire( DramAddrType )
    s.spm_addr_next    = Wire( SpmAddrType )
    s.words_left_next  = Wire( BytesType )
    s.tag_next         = Wire( TagType )
    s.beat_next        = Wire( MemDataType )
    s.word_idx_next    = Wire( WordIdxType )
    s.wr_mask_next     = Wire( MemMaskType )
    s.spm_wdata        = Wire( SpmDataType )
    s.beat_packed_next = Wire( MemDataType )

    #---------------------------------------------------------------------
    # Beat unpack / pack datapath (combinational)
    #---------------------------------------------------------------------

    @update
    def up_beat_datapath():
      word_shift         = s.word_shift_lut[ s.word_idx ]
      s.spm_wdata       @= trunc( s.beat >> word_shift, SpmDataType )
      s.beat_packed_next @= s.beat | (
        zext( s.recv_from_spm_rd_resp.msg.data, MemDataType ) << word_shift
      )

    #---------------------------------------------------------------------
    # Pure Moore FSM outputs (strictly independent of input val/rdy)
    #---------------------------------------------------------------------

    @update
    def up_fsm_outputs():
      s.dma_cmd.rdy  @= ( s.state == STATE_DMA_IDLE )
      s.dma_done.val @= ( s.state == STATE_DMA_DONE )
      s.dma_done.msg @= DmaDoneType( s.tag )

      s.send_to_dram_rd_req.val    @= ( s.state == STATE_DMA_MVIN_REQ )
      s.send_to_dram_rd_req.msg    @= s.dram_addr
      s.recv_from_dram_rd_resp.rdy @= ( s.state == STATE_DMA_MVIN_RESP )

      s.send_to_dram_wr_req.val      @= ( s.state == STATE_DMA_MVOUT_WRITE )
      s.send_to_dram_wr_req.msg.addr @= s.dram_addr
      s.send_to_dram_wr_req.msg.data @= s.beat
      s.send_to_dram_wr_req.msg.mask @= s.wr_mask
      s.recv_from_dram_wr_resp.rdy   @= ( s.state == STATE_DMA_MVOUT_WAIT )

      s.send_to_spm_wr_req.val @= ( s.state == STATE_DMA_MVIN_WRITE )
      s.send_to_spm_wr_req.msg @= DmaSpmWriteReqType(
        s.spm_addr, s.spm_wdata, spm_word_mask,
      )

      s.send_to_spm_rd_req.val    @= ( s.state == STATE_DMA_MVOUT_READ )
      s.send_to_spm_rd_req.msg    @= DmaSpmReadReqType( s.spm_addr )
      s.recv_from_spm_rd_resp.rdy @= ( s.state == STATE_DMA_MVOUT_RESP )

    #---------------------------------------------------------------------
    # FSM next-state & next-register logic (combinational)
    #---------------------------------------------------------------------

    @update
    def up_fsm_next():
      s.state_next      @= s.state
      s.dram_addr_next  @= s.dram_addr
      s.spm_addr_next   @= s.spm_addr
      s.words_left_next @= s.words_left
      s.tag_next        @= s.tag
      s.beat_next       @= s.beat
      s.word_idx_next   @= s.word_idx
      s.wr_mask_next    @= s.wr_mask

      if s.state == STATE_DMA_IDLE:
        if s.dma_cmd.val:
          s.dram_addr_next  @= s.dma_cmd.msg.dram_addr
          s.spm_addr_next   @= s.dma_cmd.msg.spm_addr
          # Converts byte count to 32-bit words (multiples of 4 bytes).
          s.words_left_next @= s.dma_cmd.msg.nbytes >> 2
          s.tag_next        @= s.dma_cmd.msg.dma_tag
          s.beat_next       @= MemDataType(0)
          s.word_idx_next   @= WordIdxType(0)
          s.wr_mask_next    @= MemMaskType(0)

          if s.dma_cmd.msg.nbytes == BytesType(0):
            s.state_next @= STATE_DMA_DONE
          elif s.dma_cmd.msg.opcode == OpcodeType( DMA_MVIN ):
            s.state_next @= STATE_DMA_MVIN_REQ
          else:
            s.state_next @= STATE_DMA_MVOUT_READ

      elif s.state == STATE_DMA_MVIN_REQ:
        if s.send_to_dram_rd_req.rdy:
          s.dram_addr_next @= s.dram_addr + DramAddrType( dram_beat_nbytes )
          s.state_next     @= STATE_DMA_MVIN_RESP

      elif s.state == STATE_DMA_MVIN_RESP:
        if s.recv_from_dram_rd_resp.val:
          s.beat_next     @= s.recv_from_dram_rd_resp.msg
          s.word_idx_next @= WordIdxType(0)
          s.state_next    @= STATE_DMA_MVIN_WRITE

      elif s.state == STATE_DMA_MVIN_WRITE:
        if s.send_to_spm_wr_req.rdy:
          s.spm_addr_next   @= s.spm_addr   + SpmAddrType(1)
          s.words_left_next @= s.words_left - BytesType(1)

          if s.words_left == BytesType(1):
            s.state_next @= STATE_DMA_DONE
          elif s.word_idx == last_word_idx:
            s.word_idx_next @= WordIdxType(0)
            s.state_next    @= STATE_DMA_MVIN_REQ
          else:
            s.word_idx_next @= s.word_idx + WordIdxType(1)

      elif s.state == STATE_DMA_MVOUT_READ:
        if s.send_to_spm_rd_req.rdy:
          s.state_next @= STATE_DMA_MVOUT_RESP

      elif s.state == STATE_DMA_MVOUT_RESP:
        if s.recv_from_spm_rd_resp.val:
          s.beat_next       @= s.beat_packed_next
          s.spm_addr_next   @= s.spm_addr   + SpmAddrType(1)
          s.words_left_next @= s.words_left - BytesType(1)

          if s.words_left == BytesType(1):
            s.wr_mask_next @= s.wr_mask_lut[ s.word_idx ]
            s.state_next   @= STATE_DMA_MVOUT_WRITE
          elif s.word_idx == last_word_idx:
            s.wr_mask_next @= full_dram_mask
            s.state_next   @= STATE_DMA_MVOUT_WRITE
          else:
            s.word_idx_next @= s.word_idx + WordIdxType(1)
            s.state_next    @= STATE_DMA_MVOUT_READ

      elif s.state == STATE_DMA_MVOUT_WRITE:
        if s.send_to_dram_wr_req.rdy:
          s.state_next @= STATE_DMA_MVOUT_WAIT

      elif s.state == STATE_DMA_MVOUT_WAIT:
        if s.recv_from_dram_wr_resp.val:
          s.dram_addr_next @= s.dram_addr + DramAddrType( dram_beat_nbytes )
          s.beat_next      @= MemDataType(0)
          s.word_idx_next  @= WordIdxType(0)
          s.wr_mask_next   @= MemMaskType(0)

          if s.words_left == BytesType(0):
            s.state_next @= STATE_DMA_DONE
          else:
            s.state_next @= STATE_DMA_MVOUT_READ

      elif s.state == STATE_DMA_DONE:
        if s.dma_done.rdy:
          s.state_next @= STATE_DMA_IDLE

    #---------------------------------------------------------------------
    # Sequential register bank (pure <<=, zero blocking assignments)
    #---------------------------------------------------------------------

    @update_ff
    def up_regs():
      if s.reset:
        s.state      <<= STATE_DMA_IDLE
        s.dram_addr  <<= DramAddrType(0)
        s.spm_addr   <<= SpmAddrType(0)
        s.words_left <<= BytesType(0)
        s.tag        <<= TagType(0)
        s.beat       <<= MemDataType(0)
        s.word_idx   <<= WordIdxType(0)
        s.wr_mask    <<= MemMaskType(0)
      else:
        s.state      <<= s.state_next
        s.dram_addr  <<= s.dram_addr_next
        s.spm_addr   <<= s.spm_addr_next
        s.words_left <<= s.words_left_next
        s.tag        <<= s.tag_next
        s.beat       <<= s.beat_next
        s.word_idx   <<= s.word_idx_next
        s.wr_mask    <<= s.wr_mask_next

  #-----------------------------------------------------------------------
  # Line trace
  #-----------------------------------------------------------------------

  def line_trace( s ):
    return (
      f"dma(state={int( s.state )},tag={int( s.tag )},"
      f"left={int( s.words_left )})"
    )

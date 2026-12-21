"""
==========================================================================
DmaEngineRTL_test.py
==========================================================================
Unit tests for DmaEngineRTL (Python simulation & Verilator cosimulation).

Author : Yanghui Ou
  Date : Dec 18, 2026
"""

import pytest

from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogVerilatorImportPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..DmaEngineRTL import DMA_MVIN, DMA_MVOUT, DmaEngineRTL

#-------------------------------------------------------------------------
# Helper functions
#-------------------------------------------------------------------------

def make_dut( cmdline_opts, dram_data_nbits = 128 ):
  dut = DmaEngineRTL( dram_data_nbits = dram_data_nbits )
  dut.elaborate()
  dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'WIDTH', 'WIDTHCONCAT' ],
  )
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  dut.dma_cmd.val                   @= 0
  dut.dma_cmd.msg.opcode            @= 0
  dut.dma_cmd.msg.dram_addr         @= 0
  dut.dma_cmd.msg.spm_addr          @= 0
  dut.dma_cmd.msg.nbytes            @= 0
  dut.dma_cmd.msg.dma_tag           @= 0
  dut.dma_done.rdy                  @= 1

  dut.send_to_dram_rd_req.rdy       @= 1
  dut.recv_from_dram_rd_resp.val    @= 0
  dut.recv_from_dram_rd_resp.msg    @= 0
  dut.send_to_dram_wr_req.rdy       @= 1
  dut.recv_from_dram_wr_resp.val    @= 1
  dut.recv_from_dram_wr_resp.msg    @= 0

  dut.send_to_spm_wr_req.rdy         @= 1
  dut.send_to_spm_rd_req.rdy         @= 1
  dut.recv_from_spm_rd_resp.val      @= 0
  dut.recv_from_spm_rd_resp.msg.data @= 0
  dut.sim_eval_combinational()
  return dut

def issue_cmd( dut, opcode, dram_addr, spm_addr, nbytes, tag ):
  assert nbytes % 4 == 0, \
    f"DMA nbytes must be a multiple of 4, got {nbytes}"
  dut.dma_cmd.val           @= 1
  dut.dma_cmd.msg.opcode    @= opcode
  dut.dma_cmd.msg.dram_addr @= dram_addr
  dut.dma_cmd.msg.spm_addr  @= spm_addr
  dut.dma_cmd.msg.nbytes    @= nbytes
  dut.dma_cmd.msg.dma_tag   @= tag
  dut.sim_eval_combinational()
  assert dut.dma_cmd.rdy
  dut.sim_tick()
  dut.dma_cmd.val @= 0

def pack_words( words, beat_nbits ):
  packed = 0
  for idx, word in enumerate( words ):
    packed |= word << ( idx * 32 )
  return mk_bits( beat_nbits )( packed )

#-------------------------------------------------------------------------
# Test cases
#-------------------------------------------------------------------------

def test_dma_mvin_one_beat( cmdline_opts ):
  dut = make_dut( cmdline_opts )
  issue_cmd( dut, DMA_MVIN, 0x1000, 4, 32, 0x5a )

  dram = {
    0x1000: concat(
      Bits32( 0x44444444 ), Bits32( 0x33333333 ),
      Bits32( 0x22222222 ), Bits32( 0x11111111 ),
    ),
    0x1010: concat(
      Bits32( 0x88888888 ), Bits32( 0x77777777 ),
      Bits32( 0x66666666 ), Bits32( 0x55555555 ),
    ),
  }
  pending_resp = None
  spm_writes   = []
  done_seen    = False

  for _ in range( 20 ):
    dut.recv_from_dram_rd_resp.val @= 0
    if pending_resp is not None:
      dut.recv_from_dram_rd_resp.val @= 1
      dut.recv_from_dram_rd_resp.msg @= pending_resp

    dut.sim_eval_combinational()

    if dut.send_to_dram_rd_req.val & dut.send_to_dram_rd_req.rdy:
      pending_resp = dram[ int( dut.send_to_dram_rd_req.msg ) ]
    else:
      pending_resp = None

    if dut.send_to_spm_wr_req.val & dut.send_to_spm_wr_req.rdy:
      spm_writes.append( (
        int( dut.send_to_spm_wr_req.msg.addr ),
        int( dut.send_to_spm_wr_req.msg.data ),
      ) )

    if dut.dma_done.val:
      assert int( dut.dma_done.msg.dma_tag ) == 0x5a
      done_seen = True
      break

    dut.sim_tick()

  assert done_seen
  assert spm_writes == [
    ( 4,  0x11111111 ),
    ( 5,  0x22222222 ),
    ( 6,  0x33333333 ),
    ( 7,  0x44444444 ),
    ( 8,  0x55555555 ),
    ( 9,  0x66666666 ),
    ( 10, 0x77777777 ),
    ( 11, 0x88888888 ),
  ]

def test_dma_mvout_partial_beat( cmdline_opts ):
  dut = make_dut( cmdline_opts )
  issue_cmd( dut, DMA_MVOUT, 0x2000, 8, 12, 0xa5 )

  spm = {
    8 : 0xaaaabbbb,
    9 : 0xccccdddd,
    10: 0xeeeeffff,
  }
  pending_rresp = None
  mem_writes    = []
  done_seen     = False

  for _ in range( 30 ):
    dut.recv_from_spm_rd_resp.val @= 0
    if pending_rresp is not None:
      dut.recv_from_spm_rd_resp.val      @= 1
      dut.recv_from_spm_rd_resp.msg.data @= pending_rresp

    dut.sim_eval_combinational()

    if dut.send_to_spm_rd_req.val & dut.send_to_spm_rd_req.rdy:
      pending_rresp = spm[ int( dut.send_to_spm_rd_req.msg.addr ) ]
    else:
      pending_rresp = None

    if dut.send_to_dram_wr_req.val & dut.send_to_dram_wr_req.rdy:
      mem_writes.append( (
        int( dut.send_to_dram_wr_req.msg.addr ),
        int( dut.send_to_dram_wr_req.msg.data ),
        int( dut.send_to_dram_wr_req.msg.mask ),
      ) )

    if dut.dma_done.val:
      assert int( dut.dma_done.msg.dma_tag ) == 0xa5
      done_seen = True
      break

    dut.sim_tick()

  assert done_seen
  assert mem_writes == [
    (
      0x2000,
      int( concat(
        Bits32( 0 ), Bits32( 0xeeeeffff ),
        Bits32( 0xccccdddd ), Bits32( 0xaaaabbbb ),
      ) ),
      0x0fff,
    ),
  ]

def test_dma_mvout_full_beat( cmdline_opts ):
  dut = make_dut( cmdline_opts )
  issue_cmd( dut, DMA_MVOUT, 0x2000, 8, 32, 0xa5 )

  spm = {
    8 : 0x11112222,
    9 : 0x33334444,
    10: 0x55556666,
    11: 0x77778888,
    12: 0x9999aaaa,
    13: 0xbbbbcccc,
    14: 0xddddeeee,
    15: 0xffff0000,
  }
  pending_rresp = None
  mem_writes    = []
  done_seen     = False

  for _ in range( 30 ):
    dut.recv_from_spm_rd_resp.val @= 0
    if pending_rresp is not None:
      dut.recv_from_spm_rd_resp.val      @= 1
      dut.recv_from_spm_rd_resp.msg.data @= pending_rresp

    dut.sim_eval_combinational()

    if dut.send_to_spm_rd_req.val & dut.send_to_spm_rd_req.rdy:
      pending_rresp = spm[ int( dut.send_to_spm_rd_req.msg.addr ) ]
    else:
      pending_rresp = None

    if dut.send_to_dram_wr_req.val & dut.send_to_dram_wr_req.rdy:
      mem_writes.append( (
        int( dut.send_to_dram_wr_req.msg.addr ),
        int( dut.send_to_dram_wr_req.msg.data ),
        int( dut.send_to_dram_wr_req.msg.mask ),
      ) )

    if dut.dma_done.val:
      assert int( dut.dma_done.msg.dma_tag ) == 0xa5
      done_seen = True
      break

    dut.sim_tick()

  assert done_seen
  assert mem_writes == [
    (
      0x2000,
      int( concat(
        Bits32( 0x77778888 ), Bits32( 0x55556666 ),
        Bits32( 0x33334444 ), Bits32( 0x11112222 ),
      ) ),
      0xffff,
    ),
    (
      0x2010,
      int( concat(
        Bits32( 0xffff0000 ), Bits32( 0xddddeeee ),
        Bits32( 0xbbbbcccc ), Bits32( 0x9999aaaa ),
      ) ),
      0xffff,
    ),
  ]

@pytest.mark.parametrize( "dram_data_nbits", [ 96, 256 ] )
def test_dma_mvin_configurable_partial_second_beat( cmdline_opts,
                                                    dram_data_nbits ):
  dut            = make_dut( cmdline_opts, dram_data_nbits )
  words_per_beat = dram_data_nbits // 32
  beat_nbytes    = dram_data_nbits // 8
  words          = [ 0x10000000 + i for i in range( words_per_beat + 1 ) ]
  beat0          = pack_words( words[ :words_per_beat ], dram_data_nbits )
  beat1          = pack_words( words[ words_per_beat: ], dram_data_nbits )
  dram           = {
    0x1000              : beat0,
    0x1000 + beat_nbytes: beat1,
  }

  issue_cmd( dut, DMA_MVIN, 0x1000, 4, len( words ) * 4, 0x61 )

  pending_resp = None
  dram_reads   = []
  spm_writes   = []
  done_seen    = False

  for _ in range( 80 ):
    dut.recv_from_dram_rd_resp.val @= 0
    if pending_resp is not None:
      dut.recv_from_dram_rd_resp.val @= 1
      dut.recv_from_dram_rd_resp.msg @= pending_resp

    dut.sim_eval_combinational()

    if dut.send_to_dram_rd_req.val & dut.send_to_dram_rd_req.rdy:
      dram_addr    = int( dut.send_to_dram_rd_req.msg )
      dram_reads.append( dram_addr )
      pending_resp = dram[ dram_addr ]
    else:
      pending_resp = None

    if dut.send_to_spm_wr_req.val & dut.send_to_spm_wr_req.rdy:
      spm_writes.append( (
        int( dut.send_to_spm_wr_req.msg.addr ),
        int( dut.send_to_spm_wr_req.msg.data ),
        int( dut.send_to_spm_wr_req.msg.mask ),
      ) )

    if dut.dma_done.val:
      assert int( dut.dma_done.msg.dma_tag ) == 0x61
      done_seen = True
      break

    dut.sim_tick()

  assert done_seen
  assert dram_reads == [ 0x1000, 0x1000 + beat_nbytes ]
  assert spm_writes == [
    ( 4 + idx, word, 0xf ) for idx, word in enumerate( words )
  ]

@pytest.mark.parametrize( "dram_data_nbits", [ 96, 256 ] )
def test_dma_mvout_configurable_partial_second_beat( cmdline_opts,
                                                     dram_data_nbits ):
  dut            = make_dut( cmdline_opts, dram_data_nbits )
  words_per_beat = dram_data_nbits // 32
  beat_nbytes    = dram_data_nbits // 8
  words          = [ 0x20000000 + i for i in range( words_per_beat + 2 ) ]
  spm            = { 8 + idx: word for idx, word in enumerate( words ) }

  issue_cmd( dut, DMA_MVOUT, 0x2000, 8, len( words ) * 4, 0x62 )

  pending_rresp = None
  mem_writes    = []
  done_seen     = False

  for _ in range( 100 ):
    dut.recv_from_spm_rd_resp.val @= 0
    if pending_rresp is not None:
      dut.recv_from_spm_rd_resp.val      @= 1
      dut.recv_from_spm_rd_resp.msg.data @= pending_rresp

    dut.sim_eval_combinational()

    if dut.send_to_spm_rd_req.val & dut.send_to_spm_rd_req.rdy:
      pending_rresp = spm[ int( dut.send_to_spm_rd_req.msg.addr ) ]
    else:
      pending_rresp = None

    if dut.send_to_dram_wr_req.val & dut.send_to_dram_wr_req.rdy:
      mem_writes.append( (
        int( dut.send_to_dram_wr_req.msg.addr ),
        int( dut.send_to_dram_wr_req.msg.data ),
        int( dut.send_to_dram_wr_req.msg.mask ),
      ) )

    if dut.dma_done.val:
      assert int( dut.dma_done.msg.dma_tag ) == 0x62
      done_seen = True
      break

    dut.sim_tick()

  assert done_seen
  assert mem_writes == [
    (
      0x2000,
      int( pack_words( words[ :words_per_beat ], dram_data_nbits ) ),
      ( 1 << beat_nbytes ) - 1,
    ),
    (
      0x2000 + beat_nbytes,
      int( pack_words( words[ words_per_beat: ], dram_data_nbits ) ),
      0x00ff,
    ),
  ]

def test_dma_zero_bytes( cmdline_opts ):
  dut = make_dut( cmdline_opts )

  for opcode, tag in [ ( DMA_MVIN, 0x11 ), ( DMA_MVOUT, 0x22 ) ]:
    dut.dma_done.rdy @= 0
    issue_cmd( dut, opcode, 0x3000, 12, 0, tag )

    # Must enter STATE_DMA_DONE immediately without issuing memory traffic
    dut.sim_eval_combinational()
    assert dut.dma_done.val              == b1(1)
    assert int( dut.dma_done.msg.dma_tag ) == tag
    assert dut.send_to_dram_rd_req.val   == b1(0)
    assert dut.send_to_spm_rd_req.val    == b1(0)
    assert dut.dma_cmd.rdy               == b1(0)

    # Hold in DONE while dma_done.rdy == 0
    dut.sim_tick()
    dut.sim_eval_combinational()
    assert dut.dma_done.val == b1(1)

    # Release DONE and verify return to IDLE
    dut.dma_done.rdy @= 1
    dut.sim_tick()
    dut.sim_eval_combinational()
    assert dut.dma_cmd.rdy  == b1(1)
    assert dut.dma_done.val == b1(0)

def test_dma_backpressure( cmdline_opts ):
  dut = make_dut( cmdline_opts )

  # MVOUT under alternating stalls on SPM read, DRAM write, and resp delay
  spm = {
    2: 0x01020304,
    3: 0x05060708,
    4: 0x090a0b0c,
    5: 0x0d0e0f10,
    6: 0x11121314,
  }
  issue_cmd( dut, DMA_MVOUT, 0x4000, 2, 20, 0x77 )

  pending_rresp = None
  rresp_delay   = 0
  wr_resp_delay = 0
  mem_writes    = []
  done_seen     = False

  for cyc in range( 120 ):
    dut.send_to_spm_rd_req.rdy     @= int( ( cyc % 2 ) == 0 )
    dut.send_to_dram_wr_req.rdy    @= int( ( cyc % 3 ) == 0 )
    dut.recv_from_dram_wr_resp.val @= 0
    dut.recv_from_spm_rd_resp.val  @= 0

    if pending_rresp is not None and rresp_delay == 0:
      dut.recv_from_spm_rd_resp.val      @= 1
      dut.recv_from_spm_rd_resp.msg.data @= pending_rresp

    if wr_resp_delay == 1:
      dut.recv_from_dram_wr_resp.val @= 1

    dut.sim_eval_combinational()

    if dut.recv_from_spm_rd_resp.val & dut.recv_from_spm_rd_resp.rdy:
      pending_rresp = None
    elif pending_rresp is not None and rresp_delay > 0:
      rresp_delay -= 1

    if dut.send_to_spm_rd_req.val & dut.send_to_spm_rd_req.rdy:
      pending_rresp = spm[ int( dut.send_to_spm_rd_req.msg.addr ) ]
      rresp_delay   = 1

    if dut.recv_from_dram_wr_resp.val & dut.recv_from_dram_wr_resp.rdy:
      wr_resp_delay = 0
    elif wr_resp_delay > 1:
      wr_resp_delay -= 1

    if dut.send_to_dram_wr_req.val & dut.send_to_dram_wr_req.rdy:
      mem_writes.append( (
        int( dut.send_to_dram_wr_req.msg.addr ),
        int( dut.send_to_dram_wr_req.msg.data ),
        int( dut.send_to_dram_wr_req.msg.mask ),
      ) )
      wr_resp_delay = 2

    if dut.dma_done.val:
      assert int( dut.dma_done.msg.dma_tag ) == 0x77
      done_seen = True
      break

    dut.sim_tick()

  assert done_seen
  assert mem_writes == [
    (
      0x4000,
      int( pack_words(
        [ 0x01020304, 0x05060708, 0x090a0b0c, 0x0d0e0f10 ], 128
      ) ),
      0xffff,
    ),
    (
      0x4010,
      int( pack_words( [ 0x11121314 ], 128 ) ),
      0x000f,
    ),
  ]

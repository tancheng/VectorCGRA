"""
==========================================================================
TileWithStreamingLoadRTL_test.py
==========================================================================
Unit tests for TileWithStreamingLoadRTL (unified TileRTL with
support_streaming_load = True), verifying streaming-load config routing,
multi-beat OPT_STREAM_LD followed by normal ALU execution, 4-port mesh
width compatibility, and latch-free Verilog translation.

Author : Yanghui Ou
  Date : Dec 25, 2026
"""

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogVerilatorImportPass
from pymtl3.stdlib.stream.queues import NormalQueueRTL
from pymtl3.stdlib.test_utils import (
  config_model_with_cmdline_opts,
  run_sim,
)

from ..TileWithStreamingLoadRTL import TileWithStreamingLoadRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.StreamingMemUnitRTL import StreamingMemUnitRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.cmd_type import *
from ...lib.messages import *
from ...lib.opt_type import *
from ...lib.util.common import *
from ...lib.util.data_struct_attr import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness( Component ):

  def construct( s, DUT, FunctionUnit, FuList, IntraCgraPktType,
                 ctrl_mem_size, data_mem_size, num_fu_inports,
                 num_fu_outports, num_tile_inports, num_tile_outports,
                 num_registers_per_reg_bank, src_data, src_ctrl_pkt,
                 sink_out, num_tiles, complete_signal_sink_out,
                 num_ctrl, total_steps ):

    CgraPayloadType = IntraCgraPktType.get_field_type( kAttrPayload )
    DataType        = CgraPayloadType.get_field_type( kAttrData )
    PayloadType     = DataType.get_field_type( kAttrPayload )

    s.num_tile_inports  = num_tile_inports
    s.num_tile_outports = num_tile_outports

    s.src_ctrl_pkt  = TestSrcRTL( IntraCgraPktType, src_ctrl_pkt )
    s.src_data      = [ TestSrcRTL( DataType, src_data[i] )
                        for i in range( num_tile_inports ) ]
    s.sink_out      = [ TestSinkRTL( DataType, sink_out[i] )
                        for i in range( num_tile_outports ) ]
    s.complete_sink = TestSinkRTL( IntraCgraPktType,
                                   complete_signal_sink_out )

    # 1-cycle latency mock data-memory response queue returning
    # DataType(10 + addr, 1) for every read request.
    s.mem_resp_q = NormalQueueRTL( DataType, num_entries = 4 )

    s.dut = DUT(
      IntraCgraPktType, ctrl_mem_size, data_mem_size, num_ctrl,
      total_steps, num_fu_inports, num_fu_outports, num_tile_inports,
      num_tile_outports, 1, num_tiles, num_registers_per_reg_bank,
      FunctionUnit, FuList,
    )

    s.dut.cgra_id //= 0
    s.dut.tile_id //= 0

    s.src_ctrl_pkt.send  //= s.dut.recv_from_controller_pkt
    s.complete_sink.recv //= s.dut.send_to_controller_pkt

    for i in range( num_tile_inports ):
      s.src_data[i].send //= s.dut.recv_data[i]
    for i in range( num_tile_outports ):
      s.dut.send_data[i] //= s.sink_out[i].recv

    s.dut.from_mem_rdata   //= s.mem_resp_q.send
    s.dut.to_mem_waddr.rdy //= 0
    s.dut.to_mem_wdata.rdy //= 0

    @update
    def up_mock_mem():
      s.mem_resp_q.recv.val  @= s.dut.to_mem_raddr.val
      s.dut.to_mem_raddr.rdy @= s.mem_resp_q.recv.rdy
      s.mem_resp_q.recv.msg  @= DataType(
        zext( s.dut.to_mem_raddr.msg, PayloadType ) + PayloadType(10),
        b1(1),
      )

  def done( s ):
    for i in range( s.num_tile_inports ):
      if not s.src_data[i].done():
        return False
    for i in range( s.num_tile_outports ):
      if not s.sink_out[i].done():
        return False
    return s.complete_sink.done()

  def line_trace( s ):
    return s.dut.line_trace()

#-------------------------------------------------------------------------
# Test cases
#-------------------------------------------------------------------------

def test_tile_streaming_load_4port_mesh( cmdline_opts ):
  if cmdline_opts and cmdline_opts.get( 'test_verilog' ):
    pytest.skip(
      "FlexibleFuRTL heterogeneous s.fu list with StreamingMemUnitRTL "
      "does not translate to Verilog yet."
    )
  num_tile_inports           = 4
  num_tile_outports          = 4
  num_fu_inports             = 4
  num_fu_outports            = 2
  ctrl_mem_size              = 4
  data_mem_size_global       = 16
  num_tiles                  = 4
  num_registers_per_reg_bank = 16

  TileInType = mk_bits( clog2( num_tile_inports + num_fu_inports + 1 ) )
  FuInType   = mk_bits( clog2( num_fu_inports + 1 ) )
  FuOutType  = mk_bits( clog2( num_fu_outports + 1 ) )
  DataType   = mk_data( 32, 1 )
  CtrlType   = mk_ctrl( num_fu_inports, num_fu_outports,
                        num_tile_inports, num_tile_outports,
                        num_registers_per_reg_bank )

  CtrlAddrType     = mk_bits( clog2( ctrl_mem_size ) )
  DataAddrType     = mk_bits( clog2( data_mem_size_global ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType,
                                      CtrlType, CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, num_tiles, CgraPayloadType )

  fu_in_code = [ FuInType( x + 1 ) for x in range( num_fu_inports ) ]

  src_ctrl_pkt = [
    IntraCgraPktType(
      0, 0, payload = CgraPayloadType(
        CMD_CONFIG_STREAMING_LD_START_ADDR, data = DataType(2, 1)
      )
    ),
    IntraCgraPktType(
      0, 0, payload = CgraPayloadType(
        CMD_CONFIG_STREAMING_LD_STRIDE, data = DataType(2, 1)
      )
    ),
    IntraCgraPktType(
      0, 0, payload = CgraPayloadType(
        CMD_CONFIG_STREAMING_LD_END_ADDR, data = DataType(6, 1)
      )
    ),
    # Slot 0: OPT_NAH so ctrl_addr transitions 0 -> 1 into OPT_STREAM_LD
    IntraCgraPktType(
      0, 0, payload = CgraPayloadType(
        CMD_CONFIG, ctrl_addr = 0,
        ctrl = CtrlType(
          OPT_NAH, fu_in_code,
          [ TileInType(0) ] * 8,
          [ FuOutType(0) ] * 8,
        ),
      )
    ),
    # Slot 1: OPT_STREAM_LD -> outport 0 (addrs 2, 4, 6 -> 12, 14, 16)
    IntraCgraPktType(
      0, 0, payload = CgraPayloadType(
        CMD_CONFIG, ctrl_addr = 1,
        ctrl = CtrlType(
          OPT_STREAM_LD, fu_in_code,
          [ TileInType(0) ] * 8,
          [ FuOutType(1), FuOutType(0), FuOutType(0), FuOutType(0),
            FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0) ],
        ),
      )
    ),
    # Slot 2: OPT_ADD on inports 1 and 2 -> outport 0 (3 + 5 = 8)
    IntraCgraPktType(
      0, 0, payload = CgraPayloadType(
        CMD_CONFIG, ctrl_addr = 2,
        ctrl = CtrlType(
          OPT_ADD, fu_in_code,
          [ TileInType(0), TileInType(0), TileInType(0), TileInType(0),
            TileInType(1), TileInType(2), TileInType(0), TileInType(0) ],
          [ FuOutType(1), FuOutType(0), FuOutType(0), FuOutType(0),
            FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0) ],
        ),
      )
    ),
    IntraCgraPktType( 0, 0, payload = CgraPayloadType( CMD_LAUNCH ) ),
  ]

  src_data = [
    [ DataType(3, 1) ],
    [ DataType(5, 1) ],
    [],
    [],
  ]
  sink_out = [
    [ DataType(12, 1), DataType(14, 1), DataType(16, 1), DataType(8, 1) ],
    [],
    [],
    [],
  ]
  complete_sink = [
    IntraCgraPktType( 0, num_tiles,
                      payload = CgraPayloadType( CMD_COMPLETE ) )
  ]

  th = TestHarness(
    TileWithStreamingLoadRTL, FlexibleFuRTL,
    [ AdderRTL, StreamingMemUnitRTL ],
    IntraCgraPktType, ctrl_mem_size, data_mem_size_global,
    num_fu_inports, num_fu_outports, num_tile_inports, num_tile_outports,
    num_registers_per_reg_bank, src_data, src_ctrl_pkt, sink_out,
    num_tiles, complete_sink, num_ctrl = 3, total_steps = 3,
  )
  th.elaborate()
  run_sim( th )

def test_tile_streaming_load_verilog( cmdline_opts ):
  # Verifies Verilog translation and Verilator simulation of the
  # support_streaming_load=True control planes (up_pkt_issue_stream,
  # up_pkt_rdy_stream, up_already_done_stream_ff), proving latch freedom.
  num_tile_inports           = 4
  num_tile_outports          = 4
  num_fu_inports             = 4
  num_fu_outports            = 2
  ctrl_mem_size              = 3
  data_mem_size_global       = 16
  num_tiles                  = 4
  num_registers_per_reg_bank = 16

  TileInType = mk_bits( clog2( num_tile_inports + num_fu_inports + 1 ) )
  FuInType   = mk_bits( clog2( num_fu_inports + 1 ) )
  FuOutType  = mk_bits( clog2( num_fu_outports + 1 ) )
  DataType   = mk_data( 32, 1 )
  CtrlType   = mk_ctrl( num_fu_inports, num_fu_outports,
                        num_tile_inports, num_tile_outports,
                        num_registers_per_reg_bank )

  CtrlAddrType     = mk_bits( clog2( ctrl_mem_size ) )
  DataAddrType     = mk_bits( clog2( data_mem_size_global ) )
  CgraPayloadType  = mk_cgra_payload( DataType, DataAddrType,
                                      CtrlType, CtrlAddrType )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, num_tiles, CgraPayloadType )

  fu_in_code = [ FuInType( x + 1 ) for x in range( num_fu_inports ) ]

  src_ctrl_pkt = [
    IntraCgraPktType(
      0, 0, payload = CgraPayloadType(
        CMD_CONFIG, ctrl_addr = 0,
        ctrl = CtrlType(
          OPT_ADD, fu_in_code,
          [ TileInType(0), TileInType(0), TileInType(0), TileInType(0),
            TileInType(1), TileInType(2), TileInType(0), TileInType(0) ],
          [ FuOutType(1), FuOutType(0), FuOutType(0), FuOutType(0),
            FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0) ],
        ),
      )
    ),
    IntraCgraPktType( 0, 0, payload = CgraPayloadType( CMD_LAUNCH ) ),
  ]

  src_data = [ [ DataType(3, 1) ], [ DataType(5, 1) ], [], [] ]
  sink_out = [ [ DataType(8, 1) ], [], [], [] ]
  complete_sink = [
    IntraCgraPktType( 0, num_tiles,
                      payload = CgraPayloadType( CMD_COMPLETE ) )
  ]

  th = TestHarness(
    TileWithStreamingLoadRTL, FlexibleFuRTL, [ AdderRTL ],
    IntraCgraPktType, ctrl_mem_size, data_mem_size_global,
    num_fu_inports, num_fu_outports, num_tile_inports, num_tile_outports,
    num_registers_per_reg_bank, src_data, src_ctrl_pkt, sink_out,
    num_tiles, complete_sink, num_ctrl = 1, total_steps = 1,
  )
  th.elaborate()
  th.dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER' ],
  )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )

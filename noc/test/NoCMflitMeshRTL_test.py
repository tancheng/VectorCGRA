"""
==========================================================================
NoCMflitMeshRTL_test.py
==========================================================================
Unit, VC-isolation, end-to-end multi-CGRA, and synthesis-translation
tests for NoCMflitMeshRTL (#59).

Author : Cheng Tan, Yanghui Ou
  Date : Jan 1, 2027
"""

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import (
  VerilogTranslationPass,
  VerilogVerilatorImportPass,
)
from pymtl3.stdlib.stream import SinkRTL as StreamSinkRTL
from pymtl3.stdlib.stream import SourceRTL as StreamSrcRTL
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from pymtl3_net.ocnlib.ifcs.positions import mk_mesh_pos

from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...lib.cmd_type import *
from ...lib.messages import *
from ...lib.opt_type import *
from ...lib.util.common import (
  NOC_NUM_VCS,
  kVcCtrl,
  kVcReq,
  kVcResp,
)
from ...multi_cgra.MeshMultiCgraRTL import MeshMultiCgraRTL
from ..NoCMflitMeshRTL import NoCMflitMeshRTL, mk_mflit_header

kVlWnoList = [
  'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER',
]


#-------------------------------------------------------------------------
# Helper: shared InterCgraPktType factory (matches vc_deadlock_test)
#-------------------------------------------------------------------------

def mk_test_pkt_types( ncols = 2, nrows = 2, num_tiles = 4,
                       num_rd_tiles = 3, data_mem_size_per_bank = 16,
                       ctrl_mem_size = 4 ):
  num_cgras            = ncols * nrows
  data_mem_size_global = data_mem_size_per_bank * num_cgras
  DataType             = mk_data( 32, 1 )
  AddrType             = mk_bits( clog2( data_mem_size_global ) )
  CtrlType             = mk_ctrl( 4, 2, 4, 4, 8 )
  CtrlAddrType         = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType      = mk_cgra_payload(
    DataType, AddrType, CtrlType, CtrlAddrType
  )
  IntraCgraPktType     = mk_intra_cgra_pkt(
    ncols, nrows, num_tiles, CgraPayloadType
  )
  InterCgraPktType     = mk_inter_cgra_pkt(
    ncols, nrows, num_tiles, num_rd_tiles, CgraPayloadType
  )
  return (
    DataType, AddrType, CtrlType, CgraPayloadType,
    IntraCgraPktType, InterCgraPktType, data_mem_size_global,
  )


def run_bounded_sim( model, max_cycles = 500 ):
  model.apply( DefaultPassGroup() )
  model.sim_reset()
  cycles = 0
  while not model.done() and cycles < max_cycles:
    model.sim_tick()
    cycles += 1
  return model.done(), cycles


#-------------------------------------------------------------------------
# Test 1: Header bitwidth and plen capacity
#-------------------------------------------------------------------------

@pytest.mark.parametrize( 'ncols, nrows, flit_width', [
  ( 1, 1, 32 ),
  ( 1, 1, 64 ),
  ( 2, 1, 32 ),
  ( 2, 2, 32 ),
  ( 2, 2, 64 ),
  ( 4, 4, 32 ),
  ( 4, 4, 64 ),
])
def test_mflit_header_packing( ncols, nrows, flit_width ):
  _, _, _, _, _, InterCgraPktType, _ = mk_test_pkt_types(
    ncols = ncols, nrows = nrows
  )
  Hdr = mk_mflit_header( ncols, nrows, flit_width, InterCgraPktType.nbits )
  assert Hdr.nbits == flit_width
  max_nbody = ( InterCgraPktType.nbits + flit_width - 1 ) // flit_width
  plen_nbits = Hdr.__bitstruct_fields__['plen'].nbits
  assert ( 1 << plen_nbits ) - 1 >= max_nbody


#-------------------------------------------------------------------------
# Test 2: Full-packet roundtrip across topologies, flit widths, VCs, lat
#-------------------------------------------------------------------------

class MflitRoundtripHarness( Component ):

  def construct( s, PktType, ncols, nrows, vc, credit_line,
                 flit_width, chl_lat, src_pkts, sink_pkts,
                 sink_interval = 0 ):
    nterminals = ncols * nrows
    MeshPos    = mk_mesh_pos( ncols, nrows )

    s.src = [
      [ StreamSrcRTL( PktType, src_pkts[t][v] ) for v in range( vc ) ]
      for t in range( nterminals )
    ]
    s.dut = NoCMflitMeshRTL(
      PktType, MeshPos, ncols, nrows,
      vc = vc, credit_line = credit_line,
      flit_width = flit_width, chl_lat = chl_lat,
    )
    s.sink = [
      [
        StreamSinkRTL( PktType, sink_pkts[t][v],
                       interval_delay = sink_interval )
        for v in range( vc )
      ]
      for t in range( nterminals )
    ]

    for t in range( nterminals ):
      for v in range( vc ):
        s.src[t][v].send //= s.dut.recv[t][v]
        s.dut.send[t][v] //= s.sink[t][v].recv

  def done( s ):
    return (
      all( m.done() for row in s.src  for m in row ) and
      all( m.done() for row in s.sink for m in row )
    )

  def line_trace( s ):
    return s.dut.line_trace()


@pytest.mark.parametrize(
  'ncols, nrows, flit_width, vc, chl_lat, credit_line, sink_interval',
  [
    ( 1, 1, 64, 3, 0, 2, 0 ),
    ( 2, 1, 32, 3, 0, 2, 0 ),
    ( 2, 2, 64, 3, 0, 2, 0 ),
    ( 2, 2, 32, 3, 0, 2, 0 ),
    ( 2, 2, 64, 3, 1, 4, 2 ),
    ( 2, 2, 64, 1, 0, 2, 0 ),
    ( 2, 2, 64, 2, 0, 2, 0 ),
  ],
)
def test_mflit_mesh_roundtrip(
  cmdline_opts, ncols, nrows, flit_width, vc, chl_lat, credit_line,
  sink_interval,
):
  (
    DataType, _, CtrlType, CgraPayloadType, _, InterCgraPktType, _,
  ) = mk_test_pkt_types( ncols = ncols, nrows = nrows )

  nterminals = ncols * nrows
  src_pkts   = [ [ [] for _ in range( vc ) ] for _ in range( nterminals ) ]
  sink_pkts  = [ [ [] for _ in range( vc ) ] for _ in range( nterminals ) ]

  # Deterministic all-to-all permutation (shifted by v+1 mod nterminals)
  # so every terminal sends and receives distinct payloads on every VC,
  # including self-loopback on 1x1 and cross-diagonal hops on 2x2.
  for v in range( vc ):
    for src_id in range( nterminals ):
      dst_id = ( src_id + v + 1 ) % nterminals
      src_x, src_y = src_id % ncols, src_id // ncols
      dst_x, dst_y = dst_id % ncols, dst_id // ncols
      for k in range( 3 ):
        val = ( ( v + 1 ) << 24 ) | ( src_id << 16 ) | ( dst_id << 8 ) | k
        pkt = InterCgraPktType(
          src_id, dst_id, src_x, src_y, dst_x, dst_y,
          k % 4, ( k + 1 ) % 4, k % 3, ( 0x50 + k ) & 0xFF, v,
          CgraPayloadType(
            CMD_LOAD_RESPONSE if v == kVcResp else CMD_STORE_REQUEST,
            DataType( val, 1 ),
            ( dst_id * 16 + k ) & 0x3F,
            CtrlType( OPT_ADD if k % 2 == 0 else OPT_SUB ),
            k % 4,
            k % 2,
          ),
        )
        src_pkts[src_id][v].append( pkt )
        sink_pkts[dst_id][v].append( pkt )

  th = MflitRoundtripHarness(
    InterCgraPktType, ncols, nrows, vc, credit_line,
    flit_width, chl_lat, src_pkts, sink_pkts,
    sink_interval = sink_interval,
  )
  th.elaborate()
  th.dut.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, kVlWnoList )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  finished, cycles = run_bounded_sim( th, max_cycles = 800 )
  assert finished, (
    f"NoCMflitMeshRTL ({ncols}x{nrows}, w={flit_width}, vc={vc}, "
    f"lat={chl_lat}, credit={credit_line}) timed out after {cycles} cycles"
  )


#-------------------------------------------------------------------------
# Test 3: Per-VC isolation under permanently backpressured VC1
#-------------------------------------------------------------------------

class MflitVcIsolationHarness( Component ):

  def construct( s, flit_width = 64 ):
    ncols, nrows = 2, 2
    (
      DataType, _, _, CgraPayloadType, _, InterCgraPktType, _,
    ) = mk_test_pkt_types( ncols = ncols, nrows = nrows )
    MeshPos = mk_mesh_pos( ncols, nrows )

    s.dut = NoCMflitMeshRTL(
      InterCgraPktType, MeshPos, ncols, nrows,
      vc = NOC_NUM_VCS, credit_line = 2, flit_width = flit_width,
    )

    # Flood VC1 from node 0 -> node 3 while node 3's VC1 sink is stalled.
    req_pkts = [
      InterCgraPktType(
        0, 3, 0, 0, 1, 1, 0, 0, 0, k, kVcReq,
        CgraPayloadType(
          CMD_LOAD_REQUEST, DataType( 0x100 + k, 1 ), 48 + k, 0, 0, 0
        ),
      )
      for k in range( 8 )
    ]
    # After VC1 fills, send packets on VC0 (0 -> 3) and VC2 (3 -> 0).
    ctrl_pkts = [
      InterCgraPktType(
        0, 3, 0, 0, 1, 1, 0, k, 0, 0xA0 + k, kVcCtrl,
        CgraPayloadType(
          CMD_LAUNCH, DataType( 0x200 + k, 1 ), 0, 0, 0, 0
        ),
      )
      for k in range( 4 )
    ]
    resp_pkts = [
      InterCgraPktType(
        3, 0, 1, 1, 0, 0, 0, k, 0, 0xB0 + k, kVcResp,
        CgraPayloadType(
          CMD_LOAD_RESPONSE, DataType( 0x300 + k, 1 ), k, 0, 0, 0
        ),
      )
      for k in range( 4 )
    ]

    s.req_src  = StreamSrcRTL( InterCgraPktType, req_pkts )
    s.ctrl_src = StreamSrcRTL( InterCgraPktType, ctrl_pkts, initial_delay = 20 )
    s.ctrl_snk = StreamSinkRTL( InterCgraPktType, ctrl_pkts )
    s.resp_src = StreamSrcRTL( InterCgraPktType, resp_pkts, initial_delay = 20 )
    s.resp_snk = StreamSinkRTL( InterCgraPktType, resp_pkts )

    s.req_src.send  //= s.dut.recv[0][kVcReq]
    s.ctrl_src.send //= s.dut.recv[0][kVcCtrl]
    s.dut.send[3][kVcCtrl] //= s.ctrl_snk.recv
    s.resp_src.send //= s.dut.recv[3][kVcResp]
    s.dut.send[0][kVcResp] //= s.resp_snk.recv

    # Permanently backpressure VC1 sink on node 3!
    s.dut.send[3][kVcReq].rdy //= 0

    # Tie off all other unused ports.
    used_recv = { ( 0, kVcReq ), ( 0, kVcCtrl ), ( 3, kVcResp ) }
    used_send = { ( 3, kVcReq ), ( 3, kVcCtrl ), ( 0, kVcResp ) }
    for t in range( ncols * nrows ):
      for v in range( NOC_NUM_VCS ):
        if ( t, v ) not in used_recv:
          s.dut.recv[t][v].val //= 0
          s.dut.recv[t][v].msg //= InterCgraPktType()
        if ( t, v ) not in used_send:
          s.dut.send[t][v].rdy //= 1

  def done( s ):
    return (
      s.ctrl_src.done() and s.ctrl_snk.done() and
      s.resp_src.done() and s.resp_snk.done()
    )

  def line_trace( s ):
    return s.dut.line_trace()


@pytest.mark.parametrize( 'flit_width', [ 32, 64 ] )
def test_mflit_mesh_vc_isolation( cmdline_opts, flit_width ):
  th = MflitVcIsolationHarness( flit_width = flit_width )
  th.elaborate()
  th.dut.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, kVlWnoList )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  finished, cycles = run_bounded_sim( th, max_cycles = 400 )
  assert finished, (
    f"NoCMflitMeshRTL (w={flit_width}) VC0/VC2 blocked by stalled VC1 "
    f"after {cycles} cycles"
  )


#-------------------------------------------------------------------------
# Test 4: End-to-end MeshMultiCgraRTL with noc_flit_width enabled
#-------------------------------------------------------------------------

class MflitMultiCgraE2EHarness( Component ):

  def construct( s, flit_width = 64 ):
    cgra_rows, cgra_columns = 1, 2
    tile_rows, tile_columns = 2, 2
    num_tiles               = tile_rows * tile_columns
    ctrl_mem_size           = 4
    data_mem_size_per_bank  = 16
    num_banks_per_cgra      = 1
    data_mem_size_global    = (
      data_mem_size_per_bank * num_banks_per_cgra * ( cgra_rows * cgra_columns )
    )
    DataType        = mk_data( 32, 1 )
    AddrType        = mk_bits( clog2( data_mem_size_global ) )
    CtrlType        = mk_ctrl( 4, 2, 4, 4, 8 )
    CtrlAddrType    = mk_bits( clog2( ctrl_mem_size ) )
    CgraPayloadType = mk_cgra_payload(
      DataType, AddrType, CtrlType, CtrlAddrType
    )
    IntraCgraPktType = mk_intra_cgra_pkt(
      cgra_columns, cgra_rows, num_tiles, CgraPayloadType
    )

    # Slot 0 = dedicated host bridge, Slot 1 = CGRA (owns [16, 31]).
    controller2addr_map = { 1: [ 16, 31 ] }

    # Store 3 words into CGRA 1's SPM via multi-flit mesh, then read back.
    req_pkts = [
      IntraCgraPktType(
        num_tiles, 0, 0, 1, 0, 0, 1, 0, 0, 0,
        CgraPayloadType(
          CMD_STORE_REQUEST, DataType( 0xCAFE0000 + k, 1 ), 16 + k, 0, 0, 0
        ),
      )
      for k in range( 3 )
    ] + [
      IntraCgraPktType(
        num_tiles, 0, 0, 1, 0, 0, 1, 0, 0, 0,
        CgraPayloadType(
          CMD_LOAD_REQUEST, DataType( 0, 1 ), 16 + k, 0, 0, 0
        ),
      )
      for k in range( 3 )
    ]
    exp_resp = [
      IntraCgraPktType(
        0, num_tiles, 1, 0, 1, 0, 0, 0, 0, 0,
        CgraPayloadType(
          CMD_LOAD_RESPONSE, DataType( 0xCAFE0000 + k, 1 ), 16 + k, 0, 0, 0
        ),
      )
      for k in range( 3 )
    ]

    s.src  = StreamSrcRTL( IntraCgraPktType, req_pkts )
    s.sink = StreamSinkRTL( IntraCgraPktType, exp_resp )
    s.dut  = MeshMultiCgraRTL(
      CgraPayloadType,
      cgra_rows, cgra_columns,
      tile_rows, tile_columns,
      ctrl_mem_size, data_mem_size_global,
      data_mem_size_per_bank, num_banks_per_cgra,
      num_registers_per_reg_bank = 8,
      num_ctrl                   = 4,
      total_steps                = 4,
      mem_access_is_combinational = False,
      FunctionUnit               = FlexibleFuRTL,
      FuList                     = [ AdderRTL, MemUnitRTL ],
      per_cgra_topology          = 'Mesh',
      controller2addr_map        = controller2addr_map,
      use_vc_mesh                = True,
      num_noc_vcs                = NOC_NUM_VCS,
      noc_credit_line            = 2,
      noc_chl_lat                = 0,
      noc_flit_width             = flit_width,
      host_node_ids              = [ 0 ],
    )

    s.src.send               //= s.dut.recv_from_cpu_pkt
    s.dut.send_to_cpu_pkt    //= s.sink.recv

  def done( s ):
    return s.src.done() and s.sink.done()

  def line_trace( s ):
    return s.dut.line_trace()


@pytest.mark.parametrize( 'flit_width', [ 32, 64 ] )
def test_mflit_mesh_e2e_multi_cgra( cmdline_opts, flit_width ):
  th = MflitMultiCgraE2EHarness( flit_width = flit_width )
  th.elaborate()
  th.dut.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, kVlWnoList )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  finished, cycles = run_bounded_sim( th, max_cycles = 400 )
  assert finished, (
    f"MeshMultiCgraRTL (noc_flit_width={flit_width}) failed E2E SPM "
    f"store/load after {cycles} cycles"
  )


#-------------------------------------------------------------------------
# Test 5: Explicit Verilog translation for yosys-slang synthesis smoke test
#-------------------------------------------------------------------------

def test_mflit_mesh_synth_translation( cmdline_opts ):
  _, _, _, _, _, InterCgraPktType, _ = mk_test_pkt_types(
    ncols = 2, nrows = 2, num_tiles = 4, num_rd_tiles = 3
  )
  MeshPos = mk_mesh_pos( 2, 2 )

  dut = NoCMflitMeshRTL(
    InterCgraPktType, MeshPos, ncols = 2, nrows = 2,
    vc = NOC_NUM_VCS, credit_line = 2, flit_width = 64,
  )
  dut.elaborate()
  dut.set_metadata( VerilogTranslationPass.enable, True )
  dut.set_metadata(
    VerilogTranslationPass.explicit_module_name,
    'NoCMflitMeshRTL__synth',
  )
  dut.set_metadata(
    VerilogTranslationPass.explicit_file_name,
    'NoCMflitMeshRTL__synth__pickled.v',
  )
  dut.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, kVlWnoList )
  dut.apply( VerilogTranslationPass() )

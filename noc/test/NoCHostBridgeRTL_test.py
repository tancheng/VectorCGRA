"""
==========================================================================
NoCHostBridgeRTL_test.py
==========================================================================
Unit and end-to-end tests for ESP-style dedicated host-bridge nodes
(NoCHostBridgeRTL) and per-VC terminal taps (NoCHostTapRTL):
  1. NoCHostBridgeRTL outbound class split, LUT header encode, strict
     Resp > Ctrl ingress priority, opaque preservation, and stray drain
     across num_noc_vcs in (1, 2, 3)
  2. NoCHostTapRTL routing in standalone (2x2, has_mesh=False) and
     co-located slot-0 (3x3, has_mesh=True) modes across 1/2/3 VCs
  3. NoCHostTapRTL strict 3-VC isolation under permanent Req VC stall
  4. MeshMultiCgraRTL with dedicated host router slot (host_node_ids=[0])
  5. MeshMultiCgraRTL with multiple hosts (host_node_ids=[0, 3]) routing
     CMD_COMPLETE and CMD_LOAD_RESPONSE back to each originating host
  6. MeshMultiCgraTemplateRTL with dedicated host slot (host_node_ids=[0])
  7. Remote per-CGRA DMA (MVIN + NoC readback + MVOUT + CMD_DMA_DONE)
     driven across MeshNetworkCreditRTL from a dedicated host bridge

Author : Yanghui Ou
  Date : Dec 25, 2026
"""

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogVerilatorImportPass
from pymtl3.stdlib.stream import SinkRTL as StreamSinkRTL
from pymtl3.stdlib.stream import SourceRTL as StreamSrcRTL
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from pymtl3_net.meshnet import MeshNetworkCreditRTL
from pymtl3_net.ocnlib.ifcs.positions import mk_mesh_pos

from ..NoCHostBridgeRTL import NoCHostBridgeRTL
from ..NoCHostTapRTL import NoCHostTapRTL
from ...cgra.IntegratedCgraWithDmaRTL import IntegratedCgraWithDmaRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.single.RetRTL import RetRTL
from ...lib.cmd_type import (
  CMD_COMPLETE,
  CMD_CONFIG,
  CMD_CONFIG_COUNT_PER_ITER,
  CMD_CONFIG_TOTAL_CTRL_COUNT,
  CMD_DMA_CONFIG_BYTES,
  CMD_DMA_CONFIG_DRAM_ADDR_HI,
  CMD_DMA_CONFIG_DRAM_ADDR_LO,
  CMD_DMA_CONFIG_SPM_ADDR,
  CMD_DMA_CONFIG_TAG,
  CMD_DMA_DONE,
  CMD_DMA_MVIN,
  CMD_DMA_MVOUT,
  CMD_GLOBAL_REDUCE_ADD_RESPONSE,
  CMD_LAUNCH,
  CMD_LOAD_REQUEST,
  CMD_LOAD_RESPONSE,
  CMD_STORE_REQUEST,
)
from ...lib.messages import (
  mk_cgra_payload,
  mk_ctrl,
  mk_data,
  mk_dma_dram_wr_req,
  mk_inter_cgra_pkt,
  mk_intra_cgra_pkt,
)
from ...lib.opt_type import OPT_NAH
from ...lib.util.cgra.DataSPM import DataSPM
from ...lib.util.cgra.Tile import Tile
from ...lib.util.cgra.cgra_helper import configure_boundary_ports, get_links
from ...lib.util.common import (
  MESH,
  NOC_NUM_VCS,
  kVcCtrl,
  kVcReq,
  kVcResp,
  noc_vc_of_class,
)
from ...multi_cgra.MeshMultiCgraRTL import MeshMultiCgraRTL
from ...multi_cgra.MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL


#-------------------------------------------------------------------------
# Shared type builder and simulation runner
#-------------------------------------------------------------------------

def mk_host_types( ncols = 2, nrows = 2, num_tiles = 4,
                   num_rd_tiles = 3, data_mem_size_global = 64,
                   ctrl_mem_size = 4, num_reg = 8 ):
  DataType        = mk_data( 32, 1 )
  AddrType        = mk_bits( clog2( data_mem_size_global ) )
  CtrlType        = mk_ctrl( 4, 2, 8, 8, num_reg )
  CtrlAddrType    = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType = mk_cgra_payload(
    DataType, AddrType, CtrlType, CtrlAddrType
  )
  IntraCgraPktType = mk_intra_cgra_pkt(
    ncols, nrows, num_tiles, CgraPayloadType
  )
  InterCgraPktType = mk_inter_cgra_pkt(
    ncols, nrows, num_tiles, num_rd_tiles, CgraPayloadType
  )
  idTo2d_map = {
    r * ncols + c: ( c, r )
    for r in range( nrows )
    for c in range( ncols )
  }
  return (
    DataType, AddrType, CtrlType, CgraPayloadType,
    IntraCgraPktType, InterCgraPktType, idTo2d_map,
  )


def run_sim( th, max_cycles = 120 ):
  th.apply( DefaultPassGroup() )
  th.sim_reset()
  ncycles = 0
  while not th.done() and ncycles < max_cycles:
    th.sim_tick()
    ncycles += 1
  assert ncycles < max_cycles, f'Timed out after {max_cycles} cycles'
  th.sim_tick()
  th.sim_tick()


def _vl_wno():
  return [ 'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER' ]


#-------------------------------------------------------------------------
# Test 1: NoCHostBridgeRTL egress split, Resp > Ctrl priority, stray drain
#-------------------------------------------------------------------------

class HostBridgeHarness( Component ):

  def construct( s, IntraPkt, InterPkt, nrows, ncols, num_tiles,
                 controller2addr_map, idTo2d_map, node_id, num_noc_vcs,
                 cpu_in, noc_in_per_vc, exp_noc_out_per_vc, exp_cpu_out ):
    s.dut = NoCHostBridgeRTL(
      InterPkt, nrows, ncols, num_tiles,
      controller2addr_map, idTo2d_map,
      num_noc_vcs = num_noc_vcs,
    )
    s.dut.node_id //= node_id

    s.src_cpu = StreamSrcRTL( IntraPkt, cpu_in )
    s.snk_cpu = StreamSinkRTL( IntraPkt, exp_cpu_out )
    s.src_noc = [
      StreamSrcRTL( InterPkt, noc_in_per_vc[v] )
      for v in range( num_noc_vcs )
    ]
    s.snk_noc = [
      StreamSinkRTL( InterPkt, exp_noc_out_per_vc[v] )
      for v in range( num_noc_vcs )
    ]

    s.src_cpu.send        //= s.dut.recv_from_cpu_pkt
    s.dut.send_to_cpu_pkt //= s.snk_cpu.recv

    if num_noc_vcs == 1:
      s.src_noc[0].send            //= s.dut.recv_from_inter_cgra_noc
      s.dut.send_to_inter_cgra_noc //= s.snk_noc[0].recv
    else:
      for v in range( num_noc_vcs ):
        s.src_noc[v].send               //= s.dut.recv_from_inter_cgra_noc[v]
        s.dut.send_to_inter_cgra_noc[v] //= s.snk_noc[v].recv

  def done( s ):
    return (
      s.src_cpu.done() and s.snk_cpu.done() and
      all( src.done() for src in s.src_noc ) and
      all( snk.done() for snk in s.snk_noc )
    )

  def line_trace( s ):
    return s.dut.line_trace()


@pytest.mark.parametrize( 'num_noc_vcs', [ 1, 2, 3 ] )
def test_host_bridge_egress_ingress_and_drain( cmdline_opts, num_noc_vcs ):
  nrows, ncols, num_tiles = 2, 2, 4
  (
    DataType, _, _, Payload, IntraPkt, InterPkt, idTo2d_map,
  ) = mk_host_types( ncols = ncols, nrows = nrows, num_tiles = num_tiles )
  # Dedicated host at node 3; CGRAs occupy nodes 0, 1, 2.
  addr_map = { 0: [ 0, 15 ], 1: [ 16, 31 ], 2: [ 32, 47 ] }
  node_id  = 3

  kCtrl = noc_vc_of_class( kVcCtrl, num_noc_vcs )
  kReq  = noc_vc_of_class( kVcReq,  num_noc_vcs )
  kResp = noc_vc_of_class( kVcResp, num_noc_vcs )

  cpu_in = [
    IntraPkt( 0, 1, 0, 1, 0, 0, 0, 0, 0, 0,
              Payload( CMD_CONFIG, data = DataType( 11, 1 ) ) ),
    IntraPkt( 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
              Payload( CMD_STORE_REQUEST, data = DataType( 22, 1 ),
                       data_addr = 18 ) ),
    IntraPkt( 0, 0, 0, 0, 0, 0, 0, 0, 7, 0,
              Payload( CMD_LOAD_REQUEST, data = DataType( 0, 1 ),
                       data_addr = 35 ) ),
    IntraPkt( 0, 0, 0, 2, 0, 0, 0, 0, 0, 0,
              Payload( CMD_DMA_MVIN ) ),
  ]

  exp_cfg = InterPkt(
    3, 1, 1, 1, 1, 0, num_tiles, 1, 0, 0, 0,
    Payload( CMD_CONFIG, data = DataType( 11, 1 ) ),
  )
  exp_st = InterPkt(
    3, 1, 1, 1, 1, 0, num_tiles, 0, 0, 0, 0,
    Payload( CMD_STORE_REQUEST, data = DataType( 22, 1 ), data_addr = 18 ),
  )
  exp_ld = InterPkt(
    3, 2, 1, 1, 0, 1, num_tiles, 0, 0, 7, 0,
    Payload( CMD_LOAD_REQUEST, data = DataType( 0, 1 ), data_addr = 35 ),
  )
  exp_dma = InterPkt(
    3, 2, 1, 1, 0, 1, num_tiles, 0, 0, 0, 0,
    Payload( CMD_DMA_MVIN ),
  )

  exp_noc = [ [] for _ in range( num_noc_vcs ) ]
  exp_noc[kCtrl].append( exp_cfg )
  exp_noc[kReq].append( exp_st )
  exp_noc[kReq].append( exp_ld )
  exp_noc[kCtrl].append( exp_dma )

  # Ingress: stray packets drain cleanly; simultaneous Resp beats Ctrl;
  # opaque is preserved on CMD_DMA_DONE and CMD_LOAD_RESPONSE.
  stray_req  = InterPkt(
    1, 3, 1, 0, 1, 1, 0, 0, 0, 0, 0,
    Payload( CMD_STORE_REQUEST, data = DataType( 99, 1 ), data_addr = 0 ),
  )
  stray_ctrl = InterPkt(
    1, 3, 1, 0, 1, 1, 0, 0, 0, 0, 0,
    Payload( CMD_CONFIG, data = DataType( 99, 1 ) ),
  )
  stray_resp = InterPkt(
    1, 3, 1, 0, 1, 1, 0, 0, 0, 0, 0,
    Payload( CMD_GLOBAL_REDUCE_ADD_RESPONSE, data = DataType( 99, 1 ) ),
  )
  in_comp = InterPkt(
    1, 3, 1, 0, 1, 1, 2, num_tiles, 0, 0, 0,
    Payload( CMD_COMPLETE, data = DataType( 51, 1 ) ),
  )
  in_ld_resp = InterPkt(
    2, 3, 0, 1, 1, 1, 0, num_tiles, 0, 7, 0,
    Payload( CMD_LOAD_RESPONSE, data = DataType( 62, 1 ), data_addr = 35 ),
  )
  in_dma_done = InterPkt(
    2, 3, 0, 1, 1, 1, num_tiles, num_tiles, 0, 6, 0,
    Payload( CMD_DMA_DONE, data = DataType( 6, 1 ) ),
  )

  noc_in = [ [] for _ in range( num_noc_vcs ) ]
  if num_noc_vcs == 1:
    noc_in[0] = [
      stray_req, stray_ctrl, stray_resp, in_ld_resp, in_dma_done, in_comp,
    ]
  elif num_noc_vcs == 2:
    noc_in[0] = [ stray_req, stray_ctrl, in_comp ]
    noc_in[1] = [ stray_resp, in_ld_resp, in_dma_done ]
  else:
    noc_in[kVcCtrl] = [ stray_ctrl, in_comp ]
    noc_in[kVcReq]  = [ stray_req ]
    noc_in[kVcResp] = [ stray_resp, in_ld_resp, in_dma_done ]

  exp_cpu = [
    IntraPkt( 0, num_tiles, 2, 3, 0, 1, 1, 1, 7, 0,
              Payload( CMD_LOAD_RESPONSE, data = DataType( 62, 1 ),
                       data_addr = 35 ) ),
    IntraPkt( num_tiles, num_tiles, 2, 3, 0, 1, 1, 1, 6, 0,
              Payload( CMD_DMA_DONE, data = DataType( 6, 1 ) ) ),
    IntraPkt( 2, num_tiles, 1, 3, 1, 0, 1, 1, 0, 0,
              Payload( CMD_COMPLETE, data = DataType( 51, 1 ) ) ),
  ]

  th = HostBridgeHarness(
    IntraPkt, InterPkt, nrows, ncols, num_tiles,
    addr_map, idTo2d_map, node_id, num_noc_vcs,
    cpu_in, noc_in, exp_noc, exp_cpu,
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Test 2: NoCHostTapRTL routing (has_mesh=False & has_mesh=True, 1/2/3 VC)
#-------------------------------------------------------------------------

class HostTapHarness( Component ):

  def construct( s, InterPkt, nrows, ncols, num_tiles, num_noc_vcs,
                 has_mesh, host_in, cgra_in, mesh_in,
                 exp_host_out, exp_cgra_out, exp_mesh_out ):
    s.has_mesh = has_mesh
    s.dut      = NoCHostTapRTL(
      InterPkt, num_tiles, nrows, ncols,
      num_noc_vcs = num_noc_vcs, has_mesh = has_mesh,
    )
    if has_mesh:
      s.dut.tap_node_id //= 0

    s.src_h = [ StreamSrcRTL( InterPkt, host_in[v] )
                for v in range( num_noc_vcs ) ]
    s.src_c = [ StreamSrcRTL( InterPkt, cgra_in[v] )
                for v in range( num_noc_vcs ) ]
    s.snk_h = [ StreamSinkRTL( InterPkt, exp_host_out[v] )
                for v in range( num_noc_vcs ) ]
    s.snk_c = [ StreamSinkRTL( InterPkt, exp_cgra_out[v] )
                for v in range( num_noc_vcs ) ]

    if has_mesh:
      s.src_m = [ StreamSrcRTL( InterPkt, mesh_in[v] )
                  for v in range( num_noc_vcs ) ]
      s.snk_m = [ StreamSinkRTL( InterPkt, exp_mesh_out[v] )
                  for v in range( num_noc_vcs ) ]

    if num_noc_vcs == 1:
      s.src_h[0].send        //= s.dut.recv_from_host
      s.dut.send_to_host     //= s.snk_h[0].recv
      s.src_c[0].send        //= s.dut.recv_from_cgra
      s.dut.send_to_cgra     //= s.snk_c[0].recv
      if has_mesh:
        s.src_m[0].send      //= s.dut.recv_from_mesh
        s.dut.send_to_mesh   //= s.snk_m[0].recv
    else:
      for v in range( num_noc_vcs ):
        s.src_h[v].send        //= s.dut.recv_from_host[v]
        s.dut.send_to_host[v]  //= s.snk_h[v].recv
        s.src_c[v].send        //= s.dut.recv_from_cgra[v]
        s.dut.send_to_cgra[v]  //= s.snk_c[v].recv
        if has_mesh:
          s.src_m[v].send       //= s.dut.recv_from_mesh[v]
          s.dut.send_to_mesh[v] //= s.snk_m[v].recv

  def done( s ):
    ok = (
      all( x.done() for x in s.src_h ) and
      all( x.done() for x in s.src_c ) and
      all( x.done() for x in s.snk_h ) and
      all( x.done() for x in s.snk_c )
    )
    if s.has_mesh:
      ok = (
        ok and
        all( x.done() for x in s.src_m ) and
        all( x.done() for x in s.snk_m )
      )
    return ok

  def line_trace( s ):
    return s.dut.line_trace()


@pytest.mark.parametrize( 'num_noc_vcs', [ 1, 2, 3 ] )
@pytest.mark.parametrize( 'has_mesh', [ False, True ] )
def test_host_tap_routing( cmdline_opts, num_noc_vcs, has_mesh ):
  nrows, ncols, num_tiles = 2, 2, 4
  DataType, _, _, Payload, _, InterPkt, _ = mk_host_types(
    ncols = ncols, nrows = nrows, num_tiles = num_tiles,
  )

  kCtrl = noc_vc_of_class( kVcCtrl, num_noc_vcs )
  kReq  = noc_vc_of_class( kVcReq,  num_noc_vcs )
  kResp = noc_vc_of_class( kVcResp, num_noc_vcs )

  host_in  = [ [] for _ in range( num_noc_vcs ) ]
  cgra_in  = [ [] for _ in range( num_noc_vcs ) ]
  mesh_in  = [ [] for _ in range( num_noc_vcs ) ]
  exp_host = [ [] for _ in range( num_noc_vcs ) ]
  exp_cgra = [ [] for _ in range( num_noc_vcs ) ]
  exp_mesh = [ [] for _ in range( num_noc_vcs ) ]

  h_to_local = InterPkt(
    0, 0, 0, 0, 0, 0, num_tiles, 1, 0, 0, 0,
    Payload( CMD_LAUNCH ),
  )
  c_loopback = InterPkt(
    0, 0, 0, 0, 0, 0, num_tiles, 0, 0, 0, 0,
    Payload( CMD_STORE_REQUEST, data = DataType( 33, 1 ), data_addr = 4 ),
  )
  c_to_host_dma = InterPkt(
    0, 0, 0, 0, 0, 0, num_tiles, num_tiles, 0, 9, 0,
    Payload( CMD_DMA_DONE, data = DataType( 9, 1 ) ),
  )
  c_to_host_ld = InterPkt(
    0, 0, 0, 0, 0, 0, 0, num_tiles, 0, 0, 0,
    Payload( CMD_LOAD_RESPONSE, data = DataType( 44, 1 ), data_addr = 4 ),
  )

  if not has_mesh:
    # Standalone single-CGRA: Host -> CGRA, CGRA loopback -> CGRA,
    # host-bound CGRA completions/responses -> Host.
    host_in[kCtrl].append( h_to_local )
    exp_cgra[kCtrl].append( h_to_local )

    cgra_in[kReq].append( c_loopback )
    exp_cgra[kReq].append( c_loopback )

    cgra_in[kResp].extend( [ c_to_host_dma, c_to_host_ld ] )
    exp_host[kResp].extend( [ c_to_host_dma, c_to_host_ld ] )
  else:
    # Co-located slot-0 mode: test Host->CGRA, Host->Mesh, CGRA->Host,
    # CGRA->Mesh, Mesh->Host, and Mesh->CGRA without colliding outputs.
    h_to_mesh = InterPkt(
      0, 2, 0, 0, 0, 1, num_tiles, 1, 0, 0, 0,
      Payload( CMD_CONFIG, data = DataType( 12, 1 ) ),
    )
    c_to_mesh = InterPkt(
      0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
      Payload( CMD_LOAD_REQUEST, data_addr = 20 ),
    )
    m_to_host = InterPkt(
      2, 0, 0, 1, 0, 0, 1, num_tiles, 0, 0, 0,
      Payload( CMD_COMPLETE, data = DataType( 71, 1 ) ),
    )
    m_to_cgra = InterPkt(
      1, 0, 1, 0, 0, 0, 0, 2, 0, 0, 0,
      Payload( CMD_LOAD_RESPONSE, data = DataType( 82, 1 ), data_addr = 20 ),
    )

    host_in[kCtrl].append( h_to_mesh )
    exp_mesh[kCtrl].append( h_to_mesh )

    cgra_in[kReq].append( c_to_mesh )
    exp_mesh[kReq].append( c_to_mesh )

    mesh_in[kCtrl].append( m_to_host )
    exp_host[kCtrl].append( m_to_host )

    cgra_in[kResp].append( c_to_host_dma )
    exp_host[kResp].append( c_to_host_dma )

    mesh_in[kResp].append( m_to_cgra )
    exp_cgra[kResp].append( m_to_cgra )

    if num_noc_vcs == 3:
      # Exercise Host->CGRA on Ctrl concurrently with Mesh->Host.
      host_in[kVcCtrl].append( h_to_local )
      exp_cgra[kVcCtrl].append( h_to_local )

  th = HostTapHarness(
    InterPkt, nrows, ncols, num_tiles, num_noc_vcs, has_mesh,
    host_in, cgra_in, mesh_in, exp_host, exp_cgra, exp_mesh,
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Test 3: NoCHostTapRTL 3-VC isolation under permanently stalled Req VC
#-------------------------------------------------------------------------

class HostTapVcIsoHarness( Component ):

  def construct( s, InterPkt, nrows, ncols, num_tiles,
                 req_flood, ctrl_pkts, resp_pkts ):
    s.dut = NoCHostTapRTL(
      InterPkt, num_tiles, nrows, ncols,
      num_noc_vcs = NOC_NUM_VCS, has_mesh = True,
    )
    s.dut.tap_node_id //= 0

    s.src_req  = StreamSrcRTL( InterPkt, req_flood )
    s.src_ctrl = StreamSrcRTL( InterPkt, ctrl_pkts, initial_delay = 6 )
    s.src_resp = StreamSrcRTL( InterPkt, resp_pkts, initial_delay = 6 )
    s.snk_ctrl = StreamSinkRTL( InterPkt, ctrl_pkts )
    s.snk_resp = StreamSinkRTL( InterPkt, resp_pkts )

    # Flood VC1 Req (Host -> Mesh) while Mesh VC1 is permanently stalled.
    s.src_req.send                 //= s.dut.recv_from_host[kVcReq]
    s.dut.send_to_mesh[kVcReq].rdy //= 0

    # VC0 Ctrl (Host -> Mesh) and VC2 Resp (Mesh -> Host) flow freely.
    s.src_ctrl.send                 //= s.dut.recv_from_host[kVcCtrl]
    s.dut.send_to_mesh[kVcCtrl]     //= s.snk_ctrl.recv
    s.src_resp.send                 //= s.dut.recv_from_mesh[kVcResp]
    s.dut.send_to_host[kVcResp]     //= s.snk_resp.recv

    # Tie off unused ports.
    for v in range( NOC_NUM_VCS ):
      s.dut.recv_from_cgra[v].val //= 0
      s.dut.recv_from_cgra[v].msg //= InterPkt()
      s.dut.send_to_cgra[v].rdy   //= 1
    s.dut.recv_from_host[kVcResp].val //= 0
    s.dut.recv_from_host[kVcResp].msg //= InterPkt()
    s.dut.send_to_host[kVcCtrl].rdy   //= 1
    s.dut.send_to_host[kVcReq].rdy    //= 1
    s.dut.recv_from_mesh[kVcCtrl].val //= 0
    s.dut.recv_from_mesh[kVcCtrl].msg //= InterPkt()
    s.dut.recv_from_mesh[kVcReq].val  //= 0
    s.dut.recv_from_mesh[kVcReq].msg  //= InterPkt()
    s.dut.send_to_mesh[kVcResp].rdy   //= 1

  def done( s ):
    return (
      s.src_ctrl.done() and s.snk_ctrl.done() and
      s.src_resp.done() and s.snk_resp.done()
    )

  def line_trace( s ):
    return s.dut.line_trace()


def test_host_tap_3vc_isolation_under_stalled_req( cmdline_opts ):
  nrows, ncols, num_tiles = 2, 2, 4
  DataType, _, _, Payload, _, InterPkt, _ = mk_host_types(
    ncols = ncols, nrows = nrows, num_tiles = num_tiles,
  )
  req_flood = [
    InterPkt( 0, 2, 0, 0, 0, 1, num_tiles, 0, 0, 0, 0,
              Payload( CMD_STORE_REQUEST, data = DataType( k, 1 ),
                       data_addr = 32 + k ) )
    for k in range( 6 )
  ]
  ctrl_pkts = [
    InterPkt( 0, 2, 0, 0, 0, 1, num_tiles, k, 0, 0, 0,
              Payload( CMD_LAUNCH, data = DataType( k, 1 ) ) )
    for k in range( 4 )
  ]
  resp_pkts = [
    InterPkt( 2, 0, 0, 1, 0, 0, 0, num_tiles, 0, k, 0,
              Payload( CMD_LOAD_RESPONSE, data = DataType( 100 + k, 1 ),
                       data_addr = 32 + k ) )
    for k in range( 4 )
  ]
  th = HostTapVcIsoHarness(
    InterPkt, nrows, ncols, num_tiles, req_flood, ctrl_pkts, resp_pkts,
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Helper: single-step tile launch program (emits CMD_COMPLETE)
#-------------------------------------------------------------------------

def _mk_noop_launch_pkts( IntraPkt, Payload, DataType, CtrlType,
                          dst_cgra_id, dx, dy, tile_id = 0 ):
  return [
    IntraPkt(
      0, tile_id, 0, dst_cgra_id, 0, 0, dx, dy, 0, 0,
      Payload( CMD_CONFIG, data = DataType( 0, 1 ),
               ctrl_addr = 0, ctrl = CtrlType( OPT_NAH ) ),
    ),
    IntraPkt(
      0, tile_id, 0, dst_cgra_id, 0, 0, dx, dy, 0, 0,
      Payload( CMD_CONFIG_COUNT_PER_ITER, data = DataType( 1, 1 ) ),
    ),
    IntraPkt(
      0, tile_id, 0, dst_cgra_id, 0, 0, dx, dy, 0, 0,
      Payload( CMD_CONFIG_TOTAL_CTRL_COUNT, data = DataType( 1, 1 ) ),
    ),
    IntraPkt(
      0, tile_id, 0, dst_cgra_id, 0, 0, dx, dy, 0, 0,
      Payload( CMD_LAUNCH ),
    ),
  ]


#-------------------------------------------------------------------------
# Test 4: MeshMultiCgraRTL with dedicated host router slot (node 0)
#-------------------------------------------------------------------------

class DedicatedHostMeshHarness( Component ):

  def construct( s, host_node_ids, host_pkts, exp_host_pkts,
                 controller2addr_map ):
    cgra_rows, cgra_cols = 2, 2
    tile_rows, tile_cols = 2, 2
    ctrl_mem_size        = 4
    data_mem_size_global = 64
    data_mem_per_bank    = 4
    num_banks            = 4
    num_reg              = 8
    (
      _, _, _, Payload, IntraPkt, _, _,
    ) = mk_host_types(
      ncols = cgra_cols, nrows = cgra_rows,
      num_tiles = tile_rows * tile_cols,
      data_mem_size_global = data_mem_size_global,
      ctrl_mem_size = ctrl_mem_size, num_reg = num_reg,
    )

    s.dut = MeshMultiCgraRTL(
      Payload, cgra_rows, cgra_cols, tile_rows, tile_cols,
      ctrl_mem_size, data_mem_size_global,
      data_mem_per_bank, num_banks, num_reg,
      1, 1, True, FlexibleFuRTL,
      [ AdderRTL, MemUnitRTL, RetRTL ],
      MESH, controller2addr_map,
      use_vc_mesh   = True,
      num_noc_vcs   = NOC_NUM_VCS,
      host_node_ids = host_node_ids,
    )

    cmp_fn = (
      lambda a, b:
        a.src_cgra_id == b.src_cgra_id and
        a.payload.cmd == b.payload.cmd and
        a.payload.data == b.payload.data and
        a.payload.data_addr == b.payload.data_addr
    )

    s.num_hosts = len( host_node_ids )
    s.srcs      = [
      StreamSrcRTL( IntraPkt, host_pkts[k] )
      for k in range( s.num_hosts )
    ]
    s.snks      = [
      StreamSinkRTL( IntraPkt, exp_host_pkts[k], cmp_fn = cmp_fn )
      for k in range( s.num_hosts )
    ]

    if s.num_hosts == 1:
      s.srcs[0].send        //= s.dut.recv_from_cpu_pkt
      s.dut.send_to_cpu_pkt //= s.snks[0].recv
    else:
      for k in range( s.num_hosts ):
        s.srcs[k].send           //= s.dut.recv_from_cpu_pkt[k]
        s.dut.send_to_cpu_pkt[k] //= s.snks[k].recv

  def done( s ):
    return (
      all( src.done() for src in s.srcs ) and
      all( snk.done() for snk in s.snks )
    )

  def line_trace( s ):
    return s.dut.line_trace()


def test_mesh_dedicated_host_slot_single_host( cmdline_opts ):
  # 2x2 mesh: slot 0 = dedicated NoCHostBridgeRTL (no CGRA 0, no tap),
  # slots 1, 2, 3 = identical pure CPU-port-free CGRAs.
  DataType, _, CtrlType, Payload, IntraPkt, _, idTo2d = mk_host_types()
  addr_map = { 1: [ 0, 15 ], 2: [ 16, 31 ], 3: [ 32, 47 ] }

  # Preload one word in each CGRA (1, 2, 3), read back each word, and
  # launch a 1-step task on CGRA 3 to verify CMD_COMPLETE at Host 0.
  host_pkts = [
    IntraPkt( payload = Payload( CMD_STORE_REQUEST,
                                 data = DataType( 0xA1, 1 ),
                                 data_addr = 2 ) ),
    IntraPkt( payload = Payload( CMD_STORE_REQUEST,
                                 data = DataType( 0xB2, 1 ),
                                 data_addr = 18 ) ),
    IntraPkt( payload = Payload( CMD_STORE_REQUEST,
                                 data = DataType( 0xC3, 1 ),
                                 data_addr = 34 ) ),
    IntraPkt( payload = Payload( CMD_LOAD_REQUEST, data_addr = 2 ) ),
    IntraPkt( payload = Payload( CMD_LOAD_REQUEST, data_addr = 18 ) ),
    IntraPkt( payload = Payload( CMD_LOAD_REQUEST, data_addr = 34 ) ),
  ] + _mk_noop_launch_pkts(
    IntraPkt, Payload, DataType, CtrlType, 3, idTo2d[3][0], idTo2d[3][1],
  )

  exp_pkts = [
    IntraPkt( src_cgra_id = 1,
              payload = Payload( CMD_LOAD_RESPONSE,
                                 data = DataType( 0xA1, 1 ),
                                 data_addr = 2 ) ),
    IntraPkt( src_cgra_id = 2,
              payload = Payload( CMD_LOAD_RESPONSE,
                                 data = DataType( 0xB2, 1 ),
                                 data_addr = 18 ) ),
    IntraPkt( src_cgra_id = 3,
              payload = Payload( CMD_LOAD_RESPONSE,
                                 data = DataType( 0xC3, 1 ),
                                 data_addr = 34 ) ),
    IntraPkt( src_cgra_id = 3,
              payload = Payload( CMD_COMPLETE, data = DataType( 0, 0 ) ) ),
  ]

  th = DedicatedHostMeshHarness( [ 0 ], [ host_pkts ], [ exp_pkts ], addr_map )
  th.elaborate()
  assert len( th.dut.cgra ) == 3
  assert not hasattr( th.dut, 'host_tap' )
  for cgra in th.dut.cgra:
    assert not hasattr( cgra, 'recv_from_cpu_pkt' )
    assert not hasattr( cgra.controller, 'recv_from_cpu_pkt' )

  th.dut.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, _vl_wno() )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th, max_cycles = 250 )


#-------------------------------------------------------------------------
# Test 5: MeshMultiCgraRTL with multiple hosts (host_node_ids = [0, 3])
#-------------------------------------------------------------------------

def test_mesh_dedicated_multi_host( cmdline_opts ):
  # 2x2 mesh: slot 0 = Host 0, slot 3 = Host 1, slots 1 & 2 = pure CGRAs.
  # Host 0 owns CGRA 1; Host 1 (node 3) owns CGRA 2. Both issue stores,
  # reads, and tile launches concurrently; CMD_LOAD_RESPONSE and
  # CMD_COMPLETE return to each originating host with zero cross-talk.
  DataType, _, CtrlType, Payload, IntraPkt, _, idTo2d = mk_host_types()
  addr_map = { 1: [ 0, 15 ], 2: [ 16, 31 ] }

  h0_pkts = [
    IntraPkt( payload = Payload( CMD_STORE_REQUEST,
                                 data = DataType( 0x1111, 1 ),
                                 data_addr = 3 ) ),
    IntraPkt( payload = Payload( CMD_LOAD_REQUEST, data_addr = 3 ) ),
  ] + _mk_noop_launch_pkts(
    IntraPkt, Payload, DataType, CtrlType, 1, idTo2d[1][0], idTo2d[1][1],
  )
  h1_pkts = [
    IntraPkt( payload = Payload( CMD_STORE_REQUEST,
                                 data = DataType( 0x2222, 1 ),
                                 data_addr = 19 ) ),
    IntraPkt( payload = Payload( CMD_LOAD_REQUEST, data_addr = 19 ) ),
  ] + _mk_noop_launch_pkts(
    IntraPkt, Payload, DataType, CtrlType, 2, idTo2d[2][0], idTo2d[2][1],
  )

  exp_h0 = [
    IntraPkt( src_cgra_id = 1,
              payload = Payload( CMD_LOAD_RESPONSE,
                                 data = DataType( 0x1111, 1 ),
                                 data_addr = 3 ) ),
    IntraPkt( src_cgra_id = 1,
              payload = Payload( CMD_COMPLETE, data = DataType( 0, 0 ) ) ),
  ]
  exp_h1 = [
    IntraPkt( src_cgra_id = 2,
              payload = Payload( CMD_LOAD_RESPONSE,
                                 data = DataType( 0x2222, 1 ),
                                 data_addr = 19 ) ),
    IntraPkt( src_cgra_id = 2,
              payload = Payload( CMD_COMPLETE, data = DataType( 0, 0 ) ) ),
  ]

  th = DedicatedHostMeshHarness(
    [ 0, 3 ], [ h0_pkts, h1_pkts ], [ exp_h0, exp_h1 ], addr_map,
  )
  th.elaborate()
  assert len( th.dut.cgra ) == 2
  assert len( th.dut.host_bridge ) == 2
  assert not hasattr( th.dut, 'host_tap' )

  th.dut.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, _vl_wno() )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th, max_cycles = 250 )


#-------------------------------------------------------------------------
# Test 6: MeshMultiCgraTemplateRTL with dedicated host slot (node 0)
#-------------------------------------------------------------------------

class DedicatedHostTemplateHarness( Component ):

  def construct( s, host_pkts, exp_host_pkts ):
    cgra_rows, cgra_cols = 2, 2
    ctrl_mem_size        = 4
    data_mem_size_global = 64
    data_mem_per_bank    = 4
    num_banks            = 4
    num_reg              = 8
    (
      _, _, _, Payload, IntraPkt, _, _,
    ) = mk_host_types(
      ncols = cgra_cols, nrows = cgra_rows, num_tiles = 4,
      data_mem_size_global = data_mem_size_global,
      ctrl_mem_size = ctrl_mem_size, num_reg = num_reg,
    )

    cgra_ids = [ 1, 2, 3 ]
    addr_map = { 1: [ 0, 15 ], 2: [ 16, 31 ], 3: [ 32, 47 ] }
    id2ctrl  = { cid: ctrl_mem_size for cid in cgra_ids }
    id2size  = { cid: [ 2, 2 ] for cid in cgra_ids }
    id2tiles = {}
    id2links = {}
    id2spm   = {}
    for cid in cgra_ids:
      tiles_2d = [
        [ Tile( x, y, num_reg, [ 'add', 'mem', 'return' ] )
          for x in range( 2 ) ]
        for y in range( 2 )
      ]
      id2tiles[cid] = [ t for row in tiles_2d for t in row ]
      id2links[cid] = get_links( tiles_2d )
      configure_boundary_ports(
        cid, id2tiles[cid], cgra_rows, cgra_cols, id2size,
      )
      id2spm[cid]   = DataSPM( 3, 3 )

    s.dut = MeshMultiCgraTemplateRTL(
      Payload, cgra_rows, cgra_cols,
      ctrl_mem_size, data_mem_size_global,
      data_mem_per_bank, num_banks, num_reg,
      1, 1, None, [ AdderRTL, MemUnitRTL, RetRTL ],
      addr_map, id2ctrl, id2size, id2tiles, id2links, id2spm,
      mem_access_is_combinational = True,
      is_multi_cgra = True,
      use_vc_mesh   = True,
      num_noc_vcs   = NOC_NUM_VCS,
      host_node_ids = [ 0 ],
    )

    cmp_fn = (
      lambda a, b:
        a.src_cgra_id == b.src_cgra_id and
        a.payload.cmd == b.payload.cmd and
        a.payload.data == b.payload.data and
        a.payload.data_addr == b.payload.data_addr
    )
    s.src = StreamSrcRTL( IntraPkt, host_pkts )
    s.snk = StreamSinkRTL( IntraPkt, exp_host_pkts, cmp_fn = cmp_fn )

    s.src.send            //= s.dut.recv_from_cpu_pkt
    s.dut.send_to_cpu_pkt //= s.snk.recv

  def done( s ):
    return s.src.done() and s.snk.done()

  def line_trace( s ):
    return s.dut.line_trace()


def test_mesh_template_dedicated_host_slot( cmdline_opts ):
  DataType, _, _, Payload, IntraPkt, _, _ = mk_host_types()
  host_pkts = [
    IntraPkt( payload = Payload( CMD_STORE_REQUEST,
                                 data = DataType( 0x55, 1 ),
                                 data_addr = 1 ) ),
    IntraPkt( payload = Payload( CMD_STORE_REQUEST,
                                 data = DataType( 0x66, 1 ),
                                 data_addr = 33 ) ),
    IntraPkt( payload = Payload( CMD_LOAD_REQUEST, data_addr = 1 ) ),
    IntraPkt( payload = Payload( CMD_LOAD_REQUEST, data_addr = 33 ) ),
  ]
  exp_pkts = [
    IntraPkt( src_cgra_id = 1,
              payload = Payload( CMD_LOAD_RESPONSE,
                                 data = DataType( 0x55, 1 ),
                                 data_addr = 1 ) ),
    IntraPkt( src_cgra_id = 3,
              payload = Payload( CMD_LOAD_RESPONSE,
                                 data = DataType( 0x66, 1 ),
                                 data_addr = 33 ) ),
  ]
  th = DedicatedHostTemplateHarness( host_pkts, exp_pkts )
  th.elaborate()
  assert len( th.dut.cgra ) == 3
  assert not hasattr( th.dut, 'host_tap' )

  th.dut.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, _vl_wno() )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th, max_cycles = 200 )


#-------------------------------------------------------------------------
# Test 7: Remote per-CGRA DMA over MeshNetworkCreditRTL from host bridge
#-------------------------------------------------------------------------
# 2x1 3-VC credit mesh: node 0 = NoCHostBridgeRTL, node 1 = remote
# IntegratedCgraWithDmaRTL (is_multi_cgra = True, pure NoC ports).

class RemoteDmaClusterRTL( Component ):

  def construct( s, dram_data_nbits = 128 ):
    ncols, nrows         = 2, 1
    num_tiles            = 4
    ctrl_mem_size        = 4
    data_mem_size_global = 64
    data_mem_per_bank    = 16
    num_banks            = 4
    num_reg              = 8
    (
      DataType, AddrType, _, Payload, IntraPkt, InterPkt, idTo2d,
    ) = mk_host_types(
      ncols = ncols, nrows = nrows, num_tiles = num_tiles,
      data_mem_size_global = data_mem_size_global,
      ctrl_mem_size = ctrl_mem_size, num_reg = num_reg,
    )
    addr_map = { 1: [ 0, 15 ] }

    tiles_2d = [
      [ Tile( x, y, num_reg, [ 'add', 'mem', 'return' ] )
        for x in range( 2 ) ]
      for y in range( 2 )
    ]
    tile_list = [ t for row in tiles_2d for t in row ]
    link_list = get_links( tiles_2d )
    data_spm  = DataSPM( 3, 3 )

    s.host     = NoCHostBridgeRTL(
      InterPkt, nrows, ncols, num_tiles,
      addr_map, idTo2d, num_noc_vcs = NOC_NUM_VCS,
    )
    s.cgra_dma = IntegratedCgraWithDmaRTL(
      Payload, nrows, ncols, 2, 2,
      ctrl_mem_size, data_mem_size_global,
      data_mem_per_bank, num_banks, num_reg,
      1, 1, True, None, [ AdderRTL, MemUnitRTL, RetRTL ],
      tile_list, link_list, data_spm,
      addr_map, idTo2d,
      is_multi_cgra   = True,
      cgra_id         = 1,
      dram_data_nbits = dram_data_nbits,
      num_noc_vcs     = NOC_NUM_VCS,
    )
    MeshPos = mk_mesh_pos( ncols, nrows )
    s.mesh  = MeshNetworkCreditRTL(
      InterPkt, MeshPos, ncols = ncols, nrows = nrows,
      vc = NOC_NUM_VCS, credit_line = 2,
    )

    DmaDramWrReqType = mk_dma_dram_wr_req( 64, dram_data_nbits,
                                           dram_data_nbits // 8 )

    s.recv_from_cpu_pkt      = RecvIfcRTL( IntraPkt )
    s.send_to_cpu_pkt        = SendIfcRTL( IntraPkt )
    s.send_to_dram_rd_req    = SendIfcRTL( mk_bits( 64 ) )
    s.recv_from_dram_rd_resp = RecvIfcRTL( mk_bits( dram_data_nbits ) )
    s.send_to_dram_wr_req    = SendIfcRTL( DmaDramWrReqType )
    s.recv_from_dram_wr_resp = RecvIfcRTL( mk_bits( 1 ) )

    s.recv_from_cpu_pkt      //= s.host.recv_from_cpu_pkt
    s.send_to_cpu_pkt        //= s.host.send_to_cpu_pkt
    s.send_to_dram_rd_req    //= s.cgra_dma.send_to_dram_rd_req
    s.recv_from_dram_rd_resp //= s.cgra_dma.recv_from_dram_rd_resp
    s.send_to_dram_wr_req    //= s.cgra_dma.send_to_dram_wr_req
    s.recv_from_dram_wr_resp //= s.cgra_dma.recv_from_dram_wr_resp

    s.host.node_id           //= 0
    s.cgra_dma.cgra_id       //= 1
    s.cgra_dma.address_lower //= AddrType( 0 )
    s.cgra_dma.address_upper //= AddrType( 15 )

    for v in range( NOC_NUM_VCS ):
      s.mesh.send[0][v] //= s.host.recv_from_inter_cgra_noc[v]
      s.mesh.recv[0][v] //= s.host.send_to_inter_cgra_noc[v]
      s.mesh.send[1][v] //= s.cgra_dma.recv_from_inter_cgra_noc[v]
      s.mesh.recv[1][v] //= s.cgra_dma.send_to_inter_cgra_noc[v]

    for i in range( 2 ):
      s.cgra_dma.recv_data_on_boundary_north[i].val //= 0
      s.cgra_dma.recv_data_on_boundary_north[i].msg //= DataType()
      s.cgra_dma.send_data_on_boundary_north[i].rdy //= 0
      s.cgra_dma.recv_data_on_boundary_south[i].val //= 0
      s.cgra_dma.recv_data_on_boundary_south[i].msg //= DataType()
      s.cgra_dma.send_data_on_boundary_south[i].rdy //= 0
      s.cgra_dma.recv_data_on_boundary_west[i].val  //= 0
      s.cgra_dma.recv_data_on_boundary_west[i].msg  //= DataType()
      s.cgra_dma.send_data_on_boundary_west[i].rdy  //= 0
      s.cgra_dma.recv_data_on_boundary_east[i].val  //= 0
      s.cgra_dma.recv_data_on_boundary_east[i].msg  //= DataType()
      s.cgra_dma.send_data_on_boundary_east[i].rdy  //= 0

  def line_trace( s ):
    return f'{s.host.line_trace()} || {s.mesh.line_trace()}'


def _pack_words( words, beat_nbits ):
  packed = 0
  for idx, word in enumerate( words ):
    packed |= word << ( idx * 32 )
  return mk_bits( beat_nbits )( packed )


def _issue_host_pkt( dut, pkt, max_cycles = 40 ):
  dut.recv_from_cpu_pkt.val @= 1
  dut.recv_from_cpu_pkt.msg @= pkt
  for _ in range( max_cycles ):
    dut.sim_eval_combinational()
    if dut.recv_from_cpu_pkt.rdy:
      dut.sim_tick()
      dut.recv_from_cpu_pkt.val @= 0
      dut.sim_eval_combinational()
      return
    dut.sim_tick()
  assert False, 'Host packet was not accepted'


def test_remote_dma_over_noc_from_host_bridge( cmdline_opts ):
  # Host at slot 0 drives DMA MVIN -> remote NoC readback -> DMA MVOUT on
  # CGRA 1 across a 3-VC credit mesh; CMD_DMA_DONE returns over VC2 Resp
  # to Host 0 with opaque == dma_tag.
  dram_nbits = 128
  DataType, AddrType, _, Payload, IntraPkt, _, _ = mk_host_types(
    ncols = 2, nrows = 1,
  )

  dut = RemoteDmaClusterRTL( dram_data_nbits = dram_nbits )
  dut.elaborate()
  assert not hasattr( dut.cgra_dma, 'recv_from_cpu_pkt' )
  dut.host.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, _vl_wno() )
  dut.mesh.set_metadata( VerilogVerilatorImportPass.vl_Wno_list, _vl_wno() )
  dut.cgra_dma.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list, _vl_wno(),
  )
  dut = config_model_with_cmdline_opts(
    dut, cmdline_opts, duts = [ 'host', 'mesh', 'cgra_dma' ],
  )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  dut.recv_from_cpu_pkt.val      @= 0
  dut.recv_from_cpu_pkt.msg      @= IntraPkt()
  dut.send_to_cpu_pkt.rdy        @= 1
  dut.send_to_dram_rd_req.rdy    @= 1
  dut.recv_from_dram_rd_resp.val @= 0
  dut.recv_from_dram_rd_resp.msg @= 0
  dut.send_to_dram_wr_req.rdy    @= 1
  dut.recv_from_dram_wr_resp.val @= 0
  dut.recv_from_dram_wr_resp.msg @= 0

  def _send_remote_dma( cmd, dram_addr, spm_addr, nbytes, tag ):
    for p in [
      IntraPkt( dst_cgra_id = 1, payload = Payload(
        CMD_DMA_CONFIG_DRAM_ADDR_LO,
        data = DataType( dram_addr & 0xFFFFFFFF, 1 ) ) ),
      IntraPkt( dst_cgra_id = 1, payload = Payload(
        CMD_DMA_CONFIG_DRAM_ADDR_HI,
        data = DataType( ( dram_addr >> 32 ) & 0xFFFFFFFF, 1 ) ) ),
      IntraPkt( dst_cgra_id = 1, payload = Payload(
        CMD_DMA_CONFIG_SPM_ADDR, data_addr = AddrType( spm_addr ) ) ),
      IntraPkt( dst_cgra_id = 1, payload = Payload(
        CMD_DMA_CONFIG_BYTES, data = DataType( nbytes, 1 ) ) ),
      IntraPkt( dst_cgra_id = 1, payload = Payload(
        CMD_DMA_CONFIG_TAG, data = DataType( tag, 1 ) ) ),
      IntraPkt( dst_cgra_id = 1, payload = Payload( cmd ) ),
    ]:
      _issue_host_pkt( dut, p )

  # Phase 1: Remote DMA MVIN (DRAM -> CGRA 1 SPM[0..3], tag=0x2A).
  words         = [ 0x10203040, 0x50607080, 0xCAFEBABE, 0xDEADBEEF ]
  beat          = _pack_words( words, dram_nbits )
  pending_rd    = False
  got_mvin_done = False

  _send_remote_dma( CMD_DMA_MVIN, 0x1000, 0, 16, 0x2A )
  for _ in range( 80 ):
    dut.recv_from_dram_rd_resp.val @= 1 if pending_rd else 0
    dut.recv_from_dram_rd_resp.msg @= beat if pending_rd else 0
    dut.sim_eval_combinational()
    pending_rd = bool(
      dut.send_to_dram_rd_req.val & dut.send_to_dram_rd_req.rdy
    )
    if ( dut.send_to_cpu_pkt.val and
         dut.send_to_cpu_pkt.msg.payload.cmd == CMD_DMA_DONE ):
      assert int( dut.send_to_cpu_pkt.msg.src_cgra_id ) == 1
      assert int( dut.send_to_cpu_pkt.msg.opaque ) == 0x2A
      assert int( dut.send_to_cpu_pkt.msg.payload.data.payload ) == 0x2A
      got_mvin_done = True
      dut.sim_tick()
      break
    dut.sim_tick()
  assert got_mvin_done, 'Host 0 never received remote CMD_DMA_DONE for MVIN'

  # Phase 2: Host 0 reads back CGRA 1 SPM[0..3] via NoC CMD_LOAD_REQUEST.
  observed = []
  for idx in range( 4 ):
    _issue_host_pkt(
      dut, IntraPkt( payload = Payload( CMD_LOAD_REQUEST, data_addr = idx ) ),
    )
  for _ in range( 80 ):
    dut.sim_eval_combinational()
    if ( dut.send_to_cpu_pkt.val and
         dut.send_to_cpu_pkt.msg.payload.cmd == CMD_LOAD_RESPONSE ):
      observed.append( int( dut.send_to_cpu_pkt.msg.payload.data.payload ) )
    dut.sim_tick()
    if len( observed ) == 4:
      break
  assert observed == words, f'SPM readback mismatch: {observed} != {words}'

  # Phase 3: Remote DMA MVOUT (CGRA 1 SPM[0..3] -> DRAM, tag=0x5B).
  pending_wr     = False
  captured_beat  = None
  got_mvout_done = False

  _send_remote_dma( CMD_DMA_MVOUT, 0x2000, 0, 16, 0x5B )
  for _ in range( 80 ):
    dut.recv_from_dram_wr_resp.val @= 1 if pending_wr else 0
    dut.recv_from_dram_wr_resp.msg @= 1 if pending_wr else 0
    dut.sim_eval_combinational()
    if dut.send_to_dram_wr_req.val & dut.send_to_dram_wr_req.rdy:
      captured_beat = int( dut.send_to_dram_wr_req.msg.data )
      pending_wr    = True
    else:
      pending_wr    = False
    if ( dut.send_to_cpu_pkt.val and
         dut.send_to_cpu_pkt.msg.payload.cmd == CMD_DMA_DONE ):
      assert int( dut.send_to_cpu_pkt.msg.src_cgra_id ) == 1
      assert int( dut.send_to_cpu_pkt.msg.opaque ) == 0x5B
      assert int( dut.send_to_cpu_pkt.msg.payload.data.payload ) == 0x5B
      got_mvout_done = True
      dut.sim_tick()
      break
    dut.sim_tick()
  assert captured_beat == int( beat ), 'DRAM MVOUT beat mismatch'
  assert got_mvout_done, 'Host 0 never received remote CMD_DMA_DONE for MVOUT'


def test_dedicated_host_rejects_host_slot_in_addr_map():
  # Passing a host slot inside controller2addr_map must fail fast at
  # construction rather than silently routing requests to the bridge.
  bad_addr_map = { 0: [ 0, 15 ], 1: [ 16, 31 ], 2: [ 32, 47 ], 3: [ 48, 63 ] }
  with pytest.raises( AssertionError, match = 'host slots' ):
    th = DedicatedHostMeshHarness( [ 0 ], [ [] ], [ [] ], bad_addr_map )
    th.elaborate()


def test_trace_logger_reads_host_bridge_cpu_ports( tmp_path ):
  # Standalone CgraRTL strips CPU ports from controller and exposes them
  # on host_bridge; CgraTraceLogger must extract live CPU telemetry.
  from types import SimpleNamespace
  from ...lib.trace_logger import CgraTraceLogger

  mock_ctrl = SimpleNamespace(
    send_to_ctrl_ring_pkt   = SimpleNamespace( val = 0, rdy = 1 ),
    recv_from_ctrl_ring_pkt = SimpleNamespace(
      val = 1, rdy = 1,
      msg = SimpleNamespace( payload = SimpleNamespace( cmd = 7 ) ),
    ),
  )
  mock_hb = SimpleNamespace(
    recv_from_cpu_pkt = SimpleNamespace(
      val = 1, rdy = 1,
      msg = SimpleNamespace( payload = SimpleNamespace( cmd = 5 ) ),
    ),
    send_to_cpu_pkt = SimpleNamespace( val = 1, rdy = 0 ),
  )
  mock_cgra = SimpleNamespace(
    cgra_id     = 0,
    tile        = [],
    controller  = mock_ctrl,
    host_bridge = mock_hb,
    data_mem    = SimpleNamespace( num_rd_tiles = 0, num_wr_tiles = 0,
                                   num_banks_per_cgra = 0 ),
  )

  trace_path = tmp_path / 'trace.jsonl'
  with CgraTraceLogger( str( trace_path ), 2, 2, 'Mesh', 0 ) as logger:
    logger.log_cycle( mock_cgra )

  import json
  rec = json.loads( trace_path.read_text().strip() )
  assert rec['controller']['cpu_recv'] == { 'val': 1, 'rdy': 1, 'cmd': 5 }
  assert rec['controller']['cpu_send'] == { 'val': 1, 'rdy': 0 }
  assert rec['controller']['ring_recv']['cmd'] == 7

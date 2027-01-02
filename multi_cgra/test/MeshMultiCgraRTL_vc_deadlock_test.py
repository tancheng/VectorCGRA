"""
==========================================================================
MeshMultiCgraRTL_vc_deadlock_test.py
==========================================================================
Directed protocol-deadlock, VC-isolation, topology (1x1/1xN/Nx1), and
synthesis-translation tests for the credit-based multi-VC inter-CGRA mesh
(#397).

Author : Yanghui Ou
  Date : Dec 22, 2026
"""

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import (
  VerilogTranslationPass,
  VerilogVerilatorImportPass,
)
from pymtl3.stdlib.stream import SinkRTL as StreamSinkRTL
from pymtl3.stdlib.stream import SourceRTL as StreamSrcRTL
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from pymtl3_net.meshnet import MeshNetworkCreditRTL
from pymtl3_net.meshnet.MeshNetworkRTL import MeshNetworkRTL
from pymtl3_net.ocnlib.ifcs.positions import mk_mesh_pos

from ...controller.ControllerRTL import ControllerRTL
from ...lib.cmd_type import *
from ...lib.messages import *
from ...lib.opt_type import *
from ...lib.util.common import (
  NOC_NUM_VCS,
  kVcCtrl,
  kVcReq,
  kVcResp,
)
from ...mem.data.DataMemControllerRTL import DataMemControllerRTL
from ...noc.NoCHostBridgeRTL import NoCHostBridgeRTL
from ...noc.NoCHostTapRTL import NoCHostTapRTL
from ...noc.NoCMflitMeshRTL import NoCMflitMeshRTL

#-------------------------------------------------------------------------
# Helper: shared packet types and address map
#-------------------------------------------------------------------------

def mk_cluster_types( ncols = 2, nrows = 2, num_tiles = 4,
                      num_rd_tiles = 3, data_mem_size_per_bank = 16,
                      num_banks_per_cgra = 1, ctrl_mem_size = 4 ):
  num_cgras            = ncols * nrows
  data_mem_size_global = (
    data_mem_size_per_bank * num_banks_per_cgra * num_cgras
  )
  per_cgra_size = data_mem_size_per_bank * num_banks_per_cgra

  DataType        = mk_data( 32, 1 )
  AddrType        = mk_bits( clog2( data_mem_size_global ) )
  CtrlType        = mk_ctrl( 4, 2, 4, 4, 8 )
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

  controller2addr_map = {
    i: [ i * per_cgra_size, ( i + 1 ) * per_cgra_size - 1 ]
    for i in range( num_cgras )
  }
  idTo2d_map = {
    r * ncols + c: ( c, r )
    for r in range( nrows )
    for c in range( ncols )
  }
  return (
    DataType, AddrType, CgraPayloadType, IntraCgraPktType,
    InterCgraPktType, data_mem_size_global, controller2addr_map,
    idTo2d_map,
  )


#-------------------------------------------------------------------------
# VcMeshNodeClusterRTL
#-------------------------------------------------------------------------
# Synthesizable multi-CGRA NoC + ControllerRTL + DataMemControllerRTL
# cluster used to exercise inter-CGRA request/response traffic directly
# across either legacy MeshNetworkRTL or credit-based MeshNetworkCreditRTL.

class VcMeshNodeClusterRTL( Component ):

  def construct( s,
                 ncols                       = 2,
                 nrows                       = 2,
                 num_tiles                   = 4,
                 num_rd_tiles                = 3,
                 num_wr_tiles                = 3,
                 data_mem_size_per_bank      = 16,
                 num_banks_per_cgra          = 1,
                 mem_access_is_combinational = False,
                 use_vc_mesh                 = True,
                 num_noc_vcs                 = NOC_NUM_VCS,
                 noc_credit_line             = 2,
                 noc_chl_lat                 = 0,
                 noc_flit_width              = None ):

    (
      DataType, AddrType, CgraPayloadType, IntraCgraPktType,
      InterCgraPktType, data_mem_size_global, controller2addr_map,
      idTo2d_map,
    ) = mk_cluster_types(
      ncols                  = ncols,
      nrows                  = nrows,
      num_tiles              = num_tiles,
      num_rd_tiles           = num_rd_tiles,
      data_mem_size_per_bank = data_mem_size_per_bank,
      num_banks_per_cgra     = num_banks_per_cgra,
    )

    num_cgras    = ncols * nrows
    cgra_noc_vcs = num_noc_vcs if use_vc_mesh else 1
    MeshPos      = mk_mesh_pos( ncols, nrows )

    # Interfaces exposed per node for tile load/store and CPU/ctrl traffic.
    s.recv_raddr            = [
      [ RecvIfcRTL( AddrType ) for _ in range( num_rd_tiles ) ]
      for _ in range( num_cgras )
    ]
    s.send_rdata            = [
      [ SendIfcRTL( DataType ) for _ in range( num_rd_tiles ) ]
      for _ in range( num_cgras )
    ]
    s.recv_waddr            = [
      [ RecvIfcRTL( AddrType ) for _ in range( num_wr_tiles ) ]
      for _ in range( num_cgras )
    ]
    s.recv_wdata            = [
      [ RecvIfcRTL( DataType ) for _ in range( num_wr_tiles ) ]
      for _ in range( num_cgras )
    ]
    s.recv_from_cpu_pkt     = RecvIfcRTL( IntraCgraPktType )
    s.send_to_cpu_pkt       = SendIfcRTL( IntraCgraPktType )
    s.send_to_ctrl_ring_pkt = [
      SendIfcRTL( IntraCgraPktType ) for _ in range( num_cgras )
    ]

    # Per-CGRA ControllerRTL + DataMemControllerRTL pairs.
    s.controller = [
      ControllerRTL(
        InterCgraPktType, nrows, ncols, num_tiles,
        controller2addr_map, idTo2d_map,
        num_noc_vcs = cgra_noc_vcs,
      )
      for _ in range( num_cgras )
    ]
    s.data_mem = [
      DataMemControllerRTL(
        InterCgraPktType,
        data_mem_size_global,
        data_mem_size_per_bank,
        num_banks_per_cgra,
        num_rd_tiles,
        num_wr_tiles,
        nrows,
        ncols,
        num_tiles,
        mem_access_is_combinational,
        idTo2d_map,
      )
      for _ in range( num_cgras )
    ]

    # Host bridge co-located at terminal 0 via per-VC NoCHostTapRTL.
    s.host_bridge = NoCHostBridgeRTL(
      InterCgraPktType, nrows, ncols, num_tiles,
      controller2addr_map, idTo2d_map, num_noc_vcs = cgra_noc_vcs,
    )
    s.host_tap    = NoCHostTapRTL(
      InterCgraPktType, num_tiles, nrows, ncols,
      num_noc_vcs = cgra_noc_vcs, has_mesh = True,
    )
    hb = s.host_bridge
    ht = s.host_tap
    c0 = s.controller[0]
    hb.node_id          //= 0
    ht.tap_node_id      //= 0
    s.recv_from_cpu_pkt //= hb.recv_from_cpu_pkt
    s.send_to_cpu_pkt   //= hb.send_to_cpu_pkt

    if cgra_noc_vcs == 1:
      hb.send_to_inter_cgra_noc //= ht.recv_from_host
      ht.send_to_host           //= hb.recv_from_inter_cgra_noc
      c0.send_to_inter_cgra_noc //= ht.recv_from_cgra
      ht.send_to_cgra           //= c0.recv_from_inter_cgra_noc
    else:
      for v in range( cgra_noc_vcs ):
        hb.send_to_inter_cgra_noc[v] //= ht.recv_from_host[v]
        ht.send_to_host[v]           //= hb.recv_from_inter_cgra_noc[v]
        c0.send_to_inter_cgra_noc[v] //= ht.recv_from_cgra[v]
        ht.send_to_cgra[v]           //= c0.recv_from_inter_cgra_noc[v]

    # Inter-CGRA mesh (credit-based VC mesh / multi-flit mesh vs legacy).
    if use_vc_mesh:
      if noc_flit_width is not None:
        s.mesh = NoCMflitMeshRTL(
          InterCgraPktType, MeshPos, ncols, nrows,
          vc          = num_noc_vcs,
          credit_line = noc_credit_line,
          flit_width  = noc_flit_width,
          chl_lat     = noc_chl_lat,
        )
      else:
        mesh = MeshNetworkCreditRTL(
          InterCgraPktType, MeshPos, ncols, nrows,
          vc = num_noc_vcs, credit_line = noc_credit_line,
        )
        if noc_chl_lat > 0 and num_cgras > 1:
          mesh.set_param( 'top.channels*.construct', latency = noc_chl_lat )
        s.mesh = mesh

      if num_noc_vcs == 1:
        s.mesh.send[0][0] //= s.host_tap.recv_from_mesh
        s.mesh.recv[0][0] //= s.host_tap.send_to_mesh
      else:
        for v in range( num_noc_vcs ):
          s.mesh.send[0][v] //= s.host_tap.recv_from_mesh[v]
          s.mesh.recv[0][v] //= s.host_tap.send_to_mesh[v]

      for i in range( 1, num_cgras ):
        if num_noc_vcs == 1:
          s.mesh.send[i][0] //= s.controller[i].recv_from_inter_cgra_noc
          s.mesh.recv[i][0] //= s.controller[i].send_to_inter_cgra_noc
        else:
          for v in range( num_noc_vcs ):
            s.mesh.send[i][v] //= s.controller[i].recv_from_inter_cgra_noc[v]
            s.mesh.recv[i][v] //= s.controller[i].send_to_inter_cgra_noc[v]
    else:
      s.mesh = MeshNetworkRTL(
        InterCgraPktType, MeshPos, ncols, nrows, 1
      )
      s.mesh.send[0] //= s.host_tap.recv_from_mesh
      s.mesh.recv[0] //= s.host_tap.send_to_mesh
      for i in range( 1, num_cgras ):
        s.mesh.send[i] //= s.controller[i].recv_from_inter_cgra_noc
        s.mesh.recv[i] //= s.controller[i].send_to_inter_cgra_noc

    # Wire each node's controller and data memory.
    for i in range( num_cgras ):
      s.controller[i].cgra_id           //= i
      s.data_mem[i].cgra_id             //= i
      s.controller[i].mem_write_pending //= s.data_mem[i].write_pending
      s.data_mem[i].address_lower       //= AddrType( controller2addr_map[i][0] )
      s.data_mem[i].address_upper       //= AddrType( controller2addr_map[i][1] )

      s.data_mem[i].recv_from_noc_load_request //= (
        s.controller[i].send_to_sram_load_request_from_noc
      )
      s.data_mem[i].recv_from_noc_store_request //= (
        s.controller[i].send_to_sram_store_request_from_noc
      )
      s.data_mem[i].recv_from_noc_load_response_pkt //= (
        s.controller[i].send_to_tile_load_response
      )
      s.data_mem[i].send_to_noc_load_request_pkt //= (
        s.controller[i].recv_from_tile_load_request_pkt
      )
      s.data_mem[i].send_to_noc_load_response_pkt //= (
        s.controller[i].recv_from_tile_load_response_pkt
      )
      s.data_mem[i].send_to_noc_store_pkt //= (
        s.controller[i].recv_from_tile_store_request_pkt
      )
      s.controller[i].send_to_sram_store_request_from_dma //= (
        s.data_mem[i].recv_from_controller_spm_wr_req
      )
      s.controller[i].send_to_sram_load_request_from_dma //= (
        s.data_mem[i].recv_from_controller_spm_rd_req
      )
      s.controller[i].recv_from_sram_load_response //= (
        s.data_mem[i].send_to_controller_spm_rd_resp
      )

      s.send_to_ctrl_ring_pkt[i] //= s.controller[i].send_to_ctrl_ring_pkt

      # Tie off unused controller peripheral ports.
      s.controller[i].recv_from_ctrl_ring_pkt.val  //= 0
      s.controller[i].recv_from_ctrl_ring_pkt.msg  //= IntraCgraPktType()
      s.controller[i].send_to_im2col_engine_pkt.rdy //= 0
      s.controller[i].recv_from_im2col_pkt.val     //= 0
      s.controller[i].recv_from_im2col_pkt.msg     //= IntraCgraPktType()
      s.controller[i].dma_cmd.rdy                  //= 0
      s.controller[i].dma_done.val                 //= 0
      s.controller[i].dma_done.msg                 //= mk_dma_done()()
      s.controller[i].recv_from_dma_spm_wr_req.val //= 0
      s.controller[i].recv_from_dma_spm_wr_req.msg //= mk_dma_spm_write_req()()
      s.controller[i].recv_from_dma_spm_rd_req.val //= 0
      s.controller[i].recv_from_dma_spm_rd_req.msg //= mk_dma_spm_read_req()()
      s.controller[i].send_to_dma_spm_rd_resp.rdy  //= 0

      for p in range( num_rd_tiles ):
        s.recv_raddr[i][p] //= s.data_mem[i].recv_raddr[p]
        s.send_rdata[i][p] //= s.data_mem[i].send_rdata[p]

      for p in range( num_wr_tiles ):
        s.recv_waddr[i][p] //= s.data_mem[i].recv_waddr[p]
        s.recv_wdata[i][p] //= s.data_mem[i].recv_wdata[p]

  def line_trace( s ):
    return s.mesh.line_trace()


#-------------------------------------------------------------------------
# MutualRemoteLoadHarness
#-------------------------------------------------------------------------
# Preloads unique words into each CGRA's local SRAM, then simultaneously
# saturates all N CGRAs with mutual remote load requests across every
# read port.

class MutualRemoteLoadHarness( Component ):

  def construct( s,
                 ncols           = 2,
                 nrows           = 2,
                 num_rd_tiles    = 3,
                 burst_per_port  = 14,
                 use_vc_mesh     = True,
                 num_noc_vcs     = NOC_NUM_VCS,
                 noc_credit_line = 2,
                 noc_chl_lat     = 0,
                 noc_flit_width  = None,
                 cpu_ctrl_pkts   = None,
                 exp_ctrl_pkts   = None ):

    per_cgra_size = 16
    num_cgras     = ncols * nrows
    (
      DataType, AddrType, CgraPayloadType, IntraCgraPktType,
      _, _, _, _,
    ) = mk_cluster_types(
      ncols                  = ncols,
      nrows                  = nrows,
      num_rd_tiles           = num_rd_tiles,
      data_mem_size_per_bank = per_cgra_size,
      num_banks_per_cgra     = 1,
    )

    s.dut = VcMeshNodeClusterRTL(
      ncols                       = ncols,
      nrows                       = nrows,
      num_tiles                   = 4,
      num_rd_tiles                = num_rd_tiles,
      num_wr_tiles                = num_rd_tiles,
      data_mem_size_per_bank      = per_cgra_size,
      num_banks_per_cgra          = 1,
      mem_access_is_combinational = False,
      use_vc_mesh                 = use_vc_mesh,
      num_noc_vcs                 = num_noc_vcs,
      noc_credit_line             = noc_credit_line,
      noc_chl_lat                 = noc_chl_lat,
      noc_flit_width              = noc_flit_width,
    )

    # Preload 8 unique words per CGRA during cycles 0..7.
    preload_words = 8
    waddr_srcs    = []
    wdata_srcs    = []
    for i in range( num_cgras ):
      addrs = [ AddrType( i * per_cgra_size + k )
                for k in range( preload_words ) ]
      datas = [ DataType( 0x1000 + i * 0x100 + k, 1 )
                for k in range( preload_words ) ]
      waddr_srcs.append( StreamSrcRTL( AddrType, addrs ) )
      wdata_srcs.append( StreamSrcRTL( DataType, datas ) )

    s.waddr_src = waddr_srcs
    s.wdata_src = wdata_srcs

    # Mutual remote-load bursts starting simultaneously at cycle 16.
    # For 1x1, loads target self (CGRA 0). For 2x2, nodes (0, 2) flood
    # CGRA 1 and nodes (1, 3) flood CGRA 0 (2-to-1 mutual incast across
    # the 0 <-> 1 links) so request arrival rate exceeds 1 pkt/cycle at
    # both CGRA 0 and CGRA 1, saturating single-VC request/response paths
    # with zero artificial sink backpressure.
    raddr_srcs = []
    rdata_snks = []
    for i in range( num_cgras ):
      node_srcs = []
      node_snks = []
      for p in range( num_rd_tiles ):
        if num_cgras == 1:
          peer = 0
        elif num_cgras == 4:
          # CGRA 0 & 2 -> CGRA 1; CGRA 1 & 3 -> CGRA 0 (mutual 2-to-1 incast).
          peer = 1 if ( i == 0 or i == 2 ) else 0
        else:
          peer = ( i + 1 + ( p % ( num_cgras - 1 ) ) ) % num_cgras
        raddrs = [
          AddrType( peer * per_cgra_size + ( b % preload_words ) )
          for b in range( burst_per_port )
        ]
        exp_datas = [
          DataType( 0x1000 + peer * 0x100 + ( b % preload_words ), 1 )
          for b in range( burst_per_port )
        ]
        node_srcs.append(
          StreamSrcRTL( AddrType, raddrs, initial_delay = 16 )
        )
        node_snks.append( StreamSinkRTL( DataType, exp_datas ) )
      raddr_srcs.append( node_srcs )
      rdata_snks.append( node_snks )

    s.raddr_src = raddr_srcs
    s.rdata_snk = rdata_snks

    # Optional concurrent CPU -> ctrl-ring control traffic on VC0.
    s.has_ctrl_test = cpu_ctrl_pkts is not None
    if s.has_ctrl_test:
      s.cpu_src = StreamSrcRTL(
        IntraCgraPktType, cpu_ctrl_pkts, initial_delay = 18
      )
      s.ctrl_snk = [
        StreamSinkRTL( IntraCgraPktType, exp_ctrl_pkts[i] )
        for i in range( num_cgras )
      ]

    s.dut.send_to_cpu_pkt.rdy //= 1
    if s.has_ctrl_test:
      s.cpu_src.send //= s.dut.recv_from_cpu_pkt
    else:
      s.dut.recv_from_cpu_pkt.val //= 0
      s.dut.recv_from_cpu_pkt.msg //= IntraCgraPktType()

    for i in range( num_cgras ):
      s.waddr_src[i].send //= s.dut.recv_waddr[i][0]
      s.wdata_src[i].send //= s.dut.recv_wdata[i][0]
      for p in range( 1, num_rd_tiles ):
        s.dut.recv_waddr[i][p].val //= 0
        s.dut.recv_waddr[i][p].msg //= AddrType(0)
        s.dut.recv_wdata[i][p].val //= 0
        s.dut.recv_wdata[i][p].msg //= DataType()

      if s.has_ctrl_test:
        s.dut.send_to_ctrl_ring_pkt[i] //= s.ctrl_snk[i].recv
      else:
        s.dut.send_to_ctrl_ring_pkt[i].rdy //= 1

      for p in range( num_rd_tiles ):
        s.raddr_src[i][p].send //= s.dut.recv_raddr[i][p]
        s.dut.send_rdata[i][p] //= s.rdata_snk[i][p].recv

  def done( s ):
    for i in range( len( s.waddr_src ) ):
      if not s.waddr_src[i].done() or not s.wdata_src[i].done():
        return False
      for p in range( len( s.raddr_src[i] ) ):
        if not s.raddr_src[i][p].done() or not s.rdata_snk[i][p].done():
          return False
    if s.has_ctrl_test:
      if not s.cpu_src.done():
        return False
      for snk in s.ctrl_snk:
        if not snk.done():
          return False
    return True

  def line_trace( s ):
    return s.dut.line_trace()


#-------------------------------------------------------------------------
# Helper: run bounded cycle simulation
#-------------------------------------------------------------------------

def run_bounded_sim( th, max_cycles = 500 ):
  th.apply( DefaultPassGroup() )
  th.sim_reset()
  cycles = 0
  while not th.done() and cycles < max_cycles:
    th.sim_tick()
    cycles += 1
  return th.done(), cycles


#-------------------------------------------------------------------------
# Test 1: Single-VC MeshNetworkRTL deadlocks under mutual load saturation
#-------------------------------------------------------------------------

def test_vc_mesh_deadlock_hangs_on_single_vc():
  th = MutualRemoteLoadHarness(
    ncols          = 2,
    nrows          = 2,
    num_rd_tiles   = 3,
    burst_per_port = 14,
    use_vc_mesh    = False,
  )
  th.elaborate()
  finished, cycles = run_bounded_sim( th, max_cycles = 400 )
  assert not finished, (
    f"Expected single-VC MeshNetworkRTL to protocol-deadlock under "
    f"mutual remote-load saturation, but finished in {cycles} cycles!"
  )


#-------------------------------------------------------------------------
# Test 2: Credit-based VC mesh resolves deadlock (2-VC, 3-VC, lat=0/1)
#-------------------------------------------------------------------------

@pytest.mark.parametrize(
  'num_noc_vcs, noc_chl_lat, noc_credit_line',
  [
    ( 3, 0, 2 ),  # Default 3-VC (Ctrl / Req / Resp), 0-cycle link
    ( 3, 1, 4 ),  # 3-VC with 1-cycle pipelined links, bubble-free credits
    ( 2, 0, 2 ),  # 2-VC (Ctrl+Req / Resp), lower-area option
  ],
)
def test_vc_mesh_deadlock_passes_on_credit_vc_mesh(
  cmdline_opts, num_noc_vcs, noc_chl_lat, noc_credit_line
):
  th = MutualRemoteLoadHarness(
    ncols           = 2,
    nrows           = 2,
    num_rd_tiles    = 3,
    burst_per_port  = 14,
    use_vc_mesh     = True,
    num_noc_vcs     = num_noc_vcs,
    noc_credit_line = noc_credit_line,
    noc_chl_lat     = noc_chl_lat,
  )
  th.elaborate()
  th.dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER' ],
  )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  finished, cycles = run_bounded_sim( th, max_cycles = 800 )
  assert finished, (
    f"Credit VC mesh (vc={num_noc_vcs}, lat={noc_chl_lat}, "
    f"credit={noc_credit_line}) failed to drain within {cycles} cycles!"
  )


#-------------------------------------------------------------------------
# Test 3: VC0 Ctrl and VC2 Resp drain concurrently under VC1 saturation
#-------------------------------------------------------------------------

def test_vc_mesh_ctrl_and_resp_under_req_saturation( cmdline_opts ):
  ncols, nrows = 2, 2
  (
    DataType, _, CgraPayloadType, IntraCgraPktType, _, _, _, idTo2d_map,
  ) = mk_cluster_types( ncols = ncols, nrows = nrows, num_rd_tiles = 3 )

  # Issue CMD_LAUNCH / CMD_CONFIG control packets from CGRA 0's CPU to
  # every CGRA (0..3) while VC1 is saturated with 168 remote loads.
  cpu_ctrl_pkts = []
  exp_ctrl_pkts = [ [] for _ in range( ncols * nrows ) ]
  for dst_cgra in range( ncols * nrows ):
    dx, dy = idTo2d_map[dst_cgra]
    for tile_id in range( 2 ):
      pkt = IntraCgraPktType(
        4, tile_id, 0, dst_cgra, 0, 0, dx, dy, 0, 0,
        CgraPayloadType( CMD_LAUNCH, DataType( tile_id, 1 ), 0, 0, 0, 0 ),
      )
      cpu_ctrl_pkts.append( pkt )
      exp_ctrl_pkts[dst_cgra].append( pkt )

  th = MutualRemoteLoadHarness(
    ncols           = ncols,
    nrows           = nrows,
    num_rd_tiles    = 3,
    burst_per_port  = 14,
    use_vc_mesh     = True,
    num_noc_vcs     = NOC_NUM_VCS,
    noc_credit_line = 2,
    noc_chl_lat     = 0,
    cpu_ctrl_pkts   = cpu_ctrl_pkts,
    exp_ctrl_pkts   = exp_ctrl_pkts,
  )
  th.elaborate()
  th.dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER' ],
  )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  finished, cycles = run_bounded_sim( th, max_cycles = 800 )
  assert finished, (
    f"3-VC mesh failed to deliver concurrent Ctrl + Resp traffic "
    f"within {cycles} cycles!"
  )


#-------------------------------------------------------------------------
# Test 4: Strict VC0/VC2 progress while VC1 request sink is stalled
#-------------------------------------------------------------------------
# Holds CGRA 1's send_to_sram_load_request_from_noc.rdy == 0 so VC1 fills
# completely and cannot drain; verifies VC0 control packets and VC2 load
# responses still traverse the 2x2 MeshNetworkCreditRTL freely.

class StalledReqVcHarness( Component ):

  def construct( s ):
    ncols, nrows = 2, 2
    num_tiles    = 4
    num_rd_tiles = 3
    (
      DataType, AddrType, CgraPayloadType, IntraCgraPktType,
      InterCgraPktType, _, controller2addr_map, idTo2d_map,
    ) = mk_cluster_types(
      ncols = ncols, nrows = nrows,
      num_tiles = num_tiles, num_rd_tiles = num_rd_tiles,
    )

    num_cgras = ncols * nrows
    MeshPos   = mk_mesh_pos( ncols, nrows )

    s.mesh = MeshNetworkCreditRTL(
      InterCgraPktType, MeshPos, ncols, nrows,
      vc = NOC_NUM_VCS, credit_line = 2,
    )
    s.ctrl = [
      ControllerRTL(
        InterCgraPktType, nrows, ncols, num_tiles,
        controller2addr_map, idTo2d_map,
        num_noc_vcs = NOC_NUM_VCS,
      )
      for _ in range( num_cgras )
    ]

    for i in range( num_cgras ):
      s.ctrl[i].cgra_id //= i
      for v in range( NOC_NUM_VCS ):
        s.mesh.send[i][v] //= s.ctrl[i].recv_from_inter_cgra_noc[v]
        s.mesh.recv[i][v] //= s.ctrl[i].send_to_inter_cgra_noc[v]

      # Tie off unused controller ports cleanly.
      s.ctrl[i].recv_from_tile_store_request_pkt.val  //= 0
      s.ctrl[i].recv_from_tile_store_request_pkt.msg  //= InterCgraPktType()
      s.ctrl[i].send_to_sram_store_request_from_noc.rdy //= 1
      s.ctrl[i].send_to_im2col_engine_pkt.rdy         //= 0
      s.ctrl[i].recv_from_im2col_pkt.val              //= 0
      s.ctrl[i].recv_from_im2col_pkt.msg              //= IntraCgraPktType()
      s.ctrl[i].dma_cmd.rdy                           //= 0
      s.ctrl[i].dma_done.val                          //= 0
      s.ctrl[i].dma_done.msg                          //= mk_dma_done()()
      s.ctrl[i].recv_from_dma_spm_wr_req.val          //= 0
      s.ctrl[i].recv_from_dma_spm_wr_req.msg          //= mk_dma_spm_write_req()()
      s.ctrl[i].recv_from_dma_spm_rd_req.val          //= 0
      s.ctrl[i].recv_from_dma_spm_rd_req.msg          //= mk_dma_spm_read_req()()
      s.ctrl[i].send_to_dma_spm_rd_resp.rdy           //= 0

      if i != 0:
        s.ctrl[i].recv_from_ctrl_ring_pkt.val         //= 0
        s.ctrl[i].recv_from_ctrl_ring_pkt.msg         //= IntraCgraPktType()
        s.ctrl[i].recv_from_tile_load_request_pkt.val //= 0
        s.ctrl[i].recv_from_tile_load_request_pkt.msg //= InterCgraPktType()
      if i != 1:
        c = s.ctrl[i]
        c.recv_from_tile_load_response_pkt.val   //= 0
        c.recv_from_tile_load_response_pkt.msg   //= InterCgraPktType()
        c.send_to_sram_load_request_from_noc.rdy //= 1
        c.send_to_ctrl_ring_pkt.rdy              //= 1
      if i != 0:
        s.ctrl[i].send_to_tile_load_response.rdy        //= 1

    # Permanently backpressure VC1 request sink on CGRA 1!
    s.ctrl[1].send_to_sram_load_request_from_noc.rdy //= 0

    # CGRA 0 floods VC1 with 12 remote load requests to CGRA 1 (addr 16..27).
    req_pkts = [
      InterCgraPktType(
        0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
        CgraPayloadType( CMD_LOAD_REQUEST, DataType( 0, 1 ), 16 + k, 0, 0, 0 ),
      )
      for k in range( 12 )
    ]
    s.req_src = StreamSrcRTL( InterCgraPktType, req_pkts )
    s.req_src.send //= s.ctrl[0].recv_from_tile_load_request_pkt

    # After VC1 saturates (cycle 12+), CGRA 0 sends 4 VC0 CMD_LAUNCH
    # packets to CGRA 1, and CGRA 1 sends 4 VC2 CMD_LOAD_RESPONSE packets
    # back to CGRA 0. Both must drain completely despite stalled VC1.
    ctrl_pkts = [
      IntraCgraPktType(
        4, k, 0, 1, 0, 0, 1, 0, 0, 0,
        CgraPayloadType( CMD_LAUNCH, DataType( k, 1 ), 0, 0, 0, 0 ),
      )
      for k in range( 4 )
    ]
    resp_pkts = [
      InterCgraPktType(
        1, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0,
        CgraPayloadType(
          CMD_LOAD_RESPONSE, DataType( 0x200 + k, 1 ), 16 + k, 0, 0, 0
        ),
      )
      for k in range( 4 )
    ]

    s.ctrl_src = StreamSrcRTL( IntraCgraPktType, ctrl_pkts, initial_delay = 12 )
    s.ctrl_snk = StreamSinkRTL( IntraCgraPktType, ctrl_pkts )
    s.resp_src = StreamSrcRTL( InterCgraPktType, resp_pkts, initial_delay = 12 )
    s.resp_snk = StreamSinkRTL( InterCgraPktType, resp_pkts )

    c0 = s.ctrl[0]
    c1 = s.ctrl[1]
    s.ctrl_src.send               //= c0.recv_from_ctrl_ring_pkt
    c1.send_to_ctrl_ring_pkt      //= s.ctrl_snk.recv
    s.resp_src.send               //= c1.recv_from_tile_load_response_pkt
    c0.send_to_tile_load_response //= s.resp_snk.recv

  def done( s ):
    return (
      s.ctrl_src.done() and s.ctrl_snk.done() and
      s.resp_src.done() and s.resp_snk.done()
    )

  def line_trace( s ):
    return s.mesh.line_trace()


def test_vc_mesh_ctrl_and_resp_bypass_blocked_req_vc( cmdline_opts ):
  th = StalledReqVcHarness()
  th.elaborate()
  th.mesh.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER' ],
  )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'mesh' ] )
  finished, cycles = run_bounded_sim( th, max_cycles = 200 )
  assert finished, (
    f"VC0 Ctrl or VC2 Resp was blocked by permanently stalled VC1 "
    f"after {cycles} cycles!"
  )


#-------------------------------------------------------------------------
# Test 5: Native 1x1 and 1x2 MeshNetworkCreditRTL support (PR #49)
#-------------------------------------------------------------------------

@pytest.mark.parametrize( 'ncols, nrows', [ ( 1, 1 ), ( 2, 1 ) ] )
def test_vc_mesh_1d_and_1x1_native( cmdline_opts, ncols, nrows ):
  th = MutualRemoteLoadHarness(
    ncols           = ncols,
    nrows           = nrows,
    num_rd_tiles    = 2,
    burst_per_port  = 6,
    use_vc_mesh     = True,
    num_noc_vcs     = NOC_NUM_VCS,
    noc_credit_line = 2,
    noc_chl_lat     = 0,
  )
  th.elaborate()
  th.dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER' ],
  )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  finished, cycles = run_bounded_sim( th, max_cycles = 400 )
  assert finished, (
    f"{ncols}x{nrows} credit VC mesh failed to finish in {cycles} cycles!"
  )


#-------------------------------------------------------------------------
# Test 6: Explicit Verilog translation for yosys-slang synthesis smoke test
#-------------------------------------------------------------------------

def test_vc_mesh_synth_translation( cmdline_opts ):
  (
    _, _, _, _, InterCgraPktType, _, _, _,
  ) = mk_cluster_types( ncols = 2, nrows = 2, num_tiles = 4, num_rd_tiles = 3 )
  MeshPos = mk_mesh_pos( 2, 2 )

  dut = MeshNetworkCreditRTL(
    InterCgraPktType, MeshPos, ncols = 2, nrows = 2,
    vc = NOC_NUM_VCS, credit_line = 2,
  )
  dut.elaborate()
  dut.set_metadata( VerilogTranslationPass.enable, True )
  dut.set_metadata(
    VerilogTranslationPass.explicit_module_name,
    'MeshNetworkCreditRTL__synth',
  )
  dut.set_metadata(
    VerilogTranslationPass.explicit_file_name,
    'MeshNetworkCreditRTL__synth__pickled.v',
  )
  dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER' ],
  )
  dut.apply( VerilogTranslationPass() )


#-------------------------------------------------------------------------
# Test 7: Multi-flit credit-based VC mesh deadlock freedom (#59)
#-------------------------------------------------------------------------

@pytest.mark.parametrize(
  'noc_flit_width, noc_chl_lat, noc_credit_line',
  [
    ( 64, 0, 2 ),
    ( 32, 0, 2 ),
    ( 64, 1, 4 ),
  ],
)
def test_mflit_mesh_deadlock_passes(
  cmdline_opts, noc_flit_width, noc_chl_lat, noc_credit_line,
):
  th = MutualRemoteLoadHarness(
    ncols           = 2,
    nrows           = 2,
    num_rd_tiles    = 3,
    burst_per_port  = 14,
    use_vc_mesh     = True,
    num_noc_vcs     = NOC_NUM_VCS,
    noc_credit_line = noc_credit_line,
    noc_chl_lat     = noc_chl_lat,
    noc_flit_width  = noc_flit_width,
  )
  th.elaborate()
  th.dut.set_metadata(
    VerilogVerilatorImportPass.vl_Wno_list,
    [ 'UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER' ],
  )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  finished, cycles = run_bounded_sim( th, max_cycles = 2500 )
  assert finished, (
    f"Multi-flit VC mesh (w={noc_flit_width}, lat={noc_chl_lat}, "
    f"credit={noc_credit_line}) failed to drain within {cycles} cycles!"
  )

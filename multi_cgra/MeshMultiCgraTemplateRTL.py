"""
==========================================================================
MeshMultiCgraTemplateRTL.py
==========================================================================
Heterogeneous multi-CGRA mesh template supporting per-CGRA tile/FU/link
configurations and optional dedicated NoCHostBridgeRTL host slot(s).

Author : Cheng Tan, Yanghui Ou
  Date : Jan 10, 2025; Dec 25, 2026
"""

from typing import List

from pymtl3_net.meshnet import MeshNetworkCreditRTL
from pymtl3_net.meshnet.MeshNetworkRTL import MeshNetworkRTL
from pymtl3_net.ocnlib.ifcs.positions import mk_mesh_pos

from ..cgra.CgraTemplateRTL import CgraTemplateRTL, map_fu2rtl
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.messages import *
from ..lib.opt_type import *
from ..lib.util.common import NOC_NUM_VCS
from ..lib.util.data_struct_attr import *
from ..noc.NoCHostBridgeRTL import NoCHostBridgeRTL
from ..noc.NoCHostTapRTL import NoCHostTapRTL
from .reduce import has_remote_reduce


class MeshMultiCgraTemplateRTL( Component ):

  def construct( s, CgraPayloadType,
                 cgra_rows, cgra_columns,
                 ctrl_mem_size, data_mem_size_global,
                 data_mem_size_per_bank, num_banks_per_cgra,
                 num_registers_per_reg_bank,
                 num_ctrl, total_steps, FunctionUnit, FuList,
                 controller2addr_map, id2ctrlMemSize_map, id2cgraSize_map,
                 id2validTiles, id2validLinks, id2dataSPM,
                 mem_access_is_combinational,
                 is_multi_cgra   = True,
                 use_vc_mesh     = True,
                 num_noc_vcs     = NOC_NUM_VCS,
                 noc_credit_line = 2,
                 noc_chl_lat     = 0,
                 host_node_ids   = None ):

    # Derives all types from CgraPayloadType.
    CgraDataType = CgraPayloadType.get_field_type( kAttrData )
    data_nbits   = CgraDataType.get_field_type( kAttrPayload ).nbits
    DmaDataType  = mk_dma_data( 128, 16, data_nbits )

    total_nodes   = cgra_rows * cgra_columns
    host_ids      = list( host_node_ids ) if host_node_ids else []
    host_node_set = set( host_ids )
    assert len( host_ids ) == len( host_node_set ), \
        'host_node_ids must not contain duplicates'
    assert all( 0 <= h < total_nodes for h in host_ids ), \
        f'host_node_ids must be within [0, {total_nodes})'
    assert len( host_ids ) < total_nodes, \
        'at least one mesh slot must remain a CGRA'
    stale_map_ids = host_node_set & set( controller2addr_map )
    assert not stale_map_ids, (
      f'controller2addr_map must not contain host slots: '
      f'{sorted( stale_map_ids )}'
    )

    cgra_ids = [ i for i in range( total_nodes ) if i not in host_node_set ]

    # In heterogeneous multi-CGRA architectures, CtrlPktType and
    # NocPktType accommodate the largest CGRA shape for uniform width.
    cgra_size: List[List[int]] = [ id2cgraSize_map[cid] for cid in cgra_ids ]
    max_per_cgra_rows, max_per_cgra_cols = max(
      cgra_size, key = lambda x: x[0] * x[1]
    )
    max_num_tiles    = max_per_cgra_rows * max_per_cgra_cols
    max_num_rd_tiles = max(
      id2dataSPM[cid].getNumOfValidReadPorts() for cid in cgra_ids
    )
    max_num_wr_tiles = max(
      id2dataSPM[cid].getNumOfValidWritePorts() for cid in cgra_ids
    )

    CtrlPktType = mk_intra_cgra_pkt( cgra_columns, cgra_rows,
                                     max_num_tiles, CgraPayloadType )
    NocPktType  = mk_inter_cgra_pkt( cgra_columns, cgra_rows,
                                     max_num_tiles, max_num_rd_tiles,
                                     CgraPayloadType )

    s.num_cgras  = len( cgra_ids )
    s.num_nodes  = total_nodes
    DataAddrType = mk_bits( clog2( data_mem_size_global ) )
    cgra_noc_vcs = num_noc_vcs if use_vc_mesh else 1

    idTo2d_map = {
      r * cgra_columns + c: ( c, r )
      for r in range( cgra_rows )
      for c in range( cgra_columns )
    }

    # Interface (scalar for 1 host, per-host list for multi-host).
    if len( host_ids ) > 1:
      s.recv_from_cpu_pkt = [
        RecvIfcRTL( CtrlPktType ) for _ in range( len( host_ids ) )
      ]
      s.send_to_cpu_pkt   = [
        SendIfcRTL( CtrlPktType ) for _ in range( len( host_ids ) )
      ]
    else:
      s.recv_from_cpu_pkt = RecvIfcRTL( CtrlPktType )
      s.send_to_cpu_pkt   = SendIfcRTL( CtrlPktType )

    def tile_fus(cid):
      return (map_fu2rtl(tile.getAllValidFuTypes()) for tile in id2validTiles[cid])

    remote_reduce = has_remote_reduce(s, cgra_ids, tile_fus)

    # Components: pure CPU-port-free CGRAs on all CGRA slots.
    s.cgra = [
      CgraTemplateRTL(
        CgraPayloadType,
        cgra_rows, cgra_columns,
        id2cgraSize_map[cid][0], id2cgraSize_map[cid][1],
        id2ctrlMemSize_map[cid],
        data_mem_size_global,
        data_mem_size_per_bank,
        num_banks_per_cgra,
        num_registers_per_reg_bank,
        num_ctrl, total_steps,
        mem_access_is_combinational,
        FunctionUnit, FuList,
        id2validTiles[cid], id2validLinks[cid], id2dataSPM[cid],
        controller2addr_map, idTo2d_map,
        is_multi_cgra, cid,
        max_per_cgra_rows, max_per_cgra_cols,
        max_num_rd_tiles, max_num_wr_tiles,
        DmaDataType = DmaDataType,
        num_noc_vcs = cgra_noc_vcs,
        remote_reduce = remote_reduce,
      )
      for cid in cgra_ids
    ]

    cgra_by_id = { cid: s.cgra[idx] for idx, cid in enumerate( cgra_ids ) }
    for cid, cgra_inst in cgra_by_id.items():
      cgra_inst.cgra_id       //= cid
      cgra_inst.address_lower //= DataAddrType( controller2addr_map[cid][0] )
      cgra_inst.address_upper //= DataAddrType( controller2addr_map[cid][1] )

    # Inter-CGRA NoC (#397): pymtl3-net@c7b3d11 natively supports
    # 1x1, 1xN, Nx1, and MxN in both MeshNetworkCreditRTL and
    # MeshNetworkRTL, eliminating the legacy Mesh/Ring/Queue fallback.
    MeshPos = mk_mesh_pos( cgra_columns, cgra_rows )
    if use_vc_mesh:
      mesh = MeshNetworkCreditRTL(
        NocPktType, MeshPos, cgra_columns, cgra_rows,
        vc = num_noc_vcs, credit_line = noc_credit_line,
      )
      if noc_chl_lat > 0 and total_nodes > 1:
        mesh.set_param( 'top.channels*.construct', latency = noc_chl_lat )
      s.mesh = mesh
    else:
      s.mesh = MeshNetworkRTL(
        NocPktType, MeshPos, cgra_columns, cgra_rows, 1
      )

    def _wire_mesh_node( nid, node_recv, node_send ):
      if use_vc_mesh:
        if cgra_noc_vcs == 1:
          s.mesh.send[nid][0] //= node_recv
          s.mesh.recv[nid][0] //= node_send
        else:
          for v in range( cgra_noc_vcs ):
            s.mesh.send[nid][v] //= node_recv[v]
            s.mesh.recv[nid][v] //= node_send[v]
      else:
        s.mesh.send[nid] //= node_recv
        s.mesh.recv[nid] //= node_send

    # Host bridge attachment:
    #   - Dedicated router slot(s) when host_node_ids is provided.
    #   - Co-located at terminal 0 via NoCHostTapRTL when all CGRAs.
    if host_ids:
      s.host_bridge = [
        NoCHostBridgeRTL(
          NocPktType, cgra_rows, cgra_columns, max_num_tiles,
          controller2addr_map, idTo2d_map, num_noc_vcs = cgra_noc_vcs,
        )
        for _ in host_ids
      ]
      for k, h in enumerate( host_ids ):
        s.host_bridge[k].node_id //= h
        _wire_mesh_node(
          h,
          s.host_bridge[k].recv_from_inter_cgra_noc,
          s.host_bridge[k].send_to_inter_cgra_noc,
        )
        if len( host_ids ) == 1:
          s.recv_from_cpu_pkt //= s.host_bridge[0].recv_from_cpu_pkt
          s.send_to_cpu_pkt   //= s.host_bridge[0].send_to_cpu_pkt
        else:
          s.recv_from_cpu_pkt[k] //= s.host_bridge[k].recv_from_cpu_pkt
          s.send_to_cpu_pkt[k]   //= s.host_bridge[k].send_to_cpu_pkt

      for cid, cgra_inst in cgra_by_id.items():
        _wire_mesh_node(
          cid,
          cgra_inst.recv_from_inter_cgra_noc,
          cgra_inst.send_to_inter_cgra_noc,
        )
    else:
      s.host_bridge = NoCHostBridgeRTL(
        NocPktType, cgra_rows, cgra_columns, max_num_tiles,
        controller2addr_map, idTo2d_map, num_noc_vcs = cgra_noc_vcs,
      )
      s.host_tap    = NoCHostTapRTL(
        NocPktType, max_num_tiles, cgra_rows, cgra_columns,
        num_noc_vcs = cgra_noc_vcs, has_mesh = True,
      )
      hb = s.host_bridge
      ht = s.host_tap
      c0 = cgra_by_id[0]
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

      _wire_mesh_node( 0, s.host_tap.recv_from_mesh, s.host_tap.send_to_mesh )
      for cid in range( 1, total_nodes ):
        _wire_mesh_node(
          cid,
          cgra_by_id[cid].recv_from_inter_cgra_noc,
          cgra_by_id[cid].send_to_inter_cgra_noc,
        )

    # Connects the tiles on the boundary of each two adjacent CGRAs.
    for cgra_row in range( cgra_rows ):
      for cgra_col in range( cgra_columns ):
        idx = cgra_row * cgra_columns + cgra_col
        if idx in host_node_set:
          continue
        cur              = cgra_by_id[idx]
        per_cgra_rows    = id2cgraSize_map[idx][0]
        per_cgra_columns = id2cgraSize_map[idx][1]

        # North-South boundaries.
        south_idx = idx - cgra_columns
        if cgra_row > 0 and south_idx not in host_node_set:
          south             = cgra_by_id[south_idx]
          per_neighbor_cols = id2cgraSize_map[south_idx][1]
          shared_cols       = min( per_cgra_columns, per_neighbor_cols )
          for tile_col in range( shared_cols ):
            cur.send_data_on_boundary_south[tile_col] //= (
              south.recv_data_on_boundary_north[tile_col]
            )
            cur.recv_data_on_boundary_south[tile_col] //= (
              south.send_data_on_boundary_north[tile_col]
            )
          for tile_col in range( shared_cols, per_cgra_columns ):
            cur.send_data_on_boundary_south[tile_col].rdy //= 0
            cur.recv_data_on_boundary_south[tile_col].val //= 0
            cur.recv_data_on_boundary_south[tile_col].msg //= CgraDataType()
          for tile_col in range( shared_cols, per_neighbor_cols ):
            south.send_data_on_boundary_north[tile_col].rdy //= 0
            south.recv_data_on_boundary_north[tile_col].val //= 0
            south.recv_data_on_boundary_north[tile_col].msg //= CgraDataType()
        else:
          for tile_col in range( per_cgra_columns ):
            cur.recv_data_on_boundary_south[tile_col].val //= 0
            cur.recv_data_on_boundary_south[tile_col].msg //= CgraDataType()
            cur.send_data_on_boundary_south[tile_col].rdy //= 0

        north_idx = idx + cgra_columns
        if cgra_row == cgra_rows - 1 or north_idx in host_node_set:
          for tile_col in range( per_cgra_columns ):
            cur.recv_data_on_boundary_north[tile_col].val //= 0
            cur.recv_data_on_boundary_north[tile_col].msg //= CgraDataType()
            cur.send_data_on_boundary_north[tile_col].rdy //= 0

        # East-West boundaries.
        west_idx = idx - 1
        if cgra_col > 0 and west_idx not in host_node_set:
          west              = cgra_by_id[west_idx]
          per_neighbor_rows = id2cgraSize_map[west_idx][0]
          shared_rows       = min( per_cgra_rows, per_neighbor_rows )
          for tile_row in range( shared_rows ):
            cur.send_data_on_boundary_west[tile_row] //= (
              west.recv_data_on_boundary_east[tile_row]
            )
            cur.recv_data_on_boundary_west[tile_row] //= (
              west.send_data_on_boundary_east[tile_row]
            )
          for tile_row in range( shared_rows, per_cgra_rows ):
            cur.send_data_on_boundary_west[tile_row].rdy //= 0
            cur.recv_data_on_boundary_west[tile_row].val //= 0
            cur.recv_data_on_boundary_west[tile_row].msg //= CgraDataType()
          for tile_row in range( shared_rows, per_neighbor_rows ):
            west.send_data_on_boundary_east[tile_row].rdy //= 0
            west.recv_data_on_boundary_east[tile_row].val //= 0
            west.recv_data_on_boundary_east[tile_row].msg //= CgraDataType()
        else:
          for tile_row in range( per_cgra_rows ):
            cur.recv_data_on_boundary_west[tile_row].val //= 0
            cur.recv_data_on_boundary_west[tile_row].msg //= CgraDataType()
            cur.send_data_on_boundary_west[tile_row].rdy //= 0

        east_idx = idx + 1
        if cgra_col == cgra_columns - 1 or east_idx in host_node_set:
          for tile_row in range( per_cgra_rows ):
            cur.recv_data_on_boundary_east[tile_row].val //= 0
            cur.recv_data_on_boundary_east[tile_row].msg //= CgraDataType()
            cur.send_data_on_boundary_east[tile_row].rdy //= 0

        # Ground padding boundary ports when smaller than largest CGRA.
        if per_cgra_rows < max_per_cgra_rows:
          for tile_row in range( per_cgra_rows, max_per_cgra_rows ):
            cur.send_data_on_boundary_west[tile_row].rdy //= 0
            cur.recv_data_on_boundary_west[tile_row].val //= 0
            cur.recv_data_on_boundary_west[tile_row].msg //= CgraDataType()
        if per_cgra_columns < max_per_cgra_cols:
          for tile_col in range( per_cgra_columns, max_per_cgra_cols ):
            cur.send_data_on_boundary_south[tile_col].rdy //= 0
            cur.recv_data_on_boundary_south[tile_col].val //= 0
            cur.recv_data_on_boundary_south[tile_col].msg //= CgraDataType()

  def line_trace( s ):
    res = "||\n".join([
      ( f"\n\n[cgra_{i}: " ) + x.line_trace()
      for i, x in enumerate( s.cgra )
    ])
    if hasattr( s, 'mesh' ):
      res += " ## mesh: " + s.mesh.line_trace()
    return res

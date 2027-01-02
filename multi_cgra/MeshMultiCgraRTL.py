"""
==========================================================================
MeshMultiCgraRTL.py
==========================================================================
Mesh connecting multiple CGRAs (and optional dedicated NoCHostBridgeRTL
host nodes).

When `host_node_ids` is provided (e.g., `[0]` or `[0, 3]`), each listed
mesh slot instantiates a standalone NoCHostBridgeRTL directly on its
router port (ESP-style dedicated host tile; all remaining slots are
identical CPU-port-free CGRAs).

When `host_node_ids` is None (legacy default for existing all-CGRA grids),
all `cgra_rows * cgra_columns` slots are CPU-port-free CGRAs and a single
NoCHostBridgeRTL shares mesh terminal 0 with CGRA 0 via NoCHostTapRTL.

Author : Cheng Tan, Yanghui Ou
  Date : Jan 8, 2025; Dec 25, 2026
"""

from pymtl3_net.meshnet import MeshNetworkCreditRTL
from pymtl3_net.meshnet.MeshNetworkRTL import MeshNetworkRTL
from pymtl3_net.ocnlib.ifcs.positions import mk_mesh_pos

from ..cgra.CgraRTL import CgraRTL
from ..cgra.CgraWithContextSwitchRTL import CgraWithContextSwitchRTL
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.messages import *
from ..lib.opt_type import *
from ..lib.util.common import NOC_NUM_VCS
from ..lib.util.data_struct_attr import *
from ..noc.NoCHostBridgeRTL import NoCHostBridgeRTL
from ..noc.NoCHostTapRTL import NoCHostTapRTL
from ..noc.NoCMflitMeshRTL import NoCMflitMeshRTL
from .reduce import has_remote_reduce


class MeshMultiCgraRTL( Component ):

  def construct( s, CgraPayloadType, cgra_rows, cgra_columns,
                 tile_rows, tile_columns,
                 ctrl_mem_size, data_mem_size_global,
                 data_mem_size_per_bank, num_banks_per_cgra,
                 num_registers_per_reg_bank,
                 num_ctrl, total_steps,
                 mem_access_is_combinational,
                 FunctionUnit, FuList, per_cgra_topology,
                 controller2addr_map,
                 support_task_switching = False,
                 use_vc_mesh            = True,
                 num_noc_vcs            = NOC_NUM_VCS,
                 noc_credit_line        = 2,
                 noc_chl_lat            = 0,
                 noc_flit_width         = None,
                 host_node_ids          = None ):

    # Derives all types from CgraPayloadType.
    CgraDataType = CgraPayloadType.get_field_type( kAttrData )

    num_tiles    = tile_rows * tile_columns
    num_rd_tiles = tile_rows + tile_columns - 1

    CtrlPktType = mk_intra_cgra_pkt( cgra_columns, cgra_rows,
                                     num_tiles, CgraPayloadType )
    NocPktType  = mk_inter_cgra_pkt( cgra_columns, cgra_rows,
                                     num_tiles, num_rd_tiles,
                                     CgraPayloadType )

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

    cgra_ids = [
      i for i in range( total_nodes ) if i not in host_node_set
    ]
    s.num_cgras   = len( cgra_ids )
    s.num_nodes   = total_nodes
    s.num_tiles   = num_tiles
    DataAddrType  = mk_bits( clog2( data_mem_size_global ) )
    MeshPos       = mk_mesh_pos( cgra_columns, cgra_rows )
    cgra_noc_vcs  = num_noc_vcs if use_vc_mesh else 1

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

    remote_reduce = has_remote_reduce(s, cgra_ids, lambda cid: [FuList] * num_tiles)

    # Components: pure CPU-port-free CGRAs on all CGRA slots.
    if support_task_switching:
      s.cgra = [
        CgraWithContextSwitchRTL(
          CgraPayloadType, cgra_rows, cgra_columns,
          tile_columns, tile_rows,
          ctrl_mem_size, data_mem_size_global,
          data_mem_size_per_bank, num_banks_per_cgra,
          num_registers_per_reg_bank,
          num_ctrl, total_steps,
          mem_access_is_combinational,
          FunctionUnit, FuList, per_cgra_topology,
          controller2addr_map, idTo2d_map,
          num_noc_vcs = cgra_noc_vcs,
          cgra_id = cid, remote_reduce = remote_reduce,
        )
        for cid in cgra_ids
      ]
    else:
      s.cgra = [
        CgraRTL(
          CgraPayloadType, cgra_rows, cgra_columns,
          tile_columns, tile_rows,
          ctrl_mem_size, data_mem_size_global,
          data_mem_size_per_bank, num_banks_per_cgra,
          num_registers_per_reg_bank,
          num_ctrl, total_steps,
          mem_access_is_combinational,
          FunctionUnit, FuList, per_cgra_topology,
          controller2addr_map, idTo2d_map,
          has_ctrl_ring = True,
          num_noc_vcs   = cgra_noc_vcs,
          cgra_id = cid, remote_reduce = remote_reduce,
        )
        for cid in cgra_ids
      ]

    cgra_by_id = { cid: s.cgra[idx] for idx, cid in enumerate( cgra_ids ) }
    for cid, cgra_inst in cgra_by_id.items():
      cgra_inst.cgra_id       //= cid
      cgra_inst.address_lower //= DataAddrType( controller2addr_map[cid][0] )
      cgra_inst.address_upper //= DataAddrType( controller2addr_map[cid][1] )

    # Inter-CGRA NoC: credit-based multi-VC mesh by default (#397), with
    # optional fixed-width multi-flit transport (#59) behind
    # noc_flit_width != None, and legacy single-VC MeshNetworkRTL
    # retained behind use_vc_mesh = False.
    assert noc_flit_width is None or use_vc_mesh, \
        'noc_flit_width requires use_vc_mesh = True'
    if use_vc_mesh:
      if noc_flit_width is not None:
        s.mesh = NoCMflitMeshRTL(
          NocPktType, MeshPos, cgra_columns, cgra_rows,
          vc          = num_noc_vcs,
          credit_line = noc_credit_line,
          flit_width  = noc_flit_width,
          chl_lat     = noc_chl_lat,
        )
      else:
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
          NocPktType, cgra_rows, cgra_columns, num_tiles,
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
        NocPktType, cgra_rows, cgra_columns, num_tiles,
        controller2addr_map, idTo2d_map, num_noc_vcs = cgra_noc_vcs,
      )
      s.host_tap    = NoCHostTapRTL(
        NocPktType, num_tiles, cgra_rows, cgra_columns,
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
        cur = cgra_by_id[idx]

        south_idx = ( cgra_row - 1 ) * cgra_columns + cgra_col
        if cgra_row != 0 and south_idx not in host_node_set:
          south = cgra_by_id[south_idx]
          for tile_col in range( tile_columns ):
            cur.send_data_on_boundary_south[tile_col] //= (
              south.recv_data_on_boundary_north[tile_col]
            )
            cur.recv_data_on_boundary_south[tile_col] //= (
              south.send_data_on_boundary_north[tile_col]
            )
        else:
          for tile_col in range( tile_columns ):
            cur.send_data_on_boundary_south[tile_col].rdy //= 0
            cur.recv_data_on_boundary_south[tile_col].val //= 0
            cur.recv_data_on_boundary_south[tile_col].msg //= CgraDataType()

        north_idx = ( cgra_row + 1 ) * cgra_columns + cgra_col
        if cgra_row == cgra_rows - 1 or north_idx in host_node_set:
          for tile_col in range( tile_columns ):
            cur.send_data_on_boundary_north[tile_col].rdy //= 0
            cur.recv_data_on_boundary_north[tile_col].val //= 0
            cur.recv_data_on_boundary_north[tile_col].msg //= CgraDataType()

        west_idx = idx - 1
        if cgra_col != 0 and west_idx not in host_node_set:
          west = cgra_by_id[west_idx]
          for tile_row in range( tile_rows ):
            cur.send_data_on_boundary_west[tile_row] //= (
              west.recv_data_on_boundary_east[tile_row]
            )
            cur.recv_data_on_boundary_west[tile_row] //= (
              west.send_data_on_boundary_east[tile_row]
            )
        else:
          for tile_row in range( tile_rows ):
            cur.send_data_on_boundary_west[tile_row].rdy //= 0
            cur.recv_data_on_boundary_west[tile_row].val //= 0
            cur.recv_data_on_boundary_west[tile_row].msg //= CgraDataType()

        east_idx = idx + 1
        if cgra_col == cgra_columns - 1 or east_idx in host_node_set:
          for tile_row in range( tile_rows ):
            cur.send_data_on_boundary_east[tile_row].rdy //= 0
            cur.recv_data_on_boundary_east[tile_row].val //= 0
            cur.recv_data_on_boundary_east[tile_row].msg //= CgraDataType()

  def line_trace( s ):
    res = "||\n".join([
      ( f"\n\n[cgra_{i}: " ) + x.line_trace()
      for i, x in enumerate( s.cgra )
    ])
    res += " ## mesh: " + s.mesh.line_trace()
    return res

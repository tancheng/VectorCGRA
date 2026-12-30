"""
==========================================================================
NoCHostTapRTL.py
==========================================================================
Per-VC terminal tap connecting a NoCHostBridgeRTL alongside a CGRA node
for two backward-compatible topologies:
  - Standalone single-CGRA mode (has_mesh = False): 2x2 per-VC XbarRTL
    connecting Host <-> CGRA with local CGRA self-loopback (for Im2col
    preload and single-CGRA global reduction).
  - Co-located multi-CGRA slot-0 mode (has_mesh = True): 3x3 per-VC
    XbarRTL sharing a single mesh/ring terminal between Host and the
    node in slot 0 when no dedicated host slot is used. The "cgra" side
    may be a CGRA or a NoC accelerator node (#412): routing only reads
    dst, the opcode and dst_tile_id.

Each VC instantiates an independent XbarRTL so cross-VC isolation and
deadlock freedom are preserved identically to dedicated router slots.
Dedicated ESP-style host-bridge router slots (host_node_ids != None)
connect NoCHostBridgeRTL directly to the mesh and do not use this tap.

Author : Yanghui Ou
  Date : Dec 25, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3_net.xbar.XbarRTL import XbarRTL

from ..lib.cmd_type import CMD_COMPLETE, CMD_DMA_DONE, CMD_LOAD_RESPONSE
from ..lib.messages import mk_cgra_id_type


#-------------------------------------------------------------------------
# Helper: wrapper packet for XbarRTL routing
#-------------------------------------------------------------------------

def mk_host_tap_pkt( InterCgraPktType, num_ports ):
  DstType = mk_bits( max( clog2( num_ports ), 1 ) )
  name    = f'HostTapPkt_{num_ports}_{InterCgraPktType.__name__}'

  def str_func( s ):
    return f'dst={s.dst}|{s.pkt}'

  return mk_bitstruct(
    name,
    {
      'dst': DstType,
      'pkt': InterCgraPktType,
    },
    namespace = { '__str__': str_func },
  )


#-------------------------------------------------------------------------
# NoCHostTapRTL
#-------------------------------------------------------------------------

class NoCHostTapRTL( Component ):

  def construct( s,
                 InterCgraPktType,
                 num_tiles,
                 multi_cgra_rows,
                 multi_cgra_columns,
                 num_noc_vcs = 1,
                 has_mesh    = True ):

    assert num_noc_vcs in ( 1, 2, 3 ), \
        'num_noc_vcs must be 1 (legacy), 2 (ctrl+req/resp), or 3 (ctrl/req/resp)'
    s.num_noc_vcs = num_noc_vcs
    s.has_mesh    = has_mesh

    CgraIdType = mk_cgra_id_type( multi_cgra_columns, multi_cgra_rows )
    num_ports  = 3 if has_mesh else 2
    TapDstType = mk_bits( max( clog2( num_ports ), 1 ) )
    TapPktType = mk_host_tap_pkt( InterCgraPktType, num_ports )

    kPortHost = 0
    kPortCgra = 1
    kPortMesh = 2

    #---------------------------------------------------------------------
    # Interfaces
    #---------------------------------------------------------------------

    if has_mesh:
      s.tap_node_id = InPort( CgraIdType )

    if num_noc_vcs == 1:
      s.recv_from_host = RecvIfcRTL( InterCgraPktType )
      s.send_to_host   = SendIfcRTL( InterCgraPktType )
      s.recv_from_cgra = RecvIfcRTL( InterCgraPktType )
      s.send_to_cgra   = SendIfcRTL( InterCgraPktType )
      if has_mesh:
        s.recv_from_mesh = RecvIfcRTL( InterCgraPktType )
        s.send_to_mesh   = SendIfcRTL( InterCgraPktType )
    else:
      s.recv_from_host = [
        RecvIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]
      s.send_to_host   = [
        SendIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]
      s.recv_from_cgra = [
        RecvIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]
      s.send_to_cgra   = [
        SendIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]
      if has_mesh:
        s.recv_from_mesh = [
          RecvIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
        ]
        s.send_to_mesh   = [
          SendIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
        ]

    #---------------------------------------------------------------------
    # Independent per-VC XbarRTL instances
    #---------------------------------------------------------------------

    s.xbar = [
      XbarRTL( TapPktType, num_ports, num_ports )
      for _ in range( num_noc_vcs )
    ]

    s.host_in_msg = [ Wire( InterCgraPktType ) for _ in range( num_noc_vcs ) ]
    s.cgra_in_msg = [ Wire( InterCgraPktType ) for _ in range( num_noc_vcs ) ]
    s.dst_host    = [ Wire( TapDstType )       for _ in range( num_noc_vcs ) ]
    s.dst_cgra    = [ Wire( TapDstType )       for _ in range( num_noc_vcs ) ]
    if has_mesh:
      s.mesh_in_msg = [
        Wire( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]
      s.dst_mesh    = [ Wire( TapDstType ) for _ in range( num_noc_vcs ) ]

    for v in range( num_noc_vcs ):
      h_in  = s.recv_from_host if num_noc_vcs == 1 else s.recv_from_host[v]
      h_out = s.send_to_host   if num_noc_vcs == 1 else s.send_to_host[v]
      c_in  = s.recv_from_cgra if num_noc_vcs == 1 else s.recv_from_cgra[v]
      c_out = s.send_to_cgra   if num_noc_vcs == 1 else s.send_to_cgra[v]

      s.host_in_msg[v]                  //= h_in.msg
      s.xbar[v].recv[kPortHost].val     //= h_in.val
      h_in.rdy                          //= s.xbar[v].recv[kPortHost].rdy
      s.xbar[v].recv[kPortHost].msg.dst //= s.dst_host[v]
      s.xbar[v].recv[kPortHost].msg.pkt //= h_in.msg

      h_out.val                         //= s.xbar[v].send[kPortHost].val
      s.xbar[v].send[kPortHost].rdy     //= h_out.rdy
      h_out.msg                         //= s.xbar[v].send[kPortHost].msg.pkt

      s.cgra_in_msg[v]                  //= c_in.msg
      s.xbar[v].recv[kPortCgra].val     //= c_in.val
      c_in.rdy                          //= s.xbar[v].recv[kPortCgra].rdy
      s.xbar[v].recv[kPortCgra].msg.dst //= s.dst_cgra[v]
      s.xbar[v].recv[kPortCgra].msg.pkt //= c_in.msg

      c_out.val                         //= s.xbar[v].send[kPortCgra].val
      s.xbar[v].send[kPortCgra].rdy     //= c_out.rdy
      c_out.msg                         //= s.xbar[v].send[kPortCgra].msg.pkt

      if has_mesh:
        m_in  = s.recv_from_mesh if num_noc_vcs == 1 else s.recv_from_mesh[v]
        m_out = s.send_to_mesh   if num_noc_vcs == 1 else s.send_to_mesh[v]

        s.mesh_in_msg[v]                  //= m_in.msg
        s.xbar[v].recv[kPortMesh].val     //= m_in.val
        m_in.rdy                          //= s.xbar[v].recv[kPortMesh].rdy
        s.xbar[v].recv[kPortMesh].msg.dst //= s.dst_mesh[v]
        s.xbar[v].recv[kPortMesh].msg.pkt //= m_in.msg

        m_out.val                         //= s.xbar[v].send[kPortMesh].val
        s.xbar[v].send[kPortMesh].rdy     //= m_out.rdy
        m_out.msg                         //= s.xbar[v].send[kPortMesh].msg.pkt

    #---------------------------------------------------------------------
    # Route calculation per VC
    #---------------------------------------------------------------------

    if has_mesh:
      @update
      def up_tap_dst_mesh():
        for v in range( num_noc_vcs ):
          # Host -> local CGRA (dst == tap_node_id) or mesh.
          if s.host_in_msg[v].dst == s.tap_node_id:
            s.dst_host[v] @= TapDstType( kPortCgra )
          else:
            s.dst_host[v] @= TapDstType( kPortMesh )

          # CGRA -> Host (local host-bound), local CGRA loopback, or mesh.
          if s.cgra_in_msg[v].dst == s.tap_node_id:
            if ( ( s.cgra_in_msg[v].payload.cmd == CMD_COMPLETE ) |
                 ( s.cgra_in_msg[v].payload.cmd == CMD_DMA_DONE ) |
                 ( ( s.cgra_in_msg[v].payload.cmd == CMD_LOAD_RESPONSE ) &
                   ( s.cgra_in_msg[v].dst_tile_id == num_tiles ) ) ):
              s.dst_cgra[v] @= TapDstType( kPortHost )
            else:
              s.dst_cgra[v] @= TapDstType( kPortCgra )
          else:
            s.dst_cgra[v] @= TapDstType( kPortMesh )

          # Mesh -> Host (host-bound) or local CGRA.
          if ( ( s.mesh_in_msg[v].payload.cmd == CMD_COMPLETE ) |
               ( s.mesh_in_msg[v].payload.cmd == CMD_DMA_DONE ) |
               ( ( s.mesh_in_msg[v].payload.cmd == CMD_LOAD_RESPONSE ) &
                 ( s.mesh_in_msg[v].dst_tile_id == num_tiles ) ) ):
            s.dst_mesh[v] @= TapDstType( kPortHost )
          else:
            s.dst_mesh[v] @= TapDstType( kPortCgra )
    else:
      for v in range( num_noc_vcs ):
        s.dst_host[v] //= TapDstType( kPortCgra )

      @update
      def up_tap_dst_local():
        for v in range( num_noc_vcs ):
          if ( ( s.cgra_in_msg[v].payload.cmd == CMD_COMPLETE ) |
               ( s.cgra_in_msg[v].payload.cmd == CMD_DMA_DONE ) |
               ( ( s.cgra_in_msg[v].payload.cmd == CMD_LOAD_RESPONSE ) &
                 ( s.cgra_in_msg[v].dst_tile_id == num_tiles ) ) ):
            s.dst_cgra[v] @= TapDstType( kPortHost )
          else:
            s.dst_cgra[v] @= TapDstType( kPortCgra )

  def line_trace( s ):
    return ' | '.join([
      f'tap_vc{v}:{{{s.xbar[v].line_trace()}}}'
      for v in range( s.num_noc_vcs )
    ])

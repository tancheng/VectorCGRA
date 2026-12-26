"""
==========================================================================
NoCHostBridgeRTL.py
==========================================================================
Dedicated ESP-style host-bridge node composing the shared NoCNiRTL with
the host/CPU personality.

Plugs into any router slot on the inter-CGRA mesh (just like a CGRA or
accelerator node) so CGRA controllers remain purely CGRA-focused, node 0
is no longer special-cased, and multi-host or TileLink/AXI host bridges
(#398 Part C) have a clean socket.

Outbound (Host -> NoC):
  - CMD_LOAD_REQUEST / CMD_STORE_REQUEST -> NoCNiRTL Req VC (address-routed
    via addr2controller_lut, src_tile_id = num_tiles)
  - All other host commands (CMD_CONFIG*, CMD_CONST, CMD_LAUNCH,
    CMD_DMA_*, CMD_IM2COL_*, etc.) -> NoCNiRTL Ctrl VC (dst = dst_cgra_id)

Inbound (NoC -> Host, strict Resp > Ctrl priority):
  - Resp VC: CMD_LOAD_RESPONSE, CMD_DMA_DONE -> send_to_cpu_pkt
  - Ctrl VC: CMD_COMPLETE (and CMD_DMA_DONE fallback) -> send_to_cpu_pkt
  - Req VC and unrecognized opcodes drain automatically (serve_req = False)

Author : Yanghui Ou
  Date : Dec 25, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3.stdlib.stream.queues import NormalQueueRTL

from .NoCNiRTL import NoCNiRTL
from ..lib.cmd_type import (
  CMD_COMPLETE,
  CMD_DMA_DONE,
  CMD_LOAD_REQUEST,
  CMD_LOAD_RESPONSE,
  CMD_STORE_REQUEST,
)
from ..lib.messages import mk_cgra_id_type, mk_intra_cgra_pkt
from ..lib.util.common import NOC_NUM_VCS
from ..lib.util.data_struct_attr import kAttrCmd, kAttrPayload


#-------------------------------------------------------------------------
# NoCHostBridgeRTL
#-------------------------------------------------------------------------

class NoCHostBridgeRTL( Component ):

  def construct( s,
                 InterCgraPktType,
                 multi_cgra_rows,
                 multi_cgra_columns,
                 num_tiles,
                 controller2addr_map,
                 idTo2d_map,
                 num_noc_vcs = NOC_NUM_VCS ):

    assert num_noc_vcs in ( 1, 2, 3 ), \
        'num_noc_vcs must be 1 (legacy), 2 (ctrl+req/resp), or 3 (ctrl/req/resp)'
    s.num_noc_vcs = num_noc_vcs

    #---------------------------------------------------------------------
    # Derived types
    #---------------------------------------------------------------------

    CgraPayloadType  = InterCgraPktType.get_field_type( kAttrPayload )
    CmdType          = CgraPayloadType.get_field_type( kAttrCmd )
    CgraIdType       = mk_cgra_id_type( multi_cgra_columns, multi_cgra_rows )
    IntraCgraPktType = mk_intra_cgra_pkt( multi_cgra_columns,
                                          multi_cgra_rows,
                                          num_tiles,
                                          CgraPayloadType )

    #---------------------------------------------------------------------
    # Interfaces
    #---------------------------------------------------------------------

    s.node_id = InPort( CgraIdType )

    # Mesh-side per-VC interfaces (same socket as CGRA and accel nodes).
    if num_noc_vcs == 1:
      s.recv_from_inter_cgra_noc = RecvIfcRTL( InterCgraPktType )
      s.send_to_inter_cgra_noc   = SendIfcRTL( InterCgraPktType )
    else:
      s.recv_from_inter_cgra_noc = [
        RecvIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]
      s.send_to_inter_cgra_noc   = [
        SendIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
      ]

    # Host / CPU-facing packet queues.
    s.recv_from_cpu_pkt = RecvIfcRTL( IntraCgraPktType )
    s.send_to_cpu_pkt   = SendIfcRTL( IntraCgraPktType )

    #---------------------------------------------------------------------
    # Sub-components
    #---------------------------------------------------------------------

    s.ni = NoCNiRTL(
      InterCgraPktType,
      multi_cgra_rows,
      multi_cgra_columns,
      controller2addr_map,
      idTo2d_map,
      num_noc_vcs     = num_noc_vcs,
      num_ctrl_egress = 1,
      num_req_egress  = 1,
      num_resp_egress = 0,
      serve_ctrl      = True,
      serve_req       = False,
      serve_resp      = True,
    )
    s.ni.node_id //= s.node_id

    if num_noc_vcs == 1:
      s.recv_from_inter_cgra_noc //= s.ni.recv_from_inter_cgra_noc
      s.send_to_inter_cgra_noc   //= s.ni.send_to_inter_cgra_noc
    else:
      for v in range( num_noc_vcs ):
        s.recv_from_inter_cgra_noc[v] //= s.ni.recv_from_inter_cgra_noc[v]
        s.send_to_inter_cgra_noc[v]   //= s.ni.send_to_inter_cgra_noc[v]

    s.recv_from_cpu_pkt_queue = NormalQueueRTL( IntraCgraPktType )
    s.send_to_cpu_pkt_queue   = NormalQueueRTL( IntraCgraPktType )

    s.recv_from_cpu_pkt //= s.recv_from_cpu_pkt_queue.recv
    s.send_to_cpu_pkt   //= s.send_to_cpu_pkt_queue.send

    #---------------------------------------------------------------------
    # Plane 1: Host egress (recv_from_cpu_pkt -> NoCNiRTL Ctrl / Req)
    #---------------------------------------------------------------------

    s.cpu_cmd        = Wire( CmdType )
    s.cpu_is_mem_req = Wire( b1 )
    s.cpu_egress_msg = Wire( InterCgraPktType )

    s.cpu_cmd             //= s.recv_from_cpu_pkt_queue.send.msg.payload.cmd
    s.ni.recv_ctrl[0].msg //= s.cpu_egress_msg
    s.ni.recv_req[0].msg  //= s.cpu_egress_msg

    @update
    def up_host_to_ni_fwd():
      cpu_pkt = s.recv_from_cpu_pkt_queue.send.msg
      is_mem  = ( ( s.cpu_cmd == CMD_LOAD_REQUEST ) |
                  ( s.cpu_cmd == CMD_STORE_REQUEST ) )
      s.cpu_is_mem_req      @= is_mem
      s.ni.recv_ctrl[0].val @= s.recv_from_cpu_pkt_queue.send.val & ~is_mem
      s.ni.recv_req[0].val  @= s.recv_from_cpu_pkt_queue.send.val &  is_mem
      s.cpu_egress_msg      @= InterCgraPktType(
        s.node_id,
        cpu_pkt.dst_cgra_id,
        0, 0, 0, 0,
        num_tiles,
        cpu_pkt.dst,
        0,
        cpu_pkt.opaque,
        0,
        cpu_pkt.payload,
      )

    @update
    def up_host_to_ni_rdy():
      if s.cpu_is_mem_req:
        s.recv_from_cpu_pkt_queue.send.rdy @= s.ni.recv_req[0].rdy
      else:
        s.recv_from_cpu_pkt_queue.send.rdy @= s.ni.recv_ctrl[0].rdy

    #---------------------------------------------------------------------
    # Plane 2: Host ingress (NoCNiRTL Resp > Ctrl -> send_to_cpu_pkt)
    #---------------------------------------------------------------------

    s.resp_as_intra_pkt = Wire( IntraCgraPktType )
    s.resp_to_cpu       = Wire( b1 )
    s.resp_to_cpu_val   = Wire( b1 )

    s.ctrl_as_intra_pkt = Wire( IntraCgraPktType )
    s.ctrl_to_cpu       = Wire( b1 )

    @update
    def up_ni_resp_decode():
      pkt = s.ni.send_resp.msg
      cmd = pkt.payload.cmd
      s.resp_as_intra_pkt @= IntraCgraPktType(
        pkt.src_tile_id,
        pkt.dst_tile_id,
        pkt.src,
        pkt.dst,
        pkt.src_x,
        pkt.src_y,
        pkt.dst_x,
        pkt.dst_y,
        pkt.opaque,
        0,
        pkt.payload,
      )
      is_cpu_resp       = ( ( cmd == CMD_LOAD_RESPONSE ) |
                            ( cmd == CMD_DMA_DONE ) )
      s.resp_to_cpu     @= is_cpu_resp
      s.resp_to_cpu_val @= s.ni.send_resp.val & is_cpu_resp

    @update
    def up_ni_ctrl_decode():
      pkt = s.ni.send_ctrl.msg
      cmd = pkt.payload.cmd
      s.ctrl_as_intra_pkt @= IntraCgraPktType(
        pkt.src_tile_id,
        pkt.dst_tile_id,
        pkt.src,
        pkt.dst,
        pkt.src_x,
        pkt.src_y,
        pkt.dst_x,
        pkt.dst_y,
        pkt.opaque,
        0,
        pkt.payload,
      )
      s.ctrl_to_cpu @= ( ( cmd == CMD_COMPLETE ) |
                         ( cmd == CMD_DMA_DONE ) )

    @update
    def up_host_ingress_fwd():
      if s.resp_to_cpu_val:
        s.send_to_cpu_pkt_queue.recv.val @= b1(1)
        s.send_to_cpu_pkt_queue.recv.msg @= s.resp_as_intra_pkt
      else:
        s.send_to_cpu_pkt_queue.recv.val @= (
          s.ni.send_ctrl.val & s.ctrl_to_cpu
        )
        s.send_to_cpu_pkt_queue.recv.msg @= s.ctrl_as_intra_pkt

    @update
    def up_ni_resp_rdy():
      s.ni.send_resp.rdy @= b1(0)
      if s.ni.send_resp.val:
        if s.resp_to_cpu:
          s.ni.send_resp.rdy @= s.send_to_cpu_pkt_queue.recv.rdy
        else:
          # Drain unrecognized Resp-class packets instead of stalling VC2.
          s.ni.send_resp.rdy @= b1(1)

    @update
    def up_ni_ctrl_rdy():
      s.ni.send_ctrl.rdy @= b1(0)
      if s.ni.send_ctrl.val:
        if s.ctrl_to_cpu:
          s.ni.send_ctrl.rdy @= (
            s.send_to_cpu_pkt_queue.recv.rdy & ~s.resp_to_cpu_val
          )
        else:
          # Drain unrecognized Ctrl-class packets instead of stalling VC0.
          s.ni.send_ctrl.rdy @= b1(1)

  def line_trace( s ):
    return (
      f"cpu_in:{s.recv_from_cpu_pkt} | "
      f"cpu_out:{s.send_to_cpu_pkt} | "
      f"ni:{{{s.ni.line_trace()}}}"
    )

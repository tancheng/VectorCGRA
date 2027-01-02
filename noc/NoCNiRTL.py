"""
==========================================================================
NoCNiRTL.py
==========================================================================
Reusable inter-CGRA NoC Network Interface (NI) shared by CGRA controllers,
NoC-attached accelerators, and future host/memory bridge nodes.

Owns everything between the mesh's per-VC ports and a node personality:
  - Canonical message-class -> physical VC map (num_noc_vcs in 1, 2, 3)
  - Per-VC ingress decode, optional per-class ingress queues, and
    auto-draining of unserved message classes
  - Per-VC egress arbitration (direct wire for 1 source, XbarRTL for >1,
    clean tie-off for 0 sources)
  - Address-to-controller LUT and 2D-coordinate packet header encoding

Personality-side interface is independent of num_noc_vcs:
  - Ingress (NI -> Node): send_ctrl, send_req, send_resp (each gated by
    serve_ctrl / serve_req / serve_resp)
  - Egress  (Node -> NI): recv_ctrl[0..N-1], recv_req[0..M-1],
    recv_resp[0..K-1]
  - Helpers: node_x, node_y, store_egress_fire

Author : Yanghui Ou
  Date : Dec 23, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3.stdlib.stream.queues import NormalQueueRTL
from pymtl3_net.xbar.XbarRTL import XbarRTL

from ..lib.cmd_type import (
  CMD_DMA_DONE,
  CMD_GLOBAL_REDUCE_ADD_RESPONSE,
  CMD_GLOBAL_REDUCE_MUL_RESPONSE,
  CMD_LOAD_REQUEST,
  CMD_LOAD_RESPONSE,
  CMD_STORE_ACK,
  CMD_STORE_REQUEST,
  CMD_STREAM_DATA,
)
from ..lib.messages import mk_cgra_id_type, mk_controller_noc_xbar_pkt
from ..lib.util.common import kVcCtrl, kVcReq, kVcResp, noc_vc_of_class
from ..lib.util.data_struct_attr import (
  kAttrCmd,
  kAttrDataAddr,
  kAttrPayload,
)


#-------------------------------------------------------------------------
# NoCNiRTL
#-------------------------------------------------------------------------

class NoCNiRTL( Component ):

  def construct( s,
                 InterCgraPktType,
                 multi_cgra_rows,
                 multi_cgra_columns,
                 controller2addr_map,
                 idTo2d_map,
                 num_noc_vcs     = 1,
                 num_ctrl_egress = 1,
                 num_req_egress  = 1,
                 num_resp_egress = 1,
                 serve_ctrl      = True,
                 serve_req       = True,
                 serve_resp      = True,
                 ctrl_ingress_q  = 0,
                 req_ingress_q   = 0,
                 resp_ingress_q  = 0 ):

    assert num_noc_vcs in ( 1, 2, 3 ), \
        'num_noc_vcs must be 1 (legacy), 2 (ctrl+req/resp), or 3 (ctrl/req/resp)'
    assert num_ctrl_egress >= 0
    assert num_req_egress  >= 0
    assert num_resp_egress >= 0
    assert ctrl_ingress_q  >= 0
    assert req_ingress_q   >= 0
    assert resp_ingress_q  >= 0

    s.num_noc_vcs = num_noc_vcs

    #---------------------------------------------------------------------
    # Derived types and class -> physical VC map
    #---------------------------------------------------------------------

    CgraPayloadType       = InterCgraPktType.get_field_type( kAttrPayload )
    DataAddrType          = CgraPayloadType.get_field_type( kAttrDataAddr )
    CmdType               = CgraPayloadType.get_field_type( kAttrCmd )
    CgraIdType            = mk_cgra_id_type( multi_cgra_columns,
                                             multi_cgra_rows )
    XType                 = mk_bits( max( clog2( multi_cgra_columns ), 1 ) )
    YType                 = mk_bits( max( clog2( multi_cgra_rows ), 1 ) )
    ControllerXbarPktType = mk_controller_noc_xbar_pkt( InterCgraPktType )

    kPhysCtrl = noc_vc_of_class( kVcCtrl, num_noc_vcs )
    kPhysReq  = noc_vc_of_class( kVcReq,  num_noc_vcs )
    kPhysResp = noc_vc_of_class( kVcResp, num_noc_vcs )

    #---------------------------------------------------------------------
    # Interfaces
    #---------------------------------------------------------------------

    s.node_id           = InPort ( CgraIdType )
    s.node_x            = OutPort( XType )
    s.node_y            = OutPort( YType )
    s.store_egress_fire = OutPort( b1 )

    # Mesh-side interfaces: scalar for 1 VC (legacy), per-VC list for 2/3.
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

    # Personality-side ingress interfaces (NI -> Node).
    if serve_ctrl:
      s.send_ctrl = SendIfcRTL( InterCgraPktType )
    if serve_req:
      s.send_req  = SendIfcRTL( InterCgraPktType )
    if serve_resp:
      s.send_resp = SendIfcRTL( InterCgraPktType )

    # Personality-side egress interfaces (Node -> NI).
    s.recv_ctrl = [
      RecvIfcRTL( InterCgraPktType ) for _ in range( num_ctrl_egress )
    ]
    s.recv_req  = [
      RecvIfcRTL( InterCgraPktType ) for _ in range( num_req_egress )
    ]
    s.recv_resp = [
      RecvIfcRTL( InterCgraPktType ) for _ in range( num_resp_egress )
    ]

    # Normalize mesh-side ports into length-num_noc_vcs wire arrays so
    # internal logic indexes [0 .. num_noc_vcs - 1] uniformly.
    s.noc_in_val  = [ Wire( b1 )               for _ in range( num_noc_vcs ) ]
    s.noc_in_rdy  = [ Wire( b1 )               for _ in range( num_noc_vcs ) ]
    s.noc_in_msg  = [ Wire( InterCgraPktType ) for _ in range( num_noc_vcs ) ]
    s.noc_out_val = [ Wire( b1 )               for _ in range( num_noc_vcs ) ]
    s.noc_out_rdy = [ Wire( b1 )               for _ in range( num_noc_vcs ) ]
    s.noc_out_msg = [ Wire( InterCgraPktType ) for _ in range( num_noc_vcs ) ]

    if num_noc_vcs == 1:
      s.noc_in_val[0]                //= s.recv_from_inter_cgra_noc.val
      s.recv_from_inter_cgra_noc.rdy //= s.noc_in_rdy[0]
      s.noc_in_msg[0]                //= s.recv_from_inter_cgra_noc.msg

      s.send_to_inter_cgra_noc.val   //= s.noc_out_val[0]
      s.noc_out_rdy[0]               //= s.send_to_inter_cgra_noc.rdy
      s.send_to_inter_cgra_noc.msg   //= s.noc_out_msg[0]
    else:
      for v in range( num_noc_vcs ):
        s.noc_in_val[v]                   //= s.recv_from_inter_cgra_noc[v].val
        s.recv_from_inter_cgra_noc[v].rdy //= s.noc_in_rdy[v]
        s.noc_in_msg[v]                   //= s.recv_from_inter_cgra_noc[v].msg

        s.send_to_inter_cgra_noc[v].val   //= s.noc_out_val[v]
        s.noc_out_rdy[v]                  //= s.send_to_inter_cgra_noc[v].rdy
        s.send_to_inter_cgra_noc[v].msg   //= s.noc_out_msg[v]

    #---------------------------------------------------------------------
    # Routing LUTs (address -> node id, node id -> 2D coordinates)
    #---------------------------------------------------------------------

    num_addr_entries = len( controller2addr_map )
    assert num_addr_entries >= 1, 'controller2addr_map must be non-empty.'

    # Regions may differ in size (#415 follow-up). Each must be a power
    # of 2 and aligned to its own size. The LUT is indexed by
    # addr >> log2(smallest region), so a larger region simply fills
    # several consecutive LUT slots. Decode cost stays one shift and one
    # LUT read, whatever the mix of sizes.
    regions = []
    for target_id, address_range in controller2addr_map.items():
      begin_addr, end_addr = address_range[0], address_range[1]
      address_length = end_addr - begin_addr + 1
      is_pow2 = (
        address_length > 0 and
        ( address_length & ( address_length - 1 ) ) == 0
      )
      assert is_pow2, f'{address_length} is not a positive power of 2.'
      assert begin_addr % address_length == 0, (
        f'range [{begin_addr}, {end_addr}] not aligned to {address_length}.'
      )
      regions.append( ( target_id, begin_addr, end_addr, address_length ) )

    granule_length    = min( r[3] for r in regions )
    addr_offset_nbits = clog2( granule_length )
    slot_to_node      = {}
    for target_id, begin_addr, end_addr, address_length in regions:
      first_slot = begin_addr >> addr_offset_nbits
      num_slots  = address_length >> addr_offset_nbits
      for addr_slot in range( first_slot, first_slot + num_slots ):
        assert addr_slot not in slot_to_node, \
            f'address range [{begin_addr}, {end_addr}] overlaps with others.'
        slot_to_node[addr_slot] = target_id

    max_addr_slot  = max( slot_to_node.keys() )
    num_addr_slots = max( len( slot_to_node ), max_addr_slot + 1 )
    addr_idx_nbits = max( clog2( num_addr_slots ), 1 )
    AddrLutIdxType = mk_bits( addr_idx_nbits )
    addr_lut_size  = 1 if num_addr_slots == 1 else ( 1 << addr_idx_nbits )

    # Pad LUTs to power-of-2 index space so idle indices never go OOB.
    s.addr2controller_lut = [
      Wire( CgraIdType ) for _ in range( addr_lut_size )
    ]
    for slot in range( addr_lut_size ):
      s.addr2controller_lut[slot] //= CgraIdType( slot_to_node.get( slot, 0 ) )

    id_lut_size    = 1 << CgraIdType.nbits
    s.idTo2d_x_lut = [ Wire( XType ) for _ in range( id_lut_size ) ]
    s.idTo2d_y_lut = [ Wire( YType ) for _ in range( id_lut_size ) ]
    for node_idx in range( id_lut_size ):
      xy = idTo2d_map.get( node_idx, ( 0, 0 ) )
      s.idTo2d_x_lut[node_idx] //= XType( xy[0] )
      s.idTo2d_y_lut[node_idx] //= YType( xy[1] )

    @update
    def up_node_xy():
      s.node_x @= s.idTo2d_x_lut[s.node_id]
      s.node_y @= s.idTo2d_y_lut[s.node_id]

    #---------------------------------------------------------------------
    # Plane 1: Ingress demux (NoC -> optional queues -> personality)
    #---------------------------------------------------------------------

    s.ing_ctrl_val = Wire( b1 )
    s.ing_ctrl_rdy = Wire( b1 )
    s.ing_ctrl_msg = Wire( InterCgraPktType )

    s.ing_req_val  = Wire( b1 )
    s.ing_req_rdy  = Wire( b1 )
    s.ing_req_msg  = Wire( InterCgraPktType )

    s.ing_resp_val = Wire( b1 )
    s.ing_resp_rdy = Wire( b1 )
    s.ing_resp_msg = Wire( InterCgraPktType )

    # Connect each logical ingress class to its optional queue / output
    # port, or drain it immediately (rdy = 1) when unserved by this node.
    if serve_ctrl:
      if ctrl_ingress_q > 0:
        s.ctrl_in_q = NormalQueueRTL( InterCgraPktType, ctrl_ingress_q )
        s.ctrl_in_q.recv.val //= s.ing_ctrl_val
        s.ing_ctrl_rdy       //= s.ctrl_in_q.recv.rdy
        s.ctrl_in_q.recv.msg //= s.ing_ctrl_msg
        s.send_ctrl          //= s.ctrl_in_q.send
      else:
        s.send_ctrl.val //= s.ing_ctrl_val
        s.ing_ctrl_rdy  //= s.send_ctrl.rdy
        s.send_ctrl.msg //= s.ing_ctrl_msg
    else:
      s.ing_ctrl_rdy //= b1(1)

    if serve_req:
      if req_ingress_q > 0:
        s.req_in_q          = NormalQueueRTL( InterCgraPktType, req_ingress_q )
        s.req_in_q.recv.val //= s.ing_req_val
        s.ing_req_rdy       //= s.req_in_q.recv.rdy
        s.req_in_q.recv.msg //= s.ing_req_msg
        s.send_req          //= s.req_in_q.send
      else:
        s.send_req.val //= s.ing_req_val
        s.ing_req_rdy  //= s.send_req.rdy
        s.send_req.msg //= s.ing_req_msg
    else:
      s.ing_req_rdy //= b1(1)

    if serve_resp:
      if resp_ingress_q > 0:
        s.resp_in_q = NormalQueueRTL( InterCgraPktType, resp_ingress_q )
        s.resp_in_q.recv.val //= s.ing_resp_val
        s.ing_resp_rdy       //= s.resp_in_q.recv.rdy
        s.resp_in_q.recv.msg //= s.ing_resp_msg
        s.send_resp          //= s.resp_in_q.send
      else:
        s.send_resp.val //= s.ing_resp_val
        s.ing_resp_rdy  //= s.send_resp.rdy
        s.send_resp.msg //= s.ing_resp_msg
    else:
      s.ing_resp_rdy //= b1(1)

    # Map physical VC ingress streams to the three logical classes.
    # CMD_STREAM_DATA is a posted write and belongs to the Req class, so
    # it reaches send_req for every num_noc_vcs.
    if num_noc_vcs == 3:
      # Dedicated physical VCs: pure structural wiring, zero demux logic.
      s.ing_ctrl_val        //= s.noc_in_val[kVcCtrl]
      s.noc_in_rdy[kVcCtrl] //= s.ing_ctrl_rdy
      s.ing_ctrl_msg        //= s.noc_in_msg[kVcCtrl]

      s.ing_req_val         //= s.noc_in_val[kVcReq]
      s.noc_in_rdy[kVcReq]  //= s.ing_req_rdy
      s.ing_req_msg         //= s.noc_in_msg[kVcReq]

      s.ing_resp_val        //= s.noc_in_val[kVcResp]
      s.noc_in_rdy[kVcResp] //= s.ing_resp_rdy
      s.ing_resp_msg        //= s.noc_in_msg[kVcResp]

    elif num_noc_vcs == 2:
      # VC1 carries Resp exclusively; VC0 demuxes Req vs Ctrl by opcode.
      s.ing_resp_val  //= s.noc_in_val[1]
      s.noc_in_rdy[1] //= s.ing_resp_rdy
      s.ing_resp_msg  //= s.noc_in_msg[1]

      s.ing_req_msg  //= s.noc_in_msg[0]
      s.ing_ctrl_msg //= s.noc_in_msg[0]
      s.vc0_is_req   = Wire( b1 )

      @update
      def up_ing_vc0_decode_2vc():
        cmd = s.noc_in_msg[0].payload.cmd
        s.vc0_is_req @= ( ( cmd == CMD_LOAD_REQUEST ) |
                          ( cmd == CMD_STORE_REQUEST ) |
                          ( cmd == CMD_STREAM_DATA ) )

      @update
      def up_ing_vc0_fwd_2vc():
        s.ing_req_val  @= s.noc_in_val[0] &  s.vc0_is_req
        s.ing_ctrl_val @= s.noc_in_val[0] & ~s.vc0_is_req

      @update
      def up_ing_vc0_rdy_2vc():
        s.noc_in_rdy[0] @= (
          (  s.vc0_is_req & s.ing_req_rdy ) |
          ( ~s.vc0_is_req & s.ing_ctrl_rdy )
        )

    else:
      # Single VC0 demuxes Req, Resp, and Ctrl into disjoint classes.
      s.ing_req_msg  //= s.noc_in_msg[0]
      s.ing_resp_msg //= s.noc_in_msg[0]
      s.ing_ctrl_msg //= s.noc_in_msg[0]
      s.vc0_is_req   = Wire( b1 )
      s.vc0_is_resp  = Wire( b1 )
      s.vc0_is_ctrl  = Wire( b1 )

      @update
      def up_ing_vc0_decode_1vc():
        cmd = s.noc_in_msg[0].payload.cmd
        is_req  = ( ( cmd == CMD_LOAD_REQUEST ) |
                    ( cmd == CMD_STORE_REQUEST ) |
                    ( cmd == CMD_STREAM_DATA ) )
        is_resp = ( ( cmd == CMD_LOAD_RESPONSE ) |
                    ( cmd == CMD_STORE_ACK ) |
                    ( cmd == CMD_GLOBAL_REDUCE_ADD_RESPONSE ) |
                    ( cmd == CMD_GLOBAL_REDUCE_MUL_RESPONSE ) |
                    ( cmd == CMD_DMA_DONE ) )
        s.vc0_is_req  @= is_req
        s.vc0_is_resp @= is_resp
        s.vc0_is_ctrl @= ~is_req & ~is_resp

      @update
      def up_ing_vc0_fwd_1vc():
        s.ing_req_val  @= s.noc_in_val[0] & s.vc0_is_req
        s.ing_resp_val @= s.noc_in_val[0] & s.vc0_is_resp
        s.ing_ctrl_val @= s.noc_in_val[0] & s.vc0_is_ctrl

      @update
      def up_ing_vc0_rdy_1vc():
        s.noc_in_rdy[0] @= (
          ( s.vc0_is_req  & s.ing_req_rdy )  |
          ( s.vc0_is_resp & s.ing_resp_rdy ) |
          ( s.vc0_is_ctrl & s.ing_ctrl_rdy )
        )

    #---------------------------------------------------------------------
    # Plane 2: Per-VC egress arbitration + header encoding (Node -> NoC)
    #---------------------------------------------------------------------

    vc_srcs = [ [] for _ in range( num_noc_vcs ) ]
    for port in s.recv_ctrl:
      vc_srcs[kPhysCtrl].append( port )
    for port in s.recv_req:
      vc_srcs[kPhysReq].append( port )
    for port in s.recv_resp:
      vc_srcs[kPhysResp].append( port )

    s.eg_raw_val = [ Wire( b1 )               for _ in range( num_noc_vcs ) ]
    s.eg_raw_rdy = [ Wire( b1 )               for _ in range( num_noc_vcs ) ]
    s.eg_raw_msg = [ Wire( InterCgraPktType ) for _ in range( num_noc_vcs ) ]

    for v in range( num_noc_vcs ):
      srcs = vc_srcs[v]
      if len( srcs ) == 0:
        s.eg_raw_val[v] //= b1(0)
        s.eg_raw_msg[v] //= InterCgraPktType()
      elif len( srcs ) == 1:
        s.eg_raw_val[v] //= srcs[0].val
        srcs[0].rdy     //= s.eg_raw_rdy[v]
        s.eg_raw_msg[v] //= srcs[0].msg
      else:
        xbar = XbarRTL( ControllerXbarPktType, len( srcs ), 1 )
        setattr( s, f'egress_xbar_vc{v}', xbar )
        for j, src in enumerate( srcs ):
          xbar.recv[j].val                //= src.val
          src.rdy                         //= xbar.recv[j].rdy
          xbar.recv[j].msg.dst            //= b1(0)
          xbar.recv[j].msg.inter_cgra_pkt //= src.msg
        s.eg_raw_val[v]  //= xbar.send[0].val
        xbar.send[0].rdy //= s.eg_raw_rdy[v]
        s.eg_raw_msg[v]  //= xbar.send[0].msg.inter_cgra_pkt

      s.noc_out_val[v] //= s.eg_raw_val[v]
      s.eg_raw_rdy[v]  //= s.noc_out_rdy[v]

    # Single shared address-to-controller lookup on the Req physical VC.
    s.req_addr_dst_id = Wire( CgraIdType )
    if num_req_egress == 0:
      s.req_addr_dst_id //= CgraIdType(0)
    elif num_addr_slots == 1:
      s.req_addr_dst_id //= s.addr2controller_lut[0]
    else:
      @update
      def up_egress_addr_lut():
        req_addr = s.eg_raw_msg[kPhysReq].payload.data_addr
        s.req_addr_dst_id @= s.addr2controller_lut[
          trunc( req_addr >> addr_offset_nbits, AddrLutIdxType )
        ]

    # Stamp src/src_x/src_y and resolve dst/dst_x/dst_y across all VCs.
    @update
    def up_egress_pkt_encode():
      for v in range( num_noc_vcs ):
        s.noc_out_msg[v]       @= s.eg_raw_msg[v]
        s.noc_out_msg[v].src   @= s.node_id
        s.noc_out_msg[v].src_x @= s.node_x
        s.noc_out_msg[v].src_y @= s.node_y
        if ( v == kPhysReq ) & (
             ( s.eg_raw_msg[v].payload.cmd == CMD_LOAD_REQUEST ) |
             ( s.eg_raw_msg[v].payload.cmd == CMD_STORE_REQUEST ) ):
          s.noc_out_msg[v].dst   @= s.req_addr_dst_id
          s.noc_out_msg[v].dst_x @= s.idTo2d_x_lut[s.req_addr_dst_id]
          s.noc_out_msg[v].dst_y @= s.idTo2d_y_lut[s.req_addr_dst_id]
        else:
          s.noc_out_msg[v].dst_x @= s.idTo2d_x_lut[s.eg_raw_msg[v].dst]
          s.noc_out_msg[v].dst_y @= s.idTo2d_y_lut[s.eg_raw_msg[v].dst]

    # Store-egress handshake pulse for accelerator pending-store counters.
    if num_req_egress > 0:
      @update
      def up_store_egress_fire():
        is_st = (
          s.eg_raw_msg[kPhysReq].payload.cmd == CmdType( CMD_STORE_REQUEST )
        )
        s.store_egress_fire @= (
          s.eg_raw_val[kPhysReq] & s.eg_raw_rdy[kPhysReq] & is_st
        )
    else:
      s.store_egress_fire //= b1(0)

  def line_trace( s ):
    in_str  = ' | '.join([
      f'vc{v}.in(v={s.noc_in_val[v]},r={s.noc_in_rdy[v]})'
      for v in range( s.num_noc_vcs )
    ])
    out_str = ' | '.join([
      f'vc{v}.out(v={s.noc_out_val[v]},r={s.noc_out_rdy[v]})'
      for v in range( s.num_noc_vcs )
    ])
    return f'{in_str} || {out_str}'

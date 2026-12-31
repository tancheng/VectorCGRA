"""
==========================================================================
NoCNiRTL_test.py
==========================================================================
Unit tests for NoCNiRTL covering 1/2/3-VC class-to-VC routing, address
and 2D coordinate packet encoding, ingress class demux, accelerator
profile (ingress queues, unserved-Req auto-drain, store_egress_fire),
sparse/1x1 address maps, and strict cross-VC isolation.

Author : Yanghui Ou
  Date : Dec 23, 2026
"""

import pytest
from pymtl3 import *
from pymtl3.stdlib.stream import SinkRTL as StreamSinkRTL
from pymtl3.stdlib.stream import SourceRTL as StreamSrcRTL
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..NoCNiRTL import NoCNiRTL
from ...lib.cmd_type import (
  CMD_COMPLETE,
  CMD_CONFIG,
  CMD_GLOBAL_REDUCE_MUL_RESPONSE,
  CMD_LAUNCH,
  CMD_LOAD_REQUEST,
  CMD_LOAD_RESPONSE,
  CMD_STORE_REQUEST,
)
from ...lib.messages import (
  mk_cgra_payload,
  mk_ctrl,
  mk_data,
  mk_inter_cgra_pkt,
)
from ...lib.util.common import kVcCtrl, kVcReq, kVcResp, noc_vc_of_class


#-------------------------------------------------------------------------
# Shared type builder and simulation runner
#-------------------------------------------------------------------------

def mk_ni_types( ncols = 2, nrows = 2, num_tiles = 4,
                 num_rd_tiles = 3, data_mem_size_global = 32,
                 ctrl_mem_size = 4 ):
  DataType        = mk_data( 32, 1 )
  AddrType        = mk_bits( clog2( data_mem_size_global ) )
  CtrlType        = mk_ctrl( 2, 2, 4, 4, 8 )
  CtrlAddrType    = mk_bits( clog2( ctrl_mem_size ) )
  CgraPayloadType = mk_cgra_payload(
    DataType, AddrType, CtrlType, CtrlAddrType
  )
  InterCgraPktType = mk_inter_cgra_pkt(
    ncols, nrows, num_tiles, num_rd_tiles, CgraPayloadType
  )
  idTo2d_map = {
    r * ncols + c: ( c, r )
    for r in range( nrows )
    for c in range( ncols )
  }
  return DataType, CgraPayloadType, InterCgraPktType, idTo2d_map


def run_sim( th, max_cycles = 80 ):
  th.apply( DefaultPassGroup() )
  th.sim_reset()
  ncycles = 0
  while not th.done() and ncycles < max_cycles:
    th.sim_tick()
    ncycles += 1
  assert ncycles < max_cycles, f'Timed out after {max_cycles} cycles'
  th.sim_tick()
  th.sim_tick()


#-------------------------------------------------------------------------
# Test 1: Egress arbitration, class -> VC mapping, and LUT header encode
#-------------------------------------------------------------------------

class NiEgressHarness( Component ):

  def construct( s, PktType, nrows, ncols, controller2addr_map,
                 idTo2d_map, node_id, num_noc_vcs,
                 ctrl_msgs, req_msgs, resp_msgs, exp_noc_out ):
    s.dut = NoCNiRTL(
      PktType, nrows, ncols, controller2addr_map, idTo2d_map,
      num_noc_vcs     = num_noc_vcs,
      num_ctrl_egress = len( ctrl_msgs ),
      num_req_egress  = len( req_msgs ),
      num_resp_egress = len( resp_msgs ),
      serve_ctrl      = True,
      serve_req       = True,
      serve_resp      = True,
    )
    s.dut.node_id //= node_id

    s.src_ctrl = [ StreamSrcRTL( PktType, m ) for m in ctrl_msgs ]
    s.src_req  = [ StreamSrcRTL( PktType, m ) for m in req_msgs ]
    s.src_resp = [ StreamSrcRTL( PktType, m ) for m in resp_msgs ]
    s.snk_noc  = [
      StreamSinkRTL( PktType, exp_noc_out[v] )
      for v in range( num_noc_vcs )
    ]

    for i, src in enumerate( s.src_ctrl ):
      src.send //= s.dut.recv_ctrl[i]
    for i, src in enumerate( s.src_req ):
      src.send //= s.dut.recv_req[i]
    for i, src in enumerate( s.src_resp ):
      src.send //= s.dut.recv_resp[i]

    if num_noc_vcs == 1:
      s.dut.recv_from_inter_cgra_noc.val //= 0
      s.dut.recv_from_inter_cgra_noc.msg //= PktType()
      s.dut.send_to_inter_cgra_noc       //= s.snk_noc[0].recv
    else:
      for v in range( num_noc_vcs ):
        s.dut.recv_from_inter_cgra_noc[v].val //= 0
        s.dut.recv_from_inter_cgra_noc[v].msg //= PktType()
        s.dut.send_to_inter_cgra_noc[v]       //= s.snk_noc[v].recv

    s.dut.send_ctrl.rdy //= 1
    s.dut.send_req.rdy  //= 1
    s.dut.send_resp.rdy //= 1

  def done( s ):
    return (
      all( src.done() for src in s.src_ctrl ) and
      all( src.done() for src in s.src_req ) and
      all( src.done() for src in s.src_resp ) and
      all( snk.done() for snk in s.snk_noc )
    )


@pytest.mark.parametrize( 'num_noc_vcs', [ 1, 2, 3 ] )
def test_ni_egress_class_vc_and_addr_remap( cmdline_opts, num_noc_vcs ):
  DataType, PayloadType, PktType, idTo2d_map = mk_ni_types(
    ncols = 2, nrows = 2, data_mem_size_global = 32
  )
  c2a = { 0: [ 0, 7 ], 1: [ 8, 15 ], 2: [ 16, 23 ], 3: [ 24, 31 ] }
  # Node 2 sits at (0, 1).
  node_id = 2

  # Personalities only populate dst (Ctrl/Resp) or data_addr (Req);
  # NoCNiRTL stamps src=(2, 0, 1) and resolves dst/dst_x/dst_y.
  ctrl_pkt = PktType( 0, 1, 0, 0, 0, 0, 4, 2, 0, 0, 0,
                      PayloadType( CMD_LAUNCH, DataType(7, 1) ) )
  ld_pkt   = PktType( 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0,
                      PayloadType( CMD_LOAD_REQUEST, data_addr = 26 ) )
  st_pkt   = PktType( 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0,
                      PayloadType( CMD_STORE_REQUEST, DataType(99, 1),
                                   data_addr = 10 ) )
  resp_pkt = PktType( 0, 3, 0, 0, 0, 0, 0, 1, 0, 0, 0,
                      PayloadType( CMD_LOAD_RESPONSE, DataType(42, 1),
                                   data_addr = 18 ) )

  exp_ctrl = PktType( 2, 1, 0, 1, 1, 0, 4, 2, 0, 0, 0,
                      PayloadType( CMD_LAUNCH, DataType(7, 1) ) )
  exp_ld   = PktType( 2, 3, 0, 1, 1, 1, 1, 0, 0, 0, 0,
                      PayloadType( CMD_LOAD_REQUEST, data_addr = 26 ) )
  exp_st   = PktType( 2, 1, 0, 1, 1, 0, 2, 0, 0, 0, 0,
                      PayloadType( CMD_STORE_REQUEST, DataType(99, 1),
                                   data_addr = 10 ) )
  exp_resp = PktType( 2, 3, 0, 1, 1, 1, 0, 1, 0, 0, 0,
                      PayloadType( CMD_LOAD_RESPONSE, DataType(42, 1),
                                   data_addr = 18 ) )

  if num_noc_vcs == 1:
    exp_out = [ [ exp_ctrl, exp_ld, exp_st, exp_resp ] ]
  elif num_noc_vcs == 2:
    exp_out = [ [ exp_ctrl, exp_ld, exp_st ], [ exp_resp ] ]
  else:
    exp_out = [ [ exp_ctrl ], [ exp_ld, exp_st ], [ exp_resp ] ]

  th = NiEgressHarness(
    PktType, 2, 2, c2a, idTo2d_map, node_id, num_noc_vcs,
    ctrl_msgs = [ [ ctrl_pkt ] ],
    req_msgs  = [ [ ld_pkt ], [ st_pkt ] ],
    resp_msgs = [ [ resp_pkt ] ],
    exp_noc_out = exp_out,
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Test 2: Ingress class demux across 1/2/3 VCs
#-------------------------------------------------------------------------

class NiIngressHarness( Component ):

  def construct( s, PktType, nrows, ncols, controller2addr_map,
                 idTo2d_map, num_noc_vcs, noc_in_msgs,
                 exp_ctrl, exp_req, exp_resp ):
    s.dut = NoCNiRTL(
      PktType, nrows, ncols, controller2addr_map, idTo2d_map,
      num_noc_vcs     = num_noc_vcs,
      num_ctrl_egress = 0,
      num_req_egress  = 0,
      num_resp_egress = 0,
      serve_ctrl      = True,
      serve_req       = True,
      serve_resp      = True,
    )
    s.dut.node_id //= 0

    s.src_noc  = [
      StreamSrcRTL( PktType, noc_in_msgs[v] )
      for v in range( num_noc_vcs )
    ]
    s.snk_ctrl = StreamSinkRTL( PktType, exp_ctrl )
    s.snk_req  = StreamSinkRTL( PktType, exp_req )
    s.snk_resp = StreamSinkRTL( PktType, exp_resp )

    if num_noc_vcs == 1:
      s.src_noc[0].send                //= s.dut.recv_from_inter_cgra_noc
      s.dut.send_to_inter_cgra_noc.rdy //= 1
    else:
      for v in range( num_noc_vcs ):
        s.src_noc[v].send //= (
          s.dut.recv_from_inter_cgra_noc[v]
        )
        s.dut.send_to_inter_cgra_noc[v].rdy //= 1

    s.dut.send_ctrl //= s.snk_ctrl.recv
    s.dut.send_req  //= s.snk_req.recv
    s.dut.send_resp //= s.snk_resp.recv

  def done( s ):
    return (
      all( src.done() for src in s.src_noc ) and
      s.snk_ctrl.done() and s.snk_req.done() and s.snk_resp.done()
    )


@pytest.mark.parametrize( 'num_noc_vcs', [ 1, 2, 3 ] )
def test_ni_ingress_class_demux( cmdline_opts, num_noc_vcs ):
  DataType, PayloadType, PktType, idTo2d_map = mk_ni_types(
    ncols = 2, nrows = 2, data_mem_size_global = 32
  )
  c2a = { 0: [ 0, 7 ], 1: [ 8, 15 ], 2: [ 16, 23 ], 3: [ 24, 31 ] }

  p_cfg = PktType( 1, 0, 1, 0, 0, 0, 0, 2, 0, 0, 0,
                   PayloadType( CMD_CONFIG, DataType(11, 1) ) )
  p_ld  = PktType( 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                   PayloadType( CMD_LOAD_REQUEST, data_addr = 3 ) )
  p_st  = PktType( 2, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0,
                   PayloadType( CMD_STORE_REQUEST, DataType(22, 1),
                                data_addr = 4 ) )
  p_rsp = PktType( 3, 0, 1, 1, 0, 0, 0, 1, 0, 0, 0,
                   PayloadType( CMD_LOAD_RESPONSE, DataType(33, 1),
                                data_addr = 25 ) )
  p_red = PktType( 1, 0, 1, 0, 0, 0, 0, 3, 0, 0, 0,
                   PayloadType( CMD_GLOBAL_REDUCE_MUL_RESPONSE,
                                DataType(44, 1) ) )
  p_cmp = PktType( 2, 0, 0, 1, 0, 0, 0, 4, 0, 0, 0,
                   PayloadType( CMD_COMPLETE, DataType(55, 1) ) )

  if num_noc_vcs == 1:
    noc_in = [ [ p_cfg, p_ld, p_rsp, p_st, p_red, p_cmp ] ]
  elif num_noc_vcs == 2:
    noc_in = [ [ p_cfg, p_ld, p_st, p_cmp ], [ p_rsp, p_red ] ]
  else:
    noc_in = [ [ p_cfg, p_cmp ], [ p_ld, p_st ], [ p_rsp, p_red ] ]

  th = NiIngressHarness(
    PktType, 2, 2, c2a, idTo2d_map, num_noc_vcs, noc_in,
    exp_ctrl = [ p_cfg, p_cmp ],
    exp_req  = [ p_ld, p_st ],
    exp_resp = [ p_rsp, p_red ],
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Test 3: Accelerator node profile (#364) -- ingress queues, unserved Req
#         auto-drain, 0 resp egress, sparse addr map, store_egress_fire
#-------------------------------------------------------------------------

class NiAccelProfileHarness( Component ):

  def construct( s, PktType, nrows, ncols, controller2addr_map,
                 idTo2d_map, node_id, num_noc_vcs,
                 noc_in_msgs, done_msgs, rd_msgs, wr_msgs,
                 exp_ctrl, exp_resp, exp_noc_out ):
    s.dut = NoCNiRTL(
      PktType, nrows, ncols, controller2addr_map, idTo2d_map,
      num_noc_vcs     = num_noc_vcs,
      num_ctrl_egress = 1,
      num_req_egress  = 2,
      num_resp_egress = 0,
      serve_ctrl      = True,
      serve_req       = False,
      serve_resp      = True,
      ctrl_ingress_q  = 2,
      resp_ingress_q  = 2,
    )
    s.dut.node_id //= node_id

    s.src_noc  = [
      StreamSrcRTL( PktType, noc_in_msgs[v] )
      for v in range( num_noc_vcs )
    ]
    s.src_done = StreamSrcRTL( PktType, done_msgs )
    s.src_rd   = StreamSrcRTL( PktType, rd_msgs )
    s.src_wr   = StreamSrcRTL( PktType, wr_msgs )

    # Delay ctrl sink to prove ctrl_ingress_q prevents 1-VC HOL blocking
    # of Resp packets behind buffered Ctrl packets.
    s.snk_ctrl = StreamSinkRTL( PktType, exp_ctrl, initial_delay = 12 )
    s.snk_resp = StreamSinkRTL( PktType, exp_resp )
    s.snk_noc  = [
      StreamSinkRTL( PktType, exp_noc_out[v] )
      for v in range( num_noc_vcs )
    ]

    s.src_done.send //= s.dut.recv_ctrl[0]
    s.src_rd.send   //= s.dut.recv_req[0]
    s.src_wr.send   //= s.dut.recv_req[1]
    s.dut.send_ctrl //= s.snk_ctrl.recv
    s.dut.send_resp //= s.snk_resp.recv

    if num_noc_vcs == 1:
      s.src_noc[0].send            //= s.dut.recv_from_inter_cgra_noc
      s.dut.send_to_inter_cgra_noc //= s.snk_noc[0].recv
    else:
      for v in range( num_noc_vcs ):
        s.src_noc[v].send               //= s.dut.recv_from_inter_cgra_noc[v]
        s.dut.send_to_inter_cgra_noc[v] //= s.snk_noc[v].recv

    s.store_fire_cnt = Wire( Bits8 )

    @update_ff
    def up_cnt():
      if s.reset:
        s.store_fire_cnt <<= 0
      elif s.dut.store_egress_fire:
        s.store_fire_cnt <<= s.store_fire_cnt + 1

  def done( s ):
    return (
      all( src.done() for src in s.src_noc ) and
      s.src_done.done() and s.src_rd.done() and s.src_wr.done() and
      s.snk_ctrl.done() and s.snk_resp.done() and
      all( snk.done() for snk in s.snk_noc )
    )


@pytest.mark.parametrize( 'num_noc_vcs', [ 1, 2, 3 ] )
def test_ni_accel_profile_queues_drain_and_store_fire( cmdline_opts,
                                                       num_noc_vcs ):
  DataType, PayloadType, PktType, idTo2d_map = mk_ni_types(
    ncols = 2, nrows = 2, data_mem_size_global = 32
  )
  # Sparse hetero map: Node 3 is an accelerator with no local SPM entry.
  c2a      = { 0: [ 0, 7 ], 1: [ 8, 15 ], 2: [ 16, 23 ] }
  accel_id = 3  # (1, 1)

  p_cfg   = PktType( 0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
                     PayloadType( CMD_CONFIG, DataType(1, 1),
                                  data_addr = 0 ) )
  p_lnch  = PktType( 0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
                     PayloadType( CMD_LAUNCH ) )
  # Stray memory requests targeting the accelerator must be auto-drained.
  p_stray = PktType( 0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
                     PayloadType( CMD_LOAD_REQUEST, data_addr = 1 ) )
  p_resp  = PktType( 1, 3, 1, 0, 1, 1, 0, 0, 0, 0, 0,
                     PayloadType( CMD_LOAD_RESPONSE, DataType(77, 1),
                                  data_addr = 9 ) )

  if num_noc_vcs == 1:
    noc_in = [ [ p_cfg, p_lnch, p_stray, p_resp ] ]
  elif num_noc_vcs == 2:
    noc_in = [ [ p_cfg, p_lnch, p_stray ], [ p_resp ] ]
  else:
    noc_in = [ [ p_cfg, p_lnch ], [ p_stray ], [ p_resp ] ]

  rd_in   = [ PktType( payload = PayloadType( CMD_LOAD_REQUEST,
                                              data_addr = 18 ) ) ]
  wr_in   = [
    PktType( payload = PayloadType( CMD_STORE_REQUEST, DataType(10, 1),
                                    data_addr = 2 ) ),
    PktType( payload = PayloadType( CMD_STORE_REQUEST, DataType(20, 1),
                                    data_addr = 12 ) ),
  ]
  done_in = [ PktType( dst = 0, payload = PayloadType( CMD_COMPLETE ) ) ]

  exp_rd   = PktType( 3, 2, 1, 1, 0, 1, 0, 0, 0, 0, 0,
                      PayloadType( CMD_LOAD_REQUEST, data_addr = 18 ) )
  exp_wr0  = PktType( 3, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0,
                      PayloadType( CMD_STORE_REQUEST, DataType(10, 1),
                                   data_addr = 2 ) )
  exp_wr1  = PktType( 3, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0,
                      PayloadType( CMD_STORE_REQUEST, DataType(20, 1),
                                   data_addr = 12 ) )
  exp_done = PktType( 3, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0,
                      PayloadType( CMD_COMPLETE ) )

  if num_noc_vcs == 1:
    exp_out = [ [ exp_done, exp_rd, exp_wr0, exp_wr1 ] ]
  elif num_noc_vcs == 2:
    exp_out = [ [ exp_done, exp_rd, exp_wr0, exp_wr1 ], [] ]
  else:
    exp_out = [ [ exp_done ], [ exp_rd, exp_wr0, exp_wr1 ], [] ]

  th = NiAccelProfileHarness(
    PktType, 2, 2, c2a, idTo2d_map, accel_id, num_noc_vcs,
    noc_in_msgs = noc_in,
    done_msgs   = done_in,
    rd_msgs     = rd_in,
    wr_msgs     = wr_in,
    exp_ctrl    = [ p_cfg, p_lnch ],
    exp_resp    = [ p_resp ],
    exp_noc_out = exp_out,
  )
  th.elaborate()
  assert not hasattr( th.dut, 'send_req' )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )
  assert int( th.store_fire_cnt ) == 2


#-------------------------------------------------------------------------
# Test 4: 3-VC cross-VC isolation (blocked Req VC cannot stall Ctrl/Resp)
#-------------------------------------------------------------------------

class NiIsolationHarness( Component ):

  def construct( s, PktType, c2a, idTo2d_map,
                 eg_ctrl, eg_req, eg_resp,
                 in_ctrl, in_req, in_resp,
                 exp_eg_ctrl, exp_eg_resp,
                 exp_in_ctrl, exp_in_resp ):
    s.dut = NoCNiRTL(
      PktType, 2, 2, c2a, idTo2d_map,
      num_noc_vcs     = 3,
      num_ctrl_egress = 1,
      num_req_egress  = 1,
      num_resp_egress = 1,
    )
    s.dut.node_id //= 0

    s.src_eg_ctrl = StreamSrcRTL( PktType, eg_ctrl )
    s.src_eg_req  = StreamSrcRTL( PktType, eg_req )
    s.src_eg_resp = StreamSrcRTL( PktType, eg_resp )
    s.src_in_ctrl = StreamSrcRTL( PktType, in_ctrl )
    s.src_in_req  = StreamSrcRTL( PktType, in_req )
    s.src_in_resp = StreamSrcRTL( PktType, in_resp )

    s.snk_eg_ctrl = StreamSinkRTL( PktType, exp_eg_ctrl )
    s.snk_eg_resp = StreamSinkRTL( PktType, exp_eg_resp )
    s.snk_in_ctrl = StreamSinkRTL( PktType, exp_in_ctrl )
    s.snk_in_resp = StreamSinkRTL( PktType, exp_in_resp )

    s.src_eg_ctrl.send //= s.dut.recv_ctrl[0]
    s.src_eg_req.send  //= s.dut.recv_req[0]
    s.src_eg_resp.send //= s.dut.recv_resp[0]

    s.src_in_ctrl.send //= s.dut.recv_from_inter_cgra_noc[kVcCtrl]
    s.src_in_req.send  //= s.dut.recv_from_inter_cgra_noc[kVcReq]
    s.src_in_resp.send //= s.dut.recv_from_inter_cgra_noc[kVcResp]

    s.dut.send_to_inter_cgra_noc[kVcCtrl]     //= s.snk_eg_ctrl.recv
    s.dut.send_to_inter_cgra_noc[kVcReq].rdy  //= 0  # Permanently stalled!
    s.dut.send_to_inter_cgra_noc[kVcResp]     //= s.snk_eg_resp.recv

    s.dut.send_ctrl     //= s.snk_in_ctrl.recv
    s.dut.send_req.rdy  //= 0  # Permanently stalled!
    s.dut.send_resp     //= s.snk_in_resp.recv

  def done( s ):
    return (
      s.src_eg_ctrl.done() and s.src_eg_resp.done() and
      s.src_in_ctrl.done() and s.src_in_resp.done() and
      s.snk_eg_ctrl.done() and s.snk_eg_resp.done() and
      s.snk_in_ctrl.done() and s.snk_in_resp.done()
    )


def test_ni_3vc_egress_and_ingress_isolation( cmdline_opts ):
  DataType, PayloadType, PktType, idTo2d_map = mk_ni_types(
    ncols = 2, nrows = 2, data_mem_size_global = 32
  )
  c2a = { 0: [ 0, 7 ], 1: [ 8, 15 ], 2: [ 16, 23 ], 3: [ 24, 31 ] }

  eg_ctrl = [ PktType( dst = 1, payload = PayloadType( CMD_LAUNCH ) ) ]
  eg_req  = [ PktType( payload = PayloadType( CMD_LOAD_REQUEST,
                                              data_addr = 10 ) ) ]
  eg_resp = [ PktType( dst = 2, payload = PayloadType( CMD_LOAD_RESPONSE,
                                                       DataType(5, 1) ) ) ]

  exp_eg_ctrl = [ PktType( 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
                           PayloadType( CMD_LAUNCH ) ) ]
  exp_eg_resp = [ PktType( 0, 2, 0, 0, 0, 1, 0, 0, 0, 0, 0,
                           PayloadType( CMD_LOAD_RESPONSE,
                                        DataType(5, 1) ) ) ]

  in_ctrl = [ PktType( 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                       PayloadType( CMD_COMPLETE ) ) ]
  in_req  = [ PktType( 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                       PayloadType( CMD_STORE_REQUEST, DataType(8, 1),
                                    data_addr = 2 ) ) ]
  in_resp = [ PktType( 2, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0,
                       PayloadType( CMD_LOAD_RESPONSE, DataType(9, 1) ) ) ]

  th = NiIsolationHarness(
    PktType, c2a, idTo2d_map,
    eg_ctrl, eg_req, eg_resp,
    in_ctrl, in_req, in_resp,
    exp_eg_ctrl, exp_eg_resp,
    in_ctrl, in_resp,
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Test 5: 1x1 single-region address map (num_addr_slots == 1)
#-------------------------------------------------------------------------

def test_ni_single_region_1x1( cmdline_opts ):
  DataType, PayloadType, PktType, idTo2d_map = mk_ni_types(
    ncols = 1, nrows = 1, data_mem_size_global = 16
  )
  c2a = { 0: [ 0, 15 ] }
  st_pkt = PktType( payload = PayloadType( CMD_STORE_REQUEST,
                                           DataType(3, 1), data_addr = 7 ) )
  exp_st = PktType( 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                    PayloadType( CMD_STORE_REQUEST,
                                 DataType(3, 1), data_addr = 7 ) )
  th = NiEgressHarness(
    PktType, 1, 1, c2a, idTo2d_map, node_id = 0, num_noc_vcs = 3,
    ctrl_msgs = [], req_msgs = [ [ st_pkt ] ], resp_msgs = [],
    exp_noc_out = [ [], [ exp_st ], [] ],
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Test 6: regions of different sizes (#415 follow-up)
#-------------------------------------------------------------------------
# The LUT is indexed by addr >> log2(smallest region), so a larger region
# fills several consecutive slots. Each Req must still reach the node
# that owns its address, including the first and last word of a region.

MIXED_C2A = { 0: [ 0, 31 ], 1: [ 32, 35 ], 2: [ 40, 47 ], 3: [ 64, 127 ] }

@pytest.mark.parametrize( 'num_noc_vcs', [ 1, 3 ] )
def test_ni_mixed_region_sizes( cmdline_opts, num_noc_vcs ):
  DataType, PayloadType, PktType, idTo2d_map = mk_ni_types(
    ncols = 2, nrows = 2, data_mem_size_global = 128
  )
  addr_to_dst = [ ( 0, 0 ), ( 31, 0 ), ( 32, 1 ), ( 35, 1 ), ( 40, 2 ),
                  ( 47, 2 ), ( 64, 3 ), ( 100, 3 ), ( 127, 3 ) ]
  req_msgs, exp_req = [], []
  for addr, dst in addr_to_dst:
    dst_x, dst_y = idTo2d_map[dst]
    req_msgs.append( PktType( 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                              PayloadType( CMD_LOAD_REQUEST,
                                           data_addr = addr ) ) )
    exp_req.append( PktType( 0, dst, 0, 0, dst_x, dst_y, 0, 0, 0, 0, 0,
                             PayloadType( CMD_LOAD_REQUEST,
                                          data_addr = addr ) ) )
  exp_out = [ exp_req ] if num_noc_vcs == 1 else [ [], exp_req, [] ]
  th = NiEgressHarness(
    PktType, 2, 2, MIXED_C2A, idTo2d_map, node_id = 0,
    num_noc_vcs = num_noc_vcs,
    ctrl_msgs = [], req_msgs = [ req_msgs ], resp_msgs = [],
    exp_noc_out = exp_out,
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


@pytest.mark.parametrize( 'c2a, msg', [
  ( { 0: [ 0, 63 ], 1: [ 32, 35 ] }, 'overlaps' ),
  ( { 0: [ 0, 31 ], 1: [ 36, 43 ] }, 'not aligned' ),
  ( { 0: [ 0, 31 ], 1: [ 32, 37 ] }, 'not a positive power of 2' ),
] )
def test_ni_mixed_region_sizes_rejects_bad_map( c2a, msg ):
  _, _, PktType, idTo2d_map = mk_ni_types(
    ncols = 2, nrows = 2, data_mem_size_global = 64
  )
  with pytest.raises( AssertionError, match = msg ):
    NoCNiRTL( PktType, 2, 2, c2a, idTo2d_map,
              num_req_egress = 1 ).elaborate()

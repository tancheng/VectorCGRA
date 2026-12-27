'''
=========================================================================
ControllerRTL_test.py
=========================================================================
Simple test for ControllerRTL.

Author : Cheng Tan
  Date : Dec 15, 2024
'''

from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..ControllerRTL import ControllerRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.messages import *
from ...lib.opt_type import *
from ...lib.util.common import (
  DMA_MVIN,
  DMA_MVOUT,
  NOC_NUM_VCS,
  kVcCtrl,
  kVcReq,
  kVcResp,
)
from ...lib.util.data_struct_attr import (
  kAttrDmaTag, kAttrSpmAddr, kAttrSpmData,
)


#-------------------------------------------------------------------------
# TestHarness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s,
                CgraPayloadType,
                cgra_id,
                from_tile_load_request_pkt_msgs,
                from_tile_load_response_pkt_msgs,
                from_tile_store_request_pkt_msgs,
                expected_to_mem_load_request_msgs,
                expected_to_mem_load_response,
                expected_to_mem_store_request_msgs,
                from_noc_pkts,
                expected_to_noc_pkts,
                controller2addr_map,
                idTo2d_map,
                num_rd_tiles,
                num_cgra_columns,
                num_cgra_rows,
                num_tiles):

    num_cgras = num_cgra_columns * num_cgra_rows
    PktType = mk_inter_cgra_pkt(num_cgra_columns,
                                num_cgra_rows,
                                num_tiles,
                                num_rd_tiles,
                                CgraPayloadType)

    CpuPktType = mk_intra_cgra_pkt(num_cgra_columns,
                                   num_cgra_rows,
                                   num_tiles,
                                   CgraPayloadType)

    s.src_from_tile_load_request_pkt = TestSrcRTL(PktType, from_tile_load_request_pkt_msgs)
    s.src_from_tile_load_response_pkt = TestSrcRTL(PktType, from_tile_load_response_pkt_msgs)
    s.src_from_tile_store_request_pkt = TestSrcRTL(PktType, from_tile_store_request_pkt_msgs)

    cmp_fn = lambda a, b : a.payload.data == b.payload.data and a.payload.cmd == b.payload.cmd
    s.sink_to_mem_load_request = TestSinkRTL(PktType, expected_to_mem_load_request_msgs, cmp_fn = cmp_fn)
    s.sink_to_mem_load_response = TestSinkRTL(PktType, expected_to_mem_load_response, cmp_fn = cmp_fn)
    s.sink_to_mem_store_request = TestSinkRTL(PktType, expected_to_mem_store_request_msgs, cmp_fn = cmp_fn)

    s.src_from_noc = TestSrcRTL(PktType, from_noc_pkts)
    s.sink_to_noc = TestSinkRTL(PktType, expected_to_noc_pkts)

    s.dut = ControllerRTL(PktType,
                          1, # Number of controllers globally (x/y dimension).
                          num_cgras,
                          num_tiles,
                          controller2addr_map,
                          idTo2d_map)

    # Connections
    s.dut.cgra_id //= cgra_id
    s.src_from_tile_load_request_pkt.send //= s.dut.recv_from_tile_load_request_pkt
    s.src_from_tile_load_response_pkt.send //= s.dut.recv_from_tile_load_response_pkt
    s.src_from_tile_store_request_pkt.send //= s.dut.recv_from_tile_store_request_pkt

    s.dut.send_to_sram_store_request_from_noc //= s.sink_to_mem_store_request.recv
    s.dut.send_to_tile_load_response //= s.sink_to_mem_load_response.recv
    s.dut.send_to_sram_load_request_from_noc //= s.sink_to_mem_load_request.recv

    s.src_from_noc.send //= s.dut.recv_from_inter_cgra_noc
    s.dut.send_to_inter_cgra_noc //= s.sink_to_noc.recv

    s.dut.send_to_ctrl_ring_pkt.rdy //= 0
    s.dut.recv_from_ctrl_ring_pkt.val //= 0
    s.dut.recv_from_ctrl_ring_pkt.msg //= CpuPktType()
    # Im2col engine ports are unused in this test.
    s.dut.send_to_im2col_engine_pkt.rdy //= 0
    s.dut.recv_from_im2col_pkt.val      //= 0
    s.dut.recv_from_im2col_pkt.msg      //= CpuPktType()

  def done(s):
    return s.src_from_tile_load_request_pkt.done()  and \
           s.src_from_tile_load_response_pkt.done() and \
           s.src_from_tile_store_request_pkt.done() and \
           s.sink_to_mem_load_request.done()  and \
           s.sink_to_mem_load_response.done() and \
           s.sink_to_mem_store_request.done() and \
           s.src_from_noc.done() and \
           s.sink_to_noc.done()

  def line_trace(s):
    return s.dut.line_trace()

#-------------------------------------------------------------------------
# run_rtl_sim
#-------------------------------------------------------------------------

def run_sim(test_harness, max_cycles = 20):

  # Create a simulator
  test_harness.elaborate()
  test_harness.apply( DefaultPassGroup() )
  test_harness.sim_reset()

  # Run simulation
  ncycles = 0
  print()
  print("{}:{}".format(ncycles, test_harness.line_trace()))
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print("{}:{}".format(ncycles, test_harness.line_trace()))

  # Check timeout
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

#-------------------------------------------------------------------------
# Test cases
#-------------------------------------------------------------------------

def mk_src_pkts(num_cgras, lst):
  src_pkts = [[] for _ in range(num_cgras)]
  src = 0
  for pkt in lst:
    if hasattr(pkt, 'fl_type'):
      if pkt.fl_type == 0:
        src = pkt.src
    else:
      src = pkt.src
    src_pkts[src].append(pkt)
  return src_pkts

data_nbits = 32
predicate_nbits = 1

num_cgra_columns = 4
num_cgra_rows = 1
num_cgras = num_cgra_columns * num_cgra_rows
num_tiles = 4
num_rd_tiles = 3
cgra_id_nbits = clog2(num_cgras)
ControllerIdType = mk_bits(cgra_id_nbits)
ctrl_mem_size = 16
num_fu_inports = 2
num_fu_outports = 2
num_tile_inports = 4
num_tile_outports = 4
data_mem_size_global = 16
addr_nbits = clog2(data_mem_size_global)
num_registers_per_reg_bank = 16
cgra_id = 0

idTo2d_map = {
        0: [0, 0],
        1: [1, 0],
        2: [2, 0],
        3: [3, 0]
}

controller2addr_map = {
        0: [0, 3],
        1: [4, 7],
        2: [8, 11],
        3: [12, 15],
}

DataType = mk_data(data_nbits, predicate_nbits)
DataAddrType = mk_bits(addr_nbits)

CtrlType = mk_ctrl(num_fu_inports,
                   num_fu_outports,
                   num_tile_inports,
                   num_tile_outports,
                   num_registers_per_reg_bank)

CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

CgraPayloadType = mk_cgra_payload(DataType,
                                  DataAddrType,
                                  CtrlType,
                                  CtrlAddrType)

InterCgraPktType = mk_inter_cgra_pkt(num_cgra_columns,
                                     num_cgra_rows,
                                     num_tiles,
                                     num_rd_tiles,
                                     CgraPayloadType)

IntraCgraPktType = mk_intra_cgra_pkt(num_cgra_columns,
                                     num_cgra_rows,
                                     num_tiles,
                                     CgraPayloadType)

from_tile_load_request_pkts = [
                   # src  dst src_x src_y dst_x dst_y src_tile dst_tile remote_src_port opq vc                 cmd
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,       0,              0,  0, CgraPayloadType(CMD_LOAD_REQUEST, data_addr = 1)),
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,       0,              0,  0, CgraPayloadType(CMD_LOAD_REQUEST, data_addr = 8)),
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,       0,              0,  0, CgraPayloadType(CMD_LOAD_REQUEST, data_addr = 13)),
]

from_tile_load_response_pkts = [
    InterCgraPktType(payload = CgraPayloadType(cmd = CMD_LOAD_RESPONSE, data = DataType(11, 1), data_addr = 11)),
    InterCgraPktType(payload = CgraPayloadType(cmd = CMD_LOAD_RESPONSE, data = DataType(14, 1), data_addr = 14)),
    InterCgraPktType(payload = CgraPayloadType(cmd = CMD_LOAD_RESPONSE, data = DataType(12, 1), data_addr = 12)),
]

from_tile_store_request_pkts = [
    InterCgraPktType(payload = CgraPayloadType(cmd = CMD_STORE_REQUEST, data = DataType(110, 1), data_addr = 11)),
    InterCgraPktType(payload = CgraPayloadType(cmd = CMD_STORE_REQUEST, data = DataType(300, 1), data_addr = 3)),
    InterCgraPktType(payload = CgraPayloadType(cmd = CMD_STORE_REQUEST, data = DataType(150, 1), data_addr = 15)),
]

expected_to_mem_load_request_msgs =  [InterCgraPktType(payload = CgraPayloadType(cmd = CMD_LOAD_REQUEST,  data = DataType(0,  1), data_addr = 2))]

expected_to_mem_load_response_addr_msgs = [DataAddrType(8), DataAddrType(9)]
expected_to_mem_load_response = [
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_RESPONSE, DataType(80, 1), data_addr = 8)),
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_RESPONSE, DataType(90, 1), data_addr = 9))
]
expected_to_mem_store_request_msgs =  [InterCgraPktType(payload = CgraPayloadType(cmd = CMD_STORE_REQUEST,  data = DataType(50,  1), data_addr = 5))]

from_noc_pkts = [
                   # src  dst src_x src_y dst_x dst_y src_tile dst_tile opq vc                 cmd
    InterCgraPktType(1,   0,  1,    0,    0,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_REQUEST,  data = DataType(0,  1), data_addr = 2)),
    InterCgraPktType(2,   1,  2,    0,    1,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(80, 1), data_addr = 8)),
    InterCgraPktType(0,   1,  0,    0,    1,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_STORE_REQUEST, data = DataType(50, 1), data_addr = 5)),
    InterCgraPktType(0,   1,  0,    0,    1,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(90, 1), data_addr = 9)),

]

# 1-VC round-robin order reflects NoCNiRTL's class-grouped egress inputs
# ([ctrl, req(ld_req, st_req, cpu_req), resp(ld_resp, reduce)]).
expected_to_noc_pkts = [
                   # src  dst src_x src_y dst_x dst_y src_tile dst_tile opq vc                 cmd
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_REQUEST,  data = DataType(0,   0), data_addr = 1)),
    InterCgraPktType(0,   2,  0,    0,    2,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_STORE_REQUEST, data = DataType(110, 1), data_addr = 11)),
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(11,  1), data_addr = 11)),

    InterCgraPktType(0,   2,  0,    0,    2,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_REQUEST,  data = DataType(0,   0), data_addr = 8)),
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_STORE_REQUEST, data = DataType(300, 1), data_addr = 3)),
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(14,  1), data_addr = 14)),

    InterCgraPktType(0,   3,  0,    0,    3,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_REQUEST,  data = DataType(0,   0), data_addr = 13)),
    InterCgraPktType(0,   3,  0,    0,    3,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_STORE_REQUEST, data = DataType(150, 1), data_addr = 15)),
    InterCgraPktType(0,   0,  0,    0,    0,    0,    0,       0,    0, 0,  0, CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(12,  1), data_addr = 12)),
]

def test_simple(cmdline_opts):
  print("[LOG] controller2addr_map: ", controller2addr_map)
  th = TestHarness(CgraPayloadType,
                   cgra_id,
                   from_tile_load_request_pkts,
                   from_tile_load_response_pkts,
                   from_tile_store_request_pkts,
                   expected_to_mem_load_request_msgs,
                   expected_to_mem_load_response,
                   expected_to_mem_store_request_msgs,
                   from_noc_pkts,
                   expected_to_noc_pkts,
                   controller2addr_map,
                   idTo2d_map,
                   num_rd_tiles,
                   num_cgra_columns,
                   num_cgra_rows,
                   num_tiles)
  th.elaborate()
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)

reduce_from_noc_pkts = [
                   # src dst src_x src_y dst_x dst_y src_tile dst_tile remote_src_port opq vc  payload
    InterCgraPktType(0,  0,  0,    0,    0,    0,    0,       0,       0,              0,  0, CgraPayloadType(CMD_GLOBAL_REDUCE_COUNT, data = DataType(2, 1))),
    InterCgraPktType(1,  0,  1,    0,    0,    0,    2,       4,       0,              0,  0, CgraPayloadType(CMD_GLOBAL_REDUCE_MUL,   data = DataType(3, 1))),
    InterCgraPktType(2,  0,  2,    0,    0,    0,    1,       4,       0,              0,  0, CgraPayloadType(CMD_GLOBAL_REDUCE_MUL,   data = DataType(5, 1))),
]

expected_reduce_to_noc_pkts = [
                   # src dst src_x src_y dst_x dst_y src_tile dst_tile remote_src_port opq vc  payload
    InterCgraPktType(0,  1,  0,    0,    1,    0,    4,       2,       0,              0,  0, CgraPayloadType(CMD_GLOBAL_REDUCE_MUL_RESPONSE, data = DataType(15, 1))),
    InterCgraPktType(0,  2,  0,    0,    2,    0,    4,       1,       0,              0,  0, CgraPayloadType(CMD_GLOBAL_REDUCE_MUL_RESPONSE, data = DataType(15, 1))),
]

def test_global_reduce_mul(cmdline_opts):
  th = TestHarness(CgraPayloadType,
                   cgra_id,
                   [], [], [], [], [], [],
                   reduce_from_noc_pkts,
                   expected_reduce_to_noc_pkts,
                   controller2addr_map,
                   idTo2d_map,
                   num_rd_tiles,
                   num_cgra_columns,
                   num_cgra_rows,
                   num_tiles)
  th.elaborate()
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


#-------------------------------------------------------------------------
# Remote DMA completion over NoC Resp VC (simultaneous with tile resp)
#-------------------------------------------------------------------------
# Issues DMA config + MVIN from a remote host node over the NoC, then
# fires dma_done and a tile load response in the same cycle; both must
# exit over the NoC Resp VC without dropping either packet, with
# CMD_DMA_DONE addressed to the originating host and preserving opaque.

class DmaDoneRespTestHarness( Component ):

  def construct( s, noc_ctrl_in_pkts, tile_ld_resp_pkts,
                 dma_done_msgs, exp_noc_resp_pkts,
                 num_noc_vcs = NOC_NUM_VCS ):
    DmaCmdType  = mk_dma_cmd()
    DmaDoneType = mk_dma_done( DmaCmdType.get_field_type( kAttrDmaTag ).nbits )

    s.num_noc_vcs  = num_noc_vcs
    s.src_noc_ctrl = TestSrcRTL( InterCgraPktType, noc_ctrl_in_pkts )
    s.src_ld_resp  = TestSrcRTL( InterCgraPktType, tile_ld_resp_pkts,
                                 initial_delay = 10 )
    s.src_dma_done = TestSrcRTL( DmaDoneType, dma_done_msgs,
                                 initial_delay = 10 )
    cmp_fn = (
      lambda a, b:
        a.dst == b.dst and a.dst_x == b.dst_x and a.dst_y == b.dst_y and
        a.opaque == b.opaque and
        a.payload.cmd == b.payload.cmd and
        a.payload.data == b.payload.data
    )
    s.sink_noc_resp = TestSinkRTL( InterCgraPktType, exp_noc_resp_pkts,
                                   cmp_fn = cmp_fn )

    s.dut = ControllerRTL( InterCgraPktType,
                           num_cgra_rows,
                           num_cgra_columns,
                           num_tiles,
                           controller2addr_map,
                           idTo2d_map,
                           has_dma_ports = True,
                           num_noc_vcs   = num_noc_vcs )

    s.dut.cgra_id       //= cgra_id
    s.src_ld_resp.send  //= s.dut.recv_from_tile_load_response_pkt
    s.src_dma_done.send //= s.dut.dma_done
    s.dut.dma_cmd.rdy   //= 1

    if num_noc_vcs == 1:
      s.src_noc_ctrl.send          //= s.dut.recv_from_inter_cgra_noc
      s.dut.send_to_inter_cgra_noc //= s.sink_noc_resp.recv
    else:
      noc_in  = s.dut.recv_from_inter_cgra_noc
      noc_out = s.dut.send_to_inter_cgra_noc
      s.src_noc_ctrl.send  //= noc_in[kVcCtrl]
      noc_in[kVcReq].val   //= 0
      noc_in[kVcReq].msg   //= InterCgraPktType()
      noc_in[kVcResp].val  //= 0
      noc_in[kVcResp].msg  //= InterCgraPktType()
      noc_out[kVcCtrl].rdy //= 1
      noc_out[kVcReq].rdy  //= 1
      noc_out[kVcResp]     //= s.sink_noc_resp.recv

    for ifc in [ s.dut.recv_from_tile_load_request_pkt,
                 s.dut.recv_from_tile_store_request_pkt,
                 s.dut.recv_from_ctrl_ring_pkt,
                 s.dut.recv_from_im2col_pkt,
                 s.dut.recv_from_dma_spm_wr_req,
                 s.dut.recv_from_dma_spm_rd_req,
                 s.dut.recv_from_sram_load_response ]:
      ifc.val //= 0
      ifc.msg //= ifc.msg.get_type()()
    for ifc in [ s.dut.send_to_ctrl_ring_pkt,
                 s.dut.send_to_im2col_engine_pkt,
                 s.dut.send_to_sram_load_request_from_noc,
                 s.dut.send_to_tile_load_response,
                 s.dut.send_to_sram_store_request_from_noc,
                 s.dut.send_to_dma_spm_rd_resp,
                 s.dut.send_to_sram_store_request_from_dma,
                 s.dut.send_to_sram_load_request_from_dma ]:
      ifc.rdy //= 0

  def done( s ):
    return ( s.src_noc_ctrl.done() and s.src_ld_resp.done() and
             s.src_dma_done.done() and s.sink_noc_resp.done() )

  def line_trace( s ):
    return s.dut.line_trace()


def test_dma_done_routes_over_noc_resp_vc( cmdline_opts ):
  DmaDoneType = mk_dma_done( mk_dma_cmd().get_field_type( kAttrDmaTag ).nbits )
  # Remote host node 3 configures tag=5 and launches MVIN on CGRA 0.
  noc_ctrl_in = [
    InterCgraPktType( 3, 0, 3, 0, 0, 0, num_tiles, 0, 0, 0, 0,
                      CgraPayloadType( CMD_DMA_CONFIG_TAG,
                                       data = DataType( 5, 1 ) ) ),
    InterCgraPktType( 3, 0, 3, 0, 0, 0, num_tiles, 0, 0, 0, 0,
                      CgraPayloadType( CMD_DMA_MVIN ) ),
  ]
  tile_ld_resp = [
    InterCgraPktType( 0, 2, 0, 0, 2, 0, 0, 1, 0, 0, 0,
                      CgraPayloadType( CMD_LOAD_RESPONSE,
                                       data = DataType( 42, 1 ),
                                       data_addr = 3 ) ),
  ]
  dma_done = [ DmaDoneType( 5 ) ]
  # dma_done connects directly to NoCNiRTL recv_resp, while tile_ld_resp
  # traverses a 1-cycle ChannelRTL, so CMD_DMA_DONE exits first.
  expected = [
    InterCgraPktType( 0, 3, 0, 0, 3, 0, num_tiles, num_tiles, 0, 5, 0,
                      CgraPayloadType( CMD_DMA_DONE,
                                       data = DataType( 5, 1 ) ) ),
    InterCgraPktType( 0, 2, 0, 0, 2, 0, 0, 1, 0, 0, 0,
                      CgraPayloadType( CMD_LOAD_RESPONSE,
                                       data = DataType( 42, 1 ),
                                       data_addr = 3 ) ),
  ]
  th = DmaDoneRespTestHarness( noc_ctrl_in, tile_ld_resp, dma_done, expected )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th, max_cycles = 30 )


#-------------------------------------------------------------------------
# Helper to tie off unused interfaces on ControllerRTL
#-------------------------------------------------------------------------

def _tie_off_unused( dut, skip ):
  recv_ifcs = [
    'recv_from_inter_cgra_noc',
    'recv_from_ctrl_ring_pkt',
    'recv_from_im2col_pkt',
    'recv_from_tile_load_request_pkt',
    'recv_from_tile_load_response_pkt',
    'recv_from_tile_store_request_pkt',
    'dma_done',
    'recv_from_dma_spm_wr_req',
    'recv_from_dma_spm_rd_req',
    'recv_from_sram_load_response',
  ]
  send_ifcs = [
    'send_to_inter_cgra_noc',
    'send_to_ctrl_ring_pkt',
    'send_to_im2col_engine_pkt',
    'send_to_sram_load_request_from_noc',
    'send_to_tile_load_response',
    'send_to_sram_store_request_from_noc',
    'dma_cmd',
    'send_to_dma_spm_rd_resp',
    'send_to_sram_store_request_from_dma',
    'send_to_sram_load_request_from_dma',
  ]
  for name in recv_ifcs:
    if name not in skip:
      ifc = getattr( dut, name )
      ifc.val //= 0
      ifc.msg //= ifc.msg.get_type()()
  for name in send_ifcs:
    if name not in skip:
      getattr( dut, name ).rdy //= 0


#-------------------------------------------------------------------------
# Ctrl-ring routing, launch-host tracking, and leaf-counter discard
#-------------------------------------------------------------------------

class CtrlRingTestHarness( Component ):

  def construct( s, ring_in_pkts, noc_in_pkts,
                 exp_noc_out_pkts, exp_ring_out_pkts,
                 has_global_reduce  = True,
                 ring_initial_delay = 0 ):
    s.src_ring  = TestSrcRTL( IntraCgraPktType, ring_in_pkts,
                              initial_delay = ring_initial_delay )
    s.src_noc   = TestSrcRTL( InterCgraPktType, noc_in_pkts )
    s.sink_noc  = TestSinkRTL( InterCgraPktType, exp_noc_out_pkts )
    s.sink_ring = TestSinkRTL( IntraCgraPktType, exp_ring_out_pkts )

    s.dut = ControllerRTL( InterCgraPktType,
                           num_cgra_rows,
                           num_cgra_columns,
                           num_tiles,
                           controller2addr_map,
                           idTo2d_map,
                           has_global_reduce = has_global_reduce )

    s.dut.cgra_id                //= cgra_id
    s.src_ring.send              //= s.dut.recv_from_ctrl_ring_pkt
    s.src_noc.send               //= s.dut.recv_from_inter_cgra_noc
    s.dut.send_to_inter_cgra_noc //= s.sink_noc.recv
    s.dut.send_to_ctrl_ring_pkt  //= s.sink_ring.recv

    _tie_off_unused( s.dut, {
      'recv_from_ctrl_ring_pkt',
      'recv_from_inter_cgra_noc', 'send_to_inter_cgra_noc',
      'send_to_ctrl_ring_pkt',
    } )

  def done( s ):
    return ( s.src_ring.done() and s.src_noc.done() and
             s.sink_noc.done() and s.sink_ring.done() )

  def line_trace( s ):
    return s.dut.line_trace()


def test_ctrl_ring_launch_host_and_leaf_discard( cmdline_opts ):
  # NoC -> ctrl ring, with CMD_LEAF_COUNTER_COMPLETE discarded and
  # CMD_LAUNCH from remote host node 3 latching launch_host_id = 3.
  noc_in_pkts = [
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 2, 3, 0, 0, 0,
                      CgraPayloadType( CMD_CONST, data = DataType(11, 1) ) ),
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_LEAF_COUNTER_COMPLETE ) ),
    InterCgraPktType( 3, 0, 3, 0, 0, 0, 1, 0, 0, 0, 0,
                      CgraPayloadType( CMD_LAUNCH ) ),
  ]
  # Ctrl ring -> NoC after launch_host_id has latched:
  #   - explicit non-zero dst_cgra_id = 2 is preserved;
  #   - tile-emitted CMD_COMPLETE with dst_cgra_id = 0 redirects to
  #     launch_host_id = 3.
  ring_in_pkts = [
    IntraCgraPktType(
      3, 1, 0, 2, 0, 0, 2, 0, 0, 0,
      CgraPayloadType( CMD_COMPLETE, data = DataType(99, 1) ),
    ),
    IntraCgraPktType(
      2, num_tiles, 0, 0, 0, 0, 0, 0, 0, 0,
      CgraPayloadType( CMD_COMPLETE, data = DataType(77, 1) ),
    ),
  ]
  exp_noc_out = [
    InterCgraPktType(
      0, 2, 0, 0, 2, 0, 3, 1, 0, 0, 0,
      CgraPayloadType( CMD_COMPLETE, data = DataType(99, 1) ),
    ),
    InterCgraPktType(
      0, 3, 0, 0, 3, 0, 2, num_tiles, 0, 0, 0,
      CgraPayloadType( CMD_COMPLETE, data = DataType(77, 1) ),
    ),
  ]
  exp_ring_out = [
    IntraCgraPktType( 2, 3, 1, 0, 1, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_CONST, data = DataType(11, 1) ) ),
    IntraCgraPktType( 1, 0, 3, 0, 3, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_LAUNCH ) ),
  ]
  th = CtrlRingTestHarness( ring_in_pkts, noc_in_pkts,
                            exp_noc_out, exp_ring_out,
                            ring_initial_delay = 6 )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Controller without the global reduce unit
#-------------------------------------------------------------------------

def test_no_global_reduce_unit_drains_reduce_pkts( cmdline_opts ):
  # Built without the reduce unit, the controller drops stray reduce
  # packets from the NoC and keeps forwarding everything else.
  noc_in_pkts = [
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 2, 3, 0, 0, 0,
                      CgraPayloadType( CMD_GLOBAL_REDUCE_COUNT,
                                       data = DataType(2, 1) ) ),
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 2, 3, 0, 0, 0,
                      CgraPayloadType( CMD_GLOBAL_REDUCE_ADD,
                                       data = DataType(5, 1) ) ),
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 2, 3, 0, 0, 0,
                      CgraPayloadType( CMD_CONST, data = DataType(11, 1) ) ),
  ]
  exp_ring_out = [
    IntraCgraPktType( 2, 3, 1, 0, 1, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_CONST, data = DataType(11, 1) ) ),
  ]
  th = CtrlRingTestHarness( [], noc_in_pkts, [], exp_ring_out,
                            has_global_reduce = False )
  th.elaborate()
  assert not hasattr( th.dut, 'global_reduce_unit' )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# DMA command configuration registers, MVIN/MVOUT launch, and SPM bridge
#-------------------------------------------------------------------------

class DmaCfgAndBridgeTestHarness( Component ):

  def construct( s, noc_in_pkts, exp_dma_cmds,
                 wr_reqs, rd_reqs, rd_resps ):
    DmaCmdType        = mk_dma_cmd()
    DmaDataType       = mk_dma_data()
    DmaSpmAddrType    = DmaCmdType.get_field_type( kAttrSpmAddr )
    DmaSpmDataType    = DmaDataType.get_field_type( kAttrSpmData )
    DmaSpmWriteReq    = mk_dma_spm_write_req( DmaSpmAddrType.nbits,
                                              DmaSpmDataType.nbits )
    DmaSpmReadReq     = mk_dma_spm_read_req( DmaSpmAddrType.nbits )
    DmaSpmReadResp    = mk_dma_spm_read_resp( DmaSpmDataType.nbits )

    s.src_noc      = TestSrcRTL( InterCgraPktType, noc_in_pkts )
    s.sink_dma_cmd = TestSinkRTL( DmaCmdType, exp_dma_cmds )

    s.src_wr_req   = TestSrcRTL( DmaSpmWriteReq, wr_reqs )
    s.sink_wr_req  = TestSinkRTL( DmaSpmWriteReq, wr_reqs )
    s.src_rd_req   = TestSrcRTL( DmaSpmReadReq, rd_reqs )
    s.sink_rd_req  = TestSinkRTL( DmaSpmReadReq, rd_reqs )
    s.src_rd_resp  = TestSrcRTL( DmaSpmReadResp, rd_resps )
    s.sink_rd_resp = TestSinkRTL( DmaSpmReadResp, rd_resps )

    s.dut = ControllerRTL( InterCgraPktType,
                           num_cgra_rows,
                           num_cgra_columns,
                           num_tiles,
                           controller2addr_map,
                           idTo2d_map,
                           has_dma_ports = True )

    s.dut.cgra_id    //= cgra_id
    s.src_noc.send   //= s.dut.recv_from_inter_cgra_noc
    s.dut.dma_cmd    //= s.sink_dma_cmd.recv

    s.src_wr_req.send                         //= (
      s.dut.recv_from_dma_spm_wr_req )
    s.dut.send_to_sram_store_request_from_dma //= s.sink_wr_req.recv
    s.src_rd_req.send                         //= (
      s.dut.recv_from_dma_spm_rd_req )
    s.dut.send_to_sram_load_request_from_dma  //= s.sink_rd_req.recv
    s.src_rd_resp.send                        //= (
      s.dut.recv_from_sram_load_response )
    s.dut.send_to_dma_spm_rd_resp             //= s.sink_rd_resp.recv

    _tie_off_unused( s.dut, {
      'recv_from_inter_cgra_noc', 'dma_cmd',
      'recv_from_dma_spm_wr_req', 'send_to_sram_store_request_from_dma',
      'recv_from_dma_spm_rd_req', 'send_to_sram_load_request_from_dma',
      'recv_from_sram_load_response', 'send_to_dma_spm_rd_resp',
    } )

  def done( s ):
    return ( s.src_noc.done() and s.sink_dma_cmd.done() and
             s.src_wr_req.done() and s.sink_wr_req.done() and
             s.src_rd_req.done() and s.sink_rd_req.done() and
             s.src_rd_resp.done() and s.sink_rd_resp.done() )

  def line_trace( s ):
    return s.dut.line_trace()


def test_dma_cfg_launch_and_spm_bridge( cmdline_opts ):
  DmaCmdType     = mk_dma_cmd()
  DmaDataType    = mk_dma_data()
  DmaSpmAddrType = DmaCmdType.get_field_type( kAttrSpmAddr )
  DmaSpmDataType = DmaDataType.get_field_type( kAttrSpmData )
  DmaSpmWriteReq = mk_dma_spm_write_req( DmaSpmAddrType.nbits,
                                         DmaSpmDataType.nbits )
  DmaSpmReadReq  = mk_dma_spm_read_req( DmaSpmAddrType.nbits )
  DmaSpmReadResp = mk_dma_spm_read_resp( DmaSpmDataType.nbits )

  noc_in_pkts = [
    InterCgraPktType( payload = CgraPayloadType(
      CMD_DMA_CONFIG_DRAM_ADDR_LO, data = DataType(0x12345678, 1) ) ),
    InterCgraPktType( payload = CgraPayloadType(
      CMD_DMA_CONFIG_DRAM_ADDR_HI, data = DataType(0x0000000A, 1) ) ),
    InterCgraPktType( payload = CgraPayloadType(
      CMD_DMA_CONFIG_SPM_ADDR, data_addr = 6 ) ),
    InterCgraPktType( payload = CgraPayloadType(
      CMD_DMA_CONFIG_BYTES, data = DataType(64, 1) ) ),
    InterCgraPktType( payload = CgraPayloadType(
      CMD_DMA_CONFIG_TAG, data = DataType(3, 1) ) ),
    InterCgraPktType( payload = CgraPayloadType( CMD_DMA_MVIN ) ),
    InterCgraPktType( payload = CgraPayloadType(
      CMD_DMA_CONFIG_TAG, data = DataType(9, 1) ) ),
    InterCgraPktType( payload = CgraPayloadType( CMD_DMA_MVOUT ) ),
  ]
  exp_dma_cmds = [
    DmaCmdType( DMA_MVIN,  0x0000000A12345678, 6, 64, 3 ),
    DmaCmdType( DMA_MVOUT, 0x0000000A12345678, 6, 64, 9 ),
  ]
  wr_reqs  = [ DmaSpmWriteReq( 4, 0xCAFEBABE, 1 ) ]
  rd_reqs  = [ DmaSpmReadReq( 8 ) ]
  rd_resps = [ DmaSpmReadResp( 0xDEADBEEF ) ]

  th = DmaCfgAndBridgeTestHarness( noc_in_pkts, exp_dma_cmds,
                                   wr_reqs, rd_reqs, rd_resps )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Im2col engine command fork and preload injection into NoC crossbar
#-------------------------------------------------------------------------

class Im2colTestHarness( Component ):

  def construct( s, noc_in_pkts, im2col_preload_pkts,
                 exp_im2col_cmds, exp_noc_pkts ):
    s.src_noc         = TestSrcRTL( InterCgraPktType, noc_in_pkts )
    s.src_im2col      = TestSrcRTL( IntraCgraPktType, im2col_preload_pkts )
    s.sink_im2col_cmd = TestSinkRTL( IntraCgraPktType, exp_im2col_cmds )
    s.sink_noc        = TestSinkRTL( InterCgraPktType, exp_noc_pkts )

    s.dut = ControllerRTL( InterCgraPktType,
                           num_cgra_rows,
                           num_cgra_columns,
                           num_tiles,
                           controller2addr_map,
                           idTo2d_map,
                           has_im2col_engine = True )

    s.dut.cgra_id                   //= cgra_id
    s.src_noc.send                  //= s.dut.recv_from_inter_cgra_noc
    s.src_im2col.send               //= s.dut.recv_from_im2col_pkt
    s.dut.send_to_im2col_engine_pkt //= s.sink_im2col_cmd.recv
    s.dut.send_to_inter_cgra_noc    //= s.sink_noc.recv

    _tie_off_unused( s.dut, {
      'recv_from_inter_cgra_noc', 'recv_from_im2col_pkt',
      'send_to_im2col_engine_pkt', 'send_to_inter_cgra_noc',
    } )

  def done( s ):
    return ( s.src_noc.done() and s.src_im2col.done() and
             s.sink_im2col_cmd.done() and s.sink_noc.done() )

  def line_trace( s ):
    return s.dut.line_trace()


def test_im2col_cmd_fork_and_preload( cmdline_opts ):
  noc_in_pkts = [
    InterCgraPktType( payload = CgraPayloadType(
      CMD_IM2COL_H, data = DataType(8, 1) ) ),
    InterCgraPktType( payload = CgraPayloadType(
      CMD_IM2COL_DST_SRAM_BASE, data_addr = 10 ) ),
    InterCgraPktType( payload = CgraPayloadType( CMD_IM2COL_LAUNCH ) ),
  ]
  exp_im2col_cmds = [
    IntraCgraPktType( payload = CgraPayloadType(
      CMD_IM2COL_H, data = DataType(8, 1) ) ),
    IntraCgraPktType( payload = CgraPayloadType(
      CMD_IM2COL_DST_SRAM_BASE, data_addr = 10 ) ),
    IntraCgraPktType( payload = CgraPayloadType( CMD_IM2COL_LAUNCH ) ),
  ]
  # Preload store at data_addr 10 -> addr2controller_lut maps to CGRA 2.
  im2col_preload = [
    IntraCgraPktType( 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_STORE_REQUEST,
                                       data = DataType(77, 1),
                                       data_addr = 10 ) ),
  ]
  exp_noc = [
    InterCgraPktType( 0, 2, 0, 0, 2, 0, num_tiles, 1, 0, 0, 0,
                      CgraPayloadType( CMD_STORE_REQUEST,
                                       data = DataType(77, 1),
                                       data_addr = 10 ) ),
  ]
  th = Im2colTestHarness( noc_in_pkts, im2col_preload, exp_im2col_cmds,
                          exp_noc )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


#-------------------------------------------------------------------------
# Test 7: Unwired ctrl-ring ports (mirrors CgraRTL has_ctrl_ring = False)
#-------------------------------------------------------------------------

class UnwiredCtrlRingHarness( Component ):

  def construct( s ):
    s.dut = ControllerRTL( InterCgraPktType,
                           num_cgra_rows, num_cgra_columns,
                           num_tiles, controller2addr_map, idTo2d_map )
    s.dut.cgra_id //= 0
    s.dut.recv_from_inter_cgra_noc.val         //= 0
    s.dut.recv_from_inter_cgra_noc.msg         //= InterCgraPktType()
    s.dut.send_to_inter_cgra_noc.rdy           //= 1
    s.dut.recv_from_tile_load_request_pkt.val  //= 0
    s.dut.recv_from_tile_load_request_pkt.msg  //= InterCgraPktType()
    s.dut.recv_from_tile_load_response_pkt.val //= 0
    s.dut.recv_from_tile_load_response_pkt.msg //= InterCgraPktType()
    s.dut.recv_from_tile_store_request_pkt.val //= 0
    s.dut.recv_from_tile_store_request_pkt.msg //= InterCgraPktType()
    s.dut.send_to_sram_load_request_from_noc.rdy  //= 1
    s.dut.send_to_tile_load_response.rdy          //= 1
    s.dut.send_to_sram_store_request_from_noc.rdy //= 1
    s.dut.send_to_im2col_engine_pkt.rdy           //= 0
    s.dut.recv_from_im2col_pkt.val                //= 0
    s.dut.recv_from_im2col_pkt.msg                //= IntraCgraPktType()
    # Intentionally leave recv_from_ctrl_ring_pkt and
    # send_to_ctrl_ring_pkt unwired (as in CgraRTL has_ctrl_ring = False).

  def done( s ):
    return True

  def line_trace( s ):
    return s.dut.line_trace()


def test_unwired_ctrl_ring_elaboration( cmdline_opts ):
  th = UnwiredCtrlRingHarness()
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th, max_cycles = 5 )


#-------------------------------------------------------------------------
# CMD_COMPLETE waits for pending data-memory writes
#-------------------------------------------------------------------------

class CompleteDrainHarness( Component ):

  def construct( s, ring_in_pkts, exp_noc_out_pkts, pending_cycles ):
    s.src_ring = TestSrcRTL( IntraCgraPktType, ring_in_pkts )
    s.sink_noc = TestSinkRTL( InterCgraPktType, exp_noc_out_pkts )

    s.dut = ControllerRTL( InterCgraPktType,
                           num_cgra_rows,
                           num_cgra_columns,
                           num_tiles,
                           controller2addr_map,
                           idTo2d_map )

    s.dut.cgra_id                //= cgra_id
    s.src_ring.send              //= s.dut.recv_from_ctrl_ring_pkt
    s.dut.send_to_inter_cgra_noc //= s.sink_noc.recv

    _tie_off_unused( s.dut, {
      'recv_from_ctrl_ring_pkt', 'send_to_inter_cgra_noc',
    } )

    # Stands in for DataMemControllerRTL.write_pending: high for the first
    # pending_cycles cycles after reset.
    s.cycle = Wire( 8 )

    @update_ff
    def count_cycles():
      if s.reset:
        s.cycle <<= 0
      elif s.cycle < 255:
        s.cycle <<= s.cycle + 1

    @update
    def drive_pending():
      s.dut.mem_write_pending @= s.cycle < pending_cycles

  def done( s ):
    return s.src_ring.done() and s.sink_noc.done()

  def line_trace( s ):
    return s.dut.line_trace()


def _complete_out_cycle( pending_cycles, cmdline_opts ):
  ring_in_pkts = [
    IntraCgraPktType(
      3, 1, 0, 2, 0, 0, 2, 0, 0, 0,
      CgraPayloadType( CMD_COMPLETE, data = DataType(99, 1) ),
    ),
  ]
  exp_noc_out = [
    InterCgraPktType(
      0, 2, 0, 0, 2, 0, 3, 1, 0, 0, 0,
      CgraPayloadType( CMD_COMPLETE, data = DataType(99, 1) ),
    ),
  ]
  th = CompleteDrainHarness( ring_in_pkts, exp_noc_out, pending_cycles )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  th.apply( DefaultPassGroup() )
  th.sim_reset()
  out_cycle = None
  for ncycles in range( 50 ):
    out = th.dut.send_to_inter_cgra_noc
    if ( out_cycle is None ) and out.val & out.rdy:
      out_cycle = ncycles
    th.sim_tick()
    # The sink compares the packet with exp_noc_out on its tick.
    if th.done():
      break
  assert out_cycle is not None, "CMD_COMPLETE never left the controller"
  assert th.done()
  return out_cycle


def test_complete_waits_for_pending_writes( cmdline_opts ):
  # Without pending writes COMPLETE goes out right away; with writes
  # pending for 10 cycles it leaves only once they have landed.
  free_cycle = _complete_out_cycle( 0, cmdline_opts )
  held_cycle = _complete_out_cycle( 10, cmdline_opts )
  assert free_cycle < 10
  assert held_cycle >= 10


#-------------------------------------------------------------------------
# 3-VC ControllerRTL egress separation and Resp > Ctrl priority
#-------------------------------------------------------------------------

class MultiVcControllerHarness( Component ):

  def construct( s, ring_in_pkts, tile_ld_req_pkts, tile_ld_resp_pkts,
                 noc_ctrl_in_pkts, noc_resp_in_pkts,
                 exp_noc_ctrl_out, exp_noc_req_out, exp_noc_resp_out,
                 exp_ring_out, exp_tile_resp_out,
                 has_global_reduce = True,
                 noc_req_in_pkts   = None,
                 exp_mem_ld_req    = None ):
    s.dut = ControllerRTL(
      InterCgraPktType,
      num_cgra_rows, num_cgra_columns,
      num_tiles, controller2addr_map, idTo2d_map,
      has_global_reduce = has_global_reduce,
      num_noc_vcs       = NOC_NUM_VCS,
    )
    s.dut.cgra_id           //= 0
    s.dut.mem_write_pending //= 0

    s.src_ring     = TestSrcRTL( IntraCgraPktType, ring_in_pkts )
    s.src_ld_req   = TestSrcRTL( InterCgraPktType, tile_ld_req_pkts )
    s.src_ld_resp  = TestSrcRTL( InterCgraPktType, tile_ld_resp_pkts )
    s.src_noc_ctrl = TestSrcRTL( InterCgraPktType, noc_ctrl_in_pkts )
    s.src_noc_req  = TestSrcRTL( InterCgraPktType, noc_req_in_pkts or [] )
    s.src_noc_resp = TestSrcRTL( InterCgraPktType, noc_resp_in_pkts )

    cmp_inter = (
      lambda a, b:
        a.dst == b.dst and a.dst_x == b.dst_x and a.dst_y == b.dst_y and
        a.payload.cmd == b.payload.cmd and
        a.payload.data == b.payload.data and
        a.payload.data_addr == b.payload.data_addr
    )
    cmp_intra = (
      lambda a, b:
        a.payload.cmd == b.payload.cmd and
        a.payload.data == b.payload.data
    )

    s.snk_noc_ctrl  = TestSinkRTL( InterCgraPktType, exp_noc_ctrl_out,
                                   cmp_fn = cmp_inter )
    s.snk_noc_req   = TestSinkRTL( InterCgraPktType, exp_noc_req_out,
                                   cmp_fn = cmp_inter )
    s.snk_noc_resp  = TestSinkRTL( InterCgraPktType, exp_noc_resp_out,
                                   cmp_fn = cmp_inter )
    s.snk_ring      = TestSinkRTL( IntraCgraPktType, exp_ring_out,
                                   cmp_fn = cmp_intra )
    s.snk_tile_resp = TestSinkRTL( InterCgraPktType, exp_tile_resp_out,
                                   cmp_fn = cmp_inter )
    s.snk_mem_ld    = TestSinkRTL( InterCgraPktType, exp_mem_ld_req or [],
                                   cmp_fn = cmp_inter )

    s.src_ring.send                  //= s.dut.recv_from_ctrl_ring_pkt
    s.src_ld_req.send                //= s.dut.recv_from_tile_load_request_pkt
    s.src_ld_resp.send               //= s.dut.recv_from_tile_load_response_pkt
    s.dut.send_to_ctrl_ring_pkt      //= s.snk_ring.recv
    s.dut.send_to_tile_load_response //= s.snk_tile_resp.recv

    s.src_noc_ctrl.send //= s.dut.recv_from_inter_cgra_noc[kVcCtrl]
    s.src_noc_req.send  //= s.dut.recv_from_inter_cgra_noc[kVcReq]
    s.src_noc_resp.send //= s.dut.recv_from_inter_cgra_noc[kVcResp]

    s.dut.send_to_inter_cgra_noc[kVcCtrl] //= s.snk_noc_ctrl.recv
    s.dut.send_to_inter_cgra_noc[kVcReq]  //= s.snk_noc_req.recv
    s.dut.send_to_inter_cgra_noc[kVcResp] //= s.snk_noc_resp.recv

    s.dut.recv_from_tile_store_request_pkt.val    //= 0
    s.dut.recv_from_tile_store_request_pkt.msg    //= InterCgraPktType()
    s.dut.send_to_sram_load_request_from_noc      //= s.snk_mem_ld.recv
    s.dut.send_to_sram_store_request_from_noc.rdy //= 1
    s.dut.send_to_im2col_engine_pkt.rdy           //= 0
    s.dut.recv_from_im2col_pkt.val                //= 0
    s.dut.recv_from_im2col_pkt.msg                //= IntraCgraPktType()

  def done( s ):
    return (
      s.src_ring.done() and s.src_ld_req.done() and s.src_ld_resp.done() and
      s.src_noc_ctrl.done() and s.src_noc_req.done() and
      s.src_noc_resp.done() and
      s.snk_noc_ctrl.done() and s.snk_noc_req.done() and
      s.snk_noc_resp.done() and s.snk_ring.done() and
      s.snk_tile_resp.done() and s.snk_mem_ld.done()
    )

  def line_trace( s ):
    return s.dut.line_trace()


def test_controller_3vc_routing_and_resp_priority( cmdline_opts ):
  # Egress separation: ctrl-ring CMD_COMPLETE -> VC0, tile load req
  # (addr 10 -> CGRA 2) -> VC1, tile load resp -> VC2.
  ring_in = [
    IntraCgraPktType( 2, num_tiles, 0, 1, 0, 0, 1, 0, 0, 0,
                      CgraPayloadType( CMD_COMPLETE, DataType(9, 1) ) ),
  ]
  tile_ld_req = [
    InterCgraPktType( 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_LOAD_REQUEST,
                                       data = DataType(0, 1),
                                       data_addr = 10 ) ),
  ]
  tile_ld_resp = [
    InterCgraPktType( 0, 1, 0, 0, 1, 0, 0, 2, 0, 0, 0,
                      CgraPayloadType( CMD_LOAD_RESPONSE,
                                       data = DataType(88, 1),
                                       data_addr = 3 ) ),
  ]

  exp_noc_ctrl = [
    InterCgraPktType( 0, 1, 0, 0, 1, 0, 2, num_tiles, 0, 0, 0,
                      CgraPayloadType( CMD_COMPLETE, DataType(9, 1) ) ),
  ]
  exp_noc_req = [
    InterCgraPktType( 0, 2, 0, 0, 2, 0, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_LOAD_REQUEST,
                                       data = DataType(0, 1),
                                       data_addr = 10 ) ),
  ]
  exp_noc_resp = [ tile_ld_resp[0] ]

  # Simultaneous VC0 CMD_CONFIG and VC2 CMD_GLOBAL_REDUCE_ADD_RESPONSE:
  # VC2 must win send_to_ctrl_ring_pkt first without dropping VC0;
  # tile-bound VC2 CMD_LOAD_RESPONSE drains to send_to_tile_load_response.
  noc_ctrl_in = [
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 0, 2, 0, 0, 0,
                      CgraPayloadType( CMD_CONFIG, DataType(11, 1) ) ),
  ]
  noc_resp_in = [
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 0, 2, 0, 0, 0,
                      CgraPayloadType( CMD_GLOBAL_REDUCE_ADD_RESPONSE,
                                       data = DataType(22, 1) ) ),
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 0, 2, 0, 0, 0,
                      CgraPayloadType( CMD_LOAD_RESPONSE,
                                       data = DataType(33, 1),
                                       data_addr = 10 ) ),
  ]
  exp_ring_out = [
    IntraCgraPktType( 0, 2, 1, 0, 1, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_GLOBAL_REDUCE_ADD_RESPONSE,
                                       data = DataType(22, 1) ) ),
    IntraCgraPktType( 0, 2, 1, 0, 1, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_CONFIG, DataType(11, 1) ) ),
  ]
  exp_tile_resp = [ noc_resp_in[1] ]

  th = MultiVcControllerHarness(
    ring_in, tile_ld_req, tile_ld_resp, noc_ctrl_in, noc_resp_in,
    exp_noc_ctrl, exp_noc_req, exp_noc_resp,
    exp_ring_out, exp_tile_resp,
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


def test_controller_3vc_no_global_reduce_drains_reduce_pkts( cmdline_opts ):
  # Built in 3-VC mode without the global reduce unit, stray reduce
  # packets arriving on VC0 drain instead of stalling subsequent VC0
  # control packets.
  noc_ctrl_in = [
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_GLOBAL_REDUCE_COUNT,
                                       data = DataType(2, 1) ) ),
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_GLOBAL_REDUCE_ADD,
                                       data = DataType(5, 1) ) ),
    InterCgraPktType( 1, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0,
                      CgraPayloadType( CMD_LAUNCH, DataType(17, 1) ) ),
  ]
  exp_ring_out = [
    IntraCgraPktType( 0, 1, 1, 0, 1, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_LAUNCH, DataType(17, 1) ) ),
  ]
  th = MultiVcControllerHarness(
    [], [], [], noc_ctrl_in, [],
    [], [], [],
    exp_ring_out, [],
    has_global_reduce = False,
  )
  th.elaborate()
  assert not hasattr( th.dut, 'global_reduce_unit' )
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )


def test_controller_3vc_drains_unknown_vc_pkts( cmdline_opts ):
  # Stray / unrecognized opcodes on any VC (e.g., an accelerator-only
  # command or host-bound CMD_DMA_DONE arriving on Req, Resp, or Ctrl)
  # must drain instead of head-of-line blocking subsequent valid packets.
  stray = InterCgraPktType( 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
                            CgraPayloadType( CMD_DMA_DONE ) )
  valid_ctrl = InterCgraPktType(
    1, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0,
    CgraPayloadType( CMD_LAUNCH, DataType(41, 1) ),
  )
  valid_req = InterCgraPktType(
    1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
    CgraPayloadType( CMD_LOAD_REQUEST, data_addr = 2 ),
  )
  valid_resp = InterCgraPktType(
    1, 0, 1, 0, 0, 0, 0, 2, 0, 0, 0,
    CgraPayloadType( CMD_LOAD_RESPONSE, DataType(63, 1), data_addr = 3 ),
  )
  exp_ring = [
    IntraCgraPktType( 0, 1, 1, 0, 1, 0, 0, 0, 0, 0,
                      CgraPayloadType( CMD_LAUNCH, DataType(41, 1) ) ),
  ]
  th = MultiVcControllerHarness(
    [], [], [], [ stray, valid_ctrl ], [ stray, valid_resp ],
    [], [], [],
    exp_ring, [ valid_resp ],
    noc_req_in_pkts = [ stray, valid_req ],
    exp_mem_ld_req  = [ valid_req ],
  )
  th.elaborate()
  th = config_model_with_cmdline_opts( th, cmdline_opts, duts = [ 'dut' ] )
  run_sim( th )

"""
==========================================================================
DataMemControllerRTL_test.py
==========================================================================
Test cases for DataMemControllerRTL.

Author : Cheng Tan, Yanghui Ou
  Date : Aug 28, 2025; Dec 17, 2026
"""

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..DataMemControllerRTL import DataMemControllerRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.messages import *
from ....lib.opt_type import *


#-------------------------------------------------------------------------
# TestHarness
#-------------------------------------------------------------------------

class TestHarness( Component ):

  def construct( s,
                 NocPktType,
                 data_mem_size_global,
                 data_mem_size_per_bank,
                 num_banks,
                 rd_tiles,
                 wr_tiles,
                 num_cgra_rows,
                 num_cgra_columns,
                 num_tiles,
                 read_addr,
                 read_data,
                 write_addr,
                 write_data,
                 noc_recv_load,
                 send_to_noc_load_request_pkt,
                 send_to_noc_store_pkt,
                 noc_load_req                = None,
                 noc_store_req               = None,
                 noc_load_resp_out           = None,
                 mem_access_is_combinational = True,
                 idTo2d_map                  = None,
                 cgra_id                     = 0,
                 address_lower               = 0,
                 address_upper               = 31 ):

    CgraPayloadType = NocPktType.get_field_type( kAttrPayload )
    DataType        = CgraPayloadType.get_field_type( kAttrData )
    DataAddrType    = CgraPayloadType.get_field_type( kAttrDataAddr )

    s.num_banks = num_banks
    s.rd_tiles  = rd_tiles
    s.wr_tiles  = wr_tiles

    s.recv_raddr = [
      TestSrcRTL( DataAddrType, read_addr[i] ) for i in range( rd_tiles )
    ]
    s.send_rdata = [
      TestSinkRTL( DataType, read_data[i] ) for i in range( rd_tiles )
    ]
    s.recv_waddr = [
      TestSrcRTL( DataAddrType, write_addr[i] ) for i in range( wr_tiles )
    ]
    s.recv_wdata = [
      TestSrcRTL( DataType, write_data[i] ) for i in range( wr_tiles )
    ]

    s.recv_from_noc           = TestSrcRTL ( NocPktType, noc_recv_load )
    s.recv_from_noc_load_req  = TestSrcRTL ( NocPktType, noc_load_req  or [] )
    s.recv_from_noc_store_req = TestSrcRTL ( NocPktType, noc_store_req or [] )

    s.send_to_noc_load_resp        = TestSinkRTL(
      NocPktType, noc_load_resp_out or []
    )
    s.send_to_noc_load_request_pkt = TestSinkRTL(
      NocPktType, send_to_noc_load_request_pkt
    )
    s.send_to_noc_store_pkt        = TestSinkRTL(
      NocPktType, send_to_noc_store_pkt
    )

    s.mem_controller = DataMemControllerRTL(
      NocPktType,
      data_mem_size_global,
      data_mem_size_per_bank,
      num_banks,
      rd_tiles,
      wr_tiles,
      num_cgra_rows,
      num_cgra_columns,
      num_tiles,
      mem_access_is_combinational = mem_access_is_combinational,
      idTo2d_map                  = idTo2d_map or {0: [0, 0]},
    )

    for i in range( rd_tiles ):
      s.mem_controller.recv_raddr[i] //= s.recv_raddr[i].send
      s.mem_controller.send_rdata[i] //= s.send_rdata[i].recv

    for i in range( wr_tiles ):
      s.mem_controller.recv_waddr[i] //= s.recv_waddr[i].send
      s.mem_controller.recv_wdata[i] //= s.recv_wdata[i].send

    s.mem_controller.recv_from_noc_load_request      //= \
      s.recv_from_noc_load_req.send
    s.mem_controller.recv_from_noc_store_request     //= \
      s.recv_from_noc_store_req.send
    s.mem_controller.send_to_noc_load_response_pkt   //= \
      s.send_to_noc_load_resp.recv
    s.mem_controller.recv_from_noc_load_response_pkt //= \
      s.recv_from_noc.send
    s.mem_controller.send_to_noc_load_request_pkt    //= \
      s.send_to_noc_load_request_pkt.recv
    s.mem_controller.send_to_noc_store_pkt           //= \
      s.send_to_noc_store_pkt.recv

    s.mem_controller.recv_from_controller_spm_wr_req.val //= b1(0)
    s.mem_controller.recv_from_controller_spm_rd_req.val //= b1(0)
    s.mem_controller.send_to_controller_spm_rd_resp.rdy  //= b1(1)

    s.mem_controller.cgra_id       //= cgra_id
    s.mem_controller.address_lower //= address_lower
    s.mem_controller.address_upper //= address_upper

  def done( s ):
    for i in range( s.rd_tiles ):
      if not s.recv_raddr[i].done() or not s.send_rdata[i].done():
        return False

    for i in range( s.wr_tiles ):
      if not s.recv_waddr[i].done() or not s.recv_wdata[i].done():
        return False

    if (
      not s.send_to_noc_load_request_pkt.done()
      or not s.send_to_noc_store_pkt.done()
      or not s.recv_from_noc.done()
      or not s.recv_from_noc_load_req.done()
      or not s.recv_from_noc_store_req.done()
      or not s.send_to_noc_load_resp.done()
    ):
      return False

    return True

  def line_trace( s ):
    return s.mem_controller.line_trace()


#-------------------------------------------------------------------------
# run_sim
#-------------------------------------------------------------------------

def run_sim( test_harness, max_cycles = 40 ):
  test_harness.apply( DefaultPassGroup() )
  test_harness.sim_reset()

  ncycles = 0
  print()
  print( f'{ncycles}:{test_harness.line_trace()}' )
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print( f'{ncycles}:{test_harness.line_trace()}' )

  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()


#-------------------------------------------------------------------------
# test_mem_controller
#-------------------------------------------------------------------------

def test_mem_controller( cmdline_opts ):
  data_nbits                 = 32
  predicate_nbits            = 1
  DataType                   = mk_data( data_nbits, predicate_nbits )
  data_mem_size_global       = 64
  data_mem_size_per_bank     = 16
  num_banks                  = 2
  num_registers_per_reg_bank = 16
  num_cgra_columns           = 1
  num_cgra_rows              = 1
  num_tiles                  = 4
  rd_tiles                   = 4
  wr_tiles                   = 4
  ctrl_mem_size              = 6
  num_tile_inports           = 4
  num_tile_outports          = 4
  num_fu_inports             = 4
  num_fu_outports            = 2

  DataAddrType = mk_bits( clog2( data_mem_size_global ) )
  CtrlAddrType = mk_bits( clog2( ctrl_mem_size ) )

  CtrlType = mk_ctrl(
    num_fu_inports,
    num_fu_outports,
    num_tile_inports,
    num_tile_outports,
    num_registers_per_reg_bank,
  )
  CgraPayloadType = mk_cgra_payload(
    DataType, DataAddrType, CtrlType, CtrlAddrType
  )
  InterCgraPktType = mk_inter_cgra_pkt(
    num_cgra_columns, num_cgra_rows, num_tiles, rd_tiles, CgraPayloadType
  )

  # Input write requests.
  write_addr = [
    [ DataAddrType(2),  DataAddrType(31), DataAddrType(45) ],
    [ DataAddrType(40), DataAddrType(31)                   ],
    [ DataAddrType(2),  DataAddrType(3)                    ],
    [ DataAddrType(2)                                      ],
  ]
  write_data = [
    [ DataType( 0x00a8, 1 ), DataType( 0x00d7, 1 ), DataType( 0xd545, 1 ) ],
    [ DataType( 0xd040, 1 ), DataType( 0x0d70, 1 )                        ],
    [ DataType( 0x0a80, 1 ), DataType( 0x00a9, 1 )                        ],
    [ DataType( 0xa800, 1 )                                               ],
  ]
  # Input read requests.
  read_addr = [
    [
      DataAddrType(42), DataAddrType(2), DataAddrType(31),
      DataAddrType(3),  DataAddrType(3),
    ],
    [
      DataAddrType(30), DataAddrType(17), DataAddrType(31),
      DataAddrType(2),
    ],
    [],
    [
      DataAddrType(2),  DataAddrType(2),  DataAddrType(2),
      DataAddrType(25),
    ],
  ]
  # Expected response.
  read_data = [
    [
      DataType( 0xbbbb, 1 ), DataType( 0x00a8, 1 ),
      DataType( 0x00d7, 1 ), DataType( 0x0000, 0 ),
      DataType( 0x00a9, 1 ),
    ],
    [
      DataType( 0x0000, 0 ), DataType( 0x0000, 0 ),
      DataType( 0x0d70, 1 ), DataType( 0xa800, 1 ),
    ],
    [],
    [
      DataType( 0x0000, 0 ), DataType( 0x0a80, 1 ),
      DataType( 0xa800, 1 ), DataType( 0x0000, 0 ),
    ],
  ]

  # Expected remote load request.
  send_to_noc_load_request_pkt = [
    InterCgraPktType(
      0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
      CgraPayloadType( CMD_LOAD_REQUEST, data_addr = 42 ),
    ),
  ]

  # Remote load response injected from NoC.
  noc_recv_load = [
    InterCgraPktType(
      0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
      CgraPayloadType( CMD_LOAD_RESPONSE, DataType( 0xbbbb, 1 ) ),
    ),
  ]

  # Expected remote store requests (opaque[7] = 1 requests CMD_STORE_ACK, #382).
  send_to_noc_store_pkt = [
    InterCgraPktType(
      0, 0, 0, 0, 0, 0, 0, 0, 1, 1 << STORE_ACK_OPAQUE_BIT, 0,
      CgraPayloadType( CMD_STORE_REQUEST, DataType( 0xd040, 1 ), 40 ),
    ),
    InterCgraPktType(
      0, 0, 0, 0, 0, 0, 0, 0, 0, 1 << STORE_ACK_OPAQUE_BIT, 0,
      CgraPayloadType( CMD_STORE_REQUEST, DataType( 0xd545, 1 ), 45 ),
    ),
  ]

  th = TestHarness(
    InterCgraPktType,
    data_mem_size_global,
    data_mem_size_per_bank,
    num_banks,
    rd_tiles,
    wr_tiles,
    num_cgra_rows,
    num_cgra_columns,
    num_tiles,
    read_addr,
    read_data,
    write_addr,
    write_data,
    noc_recv_load,
    send_to_noc_load_request_pkt,
    send_to_noc_store_pkt,
  )

  th.elaborate()
  th.mem_controller.set_metadata(
    VerilogTranslationPass.explicit_module_name,
    'DataMemControllerRTL_translation',
  )
  th = config_model_with_cmdline_opts(
    th, cmdline_opts, duts = ['mem_controller']
  )

  run_sim( th )


#-------------------------------------------------------------------------
# test_mem_controller_noc_roundtrip
#-------------------------------------------------------------------------

@pytest.mark.parametrize( 'is_combinational', [ True, False ] )
def test_mem_controller_noc_roundtrip( cmdline_opts, is_combinational ):
  DataType               = mk_data( 32, 1 )
  data_mem_size_global   = 64
  data_mem_size_per_bank = 16
  num_banks              = 2
  num_cgra_columns       = 2
  num_cgra_rows          = 2
  num_tiles              = 4
  rd_tiles               = 2
  wr_tiles               = 2
  ctrl_mem_size          = 6

  DataAddrType = mk_bits( clog2( data_mem_size_global ) )
  CtrlAddrType = mk_bits( clog2( ctrl_mem_size ) )
  CtrlType     = mk_ctrl( 4, 2, 4, 4, 16 )
  CgraPayloadType = mk_cgra_payload(
    DataType, DataAddrType, CtrlType, CtrlAddrType
  )
  InterCgraPktType = mk_inter_cgra_pkt(
    num_cgra_columns, num_cgra_rows, num_tiles, rd_tiles, CgraPayloadType
  )

  # CGRA 1 at (1, 0) owns global addresses [16..47]; remote CGRA 2 is
  # at (0, 1).
  idTo2d_map = { 0: [0, 0], 1: [1, 0], 2: [0, 1] }

  # Tile 0 writes local addr 20 (bank 0, offset 4); NoC writes local
  # addr 35 (bank 1, offset 3).
  write_addr = [ [ DataAddrType(20) ], [] ]
  write_data = [ [ DataType( 0x1234, 1 ) ], [] ]

  noc_store_req = [
    InterCgraPktType(
      2, 1, 0, 1, 1, 0, 3, 0, 0, 0, 0,
      CgraPayloadType( CMD_STORE_REQUEST, DataType( 0x5678, 1 ), 35 ),
    ),
  ]

  # Issue a remote NoC load from CGRA 2 tile 3 (remote_src_port=1) to
  # addr 20, and a local tile 1 load from addr 35 after the NoC store.
  noc_load_req = [
    InterCgraPktType(
      2, 1, 0, 1, 1, 0, 3, 0, 1, 0, 0,
      CgraPayloadType( CMD_LOAD_REQUEST, data_addr = 20 ),
    ),
    InterCgraPktType(
      2, 1, 0, 1, 1, 0, 3, 0, 1, 0, 0,
      CgraPayloadType( CMD_LOAD_REQUEST, data_addr = 20 ),
    ),
  ]

  # First load on cycle 0 sees initial 0 (same cycle as tile 0 write);
  # second load sees 0x1234.
  noc_load_resp_out = [
    InterCgraPktType(
      1, 2, 1, 0, 0, 1, 0, 3, 1, 0, 0,
      CgraPayloadType( CMD_LOAD_RESPONSE, DataType( 0x0, 0 ), 20 ),
    ),
    InterCgraPktType(
      1, 2, 1, 0, 0, 1, 0, 3, 1, 0, 0,
      CgraPayloadType( CMD_LOAD_RESPONSE, DataType( 0x1234, 1 ), 20 ),
    ),
  ]

  # Tile 1 reads addr 35 twice (cycle 0 sees 0, cycle 1 sees NoC-stored
  # 0x5678) plus out-of-range addr 5 (below address_lower=16 -> NoC).
  read_addr = [
    [ DataAddrType(5) ],
    [ DataAddrType(35), DataAddrType(35) ],
  ]
  read_data = [
    [ DataType( 0x9abc, 1 ) ],
    [ DataType( 0x0, 0 ), DataType( 0x5678, 1 ) ],
  ]

  send_to_noc_load_request_pkt = [
    InterCgraPktType(
      1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
      CgraPayloadType( CMD_LOAD_REQUEST, data_addr = 5 ),
    ),
  ]
  noc_recv_load = [
    InterCgraPktType(
      0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
      CgraPayloadType( CMD_LOAD_RESPONSE, DataType( 0x9abc, 1 ), 5 ),
    ),
  ]

  th = TestHarness(
    InterCgraPktType,
    data_mem_size_global,
    data_mem_size_per_bank,
    num_banks,
    rd_tiles,
    wr_tiles,
    num_cgra_rows,
    num_cgra_columns,
    num_tiles,
    read_addr,
    read_data,
    write_addr,
    write_data,
    noc_recv_load,
    send_to_noc_load_request_pkt,
    [],
    noc_load_req                = noc_load_req,
    noc_store_req               = noc_store_req,
    noc_load_resp_out           = noc_load_resp_out,
    mem_access_is_combinational = is_combinational,
    idTo2d_map                  = idTo2d_map,
    cgra_id                     = 1,
    address_lower               = 16,
    address_upper               = 47,
  )

  th.elaborate()
  th = config_model_with_cmdline_opts(
    th, cmdline_opts, duts = ['mem_controller']
  )
  run_sim( th )

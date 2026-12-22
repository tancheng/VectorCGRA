"""
==========================================================================
DataMemControllerRTL_dma_test.py
==========================================================================
DMA SPM port tests for DataMemControllerRTL.

Author : Cheng Tan, Yanghui Ou
  Date : Dec 7, 2026; Dec 17, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..DataMemControllerRTL import DataMemControllerRTL
from ....lib.messages import *
from ....lib.opt_type import *


#-------------------------------------------------------------------------
# Helper functions
#-------------------------------------------------------------------------

def make_types( data_mem_size_global, ctrl_mem_size, num_tiles, num_rd_tiles,
                data_nbits = 32 ):
  DataType        = mk_data( data_nbits, 1 )
  DataAddrType    = mk_bits( clog2( data_mem_size_global ) )
  CtrlAddrType    = mk_bits( clog2( ctrl_mem_size ) )
  CtrlType        = mk_ctrl( 4, 2, 4, 4, 16 )
  CgraPayloadType = mk_cgra_payload(
    DataType, DataAddrType, CtrlType, CtrlAddrType
  )
  NocPktType = mk_inter_cgra_pkt(
    1, 1, num_tiles, num_rd_tiles, CgraPayloadType
  )
  return DataType, DataAddrType, NocPktType


def drive_defaults( dut, DataAddrType, DataType, NocPktType,
                    num_rd_tiles, num_wr_tiles, DmaCmdType = None ):
  for i in range( num_rd_tiles ):
    dut.recv_raddr[i].val @= 0
    dut.recv_raddr[i].msg @= DataAddrType(0)
    dut.send_rdata[i].rdy @= 1

  for i in range( num_wr_tiles ):
    dut.recv_waddr[i].val @= 0
    dut.recv_waddr[i].msg @= DataAddrType(0)
    dut.recv_wdata[i].val @= 0
    dut.recv_wdata[i].msg @= DataType()

  dut.recv_from_noc_load_request.val      @= 0
  dut.recv_from_noc_load_request.msg      @= NocPktType()
  dut.recv_from_noc_store_request.val     @= 0
  dut.recv_from_noc_store_request.msg     @= NocPktType()
  dut.recv_from_noc_load_response_pkt.val @= 0
  dut.recv_from_noc_load_response_pkt.msg @= NocPktType()
  dut.send_to_noc_load_request_pkt.rdy    @= 1
  dut.send_to_noc_load_response_pkt.rdy   @= 1
  dut.send_to_noc_store_pkt.rdy           @= 1

  if DmaCmdType is None:
    DmaCmdType = mk_dma_cmd()
  DmaSpmAddrType = DmaCmdType.get_field_type( kAttrSpmAddr )
  dut.recv_from_controller_spm_wr_req.val      @= 0
  dut.recv_from_controller_spm_wr_req.msg.addr @= DmaSpmAddrType(0)
  dut.recv_from_controller_spm_wr_req.msg.data @= 0
  dut.recv_from_controller_spm_wr_req.msg.mask @= 0
  dut.recv_from_controller_spm_rd_req.val      @= 0
  dut.recv_from_controller_spm_rd_req.msg.addr @= DmaSpmAddrType(0)
  dut.send_to_controller_spm_rd_resp.rdy       @= 1

  dut.cgra_id       @= 0
  dut.address_lower @= DataAddrType(0)
  dut.address_upper @= DataAddrType(15)


#-------------------------------------------------------------------------
# test_dma_ports_write_then_read
#-------------------------------------------------------------------------

def test_dma_ports_write_then_read( cmdline_opts ):
  _dma_write_then_read( 32, 0xaaaabbbb, cmdline_opts )


#-------------------------------------------------------------------------
# test_dma_ports_narrow_datapath
#-------------------------------------------------------------------------
# A 16-bit datapath keeps the low 16 bits of a 32-bit DMA word, and a DMA
# read returns them zero-extended. Run with --test-verilog to check that
# the design also translates at this width.

def test_dma_ports_narrow_datapath( cmdline_opts ):
  _dma_write_then_read( 16, 0x0000bbbb, cmdline_opts )


def _dma_write_then_read( data_nbits, expected_rdata, cmdline_opts ):
  data_mem_size_global   = 64
  data_mem_size_per_bank = 16
  num_banks              = 4
  num_rd_tiles           = 2
  num_wr_tiles           = 2
  num_tiles              = 4
  ctrl_mem_size          = 16

  DataType, DataAddrType, NocPktType = make_types(
    data_mem_size_global, ctrl_mem_size, num_tiles, num_rd_tiles, data_nbits
  )

  dut = DataMemControllerRTL(
    NocPktType,
    data_mem_size_global,
    data_mem_size_per_bank,
    num_banks,
    num_rd_tiles,
    num_wr_tiles,
    1,
    1,
    num_tiles,
    True,
    {0: [0, 0]},
    has_dma_ports = True,
  )
  dut.elaborate()
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()
  drive_defaults(
    dut, DataAddrType, DataType, NocPktType, num_rd_tiles, num_wr_tiles
  )

  DmaSpmAddrType = mk_dma_cmd().get_field_type( kAttrSpmAddr )
  dut.recv_from_controller_spm_wr_req.val      @= 1
  dut.recv_from_controller_spm_wr_req.msg.addr @= DmaSpmAddrType(3)
  dut.recv_from_controller_spm_wr_req.msg.data @= 0xaaaabbbb
  dut.recv_from_controller_spm_wr_req.msg.mask @= 0xf
  dut.sim_eval_combinational()
  assert dut.recv_from_controller_spm_wr_req.rdy
  dut.sim_tick()
  dut.recv_from_controller_spm_wr_req.val @= 0

  dut.recv_from_controller_spm_rd_req.val      @= 1
  dut.recv_from_controller_spm_rd_req.msg.addr @= DmaSpmAddrType(3)

  seen_response = False
  for _ in range(10):
    dut.sim_eval_combinational()
    if (
      dut.recv_from_controller_spm_rd_req.val
      & dut.recv_from_controller_spm_rd_req.rdy
    ):
      dut.recv_from_controller_spm_rd_req.val @= 0
    if dut.send_to_controller_spm_rd_resp.val:
      assert int( dut.send_to_controller_spm_rd_resp.msg.data ) == expected_rdata
      seen_response = True
      break
    dut.sim_tick()

  assert seen_response


#-------------------------------------------------------------------------
# test_dma_ports_narrow_spm_addr
#-------------------------------------------------------------------------

def test_dma_ports_narrow_spm_addr( cmdline_opts ):
  # 64-word global memory (6-bit addr) with 4-bit DMA SPM address.
  data_mem_size_global   = 64
  data_mem_size_per_bank = 16
  num_banks              = 4
  num_rd_tiles           = 2
  num_wr_tiles           = 2
  num_tiles              = 4
  ctrl_mem_size          = 16
  DmaCmdType             = mk_dma_cmd( spm_addr_nbits = 4 )
  DmaSpmAddrType         = DmaCmdType.get_field_type( kAttrSpmAddr )

  DataType, DataAddrType, NocPktType = make_types(
    data_mem_size_global, ctrl_mem_size, num_tiles, num_rd_tiles
  )

  dut = DataMemControllerRTL(
    NocPktType,
    data_mem_size_global,
    data_mem_size_per_bank,
    num_banks,
    num_rd_tiles,
    num_wr_tiles,
    1,
    1,
    num_tiles,
    True,
    {0: [0, 0]},
    has_dma_ports = True,
    DmaCmdType    = DmaCmdType,
  )
  dut.elaborate()
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()
  drive_defaults(
    dut, DataAddrType, DataType, NocPktType,
    num_rd_tiles, num_wr_tiles, DmaCmdType = DmaCmdType,
  )

  dut.recv_from_controller_spm_wr_req.val      @= 1
  dut.recv_from_controller_spm_wr_req.msg.addr @= DmaSpmAddrType(5)
  dut.recv_from_controller_spm_wr_req.msg.data @= 0x12345678
  dut.recv_from_controller_spm_wr_req.msg.mask @= 0xf
  dut.sim_eval_combinational()
  assert dut.recv_from_controller_spm_wr_req.rdy
  dut.sim_tick()
  dut.recv_from_controller_spm_wr_req.val @= 0

  dut.recv_from_controller_spm_rd_req.val      @= 1
  dut.recv_from_controller_spm_rd_req.msg.addr @= DmaSpmAddrType(5)

  seen_response = False
  for _ in range(10):
    dut.sim_eval_combinational()
    if (
      dut.recv_from_controller_spm_rd_req.val
      & dut.recv_from_controller_spm_rd_req.rdy
    ):
      dut.recv_from_controller_spm_rd_req.val @= 0
    if dut.send_to_controller_spm_rd_resp.val:
      assert int( dut.send_to_controller_spm_rd_resp.msg.data ) == 0x12345678
      seen_response = True
      break
    dut.sim_tick()

  assert seen_response

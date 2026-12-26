"""
==========================================================================
MemUnitRTL_test.py
==========================================================================
Test cases for functional unit.

Author : Cheng Tan
  Date : November 27, 2019
"""

import pytest

from pymtl3 import *
from pymtl3.stdlib.test_utils import run_sim as run_test_sim

from ..MemUnitRTL import MemUnitRTL
from ....lib.messages import *
from ....lib.opt_type import *
from ....lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ....lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ....mem.data.DataMemCL import DataMemCL
from ....mem.data.DataMemRTL import DataMemRTL

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------
# TODO: connect recv_const

class TestHarness(Component):

  def construct(s, FunctionUnit, DataUnit, IntraCgraPktType, DataType,
                ConfigType, num_inports, num_outports, data_mem_size,
                src0_msgs, src1_msgs, src_const_msgs, ctrl_msgs,
                sink_msgs, sink_initial_delay = 0,
                sink_interval_delay = 0):

    s.src_in0 = TestSrcRTL(DataType, src0_msgs)
    s.src_in1 = TestSrcRTL(DataType, src1_msgs)
    s.src_const = TestSrcRTL(DataType, src_const_msgs)
    s.src_opt = TestSrcRTL(ConfigType, ctrl_msgs)
    s.sink_out = TestSinkRTL(DataType, sink_msgs,
                             initial_delay = sink_initial_delay,
                             interval_delay = sink_interval_delay)

    s.dut = FunctionUnit(IntraCgraPktType, num_inports, num_outports)
    s.data_mem = DataUnit(DataType, data_mem_size)

    connect(s.dut.to_mem_raddr,   s.data_mem.recv_raddr[0])
    connect(s.dut.from_mem_rdata, s.data_mem.send_rdata[0])
    connect(s.dut.to_mem_waddr,   s.data_mem.recv_waddr[0])
    connect(s.dut.to_mem_wdata,   s.data_mem.recv_wdata[0])

    connect(s.src_in0.send, s.dut.recv_in[0])
    connect(s.src_in1.send, s.dut.recv_in[1])
    connect(s.src_const.send, s.dut.recv_const)
    connect(s.src_opt.send, s.dut.recv_opt)
    connect(s.dut.send_out[0], s.sink_out.recv)

  def done(s):
    return s.src_in0.done() and s.src_in1.done() and \
           s.src_opt.done() and s.sink_out.done()

  def line_trace(s):
    return s.data_mem.line_trace() + ' || ' + s.dut.line_trace()

def run_sim(test_harness, max_cycles = 20):
  test_harness.elaborate()
  test_harness.apply(DefaultPassGroup())
  test_harness.sim_reset()

  # Run simulation
  ncycles = 0
  print()
  print("{}:{}".format( ncycles, test_harness.line_trace()))
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print("{}:{}".format( ncycles, test_harness.line_trace()))

  # Check timeout
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

def test_Mem():
  FU = MemUnitRTL
  DataUnit = DataMemRTL
  DataType = mk_data(16, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 1
  ConfigType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2( num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]
  src_in0 =   [DataType(1, 1), DataType(3, 1), DataType(3, 1), DataType(3, 1)] # addr
  src_in1 =   [                DataType(9, 1)                                ] # data
  src_const = [DataType(0, 1)]
  sink_out =  [DataType(0, 0), DataType(9, 1), DataType(9, 1)]
  src_opt =   [ConfigType(OPT_LD,  pickRegister),
               ConfigType(OPT_STR, pickRegister),
               ConfigType(OPT_LD,  pickRegister),
               ConfigType(OPT_LD,  pickRegister)]
  th = TestHarness(FU, DataUnit, IntraCgraPktType, DataType, ConfigType,
                   num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, src_const, src_opt,
                   sink_out)
  run_sim(th)

@pytest.mark.parametrize('addr_pred, data_pred', [(0, 1), (1, 0)])
def test_store_predicate(cmdline_opts, addr_pred, data_pred):
  DataType = mk_data(16, 1)
  num_inports = 2
  num_outports = 1
  ConfigType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  DataAddrType = mk_bits(clog2(data_mem_size))
  CtrlAddrType = mk_bits(3)
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]

  # A predicated-off store must drain its operands without changing memory.
  src_in0 = [DataType(0, 1), DataType(0, addr_pred), DataType(0, 1)]
  src_in1 = [DataType(40, 1), DataType(99, data_pred)]
  src_opt = [ConfigType(OPT_STR, pickRegister),
             ConfigType(OPT_STR, pickRegister),
             ConfigType(OPT_LD, pickRegister)]
  th = TestHarness(MemUnitRTL, DataMemRTL, IntraCgraPktType, DataType,
                   ConfigType, num_inports, num_outports, data_mem_size,
                   src_in0, src_in1, [], src_opt, [DataType(40, 1)])
  run_test_sim(th, cmdline_opts, duts = ['dut'])

def test_PseudoMem():
  FU = MemUnitRTL
  DataUnit = DataMemCL
  DataType = mk_data(16, 1)
  PredicateType = mk_predicate(1, 1)
  num_inports = 2
  num_outports = 1
  ConfigType = mk_ctrl(num_inports, num_outports)
  data_mem_size = 8
  ctrl_mem_size = 8
  DataAddrType  = mk_bits(clog2(data_mem_size))
  CtrlAddrType  = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, ConfigType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType)
  FuInType = mk_bits(clog2(num_inports + 1))
  pickRegister = [FuInType(x + 1) for x in range(num_inports)]
  src_in0 =   [DataType(1, 1), DataType(0, 1),                 DataType(0, 1)                ]
  src_in1 =   [                DataType(9, 1)                                                ]
  src_const = [                                DataType(0, 1),                 DataType(1, 1)]
  sink_out =  [DataType(0, 0),                 DataType(9, 1), DataType(9, 1), DataType(0, 0)]
  src_opt =   [ConfigType(OPT_LD,       pickRegister),
               ConfigType(OPT_STR,      pickRegister),
               ConfigType(OPT_LD_CONST, pickRegister),
               ConfigType(OPT_LD,       pickRegister),
               ConfigType(OPT_LD_CONST, pickRegister)]
  th = TestHarness(FU, DataUnit, IntraCgraPktType, DataType, ConfigType,
                   num_inports, num_outports, data_mem_size, src_in0,
                   src_in1, src_const, src_opt, sink_out)
  run_sim(th)


def test_mem_all_ops_and_pred_zero_ld( cmdline_opts ):
  DataType        = mk_data( 16, 1 )
  num_inports     = 2
  num_outports    = 1
  ConfigType      = mk_ctrl( num_inports, num_outports )
  data_mem_size   = 8
  DataAddrType    = mk_bits( clog2( data_mem_size ) )
  CtrlAddrType    = mk_bits( 3 )
  CgraPayloadType = mk_cgra_payload(
    DataType, DataAddrType, ConfigType, CtrlAddrType,
  )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pick             = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  # Exercises OPT_STR_CONST, OPT_LD_CONST, OPT_ADD_CONST_LD, and
  # predicate-0 OPT_LD / OPT_ADD_CONST_LD (must bypass SRAM cleanly).
  src_in0 = [
    DataType( 42, 1 ),  # STR_CONST data -> addr 5
    DataType( 2,  1 ),  # ADD_CONST_LD base=2 + const=3 -> addr 5
    DataType( 5,  0 ),  # LD with pred=0 -> fake DataType(0, 0)
    DataType( 2,  0 ),  # ADD_CONST_LD with pred=0 -> fake DataType(0, 0)
  ]
  src_const = [
    DataType( 5, 1 ),  # STR_CONST addr
    DataType( 5, 1 ),  # LD_CONST addr
    DataType( 3, 1 ),  # ADD_CONST_LD offset
    DataType( 3, 1 ),  # ADD_CONST_LD (pred=0) offset
  ]
  src_opt = [
    ConfigType( OPT_STR_CONST,    pick ),
    ConfigType( OPT_LD_CONST,     pick ),
    ConfigType( OPT_ADD_CONST_LD, pick ),
    ConfigType( OPT_LD,           pick ),
    ConfigType( OPT_ADD_CONST_LD, pick ),
  ]
  sink_out = [
    DataType( 42, 1 ),
    DataType( 42, 1 ),
    DataType( 0,  0 ),
    DataType( 0,  0 ),
  ]
  th = TestHarness(
    MemUnitRTL, DataMemRTL, IntraCgraPktType, DataType, ConfigType,
    num_inports, num_outports, data_mem_size,
    src_in0, [], src_const, src_opt, sink_out,
  )
  run_test_sim( th, cmdline_opts, duts = [ 'dut' ] )


def test_mem_vector_factor_stalled_last_ctrl( cmdline_opts ):
  # With vector_factor_power=2 (target=4) and a stalled sink
  # (initial_delay=3), stalled cycles on a last-control OPT_LD must not
  # advance vector_factor_counter: only the 4th completed load gets pred=1.
  DataType        = mk_data( 16, 1 )
  num_inports     = 2
  num_outports    = 1
  ConfigType      = mk_ctrl( num_inports, num_outports )
  data_mem_size   = 8
  DataAddrType    = mk_bits( clog2( data_mem_size ) )
  CtrlAddrType    = mk_bits( 3 )
  CgraPayloadType = mk_cgra_payload(
    DataType, DataAddrType, ConfigType, CtrlAddrType,
  )
  IntraCgraPktType = mk_intra_cgra_pkt( 1, 1, 1, CgraPayloadType )
  FuInType         = mk_bits( clog2( num_inports + 1 ) )
  pick             = [ FuInType( x + 1 ) for x in range( num_inports ) ]

  ld_last = ConfigType(
    OPT_LD, pick, vector_factor_power = b3(2), is_last_ctrl = b1(1),
  )
  src_opt   = [ ConfigType( OPT_STR_CONST, pick ),
                ld_last, ld_last, ld_last, ld_last ]
  src_const = [ DataType( 3, 1 ) ]
  src_in0   = [ DataType( 99, 1 ), DataType( 3, 1 ), DataType( 3, 1 ),
                DataType( 3, 1 ), DataType( 3, 1 ) ]
  sink_out  = [ DataType( 99, 0 ), DataType( 99, 0 ),
                DataType( 99, 0 ), DataType( 99, 1 ) ]

  th = TestHarness(
    MemUnitRTL, DataMemRTL, IntraCgraPktType, DataType, ConfigType,
    num_inports, num_outports, data_mem_size,
    src_in0, [], src_const, src_opt, sink_out,
    sink_initial_delay = 3, sink_interval_delay = 2,
  )
  run_test_sim( th, cmdline_opts, duts = [ 'dut' ] )



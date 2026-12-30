"""
==========================================================================
CgraRTL_conv4x4_test_from_yaml.py
==========================================================================
Test cases for CGRA with crossbar-based data memory and ring-based control
memory of each tile, using conv.yaml compiled kernel (60x70 convolution,
4200 iterations).

Author : Shiran Guo
  Date : Apr 6, 2026
"""

from pathlib import Path

from pymtl3 import DefaultPassGroup
from pymtl3.passes.backends.verilog import VerilogVerilatorImportPass
from pymtl3.passes.sim.PrepareSimPass import b1
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..CgraRTL import CgraRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.CompRTL import CompRTL
from ...fu.single.DivRTL import DivRTL
from ...fu.single.GepRTL import GepRTL
from ...fu.single.GrantRTL import GrantRTL
from ...fu.single.LogicRTL import LogicRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.single.MulRTL import MulRTL
from ...fu.single.PhiRTL import PhiRTL
from ...fu.single.RetRTL import RetRTL
from ...fu.single.SelRTL import SelRTL
from ...fu.single.ShifterRTL import ShifterRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.messages import *
from ...lib.opt_type import *
from ...lib.util.common import *

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, DUT, FunctionUnit, FuList,
                CtrlPktType,
                cgra_id, width, height,
                ctrl_mem_size, data_mem_size_global,
                data_mem_size_per_bank, num_banks_per_cgra,
                num_registers_per_reg_bank,
                src_ctrl_pkt, kCtrlCountPerIter, kTotalCtrlSteps,
                mem_access_is_combinational, controller2addr_map,
                idTo2d_map, complete_signal_sink_out,
                multi_cgra_rows, multi_cgra_columns, src_query_pkt):

    CgraPayloadType = CtrlPktType.get_field_type(kAttrPayload)
    DataType = CgraPayloadType.get_field_type(kAttrData)
    DataAddrType = mk_bits(clog2(data_mem_size_global))
    s.num_tiles = width * height
    s.src_ctrl_pkt = TestSrcRTL(CtrlPktType, src_ctrl_pkt)
    s.src_query_pkt = TestSrcRTL(CtrlPktType, src_query_pkt)

    s.dut = DUT(CgraPayloadType,
                # CGRA terminals on x/y. Assume in total 4, though this
                # test is for single CGRA.
                multi_cgra_rows, multi_cgra_columns,
                width, height, ctrl_mem_size,
                data_mem_size_global, data_mem_size_per_bank,
                num_banks_per_cgra, num_registers_per_reg_bank,
                kCtrlCountPerIter, kTotalCtrlSteps,
                mem_access_is_combinational,
                FunctionUnit, FuList, "Mesh",
                controller2addr_map, idTo2d_map,
                is_multi_cgra = False)

    cmp_fn = lambda a, b : (a.payload.data == b.payload.data and
                            a.payload.cmd == b.payload.cmd)
    s.complete_signal_sink_out = TestSinkRTL(CtrlPktType,
                                             complete_signal_sink_out,
                                             cmp_fn = cmp_fn)

    # Connections
    s.dut.cgra_id //= cgra_id
    s.complete_signal_sink_out.recv //= s.dut.send_to_cpu_pkt

    complete_count_value = \
            sum(1 for pkt in complete_signal_sink_out
                if pkt.payload.cmd == CMD_COMPLETE)

    CompleteCountType = mk_bits(clog2(complete_count_value + 1))
    s.complete_count = Wire(CompleteCountType)

    @update
    def conditional_issue_ctrl_or_query():
      s.dut.recv_from_cpu_pkt.val @= s.src_ctrl_pkt.send.val
      s.dut.recv_from_cpu_pkt.msg @= s.src_ctrl_pkt.send.msg
      s.src_ctrl_pkt.send.rdy @= 0
      s.src_query_pkt.send.rdy @= 0
      if (s.complete_count >= complete_count_value) & \
         ~s.src_ctrl_pkt.send.val:
        s.dut.recv_from_cpu_pkt.val @= s.src_query_pkt.send.val
        s.dut.recv_from_cpu_pkt.msg @= s.src_query_pkt.send.msg
        s.src_query_pkt.send.rdy @= s.dut.recv_from_cpu_pkt.rdy
      else:
        s.src_ctrl_pkt.send.rdy @= s.dut.recv_from_cpu_pkt.rdy

    @update_ff
    def update_complete_count():
      if s.reset:
        s.complete_count <<= 0
      else:
        if s.complete_signal_sink_out.recv.val & \
           s.complete_signal_sink_out.recv.rdy & \
           (s.complete_count < complete_count_value):
          s.complete_count <<= s.complete_count + CompleteCountType(1)

    # Connects memory address upper and lower bound for each CGRA.
    s.dut.address_lower //= DataAddrType(controller2addr_map[cgra_id][0])
    s.dut.address_upper //= DataAddrType(controller2addr_map[cgra_id][1])

    for tile_col in range(width):
      s.dut.send_data_on_boundary_north[tile_col].rdy //= 0
      s.dut.recv_data_on_boundary_north[tile_col].val //= 0
      s.dut.recv_data_on_boundary_north[tile_col].msg //= DataType()

      s.dut.send_data_on_boundary_south[tile_col].rdy //= 0
      s.dut.recv_data_on_boundary_south[tile_col].val //= 0
      s.dut.recv_data_on_boundary_south[tile_col].msg //= DataType()

    for tile_row in range(height):
      s.dut.send_data_on_boundary_west[tile_row].rdy //= 0
      s.dut.recv_data_on_boundary_west[tile_row].val //= 0
      s.dut.recv_data_on_boundary_west[tile_row].msg //= DataType()

      s.dut.send_data_on_boundary_east[tile_row].rdy //= 0
      s.dut.recv_data_on_boundary_east[tile_row].val //= 0
      s.dut.recv_data_on_boundary_east[tile_row].msg //= DataType()

  def done(s):
    return (s.src_ctrl_pkt.done() and s.src_query_pkt.done()
            and s.complete_signal_sink_out.done())

  def line_trace(s):
    return s.dut.line_trace()

# Common configurations/setups.
FuList = [AdderRTL,
          MulRTL,
          LogicRTL,
          ShifterRTL,
          PhiRTL,
          CompRTL,
          GrantRTL,
          MemUnitRTL,
          SelRTL,
          RetRTL,
          DivRTL,
          GepRTL,
          ]
x_tiles = 4
y_tiles = 4
data_bitwidth = 32
tile_ports = 4
num_tile_inports = tile_ports
num_tile_outports = tile_ports
num_fu_inports = 4
num_fu_outports = 2
ctrl_mem_size = 8
data_mem_size_global = 65536
data_mem_size_per_bank = 8192
num_banks_per_cgra = 2
num_cgra_columns = 4
num_cgra_rows = 1
num_cgras = num_cgra_columns * num_cgra_rows
num_registers_per_reg_bank = 8
TileInType = mk_bits(clog2(num_tile_inports + num_fu_inports + 1))
FuInType = mk_bits(clog2(num_fu_inports + 1))
FuOutType = mk_bits(clog2(num_fu_outports + 1))
addr_nbits = clog2(data_mem_size_global)
num_tiles = x_tiles * y_tiles
per_cgra_data_size = int(data_mem_size_global / num_cgras)

DUT = CgraRTL
FunctionUnit = FlexibleFuRTL

DataAddrType = mk_bits(addr_nbits)
RegIdxType = mk_bits(clog2(num_registers_per_reg_bank))
DataType = mk_data(data_bitwidth, 1)
cgra_id = 0
controller2addr_map = {}
for i in range(num_cgras):
  controller2addr_map[i] = [i * per_cgra_data_size,
                            (i + 1) * per_cgra_data_size - 1]
idTo2d_map = {
    0: [0, 0],
    1: [1, 0],
    2: [2, 0],
    3: [3, 0],
}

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

IntraCgraPktType = mk_intra_cgra_pkt(num_cgra_columns,
                                     num_cgra_rows,
                                     num_tiles,
                                     CgraPayloadType)

# 2D Convolution kernel (from compiled conv.yaml, NI=60, NJ=70, total=4200):
#
# Kernel semantics:
#   idx = 0                      (GRANT_ONCE #0)
#   sum = 0                      (GRANT_ONCE #0)
#   while (idx != 4200):         (ICMP_EQ #4200)
#     i = idx / 70               (DIV #70)
#     j = idx % 70               (REM #70)
#     a = A[ptr6 + i * 70 + j]   (GEP_2D stride=70, LOAD)
#     b = B[ptr7 + i * 70 + j]   (GEP_2D stride=70, LOAD)
#     sum += a * b               (MUL, ADD)
#     idx += 1                   (ADD #1)
#   return sum                   (RETURN_VALUE at core 2)
#
# Preload data:
#   Array A (addr 0..4199):    (idx % 7) + 1
#   Array B (addr 4200..8399): ((idx * 3) % 11) + 1

kNI = 60
kNJ = 70
kTotalElements = kNI * kNJ
kBaseA = 0
kBaseB = kTotalElements
kAValues = [(i % 7) + 1 for i in range(kTotalElements)]
kBValues = [((i * 3) % 11) + 1 for i in range(kTotalElements)]
kExpectedOutput = sum(a * b for a, b in zip(kAValues, kBValues))

preload_data = [
    [
        IntraCgraPktType(0, 0, payload = CgraPayloadType(
            CMD_STORE_REQUEST,
            data = DataType(kAValues[i], 1),
            data_addr = kBaseA + i))
        for i in range(kTotalElements)
    ] + [
        IntraCgraPktType(0, 0, payload = CgraPayloadType(
            CMD_STORE_REQUEST,
            data = DataType(kBValues[i], 1),
            data_addr = kBaseB + i))
        for i in range(kTotalElements)
    ]
]


def sim_conv(cmdline_opts, mem_access_is_combinational):
  src_ctrl_pkt = []
  complete_signal_sink_out = []
  src_query_pkt = []

  kCtrlCountPerIter = 5  # compiled_ii: 5
  # 4200 iterations exceed MAX_CTRL_COUNT (1024), so set total steps to 0
  # (unlimited) and let RETURN_VALUE at core 2 terminate the kernel.
  kTotalCtrlSteps = 0

  from ...validation.script_generator import ScriptFactory
  yaml_path = Path(__file__).resolve().parents[2] / "validation" / "test" / "conv.yaml"
  script_factory = ScriptFactory(
      path = yaml_path,
      CtrlType = CtrlType,
      IntraCgraPktType = IntraCgraPktType,
      CgraPayloadType = CgraPayloadType,
      TileInType = TileInType,
      FuOutType = FuOutType,
      CMD_CONFIG_input = CMD_CONFIG,
      FuInType = FuInType,
      ii = kCtrlCountPerIter,
      loop_times = kTotalCtrlSteps,
      CMD_CONST_input = CMD_CONST,
      CMD_CONFIG_COUNT_PER_ITER_input = CMD_CONFIG_COUNT_PER_ITER,
      CMD_CONFIG_TOTAL_CTRL_COUNT_input = CMD_CONFIG_TOTAL_CTRL_COUNT,
      CMD_CONFIG_PROLOGUE_FU_input = CMD_CONFIG_PROLOGUE_FU,
      CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR_input = CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR,
      CMD_CONFIG_PROLOGUE_FU_CROSSBAR_input = CMD_CONFIG_PROLOGUE_FU_CROSSBAR,
      CMD_LAUNCH_input = CMD_LAUNCH,
      DataType = DataType,
      B1Type = b1,
      B2Type = b2,
      RegIdxType = RegIdxType,
      CtrlAddrType = CtrlAddrType,
      DataAddrType = DataAddrType,
      num_registers_per_reg_bank = num_registers_per_reg_bank)

  src_opt_pkt0_ = script_factory.makeVectorCGRAPkts(
      arg_values = {"ptr6": kBaseA, "ptr7": kBaseB})

  # Order the packets according to the x (first) and y (second) coordinates.
  src_opt_pkt0 = []
  for x, y in src_opt_pkt0_:
    src_opt_pkt0.append(src_opt_pkt0_[(x, y)])

  # RETURN_VALUE is at core 2 (col 2, row 0), so src = 2.
  expected_complete_sink_out_pkg = [
      IntraCgraPktType(
          src = 2, dst = 16,
          payload = CgraPayloadType(
              CMD_COMPLETE, DataType(kExpectedOutput, 1, 0, 0)))
  ]

  for activation in preload_data:
    src_ctrl_pkt.extend(activation)

  for tile_pkts in src_opt_pkt0:
    src_ctrl_pkt.extend(tile_pkts)

  complete_signal_sink_out.extend(expected_complete_sink_out_pkg)

  th = TestHarness(DUT, FunctionUnit, FuList,
                   IntraCgraPktType,
                   cgra_id, x_tiles, y_tiles,
                   ctrl_mem_size, data_mem_size_global,
                   data_mem_size_per_bank, num_banks_per_cgra,
                   num_registers_per_reg_bank,
                   src_ctrl_pkt, kCtrlCountPerIter, kTotalCtrlSteps,
                   mem_access_is_combinational,
                   controller2addr_map, idTo2d_map, complete_signal_sink_out,
                   num_cgra_rows, num_cgra_columns,
                   src_query_pkt)

  th.elaborate()
  th.dut.set_metadata(VerilogVerilatorImportPass.vl_Wno_list,
                      ['UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT',
                       'ALWCOMBORDER'])
  verilator_opts = dict(cmdline_opts)
  if not verilator_opts.get("test_verilog"):
    verilator_opts["test_verilog"] = "zeros"
  th = config_model_with_cmdline_opts(th, verilator_opts, duts = ['dut'])

  th.apply(DefaultPassGroup(linetrace = False))
  th.sim_reset()

  max_cycles = 100000
  while not th.done() and th.sim_cycle_count() < max_cycles:
    th.sim_tick()

  cycles = th.sim_cycle_count()
  print("\n\n\ncycles: ", cycles)
  assert th.done(), f"conv4x4 did not complete within {max_cycles} cycles"


def test_homogeneous_4x4_conv_combinational_mem_access(cmdline_opts):
  sim_conv(cmdline_opts, mem_access_is_combinational = True)

"""
==========================================================================
MeshMultiCgraRTL_allreduce_vf8_test.py
==========================================================================
Test case for a kernel vectorized wider than a function unit, using the
allreduce_vf8.yaml kernel: the dot product is vectorized by 8 and a function
unit has 4 lanes, so two CGRAs run the same kernel, each on 4 of the 8
elements of every iteration, and a global reduce sums the partials. The
arrays stay in the global address space and are not divided between the
CGRAs.

  Date : Dec 20, 2026
"""

from pathlib import Path

import yaml

from pymtl3.passes.backends.verilog import VerilogVerilatorImportPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..MeshMultiCgraRTL import MeshMultiCgraRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.CompRTL import CompRTL
from ...fu.single.GrantRTL import GrantRTL
from ...fu.single.LogicRTL import LogicRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.single.PhiRTL import PhiRTL
from ...fu.single.RetRTL import RetRTL
from ...fu.vector.VectorAdderComboRTL import VectorAdderComboRTL
from ...fu.vector.VectorAllReduceRTL import VectorAllReduceRTL
from ...fu.vector.VectorMulComboRTL import VectorMulComboRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.messages import *
from ...validation.script_generator import ScriptFactory

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s, DUT, FunctionUnit, FuList,
                IntraCgraPktType,
                cgra_rows, cgra_columns, width, height, ctrl_mem_size,
                data_mem_size_global, data_mem_size_per_bank,
                num_banks_per_cgra, num_registers_per_reg_bank,
                src_ctrl_pkt, ctrl_steps_per_iter, ctrl_steps_total,
                mem_access_is_combinational,
                controller2addr_map, expected_sink_out_pkt,
                cmp_func):

    CgraPayloadType = IntraCgraPktType.get_field_type(kAttrPayload)

    s.src_ctrl_pkt = TestSrcRTL(IntraCgraPktType, src_ctrl_pkt)
    s.expected_sink_out = TestSinkRTL(IntraCgraPktType, expected_sink_out_pkt,
                                      cmp_fn = cmp_func)

    s.dut = DUT(CgraPayloadType, cgra_rows, cgra_columns,
                height, width, ctrl_mem_size, data_mem_size_global,
                data_mem_size_per_bank, num_banks_per_cgra,
                num_registers_per_reg_bank,
                ctrl_steps_per_iter, ctrl_steps_total,
                mem_access_is_combinational,
                FunctionUnit, FuList, "Mesh", controller2addr_map)

    # Connections
    s.src_ctrl_pkt.send //= s.dut.recv_from_cpu_pkt
    s.expected_sink_out.recv //= s.dut.send_to_cpu_pkt

  def done(s):
    return s.src_ctrl_pkt.done() and s.expected_sink_out.done()

  def line_trace(s):
    return s.dut.line_trace()

def run_sim(test_harness, max_cycles):
  test_harness.apply(DefaultPassGroup())
  test_harness.sim_reset()

  ncycles = 0
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
  print("cycles: ", ncycles)

  # Checks timeout.
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()

#-------------------------------------------------------------------------
# Common configurations/setups.
#-------------------------------------------------------------------------

FuList = [AdderRTL,
          LogicRTL,
          PhiRTL,
          CompRTL,
          GrantRTL,
          MemUnitRTL,
          RetRTL,
          VectorMulComboRTL,
          VectorAdderComboRTL,
          VectorAllReduceRTL]
num_cgra_rows = 2
num_cgra_columns = 2
x_tiles = 4
y_tiles = 4
num_tile_inports = 4
num_tile_outports = 4
num_fu_inports = 4
num_fu_outports = 2
ctrl_mem_size = 16
data_mem_size_per_bank = 16
num_banks_per_cgra = 2
# allreduce.yaml numbers registers as $(bank * 8 + index).
num_registers_per_reg_bank = 8
num_cgras = num_cgra_rows * num_cgra_columns
num_tiles = x_tiles * y_tiles
per_cgra_data_size = data_mem_size_per_bank * num_banks_per_cgra
data_mem_size_global = per_cgra_data_size * num_cgras

# One data word holds one vector: 4 lanes of 16 bits.
data_nbits = 64

TileInType = mk_bits(clog2(num_tile_inports + num_fu_inports + 1))
FuInType = mk_bits(clog2(num_fu_inports + 1))
FuOutType = mk_bits(clog2(num_fu_outports + 1))
DataType = mk_data(data_nbits, 1)
DataAddrType = mk_bits(clog2(data_mem_size_global))
RegIdxType = mk_bits(clog2(num_registers_per_reg_bank))
CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

controller2addr_map = {}
for i in range(num_cgras):
  controller2addr_map[i] = [i * per_cgra_data_size,
                            (i + 1) * per_cgra_data_size - 1]

CtrlType = mk_ctrl(num_fu_inports,
                   num_fu_outports,
                   num_tile_inports,
                   num_tile_outports,
                   num_registers_per_reg_bank)

CgraPayloadType = mk_cgra_payload(DataType,
                                  DataAddrType,
                                  CtrlType,
                                  CtrlAddrType)

IntraCgraPktType = mk_intra_cgra_pkt(num_cgra_columns,
                                     num_cgra_rows,
                                     num_tiles,
                                     CgraPayloadType)

#-------------------------------------------------------------------------
# Kernel (compiled into allreduce_vf8.yaml)
#-------------------------------------------------------------------------
#
#   int kernel(int input[], int coefficient[]) {     // arg0, arg1
#     int partial = 0;
#     for (int i = 0; i < 64; ++i)
#       partial += input[i] * coefficient[i];
#     return partial;
#   }
#
# clang vectorizes the loop by 8 (sw_vectorization_factor in the YAML) and a
# function unit has 4 lanes, so the kernel runs on 8 / 4 = 2 CGRAs. Both get
# the same config; CGRA k gets array addresses k * 4 elements further on, so
# in every iteration it handles elements k * 4 to k * 4 + 3 of the 8. The
# arrays stay where they are in the global address space, so a CGRA loads
# from another CGRA's data memory when the address is there.

kYamlPath = Path(__file__).resolve().parents[2] / "validation" / "test" / "allreduce_vf8.yaml"
with open(kYamlPath) as yaml_file:
  kYaml = yaml.safe_load(yaml_file)

kVectorizationFactor = kYaml['array_config']['sw_vectorization_factor']
kVectorLanes = 4
kNumElements = 64
kCtrlCountPerIter = kYaml['array_config']['compiled_ii']
kIterations = kNumElements // kVectorizationFactor
kTotalCtrlSteps = kCtrlCountPerIter * kIterations + 40
kReturnTile = 9            # RETURN_VALUE is at core 9 (col 1, row 2).

kInput = [i + 1 for i in range(kNumElements)]
kCoefficient = [i % 5 + 1 for i in range(kNumElements)]

#              CGRA id, x, y
kCgras = [(0,       0, 0),
          (1,       1, 0)]
assert len(kCgras) == kVectorizationFactor // kVectorLanes

def cgra_of(addr):
  cgra_id = addr // per_cgra_data_size
  return cgra_id, cgra_id % num_cgra_columns, cgra_id // num_cgra_columns

def test_multi_CGRA_allreduce_vf8(cmdline_opts):
  script_factory = ScriptFactory(path = kYamlPath,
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

  src_ctrl_pkt = []
  lane_nbits = data_nbits // kVectorLanes
  lane_mask = (1 << lane_nbits) - 1
  # One data word holds one vector while the kernel indexes by element, so
  # vector k of an array is at its base + 4 * k. arg1 starts one address after
  # arg0, which interleaves the two arrays.
  arrays = {"arg0": (0, kInput), "arg1": (1, kCoefficient)}
  for base, values in arrays.values():
    for k in range(0, kNumElements, kVectorLanes):
      word = sum((value & lane_mask) << (lane * lane_nbits)
                 for lane, value in enumerate(values[k : k + kVectorLanes]))
      owner, owner_x, owner_y = cgra_of(base + k)
      src_ctrl_pkt.append(
          #                src, dst, src_cgra, dst_cgra, src_x, src_y, dst_x,   dst_y
          IntraCgraPktType(0,   0,   0,        owner,    0,     0,     owner_x, owner_y,
                           payload = CgraPayloadType(CMD_STORE_REQUEST,
                                                     data = DataType(word, 1),
                                                     data_addr = base + k)))

  src_ctrl_pkt.extend(script_factory.makeGlobalReduceCountPkts(len(kCgras)))

  for k, (cgra_id, cgra_x, cgra_y) in enumerate(kCgras):
    arg_values = {name: base + k * kVectorLanes for name, (base, _) in arrays.items()}
    tile_pkts = script_factory.makeVectorCGRAPkts(arg_values, cgra_id, cgra_x, cgra_y)
    for pkts in tile_pkts.values():
      src_ctrl_pkt.extend(pkts)

  expected_total = sum(a * b for a, b in zip(kInput, kCoefficient))

  # Every CGRA that runs the kernel returns the same total.
  expected_sink_out_pkt = [
      #                src,         dst,       src_cgra, dst_cgra, src_x,  src_y,  dst_x, dst_y
      IntraCgraPktType(kReturnTile, num_tiles, cgra_id,  0,        cgra_x, cgra_y, 0,     0,
                       payload = CgraPayloadType(CMD_COMPLETE, DataType(expected_total, 1, 0, 0)))
      for cgra_id, cgra_x, cgra_y in kCgras]

  cmp_func = lambda a, b : a.payload.cmd == b.payload.cmd and \
                           a.payload.data == b.payload.data and \
                           a.src == b.src and \
                           a.src_cgra_id == b.src_cgra_id

  th = TestHarness(MeshMultiCgraRTL, FlexibleFuRTL, FuList,
                   IntraCgraPktType,
                   num_cgra_rows, num_cgra_columns, x_tiles, y_tiles,
                   ctrl_mem_size, data_mem_size_global,
                   data_mem_size_per_bank, num_banks_per_cgra,
                   num_registers_per_reg_bank,
                   src_ctrl_pkt, kCtrlCountPerIter, kTotalCtrlSteps,
                   True, # mem_access_is_combinational
                   controller2addr_map, expected_sink_out_pkt, cmp_func)

  th.elaborate()
  th.dut.set_metadata(VerilogVerilatorImportPass.vl_Wno_list,
                      ['UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT',
                       'ALWCOMBORDER'])
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th, max_cycles = 6000)

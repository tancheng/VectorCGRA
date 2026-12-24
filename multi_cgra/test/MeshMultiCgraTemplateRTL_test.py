"""
==========================================================================
MeshMultiCgraTemplateRTL_test.py
==========================================================================
Translation for parameterizable multi CGRA based on the template.

Author : Yuqi Sun
  Date : Oct 4, 2025
"""

from pymtl3.passes.backends.verilog import (
    VerilogVerilatorImportPass,
    VerilogPlaceholderPass,
)
from pymtl3.passes.backends.verilog.translation.VerilogTranslationPass import VerilogTranslationPass
from pymtl3.stdlib.test_utils import (run_sim,
                                      config_model_with_cmdline_opts)

from ..MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL
from ...fu.double.SeqMulAdderRTL import SeqMulAdderRTL
from ...fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ...fu.float.FpAddRTL import FpAddRTL
from ...fu.float.FpMulRTL import FpMulRTL
from ...fu.single.AdderRTL import AdderRTL
from ...fu.single.GrantRTL import GrantRTL
from ...fu.single.CompRTL import CompRTL
from ...fu.single.LogicRTL import LogicRTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...fu.single.MulRTL import MulRTL
from ...fu.single.PhiRTL import PhiRTL
from ...fu.single.RetRTL import RetRTL
from ...fu.single.SelRTL import SelRTL
from ...fu.single.ShifterRTL import ShifterRTL
from ...fu.vector.VectorAllReduceRTL import VectorAllReduceRTL
from ...fu.vector.VectorAdderComboRTL import VectorAdderComboRTL
from ...fu.vector.VectorMulComboRTL import VectorMulComboRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.messages import *
from ...lib.opt_type import *
from ...lib.util.common import *
from ..arch_parser.ArchParser import ArchParser
from ...cgra.test import CgraTemplateRTL_test
import os

#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness(Component):
  def construct(s, DUT, FunctionUnit, FuList,
                IntraCgraPktType,
                cgra_rows, cgra_columns, ctrl_mem_size,
                data_mem_size_global, data_mem_size_per_bank,
                num_banks_per_cgra, num_registers_per_reg_bank,
                src_ctrl_pkt, src_query_pkt,
                ctrl_steps_per_iter,
                ctrl_steps_total,
                id2ctrlMemSize_map, id2cgraSize_map, 
                id2validTiles, id2validLinks, id2dataSPM,
                mem_access_is_combinational,
                controller2addr_map, expected_sink_out_pkt,
                cmp_func):

    CgraPayloadType = IntraCgraPktType.get_field_type(kAttrPayload)

    s.src_ctrl_pkt = TestSrcRTL(IntraCgraPktType, src_ctrl_pkt)
    s.src_query_pkt = TestSrcRTL(IntraCgraPktType, src_query_pkt)

    s.expected_sink_out = TestSinkRTL(IntraCgraPktType, expected_sink_out_pkt, cmp_fn = cmp_func)

    s.dut = DUT(CgraPayloadType,
                cgra_rows, cgra_columns,
                ctrl_mem_size, data_mem_size_global,
                data_mem_size_per_bank, num_banks_per_cgra,
                num_registers_per_reg_bank,
                ctrl_steps_per_iter, ctrl_steps_total, FunctionUnit, FuList,
                controller2addr_map, id2ctrlMemSize_map, id2cgraSize_map, 
                id2validTiles, id2validLinks, id2dataSPM,
                mem_access_is_combinational,
                is_multi_cgra = True)

    # Connections
    s.expected_sink_out.recv //= s.dut.send_to_cpu_pkt

    complete_count_value = \
            sum(1 for pkt in expected_sink_out_pkt \
                if pkt.payload.cmd == CMD_COMPLETE)

    # Handle case where there are no completion packets
    if complete_count_value == 0:
      complete_count_value = 1  # Set to 1 to avoid Bits0

    CompleteCountType = mk_bits(clog2(complete_count_value + 1))
    s.complete_count = Wire(CompleteCountType)

    @update
    def conditional_issue_ctrl_or_query():
      s.dut.recv_from_cpu_pkt.val @= s.src_ctrl_pkt.send.val
      s.dut.recv_from_cpu_pkt.msg @= s.src_ctrl_pkt.send.msg
      s.src_ctrl_pkt.send.rdy @= 0
      s.src_query_pkt.send.rdy @= 0
      # If no completion packets expected, issue queries after control packets done
      actual_complete_count = complete_count_value if complete_count_value > 1 else 0
      if (s.complete_count >= actual_complete_count) & \
         ~s.src_ctrl_pkt.send.val:
        s.dut.recv_from_cpu_pkt.val @= s.src_query_pkt.send.val
        s.dut.recv_from_cpu_pkt.msg @= s.src_query_pkt.send.msg
        s.src_query_pkt.send.rdy @= s.dut.recv_from_cpu_pkt.rdy
      else:
        s.src_ctrl_pkt.send.rdy @= s.dut.recv_from_cpu_pkt.rdy
  
    @update_ff
    def update_complete_count():
      actual_complete_count = complete_count_value if complete_count_value > 1 else 0
      if s.reset:
        s.complete_count <<= 0
      else:
        if s.expected_sink_out.recv.val & s.expected_sink_out.recv.rdy & \
           (s.complete_count < actual_complete_count):
          s.complete_count <<= s.complete_count + CompleteCountType(1)

  def done(s):
    return s.src_ctrl_pkt.done() and s.src_query_pkt.done() and \
           s.expected_sink_out.done()

  def line_trace(s):
    return s.dut.line_trace()

def run_sim(test_harness, max_cycles = 200):
  test_harness.apply(DefaultPassGroup())
  test_harness.sim_reset()

  # Runs simulation.
  ncycles = 0
  print("cycle {}:{}".format(ncycles, test_harness.line_trace()))
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1
    print("cycle {}:{}".format(ncycles, test_harness.line_trace()))

  # Checks timeout.
  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()
  test_harness.sim_tick()


def test_mesh_multi_cgra_universal(cmdline_opts, arch_yaml_path = "arch.yaml"):
  """
  Test the multi-CGRA CGRA configurations.
  NOTE This test only considers CGRAs with the same shape, meaning all CGRAs have the same number of tile rows and columns.
  """
  arch_file = os.path.join(os.path.dirname(__file__), arch_yaml_path)
  print(f"Use the architecture file: {arch_file}")
  arch_parser = ArchParser(arch_file)
  multiCgraParam = arch_parser.parse_multi_cgra_param()
  
  print(f"multiCgraParam: {multiCgraParam}")
  singleCgraParam = multiCgraParam.cgras[0][0]
  num_cgra_rows = multiCgraParam.rows
  num_cgra_columns = multiCgraParam.cols
  per_cgra_rows = singleCgraParam.rows
  per_cgra_columns = singleCgraParam.columns
  num_banks_per_cgra = 2
  data_mem_size_per_bank = 32
  mem_access_is_combinational = True

  num_tile_inports = 8
  num_tile_outports = 8
  num_fu_inports = 4
  num_fu_outports = 2
  num_routing_outports = num_tile_outports + num_fu_inports
  ctrl_mem_size = 16
  num_cgras = num_cgra_rows * num_cgra_columns
  data_mem_size_global = data_mem_size_per_bank * num_banks_per_cgra * num_cgras
  num_tiles = per_cgra_columns * per_cgra_rows
  num_rd_tiles = per_cgra_columns + per_cgra_rows - 1
  TileInType = mk_bits(clog2(num_tile_inports + num_fu_inports + 1))
  FuInType = mk_bits(clog2(num_fu_inports + 1))
  FuOutType = mk_bits(clog2(num_fu_outports + 1))
  ctrl_addr_nbits = clog2(ctrl_mem_size)
  data_addr_nbits = clog2(data_mem_size_global)
  data_nbits = 32
  DataType = mk_data(data_nbits, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  DUT = MeshMultiCgraTemplateRTL
  
  FunctionUnit = FlexibleFuRTL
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
            # FpAddRTL,
            # FpMulRTL,
            SeqMulAdderRTL,
            # PrlMulAdderRTL, FIXME: https://github.com/tancheng/VectorCGRA/issues/123
            VectorMulComboRTL,
            VectorAdderComboRTL]
  predicate_nbits = 1
  PredicateType = mk_predicate(1, 1)
  num_registers_per_reg_bank = 16
  per_cgra_data_size = int(data_mem_size_global / num_cgras)
  controller2addr_map = {}
  for i in range(num_cgras):
    controller2addr_map[i] = [i * per_cgra_data_size,
                              (i + 1) * per_cgra_data_size - 1]
  print("[LOG] controller2addr_map: ", controller2addr_map)

  RegIdxType = mk_bits(clog2(num_registers_per_reg_bank))

  cgra_id_nbits = clog2(num_cgras)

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

  src_ctrl_pkt = []
  expected_sink_out_pkt = []
  src_query_pkt = []
  ctrl_steps_per_iter = 0
  ctrl_steps_global = 0

  cmp_func = lambda a, b : a.payload.data == b.payload.data and a.payload.cmd == b.payload.cmd

  '''
  Creates test performing load -> inc -> store on cgra 2. Specifically,
  cgra 2 tile 0 performs `load` on memory address 34, and stores the result (0xfe) in register 7.
  cgra 2 tile 0 read data from register 7 and performs `inc` (0xfe -> 0xff), and sends result to tile `per_cgra_columns`.
  cgra 2 tile `per_cgra_columns` waits for the data from tile 0, and performs stores (0xff) to memory address 3.
  Note that address 34 is in cgra 1's sram bank 0, while address 3 is in cgra 0's sram bank 0,
  therefore, all the memory addresses from cgra 2 are remote.
  '''
  # tile `per_cgra_columns` can access the memory, as it is on the first column.
  target_tile = per_cgra_columns
  src_ctrl_pkt = \
          [
           # Preloads data.                                            address 34 belongs to cgra 1 (not cgra 0)
           IntraCgraPktType(0, 0, payload = CgraPayloadType(CMD_STORE_REQUEST, data = DataType(254, 1), data_addr = 34)),
           # Tile 0.
           # Indicates the load address of 2.    dst_cgra_y
           IntraCgraPktType(0, 0, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_CONST, data = DataType(34, 1))),
                          # src dst src_cgra dst_cgra
           IntraCgraPktType(0,  0,  0,       2,       0, 0, 0, 1,
                            payload = CgraPayloadType(CMD_CONFIG, ctrl_addr = 0,
                                                      ctrl = CtrlType(OPT_LD_CONST,
                                                                      [FuInType(0), FuInType(0), FuInType(0), FuInType(0)],
                                                                      [TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0)],
                                                                      [FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       # Note that we still need to set FU xbar.
                                                                       FuOutType(1), FuOutType(0), FuOutType(0), FuOutType(0)],
                                                                      # 2 indicates the FU xbar port (instead of const queue or routing xbar port).
                                                                      write_reg_from = [b2(2), b2(0), b2(0), b2(0)],
                                                                      write_reg_idx = [RegIdxType(7), RegIdxType(0), RegIdxType(0), RegIdxType(0)]))),
           IntraCgraPktType(0,  0,  0,       2,       0, 0, 0, 1,
                            payload = CgraPayloadType(CMD_CONFIG, ctrl_addr = 1,
                                                      ctrl = CtrlType(OPT_INC,
                                                                      [FuInType(1), FuInType(0), FuInType(0), FuInType(0)],
                                                                      [TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0)],
                                                                      [FuOutType(1), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0)],
                                                                      read_reg_towards = [b2(1), b2(0), b2(0), b2(0)],
                                                                      read_reg_idx = [RegIdxType(7), RegIdxType(0), RegIdxType(0), RegIdxType(0)]))),

           # Tile `target_tile`. Note that tile 0 and tile `target_tile` can access the memory, as they are on
           # the first column.
           # Indicates the store address of 3.
           IntraCgraPktType(0, target_tile, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_CONST, data = DataType(3, 1))),
                          # src dst src_cgra dst_cgra
           IntraCgraPktType(0,  target_tile,  0,       2,       0, 0, 0, 1,
                            payload = CgraPayloadType(CMD_CONFIG, ctrl_addr = 0,
                                                      ctrl = CtrlType(OPT_STR_CONST,
                                                                      [FuInType(1), FuInType(0), FuInType(0), FuInType(0)],
                                                                      [TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(2), TileInType(0), TileInType(0), TileInType(0)],
                                                                      [FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0)]))),
           # Pre-configure per-tile total config count.
           # Only execute one operation (i.e., store) is enough for this tile.
           # If this is set more than 1, no `COMPLETE` signal would be set back
           # to CPU/test_harness.
           IntraCgraPktType(0, target_tile, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_CONFIG_TOTAL_CTRL_COUNT, data = DataType(1))),

           # For launching the two tiles.
           IntraCgraPktType(0, 0, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_LAUNCH)),
           IntraCgraPktType(0, target_tile, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_LAUNCH)),
          ]

  src_query_pkt = \
          [
           IntraCgraPktType(payload = CgraPayloadType(CMD_LOAD_REQUEST, data_addr = 3)),
           IntraCgraPktType(payload = CgraPayloadType(CMD_LOAD_REQUEST, data_addr = 34)),
          ]

  expected_sink_out_pkt = \
          [
                          # src  dst        src/dst cgra x/y
           IntraCgraPktType(0,   num_tiles, 2, 0, 0, 1, 0, 0, payload = CgraPayloadType(CMD_COMPLETE)),
           IntraCgraPktType(target_tile,   num_tiles, 2, 0, 0, 1, 0, 0, payload = CgraPayloadType(CMD_COMPLETE)),
                                                                                                                         # Expected updated value.
           IntraCgraPktType(0,   num_tiles, 0, 0, 0, 0, 0, 0, payload = CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(0xff, 1), data_addr = 3)),
           IntraCgraPktType(0,   num_tiles, 1, 0, 1, 0, 0, 0, payload = CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(0xfe, 1), data_addr = 34)),
          ]

  ctrl_steps_per_iter = 2
  ctrl_steps_total = 2

  id2validTiles = {}
  id2validLinks = {}
  id2dataSPM = {}
  id2ctrlMemSize_map = {}
  id2cgraSize_map = {}

  # iterate through all cgras in the multi cgra
  for cgraRow in range(multiCgraParam.rows):
    for cgraCol in range(multiCgraParam.cols):
      paramCGRA = multiCgraParam.cgras[cgraRow][cgraCol]
      id = cgraRow * multiCgraParam.cols + cgraCol
      id2validTiles[id] = paramCGRA.getValidTiles()
      id2validLinks[id] = paramCGRA.getValidLinks()
      id2dataSPM[id] = paramCGRA.dataSPM
      id2ctrlMemSize_map[id] = paramCGRA.configMemSize
      id2cgraSize_map[id] = [paramCGRA.rows, paramCGRA.columns]


  th = TestHarness(DUT, FunctionUnit, FuList, IntraCgraPktType,
                   num_cgra_rows, num_cgra_columns,
                   ctrl_mem_size, data_mem_size_global,
                   data_mem_size_per_bank, num_banks_per_cgra,
                   num_registers_per_reg_bank, src_ctrl_pkt, src_query_pkt,
                   ctrl_steps_per_iter, ctrl_steps_total, 
                   id2ctrlMemSize_map, id2cgraSize_map, 
                   id2validTiles, id2validLinks, id2dataSPM,
                   mem_access_is_combinational,
                   controller2addr_map, expected_sink_out_pkt, cmp_func)

  th.elaborate()
  th.dut.set_metadata(VerilogVerilatorImportPass.vl_Wno_list,
                      ['UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT',
                       'ALWCOMBORDER'])
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)

def test_simplified_multi_cgra(cmdline_opts, arch_yaml_path = "arch_override.yaml"):
  arch_file = os.path.join(os.path.dirname(__file__), arch_yaml_path)
  print(f"Use the architecture file: {arch_file}")
  arch_parser = ArchParser(arch_file)
  cgra_param = arch_parser.get_simplest_cgra_param()
  mc_def = arch_parser.yaml_data.get("multi_cgra_defaults") or {}
  data_nbits = int((mc_def.get("memory") or {}).get("data bitwidth", 32))
  CgraTemplateRTL_test.test_cgra_universal(cmdline_opts, arch_file, cgra_param,
                                           data_nbits = data_nbits)

def test_mesh_multi_hetero_cgra(cmdline_opts, arch_yaml_path = "arch_multi_hetero_cgra_override.yaml"):
  """
  Test the multi-CGRA with heterogeneous(different tile rows and columns) CGRA configurations.
  """
  arch_file = os.path.join(os.path.dirname(__file__), arch_yaml_path)
  print(f"Use the architecture file: {arch_file}")
  arch_parser = ArchParser(arch_file)
  multiCgraParam = arch_parser.parse_multi_cgra_param()
  
  print(f"multiCgraParam: {multiCgraParam}")
  # singleCgraParam = multiCgraParam.cgras[0][0]
  num_cgra_rows = multiCgraParam.rows
  num_cgra_columns = multiCgraParam.cols
  # per_cgra_rows = singleCgraParam.rows
  # per_cgra_columns = singleCgraParam.columns
  num_banks_per_cgra = 2
  data_mem_size_per_bank = 32
  mem_access_is_combinational = True

  num_tile_inports = 8
  num_tile_outports = 8
  num_fu_inports = 4
  num_fu_outports = 2
  ctrl_mem_size = 16
  num_cgras = num_cgra_rows * num_cgra_columns
  data_mem_size_global = data_mem_size_per_bank * num_banks_per_cgra * num_cgras

  cgras = multiCgraParam.cgras
  cgras_flat = [cgra for row in cgras for cgra in row] # [cgra0, cgra1, cgra2.....]
  # Finds the largest cgra.
  largest_cgra = max(cgras_flat, key=lambda _cgra: _cgra.rows * _cgra.columns)
  # Uses the largest cgra's shape to determine the bitwidth of IntraCgraPktType.
  max_cgra_rows = largest_cgra.rows
  max_cgra_columns = largest_cgra.columns
  num_tiles = max_cgra_columns * max_cgra_rows

  TileInType = mk_bits(clog2(num_tile_inports + num_fu_inports + 1))
  FuInType = mk_bits(clog2(num_fu_inports + 1))
  FuOutType = mk_bits(clog2(num_fu_outports + 1))
  data_nbits = 32
  DataType = mk_data(data_nbits, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  DUT = MeshMultiCgraTemplateRTL
  
  FunctionUnit = FlexibleFuRTL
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
            SeqMulAdderRTL,
            VectorMulComboRTL,
            VectorAdderComboRTL]
  num_registers_per_reg_bank = 16
  per_cgra_data_size = int(data_mem_size_global / num_cgras)
  controller2addr_map = {}
  for i in range(num_cgras):
    controller2addr_map[i] = [i * per_cgra_data_size,
                              (i + 1) * per_cgra_data_size - 1]
  print("[LOG] controller2addr_map: ", controller2addr_map)

  RegIdxType = mk_bits(clog2(num_registers_per_reg_bank))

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

  src_ctrl_pkt = []
  expected_sink_out_pkt = []
  src_query_pkt = []
  ctrl_steps_per_iter = 0

  cmp_func = lambda a, b : a.payload.data == b.payload.data and a.payload.cmd == b.payload.cmd

  '''
  Creates test performing load -> inc -> store on cgra 2. Assume that the size of cgra2 is `cgra2_rows x cgra2_columns`.
  Specifically,
  cgra 2 tile 0 performs `load` on memory address 34, and stores the result (0xfe) in register 7.
  cgra 2 tile 0 read data from register 7 and performs `inc` (0xfe -> 0xff), and sends result to tile `cgra2_columns`.
  cgra 2 tile `cgra2_columns` waits for the data from tile 0, and performs stores (0xff) to memory address 3.
  Note that address 34 is in cgra 1's sram bank 0, while address 3 is in cgra 0's sram bank 0,
  therefore, all the memory addresses from cgra 2 are remote.
  '''
  # tile `cgra2_columns` can access the memory, as it is on the first column.
  # Get the column number of cgra2.
  cgra2_column = cgras_flat[2].columns
  target_tile = cgra2_column
  src_ctrl_pkt = \
          [
           # Preloads data.                                            address 34 belongs to cgra 1 (not cgra 0)
           IntraCgraPktType(0, 0, payload = CgraPayloadType(CMD_STORE_REQUEST, data = DataType(254, 1), data_addr = 34)),
           # Tile 0.
           # Indicates the load address of 2.    dst_cgra_y
           IntraCgraPktType(0, 0, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_CONST, data = DataType(34, 1))),
                          # src dst src_cgra dst_cgra
           IntraCgraPktType(0,  0,  0,       2,       0, 0, 0, 1,
                            payload = CgraPayloadType(CMD_CONFIG, ctrl_addr = 0,
                                                      ctrl = CtrlType(OPT_LD_CONST,
                                                                      [FuInType(0), FuInType(0), FuInType(0), FuInType(0)],
                                                                      [TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0)],
                                                                      [FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       # Note that we still need to set FU xbar.
                                                                       FuOutType(1), FuOutType(0), FuOutType(0), FuOutType(0)],
                                                                      # 2 indicates the FU xbar port (instead of const queue or routing xbar port).
                                                                      write_reg_from = [b2(2), b2(0), b2(0), b2(0)],
                                                                      write_reg_idx = [RegIdxType(7), RegIdxType(0), RegIdxType(0), RegIdxType(0)]))),
           IntraCgraPktType(0,  0,  0,       2,       0, 0, 0, 1,
                            payload = CgraPayloadType(CMD_CONFIG, ctrl_addr = 1,
                                                      ctrl = CtrlType(OPT_INC,
                                                                      [FuInType(1), FuInType(0), FuInType(0), FuInType(0)],
                                                                      [TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0)],
                                                                      [FuOutType(1), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0)],
                                                                      read_reg_towards = [b2(1), b2(0), b2(0), b2(0)],
                                                                      read_reg_idx = [RegIdxType(7), RegIdxType(0), RegIdxType(0), RegIdxType(0)]))),

           # Tile `target_tile`. Note that tile 0 and tile `target_tile` can access the memory, as they are on
           # the first column.
           # Indicates the store address of 3.
           IntraCgraPktType(0, target_tile, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_CONST, data = DataType(3, 1))),
                          # src dst src_cgra dst_cgra
           IntraCgraPktType(0,  target_tile,  0,       2,       0, 0, 0, 1,
                            payload = CgraPayloadType(CMD_CONFIG, ctrl_addr = 0,
                                                      ctrl = CtrlType(OPT_STR_CONST,
                                                                      [FuInType(1), FuInType(0), FuInType(0), FuInType(0)],
                                                                      [TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(0), TileInType(0), TileInType(0), TileInType(0),
                                                                       TileInType(2), TileInType(0), TileInType(0), TileInType(0)],
                                                                      [FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0),
                                                                       FuOutType(0), FuOutType(0), FuOutType(0), FuOutType(0)]))),
           # Pre-configure per-tile total config count.
           # Only execute one operation (i.e., store) is enough for this tile.
           # If this is set more than 1, no `COMPLETE` signal would be set back
           # to CPU/test_harness.
           IntraCgraPktType(0, target_tile, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_CONFIG_TOTAL_CTRL_COUNT, data = DataType(1))),

           # For launching the two tiles.
           IntraCgraPktType(0, 0, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_LAUNCH)),
           IntraCgraPktType(0, target_tile, 0, 2, 0, 0, 0, 1, payload = CgraPayloadType(CMD_LAUNCH)),
          ]

  src_query_pkt = \
          [
           IntraCgraPktType(payload = CgraPayloadType(CMD_LOAD_REQUEST, data_addr = 3)),
           IntraCgraPktType(payload = CgraPayloadType(CMD_LOAD_REQUEST, data_addr = 34)),
          ]

  expected_sink_out_pkt = \
          [
                          # src  dst        src/dst cgra x/y
           IntraCgraPktType(0,   num_tiles, 2, 0, 0, 1, 0, 0, payload = CgraPayloadType(CMD_COMPLETE)),
           IntraCgraPktType(target_tile,   num_tiles, 2, 0, 0, 1, 0, 0, payload = CgraPayloadType(CMD_COMPLETE)),
                                                                                                                         # Expected updated value.
           IntraCgraPktType(0,   num_tiles, 0, 0, 0, 0, 0, 0, payload = CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(0xff, 1), data_addr = 3)),
           IntraCgraPktType(0,   num_tiles, 1, 0, 1, 0, 0, 0, payload = CgraPayloadType(CMD_LOAD_RESPONSE, data = DataType(0xfe, 1), data_addr = 34)),
          ]

  ctrl_steps_per_iter = 2
  ctrl_steps_total = 2

  id2validTiles = {id: cgra.getValidTiles() for id, cgra in enumerate(cgras_flat)}
  id2validLinks = {id: cgra.getValidLinks() for id, cgra in enumerate(cgras_flat)}
  id2dataSPM = {id: cgra.dataSPM for id, cgra in enumerate(cgras_flat)}
  id2ctrlMemSize_map = {id: cgra.configMemSize for id, cgra in enumerate(cgras_flat)}
  id2cgraSize_map = {id: [cgra.rows, cgra.columns] for id, cgra in enumerate(cgras_flat)}

  th = TestHarness(DUT, FunctionUnit, FuList, IntraCgraPktType,
                   num_cgra_rows, num_cgra_columns,
                   ctrl_mem_size, data_mem_size_global,
                   data_mem_size_per_bank, num_banks_per_cgra,
                   num_registers_per_reg_bank, src_ctrl_pkt, src_query_pkt,
                   ctrl_steps_per_iter, ctrl_steps_total, 
                   id2ctrlMemSize_map, id2cgraSize_map, 
                   id2validTiles, id2validLinks, id2dataSPM,
                   mem_access_is_combinational,
                   controller2addr_map, expected_sink_out_pkt, cmp_func)

  th.elaborate()
  th.dut.set_metadata(VerilogVerilatorImportPass.vl_Wno_list,
                      ['UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT',
                       'ALWCOMBORDER'])
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


def test_1d_heterogeneous_multi_cgra_1x2(cmdline_opts, tmp_path):
  """Verify 1D (1x2) heterogeneous multi-CGRA (CGRA 0: 2x2, CGRA 1: 1x2) with 16-bit FP FUs."""
  arch_yaml = tmp_path / "arch_1x2_hetero.yaml"
  arch_yaml.write_text(
      "architecture:\n"
      "  name: Hetero1x2\n"
      "  version: '1.0'\n"
      "multi_cgra_defaults:\n"
      "  base_topology: mesh\n"
      "  rows: 1\n"
      "  columns: 2\n"
      "  memory:\n"
      "    capacity: 256\n"
      "    data bitwidth: 16\n"
      "    vector lanes: 1\n"
      "cgra_defaults:\n"
      "  rows: 2\n"
      "  columns: 2\n"
      "  configMemSize: 8\n"
      "cgra_overrides:\n"
      "  - cgra_x: 1\n"
      "    cgra_y: 0\n"
      "    rows: 1\n"
      "    columns: 2\n"
      "tile_defaults:\n"
      "  num_registers: 8\n"
      "  fu_types: [add, mem, fadd, fmul]\n",
      encoding="utf-8",
  )
  arch_parser = ArchParser(str(arch_yaml))
  mc = arch_parser.parse_multi_cgra_param()
  cgras_flat = [c for row in mc.cgras for c in row]
  num_cgras = mc.rows * mc.cols
  assert (mc.rows, mc.cols, num_cgras) == (1, 2, 2)

  ctrl_mem_size = 8
  data_mem_size_per_bank = 32
  num_banks_per_cgra = 2
  data_mem_size_global = data_mem_size_per_bank * num_banks_per_cgra * num_cgras
  per_cgra_data_size = data_mem_size_global // num_cgras
  controller2addr_map = {
      i: [i * per_cgra_data_size, (i + 1) * per_cgra_data_size - 1]
      for i in range(num_cgras)
  }

  DataType = mk_data(16, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType = mk_ctrl(4, 2, 8, 8, 8)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  IntraCgraPktType = mk_intra_cgra_pkt(mc.cols, mc.rows, 4, CgraPayloadType)
  FuList = [AdderRTL, MemUnitRTL, FpAddRTL, FpMulRTL]

  id2validTiles = {i: c.getValidTiles() for i, c in enumerate(cgras_flat)}
  id2validLinks = {i: c.getValidLinks() for i, c in enumerate(cgras_flat)}
  id2dataSPM = {i: c.dataSPM for i, c in enumerate(cgras_flat)}
  id2ctrlMemSize_map = {i: c.configMemSize for i, c in enumerate(cgras_flat)}
  id2cgraSize_map = {i: [c.rows, c.columns] for i, c in enumerate(cgras_flat)}

  dut = MeshMultiCgraTemplateRTL(
      CgraPayloadType,
      mc.rows, mc.cols,
      ctrl_mem_size, data_mem_size_global,
      data_mem_size_per_bank, num_banks_per_cgra, 8,
      2, 2, FlexibleFuRTL, FuList,
      controller2addr_map, id2ctrlMemSize_map, id2cgraSize_map,
      id2validTiles, id2validLinks, id2dataSPM,
      True,
  )
  dut.elaborate()
  dut.set_metadata(
      VerilogVerilatorImportPass.vl_Wno_list,
      ['UNSIGNED', 'UNOPTFLAT', 'WIDTH', 'WIDTHCONCAT', 'ALWCOMBORDER'],
  )
  config_model_with_cmdline_opts(dut, cmdline_opts, duts=[])

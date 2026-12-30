"""
==========================================================================
script_generator_test.py
==========================================================================
Checks how ScriptFactory maps tile port directions onto the routing and
FU crossbar outports, for Mesh (4 ports) and KingMesh (8 ports) tiles.
"""

import pytest
import yaml

from pymtl3 import *
from pymtl3.passes.sim.PrepareSimPass import b1

from ..script_generator import ScriptFactory
from ...lib.cmd_type import *
from ...lib.messages import *
from ...lib.util.common import *

kNumFuInports = 4
kNumRegs = 8


def make_factory(tmp_path, operations, num_tile_ports, port_maps = None):
  program = {'array_config': {'columns': 1, 'rows': 1, 'compiled_ii': 1, 'cores': [{
      'column': 0, 'row': 0, 'core_id': 0,
      'entries': [{'instructions': [{'index_per_ii': 0, 'operations': [
          dict(dict(time_step = 0, invalid_iterations = 0), **op) for op in operations]}]}]}]}}
  path = tmp_path / 'kernel.yaml'
  path.write_text(yaml.safe_dump(program))

  DataType = mk_data(32, 1)
  DataAddrType = mk_bits(7)
  CtrlType = mk_ctrl(kNumFuInports, 2, num_tile_ports, num_tile_ports, kNumRegs)
  CtrlAddrType = mk_bits(4)
  CgraPayloadType = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  return ScriptFactory(
      path = path,
      CtrlType = CtrlType,
      IntraCgraPktType = mk_intra_cgra_pkt(1, 1, 1, CgraPayloadType),
      CgraPayloadType = CgraPayloadType,
      TileInType = mk_bits(clog2(num_tile_ports + kNumFuInports + 1)),
      FuOutType = mk_bits(clog2(2 + 1)),
      CMD_CONFIG_input = CMD_CONFIG,
      FuInType = mk_bits(clog2(kNumFuInports + 1)),
      ii = 1,
      loop_times = 1,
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
      RegIdxType = mk_bits(clog2(kNumRegs)),
      CtrlAddrType = CtrlAddrType,
      DataAddrType = DataAddrType,
      num_registers_per_reg_bank = kNumRegs,
      num_tile_ports = num_tile_ports,
      port_maps = port_maps)


def config_ctrl(factory):
  pkts = factory.makeVectorCGRAPkts()[(0, 0)]
  ctrls = [pkt.payload.ctrl for pkt in pkts if pkt.payload.cmd == CMD_CONFIG]
  assert len(ctrls) == 1
  return ctrls[0]


def port(name):
  return {'operand': name}


def test_kingmesh_diagonal_ports(tmp_path):
  # One step: forward NORTHWEST -> SOUTHEAST, and ADD a NORTHEAST operand
  # with $8 (register cluster 2), sending the sum to SOUTHWEST and $1.
  ops = [
      {'opcode': 'DATA_MOV', 'src_operands': [port('NORTHWEST')],
       'dst_operands': [port('SOUTHEAST')]},
      {'opcode': 'ADD', 'src_operands': [port('NORTHEAST'), port('$8')],
       'dst_operands': [port('SOUTHWEST'), port('$1')]},
  ]
  ctrl = config_ctrl(make_factory(tmp_path, ops, num_tile_ports = 8))
  routing = [int(x) for x in ctrl.routing_xbar_outport]
  fu_xbar = [int(x) for x in ctrl.fu_xbar_outport]

  # 8 tile outports, then 4 register-cluster lanes.
  assert len(routing) == len(fu_xbar) == 12
  # SOUTHEAST outport takes the NORTHWEST inport.
  assert routing[PORT_INDEX_SOUTHEAST] == PORT_INDEX_NORTHWEST + 1
  # The NORTHEAST operand takes the first free lane (cluster 2 reads $8).
  assert routing[8] == PORT_INDEX_NORTHEAST + 1
  assert [int(x) for x in ctrl.fu_in][:2] == [1, 2]
  # The FU result goes to SOUTHWEST and to register cluster 1.
  assert fu_xbar[PORT_INDEX_SOUTHWEST] == 1
  assert fu_xbar[8] == 1
  assert sum(fu_xbar) == 2


def test_express_link_ports_use_port_map(tmp_path):
  # A mesh corner tile whose express links X2Y0 / X0Y2 sit on the free
  # diagonal slots (ParamCGRA.finalizeLinks fills this map).
  port_maps = {(0, 0): {'X2Y0': PORT_INDEX_NORTHEAST,
                        'X0Y2': PORT_INDEX_NORTHWEST}}
  ops = [
      {'opcode': 'DATA_MOV', 'src_operands': [port('X0Y2')],
       'dst_operands': [port('X2Y0')]},
      {'opcode': 'ADD', 'src_operands': [port('x2y0'), port('$8')],
       'dst_operands': [port('X0Y2')]},
  ]
  ctrl = config_ctrl(make_factory(tmp_path, ops, num_tile_ports = 8,
                                  port_maps = port_maps))
  routing = [int(x) for x in ctrl.routing_xbar_outport]
  fu_xbar = [int(x) for x in ctrl.fu_xbar_outport]
  assert routing[PORT_INDEX_NORTHEAST] == PORT_INDEX_NORTHWEST + 1
  assert routing[8] == PORT_INDEX_NORTHEAST + 1
  assert fu_xbar[PORT_INDEX_NORTHWEST] == 1
  assert sum(fu_xbar) == 1


def test_express_port_prologue_is_case_insensitive(tmp_path):
  # `X2Y0` and `x2y0` are the same input: conflicting prologue counts on it
  # must be caught whatever the spelling.
  port_maps = {(0, 0): {'X2Y0': PORT_INDEX_NORTHEAST}}
  ops = [
      {'opcode': 'DATA_MOV', 'src_operands': [port('X2Y0')],
       'dst_operands': [port('EAST')], 'invalid_iterations': 0},
      {'opcode': 'ADD', 'src_operands': [port('x2y0'), port('$8')],
       'dst_operands': [port('$1')], 'invalid_iterations': 1},
  ]
  with pytest.raises(ValueError, match = 'consistently'):
    config_ctrl(make_factory(tmp_path, ops, num_tile_ports = 8, port_maps = port_maps))


def test_phi_express_port_prologue_is_case_insensitive(tmp_path):
  # A PHI_START whose second operand is a prologued express port gets one extra
  # prologue iteration on that input, whatever the operand's spelling.
  port_maps = {(0, 0): {'X2Y0': PORT_INDEX_NORTHEAST}}
  counts = {}
  for name in ('X2Y0', 'x2y0'):
    ops = [{'opcode': 'PHI_START', 'src_operands': [port('$8'), port(name)],
            'dst_operands': [port('$1')], 'invalid_iterations': 1}]
    pkts = make_factory(tmp_path, ops, num_tile_ports = 8,
                        port_maps = port_maps).makeVectorCGRAPkts()[(0, 0)]
    counts[name] = sorted(int(pkt.payload.data.payload) for pkt in pkts
                          if pkt.payload.cmd == CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR)
  assert counts['x2y0'] == counts['X2Y0']
  assert 2 in counts['X2Y0']


def test_express_port_missing_from_architecture(tmp_path):
  ops = [{'opcode': 'DATA_MOV', 'src_operands': [port('X3Y0')],
          'dst_operands': [port('EAST')]}]
  with pytest.raises(ValueError, match = 'non-adjacent'):
    config_ctrl(make_factory(tmp_path, ops, num_tile_ports = 8,
                             port_maps = {(0, 0): {'X2Y0': 4}}))


def test_mesh_rejects_diagonal_port(tmp_path):
  ops = [{'opcode': 'DATA_MOV', 'src_operands': [port('NORTHWEST')],
          'dst_operands': [port('EAST')]}]
  with pytest.raises(ValueError, match = 'NORTHWEST'):
    config_ctrl(make_factory(tmp_path, ops, num_tile_ports = 4))


def test_mesh_layout_unchanged(tmp_path):
  ops = [{'opcode': 'ADD', 'src_operands': [port('WEST'), port('$0')],
          'dst_operands': [port('EAST')]}]
  ctrl = config_ctrl(make_factory(tmp_path, ops, num_tile_ports = 4))
  routing = [int(x) for x in ctrl.routing_xbar_outport]
  fu_xbar = [int(x) for x in ctrl.fu_xbar_outport]
  assert len(routing) == len(fu_xbar) == 8
  # WEST operand lands in lane 2 (lane 1 holds the $0 read).
  assert routing[4 + 1] == PORT_INDEX_WEST + 1
  assert fu_xbar[PORT_INDEX_EAST] == 1


def test_kernel_arguments_by_name(tmp_path):
  # ptr0 is the address of an array, and val1 is a scalar.
  ops = [{'opcode': 'GEP', 'src_operands': [port('ptr0'), port('$0')],
          'dst_operands': [port('$0')]},
         {'opcode': 'MUL', 'src_operands': [port('$8'), port('val1')],
          'dst_operands': [port('$8')]}]
  for op, name, value in [(ops[0], 'ptr0', 16), (ops[1], 'val1', 3)]:
    factory = make_factory(tmp_path, [op], num_tile_ports = 4)
    pkts = factory.makeVectorCGRAPkts({'ptr0': 16, 'val1': 3})[(0, 0)]
    consts = [int(pkt.payload.data.payload) for pkt in pkts if pkt.payload.cmd == CMD_CONST]
    assert consts == [value]
    with pytest.raises(ValueError, match = name):
      factory.makeVectorCGRAPkts({})

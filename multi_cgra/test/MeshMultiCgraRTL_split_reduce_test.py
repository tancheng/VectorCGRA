"""
==========================================================================
MeshMultiCgraRTL_split_reduce_test.py
==========================================================================
Test case for a kernel that is cut at its reduce: the first part computes two
reductions, another application runs on a CGRA in between, the CPU receives the
totals, and the second part uses them.

  Date : Dec 16, 2026
"""

import collections
import functools
from pathlib import Path

import yaml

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
from ...lib.messages import *
from ...validation.script_generator import ScriptFactory

#-------------------------------------------------------------------------
# Configuration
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
          functools.partial(VectorAllReduceRTL, is_async = True)]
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
num_registers_per_reg_bank = 8
num_cgras = num_cgra_rows * num_cgra_columns
num_tiles = x_tiles * y_tiles
per_cgra_data_size = data_mem_size_per_bank * num_banks_per_cgra
data_mem_size_global = per_cgra_data_size * num_cgras

# One data word holds one vector: 4 lanes of 16 bits.
data_nbits = 64
num_lanes = 4
lane_nbits = data_nbits // num_lanes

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
# The kernel and its two parts
#-------------------------------------------------------------------------
#
#   for i:  sum += x[i]
#           sq  += x[i] * x[i]
#   ---------------- cut here, sum and sq are needed below
#   for i:  y[i] = x[i] * sum + sq
#
# x is divided into 2 shards of 8 elements, one per CGRA. The first part
# (sum_and_squares.yaml) reduces its shard and returns a value that depends on
# both partials; its reduce function unit sends each partial once and does not
# wait for the total, so the first part returns without the other CGRA's
# partial. The reduce unit adds the partials and sends one total per reduction
# to the CPU. The second part (scale_and_shift.yaml) runs on every shard with
# the two totals as arguments. Application B (elementwise_accumulate.yaml,
# out[i] += in[i]) shares nothing with them.

kYamlDir = Path(__file__).resolve().parents[2] / "validation" / "test"
kFirstPartYaml = kYamlDir / "sum_and_squares.yaml"
kSecondPartYaml = kYamlDir / "scale_and_shift.yaml"
kAppBYaml = kYamlDir / "elementwise_accumulate.yaml"

kInput = [i + 1 for i in range(16)]
kAppBInput = [3 * i + 1 for i in range(8)]
kAppBOutputBefore = [100 * (i + 1) for i in range(8)]

# Each CGRA holds 32 words and a vector takes 1 word, so the vector k of an
# array is at base + 4 * k and four arrays interleave: x, y, B's in, B's out.
kXOffset = 0
kYOffset = 1
kAppBInOffset = 2
kAppBOutOffset = 3

# The compiler numbered the two reductions of the first part this way.
kSumReduceId = 1
kSqReduceId = 0

# A kernel can return before its last store. The CPU waits this many cycles
# before it clears the tiles or reads the data memory.
kStoreDrainCycles = 60

# The CPU gives up on an event after this many cycles.
kTimeoutCycles = 1000

# CGRA that runs the first part first, and the CGRA that runs it second.
kFirstCgra = 0
kSecondCgra = 1

def load_yaml(path):
  with open(path) as yaml_file:
    return yaml.safe_load(yaml_file)

def ii_of(yaml_struct):
  return yaml_struct['array_config']['compiled_ii']

def return_tile_of(yaml_struct):
  return [int(core['core_id'])
          for core in yaml_struct['array_config']['cores']
          for entry in core['entries']
          for instruction in entry['instructions']
          for operation in instruction['operations']
          if operation['opcode'].startswith('RETURN')][0]

def base(cgra_id, offset):
  return controller2addr_map[cgra_id][0] + offset

def lanes_of(value):
  return sum(value << (lane * lane_nbits) for lane in range(num_lanes))

def vector_words(values):
  return [sum((v & ((1 << lane_nbits) - 1)) << (lane * lane_nbits)
              for lane, v in enumerate(values[k : k + num_lanes]))
          for k in range(0, len(values), num_lanes)]

#-------------------------------------------------------------------------
# Test harness: the CPU reacts to what it receives
#-------------------------------------------------------------------------

def cpu_pkt(cgra_id, tile, payload):
  # Packet from the CPU to one tile of a CGRA.
  #                     src, dst,  src_cgra, dst_cgra, src_x, src_y, dst_x,                       dst_y
  return IntraCgraPktType(0,   tile, 0,        cgra_id,  0,     0,     cgra_id % num_cgra_columns, cgra_id // num_cgra_columns,
                          payload = payload)

Received = collections.namedtuple(
    "Received", "cycle cmd src_cgra src_tile data data_addr reduce_id")

class TestHarness(Component):

  def construct(s, DUT, FunctionUnit, FuList):
    s.cpu_val = InPort()
    s.cpu_msg = InPort(IntraCgraPktType)

    s.dut = DUT(CgraPayloadType, num_cgra_rows, num_cgra_columns,
                x_tiles, y_tiles, ctrl_mem_size, data_mem_size_global,
                data_mem_size_per_bank, num_banks_per_cgra,
                num_registers_per_reg_bank,
                6, 0, # The ii and the steps of each kernel come with its packets; 6 must be at least the largest ii.
                True, # mem_access_is_combinational
                FunctionUnit, FuList, "Mesh", controller2addr_map,
                True) # support_task_switching: CMD_TERMINATE clears a tile.

    s.dut.recv_from_cpu_pkt.val //= s.cpu_val
    s.dut.recv_from_cpu_pkt.msg //= s.cpu_msg
    s.dut.send_to_cpu_pkt.rdy //= 1

  def line_trace(s):
    return s.dut.line_trace()

class Cpu:
  """Sends one packet per cycle, logs every packet that reaches the CPU, and
  lets the test wait for them."""

  def __init__(s, th):
    s.th = th
    s.cycle = 0
    s.received = []
    s.events = []

  def log(s, event):
    s.events.append((s.cycle, event))

  def tick(s, pkt = None):
    th = s.th
    th.cpu_val @= 0 if pkt is None else 1
    if pkt is not None:
      th.cpu_msg @= pkt
    th.sim_eval_combinational()
    accepted = pkt is not None and int(th.dut.recv_from_cpu_pkt.rdy) == 1
    if th.dut.send_to_cpu_pkt.val:
      m = th.dut.send_to_cpu_pkt.msg
      s.received.append(Received(s.cycle, int(m.payload.cmd),
                                 int(m.src_cgra_id), int(m.src),
                                 int(m.payload.data.payload),
                                 int(m.payload.data_addr),
                                 int(m.payload.reduce_id)))
    th.sim_tick()
    s.cycle += 1
    return accepted

  def send(s, pkts):
    for pkt in pkts:
      waited = 0
      while not s.tick(pkt):
        waited += 1
        assert waited < kTimeoutCycles, "the CPU port is stuck"

  def wait_until(s, found, what):
    for _ in range(kTimeoutCycles):
      result = found()
      if result:
        return result
      s.tick()
    assert False, "timeout waiting for " + what

  def wait(s, cycles):
    for _ in range(cycles):
      s.tick()

  def packets(s, cmd, src_cgra = None, src_tile = None):
    return [r for r in s.received
            if r.cmd == cmd and
               (src_cgra is None or r.src_cgra == src_cgra) and
               (src_tile is None or r.src_tile == src_tile)]

  def read_vectors(s, cgra_id, offset, num_elements):
    words = []
    for k in range(0, num_elements, num_lanes):
      s.send([cpu_pkt(cgra_id, 0, CgraPayloadType(CMD_LOAD_REQUEST,
                                                  data_addr = base(cgra_id, offset) + k))])
      response = s.wait_until(
          lambda: [r for r in s.packets(CMD_LOAD_RESPONSE)
                   if r.data_addr == base(cgra_id, offset) + k], "a load response")
      words.append(response[0].data)
    return [(word >> (lane * lane_nbits)) & ((1 << lane_nbits) - 1)
            for word in words for lane in range(num_lanes)]

#-------------------------------------------------------------------------
# Packets of the CPU program
#-------------------------------------------------------------------------

def make_factory(yaml_path, yaml_struct, iterations):
  # A tile reports a plain COMPLETE once it has run `steps` ctrl steps. The
  # tiles that are launched first run ahead of the others until backpressure
  # stops them, so the budget needs slack on top of ii * iterations.
  steps = ii_of(yaml_struct) * iterations + 40
  return ScriptFactory(path = yaml_path,
                       CtrlType = CtrlType,
                       IntraCgraPktType = IntraCgraPktType,
                       CgraPayloadType = CgraPayloadType,
                       TileInType = TileInType,
                       FuOutType = FuOutType,
                       CMD_CONFIG_input = CMD_CONFIG,
                       FuInType = FuInType,
                       ii = ii_of(yaml_struct),
                       loop_times = steps,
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

class Kernel:
  """The packets that put one kernel on one CGRA: the configuration of every
  tile, then the launch of every tile."""

  def __init__(s, factory, arg_values, cgra_id):
    cgra_x = cgra_id % num_cgra_columns
    cgra_y = cgra_id // num_cgra_columns
    tile_pkts = factory.makeVectorCGRAPkts(arg_values, cgra_id, cgra_x, cgra_y)
    pkts = [pkt for tile in tile_pkts.values() for pkt in tile]
    s.cgra_id = cgra_id
    s.config = [p for p in pkts if p.payload.cmd != CMD_LAUNCH]
    s.launch = [p for p in pkts if p.payload.cmd == CMD_LAUNCH]
    s.tiles = [int(p.dst) for p in s.launch]

def lower_bound(cgra_id, tile):
  return cpu_pkt(cgra_id, tile, CgraPayloadType(CMD_CONFIG_CTRL_LOWER_BOUND,
                                                data = DataType(0, 1)))

def clear(kernel):
  return [cpu_pkt(kernel.cgra_id, tile, CgraPayloadType(CMD_TERMINATE))
          for tile in kernel.tiles]

def start(kernel):
  return [lower_bound(kernel.cgra_id, tile) for tile in kernel.tiles] + kernel.launch

def store_pkts(cgra_id, offset, values):
  return [cpu_pkt(cgra_id, 0, CgraPayloadType(CMD_STORE_REQUEST,
                                              data = DataType(word, 1),
                                              data_addr = base(cgra_id, offset) + 4 * k))
          for k, word in enumerate(vector_words(values))]

#-------------------------------------------------------------------------
# The test
#-------------------------------------------------------------------------

def test_split_reduce_with_another_application_between(cmdline_opts):
  first_yaml = load_yaml(kFirstPartYaml)
  second_yaml = load_yaml(kSecondPartYaml)
  b_yaml = load_yaml(kAppBYaml)
  shard_info = first_yaml['shard_info']
  elements_per_shard = shard_info['elements_per_shard']
  iterations_per_shard = elements_per_shard // shard_info['vector_lanes']
  first_return_tile = return_tile_of(first_yaml)
  b_return_tile = return_tile_of(b_yaml)
  second_return_tile = return_tile_of(second_yaml)

  shards = [kInput[k * elements_per_shard : (k + 1) * elements_per_shard]
            for k in range(shard_info['num_shards'])]
  partial_sum = [sum(shard) for shard in shards]
  partial_sq = [sum(v * v for v in shard) for shard in shards]
  # The first part returns sum | sq of its own shard.
  expected_return = [partial_sum[k] | partial_sq[k] for k in range(len(shards))]
  expected_total = {kSumReduceId: sum(partial_sum), kSqReduceId: sum(partial_sq)}
  expected_y = [v * expected_total[kSumReduceId] + expected_total[kSqReduceId]
                for v in kInput]
  expected_b_out = [a + b for a, b in zip(kAppBOutputBefore, kAppBInput)]

  first_factory = make_factory(kFirstPartYaml, first_yaml, iterations_per_shard)

  first_part = {cgra_id: Kernel(first_factory, {"arg0": base(cgra_id, kXOffset)}, cgra_id)
                for cgra_id in (kFirstCgra, kSecondCgra)}
  app_b = Kernel(make_factory(kAppBYaml, b_yaml, iterations_per_shard),
                 {"arg0": base(kFirstCgra, kAppBInOffset),
                  "arg1": base(kFirstCgra, kAppBOutOffset)}, kFirstCgra)

  th = TestHarness(MeshMultiCgraRTL, FlexibleFuRTL, FuList)
  th.elaborate()
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  th.apply(DefaultPassGroup())
  th.sim_reset()
  cpu = Cpu(th)

  # The CPU program starts here.

  # Shard 0 goes to CGRA 0 and shard 1 to CGRA 1. B's arrays go to CGRA 0.
  cpu.send(store_pkts(kFirstCgra, kXOffset, shards[0]) +
           store_pkts(kSecondCgra, kXOffset, shards[1]) +
           store_pkts(kFirstCgra, kAppBInOffset, kAppBInput) +
           store_pkts(kFirstCgra, kAppBOutOffset, kAppBOutputBefore))
  cpu.log("shards and B's arrays stored")

  # The reduce unit on CGRA 0 collects 2 partials for each of the 2 reductions.
  cpu.send(first_factory.makeGlobalReduceCountPkts(len(shards)))

  # Configures the first part on both CGRAs. Only CGRA 0 is launched now.
  cpu.send(first_part[kFirstCgra].config + first_part[kSecondCgra].config)
  cpu.send(first_part[kFirstCgra].launch)
  cpu.log("first part launched on CGRA 0")

  # The first part returns although CGRA 1 has not contributed its partial.
  cgra_0_first_return = cpu.wait_until(
      lambda: cpu.packets(CMD_COMPLETE, kFirstCgra, first_return_tile),
      "the return of the first part on CGRA 0")[0]
  cpu.log("first part returned on CGRA 0: " + str(cgra_0_first_return.data))
  assert cgra_0_first_return.data == expected_return[0]

  # CGRA 0 is free: application B runs on it while the totals are still
  # outstanding, and only then the first part goes to CGRA 1.
  cpu.send(clear(first_part[kFirstCgra]))
  cpu.send(app_b.config)
  cpu.send(start(app_b))
  b_launched_without_totals = not cpu.packets(CMD_GLOBAL_REDUCE_ADD_RESPONSE)
  cpu.log("application B launched on CGRA 0")
  cgra_1_launch_cycle = cpu.cycle
  cpu.send(first_part[kSecondCgra].launch)
  cpu.log("first part launched on CGRA 1")

  cpu.wait_until(
      lambda: cpu.packets(CMD_COMPLETE, kFirstCgra, b_return_tile),
      "the return of application B")
  cpu.log("application B returned")

  # The CPU holds the second part until it has both totals.
  total_of = {}
  def totals_arrived():
    for r in cpu.packets(CMD_GLOBAL_REDUCE_ADD_RESPONSE):
      total_of[r.reduce_id] = r.data
    return len(total_of) == len(expected_total)
  cpu.wait_until(totals_arrived, "the two totals")
  cpu.log("both totals at the CPU: " + str(sorted(total_of.items())))
  cgra_1_first_return = cpu.wait_until(
      lambda: cpu.packets(CMD_COMPLETE, kSecondCgra, first_return_tile),
      "the return of the first part on CGRA 1")[0]
  cpu.log("first part returned on CGRA 1: " + str(cgra_1_first_return.data))

  # Clears both CGRAs, then runs the second part on every shard with the totals.
  cpu.wait(kStoreDrainCycles)
  cpu.send(clear(app_b) + clear(first_part[kSecondCgra]))
  cpu.log("CGRA 0 and CGRA 1 cleared")
  second_factory = make_factory(kSecondPartYaml, second_yaml, iterations_per_shard)
  second_part = {
      cgra_id: Kernel(second_factory,
                      {"arg0": base(cgra_id, kXOffset),
                       "arg1": base(cgra_id, kYOffset),
                       "arg2": lanes_of(total_of[kSumReduceId]),
                       "arg3": lanes_of(total_of[kSqReduceId])},
                      cgra_id)
      for cgra_id in (kFirstCgra, kSecondCgra)}
  cpu.send(second_part[kFirstCgra].config + second_part[kSecondCgra].config)
  cpu.send(start(second_part[kFirstCgra]) + start(second_part[kSecondCgra]))
  cpu.log("second part launched on both CGRAs")
  for cgra_id in (kFirstCgra, kSecondCgra):
    cpu.wait_until(lambda: cpu.packets(CMD_COMPLETE, cgra_id, second_return_tile),
                   "the return of the second part on CGRA " + str(cgra_id))
  cpu.log("second part returned on both CGRAs")

  # The second part stores after it returns.
  cpu.wait(kStoreDrainCycles)
  y = [v for cgra_id in (kFirstCgra, kSecondCgra)
       for v in cpu.read_vectors(cgra_id, kYOffset, elements_per_shard)]
  b_out = cpu.read_vectors(kFirstCgra, kAppBOutOffset, len(kAppBInput))
  cpu.log("y and B's output read")

  # The events of the CPU program, then the packets it received.
  print()
  for cycle, event in sorted(cpu.events + [(r.cycle, "received %s from CGRA %d tile %d: %d (reduce id %d)" %
                                            (CMD_SYMBOL_DICT.get(r.cmd, r.cmd), r.src_cgra, r.src_tile, r.data, r.reduce_id))
                                           for r in cpu.received if r.cmd != CMD_LOAD_RESPONSE]):
    print("cycle %5d  %s" % (cycle, event))

  # CGRA 1's first part returns its own partials.
  assert cgra_1_first_return.data == expected_return[1]

  # Exactly one packet per reduction reaches the CPU, and it is the total.
  responses = cpu.packets(CMD_GLOBAL_REDUCE_ADD_RESPONSE) + \
              cpu.packets(CMD_GLOBAL_REDUCE_MUL_RESPONSE)
  assert sorted((r.reduce_id, r.data) for r in responses) == sorted(expected_total.items())
  assert all(r.cycle > cgra_1_launch_cycle for r in responses)

  # B was launched while no total existed, and its output is right.
  assert b_launched_without_totals
  assert b_out == expected_b_out

  assert y == expected_y

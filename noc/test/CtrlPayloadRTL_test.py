"""
==========================================================================
CtrlPayloadRTL_test.py
==========================================================================
Payload encoding for control-ring endpoints.
"""

from copy import deepcopy

import pytest
from pymtl3 import DefaultPassGroup, mk_bits
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..CtrlPayloadRTL import CtrlPayloadRTL, mk_ctrl_payload
from ...lib.cmd_type import *
from ...lib.messages import mk_ctrl, mk_data, mk_cgra_payload, mk_intra_cgra_pkt
from ...lib.opt_type import OPT_RET, OPT_RET_VOID


def packet_type(data_bits=32, addr_bits=7, tiles=16, columns=1, rows=1):
  Data = mk_data(data_bits, 1, 1)
  Ctrl = mk_ctrl(4, 2, 4, 4, 8)
  Payload = mk_cgra_payload(Data, mk_bits(addr_bits), Ctrl, mk_bits(5))
  return mk_intra_cgra_pkt(columns, rows, tiles, Payload)


def make_packet(Packet, cmd, sequence=0):
  Payload = Packet.get_field_type("payload")
  Ctrl = Payload.get_field_type("ctrl")
  Data = Payload.get_field_type("data")
  Addr = Payload.get_field_type("data_addr")
  ctrl = Ctrl(OPT_RET_VOID if sequence % 2 else OPT_RET,
              [4, 3, 2, 1], [sequence % 9, 2, 3, 4, 5, 6, 7, 8],
              [sequence % 3, 2, 1, 2, 1, 2, 1, 2], 3, 1,
              [1, 2, 3, 1], [7, 6, 5, 4], [3, 2, 1, 3], [4, 5, 6, 7],
              [1, 0, 1, 1], (sequence + 1) % 4)
  for name, Field in Ctrl.__bitstruct_fields__.items():
    if isinstance(Field, list):
      setattr(ctrl, name, [Type(value) for Type, value in zip(Field, getattr(ctrl, name))])
  value = (1 << (Data.get_field_type("payload").nbits - 1)) + sequence
  data = Data(value, 1, 1, 1)
  addr = Addr((1 << Addr.nbits) - 1 - sequence)
  payload = Payload(cmd, data, addr, ctrl, sequence % 32, (sequence // 4 + 2) % 4)
  return Packet(src=1, dst=2, src_cgra_id=1, dst_cgra_id=0,
                src_cgra_x=1, src_cgra_y=0, dst_cgra_x=0, dst_cgra_y=1,
                opaque=sequence, vc_id=sequence % 2, payload=payload)


def expected_packet(packet, has_reduce=False):
  expected = deepcopy(packet)
  Payload = type(packet.payload)
  Ctrl = Payload.get_field_type("ctrl")
  Data = Payload.get_field_type("data")
  cmd = int(packet.payload.cmd)
  if cmd in (CMD_CONFIG, CMD_LEAF_COUNTER_COMPLETE):
    expected.payload.data = Data()
    expected.payload.data_addr = Payload.get_field_type("data_addr")(0)
  elif has_reduce and cmd in (CMD_GLOBAL_REDUCE_ADD, CMD_GLOBAL_REDUCE_MUL):
    expected.payload.data_addr = Payload.get_field_type("data_addr")(0)
  else:
    expected.payload.ctrl = Ctrl(packet.payload.ctrl.operation)
    expected.payload.ctrl.routing_xbar_outport[0] = packet.payload.ctrl.routing_xbar_outport[0]
    expected.payload.ctrl.fu_xbar_outport[0] = packet.payload.ctrl.fu_xbar_outport[0]
  return expected


@pytest.mark.parametrize("data_bits,addr_bits,has_reduce,columns,rows", [
  (32, 7, False, 1, 1),
  (32, 7, True, 2, 2),
  (64, 40, False, 2, 2),
])
def test_payload_fields(data_bits, addr_bits, has_reduce, columns, rows, cmdline_opts):
  Packet = packet_type(data_bits, addr_bits, columns=columns, rows=rows)
  Packed = mk_ctrl_payload(Packet, has_reduce)
  dut = config_model_with_cmdline_opts(CtrlPayloadRTL(Packet, has_reduce), cmdline_opts, [])
  dut.apply(DefaultPassGroup())
  dut.sim_reset()
  # Every command keeps its address/data contract; CONFIG and completion
  # packets additionally exercise their distinct control-word representations.
  commands = [cmd for cmd in range(NUM_CMDS)
              if has_reduce or cmd not in (CMD_GLOBAL_REDUCE_ADD, CMD_GLOBAL_REDUCE_MUL)]
  commands += [CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR,
               CMD_CONFIG_PROLOGUE_FU_CROSSBAR, CMD_COMPLETE]
  previous = Packed()
  expected = None
  for sequence, cmd in enumerate(commands):
    packet = make_packet(Packet, cmd, sequence if sequence < len(commands) - 3 else 0)
    dut.recv_payload @= packet.payload
    dut.recv_packed @= previous
    dut.sim_eval_combinational()
    if expected is not None and dut.send_payload != expected.payload:
      pytest.fail(f"Command {int(expected.payload.cmd)} decoded as {dut.send_payload}; expected {expected.payload}")
    previous = deepcopy(dut.send_packed)
    expected = expected_packet(packet, has_reduce)
  dut.recv_packed @= previous
  dut.sim_eval_combinational()
  if dut.send_payload != expected.payload:
    pytest.fail(f"Final return payload differs: {dut.send_payload}")

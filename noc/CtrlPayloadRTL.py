"""
=========================================================================
CtrlPayloadRTL.py
=========================================================================
Shared combinational payload encoding for the control ring and PE queues.

CONFIG and leaf notifications carry a control word. Other commands carry
data, an address, and the opcode/prologue selectors. Vector reductions
additionally retain their full control word when present in the array.
"""

from pymtl3 import *
from ..lib.cmd_type import *


def mk_ctrl_data(PacketType):
  # Keeps parameter data, the return opcode, and the prologue input selectors.
  Payload = PacketType.get_field_type("payload")
  Ctrl = Payload.get_field_type("ctrl")
  return mk_bitstruct(f"RingData_{PacketType.__name__}", {
    "data": Payload.get_field_type("data"),
    "data_addr": Payload.get_field_type("data_addr"),
    "operation": Ctrl.get_field_type("operation"),
    "routing_sel": Ctrl.get_field_type("routing_xbar_outport")[0],
    "fu_sel": Ctrl.get_field_type("fu_xbar_outport")[0],
  })


def mk_ctrl_payload(PacketType, has_reduce=False):
  Payload = PacketType.get_field_type("payload")
  ctrl_bits = Payload.get_field_type("ctrl").nbits
  data_bits = Payload.get_field_type("data").nbits
  # Sizes the shared body at elaboration to fit the largest supported command.
  body_bits = max(ctrl_bits + (data_bits if has_reduce else 0),
                  mk_ctrl_data(PacketType).nbits)
  RingPayload = mk_bitstruct(f"RingPayload_{PacketType.__name__}_{body_bits}", {
    "cmd": Payload.get_field_type("cmd"),
    "ctrl_addr": Payload.get_field_type("ctrl_addr"),
    "body": mk_bits(body_bits),
  })
  return RingPayload


class CtrlPayloadRTL(Component):

  def construct(s, PacketType, has_reduce=False):
    Packed = mk_ctrl_payload(PacketType, has_reduce)
    Payload = PacketType.get_field_type("payload")
    Ctrl = Payload.get_field_type("ctrl")
    Data = Payload.get_field_type("data")
    CtrlData = mk_ctrl_data(PacketType)
    body_bits = Packed.get_field_type("body").nbits
    ctrl_bits = Ctrl.nbits
    data_bits = Data.nbits
    record_bits = CtrlData.nbits

    # Interfaces.
    # Both directions are combinational; callers connect val/rdy around the codec.
    s.recv_payload = InPort(Payload)
    s.send_packed = OutPort(Packed)
    s.recv_packed = InPort(Packed)
    s.send_payload = OutPort(Payload)

    # Combinational views for packing fields and slicing the shared body.
    s.ctrl_bits = Wire(ctrl_bits)
    s.value_bits = Wire(data_bits)
    s.data_record = Wire(CtrlData)
    s.data_bits = Wire(record_bits)
    s.decoded_data = Wire(CtrlData)
    s.reduce_body = Wire(body_bits)
    s.reduce_ctrl = Wire(ctrl_bits)
    s.reduce_data = Wire(data_bits)

    # Vector reduction requests carry both the control word and the result.
    # has_reduce is an elaboration parameter; the PE input FIFO leaves it disabled.
    if has_reduce:
      @update
      def reduce_fields():
        s.reduce_body @= zext(concat(s.ctrl_bits, s.value_bits), body_bits)
        s.reduce_ctrl @= s.recv_packed.body[data_bits:data_bits + ctrl_bits]
        s.reduce_data @= s.recv_packed.body[0:data_bits]
    else:
      s.reduce_body //= 0
      s.reduce_ctrl //= 0
      s.reduce_data //= 0

    @update
    def pack():
      # Packs a payload before it enters the control ring or the PE input FIFO.
      s.ctrl_bits @= s.recv_payload.ctrl
      s.value_bits @= s.recv_payload.data
      s.data_record.data @= s.recv_payload.data
      s.data_record.data_addr @= s.recv_payload.data_addr
      s.data_record.operation @= s.recv_payload.ctrl.operation
      s.data_record.routing_sel @= s.recv_payload.ctrl.routing_xbar_outport[0]
      s.data_record.fu_sel @= s.recv_payload.ctrl.fu_xbar_outport[0]
      s.data_bits @= s.data_record
      s.send_packed.cmd @= s.recv_payload.cmd
      s.send_packed.ctrl_addr @= s.recv_payload.ctrl_addr
      s.send_packed.body @= zext(s.data_bits, body_bits)
      # These commands use the body for a full control word instead of parameter data.
      if (s.recv_payload.cmd == CMD_CONFIG) | \
         (s.recv_payload.cmd == CMD_LEAF_COUNTER_COMPLETE):
        s.send_packed.body @= zext(s.ctrl_bits, body_bits)
      if has_reduce:
        if (s.recv_payload.cmd == CMD_GLOBAL_REDUCE_ADD) | \
           (s.recv_payload.cmd == CMD_GLOBAL_REDUCE_MUL):
          s.send_packed.body @= s.reduce_body

    @update
    def unpack():
      # Restores payload fields after leaving the control ring or the PE input FIFO.
      # Existing command handlers read these fields without storing another copy.
      s.decoded_data @= s.recv_packed.body[0:record_bits]
      # Fields omitted by the selected command format remain zero.
      s.send_payload @= Payload(0, 0, 0, 0, 0)
      s.send_payload.cmd @= s.recv_packed.cmd
      s.send_payload.ctrl_addr @= s.recv_packed.ctrl_addr
      s.send_payload.data @= s.decoded_data.data
      s.send_payload.data_addr @= s.decoded_data.data_addr
      s.send_payload.ctrl.operation @= s.decoded_data.operation
      s.send_payload.ctrl.routing_xbar_outport[0] @= s.decoded_data.routing_sel
      s.send_payload.ctrl.fu_xbar_outport[0] @= s.decoded_data.fu_sel
      if (s.recv_packed.cmd == CMD_CONFIG) | \
         (s.recv_packed.cmd == CMD_LEAF_COUNTER_COMPLETE):
        s.send_payload.ctrl @= s.recv_packed.body[0:ctrl_bits]
        s.send_payload.data @= Data()
        s.send_payload.data_addr @= 0
      if has_reduce:
        if (s.recv_packed.cmd == CMD_GLOBAL_REDUCE_ADD) | \
           (s.recv_packed.cmd == CMD_GLOBAL_REDUCE_MUL):
          s.send_payload.ctrl @= s.reduce_ctrl
          s.send_payload.data @= s.reduce_data
          s.send_payload.data_addr @= 0

  def line_trace(s):
    return f"{s.recv_payload} > {s.send_packed} | {s.recv_packed} > {s.send_payload}"

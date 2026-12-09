"""
==========================================================================
ConstQueueDynamicRTL.py
==========================================================================
Constant Queue with regs used for simulation.
If queue is full, will stop receiving new data.

Author : Yuqi Sun, Yanghui Ou
  Date : Jan 11, 2025; Dec 8, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.basic_rtl import RegisterFile
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL


class ConstQueueDynamicRTL(Component):

  def construct(s, DataType, const_mem_size):

    # Constants.
    # AddrType indexes [0, const_mem_size - 1]; WrCurType counts [0, const_mem_size]
    # so wr_cur == const_mem_size is distinguishable from wr_cur == 0.
    addr_nbits = max(1, clog2(const_mem_size))
    AddrType = mk_bits(addr_nbits)
    WrCurType = mk_bits(clog2(const_mem_size + 1))

    # Interfaces.
    s.send_const = SendIfcRTL(DataType)
    s.recv_const = RecvIfcRTL(DataType)
    s.ctrl_proceed = InPort(b1)
    s.clear = InPort(b1)

    # Components.
    s.reg_file = RegisterFile(DataType, const_mem_size, rd_ports = 1,
                              wr_ports = 1)

    # State registers.
    s.wr_cur = Wire(WrCurType)
    s.rd_cur = Wire(AddrType)
    # Latch for a consumption whose val/rdy handshake already completed but
    # whose ctrl_proceed has not yet pulsed. Without this, the queue advance
    # is lost when the reader asserts rdy one cycle but ctrl_proceed only
    # fires later (e.g., at an iteration boundary where some sub-module of
    # the tile delays ctrl_mem.send_ctrl.rdy).
    s.consume_pending = Wire(b1)

    # Combinational control wires (kept outside @update_ff to avoid BLKSEQ
    # and split across directional blocks to avoid false block-level cycles).
    s.not_full = Wire(b1)
    s.wr_en = Wire(b1)
    s.handshake_now = Wire(b1)
    s.consume_retire = Wire(b1)

    # Structural datapath connections.
    s.send_const.msg //= s.reg_file.rdata[0]
    s.reg_file.raddr[0] //= s.rd_cur
    s.reg_file.waddr[0] //= s.wr_cur[0:addr_nbits]
    s.reg_file.wdata[0] //= s.recv_const.msg
    s.reg_file.wen[0] //= s.wr_en
    s.recv_const.rdy //= s.not_full

    @update
    def up_wr_rdy():
      s.not_full @= s.wr_cur < WrCurType(const_mem_size)

    @update
    def up_wr_en():
      s.wr_en @= s.recv_const.val & s.not_full

    @update
    def up_send_val():
      s.send_const.val @= zext(s.rd_cur, WrCurType) < s.wr_cur

    @update
    def up_rd_ctrl():
      # Gate handshake on send_const.val so an empty queue (wr_cur == 0)
      # never latches consume_pending or advances rd_cur when a consumer
      # holds rdy high.
      s.handshake_now @= s.send_const.val & s.send_const.rdy
      s.consume_retire @= (s.consume_pending | s.handshake_now) & s.ctrl_proceed

    @update_ff
    def up_wr_cur():
      if s.reset | s.clear:
        s.wr_cur <<= WrCurType(0)
      elif s.wr_en:
        s.wr_cur <<= s.wr_cur + WrCurType(1)

    @update_ff
    def up_rd_cur():
      if s.reset | s.clear:
        s.rd_cur <<= AddrType(0)
        s.consume_pending <<= b1(0)
      elif s.consume_retire:
        if (zext(s.rd_cur, WrCurType) + WrCurType(1)) < s.wr_cur:
          s.rd_cur <<= s.rd_cur + AddrType(1)
        else:
          s.rd_cur <<= AddrType(0)
        s.consume_pending <<= b1(0)
      else:
        s.consume_pending <<= s.consume_pending | s.handshake_now

  def line_trace(s, verbosity = 0):
    if verbosity == 0:
      const_mem_str = "|".join([str(data) for data in s.reg_file.regs])
      return f'const_mem_str: {const_mem_str}'
    else:
      return s.verbose_trace(verbosity = verbosity)

  def verbose_trace(s, verbosity = 1):
    from py_markdown_table.markdown_table import markdown_table
    reg_list = []
    for addr, data in enumerate(s.reg_file.regs):
      reg_dict = {
        'addr': addr,
        'payload': data.payload,
        'predicate': data.predicate,
        'wr_cur': '<-' if addr == s.wr_cur else '',
        'rd_cur': '<-' if addr == s.rd_cur else ''
      }
      reg_list.append(reg_dict)
    res_md = markdown_table(reg_list).set_params(quote = False).get_markdown()
    return (f"wr_cur: {s.wr_cur}, rd_cur: {s.rd_cur}, send_const.val: {s.send_const.val}, send_const.rdy: {s.send_const.rdy}, send_const.msg: {s.send_const.msg}, ctrl_proceed: {s.ctrl_proceed}"
            f"{res_md}")


"""
==========================================================================
RegisterBankRTL.py
==========================================================================
Register bank between routing crossbar and FU in CGRA tile. It can be
initialized/modeled/parameterized as multiple instances. Each one contains
multiple registers that can be indexed/picked for read/write. Each has
one write port (from routing crossbar, fu crossbar, or const) and two
read ports (one towards FU, one towards routing crossbar).

Terminology: a "ctrl step" is one dynamic execution of one ctrl word;
it spans one or more cycles and completes on the `inport_ctrl_proceed`
pulse (when all of the tile's consumers have been served).

Each register entry tracks whether it holds an unconsumed token
(https://github.com/tancheng/VectorCGRA/issues/321). Token discipline
applies to "armed" registers, i.e., registers that have been written at
least once since reset; a never-written register keeps the legacy
behavior of always asserting `val` on a configured read, acting as a
default-token source, which existing kernels rely on for liveness (e.g.,
tiles consuming data from their own register cluster that nothing
writes). For an armed register:
- The token bit is set when a token is written.
- A read only asserts `val` while the entry holds an unconsumed token.
- The token is consumed (cleared) when its last reading ctrl step
  completes. `read_reg_retain` keeps it live for a later reading step;
  its default zero preserves single-use token behavior. Completion is
  signaled via `inport_ctrl_proceed` (the same per-step signal the const
  queue advances on). Within a ctrl step, reads are repeatable: FUs may
  accept the operand several times (e.g., vector-factor replays) or
  merely snoop it without a val/rdy handshake (e.g., VectorAllReduceRTL's
  base operand), and for read_reg_towards=BOTH the tile only lets the
  step complete once both the FU and the routing-crossbar paths have
  been served.
- A write targeting a register that still holds an unconsumed token is
  backpressured (via `outport_wr_rdy`), so an earlier token can never
  be silently overwritten.
- A write whose target is being read by its own ctrl step
  (same-register read-modify-write, e.g. an accumulator, or
  `NOT $0 -> $0, SOUTH` under backpressure, see issues #281/#286)
  cannot land mid-step without corrupting the in-flight read, and
  cannot be backpressured either without deadlocking (the step only
  completes once the write is delivered). Such a write is instead
  accepted into a one-entry write skid buffer, and committed into the
  register file at the step boundary -- or written through directly on
  the `inport_ctrl_proceed` pulse, so an accumulator still runs at full
  rate. While the skid buffer is occupied, `outport_wr_rdy` rejects all
  new writes so a direct write can never collide with a skid commit on
  the single RegisterFile write port.

Author : Cheng Tan, Yanghui Ou
  Date : Feb 6, 2025; Dec 8, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.basic_rtl import RegisterFile
from pymtl3.stdlib.stream.ifcs import SendIfcRTL
from ...lib.util.common import (
  READ_TOWARDS_FU,
  READ_TOWARDS_ROUTING_XBAR,
  READ_TOWARDS_BOTH,
)


class RegisterBankRTL(Component):

  def construct(s, DataType, CtrlType, reg_bank_id, num_registers = 4):

    # Constants.
    AddrType = mk_bits(max(1, clog2(num_registers)))
    s.reg_bank_id = reg_bank_id

    # Interfaces.
    s.inport_opt = InPort(CtrlType)
    s.send_data_to_fu = SendIfcRTL(DataType)
    s.send_data_to_xbar = SendIfcRTL(DataType)
    s.inport_wdata = [InPort(DataType) for _ in range(3)]
    s.inport_valid = [InPort(b1) for _ in range(3)]
    s.inport_ctrl_proceed = InPort(b1)
    s.outport_wr_rdy = OutPort(b1)
    s.clear = InPort(b1)

    # Components.
    s.reg_file = RegisterFile(DataType, num_registers, rd_ports = 1,
                              wr_ports = 1)

    # State registers: per-entry token valid/armed bits and 1-entry write skid.
    s.token_valid = Wire(num_registers)
    s.armed = Wire(num_registers)
    s.skid_valid = Wire(b1)
    s.skid_data = Wire(DataType)
    s.skid_idx = Wire(AddrType)

    # Combinational status/control wires (split by direction so forward read
    # outputs and registered-state wr_rdy have zero dependency on
    # inport_ctrl_proceed, preventing combinational loops).
    s.read_towards_fu = Wire(b1)
    s.read_towards_xbar = Wire(b1)
    s.wr_target_holds_token = Wire(b1)
    s.wr_target_being_read = Wire(b1)
    s.skid_commit = Wire(b1)
    s.wr_en = Wire(b1)
    s.skid_park = Wire(b1)
    s.wr_sel_data = Wire(DataType)
    s.token_set_mask = Wire(num_registers)
    s.token_clear_mask = Wire(num_registers)

    # Structural read-address connection.
    s.reg_file.raddr[0] //= s.inport_opt.read_reg_idx[reg_bank_id]

    #---------------------------------------------------------------------
    # Forward read path (depends only on registered state + inport_opt)
    #---------------------------------------------------------------------

    @update
    def up_read_path():
      read_towards = s.inport_opt.read_reg_towards[reg_bank_id]
      rd_idx = s.inport_opt.read_reg_idx[reg_bank_id]
      s.read_towards_fu @= (read_towards == READ_TOWARDS_FU) | \
                           (read_towards == READ_TOWARDS_BOTH)
      s.read_towards_xbar @= (read_towards == READ_TOWARDS_ROUTING_XBAR) | \
                             (read_towards == READ_TOWARDS_BOTH)

      rd_has_token = s.token_valid[rd_idx] | ~s.armed[rd_idx]
      s.send_data_to_fu.val @= ~s.reset & s.read_towards_fu & rd_has_token
      s.send_data_to_xbar.val @= ~s.reset & s.read_towards_xbar & rd_has_token

      if read_towards > 0:
        s.send_data_to_fu.msg @= s.reg_file.rdata[0]
        s.send_data_to_xbar.msg @= s.reg_file.rdata[0]
      else:
        s.send_data_to_fu.msg @= DataType()
        s.send_data_to_xbar.msg @= DataType()

    #---------------------------------------------------------------------
    # Write readiness (depends only on registered state + inport_opt)
    #---------------------------------------------------------------------

    @update
    def up_wr_rdy():
      read_towards = s.inport_opt.read_reg_towards[reg_bank_id]
      rd_active = (read_towards == READ_TOWARDS_FU) | \
                  (read_towards == READ_TOWARDS_ROUTING_XBAR) | \
                  (read_towards == READ_TOWARDS_BOTH)
      wr_idx = s.inport_opt.write_reg_idx[reg_bank_id]

      s.wr_target_holds_token @= s.token_valid[wr_idx]
      s.wr_target_being_read @= rd_active & \
                                (s.inport_opt.read_reg_idx[reg_bank_id] == wr_idx)

      # Reject all writes while the skid buffer is occupied so a direct write
      # can never collide with a committing skid entry on the single write port.
      # All inputs are registered state or ctrl-word fields (never
      # inport_ctrl_proceed), so wr_rdy cannot close a combinational loop.
      s.outport_wr_rdy @= ~s.skid_valid & \
                          (~s.wr_target_holds_token | s.wr_target_being_read)

    #---------------------------------------------------------------------
    # Write / skid / token-mask sinks (feed only @update_ff and RF write)
    #---------------------------------------------------------------------

    @update
    def up_skid_commit():
      read_towards = s.inport_opt.read_reg_towards[reg_bank_id]
      rd_active = (read_towards == READ_TOWARDS_FU) | \
                  (read_towards == READ_TOWARDS_ROUTING_XBAR) | \
                  (read_towards == READ_TOWARDS_BOTH)
      skid_target_being_read = rd_active & \
                               (s.inport_opt.read_reg_idx[reg_bank_id] == s.skid_idx)
      skid_target_holds_token = s.token_valid[s.skid_idx]

      s.skid_commit @= s.skid_valid & \
          ((skid_target_being_read & s.inport_ctrl_proceed) | \
           (~skid_target_being_read & ~skid_target_holds_token))

    @update
    def up_write_ctrl():
      s.reg_file.waddr[0] @= AddrType(0)
      s.reg_file.wdata[0] @= DataType()
      s.reg_file.wen[0] @= b1(0)
      s.wr_en @= b1(0)
      s.skid_park @= b1(0)
      s.wr_sel_data @= DataType()

      write_reg_from = s.inport_opt.write_reg_from[reg_bank_id]
      if ~s.reset & (write_reg_from > 0):
        s.wr_sel_data @= s.inport_wdata[write_reg_from - 1]
        if s.inport_valid[write_reg_from - 1] & s.outport_wr_rdy:
          if (~s.wr_target_holds_token & ~s.wr_target_being_read) | \
             (s.wr_target_being_read & s.inport_ctrl_proceed):
            s.wr_en @= b1(1)
          else:
            s.skid_park @= b1(1)

      # skid_commit and wr_en are mutually exclusive (outport_wr_rdy is 0
      # whenever skid_valid is 1).
      if s.skid_commit:
        s.reg_file.waddr[0] @= s.skid_idx
        s.reg_file.wdata[0] @= s.skid_data
        s.reg_file.wen[0] @= b1(1)
      elif s.wr_en:
        s.reg_file.waddr[0] @= s.inport_opt.write_reg_idx[reg_bank_id]
        s.reg_file.wdata[0] @= s.wr_sel_data
        s.reg_file.wen[0] @= b1(1)

    @update
    def up_token_masks():
      for r in range(num_registers):
        s.token_set_mask[r] @= \
            (s.wr_en & (s.inport_opt.write_reg_idx[reg_bank_id] == AddrType(r))) | \
            (s.skid_commit & (s.skid_idx == AddrType(r)))
        s.token_clear_mask[r] @= \
            s.inport_ctrl_proceed & \
            (s.read_towards_fu | s.read_towards_xbar) & \
            (s.inport_opt.read_reg_idx[reg_bank_id] == AddrType(r)) & \
            ~s.inport_opt.read_reg_retain[reg_bank_id] & \
            s.token_valid[r]

    @update_ff
    def up_state_ff():
      if s.reset | s.clear:
        s.token_valid <<= 0
        s.armed <<= 0
        s.skid_valid <<= b1(0)
      else:
        s.token_valid <<= (s.token_valid & ~s.token_clear_mask) | \
                          s.token_set_mask
        s.armed <<= s.armed | s.token_set_mask

        if s.skid_park:
          s.skid_valid <<= b1(1)
          s.skid_data <<= s.wr_sel_data
          s.skid_idx <<= s.inport_opt.write_reg_idx[reg_bank_id]
        elif s.skid_commit:
          s.skid_valid <<= b1(0)

  def line_trace(s):
    inport_opt_str = "inport_opt: " + str(s.inport_opt)
    inport_wdata_str = "inport_wdata: " + str(s.inport_wdata)
    content_str = "content: " + "|".join([str(data) for data in s.reg_file.regs])
    token_str = "token_valid: " + str(s.token_valid) + ", armed: " + str(s.armed) + \
                ", skid: " + (f"reg[{int(s.skid_idx)}]={s.skid_data}" if s.skid_valid else "-")
    send_data_to_fu_str = "send_data_to_fu: " + str(s.send_data_to_fu.msg)
    return f'reg_bank_id: {s.reg_bank_id} || {inport_wdata_str} || {inport_opt_str} || [{content_str}] || [{token_str}] || {send_data_to_fu_str}'

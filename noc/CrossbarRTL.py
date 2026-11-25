"""
=========================================================================
CrossbarSeparate.py
=========================================================================
Data-driven crossbar. Valid data is sent out only when all the input
channels have pending data.

Author : Cheng Tan
  Date : Nov 29, 2024
"""

from pymtl3 import *
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.opt_type import *
from ..lib.util.common import *
from ..lib.util.data_struct_attr import *

class CrossbarRTL(Component):

  def construct(s,
                DataType,
                CtrlType,
                num_inports = 5,
                num_outports = 5,
                num_cgras = 4,
                num_tiles = 4,
                ctrl_mem_size = 6,
                outport_towards_local_base_id = 4):

    PredicateType = DataType.get_field_type(kAttrPredicate)
    InType = mk_bits(clog2(num_inports + 1))
    num_index = num_inports if num_inports != 1 else 2
    NumInportType = mk_bits(clog2(num_index))
    PrologueCountType = mk_bits(clog2(PROLOGUE_MAX_COUNT + 1))
    CtrlAddrType = mk_bits(clog2(ctrl_mem_size))

    # Interface
    s.recv_opt = RecvIfcRTL(CtrlType)
    s.recv_data = [RecvIfcRTL(DataType) for _ in range(num_inports)]
    s.recv_data_msg = [Wire(DataType) for _ in range(num_inports)]
    s.recv_data_val = [Wire(b1) for _ in range(num_inports)]
    for i in range(num_inports):
      s.recv_data_msg[i] //= s.recv_data[i].msg
      s.recv_data_val[i] //= s.recv_data[i].val

    s.crossbar_outport = [InPort(InType) for _ in range(num_outports)]
    s.send_data = [SendIfcRTL(DataType) for _ in range(num_outports)]

    s.in_dir = [Wire(InType) for _ in range(num_outports)]
    s.in_dir_local = [Wire(NumInportType) for _ in range(num_outports)]
    s.send_rdy_or_during_prologue_vector = Wire(num_outports)
    s.recv_valid_excluding_prologue_vector = Wire(num_outports)
    s.recv_required_vector = Wire(num_inports)
    s.send_required_vector = Wire(num_outports)

    s.cgra_id = InPort(mk_bits(max(1, clog2(num_cgras))))
    s.tile_id = InPort(mk_bits(clog2(num_tiles + 1)))
    s.crossbar_id = InPort(b1)
    s.compute_done = InPort(b1)

    s.ctrl_addr_inport = InPort(CtrlAddrType)

    s.clear = InPort(b1)

    # ---------------------------------------------------------------
    # Multicast send-accepted tracking register.
    # ---------------------------------------------------------------
    # When multicasting, the crossbar asserts val on all target outputs
    # simultaneously. Some outputs may accept (rdy=1) before others.
    # Without tracking, the crossbar would retry ALL outputs next cycle,
    # causing duplicates on already-accepted outputs.
    #
    # `send_accepted` is a per-output-port register that records which
    # outputs have already accepted the current multicast data. On each
    # cycle, for outputs where val=1 and rdy=1, we set the corresponding
    # bit. Val is only asserted for outputs that haven't accepted yet.
    # Once all required outputs have accepted, the input is dequeued and
    # `send_accepted` is cleared.
    #
    # This approach keeps val independent of rdy (no val-depends-on-rdy
    # violation), because send_accepted is a registered (flopped) value.
    s.send_accepted = Wire(num_outports)
    s.send_accepted_next = Wire(num_outports)
    # Whether all required multicast outputs have been committed (either
    # accepted in a previous cycle via send_accepted, or being accepted
    # in the current cycle via send_rdy_or_during_prologue_vector).
    s.all_send_accepted = Wire(b1)

    # Prologue-related wires and registers, which are used to indicate
    # whether the prologue steps have already been satisfied.
    s.during_prologue_allowing_vector = Wire(num_outports)
    s.recv_valid_or_during_prologue_allowing_vector = Wire(num_outports)
    s.prologue_counter = [[Wire(PrologueCountType) for _ in range(num_inports)] for _ in range(ctrl_mem_size)]
    s.prologue_current = [Wire(PrologueCountType) for _ in range(num_inports)]
    s.prologue_next = [Wire(PrologueCountType) for _ in range(num_inports)]
    s.prologue_active = Wire(num_inports)
    s.prologue_write = Wire(num_inports)
    s.prologue_count_inport = [[InPort(PrologueCountType) for _ in range(num_inports)] for _ in range(ctrl_mem_size)]
    # Wiki of "Workaround for sv2v Flattening Multi-dimensional Arrays into One-dimensional Vectors"
    # https://github.com/tancheng/VectorCGRA/wiki/Workaround-for-sv2v-Flattening-Multi%E2%80%90dimensional-Arrays-into-One%E2%80%90dimensional-Vectors
    s.prologue_count_wire = [[Wire(PrologueCountType) for _ in range(num_inports)] for _ in range(ctrl_mem_size)]

    for addr in range(ctrl_mem_size):
      for i in range(num_inports):
        s.prologue_count_inport[addr][i] //= s.prologue_count_wire[addr][i]

    # Routing logic
    @update
    def update_signal():
      for i in range(num_inports):
        s.recv_data[i].rdy @= 0
      for i in range(num_outports):
        s.send_data[i].val @= 0
        s.send_data[i].msg @= DataType()
      s.recv_opt.rdy @= 0
      s.all_send_accepted @= 0

      if s.recv_opt.val & (s.recv_opt.msg.operation != OPT_START):

        # Determine whether all required outputs have been satisfied,
        # either accepted in a previous cycle (send_accepted) or being
        # accepted right now (send_rdy_or_during_prologue_vector). This is
        # used for input
        # dequeue and recv_opt.rdy.
        s.all_send_accepted @= 1
        for i in range(num_outports):
          if s.send_required_vector[i] & ~s.send_accepted[i] & \
             ~s.send_rdy_or_during_prologue_vector[i]:
            s.all_send_accepted @= 0

        for i in range(num_inports):
          # Use recv_valid_or_during_prologue_allowing_vector for the gate so
          # that prologued inputs (which may or may not have data) do
          # not prevent non-prologued data from flowing.  The separate
          # recv_required_vector (which excludes prologued inputs)
          # ensures we never actually dequeue data from a prologued
          # input channel.
          s.recv_data[i].rdy @= reduce_and(s.recv_valid_or_during_prologue_allowing_vector) & \
                                s.all_send_accepted & \
                                s.recv_required_vector[i]

        for i in range(num_outports):
          # Only assert val for outputs that are required AND have NOT
          # yet accepted in a previous cycle.  This prevents duplicate
          # delivery without making val depend on rdy (send_accepted is
          # a register, so this is purely val-depends-on-registered-state).
          #
          # Uses recv_valid_or_during_prologue_allowing_vector as the gate so
          # that prologued inputs (bypassed) do not suppress sends on
          # non-prologued outputs.  send_required_vector already
          # excludes prologued outputs, so they will never assert val.
          s.send_data[i].val @= reduce_and(s.recv_valid_or_during_prologue_allowing_vector) & \
                                s.send_required_vector[i] & \
                                ~s.send_accepted[i]
          if reduce_and(s.recv_valid_or_during_prologue_allowing_vector) & \
             s.send_required_vector[i] & \
             ~s.send_accepted[i]:
            s.send_data[i].msg.payload @= s.recv_data_msg[s.in_dir_local[i]].payload
            s.send_data[i].msg.predicate @= s.recv_data_msg[s.in_dir_local[i]].predicate

        s.recv_opt.rdy @= s.all_send_accepted & \
                          reduce_and(s.recv_valid_or_during_prologue_allowing_vector)

    @update_ff
    def update_prologue_counter():
      if s.reset | s.clear:
        for addr in range(ctrl_mem_size):
          for i in range(num_inports):
            s.prologue_counter[addr][i] <<= 0
        s.send_accepted <<= 0
      else:
        for addr in range(ctrl_mem_size):
          for i in range(num_inports):
            if (addr == s.ctrl_addr_inport) & s.prologue_write[i]:
              s.prologue_counter[addr][i] <<= s.prologue_next[i]
        s.send_accepted <<= s.send_accepted_next

    @update
    def read_prologue():
      # Share the current slot's comparison and increment across all outputs.
      for i in range(num_inports):
        s.prologue_current[i] @= s.prologue_counter[s.ctrl_addr_inport][i]
        s.prologue_active[i] @= s.prologue_current[i] < s.prologue_count_wire[s.ctrl_addr_inport][i]
        s.prologue_next[i] @= s.prologue_current[i] + PrologueCountType(1)

    @update
    def update_prologue_write():
      # Multicast references increment an input only once per completed step.
      # Keep write addresses static to avoid the dynamic-write issue in Yosys (#148).
      for i in range(num_inports):
        referenced = b1(0)
        for j in range(num_outports):
          referenced = referenced | ((s.in_dir[j] > 0) & (s.in_dir_local[j] == i))
        s.prologue_write[i] @= s.recv_opt.rdy & referenced & s.prologue_active[i]

    @update
    def update_send_accepted_next():
      # By default, hold the current value.
      s.send_accepted_next @= s.send_accepted

      if s.recv_opt.val & (s.recv_opt.msg.operation != OPT_START):
        # For each output that is required and not yet accepted:
        # if it accepts this cycle (val=1 & rdy=1), mark it.
        # Note: val is only asserted for ~send_accepted outputs (see
        # update_signal), so send_data[i].val & send_data[i].rdy implies
        # the output just accepted.
        for i in range(num_outports):
          if s.send_required_vector[i] & ~s.send_accepted[i] & s.send_data[i].rdy & s.send_data[i].val:
            s.send_accepted_next[i] @= 1

        # When the input is dequeued (recv_opt.rdy=1), the multicast is
        # complete -- clear send_accepted for the next transaction.
        if s.recv_opt.rdy:
          s.send_accepted_next @= 0
      else:
        # Not active (OPT_START or opt not valid) -- clear.
        s.send_accepted_next @= 0

    @update
    def update_prologue_allowing_vector():
      s.during_prologue_allowing_vector @= 0
      for i in range(num_outports):
        if s.in_dir[i] > 0:
          # Records whether the prologue steps have already been satisfied.
          s.during_prologue_allowing_vector[i] @= s.prologue_active[s.in_dir_local[i]]
        else:
          s.during_prologue_allowing_vector[i] @= 0

    @update
    def update_prologue_or_valid_vector():
      s.recv_valid_or_during_prologue_allowing_vector @= 0
      for i in range(num_outports):
        s.recv_valid_or_during_prologue_allowing_vector[i] @= \
            s.recv_valid_excluding_prologue_vector[i] | \
            s.during_prologue_allowing_vector[i]

    @update
    def update_in_dir_vector():

      for i in range(num_outports):
        s.in_dir[i] @= 0
        s.in_dir_local[i] @= 0

      for i in range(num_outports):
        s.in_dir[i] @= s.crossbar_outport[i]
        if s.in_dir[i] > 0:
          s.in_dir_local[i] @= trunc(s.in_dir[i] - 1, NumInportType)

    @update
    def update_rdy_vector():
      s.send_rdy_or_during_prologue_vector @= 0
      for i in range(num_outports):
        # The `outport_towards_local_base_id` indicates the number of outports that go to other tiles.
        # Specifically, if the compute already done, we shouldn't care the ones
        # (i.e., i >= outport_towards_local_base_id) go to the FU's inports. In other words, we skip
        # the rdy checking on the FU's inports (connecting from crossbar_outport) if
        # the compute is already completed.
        if (s.in_dir[i] > 0) & \
           (~s.compute_done | (i < outport_towards_local_base_id)):
          # When prologue is active for this output's input, don't
          # require the downstream channel to be ready -- we won't be
          # sending any data through it during prologue anyway.
          s.send_rdy_or_during_prologue_vector[i] @= \
              s.send_data[i].rdy | \
              s.during_prologue_allowing_vector[i]
        else:
          s.send_rdy_or_during_prologue_vector[i] @= 1

    @update
    def update_valid_vector():
      s.recv_valid_excluding_prologue_vector @= 0
      for i in range(num_outports):
        if s.in_dir[i] > 0:
          # When prologue is active for this output's input, treat the
          # input as not-valid even if data is physically present in the
          # channel.  This prevents the crossbar from asserting
          # send_data.val (and therefore potentially blocking on a full
          # downstream channel) during prologue steps.  Without this
          # masking, stale data that happens to sit in a channel can
          # trick the crossbar into attempting a send, and if the
          # destination channel is full the all-or-nothing semantics
          # cause a deadlock.
          s.recv_valid_excluding_prologue_vector[i] @= \
              s.recv_data_val[s.in_dir_local[i]] & \
              ~s.during_prologue_allowing_vector[i]
        else:
          s.recv_valid_excluding_prologue_vector[i] @= 1

    @update
    def update_recv_required_vector():
      for i in range(num_inports):
        s.recv_required_vector[i] @= 0

      for i in range(num_outports):
        # The master branch uses the assignment below. It can overwrite a
        # previous requirement when multiple outputs multicast the same input:
        # if s.in_dir[i] > 0:
        #   s.recv_required_vector[s.in_dir_local[i]] @= \
        #       ~s.during_prologue_allowing_vector[i]
        #
        # Keep OR-style accumulation: only set a shared input when at least
        # one mapped output actually requires it outside prologue.
        # An input is required only when it feeds an output that is not
        # being bypassed by prologue.  This matches the send_required
        # masking above so that prologued inputs are not consumed.
        if (s.in_dir[i] > 0) & ~s.during_prologue_allowing_vector[i]:
          s.recv_required_vector[s.in_dir_local[i]] @= 1

    @update
    def update_send_required_vector():

      for i in range(num_outports):
        s.send_required_vector[i] @= 0

      for i in range(num_outports):
        # An output is required only when it has a mapped input AND
        # that input is NOT being bypassed by the prologue mechanism.
        # During prologue, the crossbar must not attempt to send data
        # on outputs fed by prologued inputs; otherwise a full
        # downstream channel would block the entire crossbar.
        if (s.in_dir[i] > 0) & ~s.during_prologue_allowing_vector[i]:
          s.send_required_vector[i] @= 1


  # Line trace
  def line_trace(s):
    recv_str = "|".join([str(x.msg) for x in s.recv_data])
    out_str  = "|".join([str(x.msg) for x in s.send_data])
    return f"{recv_str} [{s.recv_opt.msg}] {out_str}"

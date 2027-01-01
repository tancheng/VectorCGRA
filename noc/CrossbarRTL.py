"""
==========================================================================
CrossbarRTL.py
==========================================================================
Data-driven multicast barrier crossbar with per-slot prologue tracking.

Valid data is transferred when all required non-prologued inputs for the
current control step are valid. Multicast outputs may accept on different
cycles via a registered `send_accepted` scoreboard (keeping `send.val`
strictly independent of `send.rdy`).

Organized into one submodule and three clean planes:
  - Submodule: `PrologueTrackerRTL` (per-slot/per-input prologue counters)
  - Plane 1  : Source-index decode and O(num_outports) requirement masks
  - Plane 2A : Output issue (`send_data.val`/`.msg`, no `send.rdy` path)
  - Plane 2B : Barrier completion, backpressure, and next scoreboard
  - Plane 3  : Registered multicast `send_accepted` scoreboard

Author : Cheng Tan, Yanghui Ou
  Date : Nov 29, 2024; Dec 25, 2026
"""

from pymtl3 import *
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.opt_type import OPT_START
from ..lib.util.common import PROLOGUE_MAX_COUNT
from .PrologueTrackerRTL import PrologueTrackerRTL

#-------------------------------------------------------------------------
# CrossbarRTL
#-------------------------------------------------------------------------

class CrossbarRTL( Component ):

  def construct( s,
                 DataType,
                 CtrlType,
                 num_inports                   = 5,
                 num_outports                  = 5,
                 num_cgras                     = 4,
                 num_tiles                     = 4,
                 ctrl_mem_size                 = 6,
                 outport_towards_local_base_id = 4 ):

    # Local parameters

    InType            = mk_bits( clog2( num_inports + 1 ) )
    num_index         = num_inports if num_inports != 1 else 2
    NumInportType     = mk_bits( clog2( num_index ) )
    PrologueCountType = mk_bits( clog2( PROLOGUE_MAX_COUNT + 1 ) )
    CtrlAddrType      = mk_bits( max( 1, clog2( ctrl_mem_size ) ) )
    InMaskType        = mk_bits( num_inports )
    OutMaskType       = mk_bits( num_outports )
    ZERO_IDX          = NumInportType(0)
    B1_0              = b1(0)
    B1_1              = b1(1)

    # Interface

    s.recv_opt         = RecvIfcRTL( CtrlType )
    s.recv_data        = [ RecvIfcRTL( DataType )
                           for _ in range( num_inports ) ]
    s.send_data        = [ SendIfcRTL( DataType )
                           for _ in range( num_outports ) ]
    s.crossbar_outport = [ InPort( InType )
                           for _ in range( num_outports ) ]

    s.cgra_id          = InPort( mk_bits( max( 1, clog2( num_cgras ) ) ) )
    s.tile_id          = InPort( mk_bits( clog2( num_tiles + 1 ) ) )
    s.crossbar_id      = InPort( b1 )
    s.compute_done     = InPort( b1 )
    s.ctrl_addr_inport = InPort( CtrlAddrType )
    s.clear            = InPort( b1 )

    s.prologue_count_inport = [
      [ InPort( PrologueCountType ) for _ in range( num_inports ) ]
      for _ in range( ctrl_mem_size )
    ]

    #---------------------------------------------------------------------
    # Submodule: per-slot, per-input prologue counter table
    #---------------------------------------------------------------------
    # Buffer the 2D `prologue_count_inport` array through wires once here
    # for sv2v multi-dimensional port flattening, then pass only the
    # active slot's 1D limit row into `PrologueTrackerRTL`.

    s.prologue_count_wire = [
      [ Wire( PrologueCountType ) for _ in range( num_inports ) ]
      for _ in range( ctrl_mem_size )
    ]
    for addr in range( ctrl_mem_size ):
      for i in range( num_inports ):
        s.prologue_count_wire[addr][i] //= s.prologue_count_inport[addr][i]

    s.prologue = PrologueTrackerRTL(
      num_slots    = ctrl_mem_size,
      num_channels = num_inports,
      max_count    = PROLOGUE_MAX_COUNT,
    )

    s.prologue.slot_addr //= s.ctrl_addr_inport
    s.prologue.clear     //= s.clear

    #---------------------------------------------------------------------
    # Internal signals
    #---------------------------------------------------------------------
    # Mirror recv_data fields onto Wire arrays so dynamic `out_src[j]`
    # indexing translates cleanly to SystemVerilog.

    s.recv_data_msg = [ Wire( DataType ) for _ in range( num_inports ) ]
    s.recv_data_val = [ Wire( b1 )       for _ in range( num_inports ) ]
    for i in range( num_inports ):
      s.recv_data_msg[i] //= s.recv_data[i].msg
      s.recv_data_val[i] //= s.recv_data[i].val

    # Constant zero-data wire avoids per-cycle DataType() allocations.
    s.zero_data = Wire( DataType )
    s.zero_data //= DataType()

    # Plane 1 decoded routing & requirement masks
    s.out_src = [ Wire( NumInportType ) for _ in range( num_outports ) ]
    s.out_req = Wire( OutMaskType )
    s.in_ref  = Wire( InMaskType )
    s.in_req  = Wire( InMaskType )

    # Plane 2A/2B handshake & barrier status
    s.opt_active    = Wire( b1 )
    s.all_in_val    = Wire( b1 )
    s.all_send_done = Wire( b1 )

    # Plane 3 multicast send-accepted scoreboard (registered so send.val
    # never depends combinationally on send.rdy)
    s.send_accepted      = Wire( OutMaskType )
    s.send_accepted_next = Wire( OutMaskType )

    #---------------------------------------------------------------------
    # Plane 1: Source-index decode, active-slot limits, and route masks
    #---------------------------------------------------------------------

    @update
    def up_src_decode():
      for j in range( num_outports ):
        if s.crossbar_outport[j] > 0:
          s.out_src[j] @= trunc( s.crossbar_outport[j] - 1, NumInportType )
        else:
          s.out_src[j] @= ZERO_IDX

      for i in range( num_inports ):
        s.prologue.slot_limit[i] @= (
          s.prologue_count_wire[s.ctrl_addr_inport][i]
        )

    @update
    def up_route_masks():
      s.in_ref @= 0
      s.in_req @= 0
      for j in range( num_outports ):
        if s.crossbar_outport[j] > 0:
          s.in_ref[s.out_src[j]] @= 1
          if ~s.prologue.active[s.out_src[j]]:
            s.out_req[j]           @= 1
            s.in_req[s.out_src[j]] @= 1
          else:
            s.out_req[j]           @= 0
        else:
          s.out_req[j] @= 0

    #---------------------------------------------------------------------
    # Plane 2A: Output issue (val-only; strictly independent of send.rdy)
    #---------------------------------------------------------------------

    @update
    def up_send_issue():
      active = s.recv_opt.val & ( s.recv_opt.msg.operation != OPT_START )
      s.opt_active @= active

      all_val = B1_1
      for j in range( num_outports ):
        if s.out_req[j] & ~s.recv_data_val[s.out_src[j]]:
          all_val = B1_0
      s.all_in_val @= all_val

      for j in range( num_outports ):
        s.send_data[j].val @= 0
        s.send_data[j].msg @= s.zero_data
        if active & all_val & s.out_req[j] & ~s.send_accepted[j]:
          s.send_data[j].val           @= 1
          s.send_data[j].msg.payload   @= (
            s.recv_data_msg[s.out_src[j]].payload
          )
          s.send_data[j].msg.predicate @= (
            s.recv_data_msg[s.out_src[j]].predicate
          )

    #---------------------------------------------------------------------
    # Plane 2B: Barrier completion, backpressure, and next scoreboard
    #---------------------------------------------------------------------

    @update
    def up_complete():
      all_done    = B1_1
      rdy_or_skip = B1_0
      for j in range( num_outports ):
        if j >= outport_towards_local_base_id:
          rdy_or_skip = s.send_data[j].rdy | s.compute_done
        else:
          rdy_or_skip = s.send_data[j].rdy
        if s.out_req[j] & ~s.send_accepted[j] & ~rdy_or_skip:
          all_done = B1_0

      step_done       = s.opt_active & s.all_in_val & all_done
      s.all_send_done @= all_done
      s.recv_opt.rdy  @= step_done

      for i in range( num_inports ):
        s.recv_data[i].rdy   @= step_done & s.in_req[i]
        s.prologue.inc_en[i] @= step_done & s.in_ref[i]

      if ~s.opt_active | step_done:
        s.send_accepted_next @= 0
      else:
        s.send_accepted_next @= s.send_accepted
        for j in range( num_outports ):
          if s.all_in_val & s.out_req[j] & ~s.send_accepted[j] & \
             s.send_data[j].rdy:
            s.send_accepted_next[j] @= 1

    #---------------------------------------------------------------------
    # Plane 3: Registered multicast send-accepted scoreboard
    #---------------------------------------------------------------------

    @update_ff
    def up_send_accepted_ff():
      if s.reset | s.clear:
        s.send_accepted <<= 0
      else:
        s.send_accepted <<= s.send_accepted_next

  #-----------------------------------------------------------------------
  # Line trace
  #-----------------------------------------------------------------------

  def line_trace( s ):
    recv_str = "|".join( [ str( x.msg ) for x in s.recv_data ] )
    out_str  = "|".join( [ str( x.msg ) for x in s.send_data ] )
    return f"{recv_str} [{s.recv_opt.msg}] {out_str}"

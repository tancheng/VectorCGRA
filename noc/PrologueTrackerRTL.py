"""
==========================================================================
PrologueTrackerRTL.py
==========================================================================
Per-slot, per-channel saturating prologue counter table.

Tracks how many prologue steps have completed for each
`(slot, channel)` pair in a CGRA control schedule. While
`counter[slot_addr][ch] < limit[slot_addr][ch]`, `active[ch]` is asserted
so the parent crossbar/FU bypasses that channel without stalling on an
empty or backpressured link.

Write addresses use static slot loops to avoid dynamic-index write
inference issues in Yosys (#148), and 2D limit input ports are buffered
through internal wires for sv2v multi-dimensional port flattening.

Author : Yanghui Ou
  Date : Dec 25, 2026
"""

from pymtl3 import *
from ..lib.util.common import PROLOGUE_MAX_COUNT

#-------------------------------------------------------------------------
# PrologueTrackerRTL
#-------------------------------------------------------------------------

class PrologueTrackerRTL( Component ):

  def construct( s,
                 num_slots    = 6,
                 num_channels = 5,
                 max_count    = PROLOGUE_MAX_COUNT ):

    # Local parameters

    SlotAddrType = mk_bits( max( 1, clog2( num_slots ) ) )
    CountType    = mk_bits( clog2( max_count + 1 ) )
    ChMaskType   = mk_bits( num_channels )

    # Interface

    s.slot_addr = InPort ( SlotAddrType )
    s.clear     = InPort ( b1 )
    s.limit     = [ [ InPort( CountType ) for _ in range( num_channels ) ]
                    for _ in range( num_slots ) ]
    s.inc_en    = InPort ( ChMaskType )
    s.active    = OutPort( ChMaskType )

    #---------------------------------------------------------------------
    # Internal signals and state
    #---------------------------------------------------------------------
    # Buffer the 2D `limit` InPort array through wires to work around
    # sv2v flattening multi-dimensional port arrays into 1D vectors.

    s.limit_wire = [ [ Wire( CountType ) for _ in range( num_channels ) ]
                     for _ in range( num_slots ) ]
    s.counter    = [ [ Wire( CountType ) for _ in range( num_channels ) ]
                     for _ in range( num_slots ) ]
    s.cur_count  = [ Wire( CountType ) for _ in range( num_channels ) ]
    s.next_count = [ Wire( CountType ) for _ in range( num_channels ) ]
    s.do_inc     = Wire( ChMaskType )

    for slot in range( num_slots ):
      for ch in range( num_channels ):
        s.limit_wire[slot][ch] //= s.limit[slot][ch]

    #---------------------------------------------------------------------
    # Active-prologue lookup (depends only on registered count & inputs)
    #---------------------------------------------------------------------

    @update
    def up_active():
      for ch in range( num_channels ):
        s.cur_count[ch]  @= s.counter[s.slot_addr][ch]
        s.active[ch]     @= s.cur_count[ch] < s.limit_wire[s.slot_addr][ch]
        s.next_count[ch] @= s.cur_count[ch] + CountType(1)

    #---------------------------------------------------------------------
    # Saturating increment gate (kept separate from up_active to avoid
    # false combinational loops through parent handshake logic)
    #---------------------------------------------------------------------

    @update
    def up_do_inc():
      s.do_inc @= s.inc_en & s.active

    #---------------------------------------------------------------------
    # Counter register array (static slot loop for Yosys #148 safety)
    #---------------------------------------------------------------------

    @update_ff
    def up_counter_ff():
      if s.reset | s.clear:
        for slot in range( num_slots ):
          for ch in range( num_channels ):
            s.counter[slot][ch] <<= 0
      else:
        for slot in range( num_slots ):
          for ch in range( num_channels ):
            if ( slot == s.slot_addr ) & s.do_inc[ch]:
              s.counter[slot][ch] <<= s.next_count[ch]

  #-----------------------------------------------------------------------
  # Line trace
  #-----------------------------------------------------------------------

  def line_trace( s ):
    return f"slot={s.slot_addr}|act={s.active}|inc={s.do_inc}"

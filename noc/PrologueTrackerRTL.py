"""
==========================================================================
PrologueTrackerRTL.py
==========================================================================
Per-slot, per-channel saturating prologue counter table.

Tracks how many prologue steps have completed for each
`(slot, channel)` pair in a CGRA control schedule. The parent supplies
only the active slot's 1D `slot_limit[ch]` row (avoiding duplicating the
full 2D `num_slots x num_channels` port array across module boundaries).
While `counter[slot_addr][ch] < slot_limit[ch]`, `active[ch]` is asserted
so the parent crossbar/FU bypasses that channel without stalling on an
empty or backpressured link.

Write addresses use static slot loops (gated on `do_inc != 0`) to avoid
dynamic-index write inference issues in Yosys (#148) while skipping the
slot scan on idle cycles in Python simulation.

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
    ONE          = CountType(1)

    # Interface (1D slot_limit avoids duplicating a 2D port array)

    s.slot_addr  = InPort ( SlotAddrType )
    s.clear      = InPort ( b1 )
    s.slot_limit = [ InPort( CountType ) for _ in range( num_channels ) ]
    s.inc_en     = InPort ( ChMaskType )
    s.active     = OutPort( ChMaskType )

    #---------------------------------------------------------------------
    # Internal signals and state
    #---------------------------------------------------------------------

    s.counter    = [ [ Wire( CountType ) for _ in range( num_channels ) ]
                     for _ in range( num_slots ) ]
    s.next_count = [ Wire( CountType ) for _ in range( num_channels ) ]
    s.do_inc     = Wire( ChMaskType )

    #---------------------------------------------------------------------
    # Active-prologue lookup (depends only on registered count & inputs)
    #---------------------------------------------------------------------

    @update
    def up_active():
      for ch in range( num_channels ):
        s.active[ch]     @= s.counter[s.slot_addr][ch] < s.slot_limit[ch]
        s.next_count[ch] @= s.counter[s.slot_addr][ch] + ONE

    #---------------------------------------------------------------------
    # Saturating increment gate (kept separate from up_active to avoid
    # false combinational loops through parent handshake logic)
    #---------------------------------------------------------------------

    @update
    def up_do_inc():
      s.do_inc @= s.inc_en & s.active

    #---------------------------------------------------------------------
    # Counter register array (static slot loop for Yosys #148 safety;
    # guarded by do_inc != 0 so idle cycles skip scanning all slots)
    #---------------------------------------------------------------------

    @update_ff
    def up_counter_ff():
      if s.reset | s.clear:
        for slot in range( num_slots ):
          for ch in range( num_channels ):
            s.counter[slot][ch] <<= 0
      elif s.do_inc != 0:
        for slot in range( num_slots ):
          for ch in range( num_channels ):
            if ( slot == s.slot_addr ) & s.do_inc[ch]:
              s.counter[slot][ch] <<= s.next_count[ch]

  #-----------------------------------------------------------------------
  # Line trace
  #-----------------------------------------------------------------------

  def line_trace( s ):
    return f"slot={s.slot_addr}|act={s.active}|inc={s.do_inc}"

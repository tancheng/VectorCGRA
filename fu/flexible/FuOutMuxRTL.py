"""
==========================================================================
FuOutMuxRTL.py
==========================================================================
Structural valid/message output selector for FlexibleFuRTL. Replaces the
behavioral nested for-loop reduction across functional units with a
parameterized Encoder + Mux from pymtl3.stdlib.basic_rtl, keeping forward
output selection strictly decoupled from backward ready paths.

When no input asserts valid, slot 0 selects a zeroed default MsgType()
and out_val is 0. When one or more inputs assert valid, the highest active
index is selected (matching the legacy loop priority for bit-exact NFC).

Author : Yanghui Ou
  Date : Dec 15, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.basic_rtl import Encoder, Mux


#-------------------------------------------------------------------------
# FuOutMuxRTL
#-------------------------------------------------------------------------

class FuOutMuxRTL( Component ):

  def construct( s, MsgType, num_inputs ):

    assert num_inputs >= 1

    # Local parameters

    s.num_inputs = num_inputs
    sel_nbits    = clog2( num_inputs + 1 )

    # Interface

    s.in_val  = [ InPort( b1      ) for _ in range( num_inputs ) ]
    s.in_msg  = [ InPort( MsgType ) for _ in range( num_inputs ) ]
    s.out_val = OutPort( b1      )
    s.out_msg = OutPort( MsgType )

    # Components

    s.val_vec = Wire( num_inputs )
    s.enc     = Encoder( num_inputs + 1, sel_nbits )
    s.mux     = Mux( MsgType, num_inputs + 1 )

    # Structural connections
    # Slot 0 holds the zeroed idle default so out_msg stays zero when no
    # FU asserts val (works uniformly for num_inputs >= 1).

    s.enc.in_[0] //= b1(0)
    s.mux.in_[0] //= MsgType()

    for i in range( num_inputs ):
      s.val_vec[i]   //= s.in_val[i]
      s.enc.in_[i+1] //= s.in_val[i]
      s.mux.in_[i+1] //= s.in_msg[i]

    s.mux.sel //= s.enc.out
    s.out_msg //= s.mux.out

    # Forward valid reduction

    @update
    def up_out_val():
      s.out_val @= reduce_or( s.val_vec )

  def line_trace( s ):
    return f"sel:{s.enc.out}|val:{s.out_val}|msg:{s.out_msg}"

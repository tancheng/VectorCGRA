"""
==========================================================================
FuOutMuxRTL_test.py
==========================================================================
Unit tests for FuOutMuxRTL (structural Encoder + Mux output selector).

Author : Yanghui Ou
  Date : Dec 15, 2026
"""

import pytest

from pymtl3 import *
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..FuOutMuxRTL import FuOutMuxRTL


#-------------------------------------------------------------------------
# Helper
#-------------------------------------------------------------------------

def run_tv_test( MsgType, num_inputs, vectors, cmdline_opts ):
  dut = FuOutMuxRTL( MsgType, num_inputs )
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts=[] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  for in_vals, in_msgs, exp_val, exp_msg in vectors:
    for i in range( num_inputs ):
      dut.in_val[i] @= in_vals[i]
      dut.in_msg[i] @= in_msgs[i]
    dut.sim_eval_combinational()
    assert dut.out_val == exp_val
    assert dut.out_msg == exp_msg
    dut.sim_tick()


#-------------------------------------------------------------------------
# Tests
#-------------------------------------------------------------------------

@pytest.mark.parametrize( "num_inputs", [ 1, 2, 4, 9 ] )
def test_fu_out_mux_selection( num_inputs, cmdline_opts ):
  MsgType = Bits16
  vectors = []

  # Idle case: all val == 0 -> out_val == 0 and out_msg == 0 even when
  # input messages carry non-zero payload.
  vectors.append((
    [ 0 ] * num_inputs,
    [ MsgType( 0x100 + i ) for i in range( num_inputs ) ],
    0,
    MsgType( 0 ),
  ))

  # One-hot selection for every input slot.
  for active in range( num_inputs ):
    vals = [ 1 if i == active else 0 for i in range( num_inputs ) ]
    msgs = [ MsgType( 0x200 + i ) for i in range( num_inputs ) ]
    vectors.append(( vals, msgs, 1, MsgType( 0x200 + active ) ))

  # Multi-hot priority: highest active index wins (bit-exact NFC with
  # legacy sequential for-loop).
  if num_inputs >= 2:
    vals = [ 1 ] * num_inputs
    msgs = [ MsgType( 0x300 + i ) for i in range( num_inputs ) ]
    vectors.append(( vals, msgs, 1, MsgType( 0x300 + num_inputs - 1 ) ))

  run_tv_test( MsgType, num_inputs, vectors, cmdline_opts )

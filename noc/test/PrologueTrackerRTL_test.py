"""
==========================================================================
PrologueTrackerRTL_test.py
==========================================================================
Unit tests for PrologueTrackerRTL.

Author : Yanghui Ou
  Date : Dec 25, 2026
"""

import pytest
from pymtl3 import DefaultPassGroup
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..PrologueTrackerRTL import PrologueTrackerRTL

#-------------------------------------------------------------------------
# Helper driver
#-------------------------------------------------------------------------

def drive_and_check( dut, num_slots, num_channels, slot_addr, limits,
                     inc_en, exp_active, clear=0, reset=0 ):
  dut.slot_addr @= slot_addr
  dut.clear     @= clear
  dut.reset     @= reset
  dut.inc_en    @= inc_en
  for slot in range( num_slots ):
    for ch in range( num_channels ):
      dut.limit[slot][ch] @= limits[slot][ch]
  dut.sim_eval_combinational()
  assert int( dut.active ) == exp_active
  dut.sim_tick()

#-------------------------------------------------------------------------
# Test cases
#-------------------------------------------------------------------------

@pytest.mark.parametrize( "num_slots,num_channels", [ ( 4, 3 ), ( 6, 1 ) ] )
def test_prologue_tracker_basic( num_slots, num_channels, cmdline_opts ):
  dut = PrologueTrackerRTL(
    num_slots    = num_slots,
    num_channels = num_channels,
    max_count    = 7,
  )
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  limits = [ [ 0 ] * num_channels for _ in range( num_slots ) ]
  limits[0][0] = 2
  if num_channels > 1:
    limits[0][1] = 1
    limits[2][2] = 3

  # Slot 0: ch 0 active for 2 increments, ch 1 active for 1 increment
  all_mask = ( 1 << num_channels ) - 1
  init_act = 0b011 if num_channels > 1 else 0b1
  drive_and_check( dut, num_slots, num_channels, 0, limits,
                   inc_en=all_mask, exp_active=init_act )

  # After 1 increment: ch 0 still active (1 < 2), ch 1 saturated (1 == 1)
  drive_and_check( dut, num_slots, num_channels, 0, limits,
                   inc_en=all_mask, exp_active=0b1 )

  # After 2 increments: slot 0 saturated; extra inc_en must not wrap
  for _ in range( 3 ):
    drive_and_check( dut, num_slots, num_channels, 0, limits,
                     inc_en=all_mask, exp_active=0 )

  # Slot 2 is independent of slot 0
  if num_channels > 1:
    for _ in range( 3 ):
      drive_and_check( dut, num_slots, num_channels, 2, limits,
                       inc_en=0b100, exp_active=0b100 )
    drive_and_check( dut, num_slots, num_channels, 2, limits,
                     inc_en=0b100, exp_active=0 )

  # Raising limit re-activates channel from saved count (2 < 3)
  limits[0][0] = 3
  drive_and_check( dut, num_slots, num_channels, 0, limits,
                   inc_en=0b1, exp_active=0b1 )
  drive_and_check( dut, num_slots, num_channels, 0, limits,
                   inc_en=0b1, exp_active=0 )

  # `clear` resets all slot counters synchronously
  drive_and_check( dut, num_slots, num_channels, 0, limits,
                   inc_en=all_mask, exp_active=0, clear=1 )
  drive_and_check( dut, num_slots, num_channels, 0, limits,
                   inc_en=0, exp_active=init_act )

"""
==========================================================================
ConstQueueDynamicRTL_test.py
==========================================================================
Test cases for constant queue with regs.

Author : Yuqi Sun, Yanghui Ou
  Date : Jan 11, 2025; Dec 18, 2026
"""

from pymtl3 import *
from pymtl3.stdlib.stream.SinkRTL import SinkRTL
from pymtl3.stdlib.stream.SourceRTL import SourceRTL
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts
from ..ConstQueueDynamicRTL import ConstQueueDynamicRTL
from ....lib.messages import *


#-------------------------------------------------------------------------
# Test harness
#-------------------------------------------------------------------------

class TestHarness( Component ):

  def construct( s, MemUnit, DataType, const_mem_size, src_const, read_data,
                 src_initial_delay = 0, sink_initial_delay = 0,
                 ctrl_proceed_seq = None ):
    s.expect_src_done = len( src_const ) <= const_mem_size

    s.src_const_pkt = SourceRTL( DataType, src_const,
                                 initial_delay = src_initial_delay )
    s.read_data     = SinkRTL( DataType, read_data,
                               initial_delay = sink_initial_delay )
    s.const_queue   = MemUnit( DataType, const_mem_size )

    s.src_const_pkt.send           //= s.const_queue.recv_const
    s.read_data.recv               //= s.const_queue.send_const
    s.const_queue.recv_const_addr  //= 0
    s.const_queue.ctrl_addr_inport //= 0
    s.const_queue.clear            //= b1(0)

    if ctrl_proceed_seq is not None:
      s.src_proceed = SourceRTL( b1, ctrl_proceed_seq )
      s.src_proceed.send.rdy     //= b1(1)
      s.const_queue.ctrl_proceed //= (
        lambda: s.src_proceed.send.val & s.src_proceed.send.msg
      )
    else:
      s.const_queue.ctrl_proceed //= b1(1)

  def done( s ):
    if s.expect_src_done:
      return s.src_const_pkt.done() and s.read_data.done()
    return s.read_data.done()

  def line_trace( s ):
    return s.const_queue.line_trace( verbosity = 0 )


def run_sim( test_harness, cmdline_opts = None, max_cycles = 40 ):
  test_harness.elaborate()
  if cmdline_opts is not None:
    test_harness = config_model_with_cmdline_opts(
      test_harness, cmdline_opts, duts = [ 'const_queue' ] )
  test_harness.apply( DefaultPassGroup() )
  test_harness.sim_reset()

  ncycles = 0
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1

  assert ncycles < max_cycles

  test_harness.sim_tick()
  test_harness.sim_tick()


def test_const_num_lt_mem( cmdline_opts ):
  MemUnit        = ConstQueueDynamicRTL
  DataType       = mk_data( 4, 1 )
  const_mem_size = 8

  # The number of source const is less than the memory size.
  src_const = [ DataType(9, 1), DataType(8, 1), DataType(7, 1) ]
  read_data = [ DataType(9, 1), DataType(8, 1), DataType(7, 1),
                DataType(9, 1), DataType(8, 1) ]
  th = TestHarness( MemUnit, DataType, const_mem_size, src_const, read_data,
                    sink_initial_delay = len( src_const ) )
  run_sim( th, cmdline_opts )


def test_const_num_gt_mem( cmdline_opts ):
  MemUnit        = ConstQueueDynamicRTL
  DataType       = mk_data( 4, 1 )
  const_mem_size = 8

  # The number of source const is more than the memory size; entries
  # beyond const_mem_size are backpressured once the queue is full.
  src_const = [ DataType(9, 1), DataType(8, 1), DataType(7, 1), DataType(6, 1),
                DataType(5, 1), DataType(4, 1), DataType(3, 1), DataType(2, 1),
                DataType(1, 1) ]
  read_data = [
    DataType(9, 1), DataType(8, 1), DataType(7, 1), DataType(6, 1),
    DataType(5, 1), DataType(4, 1), DataType(3, 1), DataType(2, 1),
    DataType(9, 1), DataType(8, 1), DataType(7, 1), DataType(6, 1),
    DataType(5, 1), DataType(4, 1), DataType(3, 1), DataType(2, 1),
  ]
  th = TestHarness( MemUnit, DataType, const_mem_size, src_const, read_data,
                    sink_initial_delay = const_mem_size )
  run_sim( th, cmdline_opts )


def test_const_loop( cmdline_opts ):
  MemUnit        = ConstQueueDynamicRTL
  DataType       = mk_data( 4, 1 )
  const_mem_size = 8

  # Single constant loops continuously on each ctrl_proceed.
  src_const = [ DataType(9, 1) ]
  read_data = [
    DataType(9, 1), DataType(9, 1), DataType(9, 1), DataType(9, 1),
  ]
  th = TestHarness( MemUnit, DataType, const_mem_size, src_const, read_data,
                    sink_initial_delay = len( src_const ) )
  run_sim( th, cmdline_opts )


def test_empty_queue_rdy_no_underflow( cmdline_opts ):
  # Regression test: when the queue is empty (wr_cur == 0) while a
  # consumer holds send_const.rdy == 1 and ctrl_proceed == 1, rd_cur must
  # stay at 0 (not underflow wr_cur - 1 and jump to 1).
  DataType = mk_data( 4, 1 )
  dut      = ConstQueueDynamicRTL( DataType, const_mem_size = 8 )
  dut.elaborate()
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  # Hold send_const.rdy = 1 and ctrl_proceed = 1 while queue is empty.
  dut.recv_const_addr  @= 0
  dut.ctrl_addr_inport @= 0
  for _ in range( 3 ):
    dut.recv_const.val @= 0
    dut.recv_const.msg @= DataType(0, 0)
    dut.send_const.rdy @= 1
    dut.ctrl_proceed   @= 1
    dut.clear          @= 0
    dut.sim_eval_combinational()
    assert dut.send_const.val == 0
    assert dut.recv_const.rdy == 1
    dut.sim_tick()

  # Push one constant with ctrl_proceed = 0; previously rd_cur was stuck
  # at 1 from empty-queue underflow so send_const.val stayed 0 next cycle.
  dut.recv_const.val @= 1
  dut.recv_const.msg @= DataType(9, 1)
  dut.send_const.rdy @= 1
  dut.ctrl_proceed   @= 0
  dut.sim_eval_combinational()
  assert dut.send_const.val == 0
  dut.sim_tick()

  # Next cycle: the pushed constant must immediately be valid and looping.
  dut.recv_const.val @= 0
  dut.send_const.rdy @= 1
  dut.ctrl_proceed   @= 1
  for _ in range( 3 ):
    dut.sim_eval_combinational()
    assert dut.send_const.val == 1
    assert dut.send_const.msg == DataType(9, 1)
    dut.sim_tick()


def test_deferred_ctrl_proceed( cmdline_opts ):
  # Consumer accepts a constant (send_const.val & send_const.rdy) while
  # ctrl_proceed == 0; consume_pending latches the consumption and
  # advances rd_cur when ctrl_proceed pulses on a later cycle.
  DataType = mk_data( 4, 1 )
  dut      = ConstQueueDynamicRTL( DataType, const_mem_size = 4 )
  dut.elaborate()
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  dut.clear            @= 0
  dut.recv_const_addr  @= 0
  dut.ctrl_addr_inport @= 0
  dut.send_const.rdy   @= 0
  dut.ctrl_proceed     @= 0
  for v in [ 3, 5 ]:
    dut.recv_const.val @= 1
    dut.recv_const.msg @= DataType(v, 1)
    dut.sim_tick()
  dut.recv_const.val @= 0

  # Cycle A: reader raises rdy while ctrl_proceed = 0 (consume_pending).
  dut.send_const.rdy @= 1
  dut.ctrl_proceed   @= 0
  dut.sim_eval_combinational()
  assert dut.send_const.val == 1
  assert dut.send_const.msg == DataType(3, 1)
  dut.sim_tick()

  # Cycle B: reader drops rdy while ctrl_proceed = 1 (retires pending).
  dut.send_const.rdy @= 0
  dut.ctrl_proceed   @= 1
  dut.sim_eval_combinational()
  assert dut.send_const.val == 1
  assert dut.send_const.msg == DataType(3, 1)
  dut.sim_tick()

  # Cycle C: rd_cur must have advanced to entry 1 (value 5).
  dut.send_const.rdy @= 1
  dut.ctrl_proceed   @= 1
  dut.sim_eval_combinational()
  assert dut.send_const.val == 1
  assert dut.send_const.msg == DataType(5, 1)
  dut.sim_tick()

  # Cycle D: wraps back to entry 0 (value 3).
  dut.sim_eval_combinational()
  assert dut.send_const.val == 1
  assert dut.send_const.msg == DataType(3, 1)


def test_clear_resets_queue( cmdline_opts ):
  # Pulsing clear resets wr_cur, rd_cur, and consume_pending cleanly.
  DataType = mk_data( 4, 1 )
  dut      = ConstQueueDynamicRTL( DataType, const_mem_size = 2 )
  dut.elaborate()
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  # Fill the 2-entry queue.
  dut.clear            @= 0
  dut.recv_const_addr  @= 0
  dut.ctrl_addr_inport @= 0
  dut.send_const.rdy   @= 0
  dut.ctrl_proceed     @= 0
  for v in [ 1, 2 ]:
    dut.recv_const.val @= 1
    dut.recv_const.msg @= DataType(v, 1)
    dut.sim_eval_combinational()
    assert dut.recv_const.rdy == 1
    dut.sim_tick()
  dut.recv_const.val @= 0

  # Queue is now full and valid.
  dut.sim_eval_combinational()
  assert dut.recv_const.rdy == 0
  assert dut.send_const.val == 1
  assert dut.send_const.msg == DataType(1, 1)

  # Pulse clear.
  dut.clear @= 1
  dut.sim_tick()
  dut.clear @= 0

  # Queue is empty and ready to accept new constants.
  dut.sim_eval_combinational()
  assert dut.recv_const.rdy == 1
  assert dut.send_const.val == 0

  # Reload [7] and verify it emits immediately.
  dut.recv_const.val @= 1
  dut.recv_const.msg @= DataType(7, 1)
  dut.sim_tick()
  dut.recv_const.val @= 0
  dut.sim_eval_combinational()
  assert dut.send_const.val == 1
  assert dut.send_const.msg == DataType(7, 1)


def test_const_ctrl_addr_indexed( cmdline_opts ):
  # Tests ctrl_addr-indexed lookup on non-zero ctrl_addr constants.
  DataType       = mk_data( 8, 1 )
  const_mem_size = 8
  AddrType       = mk_bits( clog2( const_mem_size ) )

  dut = ConstQueueDynamicRTL( DataType, const_mem_size )
  dut.elaborate()
  dut = config_model_with_cmdline_opts( dut, cmdline_opts, duts = [] )
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()

  # Load constants at ctrl_addr 0 (val 0), 4 (val 3), and 1 (val 68),
  # mirroring mixed-prologue GRANT_ONCE + MUL + GEP on one tile.
  dut.clear            @= 0
  dut.ctrl_addr_inport @= AddrType(0)
  dut.send_const.rdy   @= 0
  dut.ctrl_proceed     @= 0
  for addr, val in [ ( 0, 0 ), ( 4, 3 ), ( 1, 68 ) ]:
    dut.recv_const.val  @= 1
    dut.recv_const.msg  @= DataType(val, 1)
    dut.recv_const_addr @= AddrType(addr)
    dut.sim_tick()
  dut.recv_const.val  @= 0
  dut.recv_const_addr @= AddrType(0)

  # Iteration 0 (ctrl_addr 1 is prologued/skipped): read 0, then 4.
  # Iteration 1+ (all 3 active): read 0, 1, 4 in ctrl_addr order.
  for addr, expected in [ ( 0, 0 ), ( 4, 3 ), ( 0, 0 ), ( 1, 68 ),
                          ( 4, 3 ), ( 1, 68 ), ( 4, 3 ) ]:
    dut.ctrl_addr_inport @= AddrType(addr)
    dut.send_const.rdy   @= 1
    dut.ctrl_proceed     @= 1
    dut.sim_eval_combinational()
    assert int( dut.send_const.val ) == 1
    assert int( dut.send_const.msg.payload ) == expected
    dut.sim_tick()

  # Unloaded slot must report send_const.val == 0 in indexed mode.
  dut.ctrl_addr_inport @= AddrType(2)
  dut.sim_eval_combinational()
  assert int( dut.send_const.val ) == 0

  # Pulsing clear resets indexed_mode and slot_valid to empty FIFO mode.
  dut.clear @= 1
  dut.sim_tick()
  dut.clear            @= 0
  dut.ctrl_addr_inport @= AddrType(0)
  dut.sim_eval_combinational()
  assert int( dut.send_const.val ) == 0

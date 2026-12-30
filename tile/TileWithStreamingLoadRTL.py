"""
==========================================================================
TileWithStreamingLoadRTL.py
==========================================================================
Compatibility wrapper instantiating `TileRTL` with streaming-load support
(`support_streaming_load = True`) and `StreamingMemUnitRTL` in the default
`FuList`.

Author : Yufei Yang, Yanghui Ou
  Date : Jan 21, 2026; Dec 25, 2026
"""

from ..fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ..fu.single.AdderRTL import AdderRTL
from ..fu.single.CompRTL import CompRTL
from ..fu.single.GrantRTL import GrantRTL
from ..fu.single.MulRTL import MulRTL
from ..fu.single.PhiRTL import PhiRTL
from ..fu.single.StreamingMemUnitRTL import StreamingMemUnitRTL
from .TileRTL import TileRTL

#-------------------------------------------------------------------------
# TileWithStreamingLoadRTL
#-------------------------------------------------------------------------

class TileWithStreamingLoadRTL( TileRTL ):

  def construct( s, IntraCgraPktType,
                 ctrl_mem_size, data_mem_size, num_ctrl,
                 total_steps, num_fu_inports, num_fu_outports,
                 num_tile_inports, num_tile_outports, num_cgras,
                 num_tiles,
                 num_registers_per_reg_bank = 16,
                 Fu                         = FlexibleFuRTL,
                 FuList                     = [ PhiRTL, AdderRTL, CompRTL,
                                                MulRTL, GrantRTL,
                                                StreamingMemUnitRTL ] ):

    super().construct(
      IntraCgraPktType,
      ctrl_mem_size, data_mem_size, num_ctrl,
      total_steps, num_fu_inports, num_fu_outports,
      num_tile_inports, num_tile_outports, num_cgras, num_tiles,
      num_registers_per_reg_bank = num_registers_per_reg_bank,
      Fu                         = Fu,
      FuList                     = FuList,
      support_streaming_load     = True,
    )

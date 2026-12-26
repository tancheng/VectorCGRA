"""
==========================================================================
TileWithContextSwitchRTL.py
==========================================================================
Compatibility wrapper instantiating `TileRTL` with context-switch support
(`support_context_switch = True`).

Author : Yufei Yang, Yanghui Ou
  Date : Sep 24, 2025; Dec 25, 2026
"""

from ..fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ..fu.single.AdderRTL import AdderRTL
from ..fu.single.CompRTL import CompRTL
from ..fu.single.GrantRTL import GrantRTL
from ..fu.single.MemUnitRTL import MemUnitRTL
from ..fu.single.MulRTL import MulRTL
from ..fu.single.PhiRTL import PhiRTL
from .TileRTL import TileRTL

#-------------------------------------------------------------------------
# TileWithContextSwitchRTL
#-------------------------------------------------------------------------

class TileWithContextSwitchRTL( TileRTL ):

  def construct( s, IntraCgraPktType,
                 ctrl_mem_size, data_mem_size, num_ctrl,
                 total_steps, num_fu_inports, num_fu_outports,
                 num_tile_inports, num_tile_outports, num_cgras,
                 num_tiles,
                 num_registers_per_reg_bank = 16,
                 Fu                         = FlexibleFuRTL,
                 FuList                     = [ PhiRTL, AdderRTL, CompRTL,
                                                MulRTL, GrantRTL,
                                                MemUnitRTL ] ):

    super().construct(
      IntraCgraPktType,
      ctrl_mem_size, data_mem_size, num_ctrl,
      total_steps, num_fu_inports, num_fu_outports,
      num_tile_inports, num_tile_outports, num_cgras, num_tiles,
      num_registers_per_reg_bank = num_registers_per_reg_bank,
      Fu                         = Fu,
      FuList                     = FuList,
      support_context_switch     = True,
    )

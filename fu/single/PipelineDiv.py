"""Shared Verilog wrapper for the pipelined divider."""

from os import path
from pymtl3 import *
from pymtl3.passes.backends.verilog import *


class PipelineDiv(VerilogPlaceholder, Component):

  def construct(s, WIDTH = 32, CYCLE = 8):
    s.advance = InPort(b1)
    s.dividend = InPort(WIDTH)
    s.divisor = InPort(WIDTH)
    s.quotient = OutPort(WIDTH)
    s.remainder = OutPort(WIDTH)

    s.set_metadata(VerilogPlaceholderPass.params, {'WIDTH': WIDTH, 'CYCLE': CYCLE})
    s.set_metadata(VerilogPlaceholderPass.src_file, path.join(path.dirname(__file__), 'division.v'))
    s.set_metadata(VerilogPlaceholderPass.top_module, 'pipeline_division')
    s.set_metadata(VerilogPlaceholderPass.has_clk, True)
    s.set_metadata(VerilogPlaceholderPass.has_reset, True)
    s.set_metadata(VerilogVerilatorImportPass.vl_Wno_list, ['WIDTH'])

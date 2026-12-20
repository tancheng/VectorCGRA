"""
==========================================================================
AddrBankDecoderRTL.py
==========================================================================
Combinational address-to-bank decoder for DataMemControllerRTL.

Maps a global memory address to a local bank index when it lies within
[address_lower, address_upper], or to the remote NoC port index
(`num_banks_per_cgra`) when out of range.

Author : Yanghui Ou
  Date : Dec 17, 2026
"""

from pymtl3 import *


#-------------------------------------------------------------------------
# AddrBankDecoderRTL
#-------------------------------------------------------------------------

class AddrBankDecoderRTL( Component ):

  def construct( s,
                 AddrType,
                 OutPortType,
                 per_bank_addr_nbits,
                 num_banks_per_cgra ):

    # Interface

    s.addr          = InPort ( AddrType    )
    s.address_lower = InPort ( AddrType    )
    s.address_upper = InPort ( AddrType    )
    s.out_port      = OutPort( OutPortType )

    # Combinational address-range check and bank-index decode
    # Use zext when OutPortType is wider than AddrType (e.g. 4 one-word
    # banks: 2-bit global addr vs. 3-bit port index for remote port 4).

    if OutPortType.nbits > AddrType.nbits:
      @update
      def up_decode_zext():
        if ( s.addr >= s.address_lower ) & ( s.addr <= s.address_upper ):
          s.out_port @= zext(
            ( s.addr - s.address_lower ) >> per_bank_addr_nbits,
            OutPortType,
          )
        else:
          s.out_port @= OutPortType( num_banks_per_cgra )
    else:
      @update
      def up_decode_trunc():
        if ( s.addr >= s.address_lower ) & ( s.addr <= s.address_upper ):
          s.out_port @= trunc(
            ( s.addr - s.address_lower ) >> per_bank_addr_nbits,
            OutPortType,
          )
        else:
          s.out_port @= OutPortType( num_banks_per_cgra )

  def line_trace( s ):
    return f'{s.addr}->{s.out_port}'

"""
==========================================================================
AddrBankDecoderRTL_test.py
==========================================================================
Unit tests for AddrBankDecoderRTL.

Author : Yanghui Ou
  Date : Dec 17, 2026
"""

import pytest
from pymtl3 import *
from pymtl3.stdlib.test_utils import run_test_vector_sim

from ..AddrBankDecoderRTL import AddrBankDecoderRTL


#-------------------------------------------------------------------------
# test_addr_bank_decoder
#-------------------------------------------------------------------------

@pytest.mark.parametrize(
  'global_size, per_bank_size, num_banks, addr_lo, addr_hi, cases',
  [
    # 2 banks of 16 words starting at 0: local [0..31], remote port = 2
    (
      64, 16, 2, 0, 31,
      [
        (  0, 0 ),
        ( 15, 0 ),
        ( 16, 1 ),
        ( 31, 1 ),
        ( 32, 2 ),
        ( 63, 2 ),
      ],
    ),
    # 4 banks of 8 words starting at 16: local [16..47], remote port = 4
    (
      64, 8, 4, 16, 47,
      [
        (  0, 4 ),
        ( 15, 4 ),
        ( 16, 0 ),
        ( 23, 0 ),
        ( 24, 1 ),
        ( 32, 2 ),
        ( 40, 3 ),
        ( 47, 3 ),
        ( 48, 4 ),
        ( 63, 4 ),
      ],
    ),
    # 1 bank of 16 words starting at 16: local [16..31], remote port = 1
    (
      64, 16, 1, 16, 31,
      [
        ( 15, 1 ),
        ( 16, 0 ),
        ( 31, 0 ),
        ( 32, 1 ),
      ],
    ),
    # 4 one-word banks: 2-bit global addr, 3-bit output port (widening)
    (
      4, 1, 4, 0, 2,
      [
        ( 0, 0 ),
        ( 1, 1 ),
        ( 2, 2 ),
        ( 3, 4 ),
      ],
    ),
  ],
)
def test_addr_bank_decoder( cmdline_opts,
                            global_size,
                            per_bank_size,
                            num_banks,
                            addr_lo,
                            addr_hi,
                            cases ):

  AddrType            = mk_bits( clog2( global_size ) )
  OutPortType         = mk_bits( clog2( num_banks + 1 ) )
  per_bank_addr_nbits = clog2( per_bank_size )

  dut = AddrBankDecoderRTL(
    AddrType, OutPortType, per_bank_addr_nbits, num_banks
  )

  test_vectors = [
    [ 'addr', 'address_lower', 'address_upper', 'out_port*' ],
  ]
  for addr, expected_port in cases:
    test_vectors.append( [ addr, addr_lo, addr_hi, expected_port ] )

  run_test_vector_sim( dut, test_vectors, cmdline_opts )

"""
==========================================================================
NoCMflitMeshRTL.py
==========================================================================
Drop-in multi-flit, multi-VC credit-based inter-CGRA mesh wrapper (#59).

Wraps `pymtl3_net.meshnet.MeshNetworkMflitCreditRTL` with per-terminal,
per-VC `PacketizerRTL` and `DepacketizerRTL` adapters so it exposes the
exact same `recv[t][v]` / `send[t][v]` full-packet (`InterCgraPktType`)
interface as `MeshNetworkCreditRTL`.

By fixing the physical flit/phit link width (`flit_width`, e.g., 32 or
64 bits) independently of the wide `InterCgraPktType` (typically
150-300+ bits), router input buffers, crossbars, and inter-router
channels shrink proportionally while preserving 3-VC credit-based
deadlock freedom and zero changes inside CGRA / host / accelerator NIs.

Author : Cheng Tan, Yanghui Ou
  Date : Jan 1, 2027
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL
from pymtl3_net.meshnet.MeshNetworkMflitCreditRTL import (
  MeshNetworkMflitCreditRTL,
)
from pymtl3_net.ocnlib.rtl.DepacketizerRTL import DepacketizerRTL
from pymtl3_net.ocnlib.rtl.PacketizerRTL import PacketizerRTL


#-------------------------------------------------------------------------
# Helper: fixed-width multi-flit routing header
#-------------------------------------------------------------------------

def mk_mflit_header( ncols, nrows, flit_width, pkt_nbits ):
  """Builds a `flit_width`-bit routing header for MeshNetworkMflitCreditRTL.

  Contains `dst_x` and `dst_y` (matching `mk_mesh_pos(ncols, nrows)`),
  `plen` (body flit count for `MeshRouteUnitRTLMflitXY` and
  `PacketizerRTL`/`DepacketizerRTL`), and zero-padding to `flit_width`.
  """
  assert ncols >= 1 and nrows >= 1, 'Mesh dimensions must be >= 1!'
  assert flit_width > 0, 'flit_width must be positive!'
  assert pkt_nbits > 0, 'pkt_nbits must be positive!'

  dst_x_nbits   = max( clog2( ncols ), 1 )
  dst_y_nbits   = max( clog2( nrows ), 1 )
  max_nbody     = ( pkt_nbits + flit_width - 1 ) // flit_width
  plen_nbits    = max( clog2( max_nbody + 1 ), 1 )
  min_hdr_nbits = dst_x_nbits + dst_y_nbits + plen_nbits

  assert flit_width >= min_hdr_nbits, (
    f'flit_width ({flit_width}) must be >= {min_hdr_nbits} '
    f'(dst_x={dst_x_nbits} + dst_y={dst_y_nbits} + plen={plen_nbits})'
  )

  pad_nbits = flit_width - min_hdr_nbits
  fields = {
    'dst_x': mk_bits( dst_x_nbits ),
    'dst_y': mk_bits( dst_y_nbits ),
    'plen' : mk_bits( plen_nbits  ),
  }
  if pad_nbits > 0:
    fields['pad'] = mk_bits( pad_nbits )

  name = f'NoCMflitHeader_{ncols}x{nrows}_w{flit_width}_p{plen_nbits}'

  def str_func( s ):
    return f'({s.dst_x},{s.dst_y})#{s.plen}'

  return mk_bitstruct(
    name,
    fields,
    namespace = { '__str__': str_func },
  )


#-------------------------------------------------------------------------
# NoCMflitMeshRTL
#-------------------------------------------------------------------------

class NoCMflitMeshRTL( Component ):

  def construct( s, PacketType, PositionType, ncols = 2, nrows = 2,
                 vc = 2, credit_line = 2, flit_width = 64,
                 chl_lat = 0 ):

    assert ncols >= 1 and nrows >= 1, 'Mesh dimensions must be >= 1!'
    assert vc >= 1, 'vc must be >= 1!'
    assert credit_line >= 1, 'credit_line must be >= 1!'
    assert chl_lat >= 0, 'chl_lat must be >= 0!'

    HeaderType = mk_mflit_header(
      ncols, nrows, flit_width, PacketType.nbits
    )

    s.ncols       = ncols
    s.nrows       = nrows
    s.vc          = vc
    s.nterminals  = ncols * nrows
    s.flit_width  = flit_width
    s.HeaderType  = HeaderType
    s.max_nbody   = ( PacketType.nbits + flit_width - 1 ) // flit_width
    s.max_nblocks = 1 + s.max_nbody

    # External interface: identical to MeshNetworkCreditRTL.
    s.recv = [
      [ RecvIfcRTL( PacketType ) for _ in range( vc ) ]
      for _ in range( s.nterminals )
    ]
    s.send = [
      [ SendIfcRTL( PacketType ) for _ in range( vc ) ]
      for _ in range( s.nterminals )
    ]

    # Multi-flit credit-based mesh fabric.
    mesh = MeshNetworkMflitCreditRTL(
      HeaderType, PositionType, ncols, nrows,
      vc = vc, credit_line = credit_line,
    )
    if chl_lat > 0 and s.nterminals > 1:
      mesh.set_param( 'top.channels*.construct', latency = chl_lat )
    s.mesh = mesh

    # Per-terminal, per-VC packetizers and depacketizers keep VCs
    # completely isolated with zero cross-VC head-of-line blocking.
    s.pktzr = [
      [ PacketizerRTL( HeaderType, PacketType ) for _ in range( vc ) ]
      for _ in range( s.nterminals )
    ]
    s.depktzr = [
      [ DepacketizerRTL( HeaderType, PacketType ) for _ in range( vc ) ]
      for _ in range( s.nterminals )
    ]

    has_pad = 'pad' in HeaderType.__bitstruct_fields__

    for t in range( s.nterminals ):
      for v in range( vc ):
        pktzr   = s.pktzr[t][v]
        depktzr = s.depktzr[t][v]

        # Injection: full PacketType -> flit stream into mesh.
        s.recv[t][v]          //= pktzr.recv
        pktzr.recv_hdr.dst_x  //= s.recv[t][v].msg.dst_x
        pktzr.recv_hdr.dst_y  //= s.recv[t][v].msg.dst_y
        pktzr.recv_hdr.plen   //= 0
        if has_pad:
          pktzr.recv_hdr.pad  //= 0
        pktzr.send            //= s.mesh.recv[t][v]

        # Ejection: flit stream from mesh -> full PacketType.
        s.mesh.send[t][v]     //= depktzr.recv
        depktzr.send          //= s.send[t][v]

  def line_trace( s ):
    return s.mesh.line_trace()

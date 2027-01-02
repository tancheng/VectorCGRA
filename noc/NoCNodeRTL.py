"""
==========================================================================
NoCNodeRTL.py
==========================================================================
Thin, interface-only base class for every node that attaches to the
inter-CGRA NoC mesh (CGRA nodes, host bridges, and accelerator nodes).

Declares only:
  - `node_id` (InPort): mesh node identifier.
  - `recv_from_inter_cgra_noc` / `send_to_inter_cgra_noc` (when
    `is_multi_cgra=True`): scalar RecvIfcRTL / SendIfcRTL when
    `num_noc_vcs == 1`, or a per-VC list of length `num_noc_vcs` when
    `num_noc_vcs > 1`.

No behaviour, FSM, or feature flags live here; those stay in `NoCNiRTL`
plus each node's personality.

Author : Cheng Tan
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL

from ..lib.messages import mk_cgra_id_type
from ..lib.util.common import NOC_NUM_VCS


class NoCNodeRTL( Component ):

  def construct( s,
                 InterCgraPktType,
                 multi_cgra_rows,
                 multi_cgra_columns,
                 num_noc_vcs   = NOC_NUM_VCS,
                 is_multi_cgra = True ):

    assert num_noc_vcs in ( 1, 2, 3 ), \
        'num_noc_vcs must be 1 (legacy), 2 (ctrl+req/resp), or 3 (ctrl/req/resp)'
    s.num_noc_vcs = num_noc_vcs

    CgraIdType = mk_cgra_id_type( multi_cgra_columns, multi_cgra_rows )
    s.node_id  = InPort( CgraIdType )

    if is_multi_cgra:
      if num_noc_vcs == 1:
        s.recv_from_inter_cgra_noc = RecvIfcRTL( InterCgraPktType )
        s.send_to_inter_cgra_noc   = SendIfcRTL( InterCgraPktType )
      else:
        s.recv_from_inter_cgra_noc = [
          RecvIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
        ]
        s.send_to_inter_cgra_noc   = [
          SendIfcRTL( InterCgraPktType ) for _ in range( num_noc_vcs )
        ]

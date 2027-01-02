"""
==========================================================================
CgraNodeRTL.py
==========================================================================
Thin, interface-only `NoCNodeRTL` subclass declaring the CGRA-specific
external ports shared by `CgraRTL`, `CgraTemplateRTL`,
`CgraWithContextSwitchRTL`, and `CgraWithStreamingLoadRTL`:
  - `node_id` and inter-CGRA NoC ports (inherited from `NoCNodeRTL`)
  - `recv_from_cpu_pkt` / `send_to_cpu_pkt` (when `is_multi_cgra=False`)
  - `address_lower` / `address_upper` (global SPM address range)
  - Tile boundary ports (`recv_data_on_boundary_*`, `send_data_on_boundary_*`)
  - Optional DMA engine ports (when `has_dma_ports=True`)

Author : Cheng Tan
"""

from pymtl3 import *

from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.messages import (
  mk_dma_cmd,
  mk_dma_data,
  mk_dma_done,
  mk_dma_spm_read_req,
  mk_dma_spm_read_resp,
  mk_dma_spm_write_req,
)
from ..lib.util.data_struct_attr import (
  kAttrSpmAddr,
  kAttrSpmData,
  kAttrDmaTag,
)
from ..noc.NoCNodeRTL import NoCNodeRTL


class CgraNodeRTL( NoCNodeRTL ):

  def construct( s,
                 InterCgraPktType,
                 CtrlPktType,
                 DataType,
                 DataAddrType,
                 multi_cgra_rows,
                 multi_cgra_columns,
                 boundary_rows,
                 boundary_cols,
                 num_noc_vcs        = 1,
                 is_multi_cgra      = True,
                 has_boundary_ports = True,
                 has_dma_ports      = False,
                 DmaDataType        = mk_dma_data(),
                 DmaCmdType         = mk_dma_cmd() ):

    super().construct(
      InterCgraPktType,
      multi_cgra_rows,
      multi_cgra_columns,
      num_noc_vcs   = num_noc_vcs,
      is_multi_cgra = is_multi_cgra,
    )

    if not is_multi_cgra:
      s.recv_from_cpu_pkt = RecvIfcRTL( CtrlPktType )
      s.send_to_cpu_pkt   = SendIfcRTL( CtrlPktType )

    s.address_lower = InPort( DataAddrType )
    s.address_upper = InPort( DataAddrType )

    if has_dma_ports:
      DmaTagType         = DmaCmdType.get_field_type( kAttrDmaTag )
      DmaSpmDataType     = DmaDataType.get_field_type( kAttrSpmData )
      DmaSpmAddrType     = DmaCmdType.get_field_type( kAttrSpmAddr )
      DmaDoneType        = mk_dma_done( DmaTagType.nbits )
      DmaSpmWriteReqType = mk_dma_spm_write_req( DmaSpmAddrType.nbits,
                                                 DmaSpmDataType.nbits )
      DmaSpmReadReqType  = mk_dma_spm_read_req( DmaSpmAddrType.nbits )
      DmaSpmReadRespType = mk_dma_spm_read_resp( DmaSpmDataType.nbits )

      s.dma_cmd                  = SendIfcRTL( DmaCmdType )
      s.dma_done                 = RecvIfcRTL( DmaDoneType )
      s.recv_from_dma_spm_wr_req = RecvIfcRTL( DmaSpmWriteReqType )
      s.recv_from_dma_spm_rd_req = RecvIfcRTL( DmaSpmReadReqType )
      s.send_to_dma_spm_rd_resp  = SendIfcRTL( DmaSpmReadRespType )

    if has_boundary_ports:
      s.recv_data_on_boundary_south = [ RecvIfcRTL( DataType ) for _ in range( boundary_cols ) ]
      s.send_data_on_boundary_south = [ SendIfcRTL( DataType ) for _ in range( boundary_cols ) ]
      s.recv_data_on_boundary_north = [ RecvIfcRTL( DataType ) for _ in range( boundary_cols ) ]
      s.send_data_on_boundary_north = [ SendIfcRTL( DataType ) for _ in range( boundary_cols ) ]
      s.recv_data_on_boundary_east  = [ RecvIfcRTL( DataType ) for _ in range( boundary_rows ) ]
      s.send_data_on_boundary_east  = [ SendIfcRTL( DataType ) for _ in range( boundary_rows ) ]
      s.recv_data_on_boundary_west  = [ RecvIfcRTL( DataType ) for _ in range( boundary_rows ) ]
      s.send_data_on_boundary_west  = [ SendIfcRTL( DataType ) for _ in range( boundary_rows ) ]

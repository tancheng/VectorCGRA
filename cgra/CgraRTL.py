"""
=========================================================================
CgraRTL.py
=========================================================================

Author : Cheng Tan
  Date : Dec 22, 2024
"""
from ..controller.ControllerRTL import ControllerRTL
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.opt_type import *
from ..lib.util.common import *
from ..mem.data.DataMemControllerRTL import DataMemControllerRTL
from ..noc.NoCHostBridgeRTL import NoCHostBridgeRTL
from ..noc.NoCHostTapRTL import NoCHostTapRTL
from pymtl3_net.ocnlib.ifcs.positions import mk_ring_pos
from pymtl3_net.ringnet.RingNetworkRTL import RingNetworkRTL
from ..tile.TileRTL import TileRTL
from ..lib.util.data_struct_attr import *
from ..lib.messages import *
from ..lib.util.common import *
from ..fu.vector.VectorAllReduceRTL import VectorAllReduceRTL


class CgraRTL(Component):

  def construct(s, CgraPayloadType,
                multi_cgra_rows,
                multi_cgra_columns,
                width, height,
                ctrl_mem_size, data_mem_size_global,
                data_mem_size_per_bank, num_banks_per_cgra,
                num_registers_per_reg_bank, num_ctrl,
                total_steps, mem_access_is_combinational,
                FunctionUnit, FuList, cgra_topology,
                controller2addr_map, idTo2d_map,
                is_multi_cgra     = True,
                has_ctrl_ring     = True,
                has_im2col_engine = False,
                num_noc_vcs       = 1 ):

    # Derives all types from CgraPayloadType.
    DataType = CgraPayloadType.get_field_type(kAttrData)
    PredicateType = DataType.get_field_type(kAttrPredicate)
    CtrlSignalType = CgraPayloadType.get_field_type(kAttrCtrl)
    data_bitwidth = DataType.get_field_type(kAttrPayload).nbits
    
    
    num_tiles = width * height
    num_rd_tiles = height + width - 1
    
    CgraIdType = mk_cgra_id_type(multi_cgra_columns, multi_cgra_rows)
    
    CtrlPktType = mk_intra_cgra_pkt(multi_cgra_columns, multi_cgra_rows,
                                    num_tiles, CgraPayloadType)
    
    NocPktType = mk_inter_cgra_pkt(multi_cgra_columns, multi_cgra_rows,
                                   num_tiles, num_rd_tiles,
                                   CgraPayloadType)

    # Other topology can simply modify the tiles connections, or
    # leverage the template for modeling.
    assert(cgra_topology == MESH or cgra_topology == KING_MESH)
    s.num_mesh_ports = 4
    if cgra_topology == MESH:
      s.num_mesh_ports = 4
    elif cgra_topology == KING_MESH:
      s.num_mesh_ports = 8

    s.has_ctrl_ring = has_ctrl_ring
    s.num_tiles = width * height
    # The left and bottom tiles are connected to the data memory.
    data_mem_num_rd_tiles = height + width - 1
    data_mem_num_wr_tiles = height + width - 1

    num_cgras = multi_cgra_rows * multi_cgra_columns
    # An additional router for controller to receive CMD_COMPLETE signal from Ring to CPU.
    CtrlRingPos = mk_ring_pos(s.num_tiles + 1)
    CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
    DataAddrType = mk_bits(clog2(data_mem_size_global))
    assert(data_mem_size_per_bank * num_banks_per_cgra <= \
           data_mem_size_global)

    # Interfaces
    if is_multi_cgra:
      if num_noc_vcs == 1:
        s.recv_from_inter_cgra_noc = RecvIfcRTL( NocPktType )
        s.send_to_inter_cgra_noc   = SendIfcRTL( NocPktType )
      else:
        s.recv_from_inter_cgra_noc = [
          RecvIfcRTL( NocPktType ) for _ in range( num_noc_vcs )
        ]
        s.send_to_inter_cgra_noc   = [
          SendIfcRTL( NocPktType ) for _ in range( num_noc_vcs )
        ]
    else:
      s.recv_from_cpu_pkt = RecvIfcRTL( CtrlPktType )
      s.send_to_cpu_pkt   = SendIfcRTL( CtrlPktType )
    # DMA-style bidirectional interface with an Im2col engine. Only
    # exposed on the CGRA when has_im2col_engine=True; existing tests
    # use the default False.
    if has_im2col_engine:
      s.send_to_im2col_engine_pkt = SendIfcRTL(CtrlPktType)
      s.recv_from_im2col_pkt      = RecvIfcRTL(CtrlPktType)

    # Interfaces on the boundary of the CGRA.
    s.recv_data_on_boundary_south = [RecvIfcRTL(DataType) for _ in range(width )]
    s.send_data_on_boundary_south = [SendIfcRTL(DataType) for _ in range(width )]
    s.recv_data_on_boundary_north = [RecvIfcRTL(DataType) for _ in range(width )]
    s.send_data_on_boundary_north = [SendIfcRTL(DataType) for _ in range(width )]

    s.recv_data_on_boundary_east  = [RecvIfcRTL(DataType) for _ in range(height)]
    s.send_data_on_boundary_east  = [SendIfcRTL(DataType) for _ in range(height)]
    s.recv_data_on_boundary_west  = [RecvIfcRTL(DataType) for _ in range(height)]
    s.send_data_on_boundary_west  = [SendIfcRTL(DataType) for _ in range(height)]

    # Components
    s.tile = [TileRTL(CtrlPktType,
                      ctrl_mem_size,
                      data_mem_size_global, num_ctrl,
                      total_steps, 4, 2, s.num_mesh_ports,
                      s.num_mesh_ports, num_cgras, s.num_tiles,
                      num_registers_per_reg_bank,
                      FuList = FuList)
              for i in range(s.num_tiles)]
    s.data_mem = DataMemControllerRTL(NocPktType,
                                      data_mem_size_global,
                                      data_mem_size_per_bank,
                                      num_banks_per_cgra,
                                      data_mem_num_rd_tiles,
                                      data_mem_num_wr_tiles,
                                      multi_cgra_rows,
                                      multi_cgra_columns,
                                      s.num_tiles,
                                      mem_access_is_combinational,
                                      idTo2d_map)
    # Only VectorAllReduceRTL sends global-reduce packets; without it the
    # controller leaves its reduce unit out.
    has_global_reduce = any(isinstance(fu, type) and issubclass(fu, VectorAllReduceRTL) for fu in FuList)
    s.controller = ControllerRTL(NocPktType,
                                  multi_cgra_rows, multi_cgra_columns,
                                  s.num_tiles, controller2addr_map, idTo2d_map,
                                  has_im2col_engine = has_im2col_engine,
                                  has_global_reduce = has_global_reduce,
                                  num_noc_vcs = num_noc_vcs)
    # An additional router for controller to receive CMD_COMPLETE signal from Ring to CPU.
    # Use chl_lat = 0 so total ring hop latency stays 1 cycle (router only).
    if has_ctrl_ring:
      s.ctrl_ring = RingNetworkRTL(CtrlPktType, CtrlRingPos, s.num_tiles + 1, chl_lat = 0)
    s.cgra_id = InPort(CgraIdType)

    # Address lower and upper bound.
    s.address_lower = InPort(DataAddrType)
    s.address_upper = InPort(DataAddrType)

    # Connections
    # Connects the controller id.
    s.controller.cgra_id //= s.cgra_id
    s.data_mem.cgra_id //= s.cgra_id
    s.controller.mem_write_pending //= s.data_mem.write_pending

    # Connects the address lower and upper bound.
    s.data_mem.address_lower //= s.address_lower
    s.data_mem.address_upper //= s.address_upper

    # Connects data memory with controller.
    s.data_mem.recv_from_noc_load_request //= s.controller.send_to_sram_load_request_from_noc
    s.data_mem.recv_from_noc_store_request //= s.controller.send_to_sram_store_request_from_noc
    s.data_mem.recv_from_noc_load_response_pkt //= s.controller.send_to_tile_load_response
    s.data_mem.send_to_noc_load_request_pkt //= s.controller.recv_from_tile_load_request_pkt
    s.data_mem.send_to_noc_load_response_pkt //= s.controller.recv_from_tile_load_response_pkt
    s.data_mem.send_to_noc_store_pkt //= s.controller.recv_from_tile_store_request_pkt

    if is_multi_cgra:
      if num_noc_vcs == 1:
        s.recv_from_inter_cgra_noc //= s.controller.recv_from_inter_cgra_noc
        s.send_to_inter_cgra_noc   //= s.controller.send_to_inter_cgra_noc
      else:
        for v in range( num_noc_vcs ):
          s.recv_from_inter_cgra_noc[v] //= (
            s.controller.recv_from_inter_cgra_noc[v]
          )
          s.send_to_inter_cgra_noc[v] //= (
            s.controller.send_to_inter_cgra_noc[v]
          )
    else:
      s.host_bridge = NoCHostBridgeRTL(
        NocPktType, multi_cgra_rows, multi_cgra_columns, s.num_tiles,
        controller2addr_map, idTo2d_map, num_noc_vcs = num_noc_vcs,
      )
      s.host_tap    = NoCHostTapRTL(
        NocPktType, s.num_tiles, multi_cgra_rows, multi_cgra_columns,
        num_noc_vcs = num_noc_vcs, has_mesh = False,
      )
      hb   = s.host_bridge
      ht   = s.host_tap
      ctrl = s.controller
      hb.node_id          //= s.cgra_id
      s.recv_from_cpu_pkt //= hb.recv_from_cpu_pkt
      s.send_to_cpu_pkt   //= hb.send_to_cpu_pkt
      if num_noc_vcs == 1:
        hb.send_to_inter_cgra_noc   //= ht.recv_from_host
        ht.send_to_host             //= hb.recv_from_inter_cgra_noc
        ctrl.send_to_inter_cgra_noc //= ht.recv_from_cgra
        ht.send_to_cgra             //= ctrl.recv_from_inter_cgra_noc
      else:
        for v in range( num_noc_vcs ):
          hb.send_to_inter_cgra_noc[v]   //= ht.recv_from_host[v]
          ht.send_to_host[v]             //= hb.recv_from_inter_cgra_noc[v]
          ctrl.send_to_inter_cgra_noc[v] //= ht.recv_from_cgra[v]
          ht.send_to_cgra[v]             //= ctrl.recv_from_inter_cgra_noc[v]

    # The controller unconditionally declares its im2col ports for
    # pymtl3 AST reasons. When has_im2col_engine=True, expose them on
    # the CGRA boundary; when False, tie them off internally here so
    # existing CGRA tests (that don't wire them) still elaborate.
    if has_im2col_engine:
      s.send_to_im2col_engine_pkt //= s.controller.send_to_im2col_engine_pkt
      s.recv_from_im2col_pkt      //= s.controller.recv_from_im2col_pkt
    else:
      s.controller.send_to_im2col_engine_pkt.rdy //= 0
      s.controller.recv_from_im2col_pkt.val      //= 0
      s.controller.recv_from_im2col_pkt.msg      //= CtrlPktType()

    # Assigns tile id.
    for i in range(s.num_tiles):
      s.tile[i].tile_id //= i
      s.tile[i].cgra_id //= s.cgra_id

    if has_ctrl_ring:
      # Connects ring with each control memory.
      for i in range(s.num_tiles):
        s.ctrl_ring.send[i] //= s.tile[i].recv_from_controller_pkt
        s.ctrl_ring.recv[i] //= s.tile[i].send_to_controller_pkt
      s.ctrl_ring.recv[s.num_tiles] //= s.controller.send_to_ctrl_ring_pkt
      s.ctrl_ring.send[s.num_tiles] //= s.controller.recv_from_ctrl_ring_pkt

    for i in range(s.num_tiles):

      if i // width > 0:
        s.tile[i].send_data[PORT_INDEX_SOUTH] //= s.tile[i-width].recv_data[PORT_INDEX_NORTH]

      if i // width < height - 1:
        s.tile[i].send_data[PORT_INDEX_NORTH] //= s.tile[i+width].recv_data[PORT_INDEX_SOUTH]

      if i % width > 0:
        s.tile[i].send_data[PORT_INDEX_WEST] //= s.tile[i-1].recv_data[PORT_INDEX_EAST]

      if i % width < width - 1:
        s.tile[i].send_data[PORT_INDEX_EAST] //= s.tile[i+1].recv_data[PORT_INDEX_WEST]

      if cgra_topology == KING_MESH:
        if i % width > 0 and i // width < height - 1:
          s.tile[i].send_data[PORT_INDEX_NORTHWEST] //= s.tile[i+width-1].recv_data[PORT_INDEX_SOUTHEAST]
          s.tile[i+width-1].send_data[PORT_INDEX_SOUTHEAST] //= s.tile[i].recv_data[PORT_INDEX_NORTHWEST]

        if i % width < width - 1 and i // width < height - 1:
          s.tile[i].send_data[PORT_INDEX_NORTHEAST] //= s.tile[i+width+1].recv_data[PORT_INDEX_SOUTHWEST]
          s.tile[i+width+1].send_data[PORT_INDEX_SOUTHWEST] //= s.tile[i].recv_data[PORT_INDEX_NORTHEAST]

        if i // width == 0:
          s.tile[i].send_data[PORT_INDEX_SOUTHWEST].rdy //= 0
          s.tile[i].recv_data[PORT_INDEX_SOUTHWEST].val //= 0
          s.tile[i].recv_data[PORT_INDEX_SOUTHWEST].msg //= DataType(0, 0)
          s.tile[i].send_data[PORT_INDEX_SOUTHEAST].rdy //= 0
          s.tile[i].recv_data[PORT_INDEX_SOUTHEAST].val //= 0
          s.tile[i].recv_data[PORT_INDEX_SOUTHEAST].msg //= DataType(0, 0)

        if i // width == height - 1:
          s.tile[i].send_data[PORT_INDEX_NORTHWEST].rdy //= 0
          s.tile[i].recv_data[PORT_INDEX_NORTHWEST].val //= 0
          s.tile[i].recv_data[PORT_INDEX_NORTHWEST].msg //= DataType(0, 0)
          s.tile[i].send_data[PORT_INDEX_NORTHEAST].rdy //= 0
          s.tile[i].recv_data[PORT_INDEX_NORTHEAST].val //= 0
          s.tile[i].recv_data[PORT_INDEX_NORTHEAST].msg //= DataType(0, 0)

        if i % width == 0 and i // width > 0:
          s.tile[i].send_data[PORT_INDEX_SOUTHWEST].rdy //= 0
          s.tile[i].recv_data[PORT_INDEX_SOUTHWEST].val //= 0
          s.tile[i].recv_data[PORT_INDEX_SOUTHWEST].msg //= DataType(0, 0)

        if i % width == 0 and i // width < height - 1:
          s.tile[i].send_data[PORT_INDEX_NORTHWEST].rdy //= 0
          s.tile[i].recv_data[PORT_INDEX_NORTHWEST].val //= 0
          s.tile[i].recv_data[PORT_INDEX_NORTHWEST].msg //= DataType(0, 0)

        if i % width == width - 1 and i // width > 0:
          s.tile[i].send_data[PORT_INDEX_SOUTHEAST].rdy //= 0
          s.tile[i].recv_data[PORT_INDEX_SOUTHEAST].val //= 0
          s.tile[i].recv_data[PORT_INDEX_SOUTHEAST].msg //= DataType(0, 0)

        if i % width == width - 1 and i // width < height - 1:
          s.tile[i].send_data[PORT_INDEX_NORTHEAST].rdy //= 0
          s.tile[i].recv_data[PORT_INDEX_NORTHEAST].val //= 0
          s.tile[i].recv_data[PORT_INDEX_NORTHEAST].msg //= DataType(0, 0)


      if i // width == 0:
        s.tile[i].send_data[PORT_INDEX_SOUTH] //= s.send_data_on_boundary_south[i % width]
        s.tile[i].recv_data[PORT_INDEX_SOUTH] //= s.recv_data_on_boundary_south[i % width]

      if i // width == height - 1:
        s.tile[i].send_data[PORT_INDEX_NORTH] //= s.send_data_on_boundary_north[i % width]
        s.tile[i].recv_data[PORT_INDEX_NORTH] //= s.recv_data_on_boundary_north[i % width]

      if i % width == 0:
        s.tile[i].send_data[PORT_INDEX_WEST] //= s.send_data_on_boundary_west[i // width]
        s.tile[i].recv_data[PORT_INDEX_WEST] //= s.recv_data_on_boundary_west[i // width]

      if i % width == width - 1:
        s.tile[i].send_data[PORT_INDEX_EAST] //= s.send_data_on_boundary_east[i // width]
        s.tile[i].recv_data[PORT_INDEX_EAST] //= s.recv_data_on_boundary_east[i // width]

      if i % width == 0 or i // width == 0:
        s.tile[i].to_mem_raddr   //= s.data_mem.recv_raddr[width + i // width - 1 if i >= width else i % width]
        s.tile[i].from_mem_rdata //= s.data_mem.send_rdata[width + i // width - 1 if i >= width else i % width]
        s.tile[i].to_mem_waddr   //= s.data_mem.recv_waddr[width + i // width - 1 if i >= width else i % width]
        s.tile[i].to_mem_wdata   //= s.data_mem.recv_wdata[width + i // width - 1 if i >= width else i % width]
      else:
        s.tile[i].to_mem_raddr.rdy   //= 0
        s.tile[i].from_mem_rdata.val //= 0
        s.tile[i].from_mem_rdata.msg //= DataType(0, 0)
        s.tile[i].to_mem_waddr.rdy   //= 0
        s.tile[i].to_mem_wdata.rdy   //= 0

  # Line trace
  def line_trace(s):
    # Structured JSONL logging for visualization.
    from ..lib.trace_logger import get_trace_logger
    logger = get_trace_logger()
    if logger is not None:
      logger.log_cycle(s)

    res = "||\n".join([(("\n[cgra"+str(s.cgra_id)+"_tile"+str(i)+"]: ") + x.line_trace() + x.ctrl_mem.line_trace())
                       for (i,x) in enumerate(s.tile)])
    if s.has_ctrl_ring:
      res += "\n :: [" + s.ctrl_ring.line_trace() + "]    \n"
    res += "\n :: [" + s.data_mem.line_trace() + "]    \n"
    return res



from typing import List

from pymtl3_net.meshnet import MeshNetworkCreditRTL
from pymtl3_net.meshnet.MeshNetworkRTL import MeshNetworkRTL
from pymtl3_net.ocnlib.ifcs.positions import mk_mesh_pos

from ..cgra.CgraRTL import CgraRTL
from ..cgra.CgraTemplateRTL import CgraTemplateRTL
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.basic.val_rdy.queues import NormalQueueRTL
from ..lib.messages import *
from ..lib.opt_type import *
from ..lib.util.common import NOC_NUM_VCS
from ..lib.util.data_struct_attr import *

class MeshMultiCgraTemplateRTL(Component):

    def construct(s, CgraPayloadType,
                cgra_rows, cgra_columns, 
                ctrl_mem_size, data_mem_size_global,
                data_mem_size_per_bank, num_banks_per_cgra,
                num_registers_per_reg_bank,
                num_ctrl, total_steps, FunctionUnit, FuList,
                controller2addr_map, id2ctrlMemSize_map, id2cgraSize_map, 
                id2validTiles, id2validLinks, id2dataSPM,
                mem_access_is_combinational,
                is_multi_cgra   = True,
                use_vc_mesh     = True,
                num_noc_vcs     = NOC_NUM_VCS,
                noc_credit_line = 2,
                noc_chl_lat     = 0,
                id2node_factory = None):

        id2node_factory = id2node_factory or {}
        assert 0 not in id2node_factory, \
            "Node 0 must be a CGRA because it connects to the CPU."

        # Derives all types from CgraPayloadType.
        CgraDataType = CgraPayloadType.get_field_type(kAttrData)
        data_nbits = CgraDataType.get_field_type(kAttrPayload).nbits
        DmaDataType = mk_dma_data(128, 16, data_nbits)
        
        # Reconstructs packet types.
        # In heterogeneous multi-CGRA architectures, CtrlPktType and NocPktType
        # must accommodate the largest CGRA shape to ensure uniform packet width
        # and correct inter-CGRA communication.
        cgra_ids = [i for i in range(cgra_rows * cgra_columns)
                    if i not in id2node_factory]
        cgra_size:List[List[int, int]] = [id2cgraSize_map[id] for id in cgra_ids]
        max_per_cgra_rows, max_per_cgra_cols = max(cgra_size, key=lambda x: x[0] * x[1])
        # The tile number of the largest cgra.
        max_num_tiles = max_per_cgra_rows * max_per_cgra_cols
        max_num_rd_tiles = max(id2dataSPM[id].getNumOfValidReadPorts() for id in cgra_ids)
        max_num_wr_tiles = max(id2dataSPM[id].getNumOfValidWritePorts() for id in cgra_ids)
        
        CtrlPktType = mk_intra_cgra_pkt(cgra_columns, cgra_rows,
                                        max_num_tiles, CgraPayloadType)
        NocPktType = mk_inter_cgra_pkt(cgra_columns, cgra_rows,
                                       max_num_tiles, max_num_rd_tiles,
                                       CgraPayloadType)

        # Constant
        s.num_cgras = cgra_rows * cgra_columns
        idTo2d_map = {}

        # s.num_tiles = per_cgra_rows * per_cgra_columns
        # CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
        DataAddrType = mk_bits(clog2(data_mem_size_global))
        ControllerIdType = mk_bits(max(1, clog2(s.num_cgras)))

        # Interface
        # Request from/to CPU.
        s.recv_from_cpu_pkt = RecvIfcRTL(CtrlPktType)
        s.send_to_cpu_pkt = SendIfcRTL(CtrlPktType)

        # Components
        for cgra_row in range(cgra_rows):
          for cgra_col in range(cgra_columns):
            idTo2d_map[cgra_row * cgra_columns + cgra_col] = (cgra_col, cgra_row)

        cgra_noc_vcs = num_noc_vcs if use_vc_mesh else 1

        # Instantiate CGRA nodes in s.cgra (homogeneous list for RTLIR) and
        # each non-CGRA accelerator node as its own named attribute so
        # heterogeneous accelerator types translate cleanly to Verilog.
        s.cgra = [CgraTemplateRTL(CgraPayloadType,
                                  cgra_rows, cgra_columns, 
                                  # per_cgra_rows, per_cgra_columns,
                                  id2cgraSize_map[cgra_id][0], id2cgraSize_map[cgra_id][1],    
                                  # ctrl_mem_size, 
                                  id2ctrlMemSize_map[cgra_id],
                                  data_mem_size_global,
                                  data_mem_size_per_bank, 
                                  num_banks_per_cgra,
                                  num_registers_per_reg_bank,
                                  num_ctrl, total_steps,
                                  mem_access_is_combinational,
                                  FunctionUnit, FuList,
                                  id2validTiles[cgra_id], id2validLinks[cgra_id], id2dataSPM[cgra_id],
                                  controller2addr_map, idTo2d_map,
                                  is_multi_cgra, cgra_id, max_per_cgra_rows, max_per_cgra_cols, max_num_rd_tiles, max_num_wr_tiles,
                                  DmaDataType = DmaDataType,
                                  num_noc_vcs = cgra_noc_vcs)
                  for cgra_id in cgra_ids]
        node_map = {}
        for list_idx, cgra_id in enumerate(cgra_ids):
          node_map[cgra_id] = s.cgra[list_idx]
        # Every node, CGRA or accelerator, speaks the same per-VC NoC
        # interface: scalar when cgra_noc_vcs == 1, a per-VC list otherwise.
        for accel_id, factory in id2node_factory.items():
          accel_inst = factory(NocPktType,
                               cgra_rows, cgra_columns,
                               controller2addr_map, idTo2d_map,
                               num_noc_vcs = cgra_noc_vcs)
          setattr(s, f"accel_{accel_id}", accel_inst)
          node_map[accel_id] = accel_inst

        # Inter-CGRA NoC (#397): pymtl3-net@c7b3d11 natively supports
        # 1x1, 1xN, Nx1, and MxN in both MeshNetworkCreditRTL and
        # MeshNetworkRTL, eliminating the legacy Mesh/Ring/Queue fallback.
        MeshPos = mk_mesh_pos( cgra_columns, cgra_rows )
        if use_vc_mesh:
          mesh = MeshNetworkCreditRTL(
            NocPktType, MeshPos, cgra_columns, cgra_rows,
            vc = num_noc_vcs, credit_line = noc_credit_line,
          )
          if noc_chl_lat > 0 and s.num_cgras > 1:
            mesh.set_param( 'top.channels*.construct', latency = noc_chl_lat )
          s.mesh = mesh

          for i in range( s.num_cgras ):
            if num_noc_vcs == 1:
              s.mesh.send[i][0] //= node_map[i].recv_from_inter_cgra_noc
              s.mesh.recv[i][0] //= node_map[i].send_to_inter_cgra_noc
            else:
              for v in range( num_noc_vcs ):
                s.mesh.send[i][v] //= node_map[i].recv_from_inter_cgra_noc[v]
                s.mesh.recv[i][v] //= node_map[i].send_to_inter_cgra_noc[v]
        else:
          s.mesh = MeshNetworkRTL(
            NocPktType, MeshPos, cgra_columns, cgra_rows, 1
          )
          for i in range( s.num_cgras ):
            s.mesh.send[i] //= node_map[i].recv_from_inter_cgra_noc
            s.mesh.recv[i] //= node_map[i].send_to_inter_cgra_noc

        # Connects controller/node id and memory address bounds.
        for cgra_id in range(s.num_cgras):
          if cgra_id in id2node_factory:
            node_map[cgra_id].node_id //= cgra_id
          else:
            node_map[cgra_id].cgra_id //= cgra_id
            node_map[cgra_id].address_lower //= DataAddrType(controller2addr_map[cgra_id][0])
            node_map[cgra_id].address_upper //= DataAddrType(controller2addr_map[cgra_id][1])

        # Only the CGRA0 connects to the CPU.
        s.recv_from_cpu_pkt //= node_map[0].recv_from_cpu_pkt
        s.send_to_cpu_pkt //= node_map[0].send_to_cpu_pkt

        for i in range(1, s.num_cgras):
          if i not in id2node_factory:
            node_map[i].recv_from_cpu_pkt.val //= 0
            node_map[i].recv_from_cpu_pkt.msg //= CtrlPktType()
            node_map[i].send_to_cpu_pkt.rdy //= 0

        # Connects the tiles on the boundary of each two adjacent CGRAs.
        # Example for 4 CGRAs (2x2):
        #              (cgra_col=0)   -- (cgra_col=1)
        # (cgra_row=1) CGRA 2 [idx=2] -- CGRA 3 [idx=3]
        # (cgra_row=0) CGRA 0 [idx=0] -- CGRA 1 [idx=1]
        # See also https://github.com/tancheng/VectorCGRA/blob/master/doc/figures/multi_cgra_coordinate_and_storage_way.png
        for cgra_row in range(cgra_rows):
          for cgra_col in range(cgra_columns):
            idx = cgra_row * cgra_columns + cgra_col
            if idx in id2node_factory:
              continue
            # The number of tile rows and columns of the current CGRA.
            per_cgra_rows = id2cgraSize_map[idx][0]
            per_cgra_columns = id2cgraSize_map[idx][1]
            
            # Connects North-South boundaries
            if cgra_row > 0 and (idx - cgra_columns) not in id2node_factory:
              # The south neighbor CGRA.
              neighbor_idx = idx - cgra_columns
              # The number of columns of the south neighbor CGRA.
              per_neighbor_cgra_columns = id2cgraSize_map[neighbor_idx][1]
              
              # In heterogeneous multi-cgra, if the current CGRA has the same columns with the south neighbor CGRA,
              if per_cgra_columns == per_neighbor_cgra_columns:
              # Connects the south boundary of the current CGRA to the north boundary of the south neighbor CGRA.
                for tile_col in range(per_cgra_columns):
                  node_map[idx].send_data_on_boundary_south[tile_col] //= \
                      node_map[neighbor_idx].recv_data_on_boundary_north[tile_col]
                  node_map[idx].recv_data_on_boundary_south[tile_col] //= \
                      node_map[neighbor_idx].send_data_on_boundary_north[tile_col]
              # In heterogeneous multi-cgra, if the current CGRA has more columns than the south neighbor CGRA,
              elif per_cgra_columns > per_neighbor_cgra_columns:
                # Connects the south boundary of the current CGRA to the north boundary of the south neighbor CGRA with the same number of columns.
                for tile_col in range(per_neighbor_cgra_columns):
                  node_map[idx].send_data_on_boundary_south[tile_col] //= \
                      node_map[neighbor_idx].recv_data_on_boundary_north[tile_col]
                  node_map[idx].recv_data_on_boundary_south[tile_col] //= \
                      node_map[neighbor_idx].send_data_on_boundary_north[tile_col]              
                # Grounds the remaining south boundary of the current CGRA.
                for tile_col in range(per_neighbor_cgra_columns, per_cgra_columns):
                  node_map[idx].send_data_on_boundary_south[tile_col].rdy //= 0
                  node_map[idx].recv_data_on_boundary_south[tile_col].val //= 0
                  node_map[idx].recv_data_on_boundary_south[tile_col].msg //= CgraDataType()
              # In heterogeneous multi-cgra, if the current CGRA has fewer columns than the south neighbor CGRA,
              else:
                # Connects the south boundary of the current CGRA to the north boundary of the south neighbor CGRA with the same number of columns.
                for tile_col in range(per_cgra_columns):
                  node_map[idx].send_data_on_boundary_south[tile_col] //= \
                      node_map[neighbor_idx].recv_data_on_boundary_north[tile_col]
                  node_map[idx].recv_data_on_boundary_south[tile_col] //= \
                      node_map[neighbor_idx].send_data_on_boundary_north[tile_col]
                # Grounds the remaining north boundary of the south neighbor CGRA.
                for tile_col in range(per_cgra_columns, per_neighbor_cgra_columns):
                  node_map[neighbor_idx].send_data_on_boundary_north[tile_col].rdy //= 0
                  node_map[neighbor_idx].recv_data_on_boundary_north[tile_col].val //= 0
                  node_map[neighbor_idx].recv_data_on_boundary_north[tile_col].msg //= CgraDataType()
            else:
              # Bottom edge: connects south boundary to 0
              for tile_col in range(per_cgra_columns):
                node_map[idx].recv_data_on_boundary_south[tile_col].val //= 0
                node_map[idx].recv_data_on_boundary_south[tile_col].msg //= CgraDataType()
                node_map[idx].send_data_on_boundary_south[tile_col].rdy //= 0

            # Top edge or north neighbor is a non-CGRA node: connects north boundary to 0
            if cgra_row == cgra_rows - 1 or (idx + cgra_columns) in id2node_factory:
              for tile_col in range(per_cgra_columns):
                node_map[idx].recv_data_on_boundary_north[tile_col].val //= 0
                node_map[idx].recv_data_on_boundary_north[tile_col].msg //= CgraDataType()
                node_map[idx].send_data_on_boundary_north[tile_col].rdy //= 0

            # Connect East-West boundaries
            if cgra_col > 0 and (idx - 1) not in id2node_factory:
              # The west neighbor CGRA.
              neighbor_idx = idx - 1
              # The number of rows of the west neighbor CGRA.
              per_neighbor_cgra_rows = id2cgraSize_map[neighbor_idx][0]
              
              # In heterogeneous multi-cgra, if the current CGRA has the same rows with the west neighbor CGRA,
              if per_cgra_rows == per_neighbor_cgra_rows:
                # Connects the west boundary of the current CGRA to the east boundary of the west neighbor CGRA.
                for tile_row in range(per_cgra_rows):
                  node_map[idx].send_data_on_boundary_west[tile_row] //= \
                      node_map[neighbor_idx].recv_data_on_boundary_east[tile_row]
                  node_map[idx].recv_data_on_boundary_west[tile_row] //= \
                      node_map[neighbor_idx].send_data_on_boundary_east[tile_row]
              # In heterogeneous multi-cgra, if the current CGRA has more rows than the west neighbor CGRA,
              elif per_cgra_rows > per_neighbor_cgra_rows:
                # Connects the west boundary of the current CGRA to the east boundary of the west neighbor CGRA with the same number of rows.
                for tile_row in range(per_neighbor_cgra_rows):
                  node_map[idx].send_data_on_boundary_west[tile_row] //= \
                      node_map[neighbor_idx].recv_data_on_boundary_east[tile_row]
                  node_map[idx].recv_data_on_boundary_west[tile_row] //= \
                      node_map[neighbor_idx].send_data_on_boundary_east[tile_row]
                # Grounds the remaining west boundary of the current CGRA.
                for tile_row in range(per_neighbor_cgra_rows, per_cgra_rows):
                  node_map[idx].send_data_on_boundary_west[tile_row].rdy //= 0
                  node_map[idx].recv_data_on_boundary_west[tile_row].val //= 0
                  node_map[idx].recv_data_on_boundary_west[tile_row].msg //= CgraDataType()
              # In heterogeneous multi-cgra, if the current CGRA has fewer rows than the west neighbor CGRA,
              else:
                # Connects the west boundary of the current CGRA to the east boundary of the west neighbor CGRA with the same number of rows.
                for tile_row in range(per_cgra_rows):
                  node_map[idx].send_data_on_boundary_west[tile_row] //= \
                      node_map[neighbor_idx].recv_data_on_boundary_east[tile_row]
                  node_map[idx].recv_data_on_boundary_west[tile_row] //= \
                      node_map[neighbor_idx].send_data_on_boundary_east[tile_row]
                # Grounds the remaining east boundary of the west neighbor CGRA.
                for tile_row in range(per_cgra_rows, per_neighbor_cgra_rows):
                  node_map[neighbor_idx].send_data_on_boundary_east[tile_row].rdy //= 0
                  node_map[neighbor_idx].recv_data_on_boundary_east[tile_row].val //= 0
                  node_map[neighbor_idx].recv_data_on_boundary_east[tile_row].msg //= CgraDataType()
            else:
              # Left edge: connects west boundary to 0
              for tile_row in range(per_cgra_rows):
                node_map[idx].recv_data_on_boundary_west[tile_row].val //= 0
                node_map[idx].recv_data_on_boundary_west[tile_row].msg //= CgraDataType()
                node_map[idx].send_data_on_boundary_west[tile_row].rdy //= 0
                
            # Right edge or east neighbor is a non-CGRA node: connects east boundary to 0
            if cgra_col == cgra_columns - 1 or (idx + 1) in id2node_factory:
              for tile_row in range(per_cgra_rows):
                node_map[idx].recv_data_on_boundary_east[tile_row].val //= 0
                node_map[idx].recv_data_on_boundary_east[tile_row].msg //= CgraDataType()
                node_map[idx].send_data_on_boundary_east[tile_row].rdy //= 0

            # Grounds the remaining boundary ports of the current CGRA.
            if per_cgra_rows < max_per_cgra_rows:
              for tile_row in range(per_cgra_rows, max_per_cgra_rows):
                node_map[idx].send_data_on_boundary_west[tile_row].rdy //= 0
                node_map[idx].recv_data_on_boundary_west[tile_row].val //= 0
                node_map[idx].recv_data_on_boundary_west[tile_row].msg //= CgraDataType()
            if per_cgra_columns < max_per_cgra_cols:
              for tile_col in range(per_cgra_columns, max_per_cgra_cols):
                node_map[idx].send_data_on_boundary_south[tile_col].rdy //= 0
                node_map[idx].recv_data_on_boundary_south[tile_col].val //= 0
                node_map[idx].recv_data_on_boundary_south[tile_col].msg //= CgraDataType()

    def line_trace(s):
      res = "||\n".join([(("\n\n[cgra_"+str(i)+": ") + x.line_trace())
                      for (i,x) in enumerate(s.cgra)])
      if hasattr(s, 'mesh'):
        res += " ## mesh: " + s.mesh.line_trace()
      return res

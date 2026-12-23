"""
=========================================================================
Im2colNoCNodeRTL.py
=========================================================================
NoC-native Im2col accelerator node built on top of NoCAccelWrapperRTL.

Unlike the controller-coupled IntegratedIm2ColWithCgraRTL (which requires
dedicated CMD_IM2COL_* opcodes and ControllerRTL ports), this component
attaches directly to the Multi-CGRA NoC as a first-class node:
  - Configured via CMD_CONFIG CSR writes (CSRs 0..6) + CMD_LAUNCH:
      CSR[0]: H             (input image height)
      CSR[1]: W             (input image width)
      CSR[2]: kH            (kernel height)
      CSR[3]: kW            (kernel width)
      CSR[4]: log2_stride   (power-of-two stride exponent)
      CSR[5]: src_sram_base (input image base addr in any CGRA SPM)
      CSR[6]: dst_sram_base (lowered output base addr in any CGRA SPM)
  - Reads input pixels from remote CGRA SPM over NoC (CMD_LOAD_REQUEST /
    CMD_LOAD_RESPONSE) and writes the lowered (kH*kW) x (Hout*Wout) matrix
    back to remote CGRA SPM (CMD_STORE_REQUEST), then emits CMD_COMPLETE.

Emit order matches Im2colEngineRTL: ox innermost -> oy -> kx -> ky.

Author : Cheng Tan
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL

from .NoCAccelWrapperRTL import NoCAccelWrapperRTL
from ..lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                            mk_accel_mem_wr_req, mk_cgra_id_type)
from ..lib.util.data_struct_attr import (kAttrData, kAttrDataAddr,
                                         kAttrPayload)


class Im2colCoreRTL(Component):
  """NoC-agnostic im2col engine communicating purely via CSR + SPM val/rdy."""

  def construct(s, DataAddrType, DataType):
    AccelCfgType   = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)

    StateType = mk_bits(3)
    S_IDLE    = StateType(0)
    S_RD_REQ  = StateType(1)
    S_RD_WAIT = StateType(2)
    S_WR_REQ  = StateType(3)
    S_DONE    = StateType(4)

    s.recv_cfg_write   = RecvIfcRTL(AccelCfgType)
    s.recv_launch      = RecvIfcRTL(b1)
    s.send_done        = SendIfcRTL(b1)
    s.send_mem_rd_req  = SendIfcRTL(DataAddrType)
    s.recv_mem_rd_resp = RecvIfcRTL(AccelMemRdType)
    s.send_mem_wr_req  = SendIfcRTL(AccelMemWrType)

    # CSRs.
    s.cfg_H           = Wire(DataAddrType)
    s.cfg_W           = Wire(DataAddrType)
    s.cfg_kH          = Wire(DataAddrType)
    s.cfg_kW          = Wire(DataAddrType)
    s.cfg_log2_stride = Wire(DataAddrType)
    s.cfg_src_base    = Wire(DataAddrType)
    s.cfg_dst_base    = Wire(DataAddrType)
    s.cfg_Hout        = Wire(DataAddrType)
    s.cfg_Wout        = Wire(DataAddrType)

    # FSM & loop counters.
    s.state    = Wire(StateType)
    s.ky       = Wire(DataAddrType)
    s.kx       = Wire(DataAddrType)
    s.oy       = Wire(DataAddrType)
    s.ox       = Wire(DataAddrType)
    s.emit_idx = Wire(DataAddrType)
    s.rd_data  = Wire(DataType)

    s.in_y     = Wire(DataAddrType)
    s.in_x     = Wire(DataAddrType)
    s.rd_addr  = Wire(DataAddrType)

    s.zero_data = Wire(DataType)
    s.zero_data //= DataType()

    # CSR write decode (combinational, so the FSM block stays pure <<=).
    s.cfg_wr_addr = Wire(DataAddrType)
    s.cfg_wr_val  = Wire(DataAddrType)
    s.cfg_wr_addr //= s.recv_cfg_write.msg.reg_addr

    @update
    def comb_cfg_wr_val():
      s.cfg_wr_val @= trunc(s.recv_cfg_write.msg.data.payload, DataAddrType)

    @update
    def comb_addr_and_outputs():
      s.in_y    @= (s.oy << s.cfg_log2_stride) + s.ky
      s.in_x    @= (s.ox << s.cfg_log2_stride) + s.kx
      s.rd_addr @= s.cfg_src_base + s.in_y * s.cfg_W + s.in_x

      s.recv_cfg_write.rdy   @= (s.state == S_IDLE)
      s.recv_launch.rdy      @= (s.state == S_IDLE)
      s.send_mem_rd_req.val  @= (s.state == S_RD_REQ)
      s.send_mem_rd_req.msg  @= s.rd_addr
      s.recv_mem_rd_resp.rdy @= (s.state == S_RD_WAIT)
      s.send_mem_wr_req.val  @= (s.state == S_WR_REQ)
      s.send_mem_wr_req.msg  @= AccelMemWrType(s.cfg_dst_base + s.emit_idx,
                                               s.rd_data)
      s.send_done.val        @= (s.state == S_DONE)
      s.send_done.msg        @= b1(1)

    @update_ff
    def fsm():
      if s.reset:
        s.state           <<= S_IDLE
        s.cfg_H           <<= DataAddrType(0)
        s.cfg_W           <<= DataAddrType(0)
        s.cfg_kH          <<= DataAddrType(0)
        s.cfg_kW          <<= DataAddrType(0)
        s.cfg_log2_stride <<= DataAddrType(0)
        s.cfg_src_base    <<= DataAddrType(0)
        s.cfg_dst_base    <<= DataAddrType(0)
        s.cfg_Hout        <<= DataAddrType(0)
        s.cfg_Wout        <<= DataAddrType(0)
        s.ky              <<= DataAddrType(0)
        s.kx              <<= DataAddrType(0)
        s.oy              <<= DataAddrType(0)
        s.ox              <<= DataAddrType(0)
        s.emit_idx        <<= DataAddrType(0)
        s.rd_data         <<= s.zero_data
      elif s.state == S_IDLE:
        if s.recv_cfg_write.val & s.recv_cfg_write.rdy:
          if s.cfg_wr_addr == DataAddrType(0):
            s.cfg_H           <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(1):
            s.cfg_W           <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(2):
            s.cfg_kH          <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(3):
            s.cfg_kW          <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(4):
            s.cfg_log2_stride <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(5):
            s.cfg_src_base    <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(6):
            s.cfg_dst_base    <<= s.cfg_wr_val
        elif s.recv_launch.val & s.recv_launch.rdy:
          s.cfg_Hout <<= ((s.cfg_H - s.cfg_kH) >> s.cfg_log2_stride) + DataAddrType(1)
          s.cfg_Wout <<= ((s.cfg_W - s.cfg_kW) >> s.cfg_log2_stride) + DataAddrType(1)
          s.ky       <<= DataAddrType(0)
          s.kx       <<= DataAddrType(0)
          s.oy       <<= DataAddrType(0)
          s.ox       <<= DataAddrType(0)
          s.emit_idx <<= DataAddrType(0)
          s.state    <<= S_RD_REQ
      elif s.state == S_RD_REQ:
        if s.send_mem_rd_req.val & s.send_mem_rd_req.rdy:
          s.state <<= S_RD_WAIT
      elif s.state == S_RD_WAIT:
        if s.recv_mem_rd_resp.val & s.recv_mem_rd_resp.rdy:
          s.rd_data <<= s.recv_mem_rd_resp.msg.data
          s.state   <<= S_WR_REQ
      elif s.state == S_WR_REQ:
        if s.send_mem_wr_req.val & s.send_mem_wr_req.rdy:
          s.emit_idx <<= s.emit_idx + DataAddrType(1)
          if s.ox + DataAddrType(1) < s.cfg_Wout:
            s.ox    <<= s.ox + DataAddrType(1)
            s.state <<= S_RD_REQ
          else:
            s.ox <<= DataAddrType(0)
            if s.oy + DataAddrType(1) < s.cfg_Hout:
              s.oy    <<= s.oy + DataAddrType(1)
              s.state <<= S_RD_REQ
            else:
              s.oy <<= DataAddrType(0)
              if s.kx + DataAddrType(1) < s.cfg_kW:
                s.kx    <<= s.kx + DataAddrType(1)
                s.state <<= S_RD_REQ
              else:
                s.kx <<= DataAddrType(0)
                if s.ky + DataAddrType(1) < s.cfg_kH:
                  s.ky    <<= s.ky + DataAddrType(1)
                  s.state <<= S_RD_REQ
                else:
                  s.state <<= S_DONE
      elif s.state == S_DONE:
        if s.send_done.val & s.send_done.rdy:
          s.state <<= S_IDLE


class Im2colNoCNodeRTL(Component):
  """Pluggable Multi-CGRA NoC node wrapping Im2colCoreRTL with NoCAccelWrapperRTL."""

  def construct(s,
                InterCgraPktType,
                multi_cgra_rows,
                multi_cgra_columns,
                controller2addr_map,
                idTo2d_map,
                cpu_node_id = 0,
                num_noc_vcs = 1):

    CgraPayloadType = InterCgraPktType.get_field_type(kAttrPayload)
    DataType        = CgraPayloadType.get_field_type(kAttrData)
    DataAddrType    = CgraPayloadType.get_field_type(kAttrDataAddr)
    CgraIdType      = mk_cgra_id_type(multi_cgra_columns, multi_cgra_rows)

    s.node_id = InPort(CgraIdType)

    # Same NoC interface shape as ControllerRTL / NoCAccelWrapperRTL:
    # scalar for 1 VC, per-VC list otherwise.
    if num_noc_vcs == 1:
      s.recv_from_inter_cgra_noc = RecvIfcRTL(InterCgraPktType)
      s.send_to_inter_cgra_noc   = SendIfcRTL(InterCgraPktType)
    else:
      s.recv_from_inter_cgra_noc = [RecvIfcRTL(InterCgraPktType)
                                    for _ in range(num_noc_vcs)]
      s.send_to_inter_cgra_noc   = [SendIfcRTL(InterCgraPktType)
                                    for _ in range(num_noc_vcs)]

    s.wrapper = NoCAccelWrapperRTL(InterCgraPktType,
                                   multi_cgra_rows,
                                   multi_cgra_columns,
                                   controller2addr_map,
                                   idTo2d_map,
                                   cpu_node_id = cpu_node_id,
                                   num_noc_vcs = num_noc_vcs)
    s.core = Im2colCoreRTL(DataAddrType, DataType)

    s.wrapper.node_id //= s.node_id
    if num_noc_vcs == 1:
      s.wrapper.recv_from_inter_cgra_noc //= s.recv_from_inter_cgra_noc
      s.wrapper.send_to_inter_cgra_noc   //= s.send_to_inter_cgra_noc
    else:
      for v in range(num_noc_vcs):
        s.wrapper.recv_from_inter_cgra_noc[v] //= s.recv_from_inter_cgra_noc[v]
        s.wrapper.send_to_inter_cgra_noc[v]   //= s.send_to_inter_cgra_noc[v]

    s.wrapper.send_cfg_write   //= s.core.recv_cfg_write
    s.wrapper.send_launch      //= s.core.recv_launch
    s.core.send_done           //= s.wrapper.recv_done
    s.core.send_mem_rd_req     //= s.wrapper.recv_mem_rd_req
    s.wrapper.send_mem_rd_resp //= s.core.recv_mem_rd_resp
    s.core.send_mem_wr_req     //= s.wrapper.recv_mem_wr_req

  def line_trace(s):
    return s.wrapper.line_trace()

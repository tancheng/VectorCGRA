"""
=========================================================================
PrismNoCNodeRTL.py
=========================================================================
NoC-native PRISM Edge-LLM accelerator node built on NoCAccelWrapperRTL.

Attaches directly to the Multi-CGRA inter-CGRA NoC as a first-class
accelerator node alongside CGRA nodes (same NoCNiRTL + NoCAccelWrapperRTL
shell as Im2colNoCNodeRTL):

  - Configured via CMD_CONFIG CSR writes (CSRs 0..4) + CMD_LAUNCH:
      CSR[0]: mode       (0=W4A8_DOT, 1=TERNARY_ADD, 2=RELU_ACT, 3=MUL_RELU)
      CSR[1]: length     (number of beats/elements to process, >= 1)
      CSR[2]: src_a_base (activation / input A base addr in remote CGRA SPM)
      CSR[3]: src_b_base (packed weight / input B base addr in remote CGRA SPM)
      CSR[4]: dst_base   (output base addr in remote CGRA SPM)
  - Inline hardware unpacker & compute datapath (32-bit SPM words):
      * W4A8_DOT    : 4x signed INT8 acts (src_a) dot 4x signed INT4 weights
                      (src_b[15:0]), accumulated over `length` beats -> 1 word
      * TERNARY_ADD : 4x signed INT8 acts (src_a) with 4x 2-bit ternary codes
                      (src_b[7:0]: 00->0, 01->+1, 11->-1), multiplier-free
                      add/sub accumulated over `length` beats -> 1 word
      * RELU_ACT    : signed 32-bit elementwise max(a, 0) for `length` words
      * MUL_RELU    : signed 32-bit elementwise max(a, 0) * b for `length` words
  - Reads operands from remote CGRA SPM over NoC (CMD_LOAD_REQUEST /
    CMD_LOAD_RESPONSE), writes results back to remote CGRA SPM
    (CMD_STORE_REQUEST), then emits CMD_COMPLETE to the launching host.

Author : Cheng Tan
"""

from pymtl3 import *
from pymtl3.stdlib.stream.ifcs import RecvIfcRTL, SendIfcRTL

from .NoCAccelWrapperRTL import NoCAccelWrapperRTL
from ..lib.messages import (mk_accel_cfg_write, mk_accel_mem_rd_resp,
                            mk_accel_mem_wr_req, mk_cgra_id_type)
from ..lib.util.data_struct_attr import (kAttrData, kAttrDataAddr,
                                         kAttrPayload)


MODE_W4A8_DOT    = 0
MODE_TERNARY_ADD = 1
MODE_RELU_ACT    = 2
MODE_MUL_RELU    = 3


class PrismCoreRTL(Component):
  """NoC-agnostic PRISM Edge-LLM datapath communicating via CSR + SPM val/rdy."""

  def construct(s, DataAddrType, DataType):
    AccelCfgType   = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)
    AccelMemRdType = mk_accel_mem_rd_resp(DataAddrType, DataType)

    PayloadType = DataType.get_field_type(kAttrPayload)
    nbits = PayloadType.nbits
    assert nbits >= 32, f"PrismCoreRTL requires >=32-bit payload, got {nbits}"

    StateType = mk_bits(3)
    S_IDLE     = StateType(0)
    S_RD_A_REQ = StateType(1)
    S_RD_A_WT  = StateType(2)
    S_RD_B_REQ = StateType(3)
    S_RD_B_WT  = StateType(4)
    S_COMPUTE  = StateType(5)
    S_WR_REQ   = StateType(6)
    S_DONE     = StateType(7)

    ModeType = mk_bits(2)
    M_W4A8 = ModeType(MODE_W4A8_DOT)
    M_TERN = ModeType(MODE_TERNARY_ADD)
    M_RELU = ModeType(MODE_RELU_ACT)
    M_MREL = ModeType(MODE_MUL_RELU)

    s.recv_cfg_write   = RecvIfcRTL(AccelCfgType)
    s.recv_launch      = RecvIfcRTL(b1)
    s.send_done        = SendIfcRTL(b1)
    s.send_mem_rd_req  = SendIfcRTL(DataAddrType)
    s.recv_mem_rd_resp = RecvIfcRTL(AccelMemRdType)
    s.send_mem_wr_req  = SendIfcRTL(AccelMemWrType)

    # CSRs.
    s.cfg_mode       = Wire(ModeType)
    s.cfg_length     = Wire(DataAddrType)
    s.cfg_src_a_base = Wire(DataAddrType)
    s.cfg_src_b_base = Wire(DataAddrType)
    s.cfg_dst_base   = Wire(DataAddrType)

    # FSM state & datapath registers.
    s.state    = Wire(StateType)
    s.idx      = Wire(DataAddrType)
    s.reg_a    = Wire(PayloadType)
    s.reg_b    = Wire(PayloadType)
    s.acc      = Wire(PayloadType)
    s.out_val  = Wire(PayloadType)
    s.out_addr = Wire(DataAddrType)

    # Combinational decode wires.
    s.cfg_wr_addr = Wire(DataAddrType)
    s.cfg_wr_val  = Wire(DataAddrType)
    s.cfg_wr_mode = Wire(ModeType)
    s.cfg_wr_addr //= s.recv_cfg_write.msg.reg_addr

    # Inline unpacker & compute wires (32-bit two's complement).
    s.a0 = Wire(b32)
    s.a1 = Wire(b32)
    s.a2 = Wire(b32)
    s.a3 = Wire(b32)
    s.w0 = Wire(b32)
    s.w1 = Wire(b32)
    s.w2 = Wire(b32)
    s.w3 = Wire(b32)
    s.t0 = Wire(b32)
    s.t1 = Wire(b32)
    s.t2 = Wire(b32)
    s.t3 = Wire(b32)
    s.dot_sum  = Wire(b32)
    s.tern_sum = Wire(b32)
    s.relu_a   = Wire(b32)
    s.mul_relu = Wire(b32)
    s.wr_data  = Wire(DataType)
    s.rd_addr  = Wire(DataAddrType)
    s.needs_b  = Wire(b1)

    @update
    def comb_decode():
      s.cfg_wr_val  @= trunc(s.recv_cfg_write.msg.data.payload, DataAddrType)
      s.cfg_wr_mode @= trunc(s.recv_cfg_write.msg.data.payload, ModeType)
      s.needs_b     @= (s.cfg_mode != M_RELU)

    @update
    def comb_unpack_and_alu():
      # Sign-extend 4x INT8 activations from reg_a[31:0].
      s.a0 @= sext(s.reg_a[ 0: 8], 32)
      s.a1 @= sext(s.reg_a[ 8:16], 32)
      s.a2 @= sext(s.reg_a[16:24], 32)
      s.a3 @= sext(s.reg_a[24:32], 32)

      # Sign-extend 4x INT4 weights from reg_b[15:0].
      s.w0 @= sext(s.reg_b[ 0: 4], 32)
      s.w1 @= sext(s.reg_b[ 4: 8], 32)
      s.w2 @= sext(s.reg_b[ 8:12], 32)
      s.w3 @= sext(s.reg_b[12:16], 32)

      # W4A8 4-lane dot product.
      s.dot_sum @= (s.a0 * s.w0) + (s.a1 * s.w1) + (s.a2 * s.w2) + (s.a3 * s.w3)

      # Multiplier-free 4-lane ternary add/sub from reg_b[7:0]:
      # 2-bit code: 01 -> +a, 11 -> -a, else -> 0.
      if s.reg_b[0:2] == b2(1):
        s.t0 @= s.a0
      elif s.reg_b[0:2] == b2(3):
        s.t0 @= b32(0) - s.a0
      else:
        s.t0 @= b32(0)

      if s.reg_b[2:4] == b2(1):
        s.t1 @= s.a1
      elif s.reg_b[2:4] == b2(3):
        s.t1 @= b32(0) - s.a1
      else:
        s.t1 @= b32(0)

      if s.reg_b[4:6] == b2(1):
        s.t2 @= s.a2
      elif s.reg_b[4:6] == b2(3):
        s.t2 @= b32(0) - s.a2
      else:
        s.t2 @= b32(0)

      if s.reg_b[6:8] == b2(1):
        s.t3 @= s.a3
      elif s.reg_b[6:8] == b2(3):
        s.t3 @= b32(0) - s.a3
      else:
        s.t3 @= b32(0)

      s.tern_sum @= s.t0 + s.t1 + s.t2 + s.t3

      # Signed 32-bit ReLU and gated Mul-ReLU.
      if s.reg_a[31]:
        s.relu_a @= b32(0)
      else:
        s.relu_a @= s.reg_a[0:32]
      s.mul_relu @= s.relu_a * s.reg_b[0:32]

    @update
    def comb_io():
      if s.state == S_RD_B_REQ:
        s.rd_addr @= s.cfg_src_b_base + s.idx
      else:
        s.rd_addr @= s.cfg_src_a_base + s.idx

      s.wr_data @= DataType(s.out_val, b1(1), b1(0), b1(0))

      s.recv_cfg_write.rdy   @= (s.state == S_IDLE)
      s.recv_launch.rdy      @= (s.state == S_IDLE)
      s.send_mem_rd_req.val  @= (s.state == S_RD_A_REQ) | (s.state == S_RD_B_REQ)
      s.send_mem_rd_req.msg  @= s.rd_addr
      s.recv_mem_rd_resp.rdy @= (s.state == S_RD_A_WT) | (s.state == S_RD_B_WT)
      s.send_mem_wr_req.val  @= (s.state == S_WR_REQ)
      s.send_mem_wr_req.msg  @= AccelMemWrType(s.out_addr, s.wr_data)
      s.send_done.val        @= (s.state == S_DONE)
      s.send_done.msg        @= b1(1)

    @update_ff
    def fsm():
      if s.reset:
        s.state          <<= S_IDLE
        s.cfg_mode       <<= ModeType(0)
        s.cfg_length     <<= DataAddrType(0)
        s.cfg_src_a_base <<= DataAddrType(0)
        s.cfg_src_b_base <<= DataAddrType(0)
        s.cfg_dst_base   <<= DataAddrType(0)
        s.idx            <<= DataAddrType(0)
        s.reg_a          <<= PayloadType(0)
        s.reg_b          <<= PayloadType(0)
        s.acc            <<= PayloadType(0)
        s.out_val        <<= PayloadType(0)
        s.out_addr       <<= DataAddrType(0)
      elif s.state == S_IDLE:
        if s.recv_cfg_write.val & s.recv_cfg_write.rdy:
          if s.cfg_wr_addr == DataAddrType(0):
            s.cfg_mode       <<= s.cfg_wr_mode
          elif s.cfg_wr_addr == DataAddrType(1):
            s.cfg_length     <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(2):
            s.cfg_src_a_base <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(3):
            s.cfg_src_b_base <<= s.cfg_wr_val
          elif s.cfg_wr_addr == DataAddrType(4):
            s.cfg_dst_base   <<= s.cfg_wr_val
        elif s.recv_launch.val & s.recv_launch.rdy:
          s.idx <<= DataAddrType(0)
          s.acc <<= PayloadType(0)
          if s.cfg_length == DataAddrType(0):
            s.state <<= S_DONE
          else:
            s.state <<= S_RD_A_REQ
      elif s.state == S_RD_A_REQ:
        if s.send_mem_rd_req.val & s.send_mem_rd_req.rdy:
          s.state <<= S_RD_A_WT
      elif s.state == S_RD_A_WT:
        if s.recv_mem_rd_resp.val & s.recv_mem_rd_resp.rdy:
          s.reg_a <<= s.recv_mem_rd_resp.msg.data.payload
          if s.needs_b:
            s.state <<= S_RD_B_REQ
          else:
            s.state <<= S_COMPUTE
      elif s.state == S_RD_B_REQ:
        if s.send_mem_rd_req.val & s.send_mem_rd_req.rdy:
          s.state <<= S_RD_B_WT
      elif s.state == S_RD_B_WT:
        if s.recv_mem_rd_resp.val & s.recv_mem_rd_resp.rdy:
          s.reg_b <<= s.recv_mem_rd_resp.msg.data.payload
          s.state <<= S_COMPUTE
      elif s.state == S_COMPUTE:
        if (s.cfg_mode == M_W4A8) | (s.cfg_mode == M_TERN):
          if s.cfg_mode == M_W4A8:
            s.acc     <<= s.acc + zext(s.dot_sum, nbits)
            s.out_val <<= s.acc + zext(s.dot_sum, nbits)
          else:
            s.acc     <<= s.acc + zext(s.tern_sum, nbits)
            s.out_val <<= s.acc + zext(s.tern_sum, nbits)
          s.out_addr <<= s.cfg_dst_base
          if s.idx + DataAddrType(1) < s.cfg_length:
            s.idx   <<= s.idx + DataAddrType(1)
            s.state <<= S_RD_A_REQ
          else:
            s.state <<= S_WR_REQ
        else:
          if s.cfg_mode == M_RELU:
            s.out_val <<= zext(s.relu_a, nbits)
          else:
            s.out_val <<= zext(s.mul_relu, nbits)
          s.out_addr <<= s.cfg_dst_base + s.idx
          s.state    <<= S_WR_REQ
      elif s.state == S_WR_REQ:
        if s.send_mem_wr_req.val & s.send_mem_wr_req.rdy:
          if (s.cfg_mode == M_W4A8) | (s.cfg_mode == M_TERN):
            s.state <<= S_DONE
          elif s.idx + DataAddrType(1) < s.cfg_length:
            s.idx   <<= s.idx + DataAddrType(1)
            s.state <<= S_RD_A_REQ
          else:
            s.state <<= S_DONE
      elif s.state == S_DONE:
        if s.send_done.val & s.send_done.rdy:
          s.state <<= S_IDLE


class PrismNoCNodeRTL(Component):
  """Pluggable Multi-CGRA NoC node wrapping PrismCoreRTL with NoCAccelWrapperRTL."""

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
    s.core = PrismCoreRTL(DataAddrType, DataType)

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

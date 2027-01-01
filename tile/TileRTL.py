"""
==========================================================================
TileRTL.py
==========================================================================
Parameterized CGRA tile integrating functional units, configuration
memory, constant queue, register cluster, and dual crossbars (routing
crossbar + FU crossbar).

Supports optional microarchitectural features via constructor flags:
  - `support_context_switch`: instantiates `ContextSwitchRTL`, uses
    clearable `ChannelWithClearRTL` inputs, pulses `clear` on
    `CMD_TERMINATE`, and muxes `fu_crossbar.recv_data[0]` for progress
    resume.
  - `support_streaming_load`: routes `CMD_CONFIG_STREAMING_LD_*` packets
    to `element.recv_pkt_from_controller` (latch-free) and holds crossbar
    done flags until `element_done` so multi-beat `OPT_STREAM_LD` streams
    without stalling the crossbars.

  - `const_mem_size`: optional override for constant-queue depth; must be
    `>= ctrl_mem_size` so `ctrl_addr`-indexed constant lookups never
    narrow or alias (defaults to `ctrl_mem_size + 10` when
    `support_context_switch=True`, else `ctrl_mem_size`).

Detailed in: https://github.com/tancheng/VectorCGRA/issues/13 (Option 2).

Author : Cheng Tan, Yufei Yang, Yanghui Ou
  Date : Nov 26, 2024; Dec 25, 2026
"""

from pymtl3 import *
from pymtl3_net.channel.ChannelRTL import ChannelRTL

from ..fu.flexible.FlexibleFuRTL import FlexibleFuRTL
from ..fu.single.AdderRTL import AdderRTL
from ..fu.single.CompRTL import CompRTL
from ..fu.single.GrantRTL import GrantRTL
from ..fu.single.MemUnitRTL import MemUnitRTL
from ..fu.single.MulRTL import MulRTL
from ..fu.single.PhiRTL import PhiRTL
from ..fu.vector.VectorAllReduceRTL import VectorAllReduceRTL
from ..lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL as RecvIfcRTL
from ..lib.basic.val_rdy.ifcs import ValRdySendIfcRTL as SendIfcRTL
from ..lib.cmd_type import *
from ..lib.util.common import *
from ..lib.util.data_struct_attr import *
from ..mem.const.ConstQueueDynamicRTL import ConstQueueDynamicRTL
from ..mem.ctrl.ContextSwitchRTL import ContextSwitchRTL
from ..mem.ctrl.CtrlMemDynamicRTL import CtrlMemDynamicRTL
from ..mem.register_cluster.RegisterClusterRTL import RegisterClusterRTL
from ..noc.ChannelWithClearRTL import ChannelWithClearRTL
from ..noc.CrossbarRTL import CrossbarRTL
from ..noc.LinkOrRTL import LinkOrRTL

def has_reduce_fu(fus):
  return any(isinstance(fu, type) and issubclass(fu, VectorAllReduceRTL) for fu in fus)


#-------------------------------------------------------------------------
# TileRTL
#-------------------------------------------------------------------------

class TileRTL( Component ):

  def construct( s, IntraCgraPktType,
                 ctrl_mem_size, data_mem_size, num_ctrl,
                 total_steps, num_fu_inports, num_fu_outports,
                 num_tile_inports, num_tile_outports, num_cgras,
                 num_tiles,
                 num_registers_per_reg_bank = 16,
                 Fu                         = FlexibleFuRTL,
                 FuList                     = [ PhiRTL, AdderRTL, CompRTL,
                                                MulRTL, GrantRTL,
                                                MemUnitRTL ],
                 support_context_switch     = False,
                 support_streaming_load     = False,
                 const_mem_size             = None ):

    #---------------------------------------------------------------------
    # Local parameters and derived types
    #---------------------------------------------------------------------

    s.support_context_switch = support_context_switch
    s.support_streaming_load = support_streaming_load
    s.has_global_reduce = has_reduce_fu(FuList)

    CgraPayloadType = IntraCgraPktType.get_field_type( kAttrPayload )
    CtrlPktType     = IntraCgraPktType
    DataType        = CgraPayloadType.get_field_type( kAttrData )
    CtrlSignalType  = CgraPayloadType.get_field_type( kAttrCtrl )
    data_bitwidth   = DataType.get_field_type( kAttrPayload ).nbits

    num_routing_xbar_inports  = num_tile_inports + num_fu_inports
    num_routing_xbar_outports = num_fu_inports + num_tile_outports
    num_fu_xbar_inports       = num_fu_outports
    num_fu_xbar_outports      = num_fu_inports + num_tile_outports

    if const_mem_size is None:
      # Context-switch tests use extra CMD_CONST packets as runtime
      # cycle spacers, requiring extra constant-queue capacity.
      const_mem_size = (
        ctrl_mem_size + 10 if support_context_switch else ctrl_mem_size
      )
    assert const_mem_size >= ctrl_mem_size, (
      f"const_mem_size ({const_mem_size}) must be >= ctrl_mem_size "
      f"({ctrl_mem_size}) for ctrl_addr-indexed constant lookup."
    )

    ctrl_addr_nbits  = max( 1, clog2( ctrl_mem_size ) )
    const_addr_nbits = max( 1, clog2( const_mem_size ) )
    ConstAddrType    = mk_bits( const_addr_nbits )
    DataAddrType     = mk_bits( clog2( data_mem_size ) )

    #---------------------------------------------------------------------
    # Interface
    #---------------------------------------------------------------------

    s.recv_data = [ RecvIfcRTL( DataType )
                    for _ in range( num_tile_inports ) ]
    s.send_data = [ SendIfcRTL( DataType )
                    for _ in range( num_tile_outports ) ]

    s.recv_from_controller_pkt = RecvIfcRTL( CtrlPktType )
    s.send_to_controller_pkt   = SendIfcRTL( CtrlPktType )

    s.to_mem_raddr   = SendIfcRTL( DataAddrType )
    s.from_mem_rdata = RecvIfcRTL( DataType )
    s.to_mem_waddr   = SendIfcRTL( DataAddrType )
    s.to_mem_wdata   = SendIfcRTL( DataType )

    s.cgra_id = InPort( mk_bits( max( 1, clog2( num_cgras ) ) ) )
    s.tile_id = InPort( mk_bits( clog2( num_tiles + 1 ) ) )

    #---------------------------------------------------------------------
    # Submodules
    #---------------------------------------------------------------------

    s.element = Fu( CtrlPktType, num_fu_inports,
                    num_fu_outports, num_tiles, FuList )

    s.const_mem = ConstQueueDynamicRTL( DataType, const_mem_size )

    s.routing_crossbar = CrossbarRTL(
      DataType, CtrlSignalType,
      num_routing_xbar_inports, num_routing_xbar_outports,
      num_cgras, num_tiles, ctrl_mem_size, num_tile_outports,
    )

    s.fu_crossbar = CrossbarRTL(
      DataType, CtrlSignalType,
      num_fu_xbar_inports, num_fu_xbar_outports,
      num_cgras, num_tiles, ctrl_mem_size, num_tile_outports,
    )

    s.register_cluster = RegisterClusterRTL(
      DataType, CtrlSignalType, num_fu_inports, num_registers_per_reg_bank
    )

    s.ctrl_mem = CtrlMemDynamicRTL(
      CtrlPktType, ctrl_mem_size, num_fu_inports, num_fu_outports,
      num_tile_inports, num_tile_outports, num_cgras, num_tiles,
      num_ctrl, total_steps,
    )

    ChannelType = (
      ChannelWithClearRTL if support_context_switch else ChannelRTL
    )
    s.tile_in_channel  = [ ChannelType( DataType, latency = 1 )
                           for _ in range( num_tile_inports ) ]
    s.tile_out_or_link = [ LinkOrRTL( DataType )
                           for _ in range( num_tile_outports ) ]

    if support_context_switch:
      s.context_switch = ContextSwitchRTL(
        data_bitwidth, ctrl_addr_nbits
      )

    #---------------------------------------------------------------------
    # Internal signals and state
    #---------------------------------------------------------------------

    s.element_done          = Wire( b1 )
    s.fu_crossbar_done      = Wire( b1 )
    s.routing_crossbar_done = Wire( b1 )
    s.clear                 = Wire( b1 )

    s.pkt_is_ctrl   = Wire( b1 )
    s.pkt_is_const  = Wire( b1 )
    s.pkt_is_stream = Wire( b1 )

    # Constant zero packet wire (avoids PyMTL3 BehavioralRTLIR error when
    # constructing nested-list BitStructs inside @update blocks).
    s.zero_ctrl_pkt = Wire( CtrlPktType )
    s.zero_ctrl_pkt //= CtrlPktType()

    #---------------------------------------------------------------------
    # Structural datapath and control wiring
    #---------------------------------------------------------------------

    # Propagate CGRA / tile / crossbar IDs
    s.element.tile_id              //= s.tile_id
    s.ctrl_mem.cgra_id             //= s.cgra_id
    s.ctrl_mem.tile_id             //= s.tile_id
    s.fu_crossbar.cgra_id          //= s.cgra_id
    s.fu_crossbar.tile_id          //= s.tile_id
    s.routing_crossbar.cgra_id     //= s.cgra_id
    s.routing_crossbar.tile_id     //= s.tile_id
    s.routing_crossbar.crossbar_id //= PORT_INDEX_ROUTING_CROSSBAR
    s.fu_crossbar.crossbar_id      //= PORT_INDEX_FU_CROSSBAR

    # Controller response path (forward val/msg structurally; keep rdy in
    # @update so has_ctrl_ring=False callers that leave the response port
    # unconnected do not trigger PyMTL3 NoWriterError on a merged net).
    s.send_to_controller_pkt.val //= s.ctrl_mem.send_pkt_to_controller.val
    s.send_to_controller_pkt.msg //= s.ctrl_mem.send_pkt_to_controller.msg

    @update
    def up_send_to_ctrl_rdy():
      s.ctrl_mem.send_pkt_to_controller.rdy @= s.send_to_controller_pkt.rdy

    # Constant queue and FU <-> ctrl_mem sideband
    s.element.recv_const         //= s.const_mem.send_const
    s.element.send_to_ctrl_mem   //= s.ctrl_mem.recv_from_element
    s.element.recv_from_ctrl_mem //= s.ctrl_mem.send_to_element

    if const_addr_nbits == ctrl_addr_nbits:
      s.const_mem.ctrl_addr_inport //= s.ctrl_mem.ctrl_addr_outport
    else:
      @update
      def up_const_ctrl_addr():
        s.const_mem.ctrl_addr_inport @= zext(
          s.ctrl_mem.ctrl_addr_outport, ConstAddrType
        )

    # Control address and compute-done broadcast
    s.routing_crossbar.ctrl_addr_inport //= s.ctrl_mem.ctrl_addr_outport
    s.fu_crossbar.ctrl_addr_inport      //= s.ctrl_mem.ctrl_addr_outport
    s.element.ctrl_addr_inport          //= s.ctrl_mem.ctrl_addr_outport

    s.element.recv_opt.msg          //= s.ctrl_mem.send_ctrl.msg
    s.routing_crossbar.recv_opt.msg //= s.ctrl_mem.send_ctrl.msg
    s.fu_crossbar.recv_opt.msg      //= s.ctrl_mem.send_ctrl.msg

    s.routing_crossbar.compute_done //= s.element_done
    s.fu_crossbar.compute_done      //= s.element_done

    # Prologue limits
    s.element.prologue_count_inport //= s.ctrl_mem.prologue_count_outport_fu
    for addr in range( ctrl_mem_size ):
      for i in range( num_routing_xbar_inports ):
        s.routing_crossbar.prologue_count_inport[addr][i] //= \
            s.ctrl_mem.prologue_count_outport_routing_crossbar[addr][i]
      for i in range( num_fu_xbar_inports ):
        s.fu_crossbar.prologue_count_inport[addr][i] //= \
            s.ctrl_mem.prologue_count_outport_fu_crossbar[addr][i]

    # Data-memory ports
    s.to_mem_raddr   //= s.element.to_mem_raddr
    s.from_mem_rdata //= s.element.from_mem_rdata
    s.to_mem_waddr   //= s.element.to_mem_waddr
    s.to_mem_wdata   //= s.element.to_mem_wdata

    # Clear broadcast
    s.element.clear          //= s.clear
    s.fu_crossbar.clear      //= s.clear
    s.register_cluster.clear //= s.clear
    s.routing_crossbar.clear //= s.clear
    s.const_mem.clear        //= s.clear
    if support_context_switch:
      for i in range( num_tile_inports ):
        s.tile_in_channel[i].clear //= s.clear
    else:
      s.clear //= b1(0)

    if not support_streaming_load:
      s.element.recv_pkt_from_controller.val //= b1(0)
      s.element.recv_pkt_from_controller.msg //= CtrlPktType()

    # Tile inputs -> input channels -> routing crossbar
    for i in range( num_tile_inports ):
      s.recv_data[i]             //= s.tile_in_channel[i].recv
      s.tile_in_channel[i].send  //= s.routing_crossbar.recv_data[i]

    # Register banks -> routing crossbar (direct reg -> outport DATA_MOV)
    for i in range( num_fu_inports ):
      s.register_cluster.send_data_to_routing_crossbar[i] //= \
          s.routing_crossbar.recv_data[num_tile_inports + i]

    # Crossbar routing selectors
    for i in range( num_routing_xbar_outports ):
      s.routing_crossbar.crossbar_outport[i] //= \
          s.ctrl_mem.send_ctrl.msg.routing_xbar_outport[i]
      s.fu_crossbar.crossbar_outport[i] //= \
          s.ctrl_mem.send_ctrl.msg.fu_xbar_outport[i]

    # FU outputs -> FU crossbar (port 0 muxed when context switch enabled)
    if support_context_switch:
      cs = s.context_switch
      cs.recv_cmd         //= s.recv_from_controller_pkt.msg.payload.cmd
      cs.recv_cmd_vld     //= s.recv_from_controller_pkt.val
      cs.recv_opt         //= s.ctrl_mem.send_ctrl.msg.operation
      cs.progress_in      //= s.element.send_out[0].msg
      cs.progress_in_val  //= s.element.send_out[0].val
      cs.phi_addr         //= s.recv_from_controller_pkt.msg.payload.ctrl_addr
      cs.ctrl_mem_rd_addr //= s.ctrl_mem.ctrl_addr_outport

      s.element.send_out[0].rdy //= s.fu_crossbar.recv_data[0].rdy
      for i in range( 1, num_fu_outports ):
        s.element.send_out[i] //= s.fu_crossbar.recv_data[i]

      @update
      def up_overwrite_fu_outport():
        if s.context_switch.overwrite_fu_outport.val:
          s.fu_crossbar.recv_data[0].val @= b1(1)
          s.fu_crossbar.recv_data[0].msg @= (
            s.context_switch.overwrite_fu_outport.msg
          )
        else:
          s.fu_crossbar.recv_data[0].val @= s.element.send_out[0].val
          s.fu_crossbar.recv_data[0].msg @= s.element.send_out[0].msg
    else:
      for i in range( num_fu_outports ):
        s.element.send_out[i] //= s.fu_crossbar.recv_data[i]

    # Crossbars -> tile output links
    for i in range( num_tile_outports ):
      s.fu_crossbar.send_data[i]      //= s.tile_out_or_link[i].recv_fu
      s.routing_crossbar.send_data[i] //= s.tile_out_or_link[i].recv_xbar
      s.tile_out_or_link[i].send      //= s.send_data[i]

    # Crossbars -> register cluster -> FU inputs
    s.register_cluster.inport_opt //= s.ctrl_mem.send_ctrl.msg
    for i in range( num_fu_inports ):
      s.routing_crossbar.send_data[num_tile_outports + i] //= \
          s.register_cluster.recv_data_from_routing_crossbar[i]
      s.fu_crossbar.send_data[num_tile_outports + i] //= \
          s.register_cluster.recv_data_from_fu_crossbar[i]
      s.register_cluster.recv_data_from_const[i].msg //= DataType()
      s.register_cluster.recv_data_from_const[i].val //= b1(0)
      s.register_cluster.send_data_to_fu[i]          //= s.element.recv_in[i]

    #---------------------------------------------------------------------
    # Plane 1: Controller packet demux (val/msg decoupled from rdy)
    #---------------------------------------------------------------------

    @update
    def up_pkt_decode():
      cmd = s.recv_from_controller_pkt.msg.payload.cmd
      val = s.recv_from_controller_pkt.val

      is_stream = val & (
        ( cmd == CMD_CONFIG_STREAMING_LD_START_ADDR ) |
        ( cmd == CMD_CONFIG_STREAMING_LD_STRIDE ) |
        ( cmd == CMD_CONFIG_STREAMING_LD_END_ADDR )
      )
      is_ctrl = val & (
        ( cmd == CMD_CONFIG ) |
        ( cmd == CMD_CONFIG_PROLOGUE_FU ) |
        ( cmd == CMD_CONFIG_PROLOGUE_FU_CROSSBAR ) |
        ( cmd == CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR ) |
        ( cmd == CMD_CONFIG_TOTAL_CTRL_COUNT ) |
        ( cmd == CMD_CONFIG_COUNT_PER_ITER ) |
        ( cmd == CMD_CONFIG_CTRL_LOWER_BOUND ) |
        ( cmd == CMD_GLOBAL_REDUCE_ADD_RESPONSE ) |
        ( cmd == CMD_GLOBAL_REDUCE_MUL_RESPONSE ) |
        ( cmd == CMD_LAUNCH ) |
        ( cmd == CMD_CONFIG_LOOP_LOWER ) |
        ( cmd == CMD_CONFIG_LOOP_UPPER ) |
        ( cmd == CMD_CONFIG_LOOP_STEP ) |
        ( cmd == CMD_CONFIG_GEP_STRIDE ) |
        ( cmd == CMD_RECORD_PHI_ADDR ) |
        ( cmd == CMD_PAUSE ) |
        ( cmd == CMD_PRESERVE ) |
        ( cmd == CMD_RESUME ) |
        ( cmd == CMD_TERMINATE )
      )

      s.pkt_is_stream @= is_stream
      s.pkt_is_ctrl   @= is_ctrl
      s.pkt_is_const  @= val & ( cmd == CMD_CONST )

    if support_context_switch:
      @update
      def up_clear_pulse():
        s.clear @= s.recv_from_controller_pkt.val & (
          s.recv_from_controller_pkt.msg.payload.cmd == CMD_TERMINATE
        )

    if support_streaming_load:
      @update
      def up_pkt_issue_stream():
        s.ctrl_mem.recv_pkt_from_controller.val @= b1(0)
        s.ctrl_mem.recv_pkt_from_controller.msg @= s.zero_ctrl_pkt
        s.element.recv_pkt_from_controller.val  @= b1(0)
        s.element.recv_pkt_from_controller.msg  @= s.zero_ctrl_pkt
        s.const_mem.recv_const.val              @= b1(0)
        s.const_mem.recv_const.msg              @= DataType()

        if s.pkt_is_ctrl:
          s.ctrl_mem.recv_pkt_from_controller.val @= b1(1)
          s.ctrl_mem.recv_pkt_from_controller.msg @= (
            s.recv_from_controller_pkt.msg
          )
        elif s.pkt_is_stream:
          s.element.recv_pkt_from_controller.val  @= b1(1)
          s.element.recv_pkt_from_controller.msg  @= (
            s.recv_from_controller_pkt.msg
          )
        elif s.pkt_is_const:
          s.const_mem.recv_const.val              @= b1(1)
          s.const_mem.recv_const.msg              @= (
            s.recv_from_controller_pkt.msg.payload.data
          )

      @update
      def up_pkt_rdy_stream():
        if s.pkt_is_ctrl:
          s.recv_from_controller_pkt.rdy @= (
            s.ctrl_mem.recv_pkt_from_controller.rdy
          )
        elif s.pkt_is_stream:
          s.recv_from_controller_pkt.rdy @= (
            s.element.recv_pkt_from_controller.rdy
          )
        elif s.pkt_is_const:
          s.recv_from_controller_pkt.rdy @= s.const_mem.recv_const.rdy
        else:
          s.recv_from_controller_pkt.rdy @= b1(0)
    else:
      @update
      def up_pkt_issue_ctrl():
        s.ctrl_mem.recv_pkt_from_controller.val @= b1(0)
        s.ctrl_mem.recv_pkt_from_controller.msg @= s.zero_ctrl_pkt
        s.const_mem.recv_const.val              @= b1(0)
        s.const_mem.recv_const.msg              @= DataType()

        if s.pkt_is_ctrl | s.pkt_is_stream:
          s.ctrl_mem.recv_pkt_from_controller.val @= b1(1)
          s.ctrl_mem.recv_pkt_from_controller.msg @= (
            s.recv_from_controller_pkt.msg
          )
        elif s.pkt_is_const:
          s.const_mem.recv_const.val              @= b1(1)
          s.const_mem.recv_const.msg              @= (
            s.recv_from_controller_pkt.msg.payload.data
          )

      @update
      def up_pkt_rdy_ctrl():
        if s.pkt_is_ctrl | s.pkt_is_stream:
          s.recv_from_controller_pkt.rdy @= (
            s.ctrl_mem.recv_pkt_from_controller.rdy
          )
        elif s.pkt_is_const:
          s.recv_from_controller_pkt.rdy @= s.const_mem.recv_const.rdy
        else:
          s.recv_from_controller_pkt.rdy @= b1(0)

    if const_addr_nbits == ctrl_addr_nbits:
      @update
      def up_const_wr_addr_direct():
        if s.pkt_is_const:
          s.const_mem.recv_const_addr @= (
            s.recv_from_controller_pkt.msg.payload.ctrl_addr
          )
        else:
          s.const_mem.recv_const_addr @= ConstAddrType(0)
    else:
      @update
      def up_const_wr_addr_zext():
        if s.pkt_is_const:
          s.const_mem.recv_const_addr @= zext(
            s.recv_from_controller_pkt.msg.payload.ctrl_addr, ConstAddrType
          )
        else:
          s.const_mem.recv_const_addr @= ConstAddrType(0)

    #---------------------------------------------------------------------
    # Plane 2: Control-step issue (val) and barrier proceed (rdy)
    #---------------------------------------------------------------------

    @update
    def up_ctrl_issue():
      s.element.recv_opt.val          @= (
        s.ctrl_mem.send_ctrl.val & ~s.element_done
      )
      s.routing_crossbar.recv_opt.val @= (
        s.ctrl_mem.send_ctrl.val & ~s.routing_crossbar_done
      )
      s.fu_crossbar.recv_opt.val      @= (
        s.ctrl_mem.send_ctrl.val & ~s.fu_crossbar_done
      )

    @update
    def up_ctrl_proceed():
      proceed = (
        ( s.element.recv_opt.rdy          | s.element_done ) &
        ( s.routing_crossbar.recv_opt.rdy | s.routing_crossbar_done ) &
        ( s.fu_crossbar.recv_opt.rdy      | s.fu_crossbar_done )
      )
      proceed_val = proceed & s.ctrl_mem.send_ctrl.val
      s.ctrl_mem.send_ctrl.rdy               @= proceed
      s.const_mem.ctrl_proceed               @= proceed_val
      s.register_cluster.inport_ctrl_proceed @= proceed_val

    #---------------------------------------------------------------------
    # Plane 3: Per-submodule step-completion flags
    #---------------------------------------------------------------------

    if support_streaming_load:
      @update_ff
      def up_already_done_stream_ff():
        if s.reset | s.ctrl_mem.send_ctrl.rdy | s.clear:
          s.element_done          <<= b1(0)
          s.fu_crossbar_done      <<= b1(0)
          s.routing_crossbar_done <<= b1(0)
        else:
          if s.element.recv_opt.rdy:
            s.element_done <<= b1(1)
          # Hold crossbars active across multi-beat OPT_STREAM_LD until
          # the FU signals completion (`element_done`).
          if s.fu_crossbar.recv_opt.rdy:
            s.fu_crossbar_done <<= s.element_done
          if s.routing_crossbar.recv_opt.rdy:
            s.routing_crossbar_done <<= s.element_done
    else:
      @update_ff
      def up_already_done_ff():
        if s.reset | s.ctrl_mem.send_ctrl.rdy | s.clear:
          s.element_done          <<= b1(0)
          s.fu_crossbar_done      <<= b1(0)
          s.routing_crossbar_done <<= b1(0)
        else:
          if s.element.recv_opt.rdy:
            s.element_done <<= b1(1)
          if s.fu_crossbar.recv_opt.rdy:
            s.fu_crossbar_done <<= b1(1)
          if s.routing_crossbar.recv_opt.rdy:
            s.routing_crossbar_done <<= b1(1)

  #-----------------------------------------------------------------------
  # Line trace
  #-----------------------------------------------------------------------

  def line_trace( s ):
    recv_str = "|".join( [
      f"({x.msg}, val: {x.val}, rdy: {x.rdy})" for x in s.recv_data
    ] )
    send_str = "|".join( [ str( x.msg ) for x in s.send_data ] )
    ch_str   = "|".join( [ x.line_trace() for x in s.tile_in_channel ] )
    cs_str   = (
      f" || context_switch: {s.context_switch.line_trace()}"
      if s.support_context_switch else ""
    )
    return (
      f"send_str: {send_str}, tile_inports: {recv_str} => "
      f"[tile_in_channel: {ch_str} || "
      f"routing_crossbar: {s.routing_crossbar.recv_opt.msg} || "
      f"fu_crossbar: {s.fu_crossbar.recv_opt.msg} || "
      f"element: {s.element.line_trace()} || "
      f"s.element_done: {s.element_done}, "
      f"s.fu_crossbar_done: {s.fu_crossbar_done}, "
      f"s.routing_crossbar_done: {s.routing_crossbar_done} || "
      f"ctrl_mem: {s.ctrl_mem.line_trace()}, "
      f"const_mem: {s.const_mem.line_trace()}{cs_str} ## "
    )

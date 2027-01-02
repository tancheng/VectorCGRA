#=========================================================================
# cmd_type.py
#=========================================================================
# Commond types for single-/multi-CGRAs.
#
# Author : Cheng Tan
#   Date : Dec 8, 2024

#-------------------------------------------------------------------------
# Constants
#-------------------------------------------------------------------------

from pymtl3 import *

# Total number of commands that are supported/recognized by controller.
# Needs to be updated once more commands are added/supported.
NUM_CMDS = 61

# Commands are interpreted by the DESTINATION node, so the same opcode may
# carry node-specific payload semantics. In particular CMD_CONFIG and
# CMD_LAUNCH are shared by CGRA nodes and NoC-attached accelerators
# (NoCAccelWrapperRTL); which one a packet targets is determined by its
# destination node id (see the node registry in multi_cgra/arch_parser):
#   - CGRA node:        CMD_CONFIG writes a ctrl word (payload.ctrl) into the
#                       dst tile's ctrl memory at payload.ctrl_addr;
#                       CMD_LAUNCH starts the dst tile.
#   - Accelerator node: CMD_CONFIG writes CSR[payload.data_addr] =
#                       payload.data; CMD_LAUNCH starts the accelerator.
# Intermediate controllers only forward by destination and must not
# reinterpret these opcodes.
CMD_LAUNCH                           = 0
CMD_PAUSE                            = 1
CMD_TERMINATE                        = 2
CMD_CONFIG                           = 3
CMD_CONFIG_PROLOGUE_FU               = 4
CMD_CONFIG_PROLOGUE_FU_CROSSBAR      = 5
CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR = 6
CMD_CONFIG_TOTAL_CTRL_COUNT          = 7
CMD_CONFIG_COUNT_PER_ITER            = 8
CMD_CONFIG_CTRL_LOWER_BOUND          = 9
CMD_LOAD_REQUEST                     = 10
CMD_LOAD_RESPONSE                    = 11
CMD_STORE_REQUEST                    = 12
CMD_CONST                            = 13
CMD_COMPLETE                         = 14
CMD_RESUME                           = 15
CMD_RECORD_PHI_ADDR                  = 16
CMD_GLOBAL_REDUCE_COUNT              = 17
CMD_GLOBAL_REDUCE_ADD                = 18
CMD_GLOBAL_REDUCE_MUL                = 19
CMD_GLOBAL_REDUCE_ADD_RESPONSE       = 20
CMD_GLOBAL_REDUCE_MUL_RESPONSE       = 21
CMD_PRESERVE                         = 22
CMD_CONFIG_STREAMING_LD_START_ADDR   = 23
CMD_CONFIG_STREAMING_LD_STRIDE       = 24
CMD_CONFIG_STREAMING_LD_END_ADDR     = 25
CMD_UPDATE_COUNTER_SHADOW_VALUE      = 26  # LC -> Target Tile (DCU): update shadow register
CMD_RESET_LEAF_COUNTER               = 27  # LC -> Target Tile (DCU): reset counter to lower_bound
CMD_CONFIG_LOOP_LOWER                = 28
CMD_CONFIG_LOOP_UPPER                = 29
CMD_CONFIG_LOOP_STEP                 = 30
CMD_LEAF_COUNTER_COMPLETE            = 31  # Target Tile (DCU) -> LC: innermost loop finished

# Loop Controller (LC) Configuration Commands (from Controller).
CMD_LC_CONFIG_LOWER                  = 32  # Controller -> LC: Configures CCU lower_bound
CMD_LC_CONFIG_UPPER                  = 33  # Controller -> LC: Configures CCU upper_bound
CMD_LC_CONFIG_STEP                   = 34  # Controller -> LC: Configures CCU step
CMD_LC_CONFIG_CHILD_COUNT            = 35  # Controller -> LC: Configures child_complete_count
CMD_LC_CONFIG_TARGET                 = 36  # Controller -> LC: Configures target (tile_id, ctrl_addr, is_remote, cgra_id)
CMD_LC_CONFIG_PARENT                 = 37  # Controller -> LC: Configures parent_ccu_id, is_root, is_relay
CMD_LC_LAUNCH                        = 38  # Controller -> LC: Launches LC (all CCUs enter RUNNING)

# Loop Controller Inter-CGRA Sync Commands.
CMD_LC_SYNC_VALUE                    = 39  # Parent LC (this CGRA) -> Child LC (another CGRA): sync current value
CMD_LC_CHILD_COMPLETE                = 40  # Child LC (another CGRA) -> Parent LC (this CGRA): child complete
CMD_LC_CHILD_RESET                   = 41  # Parent LC (this CGRA) -> Child LC (another CGRA): reset child

# Loop Controller Status.
CMD_LC_ALL_COMPLETE                  = 42  # LC -> Controller: all outer loops complete

# GEP FU Configuration Commands.
CMD_CONFIG_GEP_STRIDE                = 43  # Controller -> GEP FU: Configures stride for 2D GEP

# DMA commands. The CPU configures the controller-side command registers
# before issuing CMD_DMA_MVIN/CMD_DMA_MVOUT.
CMD_DMA_CONFIG_DRAM_ADDR_LO          = 44  # Configures lower 32 bits of DRAM address
CMD_DMA_CONFIG_DRAM_ADDR_HI          = 45  # Configures higher 32 bits of DRAM address
CMD_DMA_CONFIG_SPM_ADDR              = 46  # Configures SPM address
CMD_DMA_CONFIG_BYTES                 = 47  # Configures number of bytes to transfer
CMD_DMA_CONFIG_TAG                   = 48  # Configures tag of the DMA command
CMD_DMA_MVIN                         = 49  # Issues a DMA_MVIN command
CMD_DMA_MVOUT                        = 50  # Issues a DMA_MVOUT command
CMD_DMA_DONE                         = 51  # Signals that the DMA command is complete

# Im2col Engine Commands. Each geometry parameter is configured by its
# own command (mirroring the CMD_DMA_CONFIG_* convention). The CPU sends
# any subset of these config commands before firing CMD_IM2COL_LAUNCH.
CMD_IM2COL_LAUNCH                    = 52  # CPU -> Im2col engine: start processing with latched config
CMD_IM2COL_H                         = 53  # config: image height H            (data)
CMD_IM2COL_W                         = 54  # config: image width W             (data)
CMD_IM2COL_KH                        = 55  # config: kernel height kH          (data)
CMD_IM2COL_KW                        = 56  # config: kernel width kW           (data)
CMD_IM2COL_LOG2_STRIDE               = 57  # config: log2(stride)              (data)
CMD_IM2COL_DST_SRAM_BASE             = 58  # config: output base in CGRA SRAM  (data_addr)

# Direct node-to-node streaming between NoC-attached accelerators.
CMD_STREAM_DATA                      = 59  # Node -> Node (Req class): zero-copy stream data token

# Fabric-wide store acknowledgement (#382): destination memory home returns
# CMD_STORE_ACK on Resp VC when a remote CMD_STORE_REQUEST with
# opaque[STORE_ACK_OPAQUE_BIT] == 1 commits to its SPM bank.
CMD_STORE_ACK                        = 60  # MemHome -> Producer (Resp class): store committed
STORE_ACK_OPAQUE_BIT                 = 7   # MSB of 8-bit opaque requests CMD_STORE_ACK
JOB_EPOCH_NBITS                      = 7   # Low 7 bits of opaque carry job/epoch id (#383)

CMD_SYMBOL_DICT = {
  CMD_LAUNCH:                           "(LAUNCH_KERNEL)",
  CMD_PAUSE:                            "(PAUSE_EXECUTION)",
  CMD_TERMINATE:                        "(TERMINATE_EXECUTION)",
  CMD_CONFIG:                           "(PRELOADING_KERNEL_CONFIG)",
  CMD_CONFIG_PROLOGUE_FU:               "(PRELOADING_PROLOGUE_FU)",
  CMD_CONFIG_PROLOGUE_FU_CROSSBAR:      "(PRELOADING_PROLOGUE_FU_CROSSBAR)",
  CMD_CONFIG_PROLOGUE_ROUTING_CROSSBAR: "(PRELOADING_PROLOGUE_ROUTING_CROSSBAR)",
  CMD_CONFIG_TOTAL_CTRL_COUNT:          "(PRELOAD_CONFIG_COUNT)",
  CMD_CONFIG_COUNT_PER_ITER:            "(PRELOAD_CONFIG_COUNT_PER_ITER)",
  CMD_CONFIG_CTRL_LOWER_BOUND:          "(PRELOAD_CONFIG_LOWER_ADDR)",
  CMD_LOAD_REQUEST:                     "(LOAD_REQUEST)",
  CMD_LOAD_RESPONSE:                    "(LOAD_RESPONSE)",
  CMD_STORE_REQUEST:                    "(STORE_REQUEST)",
  CMD_CONST:                            "(CONST_DATA)",
  CMD_COMPLETE:                         "(COMPLETE_EXECUTION)",
  CMD_RESUME:                           "(RESUME_EXECUTION)",
  CMD_RECORD_PHI_ADDR:                  "(RECORD_TARGET_PHI_CONST_CTRL_MEM_ADDR)",
  CMD_GLOBAL_REDUCE_COUNT:              "(GLOBAL_REDUCE_COUNT)",
  CMD_GLOBAL_REDUCE_ADD:                "(GLOBAL_REDUCE_ADD)",
  CMD_GLOBAL_REDUCE_MUL:                "(GLOBAL_REDUCE_MUL)",
  CMD_GLOBAL_REDUCE_ADD_RESPONSE:       "(GLOBAL_REDUCE_ADD_RESPONSE)",
  CMD_GLOBAL_REDUCE_MUL_RESPONSE:       "(GLOBAL_REDUCE_MUL_RESPONSE)",
  CMD_PRESERVE:                         "(PRESERVE_ACCUMULATED_VALUE)",
  CMD_CONFIG_STREAMING_LD_START_ADDR:   "(STREAMING_LD_START_ADDR)",
  CMD_CONFIG_STREAMING_LD_STRIDE:       "(STREAMING_LD_STRIDE)",
  CMD_CONFIG_STREAMING_LD_END_ADDR:     "(STREAMING_LD_END_ADDR)",
  CMD_UPDATE_COUNTER_SHADOW_VALUE:      "(UPDATE_COUNTER_SHADOW_REGISTER)",
  CMD_RESET_LEAF_COUNTER:               "(RESET_LEAF_COUNTER)",
  CMD_CONFIG_LOOP_LOWER:                "(CONFIG_LOOP_LOWER)",
  CMD_CONFIG_LOOP_UPPER:                "(CONFIG_LOOP_UPPER)",
  CMD_CONFIG_LOOP_STEP:                 "(CONFIG_LOOP_STEP)",
  CMD_LEAF_COUNTER_COMPLETE:            "(LEAF_COUNTER_COMPLETE)",
  CMD_LC_CONFIG_LOWER:                  "(LC_CONFIG_CCU_LOWER)",
  CMD_LC_CONFIG_UPPER:                  "(LC_CONFIG_CCU_UPPER)",
  CMD_LC_CONFIG_STEP:                   "(LC_CONFIG_CCU_STEP)",
  CMD_LC_CONFIG_CHILD_COUNT:            "(LC_CONFIG_CCU_CHILD_COUNT)",
  CMD_LC_CONFIG_TARGET:                 "(LC_CONFIG_CCU_TARGET)",
  CMD_LC_CONFIG_PARENT:                 "(LC_CONFIG_CCU_PARENT)",
  CMD_LC_LAUNCH:                        "(LC_LAUNCH)",
  CMD_LC_SYNC_VALUE:                    "(LC_SYNC_VALUE)",
  CMD_LC_CHILD_COMPLETE:                "(LC_CHILD_COMPLETE)",
  CMD_LC_CHILD_RESET:                   "(LC_CHILD_RESET)",
  CMD_LC_ALL_COMPLETE:                  "(LC_ALL_COMPLETE)",
  CMD_CONFIG_GEP_STRIDE:                "(CONFIG_GEP_STRIDE)",
  CMD_DMA_CONFIG_DRAM_ADDR_LO:          "(DMA_CONFIG_DRAM_ADDR_LO)",
  CMD_DMA_CONFIG_DRAM_ADDR_HI:          "(DMA_CONFIG_DRAM_ADDR_HI)",
  CMD_DMA_CONFIG_SPM_ADDR:              "(DMA_CONFIG_SPM_ADDR)",
  CMD_DMA_CONFIG_BYTES:                 "(DMA_CONFIG_BYTES)",
  CMD_DMA_CONFIG_TAG:                   "(DMA_CONFIG_TAG)",
  CMD_DMA_MVIN:                         "(DMA_MVIN)",
  CMD_DMA_MVOUT:                        "(DMA_MVOUT)",
  CMD_DMA_DONE:                         "(DMA_DONE)",
  CMD_IM2COL_LAUNCH:                    "(IM2COL_LAUNCH)",
  CMD_IM2COL_H:                         "(IM2COL_H)",
  CMD_IM2COL_W:                         "(IM2COL_W)",
  CMD_IM2COL_KH:                        "(IM2COL_KH)",
  CMD_IM2COL_KW:                        "(IM2COL_KW)",
  CMD_IM2COL_LOG2_STRIDE:               "(IM2COL_LOG2_STRIDE)",
  CMD_IM2COL_DST_SRAM_BASE:             "(IM2COL_DST_SRAM_BASE)",
  CMD_STREAM_DATA:                      "(STREAM_DATA)",
  CMD_STORE_ACK:                        "(STORE_ACK)",
}


"""
=========================================================================
common.py
=========================================================================
Author : Cheng Tan
  Date : Dec 24, 2022
"""

# Constants for port index.
PORT_INDEX_NORTH     = 0
PORT_INDEX_SOUTH     = 1
PORT_INDEX_WEST      = 2
PORT_INDEX_EAST      = 3
PORT_INDEX_NORTHWEST = 4
PORT_INDEX_NORTHEAST = 5
PORT_INDEX_SOUTHEAST = 6
PORT_INDEX_SOUTHWEST = 7
PORT_INDEX_DIRECTION_COUNTS = 8

# A tile has PORT_INDEX_DIRECTION_COUNTS data ports. Links between
# non-adjacent tiles ("express links") take ports their tile leaves unused, so the
# number of distinct neighbor offsets a tile links to is capped. The cap comes
# from the architecture file (cgra_defaults.max_ports_per_tile, which Neura and
# CGRA-Flow read too); this is its default and its upper bound.
MAX_TILE_PORTS = PORT_INDEX_DIRECTION_COUNTS

# (dx, dy) offset of the neighbor each compass port faces (x right, y up).
PORT_INDEX_OFFSETS = {
  PORT_INDEX_NORTH:     ( 0,  1),
  PORT_INDEX_SOUTH:     ( 0, -1),
  PORT_INDEX_WEST:      (-1,  0),
  PORT_INDEX_EAST:      ( 1,  0),
  PORT_INDEX_NORTHWEST: (-1,  1),
  PORT_INDEX_NORTHEAST: ( 1,  1),
  PORT_INDEX_SOUTHEAST: ( 1, -1),
  PORT_INDEX_SOUTHWEST: (-1, -1),
}
OFFSET_TO_PORT_INDEX = {offset: idx for idx, offset in PORT_INDEX_OFFSETS.items()}
PORT_INDEX_NAMES = {
  PORT_INDEX_NORTH:     'NORTH',
  PORT_INDEX_SOUTH:     'SOUTH',
  PORT_INDEX_WEST:      'WEST',
  PORT_INDEX_EAST:      'EAST',
  PORT_INDEX_NORTHWEST: 'NORTHWEST',
  PORT_INDEX_NORTHEAST: 'NORTHEAST',
  PORT_INDEX_SOUTHEAST: 'SOUTHEAST',
  PORT_INDEX_SOUTHWEST: 'SOUTHWEST',
}

def port_name(dx, dy):
  """Returns the name Neura gives the port facing offset (dx, dy): a compass
  name for adjacent tiles, "X<dx>Y<dy>" (e.g. "X2Y0", "X-2Y0") otherwise."""
  assert (dx, dy) != (0, 0), "A port must lead to another tile."
  idx = OFFSET_TO_PORT_INDEX.get((dx, dy))
  if idx is not None:
    return PORT_INDEX_NAMES[idx]
  return f"X{dx}Y{dy}"

# Constants for routing directions.
PORT_NAH = 0
PORT_NORTH     = PORT_INDEX_NORTH + 1
PORT_SOUTH     = PORT_INDEX_SOUTH + 1
PORT_WEST      = PORT_INDEX_WEST + 1
PORT_EAST      = PORT_INDEX_EAST + 1
PORT_NORTHWEST = PORT_INDEX_NORTHWEST + 1
PORT_NORTHEAST = PORT_INDEX_NORTHEAST + 1
PORT_SOUTHEAST = PORT_INDEX_SOUTHEAST + 1
PORT_SOUTHWEST = PORT_INDEX_SOUTHWEST + 1

PORT_INDEX_ROUTING_CROSSBAR = 0
PORT_INDEX_FU_CROSSBAR = 1
PORT_INDEX_CONST = 2

PORT_ROUTING_CROSSBAR = PORT_INDEX_ROUTING_CROSSBAR + 1
PORT_FU_CROSSBAR = PORT_INDEX_FU_CROSSBAR + 1
PORT_CONST = PORT_INDEX_CONST + 1

LINK_NO_MEM   = 0
LINK_FROM_MEM = 1
LINK_TO_MEM   = 2

# Constant for maximum control-message count.
MAX_CTRL_COUNT = 1024

# Constant for prologue max count.
PROLOGUE_MAX_COUNT = 7

# Constant for number of inports on the controller xbar towards NoC.
# Crossbar with 7 inports (load and store requests towards remote
# memory, load response from local memory, ctrl&data packet from cpu,
# command signal from inter-tile, i.e., intra-cgra -- ring,
# global reduce unit, and preload packets from an im2col engine) and
# 1 outport (only allow one request be sent out per cycle).
CONTROLLER_CROSSBAR_INPORTS = 7

# Named indices of the inports on the controller xbar. Kept alongside
# CONTROLLER_CROSSBAR_INPORTS so any producer (ControllerRTL or a
# peripheral tie-off site) reads them from a single source of truth.
kLoadRequestInportIdx    = 0
kLoadResponseInportIdx   = 1
kStoreRequestInportIdx   = 2
kFromCpuCtrlAndDataIdx   = 3
kFromInterTileRingIdx    = 4
kFromReduceUnitIdx       = 5
kFromIm2colIdx           = 6

# Inter-CGRA NoC virtual channel assignment (#397) and default flit width (#59).
# Class ordering is strictly acyclic (Ctrl / Req -> Resp -> sink) so
# response delivery can never be blocked by saturated request buffers.
NOC_NUM_VCS    = 3
NOC_FLIT_WIDTH = 64  # Default inter-CGRA multi-flit link width (bits)
kVcCtrl        = 0   # Control (CONFIG, CONST, LAUNCH, COMPLETE, REDUCE_REQ)
kVcReq         = 1   # Requests (LOAD_REQUEST, STORE_REQUEST, STREAM_DATA)
kVcResp        = 2   # Responses (LOAD_RESPONSE, GLOBAL_REDUCE_*_RESPONSE)


def noc_vc_of_class( msg_class, num_noc_vcs ):
  assert num_noc_vcs in ( 1, 2, 3 ), \
      'num_noc_vcs must be 1 (legacy), 2 (ctrl+req/resp), or 3 (ctrl/req/resp)'
  if num_noc_vcs == 1:
    return 0
  if num_noc_vcs == 2:
    return 1 if msg_class == kVcResp else 0
  return msg_class

GLOBAL_REDUCE_MAX_COUNT = 4

# Number of reductions the global reduce unit tracks at once; the ctrl
# word's reduce_id must be able to index all of them.
GLOBAL_REDUCE_NUM_ENTRIES = 4

# Cgra Topology
MESH = "Mesh"
KING_MESH = "KingMesh"

# Register cluster read direction enums
READ_TOWARDS_NOTHING      = 0
READ_TOWARDS_FU           = 1
READ_TOWARDS_ROUTING_XBAR = 2
READ_TOWARDS_BOTH         = 3

############################
# Constants for DMA engine.
############################
# DMA Move In and Out
# DMA_MVIN  : DRAM -> DMA Engine -> SPM
# DMA_MVOUT : SPM -> DMA Engine -> DRAM
DMA_MVIN  = 0
DMA_MVOUT = 1

# 1 byte = 8 bits
CHAR_BIT = 8

# State machine definitions of DMA engine.
from pymtl3 import mk_bits
StateType = mk_bits( 4 )
STATE_DMA_IDLE          = StateType( 0 ) # Waiting for a new DMA command
STATE_DMA_MVIN_REQ      = StateType( 1 ) # MVIN: Issuing DRAM read request
STATE_DMA_MVIN_RESP     = StateType( 2 ) # MVIN: Waiting for DRAM read response
STATE_DMA_MVIN_WRITE    = StateType( 3 ) # MVIN: Writing unpacked words to SPM
STATE_DMA_MVOUT_READ    = StateType( 4 ) # MVOUT: Issuing SPM read request
STATE_DMA_MVOUT_RESP    = StateType( 5 ) # MVOUT: Receiving SPM read response and packing
STATE_DMA_MVOUT_WRITE   = StateType( 6 ) # MVOUT: Issuing DRAM write request
STATE_DMA_MVOUT_WAIT    = StateType( 7 ) # MVOUT: Waiting for DRAM write response
STATE_DMA_DONE          = StateType( 8 ) # Signaling command completion

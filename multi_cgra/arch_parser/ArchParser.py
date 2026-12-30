import yaml
from .MultiCgraParam import MultiCgraParam
from ...lib.util.cgra.DataSPM import DataSPM
from ...lib.util.cgra.Tile import Tile
from .ParamCGRA import ParamCGRA
from ...lib.util.common import MAX_TILE_PORTS
from ...lib.util.cgra.cgra_helper import *
from ..Im2colNoCNodeRTL import Im2colNoCNodeRTL
import copy
import functools


# Registry mapping YAML `accel_kind` names to pluggable NoC node factories.
ACCEL_NODE_REGISTRY = {
    "im2col": Im2colNoCNodeRTL,
}


def register_accel_node(kind: str, factory):
    """Registers a custom NoC accelerator node factory under `kind`.

    The factory is called as
    `factory(NocPktType, rows, cols, controller2addr_map, idTo2d_map,
    num_noc_vcs = N)` and must expose the same NoC interface shape as
    ControllerRTL: scalar recv/send_to_inter_cgra_noc when N == 1, per-VC
    lists otherwise (see NoCAccelWrapperRTL). A factory used with
    `data_mode: local_spm` must also accept `local_spm_words = W` and then
    build a memory-home node (#411; see MeshMultiCgraTemplateRTL)."""
    ACCEL_NODE_REGISTRY[kind] = factory


# Where an accelerator node's data lives:
#   noc_spm   - in other nodes' SPMs, reached over the NoC (memory master
#               only; the node has no controller2addr_map entry)
#   local_spm - in its own globally addressable SPM of `spm_words` words
#               (memory home; the node gets a controller2addr_map entry)
ACCEL_DATA_MODES = ("noc_spm", "local_spm")


class ArchParser:
    def __init__(self, yaml_file: str):
        with open(yaml_file, "r") as f:
            self.yaml_data = yaml.safe_load(f)

        self.cgra_rows = self.yaml_data["multi_cgra_defaults"]["rows"]
        self.cgra_columns = self.yaml_data["multi_cgra_defaults"]["columns"]
        self.per_cgra_rows = self.yaml_data["cgra_defaults"]["rows"]
        self.per_cgra_columns = self.yaml_data["cgra_defaults"]["columns"]
        self.num_registers = self.yaml_data["tile_defaults"]["num_registers"]
        self.fu_types = self.yaml_data["tile_defaults"]["fu_types"]
        self.num_cgras = self.cgra_rows * self.cgra_columns
        # map of cgra_id to its shape: (per_cgra_rows, per_cgra_columns)
        self.id2shape_map = None

    def parse_accel_nodes(self) -> dict[int, dict]:
        """Parses `node_overrides` entries with `node_type: accelerator`."""
        accel_nodes = {}
        for override in self.yaml_data.get("node_overrides", []):
            if override.get("node_type", "cgra") != "accelerator":
                continue
            node_id = override["cgra_y"] * self.cgra_columns + override["cgra_x"]
            # Any slot, node 0 included, may be an accelerator: the host tap
            # shares router 0 with whatever node sits there (#412).
            data_mode = override.get("data_mode", "noc_spm")
            if data_mode not in ACCEL_DATA_MODES:
                raise ValueError(
                    f"node {node_id}: data_mode is {data_mode!r}, expected "
                    f"one of {ACCEL_DATA_MODES}")
            spm_words = override.get("spm_words")
            if data_mode == "local_spm" and (
                    not isinstance(spm_words, int) or spm_words < 2 or
                    spm_words & (spm_words - 1)):
                raise ValueError(
                    f"node {node_id}: data_mode local_spm needs spm_words, a "
                    f"power of 2 >= 2 (got {spm_words!r})")
            accel_nodes[node_id] = {
                "cgra_x": override["cgra_x"],
                "cgra_y": override["cgra_y"],
                "accel_kind": override["accel_kind"],
                "ops": override.get("ops", []),
                "csr_map": override.get("csr_map", {}),
                "data_mode": data_mode,
                "spm_words": spm_words if data_mode == "local_spm" else 0,
            }
        return accel_nodes

    def build_node_factories(self, extra_registry = None) -> dict:
        """Resolves parsed accelerator nodes to `id2node_factory` for MeshMultiCgraTemplateRTL."""
        registry = dict(ACCEL_NODE_REGISTRY)
        if extra_registry:
            registry.update(extra_registry)
        factories = {}
        for node_id, spec in self.parse_accel_nodes().items():
            kind = spec["accel_kind"]
            if kind not in registry:
                raise KeyError(
                    f"Unknown accel_kind '{kind}' for node {node_id}. "
                    f"Registered kinds: {sorted(registry.keys())}"
                )
            factory = registry[kind]
            if spec["data_mode"] == "local_spm":
                factory = functools.partial(
                    factory, local_spm_words=spec["spm_words"])
            factories[node_id] = factory
        return factories

    def build_controller2addr_map(self, words_per_node: int) -> dict:
        """Returns controller2addr_map for MeshMultiCgraTemplateRTL.

        Every memory-owning slot (each CGRA and each `local_spm`
        accelerator) gets one power-of-2 region aligned to its own size;
        `noc_spm` accelerators get no entry.

        - A CGRA, or a `local_spm` node with spm_words <= words_per_node,
          sits at node_id * words_per_node, as before. CGRA addresses
          therefore never depend on accelerator sizes.
        - A `local_spm` node with spm_words > words_per_node does not fit
          in its own slot. It goes above every slot
          (num_cgras * words_per_node), aligned up to its size, in node
          order.

        data_mem_size_global must cover the highest address; see
        `addr_space_words`."""
        assert words_per_node >= 1 and \
            (words_per_node & (words_per_node - 1)) == 0, \
            f"words_per_node ({words_per_node}) must be a power of 2"
        accel_nodes = self.parse_accel_nodes()
        addr_map = {}
        big_nodes = []
        for node_id in range(self.num_cgras):
            spec = accel_nodes.get(node_id)
            if spec is not None and spec["data_mode"] != "local_spm":
                continue
            size = words_per_node if spec is None else spec["spm_words"]
            if size > words_per_node:
                big_nodes.append((node_id, size))
                continue
            base = node_id * words_per_node
            addr_map[node_id] = [base, base + size - 1]
        cursor = self.num_cgras * words_per_node
        for node_id, size in big_nodes:
            base = -(-cursor // size) * size
            addr_map[node_id] = [base, base + size - 1]
            cursor = base + size
        return addr_map

    @staticmethod
    def addr_space_words(controller2addr_map: dict) -> int:
        """Smallest power-of-2 data_mem_size_global that holds every
        region of `controller2addr_map`."""
        top = max(hi for _, hi in controller2addr_map.values()) + 1
        return 1 << (top - 1).bit_length()

    def parse_dataSPM(self) -> dict[int, DataSPM]:
        if self.id2shape_map is None:
            raise ValueError("id2shape_map is not parsed yet.")
        id2dataSPM = {}
        for id in range(self.num_cgras):
            per_cgra_rows, per_cgra_columns = self.id2shape_map[id]
            data_mem_num_rd_tiles = per_cgra_rows + per_cgra_columns - 1
            data_mem_num_wr_tiles = per_cgra_rows + per_cgra_columns - 1
            id2dataSPM[id] = DataSPM(data_mem_num_rd_tiles, data_mem_num_wr_tiles)
        return id2dataSPM

    def parse_tiles(self):
        """
        Parse the tiles in one CGRA.
        We should consider the case of heterogeneous CGRA.
        """
        # map of cgra_id to tiles.
        id2tiles_map = {i: [] for i in range(self.num_cgras)}
        # default tiles.
        for i in range(self.num_cgras):
            """
            Mapping way of tiles in a single CGRA (Cartesian coordinate system):
            ^
            |   y increases upward: 0 at the bottom, up to `tile_row_num-1` at the top
            |
            |   (x,y)
            +------------------------>
            0                        x increases to the right: 0 at the left, up to `tile_column_num-1` at the right

            CGRA i
            ^
            |   tile6    tile7    tile8
            |   tile3    tile4    tile5
            |   tile0    tile1    tile2
            +------------------------>
            id2tiles_map[i] = [[tile0, tile1, tile2], [tile3, tile4, tile5], [tile6, tile7, tile8]]
            """
            for y in range(self.per_cgra_rows):
                id2tiles_map[i].append([])
                for x in range(self.per_cgra_columns):
                    id2tiles_map[i][y].append(
                        Tile(x, y, self.num_registers, self.fu_types)
                    )

        if "cgra_overrides" in self.yaml_data:
            for override in self.yaml_data["cgra_overrides"]:
                cgra_id = (
                    override["cgra_y"] * self.cgra_columns + override["cgra_x"]
                )
                override_tiles = []
                for y in range(override["rows"]):
                    override_tiles.append([])
                    for x in range(override["columns"]):
                        """
                        Mapping way of tiles in a single CGRA (Cartesian coordinate system):
                        ^
                        |   y increases upward: 0 at the bottom, up to `override["rows"]-1` at the top
                        |
                        |   (x,y)
                        +------------------------>
                        0                        x increases to the right: 0 at the left, up to `override["columns"]-1` at the right
                        """
                        override_tiles[y].append(
                            Tile(x, y, self.num_registers, self.fu_types)
                        )
                id2tiles_map[cgra_id] = override_tiles

        return id2tiles_map

    def parse_cgras(self):
        """
        Parse the CGRAs in the architecture file.
        Returns a list of ParamCGRA objects.
        Return list: e.g., 3x3 multi-cgra, cgras = [[cgra0, cgra1, cgra2], [cgra3, cgra4, cgra5], [cgra6, cgra7, cgra8]]
        """
        # Restricted by ControllerRTL.
        assert (
            self.cgra_rows <= self.cgra_columns
        ), "cgra_rows must be less than or equal to cgra_columns."
        # Restricted by data_mem_size_global(the power of 2).
        assert (self.num_cgras & (self.num_cgras - 1)) == 0, "num_cgras must be the power of 2."
        # cgra id to tiles map.
        id2tiles_map = self.parse_tiles()
        # Map of each CGRA id to its shape: (per_cgra_rows, per_cgra_columns)
        id2shape_map = {
            cgra_id: (len(id2tiles_map[cgra_id]), len(id2tiles_map[cgra_id][0]))
            for cgra_id in range(self.num_cgras)
        }
        self.id2shape_map = id2shape_map

        # cgra id to valid links.
        id2validLinks = {}
        # cgra id to valid tiles.
        id2validTiles = {}

        # Intra-CGRA topology: "mesh" leaves out the diagonal links. Without it
        # every tile gets all eight (king-mesh) links, as before.
        base_topology = self.yaml_data["cgra_defaults"].get("base_topology")
        for id in range(self.num_cgras):
            tiles0 = copy.deepcopy(id2tiles_map[id])
            links0 = get_links(tiles0, base_topology)
            # Flattens the tiles to a 1D list from left to right.
            # e.g., [[tile0, tile1], [tile2, tile3]] -> [tile0, tile1, tile2, tile3]
            tiles0_flat = [t for row in tiles0 for t in row]

            id2validLinks[id] = links0
            id2validTiles[id] = tiles0_flat

        accel_nodes = self.parse_accel_nodes()
        # Iterates id2validTiles to enable boundary ports (treat accelerator
        # nodes as (0, 0) so adjacent CGRAs disable boundary ports facing them).
        boundary_shape_map = {
            cid: (0, 0) if cid in accel_nodes else shape
            for cid, shape in id2shape_map.items()
        }
        for cgra_id, tiles_flat in id2validTiles.items():
            if cgra_id in accel_nodes:
                continue
            configure_boundary_ports(
                cgra_id,
                tiles_flat,
                self.cgra_rows,
                self.cgra_columns,
                boundary_shape_map,
            )

        id2dataSPM = self.parse_dataSPM()
        ctrlMemSize = self.yaml_data["cgra_defaults"]["configMemSize"]
        # Hardware limit on ports per tile. Neura and CGRA-Flow read the same
        # field, so the compiler, the UI and the RTL check one number. The RTL
        # has MAX_TILE_PORTS port slots per tile, so the limit cannot exceed it.
        max_ports = self.yaml_data["cgra_defaults"].get("max_ports_per_tile",
                                                       MAX_TILE_PORTS)
        if not isinstance(max_ports, int) or not 1 <= max_ports <= MAX_TILE_PORTS:
            raise ValueError(
                f"cgra_defaults.max_ports_per_tile is {max_ports!r}, but VectorCGRA "
                f"tiles support 1 to {MAX_TILE_PORTS} ports")
        id2ctrlMemSize_map = {id: ctrlMemSize for id in range(self.num_cgras)}

        cgras = []
        for y in range(self.cgra_rows):
            cgras.append([])
            for x in range(self.cgra_columns):
                id = y * self.cgra_columns + x
                cgras[y].append(
                    ParamCGRA(
                        id2shape_map[id][0],
                        id2shape_map[id][1],
                        id2validTiles[id],
                        id2validLinks[id],
                        id2dataSPM[id],
                        id2ctrlMemSize_map[id],
                        max_ports = max_ports,
                    )
                )

        # Overrides the tiles.
        if "tile_overrides" in self.yaml_data:
            data = self.yaml_data["tile_overrides"]
            for override in data:
                fu_types = [] if not override["existence"] else override["fu_types"]
                cgras[override["cgra_y"]][override["cgra_x"]].overrideTiles(
                    override["tile_x"],
                    override["tile_y"],
                    fu_types,
                    override["existence"],
                )

        # Overrides the links.
        if "link_overrides" in self.yaml_data:
            data = self.yaml_data["link_overrides"]
            for override in data:
                # Neura's single-CGRA format leaves out the CGRA coordinates.
                src_cgra_x = override.get("src_cgra_x", 0)
                src_cgra_y = override.get("src_cgra_y", 0)
                if (
                    src_cgra_x == override.get("dst_cgra_x", 0)
                    and src_cgra_y == override.get("dst_cgra_y", 0)
                ):
                    cgras[src_cgra_y][src_cgra_x].overrideLinks(
                        override["src_tile_x"],
                        override["src_tile_y"],
                        override["dst_tile_x"],
                        override["dst_tile_y"],
                        override["existence"],
                    )

        # Assigns ports to express links and checks the per-tile port limit.
        for row in cgras:
            for cgra in row:
                cgra.finalizeLinks()
        return cgras

    def parse_multi_cgra_param(self):
        cgras = self.parse_cgras()
        return MultiCgraParam(self.cgra_rows, self.cgra_columns, cgras)

    def get_simplest_cgra_param(self) -> ParamCGRA:
        """
        Returns the simplest(has the least number of tiles) CGRA parameter.
        """
        cgras = self.parse_cgras()
        # set of (cgra_id, cgra)
        cgras_item = (
            (y * self.cgra_columns + x, cgras[y][x])
            for y in range(self.cgra_rows)
            for x in range(self.cgra_columns)
        )
        # Finds the cgra which has the least number of tiles.
        cgra_id, simplest_cgra = min(cgras_item, key=lambda item: item[1].getTileNum())

        tiles = simplest_cgra.tiles
        # Disables the boundary ports of a single cgra.
        configure_boundary_ports(
            cgra_id,
            tiles,
            self.cgra_rows,
            self.cgra_columns,
            self.id2shape_map,
            False,
        )

        return ParamCGRA(
            simplest_cgra.rows,
            simplest_cgra.columns,
            tiles,
            simplest_cgra.links,
            simplest_cgra.dataSPM,
            simplest_cgra.configMemSize,
            simplest_cgra.port_maps,
            simplest_cgra.max_ports,
        )

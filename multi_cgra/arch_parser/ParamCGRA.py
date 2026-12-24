from ...lib.util.cgra.Link import Link
from ...lib.util.common import (MAX_TILE_PORTS, OFFSET_TO_PORT_INDEX,
                                PORT_INDEX_EAST, PORT_INDEX_NORTH,
                                PORT_INDEX_OFFSETS, PORT_INDEX_SOUTH,
                                PORT_INDEX_WEST, port_name)


class ParamCGRA:
    def __init__(self, rows, columns, tiles, links, dataSPM, configMemSize,
                 port_maps = None, max_ports = MAX_TILE_PORTS):
        self.rows = rows
        self.columns = columns
        self.tiles = tiles
        self.links = links
        self.dataSPM = dataSPM
        self.configMemSize = configMemSize
        # Per-tile port limit from the architecture file
        # (cgra_defaults.max_ports_per_tile); at most MAX_TILE_PORTS.
        self.max_ports = max_ports
        # (tile_x, tile_y) -> {port name: port index} for the ports that multi-hop
        # links (links between non-adjacent tiles) use. Compass ports keep
        # their fixed indices and are not listed. Filled by finalizeLinks().
        self.port_maps = port_maps if port_maps is not None else {}

    def getValidTiles(self):
        return self.tiles

    def getValidLinks(self):
        return self.links

    def overrideTiles(self, tile_x, tile_y, operations, existence):
        row = tile_y
        col = tile_x
        self.tiles[row * self.columns + col].override(operations, existence)

    def overrideLinks(self, src_tile_x, src_tile_y, dst_tile_x, dst_tile_y, existence):
        # Finds the link and sets the disabled status.
        for link in self.links:
            #  handles the link from dataSPM to the 1st column of tiles.
            # `src_tile_x = src_tile_y = -1` indicates the source of the link is dataSPM.
            if link.isFromMem():
                if src_tile_x == -1 and src_tile_y == -1 and link.memPort == dst_tile_y:
                    link.disabled = not existence
                    link.validatePorts()
                    return
                else:
                    continue

            #  handles the link from the 1st column of tiles to dataSPM.
            # `dst_tile_x = dst_tile_y = -1` indicates the destination of the link is dataSPM.
            if link.isToMem():
                if dst_tile_x == -1 and dst_tile_y == -1 and link.memPort == src_tile_y:
                    link.disabled = not existence
                    link.validatePorts()
                    return
                else:
                    continue

            # handles the link between tiles.
            if (link.srcTile.dimX == src_tile_x and link.srcTile.dimY == src_tile_y and
                    link.dstTile.dimX == dst_tile_x and link.dstTile.dimY == dst_tile_y):
                if link.disabled != (not existence):
                    link.disabled = not existence
                    # A multi-hop link gets its ports in finalizeLinks().
                    if link.srcPort is not None:
                        link.validatePorts()
                return

        # No link connects these tiles yet: creates one when it should exist.
        if not existence:
            return
        if -1 in (src_tile_x, src_tile_y, dst_tile_x, dst_tile_y):
            raise ValueError("link_overrides can only add links between tiles; "
                             "memory links are fixed by the CGRA shape.")
        src_tile = self.getTile(src_tile_x, src_tile_y)
        dst_tile = self.getTile(dst_tile_x, dst_tile_y)
        if src_tile is None or dst_tile is None or src_tile.disabled or dst_tile.disabled:
            raise ValueError(f"link_overrides adds a link ({src_tile_x}, {src_tile_y}) -> "
                             f"({dst_tile_x}, {dst_tile_y}) whose end tile does not exist.")
        dx = dst_tile_x - src_tile_x
        dy = dst_tile_y - src_tile_y
        if (dx, dy) == (0, 0):
            raise ValueError(f"link_overrides links tile ({src_tile_x}, {src_tile_y}) to itself.")
        link = Link(src_tile, dst_tile, None, None)
        if (dx, dy) in OFFSET_TO_PORT_INDEX:
            # A link between adjacent tiles uses the compass ports.
            link.srcPort = OFFSET_TO_PORT_INDEX[(dx, dy)]
            link.dstPort = OFFSET_TO_PORT_INDEX[(-dx, -dy)]
            link.validatePorts()
        # Otherwise it is a multi-hop link; finalizeLinks() assigns its ports.
        self.links.append(link)

    def getTile(self, tile_x, tile_y):
        """Returns the tile at (tile_x, tile_y), or None outside the CGRA."""
        if 0 <= tile_x < self.columns and 0 <= tile_y < self.rows:
            return self.tiles[tile_y * self.columns + tile_x]
        return None

    def _reservedPorts(self, tile):
        """Cardinal ports facing the CGRA edge, kept for the data memory and
        inter-CGRA connections."""
        reserved = set()
        if tile.dimX == 0:
            reserved.add(PORT_INDEX_WEST)
        if tile.dimX == self.columns - 1:
            reserved.add(PORT_INDEX_EAST)
        if tile.dimY == 0:
            reserved.add(PORT_INDEX_SOUTH)
        if tile.dimY == self.rows - 1:
            reserved.add(PORT_INDEX_NORTH)
        return reserved

    def finalizeLinks(self):
        """
        Assigns ports to multi-hop links and checks the per-tile port limit.

        A tile may link to at most self.max_ports distinct neighbor offsets
        (in either direction), each taking one of the MAX_TILE_PORTS port
        slots; max_ports caps the count, not the slot index. Adjacent
        neighbors use their compass port,
        and the cardinal ports facing the CGRA edge are reserved. A multi-hop link of
        offset k * (compass direction) prefers that compass port if it is free;
        otherwise it takes the lowest free port. Neura applies the same rule, so
        an architecture is either accepted or rejected by both.
        """
        def is_tile_link(link):
            return (not link.disabled and not link.isToMem() and not link.isFromMem()
                    and link.srcTile is not None and link.dstTile is not None)

        def offset(link):
            return (link.dstTile.dimX - link.srcTile.dimX,
                    link.dstTile.dimY - link.srcTile.dimY)

        # A multi-hop link that was added and then disabled never gets ports.
        self.links = [l for l in self.links
                      if not (l.disabled and l.srcPort is None and not l.isToMem() and not l.isFromMem())]
        multi_hop_links = [l for l in self.links if is_tile_link(l) and l.srcPort is None]
        # Disabled tiles stay in the fabric with their links, so they and
        # their neighbors keep those ports.
        used = {}
        multi_hop_offsets = {}
        for tile in self.tiles:
            used[(tile.dimX, tile.dimY)] = set(self._reservedPorts(tile))
            multi_hop_offsets[(tile.dimX, tile.dimY)] = set()
        for link in self.links:
            if is_tile_link(link) and link.srcPort is not None:
                used[(link.srcTile.dimX, link.srcTile.dimY)].add(link.srcPort)
                used[(link.dstTile.dimX, link.dstTile.dimY)].add(link.dstPort)
        for link in multi_hop_links:
            dx, dy = offset(link)
            multi_hop_offsets[(link.srcTile.dimX, link.srcTile.dimY)].add((dx, dy))
            multi_hop_offsets[(link.dstTile.dimX, link.dstTile.dimY)].add((-dx, -dy))

        errors = []
        self.port_maps = {}
        for coord in sorted(used):
            ports = used[coord]
            offsets = {PORT_INDEX_OFFSETS[p] for p in ports} | multi_hop_offsets[coord]
            if len(offsets) > self.max_ports:
                names = " ".join(port_name(dx, dy) for dx, dy in sorted(offsets))
                errors.append(f"Tile {coord} needs {len(offsets)} ports, but a tile has "
                              f"{self.max_ports} (edge-facing cardinal ports are reserved): {names}")
                continue
            port_map = {}
            for dx, dy in sorted(multi_hop_offsets[coord]):
                step = max(abs(dx), abs(dy))
                unit = (dx // step, dy // step) if dx % step == 0 and dy % step == 0 else None
                preferred = OFFSET_TO_PORT_INDEX.get(unit)
                if preferred is not None and preferred not in ports:
                    port = preferred
                else:
                    port = min(p for p in range(MAX_TILE_PORTS) if p not in ports)
                ports.add(port)
                port_map[port_name(dx, dy)] = port
            if port_map:
                self.port_maps[coord] = port_map
        if errors:
            raise ValueError("Too many links per tile:\n" + "\n".join(errors))

        for link in multi_hop_links:
            dx, dy = offset(link)
            link.srcPort = self.port_maps[(link.srcTile.dimX, link.srcTile.dimY)][port_name(dx, dy)]
            link.dstPort = self.port_maps[(link.dstTile.dimX, link.dstTile.dimY)][port_name(-dx, -dy)]
            link.validatePorts()

    def getFuNum(self):
        """Returns the total number of valid functional units in the CGRA."""
        return sum(tile.getFuNum() for tile in self.tiles if not tile.disabled)

    def getTileNum(self):
        """Returns the total number of valid tiles in the CGRA."""
        return sum(1 for tile in self.tiles if not tile.disabled)

    def __repr__(self) -> str:
        return f"ParamCGRA(rows={self.rows}, columns={self.columns})"

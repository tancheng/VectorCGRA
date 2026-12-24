"""
==========================================================================
MultiHopLinks_test.py
==========================================================================
Checks how ArchParser builds links between non-adjacent tiles ("multi-hop
links"): port assignment, the mesh/king-mesh base topology, and the per-tile
port limit that Neura enforces with the same rule.
"""
import pytest
import yaml

from ..ArchParser import ArchParser
from ....lib.util.common import *


def write_arch(tmp_path, rows, columns, link_overrides, base_topology = None,
               tile_overrides = None, max_ports = None):
  cgra_defaults = {"rows": rows, "columns": columns, "configMemSize": 8}
  if base_topology is not None:
    cgra_defaults["base_topology"] = base_topology
  if max_ports is not None:
    cgra_defaults["max_ports_per_tile"] = max_ports
  arch = {
    "multi_cgra_defaults": {"rows": 1, "columns": 1},
    "cgra_defaults": cgra_defaults,
    "tile_defaults": {"num_registers": 16, "fu_types": ["add", "mem"]},
    "link_overrides": link_overrides,
  }
  if tile_overrides:
    arch["tile_overrides"] = tile_overrides
  path = tmp_path / "arch.yaml"
  path.write_text(yaml.safe_dump(arch))
  return str(path)


def link(src, dst, existence = True):
  return {"src_tile_x": src[0], "src_tile_y": src[1],
          "dst_tile_x": dst[0], "dst_tile_y": dst[1], "existence": existence}


def tile_links(cgra):
  """(src, dst) -> (srcPort, dstPort) of the enabled tile-to-tile links."""
  return {((l.srcTile.dimX, l.srcTile.dimY), (l.dstTile.dimX, l.dstTile.dimY)):
              (l.srcPort, l.dstPort)
          for l in cgra.links
          if not l.disabled and not l.isToMem() and not l.isFromMem()}


def test_mesh_base_topology_has_no_diagonals(tmp_path):
  mesh = ArchParser(write_arch(tmp_path, 3, 3, [], "mesh")).parse_cgras()[0][0]
  king = ArchParser(write_arch(tmp_path, 3, 3, [])).parse_cgras()[0][0]
  # 3x3: 12 E/W + 12 N/S links, plus 16 diagonal links on the king mesh.
  assert len(tile_links(mesh)) == 24
  assert len(tile_links(king)) == 40


def test_multi_hop_link_ports(tmp_path):
  # Neura's test/arch_spec/architecture_multi_hop_links.yaml: a 4x4 mesh with no
  # links between columns 1 and 2, and multi-hop links (x,y) <-> (x+2,y).
  overrides = []
  for y in range(4):
    overrides += [link((1, y), (2, y), False), link((2, y), (1, y), False)]
    for x in range(2):
      overrides += [link((x, y), (x + 2, y)), link((x + 2, y), (x, y))]
  cgra = ArchParser(write_arch(tmp_path, 4, 4, overrides, "mesh")).parse_cgras()[0][0]

  # (0,0) uses E and N, and W/S are reserved: the multi-hop link takes port 4.
  # (1,0)'s E port is free, so its +2 multi-hop link takes it; (2,0) likewise
  # takes W for its -2 link. (3,0) uses W and N, and E/S are reserved.
  assert cgra.port_maps[(0, 0)] == {"X2Y0": PORT_INDEX_NORTHWEST}
  assert cgra.port_maps[(1, 0)] == {"X2Y0": PORT_INDEX_EAST}
  assert cgra.port_maps[(2, 0)] == {"X-2Y0": PORT_INDEX_WEST}
  assert cgra.port_maps[(3, 0)] == {"X-2Y0": PORT_INDEX_NORTHWEST}

  links = tile_links(cgra)
  assert links[((1, 0), (3, 0))] == (PORT_INDEX_EAST, PORT_INDEX_NORTHWEST)
  assert links[((3, 0), (1, 0))] == (PORT_INDEX_NORTHWEST, PORT_INDEX_EAST)
  assert ((1, 0), (2, 0)) not in links

  # Every port of a tile is used by at most one neighbor offset.
  for tile in cgra.tiles:
    coord = (tile.dimX, tile.dimY)
    out_ports = [p for (src, _), (p, _) in links.items() if src == coord]
    in_ports = [p for (_, dst), (_, p) in links.items() if dst == coord]
    assert len(out_ports) == len(set(out_ports))
    assert len(in_ports) == len(set(in_ports))


def test_port_limit_at_eight(tmp_path):
  # The mesh corner (0,0) uses E and N, and W/S are reserved. Four multi-hop links
  # use the remaining four ports.
  overrides = [link((0, 0), (2, 0)), link((0, 0), (0, 2)),
               link((0, 0), (2, 2)), link((3, 3), (0, 0))]
  cgra = ArchParser(write_arch(tmp_path, 4, 4, overrides, "mesh")).parse_cgras()[0][0]
  assert sorted(cgra.port_maps[(0, 0)].values()) == [4, 5, 6, 7]

  # A fifth one needs a 9th port.
  overrides.append(link((0, 0), (2, 1)))
  with pytest.raises(ValueError, match = r"Tile \(0, 0\) needs 9 ports.*: "
                     r"WEST SOUTH NORTH X0Y2 EAST X2Y0 X2Y1 X2Y2 X3Y3"):
    ArchParser(write_arch(tmp_path, 4, 4, overrides, "mesh")).parse_cgras()


def test_port_limit_from_arch_file(tmp_path):
  # cgra_defaults.max_ports_per_tile lowers the limit: with 6 ports, the
  # corner (E, N, reserved W/S) takes two multi-hop links but not a third.
  overrides = [link((0, 0), (2, 0)), link((0, 0), (0, 2))]
  cgra = ArchParser(write_arch(tmp_path, 4, 4, overrides, "mesh",
                               max_ports = 6)).parse_cgras()[0][0]
  assert cgra.max_ports == 6
  assert len(cgra.port_maps[(0, 0)]) == 2
  assert ArchParser(write_arch(tmp_path, 4, 4, overrides, "mesh", max_ports = 6)
                    ).get_simplest_cgra_param().max_ports == 6

  overrides.append(link((0, 0), (2, 2)))
  with pytest.raises(ValueError, match = r"Tile \(0, 0\) needs 7 ports, but a tile has 6"):
    ArchParser(write_arch(tmp_path, 4, 4, overrides, "mesh",
                          max_ports = 6)).parse_cgras()


@pytest.mark.parametrize("max_ports", [0, 9, "8"])
def test_port_limit_out_of_range(tmp_path, max_ports):
  # The RTL has 8 port slots per tile.
  with pytest.raises(ValueError, match = r"max_ports_per_tile is .* 1 to 8 ports"):
    ArchParser(write_arch(tmp_path, 3, 3, [], "mesh",
                          max_ports = max_ports)).parse_cgras()


def test_king_mesh_interior_tile_is_full(tmp_path):
  overrides = [link((1, 1), (3, 1))]
  with pytest.raises(ValueError, match = r"Tile \(1, 1\) needs 9 ports"):
    ArchParser(write_arch(tmp_path, 4, 4, overrides)).parse_cgras()


def test_adjacent_link_override_uses_compass_ports(tmp_path):
  # Adds back one diagonal of a mesh: it takes the compass ports, not a
  # multi-hop port.
  cgra = ArchParser(write_arch(tmp_path, 3, 3, [link((0, 0), (1, 1))], "mesh")).parse_cgras()[0][0]
  assert tile_links(cgra)[((0, 0), (1, 1))] == (PORT_INDEX_NORTHEAST, PORT_INDEX_SOUTHWEST)
  assert cgra.port_maps == {}


def test_link_to_missing_tile_is_rejected(tmp_path):
  with pytest.raises(ValueError, match = "does not exist"):
    ArchParser(write_arch(tmp_path, 3, 3, [link((0, 0), (5, 0))], "mesh")).parse_cgras()


def test_disabled_tile_keeps_its_links_ports(tmp_path):
  # A disabled tile stays in the fabric with its links: (1,0)'s E port
  # towards the disabled (2,0) stays taken, so X2Y0 moves to a free index.
  disabled = [{"cgra_x": 0, "cgra_y": 0, "tile_x": 2, "tile_y": 0,
               "fu_types": ["add"], "existence": False}]
  ArchParser(write_arch(tmp_path, 3, 3, [], "mesh", disabled)).parse_cgras()
  cgra = ArchParser(write_arch(tmp_path, 3, 4, [link((1, 0), (3, 0)), link((3, 0), (1, 0))],
                               "mesh", disabled)).parse_cgras()[0][0]
  assert cgra.port_maps[(1, 0)]["X2Y0"] not in (PORT_INDEX_EAST, PORT_INDEX_WEST,
                                                PORT_INDEX_NORTH, PORT_INDEX_SOUTH)


def test_multi_hop_link_added_then_removed(tmp_path):
  overrides = [link((0, 0), (2, 0)), link((0, 0), (2, 0), False)]
  cgra = ArchParser(write_arch(tmp_path, 3, 3, overrides, "mesh")).parse_cgras()[0][0]
  assert ((0, 0), (2, 0)) not in tile_links(cgra)
  assert all(l.srcPort is not None for l in cgra.links if not l.isToMem() and not l.isFromMem())
  for tile in cgra.tiles:
    assert None not in tile.invalidOutPorts and None not in tile.invalidInPorts
  assert cgra.port_maps == {}

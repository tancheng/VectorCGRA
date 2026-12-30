"""Determine whether CGRA 0 must collect reductions from other CGRAs."""

from ..tile.TileRTL import has_reduce_fu


def _children(nodes, name):
  return [child for node in nodes if node and node.children
          for key, child in node.children.items()
          if key == name or (child.compiled_re and child.compiled_re.match(name))]


def has_remote_reduce(fabric, cgra_ids, tile_fus):
  # PyMTL elaborates CGRA 0 before its peers. Resolve their tile FuList
  # overrides in set_param order before constructing the collector.
  for index, cid in enumerate(cgra_ids):
    if cid == 0:
      continue
    params = _children([fabric._dsl.param_tree], f"cgra[{index}]")
    for tile, fus in enumerate(tile_fus(cid)):
      for node in _children(params, f"tile[{tile}]"):
        if node.leaf:
          fus = node.leaf.get("construct", {}).get("FuList", fus)
      if has_reduce_fu(fus):
        return True
  return False

"""
==========================================================================
NoCNodeRTL_test.py
==========================================================================
Unit tests for the thin interface-only NoCNodeRTL and CgraNodeRTL base
classes (#404 follow-up).

Author : Cheng Tan
"""

import pytest
from pymtl3 import *

from ..NoCHostBridgeRTL import NoCHostBridgeRTL
from ..NoCNodeRTL import NoCNodeRTL
from ...cgra.CgraNodeRTL import CgraNodeRTL
from ...cgra.CgraRTL import CgraRTL
from ...cgra.CgraTemplateRTL import CgraTemplateRTL
from ...cgra.CgraWithContextSwitchRTL import CgraWithContextSwitchRTL
from ...cgra.CgraWithStreamingLoadRTL import CgraWithStreamingLoadRTL
from ...lib.basic.val_rdy.ifcs import ValRdyRecvIfcRTL, ValRdySendIfcRTL
from ...lib.messages import (
  mk_ctrl,
  mk_cgra_payload,
  mk_data,
  mk_inter_cgra_pkt,
  mk_predicate,
)
from ...multi_cgra.Im2colNoCNodeRTL import Im2colNoCNodeRTL
from ...multi_cgra.MeshMultiCgraTemplateRTL import MeshMultiCgraTemplateRTL
from ...multi_cgra.NoCAccelWrapperRTL import NoCAccelWrapperRTL


def test_noc_node_class_hierarchy():
  for cls in (NoCHostBridgeRTL, NoCAccelWrapperRTL, Im2colNoCNodeRTL):
    assert issubclass(cls, NoCNodeRTL)
    assert not issubclass(cls, CgraNodeRTL)

  for cls in (CgraRTL, CgraTemplateRTL, CgraWithContextSwitchRTL,
              CgraWithStreamingLoadRTL):
    assert issubclass(cls, CgraNodeRTL)
    assert issubclass(cls, NoCNodeRTL)


@pytest.mark.parametrize("num_noc_vcs", [1, 2, 3])
def test_noc_node_port_shape(num_noc_vcs):
  DataType = mk_data(16, 1)
  PredType = mk_predicate(1, 1)
  CtrlType = mk_ctrl()
  PayloadType = mk_cgra_payload(DataType, mk_bits(5), CtrlType, mk_bits(3))
  PktType = mk_inter_cgra_pkt(2, 1, 4, 2, PayloadType)

  node = NoCNodeRTL(PktType, 1, 2, num_noc_vcs = num_noc_vcs)
  node.elaborate()
  assert hasattr(node, 'node_id')
  if num_noc_vcs == 1:
    assert not isinstance(node.recv_from_inter_cgra_noc, list)
    assert not isinstance(node.send_to_inter_cgra_noc, list)
  else:
    assert len(node.recv_from_inter_cgra_noc) == num_noc_vcs
    assert len(node.send_to_inter_cgra_noc) == num_noc_vcs


def test_mesh_template_rejects_non_noc_node_factory():
  class NotANoCNode(Component):
    def construct(s, InterCgraPktType, rows, cols, addr_map, id2d,
                  num_noc_vcs = 1):
      s.node_id = InPort(mk_bits(1))

  DataType = mk_data(32, 1)
  CtrlType = mk_ctrl()
  PayloadType = mk_cgra_payload(DataType, mk_bits(6), CtrlType, mk_bits(3))

  with pytest.raises(AssertionError, match="expected a NoCNodeRTL subclass"):
    dut = MeshMultiCgraTemplateRTL(
      PayloadType, 1, 2,
      ctrl_mem_size = 8,
      data_mem_size_global = 64,
      data_mem_size_per_bank = 16,
      num_banks_per_cgra = 2,
      num_registers_per_reg_bank = 4,
      num_ctrl = 4,
      total_steps = 4,
      FunctionUnit = None,
      FuList = [],
      controller2addr_map = {},
      id2ctrlMemSize_map = {},
      id2cgraSize_map = {},
      id2validTiles = {},
      id2validLinks = {},
      id2dataSPM = {},
      mem_access_is_combinational = True,
      id2node_factory = {0: NotANoCNode, 1: NotANoCNode},
    )
    dut.elaborate()

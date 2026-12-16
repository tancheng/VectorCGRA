"""
=========================================================================
NoCAccelWrapperRTL_test.py
=========================================================================
Unit, Verilog translation, and Yosys synthesis tests for
NoCAccelWrapperRTL.

Author : Cheng Tan
"""

import os
import shutil
import subprocess

import pytest
from pymtl3 import *
from pymtl3.passes.backends.verilog import VerilogTranslationPass
from pymtl3.stdlib.test_utils import config_model_with_cmdline_opts

from ..NoCAccelWrapperRTL import NoCAccelWrapperRTL
from ...lib.basic.val_rdy.SinkRTL import SinkRTL as TestSinkRTL
from ...lib.basic.val_rdy.SourceRTL import SourceRTL as TestSrcRTL
from ...lib.cmd_type import (CMD_ACCEL_CFG_WRITE, CMD_ACCEL_LAUNCH,
                             CMD_COMPLETE, CMD_LOAD_REQUEST,
                             CMD_LOAD_RESPONSE, CMD_PAUSE,
                             CMD_STORE_REQUEST)
from ...lib.messages import (mk_accel_cfg_write, mk_accel_mem_wr_req,
                             mk_cgra_payload, mk_ctrl, mk_data,
                             mk_inter_cgra_pkt)


#-------------------------------------------------------------------------
# TestHarness
#-------------------------------------------------------------------------

class TestHarness(Component):

  def construct(s,
                InterCgraPktType,
                multi_cgra_rows,
                multi_cgra_columns,
                controller2addr_map,
                idTo2d_map,
                node_id,
                from_noc_pkts,
                expected_cfg_writes,
                expected_launches,
                expected_rd_resps,
                rd_req_msgs,
                wr_req_msgs,
                done_msgs,
                expected_to_noc_pkts):

    CgraPayloadType = InterCgraPktType.get_field_type('payload')
    DataType        = CgraPayloadType.get_field_type('data')
    DataAddrType    = CgraPayloadType.get_field_type('data_addr')
    AccelCfgType    = mk_accel_cfg_write(DataAddrType, DataType)
    AccelMemWrType  = mk_accel_mem_wr_req(DataAddrType, DataType)

    s.src_from_noc = TestSrcRTL(InterCgraPktType, from_noc_pkts)
    s.src_rd_req   = TestSrcRTL(DataAddrType, rd_req_msgs)
    s.src_wr_req   = TestSrcRTL(AccelMemWrType, wr_req_msgs)
    s.src_done     = TestSrcRTL(b1, done_msgs)

    s.sink_cfg_write = TestSinkRTL(AccelCfgType, expected_cfg_writes)
    s.sink_launch    = TestSinkRTL(b1, expected_launches)
    s.sink_rd_resp   = TestSinkRTL(DataType, expected_rd_resps)
    s.sink_to_noc    = TestSinkRTL(InterCgraPktType, expected_to_noc_pkts)

    s.dut = NoCAccelWrapperRTL(InterCgraPktType,
                               multi_cgra_rows,
                               multi_cgra_columns,
                               controller2addr_map,
                               idTo2d_map)

    s.dut.node_id //= node_id

    s.src_from_noc.send //= s.dut.recv_from_inter_cgra_noc
    s.dut.send_to_inter_cgra_noc //= s.sink_to_noc.recv

    s.dut.send_cfg_write   //= s.sink_cfg_write.recv
    s.dut.send_launch      //= s.sink_launch.recv
    s.dut.send_mem_rd_resp //= s.sink_rd_resp.recv

    s.src_rd_req.send //= s.dut.recv_mem_rd_req
    s.src_wr_req.send //= s.dut.recv_mem_wr_req
    s.src_done.send   //= s.dut.recv_done

  def done(s):
    return (s.src_from_noc.done() and
            s.src_rd_req.done() and
            s.src_wr_req.done() and
            s.src_done.done() and
            s.sink_cfg_write.done() and
            s.sink_launch.done() and
            s.sink_rd_resp.done() and
            s.sink_to_noc.done())

  def line_trace(s):
    return s.dut.line_trace()


#-------------------------------------------------------------------------
# Helper
#-------------------------------------------------------------------------

def run_sim(test_harness, max_cycles = 100):
  test_harness.elaborate()
  test_harness.apply(DefaultPassGroup())
  test_harness.sim_reset()

  ncycles = 0
  while not test_harness.done() and ncycles < max_cycles:
    test_harness.sim_tick()
    ncycles += 1

  assert ncycles < max_cycles, f"Simulation timed out after {max_cycles} cycles."
  test_harness.sim_tick()
  test_harness.sim_tick()


def mk_common_types(cgra_rows = 2, cgra_cols = 2, num_tiles = 4,
                    data_mem_size_global = 128, ctrl_mem_size = 16):
  DataType     = mk_data(32, 1)
  DataAddrType = mk_bits(clog2(data_mem_size_global))
  CtrlType     = mk_ctrl(4, 2, 5, 5, 16)
  CtrlAddrType = mk_bits(clog2(ctrl_mem_size))
  PayloadType  = mk_cgra_payload(DataType, DataAddrType, CtrlType, CtrlAddrType)
  PktType      = mk_inter_cgra_pkt(cgra_cols, cgra_rows, num_tiles, 4, PayloadType)
  return DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType


#-------------------------------------------------------------------------
# Tests
#-------------------------------------------------------------------------

def test_noc_accel_wrapper_inbound(cmdline_opts):
  """Tests inbound NoC decoding: CFG_WRITE, LAUNCH, LOAD_RESPONSE, and drop."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelCfgType = mk_accel_cfg_write(DataAddrType, DataType)

  controller2addr_map = {
      0: [0, 31],
      1: [32, 63],
      2: [64, 95],
      3: [96, 127],
  }
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  from_noc_pkts = [
      # CSR[0] = 16
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_ACCEL_CFG_WRITE, DataType(16, 1), 0, CtrlType(), 0, 0)),
      # CSR[3] = 256
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_ACCEL_CFG_WRITE, DataType(256, 1), 3, CtrlType(), 0, 0)),
      # Launch
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_ACCEL_LAUNCH, DataType(0, 0), 0, CtrlType(), 0, 0)),
      # Unrecognized command (must be safely drained without stalling)
      PktType(0, 3, 0, 0, 1, 1, 0, 0, 0, 0, 0,
              PayloadType(CMD_PAUSE, DataType(0, 0), 0, CtrlType(), 0, 0)),
      # Remote load response
      PktType(2, 3, 0, 1, 1, 1, 0, 0, 0, 0, 2,
              PayloadType(CMD_LOAD_RESPONSE, DataType(42, 1), 70, CtrlType(), 0, 0)),
  ]

  th = TestHarness(
      PktType, 2, 2, controller2addr_map, idTo2d_map, node_id = 3,
      from_noc_pkts       = from_noc_pkts,
      expected_cfg_writes = [AccelCfgType(0, DataType(16, 1)),
                             AccelCfgType(3, DataType(256, 1))],
      expected_launches   = [b1(1)],
      expected_rd_resps   = [DataType(42, 1)],
      rd_req_msgs         = [],
      wr_req_msgs         = [],
      done_msgs           = [],
      expected_to_noc_pkts = [],
  )
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


def test_noc_accel_wrapper_outbound_load_store_done(cmdline_opts):
  """Tests outbound address-routed LOAD/STORE requests and COMPLETE to CPU."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types()
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  controller2addr_map = {
      0: [0, 31],
      1: [32, 63],
      2: [64, 95],
      3: [96, 127],
  }
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  # Test remote load requests routed to CGRA 0 (addr=5) and CGRA 2 (addr=70).
  th_rd = TestHarness(
      PktType, 2, 2, controller2addr_map, idTo2d_map, node_id = 3,
      from_noc_pkts       = [],
      expected_cfg_writes = [],
      expected_launches   = [],
      expected_rd_resps   = [],
      rd_req_msgs         = [DataAddrType(5), DataAddrType(70)],
      wr_req_msgs         = [],
      done_msgs           = [],
      expected_to_noc_pkts = [
          PktType(3, 0, 1, 1, 0, 0, 0, 0, 0, 0, 1,
                  PayloadType(CMD_LOAD_REQUEST, DataType(), 5, CtrlType(), 0, 0)),
          PktType(3, 2, 1, 1, 0, 1, 0, 0, 0, 0, 1,
                  PayloadType(CMD_LOAD_REQUEST, DataType(), 70, CtrlType(), 0, 0)),
      ],
  )
  th_rd = config_model_with_cmdline_opts(th_rd, cmdline_opts, duts = ['dut'])
  run_sim(th_rd)

  # Test remote store request routed to CGRA 1 (addr=40).
  th_wr = TestHarness(
      PktType, 2, 2, controller2addr_map, idTo2d_map, node_id = 3,
      from_noc_pkts       = [],
      expected_cfg_writes = [],
      expected_launches   = [],
      expected_rd_resps   = [],
      rd_req_msgs         = [],
      wr_req_msgs         = [AccelMemWrType(40, DataType(123, 1))],
      done_msgs           = [],
      expected_to_noc_pkts = [
          PktType(3, 1, 1, 1, 1, 0, 0, 0, 0, 0, 1,
                  PayloadType(CMD_STORE_REQUEST, DataType(123, 1), 40, CtrlType(), 0, 0)),
      ],
  )
  th_wr = config_model_with_cmdline_opts(th_wr, cmdline_opts, duts = ['dut'])
  run_sim(th_wr)

  # Test completion notification routed back to CPU node (node 0 at (0, 0), VC 0).
  th_done = TestHarness(
      PktType, 2, 2, controller2addr_map, idTo2d_map, node_id = 3,
      from_noc_pkts       = [],
      expected_cfg_writes = [],
      expected_launches   = [],
      expected_rd_resps   = [],
      rd_req_msgs         = [],
      wr_req_msgs         = [],
      done_msgs           = [b1(1)],
      expected_to_noc_pkts = [
          PktType(3, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0,
                  PayloadType(CMD_COMPLETE, DataType(), 0, CtrlType(), 0, 0)),
      ],
  )
  th_done = config_model_with_cmdline_opts(th_done, cmdline_opts, duts = ['dut'])
  run_sim(th_done)


def test_noc_accel_wrapper_single_spm_node(cmdline_opts):
  """Tests 1x2 topology where only node 0 has SPM (single entry addr map)."""
  DataType, DataAddrType, CtrlType, CtrlAddrType, PayloadType, PktType = \
      mk_common_types(cgra_rows = 1, cgra_cols = 2, data_mem_size_global = 32)
  AccelMemWrType = mk_accel_mem_wr_req(DataAddrType, DataType)

  controller2addr_map = {0: [0, 31]}
  idTo2d_map = {0: (0, 0), 1: (1, 0)}

  th = TestHarness(
      PktType, 1, 2, controller2addr_map, idTo2d_map, node_id = 1,
      from_noc_pkts       = [],
      expected_cfg_writes = [],
      expected_launches   = [],
      expected_rd_resps   = [],
      rd_req_msgs         = [],
      wr_req_msgs         = [AccelMemWrType(12, DataType(77, 1))],
      done_msgs           = [],
      expected_to_noc_pkts = [
          PktType(1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 1,
                  PayloadType(CMD_STORE_REQUEST, DataType(77, 1), 12, CtrlType(), 0, 0)),
      ],
  )
  th = config_model_with_cmdline_opts(th, cmdline_opts, duts = ['dut'])
  run_sim(th)


def test_noc_accel_wrapper_yosys_synth(tmp_path, cmdline_opts):
  """Translates NoCAccelWrapperRTL to Verilog and synthesizes with sv2v + yosys."""
  _, _, _, _, _, PktType = mk_common_types()
  controller2addr_map = {
      0: [0, 31],
      1: [32, 63],
      2: [64, 95],
      3: [96, 127],
  }
  idTo2d_map = {0: (0, 0), 1: (1, 0), 2: (0, 1), 3: (1, 1)}

  sv_file = tmp_path / "NoCAccelWrapperRTL_synth__pickled.v"
  dut = NoCAccelWrapperRTL(PktType, 2, 2, controller2addr_map, idTo2d_map)
  dut.set_metadata(VerilogTranslationPass.enable, True)
  dut.set_metadata(VerilogTranslationPass.explicit_module_name,
                   "NoCAccelWrapperRTL_synth")
  dut.set_metadata(VerilogTranslationPass.explicit_file_name, str(sv_file))
  dut.elaborate()
  dut.apply(VerilogTranslationPass())

  assert sv_file.exists(), f"Expected translated Verilog at {sv_file}"

  sv2v_bin  = shutil.which("sv2v")
  yosys_bin = shutil.which("yosys")
  if sv2v_bin is None or yosys_bin is None:
    pytest.skip("sv2v or yosys not found on PATH; Verilog translation succeeded.")

  v_file = tmp_path / "NoCAccelWrapperRTL_synth_sv2v.v"
  with open(v_file, "w") as out_f:
    subprocess.run([sv2v_bin, str(sv_file)], stdout = out_f, check = True)

  yosys_script = (
      f"read_verilog {v_file}; "
      f"hierarchy -check -top NoCAccelWrapperRTL_synth; "
      f"synth -top NoCAccelWrapperRTL_synth; "
      f"stat"
  )
  res = subprocess.run([yosys_bin, "-p", yosys_script],
                       capture_output = True, text = True, check = True)
  assert "cells" in res.stdout

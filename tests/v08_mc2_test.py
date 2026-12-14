# -*- coding: utf-8 -*-
"""
v0.8.0-MC2 离线 TDD 回归测试套件：
- M1：SPADA CADSpecVerifier (verify_cad_spec)、防假绿体积 1.0、断言码驱动自愈、中间轮次不写脏盘、solid_body_count、server 接线
- M2：AssemblyGraphIR 引用校验、add_mate5_checked 过滤 MateGroup 0->1 增量、add_mate_by_component_entities、
      AssemblyGraphExecutor 内联子零件落盘+预算控制+严格回滚顺序（绝不删外部已有 part_path）、空串沙箱、MCP 工具注册
- M3：CSharpPipeBackend Win32 Overlapped I/O（正常读写、WAIT_TIMEOUT -> CancelIoEx + CloseHandle、服务端 error 记录、argtypes/restype）
- M4：FeatureRevolveCut 7 参回退、sketch_fillets ClearSelection2 + _callout_variant()、InsertCombineFeature VARIANT、
      sw_process 隔离 WinDLL、TOOL_MAPPING 对齐
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import sys
import tempfile
import threading
import time
import unittest
import uuid
from ctypes import wintypes
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIR = ROOT / "vendor" / "solidworks-automation-skill"
SCRIPTS_DIR = VENDOR_DIR / "scripts"
MCP_DIR = VENDOR_DIR / "mcp-server"

for p in (str(VENDOR_DIR), str(SCRIPTS_DIR), str(MCP_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import cad_graph_executor
import feature_graph_ir
import path_security
import sw_assembly
import sw_backend
import sw_part
import sw_process
import sw_self_heal


class TestM1CADSpecVerifierAndSelfHeal(unittest.TestCase):
    def test_verify_cad_spec_pass_and_all_failure_codes(self):
        exec_ok = {
            "success": True,
            "mass_properties": {"volume_mm3": 12500.0},
            "bounding_box": {"size_mm": [50.0, 25.0, 10.0]},
            "diagnostics": {"solid_body_count": 1},
            "interference": {"interference_count": 0},
            "created_features": ["Sketch1", "Boss-Extrude1"],
            "succeeded_nodes": ["sk1", "boss1"],
        }
        spec_ok = {
            "min_volume_mm3": 10000.0,
            "max_volume_mm3": 15000.0,
            "expected_bbox_mm": [50.2, 24.8, 10.0],
            "bbox_tolerance_mm": 0.5,
            "expected_solid_bodies": 1,
            "max_interference_count": 0,
            "required_features": ["Boss-Extrude1", "sk1"],
        }
        res_ok = sw_self_heal.verify_cad_spec(exec_ok, spec_ok)
        self.assertTrue(res_ok["passed"])
        self.assertEqual(res_ok["failed_assertions"], [])

        # VOLUME_BELOW_MIN / BBOX_MISMATCH / BODY_COUNT_MISMATCH / INTERFERENCE_EXCEEDED / MISSING_REQUIRED_FEATURE
        exec_bad = {
            "success": True,
            "mass_properties": {"volume_mm3": 500.0},
            "bounding_box": {"size_mm": [40.0, 25.0, 10.0]},
            "diagnostics": {"solid_body_count": 2},
            "interference": {"interference_count": 3},
            "created_features": ["Sketch1"],
            "succeeded_nodes": ["sk1"],
        }
        res_bad = sw_self_heal.verify_cad_spec(exec_bad, spec_ok)
        self.assertFalse(res_bad["passed"])
        codes = {a["code"] for a in res_bad["failed_assertions"]}
        self.assertIn("VOLUME_BELOW_MIN", codes)
        self.assertIn("BBOX_MISMATCH", codes)
        self.assertIn("BODY_COUNT_MISMATCH", codes)
        self.assertIn("INTERFERENCE_EXCEEDED", codes)
        self.assertIn("MISSING_REQUIRED_FEATURE", codes)

        # VOLUME_ABOVE_MAX & VOLUME_MISSING
        res_above = sw_self_heal.verify_cad_spec(
            {"mass_properties": {"volume_mm3": 20000.0}},
            {"max_volume_mm3": 15000.0},
        )
        self.assertFalse(res_above["passed"])
        self.assertEqual(res_above["failed_assertions"][0]["code"], "VOLUME_ABOVE_MAX")

        res_missing = sw_self_heal.verify_cad_spec(
            {"mass_properties": {}},
            {"min_volume_mm3": 100.0},
        )
        self.assertFalse(res_missing["passed"])
        self.assertEqual(res_missing["failed_assertions"][0]["code"], "VOLUME_MISSING")

    def test_execute_graph_with_self_healing_no_fake_volume_and_deferred_save(self):
        graph = {
            "graph_id": "g_heal",
            "target_part_name": "Block",
            "nodes": {
                "sk": {"type": "sketch_2d", "name": "Sk1", "parameters": {"shape": "rectangle", "width_m": 0.02, "height_m": 0.02}},
                "boss": {"type": "extrude_boss", "name": "Boss1", "parameters": {"depth_m": 0.01}, "depends_on": ["sk"]},
            },
        }
        spec = {"min_volume_mm3": 4500.0}
        seen_output_paths = []
        seen_errors = []

        class _FakeExecResult:
            def __init__(self, vol_mm3):
                self._d = {
                    "success": True,
                    "status": "COMPLETED",
                    "created_document": {"title": "Part1", "path": "Part1.SLDPRT", "is_newly_created": True},
                    "created_features": ["Sk1", "Boss1"],
                    "succeeded_nodes": ["sk", "boss"],
                    "failed_nodes": [],
                    "diagnostics": {"solid_body_count": 1},
                    "mass_properties": {"volume_mm3": vol_mm3},
                    "bounding_box": {"size_mm": [20.0, 20.0, 10.0]},
                }

            def to_dict(self):
                return dict(self._d)

        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "Part1"

        class _FakeExecutor:
            def __init__(self):
                self._sw_app = mock.MagicMock()
                self.last_model_doc = fake_model
                self.round_n = 0

            def execute(self, graph_input, output_part_path=None, **_kwargs):
                self.round_n += 1
                seen_output_paths.append(output_part_path)
                depth = float(graph_input["nodes"]["boss"]["parameters"]["depth_m"])
                # 第一轮故意返回 0.0 体积，绝不可被伪造为 1.0；第二轮调深后达标
                vol = 0.0 if self.round_n == 1 else depth * 400000.0
                return _FakeExecResult(vol)

        def _spy_adjust(g, round_idx, err_msg):
            seen_errors.append(err_msg)
            return sw_self_heal.default_graph_adjust_fn(g, round_idx, err_msg)

        executor = _FakeExecutor()
        with tempfile.TemporaryDirectory() as td:
            target_part = str(Path(td) / "final_part.SLDPRT")
            with mock.patch("sw_connect.save_document") as m_save:
                out = sw_self_heal.execute_graph_with_self_healing(
                    executor=executor,
                    graph_dict=graph,
                    max_rounds=3,
                    output_part_path=target_part,
                    adjust_fn=_spy_adjust,
                    verification_spec=spec,
                )

            self.assertEqual(out["status"], "healed")
            self.assertEqual(out["rounds"], 2)
            # 第一轮体积为 0.0 不得被伪造为 1.0
            self.assertEqual(out["history"][0]["volume_mm3"], 0.0)
            # 失败断言码必须透传给 adjust_fn，严禁出现通用 execution_failed
            self.assertTrue(seen_errors)
            self.assertIn("VOLUME_BELOW_MIN", seen_errors[0])
            self.assertNotIn("execution_failed", seen_errors[0])
            # 中间轮次禁止向 output_part_path 写盘，最终通过后仅保存一次
            self.assertEqual(seen_output_paths, [None, None])
            m_save.assert_called_once_with(fake_model, target_part)

    def test_cad_executor_solid_body_count_ignores_magicmock(self):
        model_list = mock.MagicMock()
        model_list.FirstFeature.return_value = None
        model_list.EditRebuild3.return_value = True
        model_list.GetBodies2.return_value = [mock.MagicMock(), mock.MagicMock()]
        model_list.Extension.CreateMassProperty.return_value = None
        model_list.GetPartBox.return_value = [0, 0, 0, 0.01, 0.01, 0.01]

        executor = cad_graph_executor.CADGraphExecutor(sta_worker=None, sw_app=mock.MagicMock())
        with mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None):
            res = executor.execute(
                {"graph_id": "g_body", "nodes": {}},
                model_doc=model_list,
                collect_metrics=True,
                preflight_dfm=False,
            )
        self.assertTrue(res.success)
        self.assertEqual(res.diagnostics.get("solid_body_count"), 2)

        model_mock = mock.MagicMock()
        model_mock.FirstFeature.return_value = None
        model_mock.EditRebuild3.return_value = True
        model_mock.Extension.CreateMassProperty.return_value = None
        model_mock.GetPartBox.return_value = [0, 0, 0, 0.01, 0.01, 0.01]
        # GetBodies2 未配置，返回 MagicMock，不得写入 solid_body_count
        with mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None):
            res2 = executor.execute(
                {"graph_id": "g_body2", "nodes": {}},
                model_doc=model_mock,
                collect_metrics=True,
                preflight_dfm=False,
            )
        self.assertNotIn("solid_body_count", res2.diagnostics)

    def test_server_execute_feature_graph_verification_failed_without_self_heal(self):
        import server

        fake_res = mock.MagicMock()
        fake_res.to_dict.return_value = {
            "success": True,
            "status": "COMPLETED",
            "mass_properties": {"volume_mm3": 100.0},
            "created_features": ["Boss1"],
            "succeeded_nodes": ["boss1"],
        }
        fake_exec = mock.MagicMock()
        fake_exec.execute.return_value = fake_res

        with mock.patch("scripts.cad_graph_executor.CADGraphExecutor", return_value=fake_exec), \
             mock.patch.object(server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
            inp = server.FeatureGraphExecuteInput(
                graph={"nodes": {}},
                self_heal=False,
                verification_spec={"min_volume_mm3": 5000.0},
            )
            payload = json.loads(server.solidworks_execute_feature_graph(inp))

        self.assertEqual(payload["status"], "verification_failed")
        self.assertFalse(payload["spec_verification"]["passed"])
        self.assertEqual(payload["spec_verification"]["failed_assertions"][0]["code"], "VOLUME_BELOW_MIN")


class TestM2AssemblyGraphIRAndExecutor(unittest.TestCase):
    def test_assembly_graph_ir_validation(self):
        ir = feature_graph_ir.AssemblyGraphIR(
            assembly_id="asm_1",
            components=[
                {"id": "base", "part_path": "base.SLDPRT", "fixed": True},
                {
                    "id": "pin",
                    "inline_graph": {"nodes": {"sk": {"type": "sketch_2d", "name": "Sk1", "parameters": {}}}},
                },
            ],
            mates=[
                {"id": "m1", "mate_type": "concentric", "component_a": "base", "component_b": "pin"},
            ],
        )
        self.assertEqual(len(ir.components), 2)

        # 未定义 component_b 引用必须失败
        with self.assertRaises(ValueError):
            feature_graph_ir.AssemblyGraphIR(
                assembly_id="asm_bad_ref",
                components=[{"id": "base", "part_path": "base.SLDPRT"}],
                mates=[{"id": "m1", "mate_type": "coincident", "component_a": "base", "component_b": "missing"}],
            )

        # part_path 与 inline_graph 二选一约束
        with self.assertRaises(ValueError):
            feature_graph_ir.AssemblyComponentSpec(id="c_empty")
        with self.assertRaises(ValueError):
            feature_graph_ir.AssemblyComponentSpec(id="c_both", part_path="a.SLDPRT", inline_graph={"nodes": {}})

    def test_add_mate5_checked_filters_mategroup_for_0_to_1_transition(self):
        class _Feat:
            def __init__(self, name, tname, nxt=None, sub=None):
                self.Name = name
                self._t = tname
                self._nxt = nxt
                self._sub = sub

            def GetTypeName2(self):
                return self._t

            def GetNextFeature(self):
                return self._nxt

            def GetFirstSubFeature(self):
                return self._sub

            def GetNextSubFeature(self):
                return None

        class _Asm:
            def __init__(self, add_real_mate=False):
                self._add_real = add_real_mate
                self._mates = None
                self._group = _Feat("配合", "MateGroup", None, None)

            def FirstFeature(self):
                return self._group

            def AddMate5(self, *_args):
                if self._add_real:
                    self._group._sub = _Feat("Coincident1", "MateCoincident")
                return mock.MagicMock(Name="Coincident1")

            def ClearSelection2(self, _b):
                return True

        class _FakeVariant:
            def __init__(self, _vt, value):
                self.value = value

        orig_var = sw_assembly.VARIANT
        orig_safe = sw_assembly.safe_add_mate
        try:
            sw_assembly.VARIANT = _FakeVariant
            sw_assembly.safe_add_mate = None
            # 只有 MateGroup（0 个真实 Mate）且 AddMate5 未真实写入 -> 拦截假成功
            with self.assertRaises(RuntimeError):
                sw_assembly.add_mate5_checked(_Asm(add_real_mate=False), sw_assembly.SW_MATE_COINCIDENT)
            # 0 -> 1 真实 Mate 成功写入 -> 通过
            mate = sw_assembly.add_mate5_checked(_Asm(add_real_mate=True), sw_assembly.SW_MATE_COINCIDENT)
            self.assertIsNotNone(mate)
        finally:
            sw_assembly.VARIANT = orig_var
            sw_assembly.safe_add_mate = orig_safe

    def test_add_mate_by_component_entities_avoids_legacy_string_helpers(self):
        asm = mock.MagicMock()
        comp_a = mock.MagicMock()
        comp_b = mock.MagicMock()

        with mock.patch.object(sw_assembly, "add_mate_coincident", side_effect=AssertionError("legacy forbidden")), \
             mock.patch.object(sw_assembly, "add_mate_concentric", side_effect=AssertionError("legacy forbidden")), \
             mock.patch.object(sw_assembly, "add_mate_distance", side_effect=AssertionError("legacy forbidden")), \
             mock.patch.object(sw_assembly, "add_mate_parallel", side_effect=AssertionError("legacy forbidden")), \
             mock.patch.object(sw_assembly, "get_component_feature_entity", side_effect=["entA", "entB"]) as m_ent, \
             mock.patch.object(sw_assembly, "select_entities_for_mate", return_value=True) as m_sel, \
             mock.patch.object(sw_assembly, "add_mate5_checked", return_value="mate_dist") as m_add, \
             mock.patch.object(sw_assembly, "add_concentric_mate_by_cylinders", return_value="mate_conc") as m_conc:
            r1 = sw_assembly.add_mate_by_component_entities(
                asm, comp_a, comp_b, "distance", entity_a="Top Plane", entity_b="Top Plane", distance_m=0.015, name="Dist1"
            )
            self.assertEqual(r1, "mate_dist")
            self.assertEqual(m_ent.call_count, 2)
            m_sel.assert_called_once_with(asm, "entA", "entB", mark=1)
            m_add.assert_called_once()

            r2 = sw_assembly.add_mate_by_component_entities(asm, comp_a, comp_b, "concentric", lock_rotation=True, name="Conc1")
            self.assertEqual(r2, "mate_conc")
            m_conc.assert_called_once_with(asm, comp_a, comp_b, name="Conc1", lock_rotation=True)

    def test_assembly_executor_success_and_strict_rollback_preserves_existing_part(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            existing_part = root / "user_existing.SLDPRT"
            existing_part.write_bytes(b"USER_OWNED_PART")
            inline_part = root / "_asm_parts" / "pin.SLDPRT"
            out_asm = root / "out_asm.SLDASM"

            events = []
            fake_sw = mock.MagicMock()

            def _close_doc(title):
                events.append(("CloseDoc", title))

            fake_sw.CloseDoc.side_effect = _close_doc
            fake_asm_doc = mock.MagicMock()
            fake_asm_doc.GetTitle.return_value = "Asm1.SLDASM"
            fake_asm_doc.EditRebuild3.return_value = True
            fake_asm_doc.Extension.CreateMassProperty.return_value = None
            fake_asm_doc.GetPartBox.return_value = [0, 0, 0, 0.05, 0.05, 0.05]

            comp_a = mock.MagicMock()
            comp_a.Name2 = "user_existing-1"
            comp_b = mock.MagicMock()
            comp_b.Name2 = "pin-1"

            class _FakePartRes:
                def __init__(self):
                    self.success = True
                    self.failed_nodes = []
                    self.succeeded_nodes = ["sk"]
                    self.diagnostics = {}
                    self.created_document = {"title": "PinDoc.SLDPRT", "is_newly_created": True}
                    self.saved_file_path = str(inline_part)

            def _fake_part_exec_run(graph_input, output_part_path=None, close_on_finish=False, **_kw):
                Path(output_part_path).parent.mkdir(parents=True, exist_ok=True)
                Path(output_part_path).write_bytes(b"INLINE_TEMP")
                return _FakePartRes()

            asm_dict = {
                "assembly_id": "asm_test",
                "components": [
                    {"id": "base", "part_path": str(existing_part), "fixed": True},
                    {
                        "id": "pin",
                        "inline_graph": {"nodes": {"sk": {"type": "sketch_2d", "name": "Sk1", "parameters": {}}}},
                    },
                ],
                "mates": [
                    {"id": "m1", "mate_type": "coincident", "component_a": "base", "component_b": "pin"},
                ],
                "require_zero_interference": True,
            }

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)])}):
                # 1. 成功路径
                part_exec_mock = mock.MagicMock()
                part_exec_mock.execute.side_effect = _fake_part_exec_run
                part_exec_mock.last_model_doc = None

                with mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None), \
                     mock.patch.object(cad_graph_executor, "CADGraphExecutor", return_value=part_exec_mock), \
                     mock.patch.object(cad_graph_executor, "new_document", return_value=fake_asm_doc), \
                     mock.patch.object(cad_graph_executor, "save_document") as m_save_asm, \
                     mock.patch("sw_assembly.add_component", side_effect=[comp_a, comp_b]), \
                     mock.patch("sw_assembly.set_component_fixed", return_value=True) as m_fix, \
                     mock.patch("sw_assembly.add_mate_by_component_entities", return_value="mate1"), \
                     mock.patch("sw_measure.inspect_interference", return_value={"status": "pass", "interference_count": 0, "errors": []}):
                    asm_exec = cad_graph_executor.AssemblyGraphExecutor(sw_app=fake_sw, sta_worker=None)
                    ok_res = asm_exec.execute(asm_dict, output_assembly_path=str(out_asm))

                self.assertTrue(ok_res["success"], ok_res)
                m_fix.assert_any_call(fake_asm_doc, comp_a, fixed=True)
                m_fix.assert_any_call(fake_asm_doc, comp_b, fixed=False)
                m_save_asm.assert_called_once_with(fake_asm_doc, str(out_asm))

                # 2. 干涉失败严格回滚路径：必须先关装配体 -> 再关未关闭内联零件 -> 再仅删 inline_created_files，绝不删 existing_part
                if inline_part.exists():
                    inline_part.unlink()
                events.clear()
                part_exec_mock.last_model_doc = mock.MagicMock()
                part_exec_mock.last_model_doc.GetTitle.return_value = "PinDoc.SLDPRT"
                orig_unlink = os.remove

                def _spy_remove(p):
                    events.append(("DeleteFile", str(p)))
                    return orig_unlink(p)

                with mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None), \
                     mock.patch.object(cad_graph_executor, "CADGraphExecutor", return_value=part_exec_mock), \
                     mock.patch.object(cad_graph_executor, "new_document", return_value=fake_asm_doc), \
                     mock.patch.object(cad_graph_executor, "save_document") as m_save_fail, \
                     mock.patch("sw_assembly.add_component", side_effect=[comp_a, comp_b]), \
                     mock.patch("sw_assembly.set_component_fixed", return_value=True), \
                     mock.patch("sw_assembly.add_mate_by_component_entities", return_value="mate1"), \
                     mock.patch("sw_measure.inspect_interference", return_value={"status": "warn", "interference_count": 2, "errors": []}), \
                     mock.patch("os.remove", side_effect=_spy_remove):
                    asm_exec = cad_graph_executor.AssemblyGraphExecutor(sw_app=fake_sw, sta_worker=None)
                    fail_res = asm_exec.execute(asm_dict, output_assembly_path=str(out_asm))

                self.assertFalse(fail_res["success"])
                m_save_fail.assert_not_called()
                # 核心安全断言：用户已有外部 part_path 绝不能被删除！
                self.assertTrue(existing_part.exists())
                self.assertEqual(existing_part.read_bytes(), b"USER_OWNED_PART")
                self.assertFalse(inline_part.exists())
                self.assertEqual(
                    events,
                    [
                        ("CloseDoc", "PinDoc.SLDPRT"),
                        ("CloseDoc", "Asm1.SLDASM"),
                        ("DeleteFile", str(inline_part)),
                    ],
                )

    def test_empty_path_sandbox_and_mcp_registration(self):
        import server

        self.assertIn("solidworks_execute_assembly_graph", server.mcp._tool_manager._tools)
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}):
                with self.assertRaises(PermissionError):
                    path_security.validate_nested_tool_paths({"assembly": {"components": [{"part_path": ""}]}})
                with self.assertRaises(PermissionError):
                    path_security.validate_nested_tool_paths({"output_assembly_path": "   "})
                with self.assertRaises(PermissionError):
                    path_security.validate_nested_tool_paths({"assembly": {"components": [{"save_path": ""}]}})


class TestM3Win32OverlappedPipeBackend(unittest.TestCase):
    def test_pipe_argtypes_restype_completeness(self):
        fake_k32 = mock.MagicMock()
        with mock.patch("ctypes.WinDLL", return_value=fake_k32):
            k32 = sw_backend._get_pipe_kernel32()
        for fn_name in (
            "WaitNamedPipeW",
            "CreateFileW",
            "CreateEventW",
            "WriteFile",
            "ReadFile",
            "WaitForSingleObject",
            "GetOverlappedResult",
            "CancelIoEx",
            "CloseHandle",
        ):
            fn = getattr(k32, fn_name)
            self.assertIsNotNone(fn.argtypes, f"{fn_name} missing argtypes")
            self.assertIsNotNone(fn.restype, f"{fn_name} missing restype")

    def test_overlapped_pipe_success_timeout_and_server_error(self):
        if os.name != "nt":
            self.skipTest("Win32 pipe test requires Windows")

        fallback = mock.MagicMock(spec=sw_backend.LocalComBackend)
        fallback.query_edges.return_value = ([{"id": "fallback"}], [])
        backend = sw_backend.CSharpPipeBackend(fallback=fallback, timeout_ms=250)

        # 1. 正常 Overlapped 读写 (含 ERROR_IO_PENDING 997 + 分块读取直到 \n)
        fake_k32 = mock.MagicMock()
        fake_k32.WaitNamedPipeW.return_value = 1
        fake_k32.CreateFileW.return_value = 101
        fake_k32.CreateEventW.side_effect = [201, 202, 203]
        fake_k32.WriteFile.return_value = 0
        payload_bytes = b'{"status":"ok","edges":[{"id":"e1"}]}\n'
        read_chunks = [payload_bytes[:15], payload_bytes[15:]]
        read_idx = {"i": 0}

        def _fake_read(_h, buf, _n, read_ptr, _ov):
            chunk = read_chunks[read_idx["i"]]
            read_idx["i"] += 1
            ctypes.memmove(buf, chunk, len(chunk))
            # 模拟同步完成但通过指针写入字节数
            ctypes.cast(read_ptr, ctypes.POINTER(ctypes.wintypes.DWORD)).contents.value = len(chunk)
            return 1

        fake_k32.ReadFile.side_effect = _fake_read
        fake_k32.WaitForSingleObject.return_value = 0

        def _fake_ov_res(_h, _ov, trans_ptr, _wait):
            ctypes.cast(trans_ptr, ctypes.POINTER(ctypes.wintypes.DWORD)).contents.value = 100
            return 1

        fake_k32.GetOverlappedResult.side_effect = _fake_ov_res

        with mock.patch("ctypes.WinDLL", return_value=fake_k32), \
             mock.patch("ctypes.get_last_error", return_value=997):
            edges, errs = backend.query_edges(mock.MagicMock())
        self.assertEqual(edges, [{"id": "e1"}])
        self.assertEqual(errs, [])
        self.assertIsNone(backend.last_error)

        # 2. WAIT_TIMEOUT (258) 触发 CancelIoEx + GetOverlappedResult(..., True) + CloseHandle 清理，并平滑回退
        fake_k32_to = mock.MagicMock()
        fake_k32_to.WaitNamedPipeW.return_value = 1
        fake_k32_to.CreateFileW.return_value = 301
        fake_k32_to.CreateEventW.return_value = 401
        fake_k32_to.WriteFile.return_value = 0
        fake_k32_to.WaitForSingleObject.return_value = 258
        with mock.patch("ctypes.WinDLL", return_value=fake_k32_to), \
             mock.patch("ctypes.get_last_error", return_value=997):
            edges_fb, _ = backend.query_edges(mock.MagicMock())
        self.assertEqual(edges_fb, [{"id": "fallback"}])
        fake_k32_to.CancelIoEx.assert_called_once()
        fake_k32_to.GetOverlappedResult.assert_called_once()
        self.assertIs(fake_k32_to.GetOverlappedResult.call_args.args[3], True)
        to_call_names = [c[0] for c in fake_k32_to.method_calls]
        self.assertLess(to_call_names.index("CancelIoEx"), to_call_names.index("GetOverlappedResult"))
        self.assertLess(to_call_names.index("GetOverlappedResult"), to_call_names.index("CloseHandle"))
        closed_handles = [c.args[0] for c in fake_k32_to.CloseHandle.call_args_list]
        self.assertIn(401, closed_handles)
        self.assertIn(301, closed_handles)
        self.assertIn("timeout", (backend.last_error or "").lower())

        # 2b. CreateFileW 返回 -1 等无效句柄时直接拦截，不触发后续 I/O 与 CloseHandle
        for bad_handle in (-1, 0, None, 0xFFFFFFFFFFFFFFFF):
            fake_k32_bad = mock.MagicMock()
            fake_k32_bad.WaitNamedPipeW.return_value = 1
            fake_k32_bad.CreateFileW.return_value = bad_handle
            with mock.patch("ctypes.WinDLL", return_value=fake_k32_bad), \
                 mock.patch("ctypes.get_last_error", return_value=5):
                res_bad = backend._call_pipe("ping")
            self.assertIsNone(res_bad)
            self.assertIn("pipe_open_failed", backend.last_error or "")
            fake_k32_bad.CreateEventW.assert_not_called()
            fake_k32_bad.WriteFile.assert_not_called()
            fake_k32_bad.ReadFile.assert_not_called()
            fake_k32_bad.CloseHandle.assert_not_called()

        # 3. 服务端返回 status:"error" 保留原始 message 到 last_error
        fake_k32_err = mock.MagicMock()
        fake_k32_err.WaitNamedPipeW.return_value = 1
        fake_k32_err.CreateFileW.return_value = 501
        fake_k32_err.CreateEventW.return_value = 601

        def _fake_err_write(_h, _buf, n_bytes, written_ptr, _ov):
            ctypes.cast(written_ptr, ctypes.POINTER(ctypes.wintypes.DWORD)).contents.value = n_bytes
            return 1

        fake_k32_err.WriteFile.side_effect = _fake_err_write
        err_bytes = b'{"status":"error","message":"COM_DISCONNECTED_FASTPATH"}\n'

        def _fake_err_read(_h, buf, _n, read_ptr, _ov):
            ctypes.memmove(buf, err_bytes, len(err_bytes))
            ctypes.cast(read_ptr, ctypes.POINTER(ctypes.wintypes.DWORD)).contents.value = len(err_bytes)
            return 1

        fake_k32_err.ReadFile.side_effect = _fake_err_read
        with mock.patch("ctypes.WinDLL", return_value=fake_k32_err):
            res_err = backend._call_pipe("query_edges", {})
        self.assertIsNone(res_err)
        self.assertIn("COM_DISCONNECTED_FASTPATH", backend.last_error or "")

    def test_overlapped_struct_size_and_invalid_handle_helper(self):
        if os.name == "nt" and ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(sw_backend._OVERLAPPED), 32)
        inv = ctypes.c_void_p(-1).value
        for bad in (None, 0, -1, inv, 0xFFFFFFFFFFFFFFFF, ctypes.c_void_p(0), ctypes.c_void_p(-1)):
            self.assertTrue(sw_backend._is_invalid_handle(bad, inv), f"应拦截无效句柄: {bad!r}")
        self.assertFalse(sw_backend._is_invalid_handle(1234, inv))

    def test_real_win32_named_pipe_overlapped_timeout_integration(self):
        self.assertEqual(os.name, "nt")
        pipe_name = rf"\\.\pipe\dsh_sw_p0_timeout_{os.getpid()}_{uuid.uuid4().hex[:12]}"
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateNamedPipeW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        k32.CreateNamedPipeW.restype = wintypes.HANDLE
        k32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.POINTER(sw_backend._OVERLAPPED)]
        k32.ConnectNamedPipe.restype = wintypes.BOOL
        k32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
        k32.DisconnectNamedPipe.restype = wintypes.BOOL
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        inv = ctypes.c_void_p(-1).value
        h_srv = k32.CreateNamedPipeW(
            pipe_name,
            0x00000003 | 0x40000000,  # PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED
            0x00000000,               # PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT
            1,
            4096,
            4096,
            0,
            None,
        )
        self.assertFalse(sw_backend._is_invalid_handle(h_srv, inv))

        ready_evt = threading.Event()
        server_state: dict = {"error": None, "closed_event": False, "closed_pipe": False}

        def _server_worker():
            h_ev_conn = k32.CreateEventW(None, True, False, None)
            try:
                if sw_backend._is_invalid_handle(h_ev_conn, inv):
                    server_state["error"] = f"CreateEventW failed: {ctypes.get_last_error()}"
                    ready_evt.set()
                    return
                ov_conn = sw_backend._OVERLAPPED()
                ov_conn.hEvent = h_ev_conn
                connected = bool(k32.ConnectNamedPipe(h_srv, ctypes.byref(ov_conn)))
                conn_err = ctypes.get_last_error()
                ready_evt.set()
                if not connected and conn_err == 997:
                    k32.WaitForSingleObject(h_ev_conn, 2000)
                # 接入客户端后故意 sleep 400ms 不回写，验证前端 80ms 超时取消与 IRP 同步回收
                time.sleep(0.4)
            except Exception as exc:  # pragma: no cover - 仅失败诊断
                server_state["error"] = repr(exc)
                ready_evt.set()
            finally:
                k32.DisconnectNamedPipe(h_srv)
                if not sw_backend._is_invalid_handle(h_ev_conn, inv):
                    server_state["closed_event"] = bool(k32.CloseHandle(h_ev_conn))
                server_state["closed_pipe"] = bool(k32.CloseHandle(h_srv))

        server_thread = threading.Thread(target=_server_worker, daemon=True)
        server_thread.start()
        try:
            self.assertTrue(ready_evt.wait(timeout=2.0), "命名管道服务端未就绪")
            backend = sw_backend.CSharpPipeBackend(pipe_name=pipe_name, timeout_ms=80)
            t0 = time.monotonic()
            res = backend._call_pipe("ping")
            elapsed = time.monotonic() - t0
            self.assertIsNone(res)
            self.assertLess(elapsed, 1.0)
            self.assertIn("timeout", (backend.last_error or "").lower())
        finally:
            server_thread.join(timeout=2.0)

        self.assertFalse(server_thread.is_alive())
        self.assertIsNone(server_state["error"])
        self.assertTrue(server_state["closed_event"])
        self.assertTrue(server_state["closed_pipe"])


class TestM4MC1P1P2Polish(unittest.TestCase):
    def test_revolve_cut_7_arg_fallback(self):
        class _LegacyFM:
            def __init__(self):
                self.calls = []

            def FeatureRevolveCut(self, *args):
                self.calls.append(args)
                return mock.MagicMock(Name="RevCutLegacy")

        fm = _LegacyFM()
        model = mock.MagicMock()
        model.FeatureManager = fm
        with mock.patch.object(sw_part, "_prepare_revolve_selection"):
            feat = sw_part.revolve_cut(model, "Sk1", math.pi)
        self.assertEqual(feat.Name, "RevCutLegacy")
        self.assertEqual(len(fm.calls), 1)
        self.assertEqual(len(fm.calls[0]), 7)
        self.assertEqual(fm.calls[0], (math.pi, False, 0.0, 0, 0, False, True))

    def test_sketch_fillets_clear_selection_and_callout_variant(self):
        model = mock.MagicMock()
        model.SketchManager.ActiveSketch.Name = "SkFillet"
        ir = feature_graph_ir.compile_feature_graph_from_dict({
            "nodes": {
                "sk": {
                    "type": "sketch_2d",
                    "name": "SkFillet",
                    "parameters": {
                        "shape": "rectangle",
                        "width_m": 0.04,
                        "height_m": 0.04,
                        "sketch_fillets": [{"x_m": 0.02, "y_m": 0.02, "radius_mm": 2.0}],
                    },
                }
            }
        })
        executor = cad_graph_executor.CADGraphExecutor(ir)
        executor._current_graph = ir
        with mock.patch.object(cad_graph_executor, "_callout_variant", return_value="CALLOUT_SENTINEL"):
            executor._dispatch_feature(model, ir.nodes["sk"], {})
        model.ClearSelection2.assert_called_with(True)
        model.Extension.SelectByID2.assert_called_with("", "SKETCHPOINT", 0.02, 0.02, 0.0, False, 0, "CALLOUT_SENTINEL", 0)

    def test_combine_passes_callout_variant(self):
        model = mock.MagicMock()
        with mock.patch.object(sw_part, "_callout_variant", return_value="EMPTY_VAR"):
            sw_part.combine(model, body_names=["B1", "B2"], operation="add")
        model.FeatureManager.InsertCombineFeature.assert_called_once_with(15903, "EMPTY_VAR", "EMPTY_VAR")

    def test_sw_process_uses_isolated_windll_not_global_windll(self):
        import inspect

        src = inspect.getsource(sw_process)
        self.assertNotIn("ctypes.windll", src)

    def test_feature_graph_tool_mapping_alignment(self):
        ir = feature_graph_ir.compile_feature_graph_from_dict({
            "nodes": {
                "sk": {"type": "sketch_2d", "name": "S1"},
                "ex": {"type": "extrude_boss", "name": "E1", "depends_on": ["sk"]},
                "rv": {"type": "revolve_boss", "name": "R1", "depends_on": ["ex"]},
                "mr": {"type": "mirror", "name": "M1", "depends_on": ["rv"]},
            }
        })
        plan = {s["node_id"]: s["tool_name"] for s in ir.compile_execution_plan()}
        self.assertEqual(plan["sk"], "solidworks_create_sketch")
        self.assertEqual(plan["ex"], "solidworks_create_extrude")
        self.assertEqual(plan["rv"], "solidworks_revolve")
        self.assertEqual(plan["mr"], "solidworks_mirror_feature")


class TestM5MC3PolishAndInlineBudget(unittest.TestCase):
    def test_single_round_defer_save_and_visual_review_close_order(self):
        import server

        # 1. sw_self_heal max_rounds=1 + verification_spec 失败时不落盘且 close_on_finish=True 关文档
        fake_sw = mock.MagicMock()
        fake_doc = mock.MagicMock()
        fake_doc.GetTitle.return_value = "PartFail.SLDPRT"

        class _SingleFailExec:
            def __init__(self):
                self._sw_app = fake_sw
                self.last_model_doc = fake_doc

            def execute(self, graph_input, output_part_path=None, **_kw):
                self.seen_out = output_part_path
                r = mock.MagicMock()
                r.to_dict.return_value = {
                    "success": True,
                    "status": "COMPLETED",
                    "created_document": {"title": "PartFail.SLDPRT", "is_newly_created": True},
                    "mass_properties": {"volume_mm3": 100.0},
                    "created_features": ["Boss1"],
                    "succeeded_nodes": ["boss1"],
                }
                return r

        with tempfile.TemporaryDirectory() as td:
            out_p = str(Path(td) / "should_not_exist.SLDPRT")
            ex = _SingleFailExec()
            with mock.patch("sw_connect.save_document") as m_save:
                res = sw_self_heal.execute_graph_with_self_healing(
                    executor=ex,
                    graph_dict={"nodes": {}},
                    max_rounds=1,
                    output_part_path=out_p,
                    verification_spec={"min_volume_mm3": 5000.0},
                    close_on_finish=True,
                )
            self.assertEqual(res["status"], "failed")
            self.assertIsNone(ex.seen_out)
            m_save.assert_not_called()
            fake_sw.CloseDoc.assert_called_with("PartFail.SLDPRT")

        # 2. server self_heal=False: verification_spec 失败不落盘、不视觉评审、仍关新文档
        with tempfile.TemporaryDirectory() as td:
            out_p = str(Path(td) / "fail_single.SLDPRT")
            rev_dir = str(Path(td) / "rev")
            events = []
            sw_mock = mock.MagicMock()
            sw_mock.CloseDoc.side_effect = lambda title: events.append(("CloseDoc", title))
            doc_mock = mock.MagicMock()
            doc_mock.GetTitle.return_value = "FailDoc.SLDPRT"
            exec_mock = mock.MagicMock()
            exec_mock._sw_app = sw_mock
            exec_mock.last_model_doc = doc_mock

            def _fake_exec(**kw):
                events.append(("execute", kw.get("output_part_path"), kw.get("close_on_finish")))
                res_obj = mock.MagicMock()
                res_obj.to_dict.return_value = {
                    "success": True,
                    "status": "COMPLETED",
                    "created_document": {"title": "FailDoc.SLDPRT", "is_newly_created": True},
                    "mass_properties": {"volume_mm3": 100.0},
                    "created_features": ["Boss1"],
                    "succeeded_nodes": ["boss1"],
                }
                return res_obj

            exec_mock.execute.side_effect = _fake_exec
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch("scripts.cad_graph_executor.CADGraphExecutor", return_value=exec_mock), \
                 mock.patch("scripts.sw_connect.save_document", side_effect=lambda *a: events.append(("save", a[1])) or True), \
                 mock.patch("scripts.sw_review.run_review", side_effect=lambda *a, **kw: events.append(("review", a[1])) or ({"status": "ok"}, Path(rev_dir) / "r.json")), \
                 mock.patch.object(server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
                inp = server.FeatureGraphExecuteInput(
                    graph={"nodes": {}},
                    output_path=out_p,
                    self_heal=False,
                    close_on_finish=True,
                    run_visual_review=True,
                    review_output_dir=rev_dir,
                    verification_spec={"min_volume_mm3": 5000.0},
                )
                payload = json.loads(server.solidworks_execute_feature_graph(inp))

            self.assertEqual(payload["status"], "verification_failed")
            self.assertEqual(events, [("execute", None, False), ("CloseDoc", "FailDoc.SLDPRT")])

            # 3. 验收通过 + run_visual_review=True + close_on_finish=True 顺序：execute -> save -> review -> CloseDoc
            events.clear()
            exec_mock.last_model_doc = doc_mock
            exec_mock.execute.side_effect = lambda **kw: (
                events.append(("execute", kw.get("output_part_path"), kw.get("close_on_finish"))),
                mock.MagicMock(to_dict=lambda: {
                    "success": True,
                    "status": "COMPLETED",
                    "target_part_name": "PassPart",
                    "created_document": {"title": "PassDoc.SLDPRT", "is_newly_created": True},
                    "mass_properties": {"volume_mm3": 8000.0},
                    "created_features": ["Boss1"],
                    "succeeded_nodes": ["boss1"],
                }),
            )[1]
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch("scripts.cad_graph_executor.CADGraphExecutor", return_value=exec_mock), \
                 mock.patch("scripts.sw_connect.save_document", side_effect=lambda *a: events.append(("save", a[1])) or True), \
                 mock.patch("scripts.sw_review.run_review", side_effect=lambda *a, **kw: events.append(("review", a[1])) or ({"status": "ok"}, Path(rev_dir) / "r.json")), \
                 mock.patch.object(server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
                inp_ok = server.FeatureGraphExecuteInput(
                    graph={"nodes": {}},
                    output_path=out_p,
                    self_heal=False,
                    close_on_finish=True,
                    run_visual_review=True,
                    review_output_dir=rev_dir,
                    verification_spec={"min_volume_mm3": 5000.0},
                )
                payload_ok = json.loads(server.solidworks_execute_feature_graph(inp_ok))

            self.assertTrue(payload_ok["spec_verification"]["passed"])
            self.assertEqual(payload_ok["saved_file_path"], out_p)
            self.assertEqual(payload_ok["visual_review"]["status"], "ok")
            self.assertEqual(
                [e[0] for e in events],
                ["execute", "save", "review", "CloseDoc"],
            )

    def test_set_component_fixed_and_assembly_transform_order_and_overwrite_guard(self):
        asm = mock.MagicMock()
        comp = mock.MagicMock()
        comp.Name2 = "Comp-1"
        comp.Select4.return_value = True
        asm.FixComponent.return_value = True
        asm.UnfixComponent.return_value = True

        self.assertTrue(sw_assembly.set_component_fixed(asm, comp, fixed=True))
        asm.FixComponent.assert_called_once()
        self.assertTrue(sw_assembly.set_component_fixed(asm, comp, fixed=False))
        asm.UnfixComponent.assert_called_once()

        # Select4 失败回退 SelectByID2
        comp.Select4.return_value = False
        asm.Extension.SelectByID2.return_value = True
        self.assertTrue(sw_assembly.set_component_fixed(asm, comp, fixed=True))

        # 两者皆失败抛 RuntimeError
        asm.Extension.SelectByID2.return_value = False
        with self.assertRaises(RuntimeError):
            sw_assembly.set_component_fixed(asm, comp, fixed=True)

        # AssemblyGraphExecutor: fixed=True + angle_x_deg=45 -> False -> transform -> True; 且显式 save_path 覆写保护
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            existing_save = root / "already_there.SLDPRT"
            existing_save.write_bytes(b"KEEP_ME")
            out_asm = root / "asm_rot.SLDASM"

            asm_guard_dict = {
                "assembly_id": "asm_guard",
                "components": [
                    {
                        "id": "p1",
                        "save_path": str(existing_save),
                        "inline_graph": {"nodes": {"sk": {"type": "sketch_2d", "name": "S1", "parameters": {}}}},
                    }
                ],
                "mates": [],
            }
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)])}), \
                 mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None):
                ex = cad_graph_executor.AssemblyGraphExecutor(sw_app=mock.MagicMock(), sta_worker=None)
                res_err = ex.execute(asm_guard_dict, output_assembly_path=str(out_asm))
            self.assertFalse(res_err["success"])
            self.assertEqual(res_err["error_type"], "FileExistsError")
            self.assertEqual(existing_save.read_bytes(), b"KEEP_ME")

            # 旋转组件：先 Unfix -> Transform -> Fix；且验证 Python 侧符号公式渗透放行
            events = []
            part_exec_mock = mock.MagicMock()
            part_exec_mock.last_model_doc = None
            part_exec_mock.execute.return_value = mock.MagicMock(
                success=True, failed_nodes=[], succeeded_nodes=["sk"], diagnostics={}, created_document=None
            )
            fake_asm_doc = mock.MagicMock()
            fake_asm_doc.GetTitle.return_value = "AsmRot.SLDASM"
            fake_asm_doc.EditRebuild3.return_value = True
            fake_comp = mock.MagicMock()
            fake_comp.Name2 = "p1-1"

            asm_rot_dict = {
                "assembly_id": "asm_rot",
                "overwrite_existing": True,
                "components": [
                    {
                        "id": "p1",
                        "save_path": str(existing_save),
                        "fixed": True,
                        "angle_x_deg": 45.0,
                        "inline_graph": {
                            "equations": {"w": 60.0},
                            "nodes": {
                                "sk": {
                                    "type": "sketch_2d",
                                    "name": "S1",
                                    "parameters": {"shape": "rectangle", "width_m": '"w" / 1000.0', "height_m": 0.02},
                                }
                            },
                        },
                    }
                ],
                "mates": [],
            }
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)])}):
                path_security.validate_nested_tool_paths({"assembly": asm_rot_dict, "output_assembly_path": str(out_asm)})
                with mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None), \
                     mock.patch.object(cad_graph_executor, "CADGraphExecutor", return_value=part_exec_mock), \
                     mock.patch.object(cad_graph_executor, "new_document", return_value=fake_asm_doc), \
                     mock.patch.object(cad_graph_executor, "save_document"), \
                     mock.patch("sw_assembly.add_component", return_value=fake_comp), \
                     mock.patch("sw_assembly.set_component_fixed", side_effect=lambda _a, _c, fixed=True: events.append(("fix", fixed)) or True), \
                     mock.patch("sw_assembly.apply_component_transform_x", side_effect=lambda *a, **kw: events.append(("transform", round(kw.get("angle_rad", 0.0), 4))) or True), \
                     mock.patch("sw_measure.inspect_interference", return_value={"status": "pass", "interference_count": 0, "errors": []}):
                    ex2 = cad_graph_executor.AssemblyGraphExecutor(sw_app=mock.MagicMock(), sta_worker=None)
                    res_rot = ex2.execute(asm_rot_dict, output_assembly_path=str(out_asm))

            self.assertTrue(res_rot["success"], res_rot)
            self.assertEqual(events, [("fix", False), ("transform", round(math.radians(45.0), 4)), ("fix", True)])

    def test_assembly_executor_passes_same_thread_worker_to_inline_part_executor(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_asm = root / "asm_sta.SLDASM"
            captured_workers = []

            def _make_part_exec(**kw):
                captured_workers.append(kw.get("sta_worker"))
                m = mock.MagicMock()
                m.last_model_doc = None
                m.execute.return_value = mock.MagicMock(
                    success=True, failed_nodes=[], succeeded_nodes=["sk"], diagnostics={}, created_document=None
                )
                return m

            fake_asm_doc = mock.MagicMock()
            fake_asm_doc.GetTitle.return_value = "AsmSTA.SLDASM"
            fake_asm_doc.EditRebuild3.return_value = True
            fake_comp = mock.MagicMock()
            fake_comp.Name2 = "p1-1"

            asm_dict = {
                "assembly_id": "asm_sta",
                "components": [
                    {
                        "id": "p1",
                        "inline_graph": {"nodes": {"sk": {"type": "sketch_2d", "name": "S1", "parameters": {}}}},
                    }
                ],
                "mates": [],
            }
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)])}), \
                 mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None), \
                 mock.patch.object(cad_graph_executor, "CADGraphExecutor", side_effect=_make_part_exec), \
                 mock.patch.object(cad_graph_executor, "new_document", return_value=fake_asm_doc), \
                 mock.patch.object(cad_graph_executor, "save_document"), \
                 mock.patch("sw_assembly.add_component", return_value=fake_comp), \
                 mock.patch("sw_assembly.set_component_fixed", return_value=True), \
                 mock.patch("sw_measure.inspect_interference", return_value={"status": "pass", "interference_count": 0, "errors": []}):
                ex = cad_graph_executor.AssemblyGraphExecutor(sw_app=mock.MagicMock(), sta_worker=None)
                res = ex.execute(asm_dict, output_assembly_path=str(out_asm))
            self.assertTrue(res["success"], res)
            self.assertEqual(len(captured_workers), 1)
            self.assertIsNotNone(captured_workers[0])
            self.assertTrue(callable(getattr(captured_workers[0], "execute", None)))

    def test_m2_in_memory_context_budget_trimming(self):
        import server

        # 1. solidworks_list_edges 限流与 max_inline_bytes=0 不截断
        descriptors = [
            {
                "index": i,
                "body_index": 0,
                "length_mm": 25.0 + i,
                "mid_point_mm": [float(i), 0.0, 0.0],
                "direction": [1.0, 0.0, 0.0],
                "is_circle": False,
                "diameter_mm": None,
                "convexity": "convex",
                "errors": [],
                "edge": mock.MagicMock(),
            }
            for i in range(40)
        ]
        server._load_automation_modules()
        with mock.patch.object(server, "_active_part_required", return_value=(mock.MagicMock(), mock.MagicMock())), \
             mock.patch.object(server, "iter_model_edges", return_value=(descriptors, [])), \
             mock.patch.object(server, "filter_edges", return_value=(descriptors, [{"index": 99, "reasons": ["mismatch"]}])), \
             mock.patch.object(server, "_run_locked", side_effect=lambda op, fmt, **_kw: server._result(op(), fmt)):
            raw_unbounded = server.solidworks_list_edges(server.SolidWorksEdgeInspectionInput(max_inline_bytes=0))
            unbounded = json.loads(raw_unbounded)
            self.assertFalse(unbounded["truncated"])
            self.assertEqual(unbounded["returned_count"], 40)

            raw_trimmed = server.solidworks_list_edges(server.SolidWorksEdgeInspectionInput(max_inline_bytes=2048))
            self.assertLessEqual(len(raw_trimmed.encode("utf-8")), 2048)
            trimmed = json.loads(raw_trimmed)
            self.assertTrue(trimmed["truncated"])
            self.assertGreater(trimmed["omitted_edges"], 0)
            self.assertEqual(trimmed["returned_count"] + trimmed["omitted_edges"], 40)

        # 2. solidworks_extract_brep_graph 限流：子图邻接零悬空 ID + 负数拒绝
        brep_payload = {
            "status": "ok",
            "body_count": 1,
            "face_count": 20,
            "edge_count": 40,
            "faces": [{"face_id": i, "body_index": 0, "face_index": i, "surface_type": "plane" if i % 2 == 0 else "cylinder", "area_mm2": 100.0, "normal": [0.0, 0.0, 1.0]} for i in range(20)],
            "edges": [{"edge_id": j, "body_index": 0, "edge_index": j, "length_mm": 15.0, "is_circle": (j % 3 == 0)} for j in range(40)],
            "adjacency": [{"face_id": j % 20, "edge_id": j} for j in range(40)] + [{"face_id": (j + 1) % 20, "edge_id": j} for j in range(40)],
            "ambiguous_adjacency_count": 0,
        }
        with mock.patch.object(server, "_active_model_required", return_value=(mock.MagicMock(), mock.MagicMock())), \
             mock.patch("sw_brep.extract_brep_graph", return_value=brep_payload), \
             mock.patch.object(server, "_run_locked", side_effect=lambda op, fmt, **_kw: server._result(op(), server.ResponseFormat.JSON)):
            raw_full = server.solidworks_extract_brep_graph_tool(max_inline_bytes=0)
            self.assertFalse(json.loads(raw_full).get("truncated", False))

            raw_small = server.solidworks_extract_brep_graph_tool(max_inline_bytes=2400)
            self.assertLessEqual(len(raw_small.encode("utf-8")), 2400)
            small = json.loads(raw_small)
            self.assertTrue(small["truncated"])
            self.assertIn("summary", small)
            self.assertGreater(small["omitted_faces"], 0)
            self.assertGreater(small["omitted_edges"], 0)
            kept_fids = {f["face_id"] for f in small["faces"]}
            kept_eids = {e["edge_id"] for e in small["edges"]}
            for adj in small["adjacency"]:
                self.assertIn(adj["face_id"], kept_fids)
                self.assertIn(adj["edge_id"], kept_eids)

        err_neg = json.loads(server.solidworks_extract_brep_graph_tool(max_inline_bytes=-1))
        self.assertEqual(err_neg.get("status"), "error")


if __name__ == "__main__":
    unittest.main()

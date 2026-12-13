# -*- coding: utf-8 -*-
"""
v0.8.0-MC1 离线回归测试套件：
- M1：复合草图（entities/profile_points/sketch_fillets）、递归符号求值与 DFM 预检、
      5 类高级特征（REVOLVE_CUT/SHELL/MIRROR/DRAFT/COMBINE）、stepped_drive_shaft 显式 edge_semantics、_com_get 加固
- M2：get_solidworks_window_context（纯 Win32 无锁零 COM、中文 #32770 弹窗、UIPI err=5/87/token 分支）与 MCP 工具注册
- M3：path_security.py 严格 AST 符号表达式反例矩阵、CHAMFER 无选边抛 ValueError、
      sheet_metal_edge_flange 失败显式抛 RuntimeError、sw_edge_select 闭合整圆 vs 非闭合圆弧
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest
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
import sw_edge_select
import sw_manufacturing
import sw_part
import sw_process
import sw_symbolic_dfm


class _FakeSelectData:
    def __init__(self):
        self.Mark = 0


class _FakeSegment:
    def __init__(self, name="Line1", construction=False):
        self._name = name
        self.ConstructionGeometry = construction
        self.selected_marks = []

    def GetName(self):
        return self._name

    def Select4(self, append, sd):
        self.selected_marks.append(getattr(sd, "Mark", 0))
        return True


class _FakeFeature:
    def __init__(self, name="Feat1", segments=None):
        self.Name = name
        self._segments = segments or []
        self.selected_calls = []

    def GetSpecificFeature2(self):
        segs = self._segments

        class _Sk:
            def GetSketchSegments(self_inner):
                return segs

        return _Sk()

    def Select2(self, append, mark):
        self.selected_calls.append((append, mark))
        return True


class _FakeFace:
    def __init__(self, normal, is_plane=True, is_cyl=False, area_m2=0.01):
        self.Normal = normal
        self._is_plane = is_plane
        self._is_cyl = is_cyl
        self._area_m2 = area_m2
        self.select4_calls = []
        self.select2_calls = []

    def GetSurface(self):
        p, c = self._is_plane, self._is_cyl

        class _Surf:
            def IsPlane(self_inner):
                return p

            def IsCylinder(self_inner):
                return c

        return _Surf()

    def GetArea(self):
        return self._area_m2

    def Select4(self, append, sd):
        self.select4_calls.append((append, getattr(sd, "Mark", 0) if sd is not None else 0))
        return True

    def Select2(self, append, mark):
        self.select2_calls.append((append, mark))
        return True


def _make_mock_model(faces=None, selected_count=0):
    model = mock.MagicMock()
    model.FirstFeature.return_value = None
    model.ClearSelection2.return_value = True
    model.EditRebuild3.return_value = True
    model.Extension.SelectByID2.return_value = True
    model.SelectionManager.CreateSelectData.side_effect = lambda: _FakeSelectData()
    model.SelectionManager.GetSelectedObjectCount2.return_value = selected_count
    model.SketchManager.ActiveSketch = mock.MagicMock()
    model.SketchManager.ActiveSketch.Name = "Sketch1"
    model.SketchManager.CreateLine.side_effect = lambda *a: _FakeSegment("Line")
    model.SketchManager.CreateCircleByRadius.side_effect = lambda *a: _FakeSegment("Circle")
    model.SketchManager.CreateCenterLine.side_effect = lambda *a: _FakeSegment("CenterLine", True)
    model.SketchManager.CreateFillet.return_value = _FakeSegment("FilletArc")
    model.FeatureManager.FeatureRevolve2.return_value = _FakeFeature("CutRevolve1")
    model.FeatureManager.InsertMirrorFeature2.return_value = _FakeFeature("Mirror1")
    model.FeatureManager.InsertMultiFaceDraft.return_value = _FakeFeature("Draft1")
    model.FeatureManager.InsertCombineFeature.return_value = _FakeFeature("Combine1")
    model.InsertFeatureShell.return_value = _FakeFeature("Shell1")

    if faces is not None:
        body = mock.MagicMock()
        body.GetFaces.return_value = faces
        model.GetBodies2.return_value = [body]
    else:
        model.GetBodies2.return_value = []
    return model


class TestM1CompositeSketchAndAdvancedFeatures(unittest.TestCase):
    def test_recursive_symbolic_resolution_and_nested_dfm(self):
        raw_nodes = [
            {
                "id": "sk1",
                "type": "sketch_2d",
                "name": "Sketch_Composite",
                "parameters": {
                    "plane": "Front Plane",
                    "entities": [
                        {"type": "circle", "cx_m": 0.0, "cy_m": 0.0, "radius_m": '"outer_r" / 1000.0'},
                        {"type": "line", "x1_m": 0.0, "y1_m": 0.0, "x2_m": '"w" / 1000.0', "y2_m": 0.0, "construction": True},
                    ],
                    "profile_points": [[0.0, 0.0], ['"w" / 1000.0', 0.0], ['"w" / 1000.0', '"h" / 1000.0']],
                    "sketch_fillets": [{"x_m": '"w" / 1000.0', "y_m": 0.0, "radius_m": '"fillet_r" / 1000.0'}],
                },
                "depends_on": [],
            }
        ]
        orig_snapshot = json.dumps(raw_nodes, sort_keys=True)
        resolved, env, findings = sw_symbolic_dfm.resolve_symbolic_parameters(
            raw_nodes,
            equations={"outer_r": 25.0, "w": 60.0, "h": 40.0, "fillet_r": 3.0},
        )
        self.assertEqual(findings, [])
        self.assertEqual(json.dumps(raw_nodes, sort_keys=True), orig_snapshot, "不得修改原输入对象")
        params = resolved[0]["parameters"]
        self.assertAlmostEqual(params["entities"][0]["radius_m"], 0.025)
        self.assertAlmostEqual(params["entities"][1]["x2_m"], 0.060)
        self.assertAlmostEqual(params["profile_points"][2][1], 0.040)
        self.assertAlmostEqual(params["sketch_fillets"][0]["radius_m"], 0.003)

        # 嵌套非正尺寸应被 DFM 静态预检捕获
        bad_nodes = [
            {
                "id": "sk_bad",
                "type": "sketch_2d",
                "parameters": {
                    "entities": [{"type": "circle", "radius_m": -0.005}],
                    "sketch_fillets": [{"radius_mm": 0.0}],
                },
            }
        ]
        dfm = sw_symbolic_dfm.preflight_dfm_and_constraints(bad_nodes)
        self.assertEqual(dfm["status"], "fail")
        self.assertEqual(dfm["error_count"], 2)

    def test_stepped_drive_shaft_has_explicit_edge_semantics(self):
        graph = sw_symbolic_dfm.build_template_feature_graph("stepped_drive_shaft")
        chamfer_node = graph["nodes"]["chamfer_end"]
        self.assertEqual(
            chamfer_node["parameters"].get("edge_semantics"),
            {"circular": True, "max_edges": 1},
        )

    def test_com_get_fallback_does_not_call_cdispatch_property(self):
        class CDispatch:
            def __call__(self, *args):
                raise TypeError("COM property object is not callable")

        fake_prop = CDispatch()

        class _Obj:
            EquationMgr = fake_prop

        with mock.patch.dict(sys.modules, {"sw_connect": None, "scripts.sw_connect": None}):
            val = sw_symbolic_dfm._com_get(_Obj(), "EquationMgr")
            self.assertIs(val, fake_prop)

    def test_composite_sketch_entities_profile_points_and_fillets(self):
        model = _make_mock_model()
        created_lines = []
        created_circles = []

        def _fake_line(_m, x1, y1, x2, y2):
            seg = _FakeSegment(f"L{len(created_lines)}")
            created_lines.append((x1, y1, x2, y2, seg))
            return seg

        def _fake_circle(_m, cx, cy, r):
            seg = _FakeSegment(f"C{len(created_circles)}")
            created_circles.append((cx, cy, r, seg))
            return seg

        ir = feature_graph_ir.compile_feature_graph_from_dict({
            "part_name": "CompositeTest",
            "nodes": {
                "sk1": {
                    "type": "sketch_2d",
                    "name": "Sketch_Comp",
                    "parameters": {
                        "plane": "Front Plane",
                        "entities": [
                            {"type": "circle", "cx_m": 0.0, "cy_m": 0.0, "radius_m": 0.02, "construction": True},
                            {"type": "centerline", "x1_m": 0.0, "y1_m": -0.05, "x2_m": 0.0, "y2_m": 0.05},
                        ],
                        "profile_points": [[0.0, 0.0], [0.05, 0.0], [0.05, 0.03]],
                        "closed": True,
                        "sketch_fillets": [{"x_m": 0.05, "y_m": 0.0, "radius_m": 0.004}],
                    },
                    "depends_on": [],
                }
            },
        })

        with mock.patch.object(cad_graph_executor, "start_sketch"), \
             mock.patch.object(cad_graph_executor, "end_sketch"), \
             mock.patch.object(cad_graph_executor, "sketch_line", side_effect=_fake_line), \
             mock.patch.object(cad_graph_executor, "sketch_circle", side_effect=_fake_circle):
            executor = cad_graph_executor.CADGraphExecutor(ir)
            node = ir.nodes["sk1"]
            res = executor._dispatch_feature(model, node, {})

        self.assertEqual(res, "Sketch_Comp")
        self.assertEqual(len(created_circles), 1)
        self.assertTrue(created_circles[0][3].ConstructionGeometry)
        # 3 点闭合折线应生成 3 条边（含自动闭合末点->首点）
        self.assertEqual(len(created_lines), 3)
        model.SketchManager.CreateCenterLine.assert_called_once()
        model.SketchManager.CreateFillet.assert_called_once_with(0.004, 1)

    def test_five_advanced_features_dispatch(self):
        top_face = _FakeFace([0.0, 0.0, 1.0], is_plane=True, area_m2=0.05)
        side_face = _FakeFace([1.0, 0.0, 0.0], is_plane=True, area_m2=0.02)
        model = _make_mock_model(faces=[top_face, side_face])
        model.FeatureByName.side_effect = lambda name: _FakeFeature(
            name, segments=[_FakeSegment("Axis1", construction=True)]
        )

        ir = feature_graph_ir.compile_feature_graph_from_dict({
            "part_name": "Advanced5",
            "nodes": {
                "sk": {"type": "sketch_2d", "name": "Sk1", "parameters": {"shape": "rectangle", "width_m": 0.04, "height_m": 0.04}},
                "rcut": {"type": "revolve_cut", "name": "RevCut1", "parameters": {"angle_rad": math.pi * 2}, "depends_on": ["sk"]},
                "sh": {"type": "shell", "name": "Shell1", "parameters": {"thickness_mm": 2.0, "face_semantics": {"normal_dir": [0, 0, 1], "surface_type": "plane"}}, "depends_on": ["rcut"]},
                "mir": {"type": "mirror", "name": "Mirror1", "parameters": {"mirror_plane_name": "Right Plane"}, "depends_on": ["sh"]},
                "dr": {
                    "type": "draft",
                    "name": "Draft1",
                    "parameters": {
                        "angle_deg": 3.0,
                        "neutral_face_semantics": {"normal_dir": [0, 0, 1], "surface_type": "plane"},
                        "draft_face_semantics": {"normal_dir": [1, 0, 0], "surface_type": "plane"},
                    },
                    "depends_on": ["mir"],
                },
                "cmb": {"type": "combine", "name": "Combine1", "parameters": {"body_names": ["Body1", "Body2"], "operation": "subtract"}, "depends_on": ["dr"]},
            },
        })

        plan = ir.compile_execution_plan()
        tool_names = {s["node_id"]: s["tool_name"] for s in plan}
        self.assertEqual(tool_names["rcut"], "solidworks_revolve_cut")
        self.assertEqual(tool_names["sh"], "solidworks_shell")
        self.assertEqual(tool_names["mir"], "solidworks_mirror_feature")
        self.assertEqual(tool_names["dr"], "solidworks_draft")
        self.assertEqual(tool_names["cmb"], "solidworks_combine")

        executor = cad_graph_executor.CADGraphExecutor(ir)
        executor._current_graph = ir
        entity_map = {"sk": "Sk1"}
        self.assertEqual(executor._dispatch_feature(model, ir.nodes["rcut"], entity_map), "RevCut1")
        # 确认 FeatureRevolve2 第 4 参 IsCut=True
        self.assertTrue(model.FeatureManager.FeatureRevolve2.call_args[0][3])

        entity_map["rcut"] = "RevCut1"
        self.assertEqual(executor._dispatch_feature(model, ir.nodes["sh"], entity_map), "Shell1")
        model.InsertFeatureShell.assert_called_once_with(0.002, False)

        entity_map["sh"] = "Shell1"
        self.assertEqual(executor._dispatch_feature(model, ir.nodes["mir"], entity_map), "Mirror1")

        entity_map["mir"] = "Mirror1"
        self.assertEqual(executor._dispatch_feature(model, ir.nodes["dr"], entity_map), "Draft1")
        self.assertIn((False, 1), top_face.select4_calls)
        self.assertIn((True, 2), side_face.select4_calls)
        model.FeatureManager.InsertMultiFaceDraft.assert_called_once_with(
            math.radians(3.0), False, False, 0, False, False
        )

        entity_map["dr"] = "Draft1"
        self.assertEqual(executor._dispatch_feature(model, ir.nodes["cmb"], entity_map), "Combine1")
        model.FeatureManager.InsertCombineFeature.assert_called_once()
        cmb_args = model.FeatureManager.InsertCombineFeature.call_args[0]
        self.assertEqual(cmb_args[0], 15902)
        for arg in cmb_args[1:]:
            self.assertTrue(arg is None or getattr(arg, "value", None) is None)

    def test_draft_insert_multi_face_draft_signature_and_compat(self):
        import types
        model = _make_mock_model()
        sw_part.draft(
            model,
            0.05,
            flip_dir=True,
            edge_draft=True,
            prop_type=4,
            is_step_draft=True,
            is_body_draft=True,
        )
        model.FeatureManager.InsertMultiFaceDraft.assert_called_once_with(
            0.05, True, True, 4, True, True
        )

        # 旧参名 draft_type / step_draft_type 向后兼容映射
        model2 = _make_mock_model()
        sw_part.draft(model2, 0.1, draft_type=1, step_draft_type=2)
        model2.FeatureManager.InsertMultiFaceDraft.assert_called_once_with(
            0.1, False, True, 0, True, False
        )

        # 未暴露 InsertMultiFaceDraft 时必须显式报错
        broken_model = types.SimpleNamespace(FeatureManager=types.SimpleNamespace())
        with self.assertRaises(AttributeError):
            sw_part.draft(broken_model, 0.05)


class TestM2WindowContextAndUipi(unittest.TestCase):
    def test_parse_active_doc_title(self):
        self.assertEqual(sw_process._parse_active_doc_title("SOLIDWORKS Premium 2026 - [Part1.SLDPRT]"), "Part1.SLDPRT")
        self.assertEqual(sw_process._parse_active_doc_title("SOLIDWORKS 2026 - 阶梯轴.SLDPRT"), "阶梯轴.SLDPRT")
        self.assertEqual(sw_process._parse_active_doc_title(""), "")

    def test_query_process_elevation_error_branches(self):
        fake_k32 = mock.MagicMock()
        fake_adv = mock.MagicMock()
        fake_k32.OpenProcess.return_value = 0

        with mock.patch.object(sw_process, "_get_isolated_win_dlls", return_value=(fake_k32, fake_adv)):
            with mock.patch.object(sw_process.ctypes, "get_last_error", return_value=87):
                self.assertEqual(sw_process._query_process_elevation(1234), ("process_exited", None))
            with mock.patch.object(sw_process.ctypes, "get_last_error", return_value=5):
                self.assertEqual(sw_process._query_process_elevation(1234), ("access_denied_likely_elevated", True))

        # OpenProcess 成功但 OpenProcessToken 报 5
        fake_k32.OpenProcess.return_value = 999
        fake_adv.OpenProcessToken.return_value = 0
        with mock.patch.object(sw_process, "_get_isolated_win_dlls", return_value=(fake_k32, fake_adv)), \
             mock.patch.object(sw_process.ctypes, "get_last_error", return_value=5):
            self.assertEqual(sw_process._query_process_elevation(1234), ("token_access_denied_elevated", True))
            fake_k32.CloseHandle.assert_called_with(999)

    def test_get_window_context_captures_chinese_modal_and_uipi(self):
        fake_inst = [{"pid": 4321, "year": 2026, "exe_path": "C:\\SW\\SLDWORKS.exe", "window_title": "SOLIDWORKS 2026 - [支架.SLDPRT]", "responding": False}]
        fake_main = {"hwnd": 1001, "title": "SOLIDWORKS 2026 - [支架.SLDPRT]", "class_name": "SldWorks", "rect": {"left": 0, "top": 0, "right": 1920, "bottom": 1080, "width": 1920, "height": 1080}}
        fake_modals = [{"hwnd": 2002, "title": "重建模型错误 - 是否继续?", "class_name": "#32770", "rect": {"left": 600, "top": 400, "right": 900, "bottom": 550, "width": 300, "height": 150}}]

        with mock.patch.object(sw_process, "list_solidworks_instances", return_value=fake_inst), \
             mock.patch.object(sw_process, "_enumerate_pid_windows", return_value=(fake_main, fake_modals)), \
             mock.patch.object(sw_process, "_query_process_elevation", return_value=("access_denied_likely_elevated", True)), \
             mock.patch.object(sw_process, "_is_current_process_elevated", return_value=False):
            ctx = sw_process.get_solidworks_window_context()

        self.assertEqual(ctx["status"], "ok")
        self.assertTrue(ctx["running"])
        self.assertEqual(ctx["active_doc_title"], "支架.SLDPRT")
        self.assertTrue(ctx["has_modal_dialog"])
        self.assertEqual(ctx["modal_dialogs"][0]["title"], "重建模型错误 - 是否继续?")
        self.assertTrue(ctx["uipi_blocked"])
        self.assertFalse(ctx["cua_ready"])
        self.assertGreaterEqual(len(ctx["cua_warnings"]), 3)

    def test_mcp_tool_registered_and_lock_free(self):
        import server
        self.assertIn("solidworks_get_window_context", server.mcp._tool_manager._tools)
        with mock.patch.object(sw_process, "list_solidworks_instances", return_value=[]):
            raw = server.solidworks_get_window_context_tool()
            data = json.loads(raw)
            self.assertEqual(data["status"], "not_running")
            self.assertFalse(data["running"])


class TestM3SandboxAndP1P2Fixes(unittest.TestCase):
    def test_path_security_symbolic_expr_matrix(self):
        # 放行合法符号算术表达式（仅尺寸键）
        self.assertFalse(path_security._is_path_like("width_m", '"width" / 1000.0'))
        self.assertFalse(path_security._is_path_like("radius_mm", "(a + 2) * 0.5"))
        self.assertFalse(path_security._is_path_like("depth_m", 'max("d1", 10) / 1000.0'))

        # 拦截绕过与路径反例
        self.assertTrue(path_security._is_path_like("width_m", "../etc/passwd"))
        self.assertTrue(path_security._is_path_like("width_m", "a/b/c"))
        self.assertTrue(path_security._is_path_like("width_m", '"a"/b/c.py'))
        self.assertTrue(path_security._is_path_like("path_m", '"width" / 1000.0'))
        self.assertTrue(path_security._is_path_like("output_path", '"width" / 1000.0'))

    def test_chamfer_without_semantics_and_no_selection_raises_value_error(self):
        model = _make_mock_model(selected_count=0)
        ir = feature_graph_ir.compile_feature_graph_from_dict({
            "part_name": "ChamferFail",
            "nodes": {
                "ch1": {"type": "chamfer", "name": "Chamfer1", "parameters": {"distance_m": 0.002}},
            },
        })
        executor = cad_graph_executor.CADGraphExecutor(ir)
        with self.assertRaises(ValueError):
            executor._dispatch_feature(model, ir.nodes["ch1"], {})

    def test_sheet_metal_edge_flange_none_raises_and_calls_once(self):
        model = _make_mock_model(selected_count=0)
        edge = mock.MagicMock()
        body = mock.MagicMock()
        body.GetEdges.return_value = [edge]
        model.GetBodies2.return_value = [body]
        model.FeatureManager.InsertSheetMetalEdgeFlange2.return_value = None

        with self.assertRaises(RuntimeError):
            sw_manufacturing.sheet_metal_edge_flange(model, length_m=0.02, angle_deg=90.0)
        self.assertEqual(model.FeatureManager.InsertSheetMetalEdgeFlange2.call_count, 1)

    def test_edge_select_closed_circle_vs_open_arc_fallback(self):
        def _make_arc_edge(start_pt, end_pt, radius_m=0.01):
            e = mock.MagicMock()
            curve = mock.MagicMock()
            curve.IsLine.return_value = False
            curve.IsCircle.return_value = True
            e.GetCurve.return_value = curve
            e.GetCurveParams2.return_value = [0, 0, 0, 0, 0, 1, radius_m]
            e.GetLength.side_effect = RuntimeError("GetLength unavailable")
            sv = mock.MagicMock()
            sv.GetPoint.return_value = start_pt
            ev = mock.MagicMock()
            ev.GetPoint.return_value = end_pt
            e.GetStartVertex.return_value = sv
            e.GetEndVertex.return_value = ev
            return e

        # 闭合整圆：起终点重合 -> 用 pi * d 估算周长
        closed_desc = sw_edge_select.describe_edge(_make_arc_edge([0.01, 0, 0], [0.01, 0, 0], 0.01), 0)
        self.assertAlmostEqual(closed_desc["diameter_mm"], 20.0, places=4)
        self.assertAlmostEqual(closed_desc["length_mm"], math.pi * 20.0, places=3)

        # 非闭合圆弧：起终点不重合 -> 不强行按整圆估算 length_mm
        open_desc = sw_edge_select.describe_edge(_make_arc_edge([0.01, 0, 0], [0.0, 0.01, 0], 0.01), 1)
        self.assertAlmostEqual(open_desc["diameter_mm"], 20.0, places=4)
        self.assertIsNone(open_desc["length_mm"])


if __name__ == "__main__":
    unittest.main()

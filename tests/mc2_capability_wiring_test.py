"""MC-2 离线回归测试：B-Rep 语义选边、符号化 AST/DFM、制造派发、双闭环自愈、5 套工业模板与 4 个新 MCP 工具（零 COM / 零 SKIP）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_SERVER_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "mcp-server"
SCRIPTS_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "scripts"
VENDOR_ROOT = REPO_ROOT / "vendor" / "solidworks-automation-skill"

for _p in (str(VENDOR_ROOT), str(SCRIPTS_DIR), str(MCP_SERVER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cad_graph_executor
import feature_graph_ir
import server
import sw_brep
import sw_manufacturing
import sw_self_heal
import sw_symbolic_dfm


def _make_face(
    *,
    is_plane: bool = True,
    is_cyl: bool = False,
    area_m2: float = 0.0025,
    normal=(0.0, 0.0, 1.0),
    face_id: int = 0,
    box=None,
):
    surf = mock.MagicMock()
    surf.IsPlane.return_value = is_plane
    surf.IsCylinder.return_value = is_cyl
    face = mock.MagicMock()
    face.GetSurface.return_value = surf
    face.GetArea.return_value = area_m2
    face.Normal = normal
    face.GetFaceId.return_value = face_id
    if box is not None:
        face.GetBox.return_value = box
    else:
        face.GetBox.return_value = None
    face.Select4.return_value = True
    face.Select2.return_value = True
    return face


class TestM1BRepSemanticsAndTools(unittest.TestCase):
    def test_extract_brep_graph_com_different_wrapper_matches_by_face_id(self):
        f_top_a = _make_face(is_plane=True, area_m2=0.0025, normal=(0.0, 0.0, 1.0), face_id=101)
        f_top_b = _make_face(is_plane=True, area_m2=0.0025, normal=(0.0, 0.0, 1.0), face_id=101)
        f_cyl_a = _make_face(is_plane=False, is_cyl=True, area_m2=0.0005, normal=(1.0, 0.0, 0.0), face_id=202)
        f_cyl_b = _make_face(is_plane=False, is_cyl=True, area_m2=0.0005, normal=(1.0, 0.0, 0.0), face_id=202)

        edge = mock.MagicMock()
        edge.GetCurveParams2.return_value = [0, 0, 0, 0.05, 0, 0, 0.0]
        edge.GetLength.return_value = 0.05
        edge.GetTwoAdjacentFaces2.return_value = [f_top_b, f_cyl_b]

        body = mock.MagicMock()
        body.GetFaces.return_value = [f_top_a, f_cyl_a]
        body.GetEdges.return_value = [edge]

        model = mock.MagicMock()
        model.GetBodies2.return_value = [body]
        model.Extension.GetPersistReference3.return_value = None

        graph = sw_brep.extract_brep_graph(model)
        self.assertEqual(graph["status"], "ok")
        self.assertEqual(graph["ambiguous_adjacency_count"], 0)
        self.assertEqual(len(graph["adjacency"]), 2)
        self.assertEqual({a["face_id"] for a in graph["adjacency"]}, {0, 1})

    def test_extract_brep_graph_parallel_equal_area_collision_marked_ambiguous(self):
        # 两个对称平行等面积平面且无 FaceId / PersistRef / GetBox，绝不静默误合并
        f1 = _make_face(is_plane=True, area_m2=0.001, normal=(0.0, 0.0, 1.0), face_id=0, box=None)
        f2 = _make_face(is_plane=True, area_m2=0.001, normal=(0.0, 0.0, 1.0), face_id=0, box=None)
        f_wrapper = _make_face(is_plane=True, area_m2=0.001, normal=(0.0, 0.0, 1.0), face_id=0, box=None)

        edge = mock.MagicMock()
        edge.GetCurveParams2.return_value = [0, 0, 0, 0.02, 0, 0, 0.0]
        edge.GetLength.return_value = 0.02
        edge.GetTwoAdjacentFaces2.return_value = [f_wrapper]

        body = mock.MagicMock()
        body.GetFaces.return_value = [f1, f2]
        body.GetEdges.return_value = [edge]

        model = mock.MagicMock()
        model.GetBodies2.return_value = [body]
        model.Extension.GetPersistReference3.return_value = None

        graph = sw_brep.extract_brep_graph(model)
        self.assertEqual(graph["status"], "ok")
        self.assertEqual(graph["ambiguous_adjacency_count"], 1)
        self.assertEqual(graph["adjacency"], [])

    def test_face_persist_key_supports_memoryview(self):
        f_a = _make_face(is_plane=True, area_m2=0.0025, normal=(0.0, 0.0, 1.0), face_id=0)
        f_b = _make_face(is_plane=True, area_m2=0.0025, normal=(0.0, 0.0, 1.0), face_id=0)

        class FakeExt:
            def GetPersistReference3(self, _face):
                return memoryview(b"\x01\x02\x03\x04")

        class FakeModel:
            Extension = FakeExt()

        model = FakeModel()
        key_a = sw_brep._face_persist_key(model, f_a)
        key_b = sw_brep._face_persist_key(model, f_b)
        self.assertEqual(key_a, ("persist_ref", b"\x01\x02\x03\x04"))
        self.assertEqual(key_a, key_b)

    def test_select_edge_by_semantics_and_sheet_metal_flange(self):
        f_top = _make_face(is_plane=True, normal=(0.0, 0.0, 1.0), face_id=1)
        f_side = _make_face(is_plane=True, normal=(1.0, 0.0, 0.0), face_id=2)

        e_short = mock.MagicMock()
        e_short.GetCurveParams2.return_value = [0, 0, 0, 1, 0, 0, 0.0]
        e_short.GetLength.return_value = 0.01  # 10 mm
        e_short.GetStartVertex.return_value.GetPoint.return_value = [0.0, 0.0, 0.0]
        e_short.GetEndVertex.return_value.GetPoint.return_value = [0.01, 0.0, 0.0]
        e_short.GetTwoAdjacentFaces2.return_value = [f_side]
        e_short.Select2.return_value = True

        e_long = mock.MagicMock()
        e_long.GetCurveParams2.return_value = [0, 0, 0, 1, 0, 0, 0.0]
        e_long.GetLength.return_value = 0.08  # 80 mm
        e_long.GetStartVertex.return_value.GetPoint.return_value = [0.0, 0.0, 0.0]
        e_long.GetEndVertex.return_value.GetPoint.return_value = [0.08, 0.0, 0.0]
        e_long.GetTwoAdjacentFaces2.return_value = [f_top]
        e_long.Select2.return_value = True

        body = mock.MagicMock()
        body.GetEdges.return_value = [e_short, e_long]
        model = mock.MagicMock()
        model.GetBodies2.return_value = [body]
        model.FeatureManager.InsertSheetMetalEdgeFlange2.return_value = mock.MagicMock(Name="EdgeFlange1")

        res = sw_brep.select_edge_by_semantics(
            model,
            normal_dir=(0, 0, 1),
            surface_type="plane",
            min_length_mm=50.0,
            max_edges=1,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["selected_count"], 1)
        self.assertAlmostEqual(res["selected"][0]["length_mm"], 80.0, places=2)

        feat = sw_manufacturing.sheet_metal_edge_flange(
            model,
            length_m=0.02,
            angle_deg=90.0,
            edge_semantics={"normal_dir": (0, 0, 1), "min_length_mm": 50.0},
        )
        self.assertIsNotNone(feat)
        model.FeatureManager.InsertSheetMetalEdgeFlange2.assert_called_once()

    def test_m1_mcp_tools_wired(self):
        tools = server.mcp._tool_manager._tools
        self.assertIn("solidworks_select_by_semantics", tools)
        self.assertIn("solidworks_recognize_step_features", tools)

        fake_model = mock.MagicMock()
        with mock.patch.object(server, "_active_model_required", return_value=(mock.MagicMock(), fake_model)):
            with mock.patch("sw_brep.select_edge_by_semantics", return_value={"status": "ok", "selected_count": 1, "selected": [{"index": 0}]}):
                raw = server.solidworks_select_by_semantics_tool(
                    server._SelectBySemanticsInput(target="edge", normal_dir=[0, 0, 1])
                )
                data = json.loads(raw)
                self.assertEqual(data["status"], "ok")
                self.assertEqual(data["selected_count"], 1)

            with mock.patch("sw_brep.recognize_step_features", return_value={"status": "ok", "recognized": {"planar_faces": 2}}):
                raw_rec = server.solidworks_recognize_step_features_tool(
                    server._RecognizeStepFeaturesInput()
                )
                self.assertEqual(json.loads(raw_rec)["recognized"]["planar_faces"], 2)


class TestM2SymbolicDfmAndExecutorDispatch(unittest.TestCase):
    def test_restricted_ast_evaluator_safe_and_blocks_injection(self):
        self.assertAlmostEqual(sw_symbolic_dfm.evaluate_symbolic_expression('"width" * 0.5 + max(2, 5)', {"width": 100.0}), 55.0)
        with self.assertRaises(ValueError):
            sw_symbolic_dfm.evaluate_symbolic_expression('__import__("os").system("echo hi")', {})
        with self.assertRaises(ValueError):
            sw_symbolic_dfm.evaluate_symbolic_expression("10 / 0", {})
        with self.assertRaises(ValueError):
            sw_symbolic_dfm._resolve_equation_env({"a": '"b" + 1', "b": '"a" + 1'})
        _rn, _renv, cyc_findings = sw_symbolic_dfm.resolve_symbolic_parameters([], equations={"a": '"b" + 1', "b": '"a" + 1'})
        self.assertTrue(any(f.code == "SYMBOLIC_EXPR_ERROR" for f in cyc_findings))

    def test_apply_equations_updates_existing_and_mock_compatible(self):
        eq_mgr = mock.MagicMock()
        eq_mgr.GetCount.return_value = 1
        eq_mgr.Equation.return_value = '"width" = 50'
        model = mock.MagicMock()
        model.GetEquationMgr.return_value = eq_mgr

        res = sw_symbolic_dfm.apply_equations_to_model(model, {"width": 120, "depth": '"width" * 0.2'})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["updated_count"], 1)
        self.assertEqual(res["added_count"], 1)
        eq_mgr.Delete.assert_called_once_with(0)
        self.assertEqual(eq_mgr.Add2.call_count, 2)

    def test_p0_1_apply_equations_multi_update_descending_delete_no_index_shift(self):
        class StatefulEquationMgr:
            def __init__(self, initial):
                self.items = list(initial)
                self.delete_calls = []

            def GetCount(self):
                return len(self.items)

            def Equation(self, idx):
                return self.items[idx]

            def Delete(self, idx):
                self.delete_calls.append(idx)
                self.items.pop(idx)

            def Add2(self, _idx, line, _solve):
                self.items.append(line)

            def EvaluateAll(self):
                return 0

        eq_mgr = StatefulEquationMgr(['"width" = 50', '"keep_me" = 10', '"height" = 40', '"wall" = 5'])
        model = mock.MagicMock()
        model.GetEquationMgr.return_value = eq_mgr

        res = sw_symbolic_dfm.apply_equations_to_model(
            model,
            {"width": 120, "height": 80, "wall": 8, "depth": '"width" * 0.5'},
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["updated_count"], 3)
        self.assertEqual(res["added_count"], 1)
        # 必须按索引降序删除（3 -> 2 -> 0），避免索引前移删错 "keep_me" 或刚新增的方程
        self.assertEqual(eq_mgr.delete_calls, [3, 2, 0])
        self.assertEqual(
            eq_mgr.items,
            ['"keep_me" = 10', '"width" = 120', '"height" = 80', '"wall" = 8', '"depth" = "width" * 0.5'],
        )

    def test_p0_2_symbolic_evaluator_blocks_chained_power_overflow_and_deep_ast(self):
        # 链式幂运算触发指数爆炸 -> 必须安全转为 ValueError，不得抛出未捕获 OverflowError
        with self.assertRaises(ValueError):
            sw_symbolic_dfm.evaluate_symbolic_expression("((9 ** 16) ** 16) ** 16", {})
        # 超长表达式
        long_expr = "1 + " * 200 + "1"
        with self.assertRaises(ValueError):
            sw_symbolic_dfm.evaluate_symbolic_expression(long_expr, {})
        # 超深嵌套表达式 -> 必须安全转为 ValueError，不得抛出 RecursionError
        deep_expr = "abs(" * 30 + "1" + ")" * 30
        with self.assertRaises(ValueError):
            sw_symbolic_dfm.evaluate_symbolic_expression(deep_expr, {})
        # 节点总数超限（长度 <= 512 但 AST 节点 > 128）
        many_nodes_expr = "+".join(["1"] * 75)
        self.assertLessEqual(len(many_nodes_expr), 512)
        with self.assertRaises(ValueError):
            sw_symbolic_dfm.evaluate_symbolic_expression(many_nodes_expr, {})

    def test_preflight_dfm_handles_symbolic_and_meter_keys(self):
        nodes = [
            {"id": "n1", "type": "extrude_cut", "parameters": {"depth_m": '"d" / 1000.0', "hole_dia_m": 0.0005}},
            {"id": "n2", "type": "rib", "parameters": {"thickness_m": 0.001}},
            {"id": "n3", "type": "extrude_boss", "parameters": {"depth_m": '"bad_var" + 1'}},
        ]
        res = sw_symbolic_dfm.preflight_dfm_and_constraints(nodes, equations={"d": 10.0})
        self.assertEqual(res["status"], "fail")
        codes = {f["code"] for f in res["findings"]}
        self.assertIn("DFM_MIN_HOLE_DIA", codes)
        self.assertIn("DFM_THIN_RIB", codes)
        self.assertIn("SYMBOLIC_EXPR_ERROR", codes)

    def test_executor_dispatches_extended_primitives_and_rolls_back_dirty_feature(self):
        fake_sw = mock.MagicMock()
        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "Part1"
        fake_model.GetPathName.return_value = ""
        fake_model.FirstFeature.return_value = None
        fake_model.Extension.SelectByID2.return_value = True
        fake_model.FeatureManager.InsertRefPlane.return_value = mock.MagicMock(Name="Plane1")

        graph = {
            "graph_id": "dispatch_ext",
            "target_part_name": "ext_part",
            "equations": {"thk": 2.0},
            "nodes": {
                "p1": {"type": "reference_plane", "name": "Plane_Off", "parameters": {"base_plane": "Front Plane", "offset_mm": 10.0}, "depends_on": []},
                "sk1": {"type": "sketch_2d", "name": "Sk1", "parameters": {"plane": "Front Plane", "shape": "circle", "radius_m": 0.01}, "depends_on": ["p1"]},
                "sk2": {"type": "sketch_2d", "name": "Sk2", "parameters": {"plane": "Plane_Off", "shape": "circle", "radius_m": 0.005}, "depends_on": ["sk1"]},
                "sw1": {"type": "sweep", "name": "Sweep1", "parameters": {}, "depends_on": ["sk1", "sk2"]},
                "lf1": {"type": "loft", "name": "Loft1", "parameters": {}, "depends_on": ["sk1", "sk2"]},
                "rb1": {"type": "rib", "name": "Rib1", "parameters": {"thickness_mm": 4.0}, "depends_on": ["sk1"]},
                "bf1": {"type": "sheet_metal_base_flange", "name": "BF1", "parameters": {"thickness_mm": '"thk"'}, "depends_on": ["sk1"]},
                "ef1": {"type": "sheet_metal_edge_flange", "name": "EF1", "parameters": {"length_mm": 15.0, "angle_deg": 90.0}, "depends_on": ["bf1"]},
            },
        }

        executor = cad_graph_executor.CADGraphExecutor(sta_worker=None, sw_app=fake_sw, auto_rollback_on_failure=True)
        with (
            mock.patch.object(cad_graph_executor, "start_sketch"),
            mock.patch.object(cad_graph_executor, "sketch_circle"),
            mock.patch.object(cad_graph_executor, "end_sketch"),
            mock.patch.object(cad_graph_executor, "current_sketch_name", side_effect=lambda _m, fallback="Sk": fallback),
            mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None),
            mock.patch("sw_manufacturing.create_sweep_native", return_value=mock.MagicMock(Name="Sweep1")) as m_sweep,
            mock.patch("sw_manufacturing.create_loft_native", return_value=mock.MagicMock(Name="Loft1")) as m_loft,
            mock.patch("sw_manufacturing.create_rib_native", return_value=mock.MagicMock(Name="Rib1")) as m_rib,
            mock.patch("sw_manufacturing.sheet_metal_base_flange", return_value=mock.MagicMock(Name="BF1")) as m_bf,
            mock.patch("sw_manufacturing.sheet_metal_edge_flange", return_value=mock.MagicMock(Name="EF1")) as m_ef,
        ):
            res = executor.execute(graph, model_doc=fake_model, collect_metrics=False, preflight_dfm=True, apply_equations=True)
            self.assertTrue(res.success, res.diagnostics)
            m_sweep.assert_called_once()
            m_loft.assert_called_once()
            m_rib.assert_called_once()
            m_bf.assert_called_once()
            m_ef.assert_called_once()

        fake_model.FirstFeature.return_value = None
        fake_model.FirstFeature.side_effect = None
        dirty_model = mock.MagicMock()
        dirty_model.GetTitle.return_value = "DirtyPart"
        dirty_model.GetPathName.return_value = ""

        # 验证脏特征回滚差集捕获（模拟 _dispatch_feature 抛异常前已向特征树写入半成品特征）
        registered = []
        dirty_feat = mock.MagicMock()
        dirty_feat.Name = "DirtyHalfFeat"
        dirty_feat.GetNextFeature.return_value = None
        dirty_model.FirstFeature.return_value = None

        def dispatch_and_dirty(**_kwargs):
            dirty_model.FirstFeature.return_value = dirty_feat
            raise RuntimeError("boom_mid_feature")

        bad_graph = {
            "graph_id": "dirty_rb",
            "nodes": {"sk_bad": {"type": "sketch_2d", "name": "SkBad", "parameters": {"shape": "circle", "radius_m": 0.01}, "depends_on": []}},
        }
        orig_register = cad_graph_executor.CADTaskContext.register_feature

        def spy_register(self_ctx, feature_name, feature_type="feature"):
            registered.append(feature_name)
            return orig_register(self_ctx, feature_name, feature_type)

        with (
            mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None),
            mock.patch.object(cad_graph_executor.CADTaskContext, "register_feature", spy_register),
            mock.patch.object(executor, "_dispatch_feature", side_effect=dispatch_and_dirty),
        ):
            res_bad = executor.execute(bad_graph, model_doc=dirty_model, collect_metrics=False)
            self.assertFalse(res_bad.success)
            self.assertTrue(res_bad.rollback_occurred)
            self.assertIn("DirtyHalfFeat", registered)


class TestM3SelfHealTemplatesAndSandbox(unittest.TestCase):
    def test_self_heal_loop_visual_review_triggers_retry(self):
        loop = sw_self_heal.SelfHealingCadLoop(max_rounds=3)
        rollbacks = []
        review_calls = []

        def exec_fn(p):
            return {"ok": True, "volume_mm3": 5000.0, "fillet_mm": p["fillet_mm"]}

        def review_fn(res):
            review_calls.append(res["fillet_mm"])
            if res["fillet_mm"] > 3.0:
                return {"ok": False, "error": "visual_seam_defect"}
            return {"ok": True, "summary": "clean"}

        out = loop.run_with_healing(
            {"fillet_mm": 5.0},
            exec_fn,
            lambda: rollbacks.append(1),
            lambda p, _r, _e: {**p, "fillet_mm": p["fillet_mm"] * 0.5},
            review_fn=review_fn,
        )
        self.assertEqual(out["status"], "healed")
        self.assertEqual(out["rounds"], 2)
        self.assertEqual(len(rollbacks), 1)
        self.assertEqual(review_calls, [5.0, 2.5])

    def test_all_5_industrial_templates_pass_dfm_and_mock_executor(self):
        tpls = sw_symbolic_dfm.load_industrial_templates()
        self.assertEqual(len(tpls), 5)

        fake_sw = mock.MagicMock()
        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "TplPart"
        fake_model.GetPathName.return_value = ""
        fake_model.FirstFeature.return_value = None
        fake_model.Extension.SelectByID2.return_value = True
        fake_model.FeatureManager.InsertRefPlane.return_value = mock.MagicMock(Name="Plane_Step")

        executor = cad_graph_executor.CADGraphExecutor(sta_worker=None, sw_app=fake_sw)
        with (
            mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None),
            mock.patch.object(cad_graph_executor, "start_sketch"),
            mock.patch.object(cad_graph_executor, "end_sketch"),
            mock.patch.object(cad_graph_executor, "sketch_circle"),
            mock.patch.object(cad_graph_executor, "sketch_rectangle"),
            mock.patch.object(cad_graph_executor, "sketch_line"),
            mock.patch.object(cad_graph_executor, "extrude_boss", return_value=mock.MagicMock(Name="Boss1")),
            mock.patch.object(cad_graph_executor, "extrude_cut", return_value=mock.MagicMock(Name="Cut1")),
            mock.patch.object(cad_graph_executor, "chamfer", return_value=mock.MagicMock(Name="Chamfer1")),
            mock.patch.object(cad_graph_executor, "current_sketch_name", side_effect=lambda _m, fallback="Sk": fallback),
            mock.patch("sw_manufacturing.create_rib_native", return_value=mock.MagicMock(Name="Rib1")),
            mock.patch("sw_manufacturing.sheet_metal_base_flange", return_value=mock.MagicMock(Name="BF1")),
            mock.patch("sw_manufacturing.sheet_metal_edge_flange", return_value=mock.MagicMock(Name="EF1")),
            mock.patch("sw_brep.select_edge_by_semantics", return_value={"status": "ok", "selected_count": 1, "selected": [{"index": 0}]}),
        ):
            for tpl in tpls:
                graph_dict = sw_symbolic_dfm.build_template_feature_graph(tpl["id"])
                self.assertEqual(graph_dict["dfm_preflight"]["error_count"], 0, tpl["id"])
                ir = feature_graph_ir.compile_feature_graph_from_dict(graph_dict)
                self.assertTrue(len(ir.nodes) >= 3)
                exec_res = executor.execute(graph_dict, model_doc=fake_model, collect_metrics=False, preflight_dfm=True)
                self.assertTrue(exec_res.success, f"{tpl['id']}: {exec_res.diagnostics}")

    def test_execute_graph_with_self_healing_new_doc_vs_external_doc(self):
        seen_model_docs = []

        class FakeExecutor:
            def __init__(self):
                self.calls = 0

            def execute(self, graph_input, model_doc=None, **_kwargs):
                self.calls += 1
                seen_model_docs.append(model_doc)
                ok = self.calls >= 2
                return {
                    "success": ok,
                    "status": "COMPLETED" if ok else "ROLLED_BACK",
                    "failed_nodes": [] if ok else ["f1"],
                    "node_records": {} if ok else {"f1": {"error_message": "fillet radius too large"}},
                    "mass_properties": {"volume_mm3": 1000.0 if ok else 0.0},
                    "diagnostics": {},
                }

        g = {"graph_id": "sh1", "nodes": {"f1": {"type": "fillet", "name": "F1", "parameters": {"radius_mm": 10.0}}}}
        ex = FakeExecutor()
        out = sw_self_heal.execute_graph_with_self_healing(ex, g, max_rounds=3, model_doc=None)
        self.assertEqual(out["status"], "healed")
        self.assertEqual(seen_model_docs, [None, None])

    def test_execute_feature_graph_visual_review_sandbox_blocks_outside_and_no_vendor_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            allowed = Path(td) / "allowed"
            outside = Path(td) / "outside"
            allowed.mkdir()
            outside.mkdir()
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(allowed)])}, clear=False):
                os.environ.pop("DSH_DEFAULT_CWD", None)
                raw = server.solidworks_execute_feature_graph(
                    server.FeatureGraphExecuteInput(
                        graph={"graph_id": "g1", "nodes": {}},
                        run_visual_review=True,
                        review_output_dir=str(outside / "rev"),
                    )
                )
                payload = json.loads(raw)
                self.assertEqual(payload["status"], "error")
                self.assertIn("outside allowed roots", str(payload.get("message", "")))

            # 无 review_output_dir / output_path / DSH_ALLOWED_ROOTS / DSH_DEFAULT_CWD 时拒绝回退到仓库根或 vendor
            clean_env = {k: v for k, v in os.environ.items() if k not in ("DSH_ALLOWED_ROOTS", "DSH_DEFAULT_CWD")}
            with mock.patch.dict(os.environ, clean_env, clear=True):
                raw2 = server.solidworks_execute_feature_graph(
                    server.FeatureGraphExecuteInput(
                        graph={"graph_id": "g2", "nodes": {}},
                        run_visual_review=True,
                    )
                )
                payload2 = json.loads(raw2)
                self.assertEqual(payload2["status"], "error")
                self.assertIn("refusing to write into repository/vendor root", str(payload2.get("message", "")))

    def test_m2_mcp_tools_wired(self):
        tools = server.mcp._tool_manager._tools
        self.assertIn("solidworks_apply_equations", tools)
        self.assertIn("solidworks_list_industrial_templates", tools)

        list_raw = server.solidworks_list_industrial_templates_tool(server._ListIndustrialTemplatesInput())
        list_data = json.loads(list_raw)
        self.assertEqual(list_data["status"], "ok")
        self.assertEqual(list_data["count"], 5)

        tpl_raw = server.solidworks_list_industrial_templates_tool(
            server._ListIndustrialTemplatesInput(template_id="flange_bearing_housing", overrides={"outer_dia_mm": 100.0})
        )
        tpl_data = json.loads(tpl_raw)
        self.assertEqual(tpl_data["graph"]["equations"]["outer_dia"], 100.0)

        with mock.patch.object(server, "_active_model_required", return_value=(mock.MagicMock(), mock.MagicMock())):
            with mock.patch("sw_symbolic_dfm.apply_equations_to_model", return_value={"status": "ok", "equation_count": 1}):
                eq_raw = server.solidworks_apply_equations_tool(server._ApplyEquationsInput(equations={"w": 50}))
                self.assertEqual(json.loads(eq_raw)["status"], "ok")

    def test_p0_3_l_mounting_bracket_has_base_vertical_and_rib_chain_passing_dfm(self):
        graph_dict = sw_symbolic_dfm.build_template_feature_graph("l_mounting_bracket")
        self.assertEqual(graph_dict["dfm_preflight"]["error_count"], 0)
        nodes = graph_dict["nodes"]
        for req_id in ("sk_base", "boss_base", "sk_vertical", "boss_vertical", "sk_rib", "rib_support"):
            self.assertIn(req_id, nodes)
        self.assertEqual(nodes["sk_vertical"]["name"], "Sketch_Vertical")
        self.assertEqual(nodes["boss_vertical"]["name"], "Boss_Vertical")
        self.assertEqual(nodes["sk_vertical"]["depends_on"], ["boss_base"])
        self.assertEqual(nodes["boss_vertical"]["depends_on"], ["sk_vertical"])
        self.assertEqual(nodes["sk_rib"]["depends_on"], ["boss_vertical"])
        ir = feature_graph_ir.compile_feature_graph_from_dict(graph_dict)
        order = [n.id for n in ir.topological_sort()]
        self.assertLess(order.index("boss_base"), order.index("boss_vertical"))
        self.assertLess(order.index("boss_vertical"), order.index("sk_rib"))
        self.assertLess(order.index("sk_rib"), order.index("rib_support"))

    def test_p0_4_self_heal_visual_review_gets_handle_and_rolls_back_on_review_fail(self):
        # 场景 A：通过 server.solidworks_execute_feature_graph (self_heal=True + run_visual_review=True)
        # 验证 active_model_getter 拿到活跃模型句柄，且第 1 轮视觉评审失败后关闭失败新建文档再进入第 2 轮
        with tempfile.TemporaryDirectory() as td:
            allowed = Path(td) / "allowed"
            allowed.mkdir()
            rev_dir = allowed / "rev"

            fake_sw = mock.MagicMock()
            fake_model_r1 = mock.MagicMock()
            fake_model_r1.GetTitle.return_value = "Part_R1"
            fake_model_r2 = mock.MagicMock()
            fake_model_r2.GetTitle.return_value = "Part_R2"
            active_models = [fake_model_r1, fake_model_r2]
            exec_round = {"n": 0}
            review_seen_models = []

            class FakeServerExecutor:
                def __init__(self, **_kwargs):
                    pass

                def execute(self, graph_input, **_kwargs):
                    exec_round["n"] += 1
                    idx = exec_round["n"]
                    return {
                        "success": True,
                        "status": "COMPLETED",
                        "rollback_occurred": False,
                        "created_document": {"title": f"Part_R{idx}", "is_newly_created": True},
                        "created_features": ["Boss1", "Fillet1"],
                        "mass_properties": {"volume_mm3": 2500.0},
                        "diagnostics": {},
                    }

            def fake_active_required():
                idx = max(0, min(exec_round["n"] - 1, len(active_models) - 1))
                return fake_sw, active_models[idx]

            def fake_run_review(target_model, _out_dir, basename="review"):
                review_seen_models.append(target_model)
                if len(review_seen_models) == 1:
                    return {"status": "fail", "summary": "fillet seam defect"}, str(rev_dir / f"{basename}_r1.json")
                return {"status": "ok", "summary": "clean"}, str(rev_dir / f"{basename}_r2.json")

            g = {
                "graph_id": "p04_visual",
                "target_part_name": "p04_part",
                "nodes": {"f1": {"type": "fillet", "name": "F1", "parameters": {"radius_mm": 6.0}, "depends_on": []}},
            }
            with (
                mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(allowed)])}, clear=False),
                mock.patch.object(server, "_active_model_required", side_effect=fake_active_required),
                mock.patch("scripts.cad_graph_executor.CADGraphExecutor", FakeServerExecutor),
                mock.patch("scripts.sw_review.run_review", side_effect=fake_run_review),
            ):
                raw = server.solidworks_execute_feature_graph(
                    server.FeatureGraphExecuteInput(
                        graph=g,
                        self_heal=True,
                        max_heal_rounds=3,
                        run_visual_review=True,
                        review_output_dir=str(rev_dir),
                    )
                )
            payload = json.loads(raw)
            self.assertEqual(payload["status"], "healed")
            self.assertEqual(payload["rounds"], 2)
            self.assertEqual(review_seen_models, [fake_model_r1, fake_model_r2])
            fake_sw.CloseDoc.assert_called_once_with("Part_R1")

        # 场景 B：外部已有文档 model_doc 在视觉评审失败后逆序清理残留特征再进入下一轮
        ext_model = mock.MagicMock()
        deleted_features = []

        def fake_feat_by_name(fname):
            feat = mock.MagicMock()
            feat.Select2.side_effect = lambda *_a: deleted_features.append(fname) or True
            return feat

        ext_model.FeatureByName.side_effect = fake_feat_by_name
        ext_model.Extension.DeleteSelection2.return_value = True

        class FakeExtExecutor:
            def __init__(self):
                self.calls = 0

            def execute(self, graph_input, model_doc=None, **_kwargs):
                self.calls += 1
                return {
                    "success": True,
                    "status": "COMPLETED",
                    "rollback_occurred": False,
                    "created_document": {"title": "ExtPart", "is_newly_created": False},
                    "created_features": ["Sketch1", "Boss1", "Fillet1"],
                    "mass_properties": {"volume_mm3": 3000.0},
                    "diagnostics": {},
                }

        review_attempts = {"n": 0}

        def ext_review_fn(_res):
            review_attempts["n"] += 1
            if review_attempts["n"] == 1:
                return {"ok": False, "error": "fillet visual defect"}
            return {"ok": True, "summary": "pass"}

        out_ext = sw_self_heal.execute_graph_with_self_healing(
            FakeExtExecutor(),
            {"graph_id": "p04_ext", "nodes": {"f1": {"type": "fillet", "name": "F1", "parameters": {"radius_mm": 8.0}}}},
            max_rounds=3,
            model_doc=ext_model,
            review_fn=ext_review_fn,
        )
        self.assertEqual(out_ext["status"], "healed")
        self.assertEqual(out_ext["rounds"], 2)
        self.assertEqual(deleted_features, ["Fillet1", "Boss1", "Sketch1"])
        ext_model.ForceRebuild3.assert_called_once_with(False)


class TestMC3LiveHardwareCompatFixes(unittest.TestCase):
    def test_apply_equations_handles_callable_cdispatch_property(self):
        class FakeCDispatchEqMgr:
            def __init__(self):
                self._items = ['"width" = 100.0']

            def __call__(self):
                raise RuntimeError("(-2147352573, '找不到成员。', None, None)")

            def GetCount(self):
                return len(self._items)

            def Equation(self, idx):
                return self._items[idx]

            def Delete(self, idx):
                self._items.pop(idx)

            def Add2(self, _idx, line, _solve):
                self._items.append(line)

            def EvaluateAll(self):
                return 0

        class FakeModel:
            def __init__(self):
                self.GetEquationMgr = FakeCDispatchEqMgr()

            def EditRebuild3(self):
                return True

        m = FakeModel()
        res = sw_symbolic_dfm.apply_equations_to_model(m, {"width": 140.0, "rib": 5.0})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["updated_count"], 1)
        self.assertEqual(res["added_count"], 1)

    def test_path_security_allows_symbolic_dim_expr_but_blocks_paths(self):
        import path_security

        self.assertFalse(path_security._is_path_like("width_m", '"width" / 1000.0'))
        self.assertFalse(path_security._is_path_like("radius_m", '("outer_dia" / 2.0) / 1000.0'))
        self.assertTrue(path_security._is_path_like("width_m", "../escape.sldprt"))
        self.assertTrue(path_security._is_path_like("width_m", "foo/bar.txt"))
        self.assertTrue(path_security._is_path_like("output_path", "C:/outside/evil.sldprt"))

    def test_describe_edge_falls_back_to_vertex_distance_when_getlength_missing(self):
        import sw_edge_select

        curve = mock.MagicMock()
        curve.IsLine.return_value = True
        curve.IsCircle.return_value = False
        v1 = mock.MagicMock()
        v1.GetPoint.return_value = [0.0, 0.0, 0.0]
        v2 = mock.MagicMock()
        v2.GetPoint.return_value = [0.1, 0.0, 0.0]
        edge = mock.MagicMock(spec=["GetCurve", "GetCurveParams2", "GetStartVertex", "GetEndVertex"])
        edge.GetCurve.return_value = curve
        edge.GetCurveParams2.return_value = [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]
        edge.GetStartVertex.return_value = v1
        edge.GetEndVertex.return_value = v2

        desc = sw_edge_select.describe_edge(edge, index=0)
        self.assertAlmostEqual(desc["length_mm"], 100.0, places=4)


if __name__ == "__main__":
    unittest.main(verbosity=2)

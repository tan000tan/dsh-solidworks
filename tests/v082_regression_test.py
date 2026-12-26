"""v0.8.2 离线回归测试套件（MC-2 实测债务清零 + MC-3 预览/多实例/坐标系扩展）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
VENDOR_ROOT = REPO_ROOT / "vendor" / "solidworks-automation-skill"
SCRIPTS_DIR = VENDOR_ROOT / "scripts"
DRAWING_SCRIPTS_DIR = VENDOR_ROOT / "subskills" / "solidworks-engineering-drawing" / "scripts"
MCP_DIR = VENDOR_ROOT / "mcp-server"

for _p in (str(SCRIPTS_DIR), str(DRAWING_SCRIPTS_DIR), str(MCP_DIR), str(VENDOR_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _make_plane_face(normal, root_pt=(0.0, 0.0, 0.0), *, sense=False, persist_ref=b"face", face_id=0):
    face = mock.MagicMock()
    surf = mock.MagicMock()
    surf.IsPlane.return_value = True
    surf.IsCylinder.return_value = False
    params = [
        float(normal[0]), float(normal[1]), float(normal[2]),
        float(root_pt[0]), float(root_pt[1]), float(root_pt[2]),
    ]
    surf.PlaneParams = params
    surf.GetPlaneParams.return_value = params
    surf.EvaluateAtPoint.return_value = (float(normal[0]), float(normal[1]), float(normal[2]), 0.0, 0.0)
    face.GetSurface.return_value = surf
    face.FaceInSurfaceSense.return_value = sense
    face.GetFaceId.return_value = face_id
    face.Normal = None
    face._persist_ref = persist_ref
    return face


def _make_cylinder_face(normal_at_pt, *, sense=False, persist_ref=b"cyl", face_id=0):
    face = mock.MagicMock()
    surf = mock.MagicMock()
    surf.IsPlane.return_value = False
    surf.IsCylinder.return_value = True
    surf.PlaneParams = None
    surf.GetPlaneParams.return_value = None
    # SolidWorks EvaluateAtPoint 返回 5 元组 [nx, ny, nz, u, v]
    surf.EvaluateAtPoint.return_value = (
        float(normal_at_pt[0]), float(normal_at_pt[1]), float(normal_at_pt[2]), 1.25, 0.5
    )
    face.GetSurface.return_value = surf
    face.FaceInSurfaceSense.return_value = sense
    face.GetFaceId.return_value = face_id
    face.Normal = None
    face._persist_ref = persist_ref
    return face


def _make_model_with_persist_refs():
    model = mock.MagicMock()
    ext = mock.MagicMock()
    ext.GetPersistReference3.side_effect = lambda obj: getattr(obj, "_persist_ref", b"")
    ext.IsSame.side_effect = lambda a, b: 1 if getattr(a, "_persist_ref", None) == getattr(b, "_persist_ref", object()) else 0
    model.Extension = ext
    return model


def _make_coedge(face_proxy, point_m, tangent, *, t0=0.0, t1=1.0):
    ce = mock.MagicMock()
    loop = mock.MagicMock()
    loop.GetFace.return_value = face_proxy
    ce.GetLoop.return_value = loop
    ce.GetCurveParams.return_value = [
        point_m[0], point_m[1], point_m[2],
        point_m[0], point_m[1], point_m[2],
        t0, t1,
    ]
    ce.Evaluate2.return_value = [
        float(point_m[0]), float(point_m[1]), float(point_m[2]),
        float(tangent[0]), float(tangent[1]), float(tangent[2]),
    ]
    return ce


class TestMC2GeometryAndConvexity(unittest.TestCase):
    """验证 PlaneParams[0:3]、闭合圆边圆心回填与微分几何真凸凹判据。"""

    def test_plane_params_uses_first_three_elements_and_face_sense(self):
        import sw_brep
        import sw_edge_select

        # 法向为 Z=(0,0,1)，平面根点为 (5,10,20)；旧代码误取 [3:6] 会返回归一化后的 (5,10,20)
        f_pos = _make_plane_face((0.0, 0.0, 1.0), root_pt=(5.0, 10.0, 20.0), sense=False)
        self.assertEqual(sw_brep._extract_face_normal(f_pos), [0.0, 0.0, 1.0])
        self.assertEqual(sw_edge_select._face_outward_normal_at_point(f_pos), (0.0, 0.0, 1.0))

        # FaceInSurfaceSense=True 表示面外法向与底层曲面法向相反 -> 取反
        f_neg = _make_plane_face((0.0, 0.0, 1.0), root_pt=(5.0, 10.0, 20.0), sense=True)
        self.assertEqual(sw_brep._extract_face_normal(f_neg), [0.0, 0.0, -1.0])
        self.assertEqual(sw_edge_select._face_outward_normal_at_point(f_neg), (0.0, 0.0, -1.0))

    def test_closed_circle_edge_none_vertices_no_error_and_center_backfill(self):
        import sw_edge_select

        edge = mock.MagicMock()
        curve = mock.MagicMock()
        curve.IsLine.return_value = False
        curve.IsCircle.return_value = True
        # CircleParams = [cx, cy, cz, ax, ay, az, radius] (meters)
        curve.CircleParams = (0.03, 0.02, 0.015, 0.0, 0.0, 1.0, 0.008)
        curve.GetEndParams.return_value = None
        edge.GetCurve.return_value = curve
        edge.GetCurveParams2.return_value = []
        edge.GetLength.return_value = None
        edge.GetStartVertex.return_value = None
        edge.GetEndVertex.return_value = None

        desc = sw_edge_select.describe_edge(edge, index=7)
        self.assertEqual(desc["errors"], [])
        self.assertTrue(desc["is_circle"])
        self.assertEqual(desc["mid_point_mm"], [30.0, 20.0, 15.0])
        self.assertAlmostEqual(desc["diameter_mm"], 16.0, places=4)
        self.assertEqual(desc["axis_direction"], (0.0, 0.0, 1.0))

    def test_convexity_unit_cube_convex_edge_with_distinct_com_proxies(self):
        import sw_edge_select

        model = _make_model_with_persist_refs()
        # 顶面 z=1 外法向 (0,0,1)，特意用底层法向 (0,0,-1) + sense=True 检验翻转校正
        f_top = _make_plane_face((0.0, 0.0, -1.0), root_pt=(0.5, 0.5, 1.0), sense=True, persist_ref=b"FACE_TOP")
        f_front = _make_plane_face((0.0, -1.0, 0.0), root_pt=(0.5, 0.0, 0.5), sense=False, persist_ref=b"FACE_FRONT")
        # 归属顶面的独立 COM 代理对象（Python `is` / `==` 为 False，靠 GetPersistReference3 匹配）
        f_top_proxy = _make_plane_face((0.0, 0.0, -1.0), root_pt=(0.5, 0.5, 1.0), sense=True, persist_ref=b"FACE_TOP")

        # 顶面外环逆时针：沿前边从 (0,0,1)->(1,0,1)，切向 t0=(1,0,0)
        # s = ((0,0,1) x (1,0,0)) · (0,-1,0) = (0,1,0)·(0,-1,0) = -1 < -1e-4 => convex
        ce_front = _make_coedge(f_front, (0.5, 0.0, 1.0), (-1.0, 0.0, 0.0))
        ce_top = _make_coedge(f_top_proxy, (0.5, 0.0, 1.0), (1.0, 0.0, 0.0))

        edge = mock.MagicMock()
        edge.GetTwoAdjacentFaces2.return_value = [f_top, f_front]
        edge.GetCoEdges.return_value = [ce_front, ce_top]

        self.assertEqual(sw_edge_select.describe_convexity(edge, model=model), "convex")

    def test_convexity_l_groove_concave_inner_edge(self):
        import sw_edge_select

        model = _make_model_with_persist_refs()
        # L 型槽：底面 z=0 外法向 (0,0,1)，立壁 y=0 外法向 (0,1,0)（指向空腔 +y）
        f_floor = _make_plane_face((0.0, 0.0, 1.0), sense=False, persist_ref=b"FLOOR")
        f_wall = _make_plane_face((0.0, 1.0, 0.0), sense=False, persist_ref=b"WALL")
        # 底面内部在 +y，故左手定则 n0 x t0 = (0,1,0) => t0 = (1,0,0)
        # s = (0,1,0) · (0,1,0) = +1 > +1e-4 => concave
        ce_floor = _make_coedge(f_floor, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0))

        edge = mock.MagicMock()
        edge.GetTwoAdjacentFaces2.return_value = [f_floor, f_wall]
        edge.GetCoEdges.return_value = [ce_floor]

        self.assertEqual(sw_edge_select.describe_convexity(edge, model=model), "concave")

    def test_convexity_top_face_center_hole_mouth_inner_loop_is_convex(self):
        import sw_edge_select

        model = _make_model_with_persist_refs()
        # 顶面 z=1，中心孔圆口在 (0.5+r, 0.5, 1) 处：
        # 顶面外法向 n0=(0,0,1)；内环顺时针 t0=(0,-1,0) 使实体侧 +x 位于左侧 b0 = n0 x t0 = (1,0,0)
        # 圆柱孔壁外法向指向孔内中心 n1=(-1,0,0)
        # s = (1,0,0) · (-1,0,0) = -1 < -1e-4 => convex
        f_top = _make_plane_face((0.0, 0.0, 1.0), root_pt=(0.5, 0.5, 1.0), sense=False, persist_ref=b"TOP")
        f_hole = _make_cylinder_face((1.0, 0.0, 0.0), sense=True, persist_ref=b"HOLE_CYL")
        ce_top_inner = _make_coedge(f_top, (0.51, 0.5, 1.0), (0.0, -1.0, 0.0))

        edge = mock.MagicMock()
        edge.GetTwoAdjacentFaces2.return_value = [f_top, f_hole]
        edge.GetCoEdges.return_value = [ce_top_inner]

        self.assertEqual(sw_edge_select.describe_convexity(edge, model=model), "convex")

    def test_convexity_tangent_edge_and_missing_coedges_return_none_no_getbox_fallback(self):
        import sw_edge_select

        model = _make_model_with_persist_refs()
        f0 = _make_plane_face((0.0, 0.0, 1.0), sense=False, persist_ref=b"F0")
        f1 = _make_plane_face((0.0, 0.0, 1.0), sense=False, persist_ref=b"F1")
        f0.GetBox.return_value = [0, 0, 0, 1, 1, 1]
        f1.GetBox.return_value = [0, 0, 0, 1, 1, 1]

        # 光滑相切边 -> s == 0 -> None
        edge_tan = mock.MagicMock()
        edge_tan.GetTwoAdjacentFaces2.return_value = [f0, f1]
        edge_tan.GetCoEdges.return_value = [_make_coedge(f0, (0.5, 0.0, 1.0), (1.0, 0.0, 0.0))]
        self.assertIsNone(sw_edge_select.describe_convexity(edge_tan, model=model))

        # 缺失 CoEdges 时即使存在 GetBox 也绝不兜底，严格返回 None
        f_front = _make_plane_face((0.0, -1.0, 0.0), sense=False, persist_ref=b"F_FRONT")
        f_front.GetBox.return_value = [0, 0, 0, 1, 0, 1]
        edge_no_ce = mock.MagicMock()
        edge_no_ce.GetTwoAdjacentFaces2.return_value = [f0, f_front]
        edge_no_ce.GetCoEdges.return_value = []
        self.assertIsNone(sw_edge_select.describe_convexity(edge_no_ce, model=model))
        f0.GetBox.assert_not_called()
        f_front.GetBox.assert_not_called()


class TestMC2SelfHealPriorityAndSanity(unittest.TestCase):
    """验证 R3-2 自愈机制：收紧 geom_ok 与 VOLUME_BELOW_MIN 优先缩减局部修饰特征。"""

    def test_geom_ok_rejects_collapsed_bbox_and_faulty_features_without_spec(self):
        import sw_self_heal

        graph = {
            "nodes": {
                "boss": {"type": "extrude_boss", "parameters": {"depth_mm": 20.0}},
                "fillet": {"type": "fillet", "parameters": {"radius_mm": 30.0}},
            }
        }
        loop = sw_self_heal.SelfHealingCadLoop(max_rounds=2)
        calls = {"n": 0}

        def _exec(params):
            calls["n"] += 1
            r = params["nodes"]["fillet"]["parameters"]["radius_mm"]
            if calls["n"] == 1:
                # 模拟 R3-2 假绿：40x40x20 块体坍缩为 40x40x6，体积仍 > 0
                return {
                    "ok": True,
                    "volume_mm3": 9029.8,
                    "execution": {
                        "success": True,
                        "failed_nodes": [],
                        "diagnostics": {"solid_body_count": 1, "faulty_features": []},
                        "bounding_box": {"size_mm": [40.0, 40.0, 6.0]},
                    },
                }
            return {
                "ok": True,
                "volume_mm3": 31000.0,
                "execution": {
                    "success": True,
                    "failed_nodes": [],
                    "diagnostics": {"solid_body_count": 1, "faulty_features": []},
                    "bounding_box": {"size_mm": [40.0, 40.0, 20.0]},
                },
                "radius_used": r,
            }

        out = loop.run_with_healing(
            initial_params=graph,
            execute_fn=_exec,
            rollback_fn=lambda: None,
            adjust_fn=sw_self_heal.default_graph_adjust_fn,
        )
        self.assertEqual(out["status"], "healed")
        self.assertEqual(out["rounds"], 2)
        self.assertFalse(out["history"][0]["geom_ok"])
        self.assertAlmostEqual(out["history"][1]["params"]["nodes"]["boss"]["parameters"]["depth_mm"], 20.0)
        self.assertAlmostEqual(out["history"][1]["params"]["nodes"]["fillet"]["parameters"]["radius_mm"], 18.0)

    def test_volume_below_min_shrinks_fillet_before_touching_boss_depth(self):
        import sw_self_heal

        graph = {
            "nodes": {
                "sk": {"type": "sketch_2d", "parameters": {"width_mm": 40.0, "height_mm": 40.0}},
                "boss": {"type": "extrude_boss", "parameters": {"depth_mm": 20.0}},
                "fillet": {"type": "fillet", "parameters": {"radius_mm": 30.0}},
            }
        }
        adj1 = sw_self_heal.default_graph_adjust_fn(graph, 1, "VOLUME_BELOW_MIN: 9029 < 30000")
        self.assertAlmostEqual(adj1["nodes"]["fillet"]["parameters"]["radius_mm"], 18.0)
        # 绝不第一时间篡改主基体拉伸深度
        self.assertAlmostEqual(adj1["nodes"]["boss"]["parameters"]["depth_mm"], 20.0)
        meta_adj = adj1["metadata"]["self_heal_adjustments"]
        self.assertTrue(meta_adj[-1]["adjustment_applied"])
        self.assertTrue(any(c["param"] == "radius_mm" for c in meta_adj[-1]["changes"]))

        adj2 = sw_self_heal.default_graph_adjust_fn(adj1, 2, "VOLUME_BELOW_MIN: 24000 < 30000")
        self.assertAlmostEqual(adj2["nodes"]["fillet"]["parameters"]["radius_mm"], 10.8)
        self.assertAlmostEqual(adj2["nodes"]["boss"]["parameters"]["depth_mm"], 20.0)

        # 当图中不存在局部修饰特征时，才允许调整主基体深度
        boss_only = {"nodes": {"boss": {"type": "extrude_boss", "parameters": {"depth_mm": 20.0}}}}
        adj_boss = sw_self_heal.default_graph_adjust_fn(boss_only, 1, "VOLUME_BELOW_MIN: 1000 < 5000")
        self.assertAlmostEqual(adj_boss["nodes"]["boss"]["parameters"]["depth_mm"], 25.0)

        # VOLUME_ABOVE_MAX 缩减主基体深度
        adj_above = sw_self_heal.default_graph_adjust_fn(boss_only, 1, "VOLUME_ABOVE_MAX: 90000 > 50000")
        self.assertAlmostEqual(adj_above["nodes"]["boss"]["parameters"]["depth_mm"], 17.0)


class TestMC2DrawingWarnAndBomTrim(unittest.TestCase):
    """验证 2D 工程图缺 PyMuPDF 降级 warn 与 BOM 空白属性回退。"""

    def test_drawing_missing_pymupdf_with_generated_pdf_returns_warn_not_blocked(self):
        import drawing_review
        import scripts.sw_review as sw_review

        with tempfile.TemporaryDirectory() as td:
            pdf_file = Path(td) / "part_drawing.pdf"
            pdf_file.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n")

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(sw_review, "_import_pdf_parser", side_effect=ImportError("No module named fitz")):
                pdf_res = sw_review.inspect_pdf_text_layout(pdf_file)
                self.assertEqual(pdf_res["status"], "warn")
                self.assertTrue(pdf_res["pdf_generated"])
                self.assertIn("DRAWING_PDF_TEXT_PARSER_MISSING", pdf_res["warnings"])

                part_file = Path(td) / "part.SLDPRT"
                part_file.write_bytes(b"SLDPRT")
                spec = {
                    "schemaVersion": "1.0",
                    "sourceModel": str(part_file),
                    "modelSizeMm": [40.0, 40.0, 20.0],
                    "standard": "GB_T",
                    "projection": "first_angle",
                    "documentType": "part",
                    "paperSize": "A3",
                    "insertModelDimensions": False,
                    "views": {
                        "front": {"required": True},
                        "top": {"required": True},
                        "right": {"required": True},
                    },
                    "outputs": {"slddrw": True, "pdf": True, "report": True},
                    "requiredDimensions": [],
                    "holeRequirements": [],
                    "notes": [],
                }
                structure = {
                    "sheets": ["Sheet1"],
                    "sheet_size": {"width_m": 0.42, "height_m": 0.297},
                    "views": [
                        {"name": "Front", "type": "front", "sheet": "Sheet1", "outline_m": [0.04, 0.14, 0.14, 0.24]},
                        {"name": "Top", "type": "top", "sheet": "Sheet1", "outline_m": [0.04, 0.03, 0.14, 0.12]},
                        {"name": "Right", "type": "right", "sheet": "Sheet1", "outline_m": [0.18, 0.14, 0.28, 0.24]},
                    ],
                    "dimensions": [
                        {"name": "D1", "value_mm": 40.0, "sheet": "Sheet1", "box_evidence": {"position_m": [0.09, 0.25]}},
                    ],
                    "notes": [],
                    "bom_tables": [],
                    "title_block": {"candidates": ["TitleBlock"], "fields": {}},
                }
                fake_layout = {"status": "pass", "checks": [], "findings": [], "error_code": None}
                with mock.patch.object(drawing_review, "review_drawing_layout", return_value=fake_layout), \
                     mock.patch.object(drawing_review, "_title_block_report", return_value={"status": "pass", "mismatches": [], "content_verified": True}), \
                     mock.patch.object(drawing_review, "_bom_report", return_value={"status": "pass", "required": False, "tables": [], "usable_table_count": 0}):
                    rev = drawing_review.review_drawing_artifacts(spec, structure=structure, pdf_path=pdf_file)
                    self.assertEqual(rev["status"], "warn")
                    self.assertTrue(rev["pdf_generated"])
                    self.assertIn("DRAWING_PDF_TEXT_PARSER_MISSING", rev["warnings"])

                # 若存在真实布局 blocked，必须仍保持 blocked
                blocked_layout = {"status": "blocked", "checks": [], "findings": [], "error_code": "DRAWING_VIEWS_MISSING"}
                with mock.patch.object(drawing_review, "review_drawing_layout", return_value=blocked_layout), \
                     mock.patch.object(drawing_review, "_title_block_report", return_value={"status": "pass", "mismatches": [], "content_verified": True}), \
                     mock.patch.object(drawing_review, "_bom_report", return_value={"status": "pass", "required": False, "tables": [], "usable_table_count": 0}):
                    rev_blocked = drawing_review.review_drawing_artifacts(spec, structure=structure, pdf_path=pdf_file)
                    self.assertEqual(rev_blocked["status"], "blocked")

            # PDF 不存在时仍为 blocked
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}):
                missing_res = sw_review.inspect_pdf_text_layout(Path(td) / "missing.pdf")
                self.assertEqual(missing_res["status"], "blocked")
                self.assertFalse(missing_res["pdf_generated"])

    def test_bom_whitespace_custom_property_falls_back_to_filename_stem(self):
        import sw_delivery

        asm = mock.MagicMock()
        asm.GetType.return_value = 2

        comp = mock.MagicMock()
        comp.ExcludeFromBOM = False
        comp.GetPathName.return_value = r"C:\work\bushing_flange.SLDPRT"
        comp.ReferencedConfiguration = "Default"
        comp.Name2 = "bushing_flange-1"
        comp.GetModelDoc2.return_value = mock.MagicMock()
        asm.GetComponents.return_value = [comp]

        with mock.patch.object(
            sw_delivery,
            "read_custom_property",
            return_value={"exists": True, "resolved": "   ", "raw": "  "},
        ):
            rows = sw_delivery.collect_assembly_bom(asm)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["part_number"], "bushing_flange")
            self.assertEqual(rows[0]["description"], "")
            self.assertEqual(rows[0]["material"], "")


if __name__ == "__main__":
    unittest.main()

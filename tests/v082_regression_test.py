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

    def test_zero_normal_plane_params_never_falls_back_to_root_point(self):
        import sw_brep

        # P2-1: PlaneParams=[0,0,0, 1.0,2.0,3.0] 绝不把根点 [1,2,3] 当作法向返回
        f_zero = _make_plane_face((0.0, 0.0, 0.0), root_pt=(1.0, 2.0, 3.0), sense=False)
        f_zero.Normal = None
        self.assertIsNone(sw_brep._extract_face_normal(f_zero))

        # 若 face.Normal 有效则仍可安全兜底到 face.Normal
        f_zero.Normal = (0.0, 1.0, 0.0)
        self.assertEqual(sw_brep._extract_face_normal(f_zero), [0.0, 1.0, 0.0])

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
                "sk": {"type": "sketch_2d", "parameters": {"width_mm": 40.0, "height_mm": 40.0}},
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

    def test_sanity_check_allows_slender_bar_and_thin_plate_but_catches_collapse(self):
        import sw_self_heal

        def _make_round(size_mm):
            return {
                "ok": True,
                "volume_mm3": 10000.0,
                "execution": {
                    "success": True,
                    "failed_nodes": [],
                    "diagnostics": {"solid_body_count": 1, "faulty_features": []},
                    "bounding_box": {"size_mm": size_mm},
                },
            }

        # P1-2: 正常细长方柱 10x10x100 不得被误杀
        slender_graph = {
            "nodes": {
                "sk": {"type": "sketch_2d", "parameters": {"width_mm": 10.0, "height_mm": 10.0}},
                "boss": {"type": "extrude_boss", "parameters": {"depth_mm": 100.0}},
            }
        }
        self.assertIsNone(sw_self_heal._default_geometry_sanity_check(_make_round([10.0, 10.0, 100.0]), slender_graph))

        # P1-2: 正常薄板 5x50x80 不得被误杀
        thin_plate_graph = {
            "nodes": {
                "sk": {"type": "sketch_2d", "parameters": {"width_mm": 50.0, "height_mm": 80.0}},
                "boss": {"type": "extrude_boss", "parameters": {"depth_mm": 5.0}},
            }
        }
        self.assertIsNone(sw_self_heal._default_geometry_sanity_check(_make_round([50.0, 80.0, 5.0]), thin_plate_graph))

        # P1-2: 草图跨度缺失（无法静态解析）时不得误杀细长件
        no_sketch_graph = {
            "nodes": {
                "boss": {"type": "extrude_boss", "parameters": {"depth_mm": 100.0}},
            }
        }
        self.assertIsNone(sw_self_heal._default_geometry_sanity_check(_make_round([10.0, 10.0, 100.0]), no_sketch_graph))

        # P1-2: 40x40x20 坍缩至 40x40x6 精准拦截
        collapsed_graph = {
            "nodes": {
                "sk": {"type": "sketch_2d", "parameters": {"width_mm": 40.0, "height_mm": 40.0}},
                "boss": {"type": "extrude_boss", "parameters": {"depth_mm": 20.0}},
            }
        }
        self.assertEqual(
            sw_self_heal._default_geometry_sanity_check(_make_round([40.0, 40.0, 6.0]), collapsed_graph),
            "GEOMETRY_COLLAPSE_DETECTED",
        )

        # P1-2: 圆形草图 (radius_mm=20 -> span=40) 同样准确拦截坍缩并放行细长圆柱
        circle_collapsed = {
            "nodes": {
                "sk": {"type": "sketch_2d", "parameters": {"shape": "circle", "radius_mm": 20.0}},
                "boss": {"type": "extrude_boss", "parameters": {"depth_mm": 20.0}},
            }
        }
        self.assertEqual(
            sw_self_heal._default_geometry_sanity_check(_make_round([40.0, 40.0, 6.0]), circle_collapsed),
            "GEOMETRY_COLLAPSE_DETECTED",
        )
        circle_slender = {
            "nodes": {
                "sk": {"type": "sketch_2d", "parameters": {"shape": "circle", "radius_mm": 5.0}},
                "boss": {"type": "extrude_boss", "parameters": {"depth_mm": 100.0}},
            }
        }
        self.assertIsNone(sw_self_heal._default_geometry_sanity_check(_make_round([10.0, 10.0, 100.0]), circle_slender))

    def test_self_heal_early_exits_when_no_adjustment_applied(self):
        import sw_self_heal

        calls = {"n": 0}
        rollbacks = {"n": 0}

        def _exec(_params):
            calls["n"] += 1
            return {"ok": False, "volume_mm3": 0.0, "error": "unrecoverable"}

        loop = sw_self_heal.SelfHealingCadLoop(max_rounds=3)
        res = loop.run_with_healing(
            initial_params={"nodes": [{"id": "n1", "type": "sketch_2d", "parameters": {}}]},
            execute_fn=_exec,
            rollback_fn=lambda: rollbacks.__setitem__("n", rollbacks["n"] + 1),
            adjust_fn=lambda p, _r, _e: p,
        )
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["rounds"], 1)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(rollbacks["n"], 1)
        self.assertFalse(res["history"][0]["adjustment_applied"])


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


class TestMC3MultimodalPreviewRotAndCoordSystem(unittest.TestCase):
    """验证 MC-3：2×2 PNG 预览、ROT Z-Order 多实例绑定、sw_review:561 隔离与 Z-up/MMGS 检测。"""

    def test_preview_grid_missing_pillow_degrades_gracefully_without_error(self):
        import scripts.sw_review as sw_review

        with tempfile.TemporaryDirectory() as td:
            bmps = []
            for view in ("isometric", "front", "top", "right"):
                p = Path(td) / f"rev_{view}.bmp"
                p.write_bytes(b"BM" + b"\x00" * 64)
                bmps.append({"path": str(p)})

            with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None, "PIL.ImageDraw": None}):
                res = sw_review.build_preview_grid_png(bmps, max_bytes=262144)
                self.assertFalse(res["attached"])
                self.assertEqual(res["status"], "skipped_pillow_missing")
                self.assertIsNone(res["png_bytes"])
                self.assertEqual(res["views"], ["ISO", "FRONT", "TOP", "RIGHT"])

    def test_preview_grid_2x2_adaptive_compression_and_review_tool_image_return(self):
        import types
        import scripts.sw_review as sw_review
        import server as sw_server

        with tempfile.TemporaryDirectory() as td:
            bmps = []
            for view in ("isometric", "front", "top", "right"):
                p = Path(td) / f"part_{view}.bmp"
                p.write_bytes(b"BM" + b"\x00" * 128)
                bmps.append({"path": str(p)})

            drawn_badges = []

            class _FakeImage:
                def __init__(self, size=(1600, 1000), quantized=False):
                    self.size = size
                    self._quantized = quantized

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def convert(self, _mode):
                    return self

                def resize(self, sz, _filt=None):
                    return _FakeImage(size=sz)

                def paste(self, _im, _xy):
                    pass

                def quantize(self, colors=256):
                    return _FakeImage(size=self.size, quantized=True)

                def save(self, buf, format="PNG", **_kw):
                    # 模拟四阶压缩：阶梯1(1280x800 RGB) > 256KB、阶梯2(1024x640 RGB) > 256KB、阶梯3(PNG-8) <= 256KB
                    if not self._quantized:
                        payload_len = 320000 if self.size[0] >= 1280 else 270000
                    else:
                        payload_len = 140000
                    buf.write(b"\x89PNG\r\n\x1a\n" + b"0" * (payload_len - 8))

            class _FakeDraw:
                def rectangle(self, *_a, **_kw):
                    pass

                def text(self, _xy, txt, **_kw):
                    drawn_badges.append(txt)

            fake_pil = types.ModuleType("PIL")
            fake_image_mod = types.ModuleType("PIL.Image")
            fake_image_mod.BICUBIC = 3
            fake_image_mod.open = lambda _p: _FakeImage((1600, 1000))
            fake_image_mod.new = lambda _mode, sz, _color=None: _FakeImage(sz)
            fake_draw_mod = types.ModuleType("PIL.ImageDraw")
            fake_draw_mod.Draw = lambda _im: _FakeDraw()
            fake_pil.Image = fake_image_mod
            fake_pil.ImageDraw = fake_draw_mod

            with mock.patch.dict(sys.modules, {"PIL": fake_pil, "PIL.Image": fake_image_mod, "PIL.ImageDraw": fake_draw_mod}):
                grid = sw_review.build_preview_grid_png(bmps, max_bytes=262144)
                self.assertTrue(grid["attached"])
                self.assertEqual(grid["status"], "ok")
                self.assertEqual(grid["layout"], "2x2")
                self.assertEqual(grid["views"], ["ISO", "FRONT", "TOP", "RIGHT"])
                self.assertLessEqual(grid["size_bytes"], 262144)
                self.assertTrue(grid["png_bytes"].startswith(b"\x89PNG\r\n\x1a\n"))
                for label in ("ISO", "FRONT", "TOP", "RIGHT"):
                    self.assertIn(label, drawn_badges)

                # 验证 solidworks_review_active(return_image_preview=True) 返回 [text, Image]
                fake_sw = mock.MagicMock()
                fake_model = mock.MagicMock()
                fake_model.GetTitle.return_value = "Box.SLDPRT"
                fake_model.GetPathName.return_value = str(Path(td) / "Box.SLDPRT")
                fake_model.GetType.return_value = 1
                fake_report = {
                    "evaluation": {"status": "pass", "manual_review_required": False},
                    "checks": {"previews_created": True},
                    "previews": bmps,
                    "sketch_quality": {},
                }
                inp = sw_server.SolidWorksReviewInput(
                    output_dir=td,
                    basename="part",
                    return_image_preview=True,
                    max_preview_bytes=262144,
                )
                sw_server._load_automation_modules()
                with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                     mock.patch.object(sw_server, "_active_model_required", return_value=(fake_sw, fake_model)), \
                     mock.patch.object(sw_server, "run_review", return_value=(fake_report, str(Path(td) / "rep.json")), create=True), \
                     mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **kw: json.dumps(op())):
                    res = sw_server.solidworks_review_active(inp)
                    self.assertIsInstance(res, list)
                    self.assertEqual(len(res), 2)
                    meta = json.loads(res[0])
                    self.assertTrue(meta["image_preview"]["attached"])
                    self.assertLessEqual(meta["image_preview"]["size_bytes"], 262144)

    def test_activate_model_for_preview_uses_injected_sw_not_getactiveobject(self):
        import scripts.sw_review as sw_review

        sw_injected = mock.MagicMock()
        sw_injected.ActivateDoc3.return_value = mock.MagicMock()
        model = mock.MagicMock()
        model.GetTitle.return_value = "TargetPart.SLDPRT"

        with mock.patch.object(sw_review._win32com, "GetActiveObject", side_effect=AssertionError("must not call bare GetActiveObject")):
            ok = sw_review.activate_model_for_preview(model, sw=sw_injected)
            self.assertTrue(ok)
            sw_injected.ActivateDoc3.assert_called_once()

        # 未传 sw 时走 sw_connect.connect_solidworks 统一连接通路，绝不直接 GetActiveObject
        sw_routed = mock.MagicMock()
        sw_routed.ActivateDoc3.return_value = mock.MagicMock()
        import scripts.sw_connect as sw_connect

        with mock.patch.object(sw_review._win32com, "GetActiveObject", side_effect=AssertionError("must not call bare GetActiveObject")), \
             mock.patch.dict(sw_connect._LAST_CONNECTED_INSTANCE, {"pid": 2002}), \
             mock.patch.object(sw_connect, "connect_solidworks", return_value=(sw_routed, model)) as m_conn:
            ok2 = sw_review.activate_model_for_preview(model)
            self.assertTrue(ok2)
            m_conn.assert_called_once_with(wait_seconds=1, target_pid=2002, allow_launch=False)

    def test_rot_moniker_multi_instance_bind_and_z_order_sorting(self):
        import scripts.sw_connect as sw_connect
        import scripts.sw_process as sw_process

        # 1. Z-Order 排序：可见前台响应实例优先，不可见/后台/假死沉底
        unsorted_insts = [
            {"pid": 1001, "responding": True, "z_order": 5, "has_visible_window": True},
            {"pid": 1002, "responding": False, "z_order": 0, "has_visible_window": True},
            {"pid": 1003, "responding": True, "z_order": 999999, "has_visible_window": False},
            {"pid": 2002, "responding": True, "z_order": 1, "has_visible_window": True},
        ]
        ordered = sw_process.sort_solidworks_instances_by_z_order(unsorted_insts)
        self.assertEqual([i["pid"] for i in ordered], [2002, 1001, 1002, 1003])

        # 2. ROT Moniker 枚举精确绑定 target_pid=2002（绝不报 SW_TARGET_PID_MISMATCH）
        sw_1001 = mock.MagicMock()
        sw_1001.GetProcessID.return_value = 1001
        sw_2002 = mock.MagicMock()
        sw_2002.GetProcessID.return_value = 2002
        sw_spoof = mock.MagicMock()
        sw_spoof.GetProcessID.return_value = 7777  # 与 Moniker PID 3003 不匹配，应被丢弃

        m1 = mock.MagicMock()
        m1.GetDisplayName.return_value = "!SolidWorks_PID_1001"
        m2 = mock.MagicMock()
        m2.GetDisplayName.return_value = "SolidWorks_PID_2002"
        m3 = mock.MagicMock()
        m3.GetDisplayName.return_value = "!SolidWorks_PID_3003"
        m_other = mock.MagicMock()
        m_other.GetDisplayName.return_value = "!Excel_Workbook"

        rot = mock.MagicMock()
        enum_m = mock.MagicMock()
        enum_m.Next.side_effect = [(m1,), (m_other,), (m2,), (m3,), ()]
        rot.EnumRunning.return_value = enum_m
        obj_map = {m1: sw_1001, m2: sw_2002, m3: sw_spoof}
        rot.GetObject.side_effect = lambda m: obj_map[m]

        fake_pythoncom = mock.MagicMock()
        fake_pythoncom.GetRunningObjectTable.return_value = rot
        fake_pythoncom.CreateBindCtx.return_value = mock.MagicMock()
        del fake_pythoncom.IID_IDispatch  # 直接返回 raw_obj 便于断言身份

        with mock.patch.object(sw_connect, "pythoncom", fake_pythoncom):
            rot_map = sw_connect._enumerate_rot_solidworks()
            self.assertEqual(set(rot_map.keys()), {1001, 2002})
            self.assertIs(rot_map[2002], sw_2002)
            self.assertNotIn(3003, rot_map)

        # 3. _bind_rot_by_pid 在 connect_solidworks 中按 Z-Order 与显式 target_pid 生效
        class _SameThreadWorker:
            def __init__(self):
                self._thread = __import__("threading").current_thread()

            def execute(self, fn):
                return fn()

        with mock.patch.object(sw_connect, "get_sta_worker", return_value=_SameThreadWorker()), \
             mock.patch.object(sw_connect, "ensure_solidworks_installed"), \
             mock.patch.object(sw_connect, "init_orphan_guard"), \
             mock.patch.object(sw_connect, "solidworks_processes", return_value={1001: 2026, 2002: 2026}), \
             mock.patch.object(sw_connect, "list_solidworks_instances", return_value=ordered), \
             mock.patch.object(sw_connect, "_bind_rot_by_pid", side_effect=lambda p: {1001: sw_1001, 2002: sw_2002}.get(p)), \
             mock.patch.object(sw_connect, "_get_active_object", return_value=sw_1001), \
             mock.patch.object(sw_connect, "_read_active_document", return_value=None):
            # 未指定 target_pid -> 自动绑定 Z-Order 最前排可见实例 2002
            sw_auto, _ = sw_connect.connect_solidworks(allow_launch=False)
            self.assertIs(sw_auto, sw_2002)
            # 显式指定 target_pid=1001 -> 精确绑定 1001
            sw_explicit, _ = sw_connect.connect_solidworks(target_pid=1001, allow_launch=False)
            self.assertIs(sw_explicit, sw_1001)
            # 指定不存在的 target_pid=9999 -> Fail-Closed 抛出 SW_TARGET_PID_MISMATCH
            with self.assertRaises(sw_connect.SolidWorksConnectionError) as ctx_err:
                sw_connect.connect_solidworks(target_pid=9999, allow_launch=False)
            self.assertEqual(ctx_err.exception.code, "SW_TARGET_PID_MISMATCH")

    def test_z_up_vs_y_up_coordinate_system_unit_system_and_template_ranking(self):
        import scripts.sw_connect as sw_connect

        def _make_ref_plane(normal):
            feat = mock.MagicMock()
            feat.GetTypeName2.return_value = "RefPlane"
            spec = mock.MagicMock()
            tf = mock.MagicMock()
            # ArrayData rows 0/1/2 = local X, Y, Z -> normal is [6:9]
            tf.ArrayData = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, normal[0], normal[1], normal[2], 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]
            spec.Transform = tf
            feat.GetSpecificFeature2.return_value = spec
            return feat

        # Y-up 模板：Front 法向 (0,0,1)，Top 法向 (0,1,0)；swconst.dll: swUnitSystem=263, swUnitSystem_MMGS=5
        m_yup = mock.MagicMock()
        m_yup.GetType.return_value = 1
        m_yup.FeatureByName.side_effect = lambda nm: {
            "Front Plane": _make_ref_plane((0.0, 0.0, 1.0)),
            "Top Plane": _make_ref_plane((0.0, 1.0, 0.0)),
        }.get(nm)
        m_yup.GetUserPreferenceIntegerValue.side_effect = lambda pref: 5 if pref == 263 else 0
        c_yup = sw_connect._detect_coordinate_system(m_yup)
        u_yup = sw_connect.inspect_document_unit_system(m_yup)
        self.assertEqual(c_yup["coordinate_system"], "y_up")
        self.assertEqual(c_yup["up_axis"], "Y")
        self.assertEqual(u_yup["unit_system"], "MMGS")
        self.assertEqual(u_yup["linear_unit"], "mm")

        # swUnitSystem_MKS=2, swUnitSystem_CGS=1, swUnitSystem_Custom=4 + swUnitsLinear=47 -> swINCHES=3
        m_mks = mock.MagicMock()
        m_mks.GetUserPreferenceIntegerValue.side_effect = lambda pref: 2 if pref == 263 else 2
        self.assertEqual(sw_connect.inspect_document_unit_system(m_mks), {"unit_system": "MKS", "linear_unit": "m"})
        m_cgs = mock.MagicMock()
        m_cgs.GetUserPreferenceIntegerValue.side_effect = lambda pref: 1 if pref == 263 else 1
        self.assertEqual(sw_connect.inspect_document_unit_system(m_cgs), {"unit_system": "CGS", "linear_unit": "cm"})
        m_custom = mock.MagicMock()
        m_custom.GetUserPreferenceIntegerValue.side_effect = lambda pref: 4 if pref == 263 else (3 if pref == 47 else None)
        self.assertEqual(sw_connect.inspect_document_unit_system(m_custom), {"unit_system": "custom", "linear_unit": "in"})

        # SW 2025/2026+ Z-up 模板：Front 法向 (0,-1,0)，Top 法向 (0,0,1)；swUnitSystem_IPS=3
        m_zup = mock.MagicMock()
        m_zup.GetType.return_value = 1
        m_zup.FeatureByName.side_effect = lambda nm: {
            "前视基准面": _make_ref_plane((0.0, -1.0, 0.0)),
            "上视基准面": _make_ref_plane((0.0, 0.0, 1.0)),
        }.get(nm)
        m_zup.GetUserPreferenceIntegerValue.side_effect = lambda pref: 3 if pref == 263 else 3
        c_zup = sw_connect._detect_coordinate_system(m_zup)
        u_zup = sw_connect.inspect_document_unit_system(m_zup)
        self.assertEqual(c_zup["coordinate_system"], "z_up")
        self.assertEqual(c_zup["up_axis"], "Z")
        self.assertEqual(u_zup["unit_system"], "IPS")
        self.assertEqual(u_zup["linear_unit"], "in")

        # 工程图与空 Mock 安全返回 unknown 不报错
        m_drw = mock.MagicMock()
        m_drw.GetType.return_value = 3
        self.assertEqual(sw_connect._detect_coordinate_system(m_drw)["coordinate_system"], "unknown")

        # 模板优先级：最新年份 + 公制模板优于旧年份/英制/教程模板
        ranked = sw_connect._rank_template_candidates([
            r"C:\ProgramData\SolidWorks\SOLIDWORKS 2024\templates\Part_inch.prtdot",
            r"C:\ProgramData\SolidWorks\SOLIDWORKS 2026\templates\Tutorial\Part.prtdot",
            r"C:\ProgramData\SolidWorks\SOLIDWORKS 2024\templates\gb_part.prtdot",
            r"C:\ProgramData\SolidWorks\SOLIDWORKS 2026\templates\gb_part.prtdot",
        ])
        self.assertEqual(ranked[0], r"C:\ProgramData\SolidWorks\SOLIDWORKS 2026\templates\gb_part.prtdot")

        # solidworks_new_document 响应同时透出 coordinate_system 与 unit_system
        import server as sw_server

        sw_server._load_automation_modules()
        m_zup.GetTitle.return_value = "PartZ.SLDPRT"
        m_zup.GetPathName.return_value = ""
        with mock.patch.object(sw_server, "_backend_connect", return_value=(mock.MagicMock(), None)), \
             mock.patch.object(sw_server, "new_document", return_value=m_zup), \
             mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **kw: json.dumps(op())):
            raw_new = sw_server.solidworks_new_document(sw_server.SolidWorksNewDocumentInput(doc_type="part"))
            parsed_new = json.loads(raw_new)
            self.assertEqual(parsed_new["status"], "ok")
            self.assertEqual(parsed_new["coordinate_system"], "z_up")
            self.assertEqual(parsed_new["unit_system"], "IPS")
            self.assertEqual(parsed_new["document"]["coordinate_system"], "z_up")
            self.assertEqual(parsed_new["document"]["unit_system"], "IPS")


class TestAuditPathSecurityRootsAndSnapshot(unittest.TestCase):
    """验证 P1-1 拒绝空 roots 清空白名单与 P2-2 单锁原子双读快照。"""

    def test_set_runtime_allowed_roots_rejects_empty_and_preserves_existing(self):
        import path_security

        with tempfile.TemporaryDirectory(prefix="dsh_sw_p1_1_roots_") as td:
            root_dir = str(Path(td).resolve())
            with mock.patch.dict(os.environ, {}, clear=False):
                updated = path_security.set_runtime_allowed_roots([root_dir], default_cwd=root_dir)
                self.assertEqual(updated["roots"], [root_dir])
                self.assertEqual(updated["default_cwd"], root_dir)

                with self.assertRaises(ValueError):
                    path_security.set_runtime_allowed_roots([], default_cwd="")

                # 既有白名单与 default_cwd 必须完好保留，且单一持锁快照返回一致元组
                roots_snap, cwd_snap = path_security.read_runtime_roots_snapshot()
                self.assertEqual(roots_snap, [root_dir])
                self.assertEqual(cwd_snap, root_dir)
                self.assertTrue(
                    path_security.validate_path_against_allowed_roots("sub/part.SLDPRT")
                )


if __name__ == "__main__":
    unittest.main()

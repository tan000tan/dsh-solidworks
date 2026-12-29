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


class TestR4HellLayerAFixes(unittest.TestCase):
    """R4-HELL A 层 12 项缺陷（DEF-01 ~ DEF-12）定向 TDD 回归矩阵。"""

    def test_def01_verification_failed_reclaims_unsaved_draft_regardless_of_close_on_finish(self):
        import server as sw_server

        with tempfile.TemporaryDirectory(prefix="dsh_r4_def01_") as td:
            sw_mock = mock.MagicMock()
            sw_mock.GetDocuments.return_value = []
            doc_mock = mock.MagicMock()
            doc_mock.GetTitle.return_value = "FailedDraft.SLDPRT"
            doc_mock.GetPathName.return_value = ""
            exec_mock = mock.MagicMock()
            exec_mock._sw_app = sw_mock
            exec_mock.last_model_doc = doc_mock
            res_obj = mock.MagicMock()
            res_obj.to_dict.return_value = {
                "success": True,
                "status": "COMPLETED",
                "saved_file_path": None,
                "created_document": {"title": "FailedDraft.SLDPRT", "is_newly_created": True},
                "mass_properties": {"volume_mm3": 100.0},
                "created_features": ["Boss1"],
                "succeeded_nodes": ["boss1"],
            }
            exec_mock.execute.return_value = res_obj

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch("scripts.cad_graph_executor.CADGraphExecutor", return_value=exec_mock), \
                 mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
                inp = sw_server.FeatureGraphExecuteInput(
                    graph={"nodes": {}},
                    output_path=None,
                    self_heal=False,
                    close_on_finish=False,
                    verification_spec={"min_volume_mm3": 5000.0},
                )
                payload = json.loads(sw_server.solidworks_execute_feature_graph(inp))

            self.assertEqual(payload["status"], "verification_failed")
            sw_mock.CloseDoc.assert_called_once_with("FailedDraft.SLDPRT")
            self.assertTrue(payload["diagnostics"]["close_verified"]["closed"])

    def test_def02_new_document_two_tier_owned_reclaim_never_touches_external_docs(self):
        import scripts.sw_connect as sw_connect

        with tempfile.TemporaryDirectory(prefix="dsh_r4_def02_") as td:
            root = Path(td)
            def _mk_doc(title, doc_path, dirty):
                d = mock.MagicMock()
                d.GetTitle.return_value = title
                d.GetPathName.return_value = doc_path
                d.GetSaveFlag.return_value = dirty
                return d

            active_doc = _mk_doc("Active.SLDPRT", str(root / "active.SLDPRT"), False)
            ext_doc = _mk_doc("UserExternal.SLDPRT", str(root / "external.SLDPRT"), False)
            draft_doc = _mk_doc("PartDraft1", "", True)
            dirty_saved_doc = _mk_doc("MeasuredOwned.SLDPRT", str(root / "measured.SLDPRT"), True)
            new_doc = _mk_doc("FreshPart", "", False)

            # 场景 A：无 Tier 1 可回收文档，触发 Tier 2 回收无路径未保存草稿，绝不触碰外部用户文档与活动文档
            open_docs = [active_doc, ext_doc, draft_doc, dirty_saved_doc]
            closed_log = []

            def _fake_close(title):
                closed_log.append(title)
                open_docs[:] = [d for d in open_docs if d.GetTitle() != title and d.GetPathName() != title]

            sw = mock.MagicMock()
            sw.ActiveDoc = active_doc
            sw.GetDocuments.side_effect = lambda: list(open_docs)
            sw.CloseDoc.side_effect = _fake_close
            sw.NewDocument.side_effect = lambda *a: (open_docs.append(new_doc), new_doc)[1]

            def _is_owned(doc_or_title, *_a, **_kw):
                return doc_or_title is not ext_doc

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)]), "SW_MAX_DOCUMENTS": "4"}), \
                 mock.patch.object(sw_connect, "find_template", return_value=str(root / "part.prtdot")), \
                 mock.patch.object(sw_connect, "is_document_owned", side_effect=_is_owned):
                created = sw_connect.new_document(sw, "part")

            self.assertIs(created, new_doc)
            self.assertEqual(closed_log, ["PartDraft1"])
            self.assertIn(ext_doc, open_docs)
            self.assertIn(active_doc, open_docs)

            # 场景 B：仅剩已落盘标脏的非活动自有文档 -> Tier 2 ② force_discard=True 回收，不覆盖磁盘
            open_docs_b = [active_doc, ext_doc, dirty_saved_doc]
            closed_log_b = []
            sw_b = mock.MagicMock()
            sw_b.ActiveDoc = active_doc
            sw_b.GetDocuments.side_effect = lambda: list(open_docs_b)
            sw_b.CloseDoc.side_effect = lambda t: (closed_log_b.append(t), open_docs_b.__setitem__(slice(None), [d for d in open_docs_b if d.GetTitle() != t]))
            sw_b.NewDocument.side_effect = lambda *a: (open_docs_b.append(new_doc), new_doc)[1]

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)]), "SW_MAX_DOCUMENTS": "3"}), \
                 mock.patch.object(sw_connect, "find_template", return_value=str(root / "part.prtdot")), \
                 mock.patch.object(sw_connect, "is_document_owned", side_effect=_is_owned):
                created_b = sw_connect.new_document(sw_b, "part")

            self.assertIs(created_b, new_doc)
            self.assertEqual(closed_log_b, ["MeasuredOwned.SLDPRT"])
            self.assertIn(ext_doc, open_docs_b)
            dirty_saved_doc.SaveAs3.assert_not_called()

            # 场景 C：全为外部非自有文档 + 活动文档 -> 绝不关闭任何文档，严格抛出 SW_DOCUMENT_BUDGET
            ext2 = _mk_doc("UserExternal2.SLDPRT", str(root / "ext2.SLDPRT"), False)
            sw_c = mock.MagicMock()
            sw_c.ActiveDoc = active_doc
            sw_c.GetDocuments.return_value = [active_doc, ext_doc, ext2]
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)]), "SW_MAX_DOCUMENTS": "3"}), \
                 mock.patch.object(sw_connect, "find_template", return_value=str(root / "part.prtdot")), \
                 mock.patch.object(sw_connect, "is_document_owned", return_value=False):
                with self.assertRaises(sw_connect.SolidWorksConnectionError) as ctx:
                    sw_connect.new_document(sw_c, "part")
            self.assertEqual(ctx.exception.code, "SW_DOCUMENT_BUDGET")
            sw_c.CloseDoc.assert_not_called()

    def test_def03_edge_flange_real_13_arg_com_signature_and_custom_bend_allowance(self):
        import sw_manufacturing

        model = mock.MagicMock()
        model.SketchManager.ActiveSketch = None
        edge = mock.MagicMock()
        body = mock.MagicMock()
        body.GetEdges.return_value = [edge]
        model.GetBodies2.return_value = [body]
        model.SelectionManager.GetSelectedObjectCount2.return_value = 1
        model.SelectionManager.GetSelectedObject6.return_value = edge

        cba = mock.MagicMock()
        model.FeatureManager.CreateCustomBendAllowance.return_value = cba
        fake_feat = mock.MagicMock()
        model.FeatureManager.InsertSheetMetalEdgeFlange2.return_value = fake_feat

        feat = sw_manufacturing.sheet_metal_edge_flange(model, length_m=0.025, angle_deg=90.0)
        self.assertIs(feat, fake_feat)
        model.FeatureManager.CreateCustomBendAllowance.assert_called_once()
        self.assertEqual(cba.Type, 2)
        self.assertAlmostEqual(cba.KFactor, 0.5)

        model.FeatureManager.InsertSheetMetalEdgeFlange2.assert_called_once()
        call_args = model.FeatureManager.InsertSheetMetalEdgeFlange2.call_args.args
        self.assertEqual(len(call_args), 13)
        self.assertEqual(call_args[2], 1 | 2)
        self.assertAlmostEqual(call_args[6], 0.025)
        self.assertEqual(call_args[7], 1)
        self.assertEqual(call_args[11], 0)
        self.assertIs(call_args[12], cba)
        # 检查第 1/2 参 VARIANT 结构（Windows 有 pythoncom 时校验 VT，无 pythoncom 时校验退化值）
        if hasattr(call_args[0], "value"):
            self.assertEqual(call_args[0].value, [edge])
        else:
            self.assertEqual(call_args[0], [edge])
        if hasattr(call_args[1], "value"):
            self.assertIsNone(call_args[1].value)
        else:
            self.assertIsNone(call_args[1])

    def test_def04_document_units_uses_extension_and_swconst_263_47_49_51_rad3(self):
        import server as sw_server

        # 校验权威 swconst 枚举常量
        self.assertEqual(sw_server.SW_UNIT_SYSTEM_PREF, 263)
        self.assertEqual(sw_server.SW_UNITS_LINEAR_PREF, 47)
        self.assertEqual(sw_server.SW_UNITS_LINEAR_DECIMALS_PREF, 49)
        self.assertEqual(sw_server.SW_UNITS_ANGULAR_PREF, 51)
        self.assertEqual(sw_server._ANGULAR_UNIT_ENUM, {"deg": 0, "rad": 3})
        self.assertEqual(sw_server._LINEAR_UNIT_ENUM["mil"], 9)
        self.assertEqual(sw_server._LINEAR_UNIT_ENUM["in_micro"], 10)

        prefs = {263: 5, 47: 0, 51: 0, 49: 2}
        set_calls = []
        sw_mock = mock.MagicMock()
        model_mock = mock.MagicMock()
        model_mock.GetTitle.return_value = "UnitsPart.SLDPRT"
        model_mock.GetPathName.return_value = "C:/work/UnitsPart.SLDPRT"
        model_mock.GetType.return_value = 1

        def _get_pref(pref, opt):
            self.assertEqual(opt, 0)
            return prefs[pref]

        def _set_pref(pref, opt, val):
            self.assertEqual(opt, 0)
            set_calls.append((pref, opt, val))
            prefs[pref] = val
            return True

        ext_mock = mock.NonCallableMock()
        ext_mock.GetUserPreferenceInteger = mock.MagicMock(side_effect=_get_pref)
        ext_mock.SetUserPreferenceInteger = mock.MagicMock(side_effect=_set_pref)
        model_mock.Extension = ext_mock

        with mock.patch.object(sw_server, "_active_model_required", return_value=(sw_mock, model_mock)), \
             mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
            raw = sw_server.solidworks_document_units(
                sw_server.SolidWorksUnitsInput(linear_unit="in", angular_unit="rad", decimals=4)
            )
            payload = json.loads(raw)

        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["units_before"]["linear_unit"], "mm")
        self.assertEqual(payload["units_before"]["angular_unit"], "deg")
        # 必须先切 swUnitSystem=263 -> swUnitSystem_Custom=4，再写 47/51/49
        self.assertEqual(set_calls, [(263, 0, 4), (47, 0, 3), (51, 0, 3), (49, 0, 4)])
        self.assertEqual(payload["units_after"]["linear_unit"], "in")
        self.assertEqual(payload["units_after"]["angular_unit"], "rad")
        self.assertEqual(payload["units_after"]["decimals"], 4)
        sw_mock.GetUserPreferenceIntegerValue.assert_not_called()
        sw_mock.SetUserPreferenceIntegerValue.assert_not_called()

    def test_def05_validate_verification_spec_fail_fast_zero_com(self):
        import server as sw_server
        import sw_self_heal

        # 纯静态校验各类非法规范
        self.assertFalse(sw_self_heal.validate_verification_spec({})["passed"])
        self.assertIn("NO_ASSERTIONS_EXECUTED", sw_self_heal.validate_verification_spec({})["error_codes"])
        self.assertIn("UNKNOWN_SPEC_KEYS", sw_self_heal.validate_verification_spec({"min_volume_mm3": 10.0, "foo": 1})["error_codes"])
        self.assertIn("NO_ASSERTIONS_EXECUTED", sw_self_heal.validate_verification_spec({"bbox_tolerance_mm": 0.5})["error_codes"])
        self.assertIn("INVALID_SPEC_RANGE", sw_self_heal.validate_verification_spec({"min_volume_mm3": 100.0, "max_volume_mm3": 50.0})["error_codes"])
        self.assertTrue(sw_self_heal.validate_verification_spec({"min_volume_mm3": 10.0, "expected_solid_bodies": 1})["passed"])

        # execute_graph_with_self_healing 零 COM 前置拦截
        exec_spy = mock.MagicMock()
        heal_res = sw_self_heal.execute_graph_with_self_healing(
            executor=exec_spy,
            graph_dict={"nodes": {}},
            verification_spec={},
        )
        self.assertEqual(heal_res["status"], "verification_failed")
        self.assertTrue(heal_res["pre_com_rejected"])
        exec_spy.execute.assert_not_called()

        # server.solidworks_execute_feature_graph 零 COM 前置拦截（连 _run_locked 都无需进）
        with mock.patch.object(sw_server, "_run_locked", side_effect=AssertionError("must not enter COM lock")):
            inp = sw_server.FeatureGraphExecuteInput(
                graph={"nodes": {}},
                self_heal=False,
                verification_spec={"unknown_assert": 42},
            )
            payload = json.loads(sw_server.solidworks_execute_feature_graph(inp))
        self.assertEqual(payload["status"], "verification_failed")
        self.assertTrue(payload["pre_com_rejected"])
        self.assertIn("UNKNOWN_SPEC_KEYS", payload["error_codes"])

    def test_def06_and_def12_equation_locked_noop_reverted_and_part_suffix_impact(self):
        import dimension_manager

        # 1. DEF-12: inspect_dimension_impact 解析 D1@Boss_Base_32mm@g3_param_family.Part
        f1 = mock.MagicMock()
        f1.Name = "Sketch1"
        f1.GetTypeName2.return_value = "ProfileFeature"
        f1.GetFirstSubFeature.return_value = None
        f2 = mock.MagicMock()
        f2.Name = "Boss_Base_32mm"
        f2.GetTypeName2.return_value = "Extrusion"
        f2.GetFirstSubFeature.return_value = None
        f3 = mock.MagicMock()
        f3.Name = "Fillet1"
        f3.GetTypeName2.return_value = "Fillet"
        f3.GetFirstSubFeature.return_value = None
        f1.GetNextFeature.return_value = f2
        f2.GetNextFeature.return_value = f3
        f3.GetNextFeature.return_value = None

        model = mock.MagicMock()
        model.GetTitle.return_value = "g3_param_family.SLDPRT"
        model.FirstFeature.return_value = f1

        impact = dimension_manager.inspect_dimension_impact(model, "D1@Boss_Base_32mm@g3_param_family.Part")
        self.assertEqual(impact["owner_feature"], "Boss_Base_32mm")
        self.assertEqual(impact["owner_feature_index"], 1)
        self.assertEqual(impact["potential_impacted_features"], ["Fillet1"])
        self.assertEqual(impact["impact_count"], 1)

        # 2. DEF-06a: 方程 LHS 锁定尺寸 -> 立即返回 status="error", error_code="EQUATION_LOCKED"
        dim_locked = mock.MagicMock()
        dim_locked.SystemValue = 0.032
        eq_mgr = mock.MagicMock()
        eq_mgr.GetCount.return_value = 1
        eq_mgr.Suppression.return_value = False
        eq_mgr.Equation.return_value = '"D1@Boss_Base_32mm" = "base_h"'
        model.GetEquationMgr.return_value = eq_mgr
        model.Parameter.return_value = dim_locked

        res_locked = dimension_manager.modify_dimensions_safe(
            model,
            {"D1@Boss_Base_32mm@g3_param_family.Part": 50.0},
            save=False,
        )
        self.assertEqual(res_locked["status"], "error")
        self.assertEqual(res_locked["error_code"], "EQUATION_LOCKED")
        self.assertAlmostEqual(res_locked["before_mm"]["D1@Boss_Base_32mm@g3_param_family.Part"], 32.0)
        self.assertAlmostEqual(res_locked["requested_mm"]["D1@Boss_Base_32mm@g3_param_family.Part"], 50.0)
        self.assertAlmostEqual(res_locked["after_mm"]["D1@Boss_Base_32mm@g3_param_family.Part"], 32.0)
        dim_locked.SetSystemValue3.assert_not_called()

        # 3. DEF-06b: ForceRebuild3 后尺寸被静默弹回 -> 返回 status="error", error_code="DIMENSION_NOOP_REVERTED"
        eq_mgr_empty = mock.MagicMock()
        eq_mgr_empty.GetCount.return_value = 0
        model.GetEquationMgr.return_value = eq_mgr_empty
        model.EditRebuild3.return_value = True
        dim_revert = mock.MagicMock()
        dim_revert.SystemValue = 0.032
        dim_revert.SetSystemValue3.return_value = 0  # COM 报告成功但重建后仍维持 32mm
        model.Parameter.return_value = dim_revert

        res_revert = dimension_manager.modify_dimensions_safe(
            model,
            {"D1@Boss_Base_32mm": 50.0},
            save=True,
        )
        self.assertEqual(res_revert["status"], "error")
        self.assertEqual(res_revert["error_code"], "DIMENSION_NOOP_REVERTED")
        self.assertAlmostEqual(res_revert["requested_mm"]["D1@Boss_Base_32mm"], 50.0)
        self.assertAlmostEqual(res_revert["after_mm"]["D1@Boss_Base_32mm"], 32.0)
        self.assertFalse(res_revert["save_success"])

    def test_def07_and_def08_straight_edge_direction_midpoint_and_iface_issame_convexity(self):
        import sw_edge_select

        # 1. DEF-08: 无顶点时 GetCurveParams2=[startX,startY,startZ, endX,endY,endZ] 计算方向与中点
        edge = mock.MagicMock()
        curve = mock.MagicMock()
        curve.IsLine.return_value = True
        curve.IsCircle.return_value = False
        edge.GetCurve.return_value = curve
        # 起点 (0.01, 0.02, 0.0), 终点 (0.01, 0.02, 0.05) -> 方向应为 (0,0,1)，旧代码误取 cp[3:6] 会给出斜向量
        edge.GetCurveParams2.return_value = [0.01, 0.02, 0.0, 0.01, 0.02, 0.05]
        edge.GetLength.return_value = 0.05
        edge.GetStartVertex.return_value = None
        edge.GetEndVertex.return_value = None

        desc = sw_edge_select.describe_edge(edge, index=3)
        self.assertEqual(desc["errors"], [])
        self.assertEqual(desc["direction"], (0.0, 0.0, 1.0))
        self.assertEqual(desc["mid_point_mm"], [10.0, 20.0, 25.0])

        # 2. DEF-07: IFace2.IsSame 判同 + IsSamePersistentID 回退 + GetFaceId=0 绝不误判 + 永不调用 ext.IsSame
        f_a = _make_plane_face((0.0, 0.0, 1.0), sense=False, persist_ref=b"", face_id=0)
        f_b = _make_plane_face((0.0, 0.0, 1.0), sense=False, persist_ref=b"", face_id=0)
        f_a.IsSame.return_value = True
        model_no_ext_issame = mock.MagicMock()
        model_no_ext_issame.Extension.IsSame.side_effect = AssertionError("must never call nonexistent ext.IsSame")
        self.assertTrue(sw_edge_select._faces_topologically_same(f_a, f_b, model=model_no_ext_issame))

        # GetFaceId 同为 0 且 IsSame=False 且无 PersistRef -> 必须返回 False
        f_c = _make_plane_face((0.0, 0.0, 1.0), sense=False, persist_ref=b"", face_id=0)
        f_d = _make_plane_face((0.0, -1.0, 0.0), sense=False, persist_ref=b"", face_id=0)
        f_c.IsSame.return_value = False
        model_no_ext_issame.Extension.GetPersistReference3.return_value = b""
        model_no_ext_issame.Extension.IsSamePersistentID.return_value = False
        self.assertFalse(sw_edge_select._faces_topologically_same(f_c, f_d, model=model_no_ext_issame))

        # IsSamePersistentID 回退命中
        f_e = _make_plane_face((0.0, 0.0, 1.0), sense=False, face_id=0)
        f_f = _make_plane_face((0.0, 0.0, 1.0), sense=False, face_id=0)
        f_e.IsSame.return_value = None
        pid_obj_1, pid_obj_2 = object(), object()
        model_pid = mock.MagicMock()
        model_pid.Extension.IsSame.side_effect = AssertionError("must never call ext.IsSame")
        model_pid.Extension.GetPersistReference3.side_effect = lambda obj: pid_obj_1 if obj is f_e else pid_obj_2
        model_pid.Extension.IsSamePersistentID.return_value = 1
        self.assertTrue(sw_edge_select._faces_topologically_same(f_e, f_f, model=model_pid))

    def test_def09_import_step_part_defaults_to_pure_com_loadfile4(self):
        import scripts.sw_native_wire as sw_native_wire
        import scripts.sw_connect as sw_connect

        with tempfile.TemporaryDirectory(prefix="dsh_r4_def09_") as td:
            step_file = Path(td) / "dummy.step"
            step_file.write_text("ISO-10303-21;", encoding="utf-8")
            out_part = Path(td) / "imported.SLDPRT"

            fake_sw = mock.MagicMock()
            fake_model = mock.MagicMock()
            fake_model.GetTitle.return_value = "dummy.SLDPRT"
            fake_model.GetPathName.return_value = ""
            fake_model.GetBodies2.return_value = [mock.MagicMock()]

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td]), "DSH_ALLOW_NATIVE_PS_BRIDGE": "0"}), \
                 mock.patch.object(sw_connect, "open_document", return_value=fake_model) as m_open, \
                 mock.patch.object(sw_connect, "save_document", return_value=True) as m_save, \
                 mock.patch.object(sw_connect, "register_owned_document"):
                res = sw_native_wire.invoke_native(
                    fake_sw,
                    str(out_part),
                    "import",
                    step_path=str(step_file),
                    output_path=str(out_part),
                )

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["mode"], "pure_com_loadfile4")
            self.assertTrue(res["saved"])
            self.assertEqual(res["solid_body_count"], 1)
            m_open.assert_called_once()
            m_save.assert_called_once_with(fake_model, str(out_part))

            # 非 import 动作在 PS 桥接禁用时仍必须抛出 PermissionError(NATIVE_SHELL_DISABLED)
            class _ActiveDocStub:
                def GetPathName(self):
                    return str(out_part)

                def GetTitle(self):
                    return out_part.name

            class _SwStub:
                def __init__(self, doc):
                    self.ActiveDoc = doc

                def GetProcessID(self):
                    return 1234

            fake_sw_inspect = _SwStub(_ActiveDocStub())
            fake_pia_dir = Path(td) / "sw_inst"
            fake_pia_dir.mkdir()
            (fake_pia_dir / "SolidWorks.Interop.sldworks.dll").write_bytes(b"dll")
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td]), "DSH_ALLOW_NATIVE_PS_BRIDGE": "0"}), \
                 mock.patch.object(sw_connect, "is_document_owned", return_value=True), \
                 mock.patch("scripts.cad_installation.discover_installation", return_value={"executable": str(fake_pia_dir / "SLDWORKS.exe")}):
                with self.assertRaises(PermissionError) as ctx:
                    sw_native_wire.invoke_native(fake_sw_inspect, str(out_part), "inspect")
                self.assertIn("NATIVE_SHELL_DISABLED", str(ctx.exception))

    def test_def10_python_side_save_gate_refuses_outside_roots_for_config_and_properties(self):
        import server as sw_server

        with tempfile.TemporaryDirectory(prefix="dsh_r4_def10_py_") as td_allowed, \
             tempfile.TemporaryDirectory(prefix="dsh_r4_def10_out_") as td_outside:
            outside_part = str(Path(td_outside) / "escape.SLDPRT")
            fake_sw = mock.MagicMock()
            fake_model = mock.MagicMock()
            fake_model.GetPathName.return_value = outside_part
            fake_model.GetTitle.return_value = "escape.SLDPRT"

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td_allowed])}), \
                 mock.patch.object(sw_server, "_active_model_required", return_value=(fake_sw, fake_model)), \
                 mock.patch("scripts.sw_connect.is_document_owned", return_value=True), \
                 mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: op()):
                with self.assertRaises(PermissionError):
                    sw_server.solidworks_create_configuration(
                        sw_server.SolidWorksConfigurationCreateInput(configuration_name="CfgX", save=True)
                    )
                with self.assertRaises(PermissionError):
                    sw_server.solidworks_set_custom_properties(
                        sw_server.SolidWorksCustomPropertiesInput(properties={"Density": "2700 kg/m3"}, save=True)
                    )

    def test_def11_chamfer_mm_hole_wizard_multi_positions_diameter_tol_and_shell_shrink(self):
        import cad_graph_executor
        import feature_graph_ir
        import sw_brep
        import sw_self_heal

        # 1. CHAMFER 支持 distance_mm
        model = mock.MagicMock()
        model.SelectionManager.GetSelectedObjectCount2.return_value = 1
        fake_chamfer_feat = mock.MagicMock()
        fake_chamfer_feat.Name = "ChamferMM"
        ir_ch = feature_graph_ir.compile_feature_graph_from_dict({
            "part_name": "ChamferMMPart",
            "nodes": {
                "ch1": {"type": "chamfer", "name": "ChamferMM", "parameters": {"distance_mm": 2.5, "angle_deg": 45.0}},
            },
        })
        ex_ch = cad_graph_executor.CADGraphExecutor(ir_ch)
        with mock.patch.object(cad_graph_executor, "chamfer", return_value=fake_chamfer_feat) as m_ch:
            out_name = ex_ch._dispatch_feature(model, ir_ch.nodes["ch1"], {})
        self.assertEqual(out_name, "ChamferMM")
        m_ch.assert_called_once_with(model, 0.0025, angle_deg=45.0)

        # 2. HOLE_WIZARD 遍历全部 positions，不再丢弃 positions[1:]
        ir_hw = feature_graph_ir.compile_feature_graph_from_dict({
            "part_name": "MultiHolePart",
            "nodes": {
                "hw1": {
                    "type": "hole_wizard",
                    "name": "M6_Cbore",
                    "parameters": {
                        "hole_type": "counterbore",
                        "depth_mm": 15.0,
                        "hole_dia_mm": 6.6,
                        "positions": [
                            {"x_mm": 10.0, "y_mm": 10.0, "z_mm": 0.0},
                            {"x_mm": -10.0, "y_mm": 10.0, "z_mm": 0.0},
                            [0.0, -0.015, 0.0],
                        ],
                    },
                },
            },
        })
        ex_hw = cad_graph_executor.CADGraphExecutor(ir_hw)
        created_coords = []

        def _fake_hw(_m, **kw):
            created_coords.append((round(kw["x_m"], 6), round(kw["y_m"], 6), round(kw["z_m"], 6)))
            f = mock.MagicMock()
            f.Name = f"Hole_{len(created_coords)}"
            return f

        with mock.patch("sw_manufacturing.create_hole_wizard_native", side_effect=_fake_hw):
            ex_hw._dispatch_feature(model, ir_hw.nodes["hw1"], {})
        self.assertEqual(created_coords, [(0.01, 0.01, 0.0), (-0.01, 0.01, 0.0), (0.0, -0.015, 0.0)])

        # 3. select_edge_by_semantics 显式接收并透传 diameter_tolerance_mm
        mock_desc = [{"index": 0, "edge": mock.MagicMock(), "is_circle": True, "diameter_mm": 10.2}]
        with mock.patch.object(sw_brep, "iter_model_edges", return_value=(mock_desc, [])), \
             mock.patch.object(sw_brep, "filter_edges", return_value=([], [])) as m_filter:
            sw_brep.select_edge_by_semantics(model, circular=True, diameter_mm=10.0, diameter_tolerance_mm=0.35)
        self.assertEqual(m_filter.call_args.kwargs["diameter_tolerance_mm"], 0.35)

        # 4. shell 自愈改为缩减壁厚（x 0.75，下限 0.5 mm），彻底修复反向 x 1.25
        shell_graph = {
            "nodes": {
                "sh": {"type": "shell", "parameters": {"thickness_mm": 2.0}},
            }
        }
        adj1 = sw_self_heal.default_graph_adjust_fn(shell_graph, 1, "shell rebuild failed")
        self.assertAlmostEqual(adj1["nodes"]["sh"]["parameters"]["thickness_mm"], 1.5)
        adj_floor = sw_self_heal.default_graph_adjust_fn(
            {"nodes": {"sh": {"type": "shell", "parameters": {"thickness_mm": 0.6}}}},
            2,
            "shell rebuild failed",
        )
        self.assertAlmostEqual(adj_floor["nodes"]["sh"]["parameters"]["thickness_mm"], 0.5)
        # 触底 0.5 mm 后不再继续缩减
        adj_stop = sw_self_heal.default_graph_adjust_fn(adj_floor, 3, "shell rebuild failed")
        self.assertAlmostEqual(adj_stop["nodes"]["sh"]["parameters"]["thickness_mm"], 0.5)
        self.assertFalse(adj_stop["metadata"]["self_heal_adjustments"][-1]["adjustment_applied"])


class TestV082ReviewHardeningFixes(unittest.TestCase):
    """步骤 5 复盘 P1-01~03 与 P2-06/07 定向 TDD 回归。"""

    def test_p1_01_config_and_props_fail_closed_before_memory_mutation(self):
        import server as sw_server

        with tempfile.TemporaryDirectory(prefix="dsh_p1_01_") as td:
            fake_sw = mock.MagicMock()

            # 1. save=True 且活动文档为无路径未落盘草稿（即使已登记自有）-> 修改内存前直接 Fail-Closed
            unsaved_draft = mock.MagicMock()
            unsaved_draft.GetPathName.return_value = ""
            unsaved_draft.GetTitle.return_value = "PartDraft1"

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(sw_server, "_active_model_required", return_value=(fake_sw, unsaved_draft)), \
                 mock.patch("scripts.sw_connect.is_document_owned", return_value=True), \
                 mock.patch.object(sw_server, "create_configuration", create=True) as m_cfg, \
                 mock.patch.object(sw_server, "set_custom_properties", create=True) as m_props, \
                 mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: op()):
                with self.assertRaises(PermissionError):
                    sw_server.solidworks_create_configuration(
                        sw_server.SolidWorksConfigurationCreateInput(configuration_name="CfgDraft", save=True)
                    )
                with self.assertRaises(PermissionError):
                    sw_server.solidworks_set_custom_properties(
                        sw_server.SolidWorksCustomPropertiesInput(properties={"Material": "Al6061"}, save=True)
                    )
                m_cfg.assert_not_called()
                m_props.assert_not_called()

            # 2. save=False 且活动文档为非自有外部文档 -> Fail-Closed 抛出 PermissionError，禁止静默标脏
            external_doc = mock.MagicMock()
            external_doc.GetPathName.return_value = str(Path(td) / "user_external.SLDPRT")
            external_doc.GetTitle.return_value = "user_external.SLDPRT"

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(sw_server, "_active_model_required", return_value=(fake_sw, external_doc)), \
                 mock.patch("scripts.sw_connect.is_document_owned", return_value=False), \
                 mock.patch.object(sw_server, "create_configuration", create=True) as m_cfg2, \
                 mock.patch.object(sw_server, "set_custom_properties", create=True) as m_props2, \
                 mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: op()):
                with self.assertRaises(PermissionError):
                    sw_server.solidworks_create_configuration(
                        sw_server.SolidWorksConfigurationCreateInput(configuration_name="CfgExt", save=False)
                    )
                with self.assertRaises(PermissionError):
                    sw_server.solidworks_set_custom_properties(
                        sw_server.SolidWorksCustomPropertiesInput(properties={"Note": "Dirty"}, save=False)
                    )
                m_cfg2.assert_not_called()
                m_props2.assert_not_called()

            # 3. save=False 且活动文档为已登记自有草稿 -> 允许内存修改
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(sw_server, "_active_model_required", return_value=(fake_sw, unsaved_draft)), \
                 mock.patch("scripts.sw_connect.is_document_owned", return_value=True), \
                 mock.patch.object(sw_server, "create_configuration", return_value={"success": True}, create=True) as m_cfg3, \
                 mock.patch.object(sw_server, "set_custom_properties", return_value={"success": True}, create=True) as m_props3, \
                 mock.patch.object(sw_server, "_model_summary", return_value={"title": "PartDraft1"}), \
                 mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: op()):
                res_cfg = sw_server.solidworks_create_configuration(
                    sw_server.SolidWorksConfigurationCreateInput(configuration_name="CfgOwned", save=False)
                )
                res_props = sw_server.solidworks_set_custom_properties(
                    sw_server.SolidWorksCustomPropertiesInput(properties={"Author": "Bot"}, save=False)
                )
                self.assertTrue(res_cfg["success"])
                self.assertTrue(res_props["success"])
                m_cfg3.assert_called_once()
                m_props3.assert_called_once()

    def test_p1_02_document_units_callable_extension_write_false_and_readback_mismatch(self):
        import server as sw_server

        sw_mock = mock.MagicMock()

        # 1. 可调用 Extension 属性经 get_com_member 路由正常读写
        class _CallableExt:
            def __init__(self, prefs, *, force_false_pref=None, ignore_writes=False):
                self.prefs = dict(prefs)
                self.force_false_pref = force_false_pref
                self.ignore_writes = ignore_writes

            def GetUserPreferenceInteger(self, pref, opt):
                assert opt == 0
                return self.prefs[pref]

            def SetUserPreferenceInteger(self, pref, opt, val):
                assert opt == 0
                if self.force_false_pref == pref:
                    return False
                if not self.ignore_writes:
                    self.prefs[pref] = val
                return True

        class _CallableExtModel:
            def __init__(self, ext_obj):
                self._ext = ext_obj

            def Extension(self):
                return self._ext

            def GetTitle(self):
                return "UnitsCallable.SLDPRT"

            def GetPathName(self):
                return "C:/work/UnitsCallable.SLDPRT"

            def GetType(self):
                return 1

        ext_ok = _CallableExt({263: 5, 47: 0, 51: 0, 49: 2})
        model_ok = _CallableExtModel(ext_ok)
        with mock.patch.object(sw_server, "_active_model_required", return_value=(sw_mock, model_ok)), \
             mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
            res_ok = json.loads(
                sw_server.solidworks_document_units(
                    sw_server.SolidWorksUnitsInput(linear_unit="cm", angular_unit="rad", decimals=3)
                )
            )
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(res_ok["units_after"]["linear_unit"], "cm")
        self.assertEqual(res_ok["units_after"]["angular_unit"], "rad")
        self.assertEqual(res_ok["units_after"]["decimals"], 3)

        # 2. SetUserPreferenceInteger 显式返回 False -> 绝不返回 ok，返回 UNIT_UPDATE_NOT_APPLIED 与 write_failures
        ext_false = _CallableExt({263: 5, 47: 0, 51: 0, 49: 2}, force_false_pref=47)
        model_false = _CallableExtModel(ext_false)
        with mock.patch.object(sw_server, "_active_model_required", return_value=(sw_mock, model_false)), \
             mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
            res_false = json.loads(
                sw_server.solidworks_document_units(
                    sw_server.SolidWorksUnitsInput(linear_unit="in")
                )
            )
        self.assertEqual(res_false["status"], "error")
        self.assertEqual(res_false["error_code"], "UNIT_UPDATE_NOT_APPLIED")
        self.assertTrue(any(f["field"] == "linear_unit" for f in res_false["write_failures"]))
        self.assertEqual(res_false["units_before"]["linear_unit"], "mm")
        self.assertEqual(res_false["units_after"]["linear_unit"], "mm")

        # 3. 写入返回 True 但回读值未变（静默忽略）-> 同样返回 UNIT_UPDATE_NOT_APPLIED
        ext_noop = _CallableExt({263: 5, 47: 0, 51: 0, 49: 2}, ignore_writes=True)
        model_noop = _CallableExtModel(ext_noop)
        with mock.patch.object(sw_server, "_active_model_required", return_value=(sw_mock, model_noop)), \
             mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
            res_noop = json.loads(
                sw_server.solidworks_document_units(
                    sw_server.SolidWorksUnitsInput(linear_unit="in", angular_unit="rad", decimals=4)
                )
            )
        self.assertEqual(res_noop["status"], "error")
        self.assertEqual(res_noop["error_code"], "UNIT_UPDATE_NOT_APPLIED")
        self.assertEqual(res_noop["write_failures"], [])
        self.assertEqual(len(res_noop["readback_mismatches"]), 3)
        self.assertEqual(res_noop["units_after"]["linear_unit"], "mm")

        # 4. 无 Extension 时安全回退至 model.Get/SetUserPreferenceIntegerValue
        fallback_prefs = {263: 5, 47: 0, 51: 0, 49: 2}

        class _NoExtModel:
            Extension = None

            def GetTitle(self):
                return "Fallback.SLDPRT"

            def GetPathName(self):
                return ""

            def GetType(self):
                return 1

            def GetUserPreferenceIntegerValue(self, pref):
                return fallback_prefs[pref]

            def SetUserPreferenceIntegerValue(self, pref, val):
                fallback_prefs[pref] = val
                return True

        with mock.patch.object(sw_server, "_active_model_required", return_value=(sw_mock, _NoExtModel())), \
             mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)):
            res_fb = json.loads(
                sw_server.solidworks_document_units(
                    sw_server.SolidWorksUnitsInput(linear_unit="m", decimals=3)
                )
            )
        self.assertEqual(res_fb["status"], "ok")
        self.assertEqual(res_fb["units_after"]["linear_unit"], "m")
        self.assertEqual(res_fb["units_after"]["decimals"], 3)

    def test_p1_03_sheet_metal_edge_flange_wraps_pyidispatch_and_rejects_type0_failure(self):
        import types
        import sw_manufacturing

        def _make_flange_model(cba_obj):
            model = mock.MagicMock()
            model.SketchManager.ActiveSketch = None
            edge = mock.MagicMock()
            body = mock.MagicMock()
            body.GetEdges.return_value = [edge]
            model.GetBodies2.return_value = [body]
            model.SelectionManager.GetSelectedObjectCount2.return_value = 1
            model.SelectionManager.GetSelectedObject6.return_value = edge
            model.FeatureManager.CreateCustomBendAllowance.return_value = cba_obj
            model.FeatureManager.InsertSheetMetalEdgeFlange2.return_value = mock.MagicMock(Name="EdgeFlangeOK")
            return model

        # 1. 裸 PyIDispatch 经 win32com.client.Dispatch 包装后正常写入 Type=2 / KFactor=0.5
        class PyIDispatch:
            def Invoke(self, *_a, **_kw):
                return None

        class _WrappedCba:
            def __init__(self):
                self.Type = 0
                self.KFactor = 0.0

        raw_cba = PyIDispatch()
        wrapped_cba = _WrappedCba()
        fake_win32 = types.ModuleType("win32com")
        fake_win32_client = types.ModuleType("win32com.client")
        fake_win32_client.Dispatch = mock.MagicMock(return_value=wrapped_cba)
        fake_win32_client.VARIANT = lambda _vt, val: val
        fake_win32.client = fake_win32_client

        model_wrap = _make_flange_model(raw_cba)
        with mock.patch.dict(sys.modules, {"win32com": fake_win32, "win32com.client": fake_win32_client}):
            feat = sw_manufacturing.sheet_metal_edge_flange(model_wrap, length_m=0.02, angle_deg=90.0)
        self.assertIsNotNone(feat)
        fake_win32_client.Dispatch.assert_called_once_with(raw_cba)
        self.assertEqual(wrapped_cba.Type, 2)
        self.assertAlmostEqual(wrapped_cba.KFactor, 0.5)
        self.assertIs(model_wrap.FeatureManager.InsertSheetMetalEdgeFlange2.call_args.args[12], wrapped_cba)

        # 2. 属性赋值抛异常且 Type 仍为 0 -> 严禁静默放行，必须抛出 RuntimeError 且绝不调 InsertSheetMetalEdgeFlange2
        class _ReadOnlyType0Cba:
            @property
            def Type(self):
                return 0

            @property
            def KFactor(self):
                return 0.0

        model_ro = _make_flange_model(_ReadOnlyType0Cba())
        with self.assertRaises(RuntimeError) as ctx_ro:
            sw_manufacturing.sheet_metal_edge_flange(model_ro, length_m=0.02, angle_deg=90.0)
        self.assertIn("ICustomBendAllowance", str(ctx_ro.exception))
        model_ro.FeatureManager.InsertSheetMetalEdgeFlange2.assert_not_called()

        # 3. CreateCustomBendAllowance 返回 None -> 抛出 RuntimeError 且绝不调 InsertSheetMetalEdgeFlange2
        model_none = _make_flange_model(None)
        with self.assertRaises(RuntimeError):
            sw_manufacturing.sheet_metal_edge_flange(model_none, length_m=0.02, angle_deg=90.0)
        model_none.FeatureManager.InsertSheetMetalEdgeFlange2.assert_not_called()

    def test_p2_06_loadfile4_tuple_unpack_and_step_save_failure_closes_draft(self):
        import scripts.sw_connect as sw_connect
        import scripts.sw_native_wire as sw_native_wire

        with tempfile.TemporaryDirectory(prefix="dsh_p2_06_") as td:
            step_file = Path(td) / "bracket.step"
            step_file.write_text("ISO-10303-21;", encoding="utf-8")
            out_part = Path(td) / "bracket.SLDPRT"

            # 1. LoadFile4 返回 (model, errors) 元组（早绑定形态）正常解包
            fake_doc = mock.MagicMock()
            fake_doc.GetTitle.return_value = "bracket.SLDPRT"
            fake_doc.GetPathName.return_value = ""
            sw_ok = mock.MagicMock()
            sw_ok.GetOpenDocumentByName.return_value = None
            sw_ok.GetDocuments.return_value = []
            sw_ok.GetImportFileData.return_value = mock.MagicMock()
            sw_ok.LoadFile4.return_value = (fake_doc, 0)

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(sw_connect, "ensure_default_templates"), \
                 mock.patch.object(sw_connect, "register_owned_document"), \
                 mock.patch.object(sw_connect, "activate_document"):
                opened = sw_connect.open_document(sw_ok, str(step_file), raise_on_error=True, activate=False)
            self.assertIs(opened, fake_doc)
            sw_ok.LoadFile4.assert_called_once()

            # 2. LoadFile4 返回 (None, 2) 元组时解包错误码 2 并抛 SolidWorksDocumentOpenError
            sw_err = mock.MagicMock()
            sw_err.GetOpenDocumentByName.return_value = None
            sw_err.GetDocuments.return_value = []
            sw_err.GetImportFileData.return_value = mock.MagicMock()
            sw_err.LoadFile4.return_value = (None, 2)
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(sw_connect, "ensure_default_templates"):
                with self.assertRaises(sw_connect.SolidWorksDocumentOpenError) as ctx_open:
                    sw_connect.open_document(sw_err, str(step_file), raise_on_error=True, activate=False)
            self.assertEqual(ctx_open.exception.error_code, 2)
            sw_err.LoadFile4.assert_called_once()

            # 3. _import_step_via_com: save_document 返回 False -> 关闭未保存草稿
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(sw_connect, "open_document", return_value=fake_doc), \
                 mock.patch.object(sw_connect, "register_owned_document"), \
                 mock.patch.object(sw_connect, "save_document", return_value=False), \
                 mock.patch.object(sw_connect, "close_document", return_value=True) as m_close_false:
                with self.assertRaises(RuntimeError):
                    sw_native_wire._import_step_via_com(sw_ok, str(step_file), str(out_part))
            m_close_false.assert_called_once_with(sw_ok, fake_doc, force_discard=True)

            # 4. _import_step_via_com: save_document 抛异常 -> 仍关闭未保存草稿并原样重抛
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(sw_connect, "open_document", return_value=fake_doc), \
                 mock.patch.object(sw_connect, "register_owned_document"), \
                 mock.patch.object(sw_connect, "save_document", side_effect=OSError("disk full")), \
                 mock.patch.object(sw_connect, "close_document", return_value=True) as m_close_exc:
                with self.assertRaises(OSError):
                    sw_native_wire._import_step_via_com(sw_ok, str(step_file), str(out_part))
            m_close_exc.assert_called_once_with(sw_ok, fake_doc, force_discard=True)

    def test_p2_07_describe_edge_wraps_bare_pyidispatch_edge_and_vertices(self):
        import types
        import sw_edge_select

        class PyIDispatch:
            def __init__(self, tag):
                self.tag = tag

            def Invoke(self, *_a, **_kw):
                return None

        raw_edge = PyIDispatch("edge")
        raw_curve = PyIDispatch("curve")
        raw_v0 = PyIDispatch("v0")
        raw_v1 = PyIDispatch("v1")

        wrapped_curve = mock.MagicMock()
        wrapped_curve.IsLine.return_value = True
        wrapped_curve.IsCircle.return_value = False

        wrapped_v0 = mock.MagicMock()
        wrapped_v0.GetPoint.return_value = (0.0, 0.0, 0.0)
        wrapped_v1 = mock.MagicMock()
        wrapped_v1.GetPoint.return_value = (0.0, 0.0, 0.04)

        wrapped_edge = mock.MagicMock()
        wrapped_edge.GetCurve.return_value = raw_curve
        wrapped_edge.GetCurveParams2.return_value = [0.0, 0.0, 0.0, 0.0, 0.0, 0.04]
        wrapped_edge.GetLength.return_value = 0.04
        wrapped_edge.GetStartVertex.return_value = raw_v0
        wrapped_edge.GetEndVertex.return_value = raw_v1

        dispatch_map = {
            raw_edge: wrapped_edge,
            raw_curve: wrapped_curve,
            raw_v0: wrapped_v0,
            raw_v1: wrapped_v1,
        }
        fake_win32 = types.ModuleType("win32com")
        fake_win32_client = types.ModuleType("win32com.client")
        fake_win32_client.Dispatch = mock.MagicMock(side_effect=lambda obj: dispatch_map[obj])
        fake_win32.client = fake_win32_client

        with mock.patch.dict(sys.modules, {"win32com": fake_win32, "win32com.client": fake_win32_client}):
            desc = sw_edge_select.describe_edge(raw_edge, index=5)

        self.assertEqual(desc["errors"], [])
        self.assertIs(desc["edge"], wrapped_edge)
        self.assertTrue(desc["is_line"])
        self.assertFalse(desc["is_circle"])
        self.assertAlmostEqual(desc["length_mm"], 40.0, places=4)
        self.assertEqual(desc["mid_point_mm"], [0.0, 0.0, 20.0])
        self.assertEqual(desc["direction"], (0.0, 0.0, 1.0))


class TestB0ColdLaunchBlockingModalFastFail(unittest.TestCase):
    """验证 v0.8.2 B-0：Win32 阻塞模态弹窗探测、冷启动快败、防误杀 Splash/瞬态窗与原有 SW_LAUNCH_FAILED 保留。"""

    def test_b0_detect_blocking_modal_dialogs_classification_and_splash_exclusions(self):
        import scripts.sw_process as sw_process

        WS_CAPTION = sw_process._WS_CAPTION
        WS_POPUP = 0x80000000

        fake_procs = {
            1000: ("SLDWORKS.exe", 500),
            1001: ("swlmwiz.exe", 1000),
            1002: ("3dx_child.exe", 1000),
            2000: ("SLDWORKS.exe", 500),
            3000: ("chrome.exe", 500),
            3001: ("notepad.exe", 500),
            4000: ("flexnet_helper.exe", 500),
        }
        fake_windows = [
            # 1) 真实阻塞：SLDWORKS.exe 所属 #32770 激活对话框 -> 命中
            {
                "hwnd": 101,
                "pid": 1000,
                "class_name": "#32770",
                "title": "SOLIDWORKS 产品激活",
                "style": WS_CAPTION | WS_POPUP,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            # 2) 真实阻塞：swlmwiz.exe 子进程 #32770 许可证对话框 -> 命中
            {
                "hwnd": 102,
                "pid": 1001,
                "class_name": "#32770",
                "title": "SOLIDWORKS License Activation",
                "style": WS_CAPTION | WS_POPUP,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            # 3) 真实阻塞：SLDWORKS 子进程非 #32770 登录弹窗 -> 命中关键词
            {
                "hwnd": 103,
                "pid": 1002,
                "class_name": "HwndWrapper[3dx]",
                "title": "3DEXPERIENCE Sign In",
                "style": WS_CAPTION,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            # 4) 真实阻塞：外部进程 #32770 标题命中 SOLIDWORKS 错误 -> 命中
            {
                "hwnd": 104,
                "pid": 4000,
                "class_name": "#32770",
                "title": "SOLIDWORKS 错误",
                "style": WS_CAPTION | WS_POPUP,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            # 5) 严禁误杀：无标题 #32770 窗口
            {
                "hwnd": 201,
                "pid": 1000,
                "class_name": "#32770",
                "title": "   ",
                "style": WS_CAPTION | WS_POPUP,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            # 6) 严禁误杀：无 WS_CAPTION 的纯 Splash 启动画面
            {
                "hwnd": 202,
                "pid": 1000,
                "class_name": "#32770",
                "title": "SOLIDWORKS 2026",
                "style": WS_POPUP,
                "visible": True,
                "enabled": True,
                "has_caption": False,
            },
            # 7) 严禁误杀：显式 Splash 类名
            {
                "hwnd": 203,
                "pid": 1000,
                "class_name": "SolidWorksSplashWnd",
                "title": "SOLIDWORKS 2026 Trial",
                "style": WS_CAPTION,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            # 8) 严禁误杀：SolidWorks MFC 主框架窗口 (Afx:)，即使文档名含 Trial/License
            {
                "hwnd": 204,
                "pid": 1000,
                "class_name": "Afx:00007FF612340000:8:00010003:00000000:00000000",
                "title": "SOLIDWORKS 2026 SP4.1 - [License_Trial.SLDPRT]",
                "style": WS_CAPTION,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            # 9) 严禁误杀：不可见或禁用窗口
            {
                "hwnd": 205,
                "pid": 1000,
                "class_name": "#32770",
                "title": "产品激活",
                "style": WS_CAPTION,
                "visible": False,
                "enabled": True,
                "has_caption": True,
            },
            {
                "hwnd": 206,
                "pid": 1000,
                "class_name": "#32770",
                "title": "产品激活",
                "style": WS_CAPTION,
                "visible": True,
                "enabled": False,
                "has_caption": True,
            },
            # 10) 严禁误杀：浏览器 / 记事本等常规桌面应用窗口
            {
                "hwnd": 207,
                "pid": 3000,
                "class_name": "Chrome_WidgetWin_1",
                "title": "Sign In - GitHub - Google Chrome",
                "style": WS_CAPTION,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            {
                "hwnd": 208,
                "pid": 3001,
                "class_name": "Notepad",
                "title": "License.txt - 记事本",
                "style": WS_CAPTION,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            # 11) 另一未选中实例 PID=2000 的普通 #32770 对话框（供 target_pids 范围检验）
            {
                "hwnd": 105,
                "pid": 2000,
                "class_name": "#32770",
                "title": "SOLIDWORKS 提示",
                "style": WS_CAPTION | WS_POPUP,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
        ]

        with mock.patch.object(sw_process.os, "name", "nt"), \
             mock.patch.object(sw_process, "_snapshot_process_table", return_value=fake_procs), \
             mock.patch.object(sw_process, "_enumerate_top_level_windows", return_value=fake_windows):
            all_hits = sw_process.detect_blocking_modal_dialogs()
            self.assertEqual([h["hwnd"] for h in all_hits], [101, 102, 103, 104, 105])
            for h in all_hits:
                self.assertEqual(set(h.keys()), {"pid", "process_name", "hwnd", "class_name", "title", "reason"})
            self.assertEqual(all_hits[0]["process_name"], "SLDWORKS.exe")
            self.assertIn("sw_modal_dialog", all_hits[0]["reason"])
            self.assertEqual(all_hits[1]["process_name"], "swlmwiz.exe")
            self.assertIn("blocking_keyword_dialog", all_hits[2]["reason"])

            # 指定 target_pids={1000} 时不误抓 PID=2000 的普通弹窗 (105)
            scoped_hits = sw_process.detect_blocking_modal_dialogs(target_pids={1000})
            self.assertEqual([h["hwnd"] for h in scoped_hits], [101, 102, 103, 104])

    def test_b0_cold_launch_fast_fails_on_persisting_activation_modal_dialog(self):
        import threading
        import time
        import scripts.sw_connect as sw_connect
        import server as sw_server

        class _SameThreadWorker:
            def __init__(self):
                self._thread = threading.current_thread()

            def execute(self, fn):
                return fn()

        dispatch_release = threading.Event()

        def _hanging_dispatch(_prog_id):
            # 模拟 Windows COM SCM 120s+ 阻塞；测试结束时立即释放防止线程残留
            dispatch_release.wait(timeout=10.0)
            return mock.MagicMock()

        activation_dialog = {
            "pid": 43210,
            "process_name": "swlmwiz.exe",
            "hwnd": 987654,
            "class_name": "#32770",
            "title": "SOLIDWORKS 产品激活",
            "reason": "sw_modal_dialog+keyword:产品激活",
        }

        class _NullLaunchGuard:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        try:
            t0 = time.monotonic()
            with mock.patch.object(sw_connect, "get_sta_worker", return_value=_SameThreadWorker()), \
                 mock.patch.object(sw_connect, "ensure_solidworks_installed"), \
                 mock.patch.object(sw_connect, "init_orphan_guard"), \
                 mock.patch.object(sw_connect, "_LaunchGuard", _NullLaunchGuard), \
                 mock.patch.object(sw_connect, "solidworks_processes", return_value={}), \
                 mock.patch.object(sw_connect, "list_solidworks_instances", return_value=[]), \
                 mock.patch.object(sw_connect, "_get_active_object", side_effect=RuntimeError("no active instance")), \
                 mock.patch.object(sw_connect, "detect_blocking_modal_dialogs", return_value=[activation_dialog]), \
                 mock.patch.object(sw_connect.win32com_client, "Dispatch", side_effect=_hanging_dispatch):
                with self.assertRaises(sw_connect.SolidWorksConnectionError) as ctx_err:
                    sw_connect.connect_solidworks(
                        allow_launch=True,
                        wait_seconds=30,
                        modal_fast_fail_grace_s=0.05,
                    )
            elapsed = time.monotonic() - t0
        finally:
            dispatch_release.set()

        exc = ctx_err.exception
        self.assertEqual(exc.code, "SW_BLOCKING_MODAL_DIALOG")
        self.assertEqual(exc.stage, "launch")
        # 毫秒级快败，绝不进入 30s / 140s 盲等
        self.assertLess(elapsed, 1.5)
        msg = str(exc)
        self.assertIn("SOLIDWORKS 产品激活", msg)
        self.assertIn("#32770", msg)
        self.assertIn("43210", msg)
        self.assertIn("手动", msg)
        self.assertEqual(exc.diagnostics["title"], "SOLIDWORKS 产品激活")
        self.assertEqual(exc.diagnostics["class_name"], "#32770")
        self.assertEqual(exc.diagnostics["pid"], 43210)
        self.assertGreaterEqual(exc.diagnostics["waited_seconds"], 0.04)
        self.assertGreaterEqual(exc.diagnostics["persisted_seconds"], 0.05)

        # 验证 server._tool_error 输出结构化 blocked 诊断载荷
        err_payload = json.loads(sw_server._tool_error(exc, sw_server.ResponseFormat.JSON))
        self.assertEqual(err_payload["status"], "blocked")
        self.assertEqual(err_payload["error_code"], "SW_BLOCKING_MODAL_DIALOG")
        self.assertEqual(err_payload["diagnostics"]["pid"], 43210)
        self.assertEqual(err_payload["diagnostics"]["class_name"], "#32770")

        # 验证环境变量 DSH_SW_MODAL_FAST_FAIL_GRACE_S 覆盖解析
        with mock.patch.dict(os.environ, {"DSH_SW_MODAL_FAST_FAIL_GRACE_S": "0.12"}):
            self.assertAlmostEqual(sw_connect._resolve_modal_fast_fail_grace_s(None), 0.12)

    def test_b0_splash_and_transient_modal_never_false_fail_and_com_succeeds(self):
        import threading
        import time
        import scripts.sw_connect as sw_connect
        import scripts.sw_process as sw_process

        class _SameThreadWorker:
            def __init__(self):
                self._thread = threading.current_thread()

            def execute(self, fn):
                return fn()

        class _NullLaunchGuard:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        fake_sw = mock.MagicMock()
        fake_sw.GetProcessID.return_value = 5150
        fake_sw.RevisionNumber.return_value = "34.4.1"
        fake_sw.ActiveDoc = None

        # 子场景 A：仅存在无标题/无 WS_CAPTION 的正常 Splash 画面，COM 在 0.06s 后就绪（> 0.03s 阈值）-> 绝不误杀
        splash_only_windows = [
            {
                "hwnd": 501,
                "pid": 5150,
                "class_name": "#32770",
                "title": "",
                "style": sw_process._WS_CAPTION,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
            {
                "hwnd": 502,
                "pid": 5150,
                "class_name": "#32770",
                "title": "SOLIDWORKS 2026",
                "style": 0x80000000,
                "visible": True,
                "enabled": True,
                "has_caption": False,
            },
            {
                "hwnd": 503,
                "pid": 5150,
                "class_name": "Afx:00007FF600000000:8:00010003:00000000:00000000",
                "title": "SOLIDWORKS 2026 SP4.1",
                "style": sw_process._WS_CAPTION,
                "visible": True,
                "enabled": True,
                "has_caption": True,
            },
        ]

        def _slow_ok_dispatch(_prog_id):
            time.sleep(0.06)
            return fake_sw

        orig_guard_flag = sw_connect._GUARD_RECOVERED_ONCE
        try:
            sw_connect._GUARD_RECOVERED_ONCE = True
            with mock.patch.object(sw_connect, "get_sta_worker", return_value=_SameThreadWorker()), \
                 mock.patch.object(sw_connect, "ensure_solidworks_installed"), \
                 mock.patch.object(sw_connect, "init_orphan_guard"), \
                 mock.patch.object(sw_connect, "_LaunchGuard", _NullLaunchGuard), \
                 mock.patch.object(sw_connect, "solidworks_processes", return_value={}), \
                 mock.patch.object(sw_connect, "list_solidworks_instances", return_value=[]), \
                 mock.patch.object(sw_connect, "_get_active_object", side_effect=RuntimeError("not ready")), \
                 mock.patch.object(sw_connect, "_get_process_create_time", return_value=12345.0), \
                 mock.patch.object(sw_process.os, "name", "nt"), \
                 mock.patch.object(sw_process, "_snapshot_process_table", return_value={5150: ("SLDWORKS.exe", 1)}), \
                 mock.patch.object(sw_process, "_enumerate_top_level_windows", return_value=splash_only_windows), \
                 mock.patch.object(sw_connect, "detect_blocking_modal_dialogs", side_effect=sw_process.detect_blocking_modal_dialogs), \
                 mock.patch.object(sw_connect.win32com_client, "Dispatch", side_effect=_slow_ok_dispatch):
                sw_out, _ = sw_connect.connect_solidworks(
                    allow_launch=True,
                    wait_seconds=3,
                    modal_fast_fail_grace_s=0.03,
                )
            self.assertIs(sw_out, fake_sw)

            # 子场景 B：一闪而过的瞬态 #32770 弹窗（仅存在前 0.02s < 0.15s 阈值）-> 绝不误杀，COM 正常连接
            t_start = time.monotonic()
            transient_dlg = {
                "pid": 5150,
                "process_name": "SLDWORKS.exe",
                "hwnd": 777,
                "class_name": "#32770",
                "title": "SOLIDWORKS 初始化提示",
                "reason": "sw_modal_dialog",
            }

            def _transient_detect(target_pids=None):
                return [transient_dlg] if (time.monotonic() - t_start) < 0.025 else []

            def _dispatch_after_transient(_prog_id):
                time.sleep(0.08)
                return fake_sw

            with mock.patch.object(sw_connect, "get_sta_worker", return_value=_SameThreadWorker()), \
                 mock.patch.object(sw_connect, "ensure_solidworks_installed"), \
                 mock.patch.object(sw_connect, "init_orphan_guard"), \
                 mock.patch.object(sw_connect, "_LaunchGuard", _NullLaunchGuard), \
                 mock.patch.object(sw_connect, "solidworks_processes", return_value={}), \
                 mock.patch.object(sw_connect, "list_solidworks_instances", return_value=[]), \
                 mock.patch.object(sw_connect, "_get_active_object", side_effect=RuntimeError("not ready")), \
                 mock.patch.object(sw_connect, "_get_process_create_time", return_value=12345.0), \
                 mock.patch.object(sw_connect, "detect_blocking_modal_dialogs", side_effect=_transient_detect), \
                 mock.patch.object(sw_connect.win32com_client, "Dispatch", side_effect=_dispatch_after_transient):
                sw_out2, _ = sw_connect.connect_solidworks(
                    allow_launch=True,
                    wait_seconds=3,
                    modal_fast_fail_grace_s=0.15,
                )
            self.assertIs(sw_out2, fake_sw)

            # 子场景 C：Dispatch 返回后 _wait_until_ready 期间遇持久弹窗快败，且绝不误调 ExitApp 杀掉弹窗
            busy_sw = mock.MagicMock()
            busy_sw.GetProcessID.return_value = 6160
            busy_sw.RevisionNumber.side_effect = RuntimeError("RPC_E_CALL_REJECTED")
            with mock.patch.object(sw_connect, "get_sta_worker", return_value=_SameThreadWorker()), \
                 mock.patch.object(sw_connect, "ensure_solidworks_installed"), \
                 mock.patch.object(sw_connect, "init_orphan_guard"), \
                 mock.patch.object(sw_connect, "_LaunchGuard", _NullLaunchGuard), \
                 mock.patch.object(sw_connect, "solidworks_processes", return_value={}), \
                 mock.patch.object(sw_connect, "list_solidworks_instances", return_value=[]), \
                 mock.patch.object(sw_connect, "_get_active_object", side_effect=RuntimeError("not ready")), \
                 mock.patch.object(sw_connect, "detect_blocking_modal_dialogs", return_value=[transient_dlg]), \
                 mock.patch.object(sw_connect, "close_owned_solidworks") as m_close_owned, \
                 mock.patch.object(sw_connect.win32com_client, "Dispatch", return_value=busy_sw):
                with self.assertRaises(sw_connect.SolidWorksConnectionError) as ctx_ready:
                    sw_connect.connect_solidworks(
                        allow_launch=True,
                        wait_seconds=10,
                        modal_fast_fail_grace_s=0.04,
                    )
            self.assertEqual(ctx_ready.exception.code, "SW_BLOCKING_MODAL_DIALOG")
            m_close_owned.assert_not_called()
        finally:
            sw_connect._GUARD_RECOVERED_ONCE = orig_guard_flag

    def test_b0_no_modal_dialog_preserves_sw_launch_failed_path(self):
        import threading
        import scripts.sw_connect as sw_connect

        class _SameThreadWorker:
            def __init__(self):
                self._thread = threading.current_thread()

            def execute(self, fn):
                return fn()

        class _NullLaunchGuard:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        with mock.patch.object(sw_connect, "get_sta_worker", return_value=_SameThreadWorker()), \
             mock.patch.object(sw_connect, "ensure_solidworks_installed"), \
             mock.patch.object(sw_connect, "init_orphan_guard"), \
             mock.patch.object(sw_connect, "_LaunchGuard", _NullLaunchGuard), \
             mock.patch.object(sw_connect, "solidworks_processes", return_value={}), \
             mock.patch.object(sw_connect, "list_solidworks_instances", return_value=[]), \
             mock.patch.object(sw_connect, "_get_active_object", side_effect=RuntimeError("not running")), \
             mock.patch.object(sw_connect, "detect_blocking_modal_dialogs", return_value=[]), \
             mock.patch.object(sw_connect.win32com_client, "Dispatch", side_effect=RuntimeError("REGDB_E_CLASSNOTREG")):
            with self.assertRaises(sw_connect.SolidWorksConnectionError) as ctx_fail:
                sw_connect.connect_solidworks(
                    allow_launch=True,
                    wait_seconds=5,
                    modal_fast_fail_grace_s=0.05,
                )

        self.assertEqual(ctx_fail.exception.code, "SW_LAUNCH_FAILED")
        self.assertEqual(ctx_fail.exception.stage, "launch")
        self.assertIn("REGDB_E_CLASSNOTREG", str(ctx_fail.exception))


class TestB5ModalDispatchP17Fixes(unittest.TestCase):
    """验证 v0.8.2 B-5B-2 / P1-7：封送流交接竞态、反封送异常重抛与 OpenDesktop 句柄释放。"""

    def test_p1_7_dispatch_abort_skips_marshal_or_releases_in_flight_stream(self):
        import threading
        import scripts.sw_connect as sw_connect

        fake_iid = object()

        class _FakeDispatchObj:
            def __init__(self):
                self._oleobj_ = object()

        class _BlockingTracker:
            def __init__(self, trigger_event=None, error_code="SW_BLOCKING_MODAL_DIALOG"):
                self.grace_seconds = 0.02
                self._trigger_event = trigger_event
                self._error_code = error_code

            def check(self, target_pids=None):
                if self._trigger_event is not None:
                    self._trigger_event.wait(timeout=2.0)
                raise sw_connect.SolidWorksConnectionError(
                    self._error_code, "launch", "blocking modal detected"
                )

        # 子场景 A：主线程已 abort 后守护线程才完成 Dispatch -> 严禁调用封送函数
        dispatch_entered_a = threading.Event()
        dispatch_release_a = threading.Event()
        events_a = []
        fake_pythoncom_a = mock.MagicMock()
        fake_pythoncom_a.IID_IDispatch = fake_iid
        fake_pythoncom_a.CoInitialize.side_effect = lambda: events_a.append("co_init")
        fake_pythoncom_a.CoUninitialize.side_effect = lambda: events_a.append("co_uninit")
        fake_pythoncom_a.CoMarshalInterThreadInterfaceInStream.side_effect = (
            lambda *_a: (events_a.append("marshal"), object())[1]
        )
        fake_pythoncom_a.CoGetInterfaceAndReleaseStream.side_effect = (
            lambda *_a: (events_a.append("release_stream"), object())[1]
        )

        def _dispatch_a(_prog_id):
            dispatch_entered_a.set()
            dispatch_release_a.wait(timeout=2.0)
            return _FakeDispatchObj()

        with mock.patch.object(sw_connect.os, "name", "nt"), \
             mock.patch.object(sw_connect, "_is_default_desktop", return_value=True), \
             mock.patch.object(sw_connect, "pythoncom", fake_pythoncom_a), \
             mock.patch.object(sw_connect.win32com_client, "Dispatch", side_effect=_dispatch_a):
            with self.assertRaises(sw_connect.SolidWorksConnectionError):
                sw_connect._dispatch_with_modal_guard(
                    "SldWorks.Application", _BlockingTracker(trigger_event=dispatch_entered_a)
                )
            dispatch_release_a.set()
            for t in threading.enumerate():
                if t.name == "DSH-SolidWorks-DispatchGuard":
                    t.join(timeout=2.0)

        fake_pythoncom_a.CoMarshalInterThreadInterfaceInStream.assert_not_called()
        fake_pythoncom_a.CoGetInterfaceAndReleaseStream.assert_not_called()
        self.assertIn("co_uninit", events_a)

        # 子场景 B：封送在途期间主线程置 abort -> 守护线程必须在 CoUninitialize 前主动释放流
        marshal_entered_b = threading.Event()
        marshal_release_b = threading.Event()
        fake_stream_b = object()
        events_b = []
        fake_pythoncom_b = mock.MagicMock()
        fake_pythoncom_b.IID_IDispatch = fake_iid
        fake_pythoncom_b.CoInitialize.side_effect = lambda: events_b.append("co_init")
        fake_pythoncom_b.CoUninitialize.side_effect = lambda: events_b.append("co_uninit")

        def _marshal_b(iid, oleobj):
            events_b.append("marshal_start")
            marshal_entered_b.set()
            marshal_release_b.wait(timeout=2.0)
            events_b.append("marshal_end")
            return fake_stream_b

        fake_pythoncom_b.CoMarshalInterThreadInterfaceInStream.side_effect = _marshal_b
        fake_pythoncom_b.CoGetInterfaceAndReleaseStream.side_effect = (
            lambda s, iid: (events_b.append(("release_stream", s, iid)), object())[1]
        )

        with mock.patch.object(sw_connect.os, "name", "nt"), \
             mock.patch.object(sw_connect, "_is_default_desktop", return_value=True), \
             mock.patch.object(sw_connect, "pythoncom", fake_pythoncom_b), \
             mock.patch.object(sw_connect.win32com_client, "Dispatch", return_value=_FakeDispatchObj()):
            with self.assertRaises(sw_connect.SolidWorksConnectionError):
                sw_connect._dispatch_with_modal_guard(
                    "SldWorks.Application", _BlockingTracker(trigger_event=marshal_entered_b)
                )
            marshal_release_b.set()
            for t in threading.enumerate():
                if t.name == "DSH-SolidWorks-DispatchGuard":
                    t.join(timeout=2.0)

        fake_pythoncom_b.CoGetInterfaceAndReleaseStream.assert_called_once_with(fake_stream_b, fake_iid)
        release_idx = next(i for i, e in enumerate(events_b) if isinstance(e, tuple) and e[0] == "release_stream")
        uninit_idx = events_b.index("co_uninit")
        self.assertLess(release_idx, uninit_idx)

        # 子场景 C：流已写入 state["stream"] 后主线程放弃等待 -> 主线程单方释放恰好一次
        tracker_entered_c = threading.Event()
        marshal_done_c = threading.Event()
        fake_stream_c = object()
        fake_pythoncom_c = mock.MagicMock()
        fake_pythoncom_c.IID_IDispatch = fake_iid
        fake_pythoncom_c.CoMarshalInterThreadInterfaceInStream.side_effect = lambda *_a: fake_stream_c
        fake_pythoncom_c.CoUninitialize.side_effect = lambda: marshal_done_c.set()

        class _WaitAfterEnterTracker:
            grace_seconds = 0.02

            def check(self, target_pids=None):
                tracker_entered_c.set()
                marshal_done_c.wait(timeout=2.0)
                raise sw_connect.SolidWorksConnectionError(
                    "SW_BLOCKING_MODAL_DIALOG", "launch", "blocking modal detected"
                )

        def _dispatch_c(_prog_id):
            tracker_entered_c.wait(timeout=2.0)
            return _FakeDispatchObj()

        with mock.patch.object(sw_connect.os, "name", "nt"), \
             mock.patch.object(sw_connect, "_is_default_desktop", return_value=True), \
             mock.patch.object(sw_connect, "pythoncom", fake_pythoncom_c), \
             mock.patch.object(sw_connect.win32com_client, "Dispatch", side_effect=_dispatch_c):
            with self.assertRaises(sw_connect.SolidWorksConnectionError):
                sw_connect._dispatch_with_modal_guard(
                    "SldWorks.Application", _WaitAfterEnterTracker()
                )
            for t in threading.enumerate():
                if t.name == "DSH-SolidWorks-DispatchGuard":
                    t.join(timeout=2.0)

        fake_pythoncom_c.CoGetInterfaceAndReleaseStream.assert_called_once_with(fake_stream_c, fake_iid)

    def test_p1_7_unmarshal_dispatch_failure_reraises_when_raw_obj_is_none(self):
        import scripts.sw_connect as sw_connect

        fake_stream = object()
        fake_disp = object()
        fake_iid = object()
        fake_pythoncom = mock.MagicMock()
        fake_pythoncom.IID_IDispatch = fake_iid
        fake_pythoncom.CoGetInterfaceAndReleaseStream.return_value = fake_disp

        # raw_obj is None 且 Dispatch(disp) 抛错 -> 必须重抛，严禁返回 None
        with mock.patch.object(sw_connect, "pythoncom", fake_pythoncom), \
             mock.patch.object(sw_connect.win32com_client, "Dispatch", side_effect=RuntimeError("wrap failed")):
            with self.assertRaisesRegex(RuntimeError, "wrap failed"):
                sw_connect._unmarshal_or_return_com_object(None, fake_stream)

        # raw_obj is None 且 CoGetInterfaceAndReleaseStream 本身抛错 -> 必须重抛，严禁返回 None
        fake_pythoncom.CoGetInterfaceAndReleaseStream.side_effect = RuntimeError("unmarshal failed")
        with mock.patch.object(sw_connect, "pythoncom", fake_pythoncom):
            with self.assertRaisesRegex(RuntimeError, "unmarshal failed"):
                sw_connect._unmarshal_or_return_com_object(None, fake_stream)

        # raw_obj 非 None 时保留降级返回 raw_obj 行为
        fallback_obj = object()
        fake_pythoncom.CoGetInterfaceAndReleaseStream.side_effect = None
        fake_pythoncom.CoGetInterfaceAndReleaseStream.return_value = fake_disp
        with mock.patch.object(sw_connect, "pythoncom", fake_pythoncom), \
             mock.patch.object(sw_connect.win32com_client, "Dispatch", side_effect=RuntimeError("wrap failed")):
            self.assertIs(sw_connect._unmarshal_or_return_com_object(fallback_obj, fake_stream), fallback_obj)

    def test_p1_7_open_desktop_always_calls_close_desktop_normal_and_error(self):
        import ctypes
        import types
        import scripts.sw_connect as sw_connect

        fake_sw = mock.MagicMock()
        fake_win32con = types.SimpleNamespace(MAXIMUM_ALLOWED=0x02000000)

        for raise_in_set_desktop in (False, True):
            hdesk = mock.MagicMock()
            hdesk.__int__ = mock.Mock(return_value=1234)
            fake_win32service = types.SimpleNamespace(OpenDesktop=mock.MagicMock(return_value=hdesk))
            fake_user32 = mock.MagicMock()
            if raise_in_set_desktop:
                fake_user32.SetThreadDesktop.side_effect = RuntimeError("desktop denied")
            fake_windll = types.SimpleNamespace(user32=fake_user32)

            with mock.patch.object(sw_connect.os, "name", "nt"), \
                 mock.patch.object(sw_connect, "_is_default_desktop", return_value=False), \
                 mock.patch.object(sw_connect, "pythoncom", None), \
                 mock.patch.dict(sys.modules, {"win32con": fake_win32con, "win32service": fake_win32service}), \
                 mock.patch.object(ctypes, "windll", fake_windll), \
                 mock.patch.object(sw_connect.win32com_client, "Dispatch", return_value=fake_sw):
                res = sw_connect._dispatch_with_modal_guard("SldWorks.Application", None)

            self.assertIs(res, fake_sw)
            fake_win32service.OpenDesktop.assert_called_once()
            fake_user32.SetThreadDesktop.assert_called_once_with(1234)
            hdesk.CloseDesktop.assert_called_once()

        # 裸整数句柄场景（无 PyHDESK.CloseDesktop 方法）：回退至 win32service.CloseDesktop
        fake_close_fn = mock.MagicMock()
        fake_win32service_int = types.SimpleNamespace(
            OpenDesktop=mock.MagicMock(return_value=4321),
            CloseDesktop=fake_close_fn,
        )
        fake_user32_int = mock.MagicMock()
        fake_user32_int.SetThreadDesktop.side_effect = RuntimeError("boom")
        with mock.patch.object(sw_connect.os, "name", "nt"), \
             mock.patch.object(sw_connect, "_is_default_desktop", return_value=False), \
             mock.patch.object(sw_connect, "pythoncom", None), \
             mock.patch.dict(sys.modules, {"win32con": fake_win32con, "win32service": fake_win32service_int}), \
             mock.patch.object(ctypes, "windll", types.SimpleNamespace(user32=fake_user32_int)), \
             mock.patch.object(sw_connect.win32com_client, "Dispatch", return_value=fake_sw):
            res2 = sw_connect._dispatch_with_modal_guard("SldWorks.Application", None)

        self.assertIs(res2, fake_sw)
        fake_close_fn.assert_called_once_with(4321)

        # 裸整数句柄且 win32service 无 CloseDesktop（真实 pywin32 特性）：回退至 user32.CloseDesktop
        fake_win32service_no_close = types.SimpleNamespace(OpenDesktop=mock.MagicMock(return_value=5678))
        fake_dll = mock.MagicMock()
        fake_user32_fallback = mock.MagicMock()
        fake_user32_fallback.SetThreadDesktop.side_effect = RuntimeError("boom")
        with mock.patch.object(sw_connect.os, "name", "nt"), \
             mock.patch.object(sw_connect, "_is_default_desktop", return_value=False), \
             mock.patch.object(sw_connect, "pythoncom", None), \
             mock.patch.dict(sys.modules, {"win32con": fake_win32con, "win32service": fake_win32service_no_close}), \
             mock.patch.object(ctypes, "windll", types.SimpleNamespace(user32=fake_user32_fallback)), \
             mock.patch.object(ctypes, "WinDLL", return_value=fake_dll), \
             mock.patch.object(sw_connect.win32com_client, "Dispatch", return_value=fake_sw):
            res3 = sw_connect._dispatch_with_modal_guard("SldWorks.Application", None)

        self.assertIs(res3, fake_sw)
        fake_dll.CloseDesktop.assert_called_once_with(5678)


if __name__ == "__main__":
    unittest.main()

"""oracle/ 离线契约与性能测试套件（零 Mock、真实数值与硬延迟门禁）。"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent


def _resolve_oracle_python() -> Path | None:
    """当宿主测试运行器使用不含 oracle 依赖的轻量 venv 时，相对探测隔离 .venv-dsh-sw。"""
    env_py = os.environ.get("DSH_SW_ORACLE_PYTHON")
    if env_py:
        p = Path(env_py)
        if p.is_file():
            return p
    for base in (REPO_ROOT, REPO_ROOT.parent):
        for rel in (
            Path(".venv-dsh-sw") / "Scripts" / "python.exe",
            Path(".venv-dsh-sw") / "bin" / "python",
        ):
            cand = base / rel
            if cand.is_file():
                return cand
    return None


def _ensure_oracle_deps_or_reexec() -> None:
    if os.environ.get("DSH_ORACLE_TEST_REEXEC") == "1":
        return
    try:
        import numpy  # noqa: F401
        import PIL  # noqa: F401
        import pymupdf  # noqa: F401
        import scipy  # noqa: F401
        import shapely  # noqa: F401
        import trimesh  # noqa: F401
        return
    except ImportError:
        oracle_py = _resolve_oracle_python()
        if oracle_py is None or oracle_py.resolve() == Path(sys.executable).resolve():
            raise
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["DSH_ORACLE_TEST_REEXEC"] = "1"
        proc = subprocess.run(
            [str(oracle_py), "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
            env=env,
            cwd=str(REPO_ROOT),
        )
        raise SystemExit(proc.returncode)


_ensure_oracle_deps_or_reexec()

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np
from PIL import Image, ImageDraw
import pymupdf
import trimesh

from oracle.mesh_oracle import (
    WARN_OPEN_MESH,
    check_assembly_pair,
    compute_mesh_metrics,
    evaluate_geometry_oracle,
)
from oracle.pdf_layout_oracle import audit_drawing_pdf, solve_annotation_layout
from oracle.som_overlay import render_som_collage


# =============================================================================
# 确定性参数化高面数 CAD 测试网格构造器（不依赖外部布尔库）
# =============================================================================
def _build_block_with_through_hole(
    width: float = 100.0,
    depth: float = 80.0,
    height: float = 30.0,
    hole_radius: float = 15.0,
    n_theta: int = 96,
    n_radial: int = 12,
    n_z: int = 24,
) -> trimesh.Trimesh:
    """构造 13,824 三角面严格水密带圆柱通孔矩形块体。"""
    thetas = np.linspace(0.0, 2.0 * np.pi, n_theta, endpoint=False)
    cos_t = np.cos(thetas)
    sin_t = np.sin(thetas)

    hx = width * 0.5
    hy = depth * 0.5
    safe_cos = np.where(np.abs(cos_t) > 1e-12, np.abs(cos_t), 1.0)
    safe_sin = np.where(np.abs(sin_t) > 1e-12, np.abs(sin_t), 1.0)
    tx = np.where(np.abs(cos_t) > 1e-12, hx / safe_cos, 1e12)
    ty = np.where(np.abs(sin_t) > 1e-12, hy / safe_sin, 1e12)
    r_outer = np.minimum(tx, ty)

    vertices: list[np.ndarray] = []
    faces: list[list[int]] = []

    def add_ring(r_arr: np.ndarray, z_val: float) -> int:
        start = len(vertices)
        pts = np.column_stack([r_arr * cos_t, r_arr * sin_t, np.full(n_theta, z_val)])
        vertices.extend(pts)
        return start

    def stitch_rings(r0: int, r1: int, flip: bool = False) -> None:
        for i in range(n_theta):
            ni = (i + 1) % n_theta
            a0, a1, b0, b1 = r0 + i, r0 + ni, r1 + i, r1 + ni
            if not flip:
                faces.append([a0, a1, b1])
                faces.append([a0, b1, b0])
            else:
                faces.append([a0, b1, a1])
                faces.append([a0, b0, b1])

    s_vals = np.linspace(0.0, 1.0, n_radial + 1)
    top_rings = [add_ring(hole_radius * (1.0 - s) + r_outer * s, height) for s in s_vals]
    bot_rings = [add_ring(hole_radius * (1.0 - s) + r_outer * s, 0.0) for s in s_vals]

    for k in range(n_radial):
        stitch_rings(top_rings[k], top_rings[k + 1], flip=True)
        stitch_rings(bot_rings[k], bot_rings[k + 1], flip=False)

    z_vals = np.linspace(0.0, height, n_z + 1)
    outer_rings = [bot_rings[-1]]
    inner_rings = [bot_rings[0]]
    for z in z_vals[1:-1]:
        outer_rings.append(add_ring(r_outer, float(z)))
        inner_rings.append(add_ring(np.full(n_theta, hole_radius), float(z)))
    outer_rings.append(top_rings[-1])
    inner_rings.append(top_rings[0])

    for k in range(n_z):
        stitch_rings(outer_rings[k], outer_rings[k + 1], flip=False)
        stitch_rings(inner_rings[k], inner_rings[k + 1], flip=True)

    mesh = trimesh.Trimesh(
        vertices=np.asarray(vertices, dtype=np.float64),
        faces=np.asarray(faces, dtype=np.int64),
        process=True,
    )
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def _build_collapsed_wall_part(
    width: float = 100.0,
    depth: float = 80.0,
    nominal_height: float = 30.0,
    collapsed_min_thickness: float = 0.35,
    n_x: int = 48,
    n_y: int = 40,
) -> trimesh.Trimesh:
    """构造 8,032 面局部壁厚坍缩畸形件（模拟 R3-2 压扁件，中心壁厚 0.35 mm）。"""
    xs = np.linspace(-width * 0.5, width * 0.5, n_x + 1)
    ys = np.linspace(-depth * 0.5, depth * 0.5, n_y + 1)
    xx, yy = np.meshgrid(xs, ys, indexing="ij")

    r2 = (xx / 18.0) ** 2 + (yy / 14.0) ** 2
    base_half_t = 4.0
    min_half_t = collapsed_min_thickness * 0.5
    half_t = base_half_t - (base_half_t - min_half_t) * np.exp(-r2)

    z_top = nominal_height * 0.5 + half_t
    z_bot = nominal_height * 0.5 - half_t

    nx1, ny1 = n_x + 1, n_y + 1
    top_v = np.column_stack([xx.ravel(), yy.ravel(), z_top.ravel()])
    bot_v = np.column_stack([xx.ravel(), yy.ravel(), z_bot.ravel()])
    vertices = np.vstack([top_v, bot_v])
    offset = nx1 * ny1

    def vid(i: int, j: int, is_bot: bool = False) -> int:
        return (offset if is_bot else 0) + i * ny1 + j

    faces: list[list[int]] = []
    for i in range(n_x):
        for j in range(n_y):
            t00, t10, t11, t01 = vid(i, j), vid(i + 1, j), vid(i + 1, j + 1), vid(i, j + 1)
            faces.append([t00, t10, t11])
            faces.append([t00, t11, t01])
            b00, b10, b11, b01 = (
                vid(i, j, True),
                vid(i + 1, j, True),
                vid(i + 1, j + 1, True),
                vid(i, j + 1, True),
            )
            faces.append([b00, b11, b10])
            faces.append([b00, b01, b11])

    for i in range(n_x):
        faces.append([vid(i, 0, True), vid(i + 1, 0, True), vid(i + 1, 0, False)])
        faces.append([vid(i, 0, True), vid(i + 1, 0, False), vid(i, 0, False)])
        faces.append([vid(i, n_y, True), vid(i + 1, n_y, False), vid(i + 1, n_y, True)])
        faces.append([vid(i, n_y, True), vid(i, n_y, False), vid(i + 1, n_y, False)])

    for j in range(n_y):
        faces.append([vid(0, j, True), vid(0, j + 1, False), vid(0, j + 1, True)])
        faces.append([vid(0, j, True), vid(0, j, False), vid(0, j + 1, False)])
        faces.append([vid(n_x, j, True), vid(n_x, j + 1, True), vid(n_x, j + 1, False)])
        faces.append([vid(n_x, j, True), vid(n_x, j + 1, False), vid(n_x, j, False)])

    mesh = trimesh.Trimesh(vertices=vertices, faces=np.asarray(faces, dtype=np.int64), process=True)
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def _build_open_shell(base_mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """移除顶面右侧面片，构造开放缺面破洞件。"""
    centroids = base_mesh.triangles_center
    z_max = float(np.max(centroids[:, 2]))
    mask_drop = (centroids[:, 2] >= z_max - 0.5) & (centroids[:, 0] > 10.0)
    keep = np.nonzero(~mask_drop)[0]
    return trimesh.Trimesh(
        vertices=base_mesh.vertices.copy(),
        faces=base_mesh.faces[keep].copy(),
        process=True,
    )


def _build_high_res_cylinder(
    radius: float = 25.0,
    height: float = 60.0,
    sections: int = 128,
    z_segments: int = 39,
) -> trimesh.Trimesh:
    """构造 10,240 面严格水密圆柱（两件装配合计 20,480 >= 20,000 面）。"""
    thetas = np.linspace(0.0, 2.0 * np.pi, sections, endpoint=False)
    cos_t = np.cos(thetas)
    sin_t = np.sin(thetas)
    z_vals = np.linspace(-height * 0.5, height * 0.5, z_segments + 1)

    vertices: list[np.ndarray] = []
    ring_starts: list[int] = []
    for z in z_vals:
        ring_starts.append(len(vertices))
        vertices.extend(np.column_stack([radius * cos_t, radius * sin_t, np.full(sections, z)]))

    bot_center = len(vertices)
    vertices.append(np.array([0.0, 0.0, -height * 0.5]))
    top_center = len(vertices)
    vertices.append(np.array([0.0, 0.0, height * 0.5]))

    faces: list[list[int]] = []
    for k in range(z_segments):
        r0 = ring_starts[k]
        r1 = ring_starts[k + 1]
        for i in range(sections):
            ni = (i + 1) % sections
            faces.append([r0 + i, r0 + ni, r1 + ni])
            faces.append([r0 + i, r1 + ni, r1 + i])

    r_bot = ring_starts[0]
    r_top = ring_starts[-1]
    for i in range(sections):
        ni = (i + 1) % sections
        faces.append([bot_center, r_bot + ni, r_bot + i])
        faces.append([top_center, r_top + i, r_top + ni])

    mesh = trimesh.Trimesh(
        vertices=np.asarray(vertices, dtype=np.float64),
        faces=np.asarray(faces, dtype=np.int64),
        process=True,
    )
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def _make_synthetic_cad_image(width: int = 1600, height: int = 1000) -> Image.Image:
    """合成无染色浅灰白底模拟 CAD 视口图像。"""
    y_grad = np.linspace(236, 250, height, dtype=np.uint8)[:, None, None]
    bg = np.repeat(np.repeat(y_grad, width, axis=1), 3, axis=2)
    img = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(img)
    draw.rectangle([380, 220, 1220, 780], fill=(195, 200, 208), outline=(55, 62, 72), width=3)
    draw.rectangle([500, 320, 920, 620], fill=(178, 184, 194), outline=(55, 62, 72), width=2)
    draw.ellipse([960, 410, 1140, 590], fill=(238, 240, 244), outline=(55, 62, 72), width=2)
    return img


def _create_mock_a3_drawing_pdf(pdf_path: Path, include_encoding_defect: bool = False) -> dict:
    """动态生成模拟 A3 工程图 PDF（2 处重叠尺寸 + 1 处压盖视图尺寸 + 1 处越界尺寸）。"""
    w_pt, h_pt = 1190.55, 841.89
    doc = pymupdf.open()
    page = doc.new_page(width=w_pt, height=h_pt)

    border_rect = (28.0, 28.0, w_pt - 28.0, h_pt - 28.0)
    tb_rect = (w_pt - 360.0, h_pt - 120.0, w_pt - 28.0, h_pt - 28.0)

    # 独立 shape 绘制外图框和标题栏，确保矢量结构清晰
    s_border = page.new_shape()
    s_border.draw_rect(pymupdf.Rect(*border_rect))
    s_border.finish(color=(0, 0, 0), width=1.6)
    s_border.commit()

    s_tb = page.new_shape()
    s_tb.draw_rect(pymupdf.Rect(*tb_rect))
    s_tb.finish(color=(0, 0, 0), width=1.2)
    s_tb.commit()

    page.insert_text((w_pt - 345, h_pt - 92), "PART: BRACKET-A3-TEST", fontsize=11, fontname="helv")
    page.insert_text((w_pt - 345, h_pt - 70), "SCALE: 1:1   UNIT: MM", fontsize=9.5, fontname="helv")
    page.insert_text((w_pt - 345, h_pt - 48), "MAT: 6061-T6  ISO 2768-mK", fontsize=9.5, fontname="helv")

    views = [
        ("FRONT VIEW", pymupdf.Rect(120, 120, 480, 360)),
        ("TOP VIEW", pymupdf.Rect(120, 450, 480, 690)),
        ("RIGHT VIEW", pymupdf.Rect(600, 120, 880, 360)),
        ("ISO VIEW", pymupdf.Rect(620, 450, 960, 660)),
    ]
    for vname, rect in views:
        sv = page.new_shape()
        sv.draw_rect(rect)
        inner = pymupdf.Rect(rect.x0 + 55, rect.y0 + 45, rect.x1 - 55, rect.y1 - 45)
        sv.draw_rect(inner)
        cx, cy = (rect.x0 + rect.x1) * 0.5, (rect.y0 + rect.y1) * 0.5
        sv.draw_circle(pymupdf.Point(cx, cy), 32)
        sv.finish(color=(0.1, 0.1, 0.1), width=1.0)
        sv.commit()
        page.insert_text((rect.x0, rect.y1 + 18), vname, fontsize=10, fontname="helv")

    normal_dims = [
        (290, 102, "100.00 +/-0.05"),
        (360, 80, "25.00"),
        (56, 210, "80.00"),
        (56, 265, "40.00"),
        (498, 175, "R8.0"),
        (498, 240, "2x M6 THRU"),
        (498, 305, "C2.0 x 45"),
        (260, 388, "DIA 30.00 H7"),
        (260, 434, "120.00"),
        (56, 520, "50.00"),
        (56, 600, "24.00"),
        (498, 510, "14.00"),
        (498, 590, "Ra 1.6"),
        (250, 725, "4x DIA 6.6"),
        (395, 725, "PITCH 64.00"),
        (710, 102, "30.00"),
        (710, 78, "12.00"),
        (900, 165, "8.00"),
        (900, 225, "18.50"),
        (900, 290, "FLATNESS 0.02"),
        (740, 388, "PERP 0.05 A"),
        (620, 698, "NOTES: 1. DEBURR EDGES"),
        (620, 718, "2. CLEAR ANODIZE"),
        (1000, 150, "DATUM A"),
    ]
    for x, y, txt in normal_dims:
        page.insert_text((x, y), txt, fontsize=10, fontname="helv")

    # 故意缺陷 #1 & #2：2 处尺寸-尺寸重叠
    page.insert_text((150, 102), "45.00 +/-0.1", fontsize=10, fontname="helv")
    page.insert_text((178, 105), "DIA 12.00", fontsize=10, fontname="helv")

    page.insert_text((612, 412), "16.00 +/-0.05", fontsize=10, fontname="helv")
    page.insert_text((642, 415), "C1.5 CHAMFER", fontsize=10, fontname="helv")

    # 故意缺陷 #3：1 处压盖视图轮廓框的尺寸标注（直接压入 FRONT VIEW 框内）
    page.insert_text((240, 235), "VIEW_CLASH 55.00", fontsize=10, fontname="helv")

    # 故意缺陷 #4：1 处越出有效图框的尺寸标注（x < 28）
    page.insert_text((4, 150), "OUT_OF_BORDER 99.0", fontsize=10, fontname="helv")

    if include_encoding_defect:
        page.insert_text((1000, 210), "BAD_CJK ???", fontsize=10, fontname="helv")

    doc.save(str(pdf_path))
    doc.close()

    return {
        "border_rect": border_rect,
        "title_block_rect": tb_rect,
        "expected_dim_dim_pairs": {
            tuple(sorted(["45.00 +/-0.1", "DIA 12.00"])),
            tuple(sorted(["16.00 +/-0.05", "C1.5 CHAMFER"])),
        },
        "expected_dim_view_texts": {"VIEW_CLASH 55.00"},
        "expected_out_of_border_texts": {"OUT_OF_BORDER 99.0"},
    }


class TestMeshOracle(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.solid_hole = _build_block_with_through_hole()
        cls.collapsed_part = _build_collapsed_wall_part()
        cls.open_shell = _build_open_shell(cls.solid_hole)
        cls.cyl_a = _build_high_res_cylinder(radius=25.0, height=60.0, sections=128, z_segments=39)
        cls.cyl_interf = cls.cyl_a.copy()
        cls.cyl_interf.apply_translation([48.0, 0.0, 0.0])  # 2.0 mm 径向过盈
        cls.cyl_gap = cls.cyl_a.copy()
        cls.cyl_gap.apply_translation([50.5, 0.0, 0.0])  # 0.5 mm 径向间隙

    def test_01_closed_solid_through_hole_accuracy(self) -> None:
        analytic_vol = (100.0 * 80.0 - math.pi * 15.0 * 15.0) * 30.0
        res = evaluate_geometry_oracle(
            self.solid_hole,
            expected_spec={
                "require_watertight": True,
                "min_volume_mm3": analytic_vol * 0.98,
                "max_volume_mm3": analytic_vol * 1.02,
                "expected_bbox_mm": [100.0, 80.0, 30.0],
                "min_wall_thickness_mm": 20.0,
            },
        )
        m = res["metrics"]
        self.assertEqual(res["status"], "pass")
        self.assertEqual(res["body_kind"], "closed_solid")
        self.assertEqual(res["violations"], [])
        self.assertTrue(m["is_watertight"])
        self.assertGreaterEqual(m["triangle_count"], 10000)
        vol_err_pct = abs(m["volume_mm3"] - analytic_vol) / analytic_vol * 100.0
        self.assertLess(vol_err_pct, 1.0, f"Volume error {vol_err_pct:.4f}% >= 1.0%")
        wall_err = abs(m["min_wall_thickness_mm"] - 25.0)
        self.assertLess(wall_err, 0.5, f"Wall thickness error {wall_err:.4f} mm >= 0.5 mm")

    def test_02_collapsed_wall_r3_2_detected(self) -> None:
        res = evaluate_geometry_oracle(
            self.collapsed_part,
            expected_spec={
                "require_watertight": True,
                "min_volume_mm3": 180000.0,
                "min_wall_thickness_mm": 1.0,
            },
        )
        m = res["metrics"]
        self.assertEqual(res["status"], "fail")
        self.assertEqual(res["body_kind"], "closed_solid")
        self.assertIsNotNone(m["min_wall_thickness_mm"])
        self.assertLess(m["min_wall_thickness_mm"], 1.0)
        self.assertGreater(m["thin_wall_ratio"], 0.0)
        self.assertGreater(len(res["violations"]), 0)
        codes = {v["code"] for v in res["violations"]}
        self.assertIn("THIN_WALL_VIOLATION", codes)
        self.assertIn("VOLUME_BELOW_MIN", codes)

    def test_03_open_surface_routed_without_false_kill(self) -> None:
        res = evaluate_geometry_oracle(
            self.open_shell,
            expected_spec={
                "require_watertight": False,
                "expected_bbox_mm": [100.0, 80.0, 30.0],
            },
        )
        m = res["metrics"]
        self.assertEqual(res["body_kind"], "open_surface")
        self.assertEqual(res["status"], "warn")
        self.assertFalse(m["is_watertight"])
        self.assertGreater(m["boundary_edge_count"], 0)
        self.assertIn(WARN_OPEN_MESH, res["warnings"])
        self.assertEqual(res["violations"], [])

    def test_04_assembly_20k_interference_fast_and_accurate(self) -> None:
        # 预热 + 实测：单次 20k+ 三角面装配过盈检测必须严格 < 250 ms
        res = check_assembly_pair(self.cyl_a, self.cyl_interf, margin_mm=5.0)
        self.assertGreaterEqual(res["total_triangles"], 20000)
        self.assertTrue(res["interference_detected"])
        self.assertGreater(res["penetrating_sample_count"], 0)
        self.assertGreaterEqual(res["max_penetration_mm"], 1.5)
        self.assertLessEqual(res["max_penetration_mm"], 2.5)
        self.assertGreater(res["estimated_overlap_volume_mm3"], 0.0)
        self.assertLess(
            res["elapsed_ms"],
            250.0,
            f"20k assembly interference took {res['elapsed_ms']} ms (>= 250 ms budget)",
        )

    def test_05_assembly_20k_clearance_accurate(self) -> None:
        res = check_assembly_pair(self.cyl_a, self.cyl_gap, margin_mm=5.0)
        self.assertGreaterEqual(res["total_triangles"], 20000)
        self.assertFalse(res["interference_detected"])
        self.assertEqual(res["penetrating_sample_count"], 0)
        err = abs(res["min_clearance_mm"] - 0.5)
        self.assertLess(err, 0.05, f"Clearance error {err:.4f} mm >= 0.05 mm")

    def test_06_swcorehost_json_and_stl_contract_passthrough(self) -> None:
        # 1) 直接消费 SwCoreHost export_tessellation 单体格式 {vertices_mm, triangles}
        single_payload = {
            "vertices_mm": self.solid_hole.vertices.tolist(),
            "triangles": self.solid_hole.faces.tolist(),
        }
        m_single = compute_mesh_metrics(single_payload)
        self.assertEqual(m_single["body_kind"], "closed_solid")
        self.assertTrue(m_single["is_watertight"])

        # 2) 直接消费 SwCoreHost ExportDirectTessellation 完整信封 {ok, mode, bodies: [...]}
        envelope_payload = {
            "ok": True,
            "pid": 12345,
            "mode": "itessellation",
            "body_count": 1,
            "bodies": [
                {
                    "body_index": 0,
                    "body_name": "Boss-Extrude1",
                    "body_type": 0,
                    "vertex_count": len(self.solid_hole.vertices),
                    "triangle_count": len(self.solid_hole.faces),
                    "vertices_mm": self.solid_hole.vertices.tolist(),
                    "triangles": self.solid_hole.faces.tolist(),
                }
            ],
        }
        m_env = compute_mesh_metrics(envelope_payload)
        self.assertEqual(m_env["body_kind"], "closed_solid")
        self.assertAlmostEqual(m_env["volume_mm3"], m_single["volume_mm3"], places=2)

        # 3) 二进制 STL 文件加载直通
        with tempfile.TemporaryDirectory() as td:
            stl_path = Path(td) / "part.stl"
            self.solid_hole.export(str(stl_path), file_type="stl")
            m_stl = compute_mesh_metrics(stl_path)
            self.assertEqual(m_stl["body_kind"], "closed_solid")
            self.assertTrue(m_stl["is_watertight"])
            self.assertAlmostEqual(m_stl["volume_mm3"], m_single["volume_mm3"], delta=1.0)


class TestSomOverlay(unittest.TestCase):
    def _build_entities_34(self) -> tuple[list[dict], list[dict]]:
        # 18 个面（含朝向 +Z/-Z/+X/-X/+Y/-Y 的故意背面点与密集邻近点）+ 16 条边 = 34 个实体
        faces = [
            {"id": "face_0", "centroid_mm": [0.0, 0.0, 25.0], "normal": [0.0, 0.0, 1.0], "surface_type": "plane"},
            {"id": "face_1", "centroid_mm": [4.0, 2.0, 25.0], "normal": [0.0, 0.0, 1.0], "surface_type": "plane"},
            {"id": "face_2", "centroid_mm": [-4.0, -2.0, 25.0], "normal": [0.0, 0.0, 1.0], "surface_type": "plane"},
            {"id": "face_3", "centroid_mm": [0.0, 0.0, -25.0], "normal": [0.0, 0.0, -1.0], "surface_type": "plane"},
            {"id": "face_4", "centroid_mm": [10.0, 5.0, -25.0], "normal": [0.0, 0.0, -1.0], "surface_type": "plane"},
            {"id": "face_5", "centroid_mm": [60.0, 0.0, 0.0], "normal": [1.0, 0.0, 0.0], "surface_type": "plane"},
            {"id": "face_6", "centroid_mm": [60.0, 6.0, 4.0], "normal": [1.0, 0.0, 0.0], "surface_type": "plane"},
            {"id": "face_7", "centroid_mm": [-60.0, 0.0, 0.0], "normal": [-1.0, 0.0, 0.0], "surface_type": "plane"},
            {"id": "face_8", "centroid_mm": [-60.0, -6.0, 4.0], "normal": [-1.0, 0.0, 0.0], "surface_type": "plane"},
            {"id": "face_9", "centroid_mm": [0.0, 40.0, 0.0], "normal": [0.0, 1.0, 0.0], "surface_type": "plane"},
            {"id": "face_10", "centroid_mm": [5.0, 40.0, 3.0], "normal": [0.0, 1.0, 0.0], "surface_type": "plane"},
            {"id": "face_11", "centroid_mm": [0.0, -40.0, 0.0], "normal": [0.0, -1.0, 0.0], "surface_type": "plane"},
            {"id": "face_12", "centroid_mm": [-25.0, 46.0, 0.0], "normal": [0.0, 1.0, 0.0], "surface_type": "plane"},
            {"id": "face_13", "centroid_mm": [-25.0, 44.0, 14.0], "normal": [0.0, 0.0, 1.0], "surface_type": "plane"},
            {"id": "face_14", "centroid_mm": [-8.0, 44.0, 0.0], "normal": [1.0, 0.0, 0.0], "surface_type": "plane"},
            {"id": "face_15", "centroid_mm": [30.0, 20.0, 25.0], "normal": [0.0, 0.0, 1.0], "surface_type": "cylinder"},
            {"id": "face_16", "centroid_mm": [32.0, 21.0, 25.0], "normal": [0.0, 0.0, 1.0], "surface_type": "cylinder"},
            {"id": "face_17", "centroid_mm": [30.0, 20.0, -25.0], "normal": [0.0, 0.0, -1.0], "surface_type": "cylinder"},
        ]
        edges = [
            {"edge_id": f"edge_{k}", "mid_point_mm": [float(-50 + k * 7), float(-20 + (k % 5) * 12), 25.0 if k % 2 == 0 else -25.0],
             "type": "circle" if k % 3 == 0 else "line", "convexity": "convex" if k % 2 == 0 else "concave",
             "adjacent_normals": [[0, 0, 1], [0, 1, 0]] if k % 2 == 0 else [[0, 0, -1], [0, -1, 0]]}
            for k in range(16)
        ]
        return faces, edges

    def test_som_2x2_and_2x3_zero_overlap_and_compression(self) -> None:
        faces, edges = self._build_entities_34()
        bbox = {"min": [-65.0, -45.0, -30.0], "max": [65.0, 50.0, 30.0]}
        base_img = _make_synthetic_cad_image(1600, 1000)

        views_6 = [
            {"image": base_img, "view_name": "ISO", "view_dir": [1.0, 0.8, 1.0], "bbox_mm": bbox},
            {"image": base_img, "view_name": "FRONT", "view_dir": [0.0, 0.0, 1.0], "bbox_mm": bbox},
            {"image": base_img, "view_name": "TOP", "view_dir": [0.0, 1.0, 0.0], "bbox_mm": bbox},
            {"image": base_img, "view_name": "RIGHT", "view_dir": [1.0, 0.0, 0.0], "bbox_mm": bbox},
            {"image": base_img, "view_name": "SECTION_X", "view_dir": [-1.0, 0.6, 0.8], "bbox_mm": bbox},
            {"image": base_img, "view_name": "SECTION_Y", "view_dir": [0.0, 0.0, -1.0], "bbox_mm": bbox},
        ]

        with tempfile.TemporaryDirectory() as td:
            out_2x2 = Path(td) / "som_2x2.png"
            out_2x3 = Path(td) / "som_2x3.png"

            res_2x2 = render_som_collage(
                views_6[:4], faces=faces, edges=edges, grid="2x2", max_bytes=262144, output_path=out_2x2
            )
            res_2x3 = render_som_collage(
                views_6, faces=faces, edges=edges, grid="2x3", max_bytes=262144, output_path=out_2x3
            )

            for tag, res, out_p in (("2x2", res_2x2, out_2x2), ("2x3", res_2x3, out_2x3)):
                self.assertEqual(res["grid"], tag)
                self.assertFalse(res["coloring_applied"])
                self.assertGreater(res["backface_culled_count"], 0)
                self.assertEqual(res["overlap_pairs"], 0, f"{tag} has overlapping labels")
                self.assertEqual(res["overlap_rate"], 0.0)
                self.assertTrue(res["compression"]["under_max_bytes"])
                self.assertEqual(res["compression"]["warnings"], [])
                self.assertEqual(res["warnings"], [])
                self.assertLessEqual(res["compression"]["png_bytes"], 262144)
                self.assertTrue(out_p.is_file())
                self.assertEqual(out_p.stat().st_size, res["compression"]["png_bytes"])
                self.assertGreaterEqual(res["wcag_contrast"]["face_tag"], 4.5)
                self.assertGreaterEqual(res["wcag_contrast"]["edge_tag"], 4.5)
                self.assertLess(
                    res["elapsed_ms"],
                    350.0,
                    f"SoM {tag} took {res['elapsed_ms']} ms (>= 350 ms budget)",
                )
                self.assertGreater(len(res["mappings"]), 0)

                # 验证 FRONT 视图中背面法向 -Z 的面 (face_3, face_4, face_17) 被严格剔除
                front_ids = {
                    m["entity_id"]
                    for m in res["mappings"]
                    if m["view"] == "FRONT" and m["entity_type"] == "face"
                }
                self.assertNotIn("face_3", front_ids)
                self.assertNotIn("face_4", front_ids)
                self.assertNotIn("face_17", front_ids)
                self.assertIn("face_0", front_ids)

                # 验证 SoM 映射表字段完整
                sample = res["mappings"][0]
                for req_k in ("label", "entity_type", "entity_id", "view", "anchor_px", "box_px", "world_mm", "signature"):
                    self.assertIn(req_k, sample)


class TestPdfLayoutOracle(unittest.TestCase):
    def test_audit_precision_recall_speed_and_solver_zero_overlaps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = Path(td) / "mock_a3.pdf"
            gt = _create_mock_a3_drawing_pdf(pdf_path, include_encoding_defect=False)

            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                # 首次预热 MuPDF 内部字体/页面缓存，再测稳态单次与中位耗时
                _ = audit_drawing_pdf(pdf_path)
                audit_runs = [audit_drawing_pdf(pdf_path) for _ in range(5)]
                audit = audit_runs[-1]

            future_warns = [w for w in caught if issubclass(w.category, FutureWarning)]
            self.assertEqual(future_warns, [], f"Unexpected FutureWarning: {future_warns}")

            median_ms = sorted(r["elapsed_ms"] for r in audit_runs)[len(audit_runs) // 2]
            self.assertLess(
                median_ms,
                25.0,
                f"PDF audit median took {median_ms} ms (>= 25 ms budget)",
            )
            self.assertEqual(len(audit["view_boxes"]), 4)

            pred_dim_dim = {tuple(d["pair"]) for d in audit["defects"]["dim_dim_overlap"]}
            pred_dim_view = {d["text"] for d in audit["defects"]["dim_view_overlap"]}
            pred_oob = {d["text"] for d in audit["defects"]["out_of_border"]}

            # 精确率 = 1.0 & 召回率 = 1.0
            self.assertEqual(pred_dim_dim, gt["expected_dim_dim_pairs"])
            self.assertEqual(pred_dim_view, gt["expected_dim_view_texts"])
            self.assertEqual(pred_oob, gt["expected_out_of_border_texts"])
            self.assertEqual(audit["defects"]["cjk_or_encoding_defect"], [])

            # 将全部标注、视图障碍与标题栏送入 2D 防碰撞排版求解器
            obstacles = list(audit["view_boxes"]) + [audit["title_block_rect"]]
            solved = solve_annotation_layout(
                audit["annotations"],
                view_obstacles=obstacles,
                sheet_bounds=audit["border_rect"],
                margin_pt=6.0,
            )
            self.assertTrue(solved["solved"])
            self.assertGreaterEqual(solved["before_overlaps"], 4)
            self.assertEqual(solved["after_overlaps"], 0)
            self.assertEqual(solved["after_dim_dim_overlaps"], 0)
            self.assertEqual(solved["after_dim_obstacle_overlaps"], 0)
            self.assertEqual(solved["after_out_of_bounds"], 0)
            self.assertEqual(len(solved["placements"]), len(audit["annotations"]))

            # 验证编码缺陷检测通道
            pdf_enc = Path(td) / "mock_enc.pdf"
            _create_mock_a3_drawing_pdf(pdf_enc, include_encoding_defect=True)
            audit_enc = audit_drawing_pdf(pdf_enc)
            self.assertGreaterEqual(len(audit_enc["defects"]["cjk_or_encoding_defect"]), 1)


class TestOracleCli(unittest.TestCase):
    def _run_cli(self, subcmd: str, payload: dict | str, use_stdin: bool = False) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if use_stdin:
            stdin_text = payload if isinstance(payload, str) else json.dumps(payload)
            return subprocess.run(
                [sys.executable, "-B", "-m", "oracle.cli", subcmd, "--input", "-"],
                cwd=str(REPO_ROOT),
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=60,
            )
        assert isinstance(payload, str)
        return subprocess.run(
            [sys.executable, "-B", "-m", "oracle.cli", subcmd, "--input", payload],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=60,
        )

    def test_cli_mesh_check_pdf_audit_and_error_handling(self) -> None:
        cube = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
        mesh_payload = {
            "mesh": {
                "vertices_mm": cube.vertices.tolist(),
                "triangles": cube.faces.tolist(),
            },
            "expected_spec": {
                "require_watertight": True,
                "min_volume_mm3": 7900.0,
                "max_volume_mm3": 8100.0,
            },
        }
        p_mesh = self._run_cli("mesh-check", mesh_payload, use_stdin=True)
        self.assertEqual(p_mesh.returncode, 0, p_mesh.stdout + p_mesh.stderr)
        lines = [ln for ln in p_mesh.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1, "CLI must emit strictly single-line JSON")
        out_mesh = json.loads(lines[0])
        self.assertTrue(out_mesh["ok"])
        self.assertEqual(out_mesh["result"]["status"], "pass")
        self.assertAlmostEqual(out_mesh["result"]["metrics"]["volume_mm3"], 8000.0, delta=1.0)

        with tempfile.TemporaryDirectory() as td:
            pdf_path = Path(td) / "cli_a3.pdf"
            _create_mock_a3_drawing_pdf(pdf_path)
            in_json = Path(td) / "audit_in.json"
            in_json.write_text(json.dumps({"pdf_path": str(pdf_path)}), encoding="utf-8")

            p_pdf = self._run_cli("pdf-audit", str(in_json), use_stdin=False)
            self.assertEqual(p_pdf.returncode, 0, p_pdf.stdout + p_pdf.stderr)
            pdf_lines = [ln for ln in p_pdf.stdout.splitlines() if ln.strip()]
            self.assertEqual(len(pdf_lines), 1)
            out_pdf = json.loads(pdf_lines[0])
            self.assertTrue(out_pdf["ok"])
            self.assertEqual(out_pdf["result"]["summary"]["dim_dim_overlap_count"], 2)
            self.assertEqual(out_pdf["result"]["summary"]["dim_view_overlap_count"], 1)
            self.assertEqual(out_pdf["result"]["summary"]["out_of_border_count"], 1)

        # 错误处理：非法 JSON 与缺失必填字段应输出单行结构化错误 JSON 并返回非零码
        p_bad = self._run_cli("mesh-check", "{}", use_stdin=True)
        self.assertNotEqual(p_bad.returncode, 0)
        bad_out = json.loads(p_bad.stdout.strip())
        self.assertFalse(bad_out["ok"])
        self.assertIn("error", bad_out)
        self.assertIn("code", bad_out["error"])


class TestB5B1OracleRegressions(unittest.TestCase):
    def test_p2_1_empty_mesh_returns_safely(self) -> None:
        m = compute_mesh_metrics({"vertices_mm": [], "triangles": []})
        self.assertEqual(m["vertex_count"], 0)
        self.assertEqual(m["triangle_count"], 0)
        self.assertEqual(m["body_kind"], "open_surface")
        self.assertFalse(m["is_watertight"])
        self.assertIn(WARN_OPEN_MESH, m["warnings"])

    def test_p2_2_multibody_negative_or_oob_index_raises_value_error(self) -> None:
        good_body = {
            "vertices_mm": [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]],
            "triangles": [[0, 1, 2]],
        }
        neg_idx_body = {
            "vertices_mm": [[0.0, 0.0, 10.0], [10.0, 0.0, 10.0], [0.0, 10.0, 10.0]],
            "triangles": [[-1, 0, 1]],
        }
        oob_idx_body = {
            "vertices_mm": [[0.0, 0.0, 10.0], [10.0, 0.0, 10.0], [0.0, 10.0, 10.0]],
            "triangles": [[0, 1, 3]],
        }
        with self.assertRaises(ValueError):
            compute_mesh_metrics({"bodies": [good_body, neg_idx_body]})
        with self.assertRaises(ValueError):
            compute_mesh_metrics({"bodies": [good_body, oob_idx_body]})

    def test_p2_3_som_overlay_warns_when_max_bytes_exceeded(self) -> None:
        rng = np.random.default_rng(42)
        noise_arr = rng.integers(0, 256, size=(600, 960, 3), dtype=np.uint8)
        noise_img = Image.fromarray(noise_arr, mode="RGB")
        views = [
            {"image": noise_img, "view_name": f"NOISE_{i}", "view_dir": [0.0, 0.0, 1.0]}
            for i in range(4)
        ]
        res = render_som_collage(views, grid="2x2", max_bytes=16384)
        self.assertFalse(res["compression"]["under_max_bytes"])
        self.assertGreater(res["compression"]["png_bytes"], 16384)
        self.assertIn("MAX_BYTES_EXCEEDED", res["compression"]["warnings"])
        self.assertIn("MAX_BYTES_EXCEEDED", res["warnings"])

    def test_p2_4_pdf_title_block_edge_graze_not_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = Path(td) / "tb_graze.pdf"
            w_pt, h_pt = 1190.55, 841.89
            doc = pymupdf.open()
            page = doc.new_page(width=w_pt, height=h_pt)
            border_rect = (28.0, 28.0, w_pt - 28.0, h_pt - 28.0)
            tb_rect = (w_pt - 360.0, h_pt - 120.0, w_pt - 28.0, h_pt - 28.0)

            s_border = page.new_shape()
            s_border.draw_rect(pymupdf.Rect(*border_rect))
            s_border.finish(color=(0, 0, 0), width=1.6)
            s_border.commit()

            s_tb = page.new_shape()
            s_tb.draw_rect(pymupdf.Rect(*tb_rect))
            s_tb.finish(color=(0, 0, 0), width=1.2)
            s_tb.commit()

            # 完全处于标题栏内部的文字（占比 100% >= 85%）仍应排除
            page.insert_text((w_pt - 300.0, h_pt - 70.0), "TB_INSIDE_META", fontsize=10, fontname="helv")
            # 边缘轻微压盖标题栏左侧的真实尺寸（绝大部分面积位于标题栏外，占比 < 85%）必须进入冲突审查
            page.insert_text((tb_rect[0] - 85.0, tb_rect[1] + 25.0), "EDGE_GRAZE 42.0", fontsize=10, fontname="helv")
            page.insert_text((tb_rect[0] - 82.0, tb_rect[1] + 27.0), "COLLIDE_DIM 18.0", fontsize=10, fontname="helv")

            doc.save(str(pdf_path))
            doc.close()

            audit = audit_drawing_pdf(pdf_path, title_block_rect=tb_rect, border_rect=border_rect)
            ann_texts = {a["text"] for a in audit["annotations"]}
            self.assertNotIn("TB_INSIDE_META", ann_texts)
            self.assertIn("EDGE_GRAZE 42.0", ann_texts)
            dim_pairs = {tuple(d["pair"]) for d in audit["defects"]["dim_dim_overlap"]}
            self.assertIn(tuple(sorted(["EDGE_GRAZE 42.0", "COLLIDE_DIM 18.0"])), dim_pairs)


if __name__ == "__main__":
    unittest.main(verbosity=2)

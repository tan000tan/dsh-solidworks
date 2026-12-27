"""零污染无染色 2x2 / 2x3 投影 SoM 贴标与自适应 FASTOCTREE PNG 压缩引擎。

- 严格无染色、无文档克隆：直接在原始多视图截图上执行 3D->2D 投影与 Pillow 贴标；
- 兼容 SwCoreHost query_brep_edges 输出的 faces / edges 结构；
- 严格背面剔除（dot(normal, view_dir) > 0.05）；
- 0% 重叠确定性 2D 标签排布求解器 + 细引线锚点；
- 高对比 WCAG (>= 4.5:1) 胶囊配色 + 自适应 FASTOCTREE 调色板压缩至 <= max_bytes（默认 256 KB）。
"""

from __future__ import annotations

import base64
import io
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence, Union

sys.dont_write_bytecode = True

import numpy as np
from PIL import Image, ImageDraw, ImageFont


# WCAG >= 4.5:1 高对比配色（纯深蓝面标签 17.85:1；深烧橙边标签 7.39:1）
FACE_BG_RGB = (15, 23, 42)     # #0F172A
FACE_FG_RGB = (255, 255, 255)  # #FFFFFF
EDGE_BG_RGB = (154, 52, 18)    # #9A3412 (高对比深橙，与白字 WCAG 7.39:1)
EDGE_FG_RGB = (255, 255, 255)  # #FFFFFF
HEADER_BG_RGB = (24, 30, 42)
HEADER_FG_RGB = (255, 255, 255)
ANCHOR_FILL_RGB = (250, 204, 21)
ANCHOR_OUTLINE_RGB = (15, 23, 42)


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _ch(c: int) -> float:
        x = c / 255.0
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * _ch(rgb[0]) + 0.7152 * _ch(rgb[1]) + 0.0722 * _ch(rgb[2])


def wcag_contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    """计算两 RGB 颜色的 WCAG 2.1 对比度比值。"""
    l1 = _relative_luminance(rgb1)
    l2 = _relative_luminance(rgb2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _load_font(size_px: int) -> tuple[ImageFont.ImageFont, str]:
    """跨平台无硬编码用户路径字体加载。"""
    candidates: list[Path] = []
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    if windir:
        font_dir = Path(windir) / "Fonts"
        for name in ("arialbd.ttf", "segoeuib.ttf", "consolab.ttf", "arial.ttf"):
            candidates.append(font_dir / name)
    for linux_font in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        candidates.append(Path(linux_font))

    for p in candidates:
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size_px), p.name
            except Exception:
                continue
    return ImageFont.load_default(), "PIL_default"


def _normalize_vec3(v: Sequence[float]) -> np.ndarray | None:
    arr = np.asarray(v, dtype=np.float64).reshape(-1)
    if arr.size < 3:
        return None
    arr = arr[:3]
    n = float(np.linalg.norm(arr))
    if n < 1e-12:
        return None
    return arr / n


def _make_camera_basis(
    view_dir: Sequence[float],
    up_dir: Sequence[float] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """构建正交相机基向量 (right, true_up, view_dir_to_cam)。"""
    fwd = _normalize_vec3(view_dir)
    if fwd is None:
        fwd = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    up = _normalize_vec3(up_dir) if up_dir is not None else np.array([0.0, 1.0, 0.0], dtype=np.float64)
    if up is None or abs(float(np.dot(fwd, up))) > 0.98:
        up = np.array([0.0, 0.0, -1.0], dtype=np.float64)
        if abs(float(np.dot(fwd, up))) > 0.98:
            up = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    right = np.cross(up, fwd)
    right = right / max(float(np.linalg.norm(right)), 1e-12)
    true_up = np.cross(fwd, right)
    true_up = true_up / max(float(np.linalg.norm(true_up)), 1e-12)
    return right, true_up, fwd


def _parse_bbox(bbox_mm: Any) -> tuple[np.ndarray, np.ndarray] | None:
    if bbox_mm is None:
        return None
    if isinstance(bbox_mm, Mapping):
        if "min" in bbox_mm and "max" in bbox_mm:
            return (
                np.asarray(bbox_mm["min"], dtype=np.float64)[:3],
                np.asarray(bbox_mm["max"], dtype=np.float64)[:3],
            )
    arr = np.asarray(bbox_mm, dtype=np.float64)
    if arr.shape == (2, 3):
        return arr[0], arr[1]
    if arr.size == 6:
        flat = arr.ravel()
        return flat[:3], flat[3:6]
    return None


def _build_view_projector(
    view_spec: Mapping[str, Any],
    img_w: int,
    img_h: int,
    header_h: int,
    default_bbox: tuple[np.ndarray, np.ndarray] | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """从视图参数（transform_4x4 或 view_dir/up_dir + bbox_mm）构造 3D->2D 投影器。

    返回 (right, up, view_dir_to_cam, center_3d_mm, scale_px_per_mm)。
    """
    transform = view_spec.get("transform_4x4")
    if transform is not None:
        mat = np.asarray(transform, dtype=np.float64).reshape(4, 4)
        right = _normalize_vec3(mat[0, :3]) or np.array([1.0, 0.0, 0.0])
        up = _normalize_vec3(mat[1, :3]) or np.array([0.0, 1.0, 0.0])
        fwd = _normalize_vec3(mat[2, :3])
        if fwd is None:
            fwd = np.cross(right, up)
            fwd = fwd / max(float(np.linalg.norm(fwd)), 1e-12)
    else:
        vdir = view_spec.get("view_dir") or (1.0, 0.8, 1.0)
        udir = view_spec.get("up_dir")
        right, up, fwd = _make_camera_basis(vdir, udir)

    bbox = _parse_bbox(view_spec.get("bbox_mm")) or default_bbox
    if view_spec.get("center_mm") is not None:
        center = np.asarray(view_spec["center_mm"], dtype=np.float64)[:3]
    elif bbox is not None:
        center = 0.5 * (bbox[0] + bbox[1])
    else:
        center = np.zeros(3, dtype=np.float64)

    if view_spec.get("scale_px_per_mm") is not None:
        scale = float(view_spec["scale_px_per_mm"])
    elif bbox is not None:
        bmin, bmax = bbox
        corners = np.array(
            [
                [x, y, z]
                for x in (bmin[0], bmax[0])
                for y in (bmin[1], bmax[1])
                for z in (bmin[2], bmax[2])
            ],
            dtype=np.float64,
        )
        rel = corners - center[None, :]
        u_span = float(np.max(rel @ right) - np.min(rel @ right))
        v_span = float(np.max(rel @ up) - np.min(rel @ up))
        usable_w = max(100.0, img_w * 0.72)
        usable_h = max(100.0, (img_h - header_h) * 0.72)
        scale_u = usable_w / max(u_span, 1e-6)
        scale_v = usable_h / max(v_span, 1e-6)
        scale = min(scale_u, scale_v)
    else:
        scale = min(img_w, img_h) / 160.0

    return right, up, fwd, center, scale


def _project_point(
    pt_3d: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    center: np.ndarray,
    scale: float,
    img_w: int,
    img_h: int,
    header_h: int,
) -> tuple[float, float]:
    rel = pt_3d - center
    u = float(np.dot(rel, right))
    v = float(np.dot(rel, up))
    cx = img_w * 0.5
    cy = header_h + (img_h - header_h) * 0.5
    px = cx + u * scale
    py = cy - v * scale
    return px, py


def _boxes_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int], pad: int = 0) -> bool:
    return not (
        a[2] + pad <= b[0]
        or b[2] + pad <= a[0]
        or a[3] + pad <= b[1]
        or b[3] + pad <= a[1]
    )


def _place_non_overlapping_labels(
    candidates: list[dict[str, Any]],
    img_w: int,
    img_h: int,
    header_h: int,
    box_w: int,
    box_h: int,
    pad: int = 6,
) -> list[dict[str, Any]]:
    """确定性 0% 重叠 2D 标签排布求解器（螺旋优先 + 精细网格全局空位兜底）。"""
    placed: list[dict[str, Any]] = []
    min_x = 8
    max_x = max(min_x, img_w - box_w - 8)
    min_y = header_h + 8
    max_y = max(min_y, img_h - box_h - 8)

    # 预计算同心螺旋偏移（覆盖近距至远距多圈）
    spiral_offsets: list[tuple[int, int]] = [(0, 0)]
    for radius in (28, 52, 78, 106, 138, 174, 214, 260, 310, 370, 440):
        step_deg = 30 if radius <= 138 else 20
        for deg in range(0, 360, step_deg):
            rad = math.radians(deg)
            spiral_offsets.append((int(round(radius * math.cos(rad))), int(round(radius * math.sin(rad)))))

    # 网格扫描兜底候选点（仅在螺旋全部被密集点占满时触发，确保 0% 碰撞）
    step_gx = max(box_w + pad, 20)
    step_gy = max(box_h + pad, 16)
    grid_slots: list[tuple[int, int]] = []
    for gy in range(min_y, max_y + 1, step_gy):
        for gx in range(min_x, max_x + 1, step_gx):
            grid_slots.append((gx, gy))

    for cand in candidates:
        ax, ay = cand["anchor_px"]
        chosen_box: tuple[int, int, int, int] | None = None

        # 1. 同心螺旋近距搜索（先严格 pad，再放宽至 pad=2）
        for cur_pad in (pad, 2):
            for dx, dy in spiral_offsets:
                x0 = max(min_x, min(max_x, int(round(ax + dx - box_w * 0.5))))
                y0 = max(min_y, min(max_y, int(round(ay + dy - box_h * 0.5))))
                box = (x0, y0, x0 + box_w, y0 + box_h)
                if not any(_boxes_overlap(box, p["box_px"], pad=cur_pad) for p in placed):
                    chosen_box = box
                    break
            if chosen_box is not None:
                break

        # 2. 全局无重叠空位兜底（按距锚点距离升序选取最近空槽）
        if chosen_box is None:
            best_dist2 = float("inf")
            for gx, gy in grid_slots:
                box = (gx, gy, gx + box_w, gy + box_h)
                if any(_boxes_overlap(box, p["box_px"], pad=2) for p in placed):
                    continue
                cx = gx + box_w * 0.5
                cy = gy + box_h * 0.5
                d2 = (cx - ax) ** 2 + (cy - ay) ** 2
                if d2 < best_dist2:
                    best_dist2 = d2
                    chosen_box = box

        if chosen_box is None:
            # 极端超载（画布面积物理不足）：仍保证边界内
            x0 = max(min_x, min(max_x, int(round(ax - box_w * 0.5))))
            y0 = max(min_y, min(max_y, int(round(ay - box_h * 0.5))))
            chosen_box = (x0, y0, x0 + box_w, y0 + box_h)

        cx = (chosen_box[0] + chosen_box[2]) * 0.5
        cy = (chosen_box[1] + chosen_box[3]) * 0.5
        leader_dist = math.hypot(cx - ax, cy - ay)

        item = dict(cand)
        item["box_px"] = chosen_box
        item["leader_offset_px"] = round(leader_dist, 2)
        placed.append(item)

    return placed


def _normalize_entities(
    faces: Sequence[Mapping[str, Any]] | None,
    edges: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """将 SwCoreHost query_brep_edges 或通用 B-Rep 实体列表规范化为统一内部格式。"""
    norm_faces: list[dict[str, Any]] = []
    for idx, f in enumerate(faces or [], start=1):
        pos = f.get("centroid_mm")
        if pos is None:
            pos = f.get("center_mm")
        if pos is None:
            pos = f.get("anchor_3d_mm")
        if pos is None:
            continue
        raw_id = f.get("id")
        if raw_id is None:
            raw_id = f.get("face_id", idx)
        label = str(f.get("label") or f"F{idx}")
        normal = f.get("normal")
        sig = dict(f.get("signature") or {})
        if "surface_type" not in sig and f.get("surface_type") is not None:
            sig["surface_type"] = f["surface_type"]
        if "area_mm2" not in sig and f.get("area_mm2") is not None:
            sig["area_mm2"] = f["area_mm2"]
        if "normal" not in sig and normal is not None:
            sig["normal"] = [float(x) for x in normal[:3]]
        norm_faces.append(
            {
                "label": label,
                "entity_type": "face",
                "entity_id": raw_id,
                "world_mm": [round(float(x), 4) for x in pos[:3]],
                "normal": [float(x) for x in normal[:3]] if normal is not None else None,
                "signature": sig,
            }
        )

    norm_edges: list[dict[str, Any]] = []
    for idx, e in enumerate(edges or [], start=1):
        pos = e.get("mid_point_mm")
        if pos is None:
            pos = e.get("center_mm")
        if pos is None:
            pos = e.get("anchor_3d_mm")
        if pos is None:
            continue
        raw_id = e.get("id")
        if raw_id is None:
            raw_id = e.get("edge_id", idx)
        label = str(e.get("label") or f"E{idx}")
        edge_type = e.get("type")
        if edge_type is None:
            if e.get("is_circle"):
                edge_type = "circle"
            elif e.get("is_line"):
                edge_type = "line"
            else:
                edge_type = "curve"
        sig = dict(e.get("signature") or {})
        sig.setdefault("type", edge_type)
        if e.get("convexity") is not None:
            sig.setdefault("convexity", e["convexity"])
        if e.get("length_mm") is not None:
            sig.setdefault("length_mm", e["length_mm"])
        if e.get("diameter_mm") is not None:
            sig.setdefault("diameter_mm", e["diameter_mm"])
        norm_edges.append(
            {
                "label": label,
                "entity_type": "edge",
                "entity_id": raw_id,
                "world_mm": [round(float(x), 4) for x in pos[:3]],
                "normal": [float(x) for x in e["normal"][:3]] if e.get("normal") is not None else None,
                "adjacent_normals": e.get("adjacent_normals"),
                "signature": sig,
            }
        )

    return norm_faces, norm_edges


def _load_pil_image(img_or_path: Union[str, Path, Image.Image]) -> Image.Image:
    if isinstance(img_or_path, Image.Image):
        return img_or_path.convert("RGB")
    p = Path(img_or_path)
    if not p.is_file():
        raise FileNotFoundError(f"View image not found: {p}")
    with Image.open(p) as im:
        return im.convert("RGB")


def _compose_and_compress(
    annotated_images: list[Image.Image],
    cols: int,
    rows: int,
    max_bytes: int,
) -> tuple[bytes, dict[str, Any]]:
    """按分辨率与 FASTOCTREE 色数阶梯自适应拼图并压缩至 <= max_bytes。"""
    t0 = time.perf_counter()
    schedule: list[tuple[int, int, int]] = [
        (800, 500, 256),
        (800, 500, 128),
        (720, 450, 128),
        (640, 400, 96),
        (560, 350, 64),
        (480, 300, 64),
        (400, 250, 32),
    ]

    attempts: list[dict[str, Any]] = []
    chosen_raw = b""
    chosen_meta: dict[str, Any] = {}

    for tile_w, tile_h, n_colors in schedule:
        canvas_w = tile_w * cols
        canvas_h = tile_h * rows
        canvas = Image.new("RGB", (canvas_w, canvas_h), (240, 242, 245))
        for idx in range(min(len(annotated_images), cols * rows)):
            r = idx // cols
            c = idx % cols
            tile = annotated_images[idx].resize((tile_w, tile_h), Image.Resampling.LANCZOS)
            canvas.paste(tile, (c * tile_w, r * tile_h))

        d = ImageDraw.Draw(canvas)
        for c in range(1, cols):
            d.line([(c * tile_w, 0), (c * tile_w, canvas_h)], fill=(40, 46, 58), width=3)
        for r in range(1, rows):
            d.line([(0, r * tile_h), (canvas_w, r * tile_h)], fill=(40, 46, 58), width=3)

        quantized = canvas.quantize(
            colors=n_colors,
            method=Image.Quantize.FASTOCTREE,
            dither=Image.Dither.NONE,
        )
        buf = io.BytesIO()
        quantized.save(buf, format="PNG", optimize=True, compress_level=9)
        raw = buf.getvalue()

        attempts.append(
            {
                "canvas_size": [canvas_w, canvas_h],
                "tile_size": [tile_w, tile_h],
                "palette_colors": n_colors,
                "png_bytes": len(raw),
            }
        )
        chosen_raw = raw
        under_limit = len(raw) <= max_bytes
        chosen_meta = {
            "canvas_size": [canvas_w, canvas_h],
            "tile_size": [tile_w, tile_h],
            "palette_colors": n_colors,
            "png_bytes": len(raw),
            "png_kb": round(len(raw) / 1024.0, 2),
            "max_bytes": int(max_bytes),
            "under_max_bytes": under_limit,
            "warnings": [] if under_limit else ["MAX_BYTES_EXCEEDED"],
            "attempts": attempts,
        }
        if under_limit:
            break

    chosen_meta["compose_and_compress_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
    return chosen_raw, chosen_meta


def render_som_collage(
    views: Sequence[Mapping[str, Any]],
    *,
    faces: Sequence[Mapping[str, Any]] | None = None,
    edges: Sequence[Mapping[str, Any]] | None = None,
    grid: str | None = None,
    max_bytes: int = 262144,
    backface_dot_threshold: float = 0.05,
    output_path: Union[str, Path, None] = None,
    include_base64: bool = False,
) -> dict[str, Any]:
    """执行无染色多视图 3D->2D 投影 SoM 贴标并输出 <= max_bytes 的压缩 PNG 与机读映射表。"""
    t0 = time.perf_counter()
    if not views:
        raise ValueError("At least one view must be provided to render_som_collage")

    n_views = len(views)
    if grid == "2x2":
        cols, rows = 2, 2
    elif grid == "2x3":
        cols, rows = 3, 2
    elif grid is None:
        if n_views <= 4:
            cols, rows = 2, 2
            grid = "2x2"
        else:
            cols, rows = 3, 2
            grid = "2x3"
    else:
        raise ValueError(f"Unsupported grid layout: {grid!r} (expected '2x2' or '2x3')")

    norm_faces, norm_edges = _normalize_entities(faces, edges)

    # 若视图未传 bbox_mm，从全部实体世界坐标推断默认包围盒
    all_pts = [e["world_mm"] for e in norm_faces] + [e["world_mm"] for e in norm_edges]
    default_bbox: tuple[np.ndarray, np.ndarray] | None = None
    if all_pts:
        arr = np.asarray(all_pts, dtype=np.float64)
        default_bbox = (np.min(arr, axis=0), np.max(arr, axis=0))

    font_size = 24
    font, font_name = _load_font(font_size)
    header_h = 44

    annotated_images: list[Image.Image] = []
    views_summary: list[dict[str, Any]] = []
    all_mappings: list[dict[str, Any]] = []
    total_overlap_pairs = 0
    total_backface_culled = 0

    active_views = list(views[: cols * rows])
    for v_idx, v_spec in enumerate(active_views):
        img = _load_pil_image(v_spec["image"])
        w, h = img.size
        view_name = str(v_spec.get("view_name") or f"VIEW_{v_idx + 1}")
        right, up, fwd, center, scale = _build_view_projector(
            v_spec, w, h, header_h, default_bbox
        )

        candidates: list[dict[str, Any]] = []
        culled_this_view = 0

        # 1. 面实体：按 dot(normal, view_dir) > threshold 背面剔除
        for f in norm_faces:
            if f["normal"] is not None:
                n_vec = _normalize_vec3(f["normal"])
                if n_vec is not None and float(np.dot(n_vec, fwd)) <= backface_dot_threshold:
                    culled_this_view += 1
                    continue
            px, py = _project_point(
                np.asarray(f["world_mm"], dtype=np.float64),
                right,
                up,
                center,
                scale,
                w,
                h,
                header_h,
            )
            if 0.0 <= px <= w and header_h <= py <= h:
                candidates.append(
                    {
                        "label": f["label"],
                        "entity_type": "face",
                        "entity_id": f["entity_id"],
                        "view": view_name,
                        "anchor_px": (round(px, 2), round(py, 2)),
                        "world_mm": f["world_mm"],
                        "signature": f["signature"],
                    }
                )

        # 2. 边实体：有邻面法向则要求至少一面朝向相机；有单法向则按同阈值剔除
        for e in norm_edges:
            adj_normals = e.get("adjacent_normals")
            if adj_normals:
                vis = False
                for an in adj_normals:
                    nv = _normalize_vec3(an)
                    if nv is not None and float(np.dot(nv, fwd)) > backface_dot_threshold:
                        vis = True
                        break
                if not vis:
                    culled_this_view += 1
                    continue
            elif e.get("normal") is not None:
                nv = _normalize_vec3(e["normal"])
                if nv is not None and float(np.dot(nv, fwd)) <= backface_dot_threshold:
                    culled_this_view += 1
                    continue
            px, py = _project_point(
                np.asarray(e["world_mm"], dtype=np.float64),
                right,
                up,
                center,
                scale,
                w,
                h,
                header_h,
            )
            if 0.0 <= px <= w and header_h <= py <= h:
                candidates.append(
                    {
                        "label": e["label"],
                        "entity_type": "edge",
                        "entity_id": e["entity_id"],
                        "view": view_name,
                        "anchor_px": (round(px, 2), round(py, 2)),
                        "world_mm": e["world_mm"],
                        "signature": e["signature"],
                    }
                )

        total_backface_culled += culled_this_view

        # 根据标签文本长度动态确定紧凑胶囊尺寸（确保密集视图也能 0% 重叠）
        max_len = max((len(c["label"]) for c in candidates), default=2)
        box_w = max(58, min(92, 22 + max_len * 14))
        box_h = 34

        placed = _place_non_overlapping_labels(
            candidates, w, h, header_h=header_h, box_w=box_w, box_h=box_h, pad=5
        )

        # 显式验证零碰撞
        overlap_pairs = 0
        for i in range(len(placed)):
            for j in range(i + 1, len(placed)):
                if _boxes_overlap(placed[i]["box_px"], placed[j]["box_px"], pad=0):
                    overlap_pairs += 1
        total_overlap_pairs += overlap_pairs

        # 绘制视图角标头与高对比 WCAG 胶囊
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, w, header_h], fill=HEADER_BG_RGB)
        draw.text(
            (16, 8),
            f"{view_name}  |  SoM: {len(placed)}",
            fill=HEADER_FG_RGB,
            font=font,
        )

        for p in placed:
            ax, ay = p["anchor_px"]
            x0, y0, x1, y1 = p["box_px"]
            cx = (x0 + x1) * 0.5
            cy = (y0 + y1) * 0.5
            bg, fg = (
                (FACE_BG_RGB, FACE_FG_RGB)
                if p["entity_type"] == "face"
                else (EDGE_BG_RGB, EDGE_FG_RGB)
            )
            if p["leader_offset_px"] > 4.0:
                draw.line([(ax, ay), (cx, cy)], fill=(255, 255, 255), width=4)
                draw.line([(ax, ay), (cx, cy)], fill=bg, width=2)
            draw.ellipse(
                [ax - 4, ay - 4, ax + 4, ay + 4],
                fill=ANCHOR_FILL_RGB,
                outline=ANCHOR_OUTLINE_RGB,
                width=2,
            )
            draw.rounded_rectangle(
                [x0, y0, x1, y1], radius=7, fill=bg, outline=(255, 255, 255), width=2
            )
            tb = draw.textbbox((0, 0), p["label"], font=font)
            tw = tb[2] - tb[0]
            th = tb[3] - tb[1]
            draw.text((cx - tw * 0.5, cy - th * 0.5 - 2), p["label"], fill=fg, font=font)

        annotated_images.append(img)
        views_summary.append(
            {
                "view_name": view_name,
                "slot_index": v_idx,
                "source_size": [w, h],
                "visible_tag_count": len(placed),
                "backface_culled_count": culled_this_view,
                "overlap_pairs": overlap_pairs,
                "max_leader_offset_px": max(
                    (p["leader_offset_px"] for p in placed), default=0.0
                ),
            }
        )

        for p in placed:
            all_mappings.append(
                {
                    "label": p["label"],
                    "entity_type": p["entity_type"],
                    "entity_id": p["entity_id"],
                    "view": p["view"],
                    "slot_index": v_idx,
                    "source_size": [w, h],
                    "anchor_px": [p["anchor_px"][0], p["anchor_px"][1]],
                    "box_px": list(p["box_px"]),
                    "world_mm": p["world_mm"],
                    "signature": p["signature"],
                    "leader_offset_px": p["leader_offset_px"],
                }
            )

    png_raw, comp_meta = _compose_and_compress(
        annotated_images, cols=cols, rows=rows, max_bytes=max_bytes
    )

    # 补充每个标签在最终联图画布中的精确坐标
    tile_w, tile_h = comp_meta["tile_size"]
    for m in all_mappings:
        slot = m.pop("slot_index")
        sw, sh = m.pop("source_size")
        sx = tile_w / float(sw)
        sy = tile_h / float(sh)
        ox = (slot % cols) * tile_w
        oy = (slot // cols) * tile_h
        m["collage_anchor_px"] = [
            round(ox + m["anchor_px"][0] * sx, 2),
            round(oy + m["anchor_px"][1] * sy, 2),
        ]
        bx0, by0, bx1, by1 = m["box_px"]
        m["collage_box_px"] = [
            round(ox + bx0 * sx, 2),
            round(oy + by0 * sy, 2),
            round(ox + bx1 * sx, 2),
            round(oy + by1 * sy, 2),
        ]

    saved_path: str | None = None
    if output_path is not None:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(png_raw)
        saved_path = str(out_p)

    total_tags = len(all_mappings)
    overlap_rate = 0.0 if total_tags == 0 else round(total_overlap_pairs / float(total_tags), 6)

    result: dict[str, Any] = {
        "grid": grid,
        "coloring_applied": False,
        "font_used": font_name,
        "views_summary": views_summary,
        "total_tags": total_tags,
        "backface_culled_count": total_backface_culled,
        "overlap_pairs": total_overlap_pairs,
        "overlap_rate": overlap_rate,
        "wcag_contrast": {
            "face_tag": round(wcag_contrast_ratio(FACE_BG_RGB, FACE_FG_RGB), 2),
            "edge_tag": round(wcag_contrast_ratio(EDGE_BG_RGB, EDGE_FG_RGB), 2),
        },
        "compression": comp_meta,
        "warnings": list(comp_meta.get("warnings") or []),
        "mappings": all_mappings,
        "output_path": saved_path,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }
    if include_base64:
        result["png_base64"] = base64.b64encode(png_raw).decode("ascii")
    return result

"""PyMuPDF 矢量工程图重叠审查与 2D 防碰撞标注排版求解器。

严格使用 `import pymupdf`（禁止 `import fitz`，零 FutureWarning）：
1. audit_drawing_pdf：提取页面尺寸、文本 span、矢量聚类视图轮廓框与图框，
   基于 Sweep-Line 精确检出 dim_dim_overlap / dim_view_overlap / out_of_border / cjk_or_encoding_defect；
2. solve_annotation_layout：确定性多方向候选移位 + 碰撞代价最小化 2D 防碰撞排版求解器。
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence, Union

sys.dont_write_bytecode = True

import pymupdf


RectTuple = tuple[float, float, float, float]


def _normalize_rect(rect: Sequence[float]) -> RectTuple:
    x0, y0, x1, y1 = float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _rect_intersection(r1: RectTuple, r2: RectTuple) -> tuple[float, RectTuple]:
    x0 = max(r1[0], r2[0])
    y0 = max(r1[1], r2[1])
    x1 = min(r1[2], r2[2])
    y1 = min(r1[3], r2[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0, (0.0, 0.0, 0.0, 0.0)
    return (x1 - x0) * (y1 - y0), (x0, y0, x1, y1)


def _rect_intersects_padded(r1: RectTuple, r2: RectTuple, pad: float = 0.0) -> bool:
    return not (
        r1[2] + pad <= r2[0]
        or r2[2] + pad <= r1[0]
        or r1[3] + pad <= r2[1]
        or r2[3] + pad <= r1[1]
    )


def _rect_inside_bounds(r: RectTuple, bounds: RectTuple, tol: float = 0.5) -> bool:
    return (
        r[0] >= bounds[0] - tol
        and r[1] >= bounds[1] - tol
        and r[2] <= bounds[2] + tol
        and r[3] <= bounds[3] + tol
    )


def _detect_encoding_defect(text: str) -> str | None:
    """检测替代符 \\ufffd、非法控制字符或明显乱码替代模式。"""
    if "\ufffd" in text:
        return "replacement_char_ufffd"
    for ch in text:
        code = ord(ch)
        if code == 0x00 or (0x01 <= code <= 0x08) or (0x0E <= code <= 0x1F):
            return "illegal_control_char"
    if "???" in text:
        return "question_mark_mojibake"
    return None


def _extract_layout_geometry(
    drawings: Sequence[Mapping[str, Any]],
    page_w: float,
    page_h: float,
    explicit_title_block: Sequence[float] | None,
    explicit_border: Sequence[float] | None,
) -> tuple[RectTuple, RectTuple, list[RectTuple]]:
    """从矢量路径集合识别图框、右下角标题栏并聚类生成视图轮廓框。"""
    page_area = max(1.0, page_w * page_h)
    raw_rects: list[RectTuple] = []

    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        rect = _normalize_rect((r.x0, r.y0, r.x1, r.y1) if hasattr(r, "x0") else r)
        w = rect[2] - rect[0]
        h = rect[3] - rect[1]
        if w < 1e-3 and h < 1e-3:
            continue
        raw_rects.append(rect)

    # 1. 图框边界识别（面积 >= 60% 页面面积的最大矩形）
    if explicit_border is not None:
        border_rect = _normalize_rect(explicit_border)
    else:
        border_cands = [
            r
            for r in raw_rects
            if ((r[2] - r[0]) * (r[3] - r[1])) >= 0.60 * page_area
        ]
        if border_cands:
            border_rect = max(border_cands, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
        else:
            margin = min(28.0, page_w * 0.03, page_h * 0.03)
            border_rect = (margin, margin, page_w - margin, page_h - margin)

    # 2. 右下角标题栏识别（支持显式覆盖）
    if explicit_title_block is not None:
        title_block_rect = _normalize_rect(explicit_title_block)
    else:
        tb_cands = []
        for r in raw_rects:
            area = (r[2] - r[0]) * (r[3] - r[1])
            if not (0.015 * page_area <= area <= 0.25 * page_area):
                continue
            # 位于页面右下象限且接近图框右下角
            if (
                r[0] >= page_w * 0.50
                and r[1] >= page_h * 0.65
                and abs(r[2] - border_rect[2]) <= 40.0
                and abs(r[3] - border_rect[3]) <= 40.0
            ):
                tb_cands.append(r)
        if tb_cands:
            title_block_rect = max(tb_cands, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
        else:
            title_block_rect = (
                border_rect[2] - page_w * 0.28,
                border_rect[3] - page_h * 0.14,
                border_rect[2],
                border_rect[3],
            )

    # 3. 过滤掉外图框和标题栏内部图元，对剩余矢量图形执行连通分量聚类生成视图轮廓框
    geom_rects: list[RectTuple] = []
    for r in raw_rects:
        area = (r[2] - r[0]) * (r[3] - r[1])
        # 跳过外图框及覆盖整页的大框
        if area >= 0.55 * page_area:
            continue
        # 跳过完全落在标题栏内的矩形
        inter_tb, _ = _rect_intersection(r, title_block_rect)
        if area > 1e-6 and inter_tb / area >= 0.90:
            continue
        # 若该 drawing 本身是一个组合 shape（例如包含图框+标题栏），也会落入上面 area >= 0.55*page_area 被排除
        geom_rects.append(r)

    # 若页面把图框与标题栏画进同一个 shape，导致上面 raw_rects 只有一个大组合体，
    # 则进一步细拆每个 drawing 的 items 子图元以恢复独立矩形/视图轮廓
    if not geom_rects:
        for d in drawings:
            for item in d.get("items", ()):
                op = item[0]
                sub_r: RectTuple | None = None
                if op == "re" and len(item) >= 2:
                    rr = item[1]
                    sub_r = _normalize_rect((rr.x0, rr.y0, rr.x1, rr.y1))
                elif op == "l" and len(item) >= 3:
                    p1, p2 = item[1], item[2]
                    sub_r = _normalize_rect((p1.x, p1.y, p2.x, p2.y))
                elif op == "c" and len(item) >= 5:
                    xs = [item[k].x for k in range(1, 5)]
                    ys = [item[k].y for k in range(1, 5)]
                    sub_r = _normalize_rect((min(xs), min(ys), max(xs), max(ys)))
                if sub_r is None:
                    continue
                area = (sub_r[2] - sub_r[0]) * (sub_r[3] - sub_r[1])
                if area >= 0.55 * page_area:
                    continue
                inter_tb, _ = _rect_intersection(sub_r, title_block_rect)
                if area > 1e-6 and inter_tb / area >= 0.90:
                    continue
                geom_rects.append(sub_r)

    # Union-Find 聚类相交或间距 <= cluster_pad 的矢量图元
    n = len(geom_rects)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    cluster_pad = 3.0
    indexed = sorted(range(n), key=lambda k: geom_rects[k][0])
    for ii in range(n):
        idx_i = indexed[ii]
        ri = geom_rects[idx_i]
        for jj in range(ii + 1, n):
            idx_j = indexed[jj]
            rj = geom_rects[idx_j]
            if rj[0] > ri[2] + cluster_pad:
                break
            if _rect_intersects_padded(ri, rj, pad=cluster_pad):
                _union(idx_i, idx_j)

    clusters: dict[int, list[RectTuple]] = {}
    for k in range(n):
        clusters.setdefault(_find(k), []).append(geom_rects[k])

    view_boxes: list[RectTuple] = []
    for rects in clusters.values():
        x0 = min(r[0] for r in rects)
        y0 = min(r[1] for r in rects)
        x1 = max(r[2] for r in rects)
        y1 = max(r[3] for r in rects)
        w = x1 - x0
        h = y1 - y0
        if w >= 25.0 and h >= 25.0 and (w * h) >= 900.0:
            view_boxes.append((round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)))

    view_boxes.sort(key=lambda r: (r[1], r[0]))
    return (
        tuple(round(v, 2) for v in border_rect),  # type: ignore[return-value]
        tuple(round(v, 2) for v in title_block_rect),  # type: ignore[return-value]
        view_boxes,
    )


def audit_drawing_pdf(
    pdf_path: Union[str, Path],
    *,
    title_block_rect: Sequence[float] | None = None,
    border_rect: Sequence[float] | None = None,
    page_index: int = 0,
    min_overlap_area_pt2: float = 2.0,
) -> dict[str, Any]:
    """审计矢量工程图 PDF：提取标注与视图轮廓框并执行 Sweep-Line 四类缺陷检测。"""
    t0 = time.perf_counter()
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF file not found: {path}")

    doc = pymupdf.open(str(path))
    try:
        if page_index < 0 or page_index >= len(doc):
            raise IndexError(f"page_index {page_index} out of range (pages={len(doc)})")
        page = doc[page_index]
        w_pt = float(page.rect.width)
        h_pt = float(page.rect.height)

        drawings = page.get_drawings()
        detected_border, detected_tb, view_boxes = _extract_layout_geometry(
            drawings, w_pt, h_pt, title_block_rect, border_rect
        )

        # 提取所有文本 span
        text_dict = page.get_text("dict")
        annotations: list[dict[str, Any]] = []
        encoding_defects: list[dict[str, Any]] = []
        span_counter = 0

        for block in text_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for sp in line.get("spans", []):
                    raw_txt = sp.get("text", "")
                    txt = raw_txt.strip()
                    bbox = _normalize_rect(sp["bbox"])
                    bbox_list = [round(v, 2) for v in bbox]

                    if not txt:
                        continue

                    enc_reason = _detect_encoding_defect(txt)
                    if enc_reason is not None:
                        encoding_defects.append(
                            {
                                "id": f"enc_{span_counter}",
                                "text": txt,
                                "bbox": bbox_list,
                                "reason": enc_reason,
                                "font": sp.get("font", ""),
                            }
                        )

                    # 排除右下角标题栏内部文字（仅当重叠面积占标注自身面积 >= 85% 时才跳过）
                    inter_tb, _ = _rect_intersection(bbox, detected_tb)
                    ann_area = max(0.0, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
                    if ann_area > 0.0 and (inter_tb / ann_area) >= 0.85:
                        continue

                    span_counter += 1
                    annotations.append(
                        {
                            "id": f"ann_{span_counter}",
                            "text": txt,
                            "bbox": bbox_list,
                            "fontsize": round(float(sp.get("size", 0.0)), 2),
                            "font": sp.get("font", ""),
                        }
                    )
    finally:
        doc.close()

    # 1. Sweep-Line 检测 dim_dim_overlap
    dim_dim_overlaps: list[dict[str, Any]] = []
    sorted_anns = sorted(annotations, key=lambda a: a["bbox"][0])
    for i in range(len(sorted_anns)):
        a1 = sorted_anns[i]
        b1 = tuple(a1["bbox"])
        area1 = max(1e-6, (b1[2] - b1[0]) * (b1[3] - b1[1]))
        for j in range(i + 1, len(sorted_anns)):
            a2 = sorted_anns[j]
            b2 = tuple(a2["bbox"])
            if b2[0] >= b1[2]:
                break  # X 轴 Sweep-Line 剪枝
            inter_area, ibox = _rect_intersection(b1, b2)
            if inter_area >= min_overlap_area_pt2:
                area2 = max(1e-6, (b2[2] - b2[0]) * (b2[3] - b2[1]))
                iou = inter_area / (area1 + area2 - inter_area)
                dim_dim_overlaps.append(
                    {
                        "id_a": a1["id"],
                        "id_b": a2["id"],
                        "text_a": a1["text"],
                        "text_b": a2["text"],
                        "pair": sorted([a1["text"], a2["text"]]),
                        "bbox_a": a1["bbox"],
                        "bbox_b": a2["bbox"],
                        "overlap_area_pt2": round(inter_area, 2),
                        "iou": round(iou, 4),
                        "intersection_box": [round(v, 2) for v in ibox],
                    }
                )

    # 2. Sweep-Line 检测 dim_view_overlap（标注压盖视图几何轮廓框）
    dim_view_overlaps: list[dict[str, Any]] = []
    sorted_views = sorted(enumerate(view_boxes), key=lambda kv: kv[1][0])
    for ann in sorted_anns:
        ab = tuple(ann["bbox"])
        for v_idx, vb in sorted_views:
            if vb[0] >= ab[2]:
                break
            if vb[2] <= ab[0]:
                continue
            inter_area, ibox = _rect_intersection(ab, vb)
            if inter_area >= min_overlap_area_pt2:
                dim_view_overlaps.append(
                    {
                        "annotation_id": ann["id"],
                        "text": ann["text"],
                        "annotation_bbox": ann["bbox"],
                        "view_index": v_idx,
                        "view_bbox": list(vb),
                        "overlap_area_pt2": round(inter_area, 2),
                        "intersection_box": [round(v, 2) for v in ibox],
                    }
                )

    # 3. 检测 out_of_border（标注越出有效图框）
    out_of_border: list[dict[str, Any]] = []
    for ann in annotations:
        ab = tuple(ann["bbox"])
        if not _rect_inside_bounds(ab, detected_border, tol=0.5):
            out_of_border.append(
                {
                    "annotation_id": ann["id"],
                    "text": ann["text"],
                    "bbox": ann["bbox"],
                    "border_rect": list(detected_border),
                }
            )

    total_defects = (
        len(dim_dim_overlaps)
        + len(dim_view_overlaps)
        + len(out_of_border)
        + len(encoding_defects)
    )

    return {
        "page_index": page_index,
        "page_size_pt": [round(w_pt, 2), round(h_pt, 2)],
        "border_rect": list(detected_border),
        "title_block_rect": list(detected_tb),
        "view_boxes": [list(v) for v in view_boxes],
        "vector_drawings_count": len(drawings),
        "extracted_annotation_count": len(annotations),
        "annotations": annotations,
        "defects": {
            "dim_dim_overlap": dim_dim_overlaps,
            "dim_view_overlap": dim_view_overlaps,
            "out_of_border": out_of_border,
            "cjk_or_encoding_defect": encoding_defects,
        },
        "summary": {
            "total_defects": total_defects,
            "dim_dim_overlap_count": len(dim_dim_overlaps),
            "dim_view_overlap_count": len(dim_view_overlaps),
            "out_of_border_count": len(out_of_border),
            "cjk_or_encoding_defect_count": len(encoding_defects),
            "passed": total_defects == 0,
        },
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


# =============================================================================
# 2D 标注防碰撞排版求解器
# =============================================================================
def _count_layout_conflicts(
    boxes: list[RectTuple],
    obstacles: list[RectTuple],
    sheet_bounds: RectTuple,
    min_overlap_area_pt2: float = 1e-4,
) -> tuple[int, int, int]:
    """统计 (dim_dim_overlaps, dim_obstacle_overlaps, out_of_bounds)。"""
    dim_dim = 0
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            area, _ = _rect_intersection(boxes[i], boxes[j])
            if area > min_overlap_area_pt2:
                dim_dim += 1

    dim_obs = 0
    for b in boxes:
        for obs in obstacles:
            area, _ = _rect_intersection(b, obs)
            if area > min_overlap_area_pt2:
                dim_obs += 1

    oob = 0
    for b in boxes:
        if not _rect_inside_bounds(b, sheet_bounds, tol=1e-3):
            oob += 1

    return dim_dim, dim_obs, oob


def _is_box_conflict_free(
    cand: RectTuple,
    other_boxes: list[RectTuple],
    obstacles: list[RectTuple],
    sheet_bounds: RectTuple,
    margin_pt: float,
    obs_pad: float,
) -> bool:
    if (
        cand[0] < sheet_bounds[0] + margin_pt - 1e-6
        or cand[1] < sheet_bounds[1] + margin_pt - 1e-6
        or cand[2] > sheet_bounds[2] - margin_pt + 1e-6
        or cand[3] > sheet_bounds[3] - margin_pt + 1e-6
    ):
        return False
    for obs in obstacles:
        if _rect_intersects_padded(cand, obs, pad=obs_pad):
            return False
    for ob in other_boxes:
        if _rect_intersects_padded(cand, ob, pad=obs_pad):
            return False
    return True


def solve_annotation_layout(
    annotations: Sequence[Mapping[str, Any]],
    view_obstacles: Sequence[Any],
    sheet_bounds: Sequence[float],
    margin_pt: float = 6.0,
) -> dict[str, Any]:
    """2D 工程图标注防碰撞排版求解器（确定性最小位移多方向搜索 + 障碍推离）。"""
    t0 = time.perf_counter()
    bounds = _normalize_rect(sheet_bounds)
    margin = max(0.0, float(margin_pt))

    obstacles: list[RectTuple] = []
    for ob in view_obstacles:
        if isinstance(ob, Mapping):
            obstacles.append(_normalize_rect(ob["bbox"]))
        else:
            obstacles.append(_normalize_rect(ob))

    items: list[dict[str, Any]] = []
    for idx, ann in enumerate(annotations):
        aid = str(ann.get("id", f"ann_{idx + 1}"))
        bbox = _normalize_rect(ann["bbox"])
        items.append({"id": aid, "orig": bbox, "curr": bbox})

    orig_boxes = [it["orig"] for it in items]
    b_dd, b_do, b_oob = _count_layout_conflicts(orig_boxes, obstacles, bounds)
    before_overlaps = b_dd + b_do + b_oob

    def _box_has_conflict(idx: int, curr_boxes: list[RectTuple]) -> bool:
        b = curr_boxes[idx]
        if not _rect_inside_bounds(b, bounds, tol=-margin + 1e-6):
            return True
        for obs in obstacles:
            if _rect_intersects_padded(b, obs, pad=0.0):
                return True
        for j, ob in enumerate(curr_boxes):
            if j != idx and _rect_intersects_padded(b, ob, pad=0.0):
                return True
        return False

    # 将无冲突标注优先锁定，对冲突标注按冲突数降序确定性求解最小位移
    curr_boxes = list(orig_boxes)
    locked = [not _box_has_conflict(i, curr_boxes) for i in range(len(items))]

    # 对两两冲突对，若双方最初都不与障碍碰撞且不越界，保留第一项不动，仅移第二项以最小化总位移
    for i in range(len(items)):
        if locked[i]:
            continue
        bi = curr_boxes[i]
        obs_hit = any(_rect_intersects_padded(bi, obs, pad=0.0) for obs in obstacles)
        oob_hit = not _rect_inside_bounds(bi, bounds, tol=-margin + 1e-6)
        if not obs_hit and not oob_hit:
            # 仅与后方某标注冲突且与所有已锁定标注无冲突 -> 可锁定自身作为锚
            if not any(
                locked[j] and _rect_intersects_padded(bi, curr_boxes[j], pad=0.0)
                for j in range(len(items))
            ):
                locked[i] = True

    def _find_min_displacement(idx: int, fixed_boxes: list[RectTuple]) -> RectTuple:
        ox0, oy0, ox1, oy1 = items[idx]["orig"]
        w = ox1 - ox0
        h = oy1 - oy0

        min_x = bounds[0] + margin
        max_x = max(min_x, bounds[2] - margin - w)
        min_y = bounds[1] + margin
        max_y = max(min_y, bounds[3] - margin - h)

        # 基础钳制点（将越界标注拉回图框内部）
        base_x = max(min_x, min(max_x, ox0))
        base_y = max(min_y, min(max_y, oy0))

        # 构造精准贴边候选位（针对每一个相交的障碍框或已放标注，生成上下左右刚好推开 margin 的位置）
        smart_cands: list[tuple[float, float]] = [(base_x, base_y)]
        all_blockers = obstacles + fixed_boxes
        for bx0, by0, bx1, by1 in all_blockers:
            if _rect_intersects_padded((base_x, base_y, base_x + w, base_y + h), (bx0, by0, bx1, by1), pad=margin):
                smart_cands.append((base_x, by0 - h - margin))  # 推至上方
                smart_cands.append((base_x, by1 + margin))      # 推至下方
                smart_cands.append((bx0 - w - margin, base_y))  # 推至左侧
                smart_cands.append((bx1 + margin, base_y))      # 推至右侧
                # 四个角点推离
                smart_cands.append((bx0 - w - margin, by0 - h - margin))
                smart_cands.append((bx1 + margin, by0 - h - margin))
                smart_cands.append((bx0 - w - margin, by1 + margin))
                smart_cands.append((bx1 + margin, by1 + margin))

        # 多方向确定性放射搜索候选位
        directions = [
            (0.0, -1.0), (0.0, 1.0), (-1.0, 0.0), (1.0, 0.0),
            (-0.7071, -0.7071), (0.7071, -0.7071), (-0.7071, 0.7071), (0.7071, 0.7071),
            (0.3827, -0.9239), (-0.3827, -0.9239), (0.3827, 0.9239), (-0.3827, 0.9239),
            (0.9239, -0.3827), (0.9239, 0.3827), (-0.9239, -0.3827), (-0.9239, 0.3827),
        ]
        radii = (
            6.0, 12.0, 18.0, 26.0, 36.0, 48.0, 64.0, 84.0, 110.0,
            140.0, 180.0, 230.0, 290.0, 360.0, 450.0,
        )
        for r in radii:
            for ux, uy in directions:
                smart_cands.append((base_x + ux * r, base_y + uy * r))

        # 依次尝试严格间距 margin -> 宽松间距 2.0 -> 零重叠 0.5
        for pad_try in (margin, min(2.0, margin), 0.5):
            best_box: RectTuple | None = None
            best_dist = float("inf")
            for cx0, cy0 in smart_cands:
                clamped_x = max(min_x, min(max_x, cx0))
                clamped_y = max(min_y, min(max_y, cy0))
                cand = (clamped_x, clamped_y, clamped_x + w, clamped_y + h)
                if not _is_box_conflict_free(cand, fixed_boxes, obstacles, bounds, margin, pad_try):
                    continue
                dist = math.hypot(clamped_x - ox0, clamped_y - oy0)
                if dist < best_dist - 1e-6:
                    best_dist = dist
                    best_box = cand
            if best_box is not None:
                return best_box

        # 全局确定性网格兜底搜索（保证任何合法空位都能被找到）
        step_x = max(12.0, min(w * 0.5, 28.0))
        step_y = max(10.0, min(h * 0.75, 20.0))
        best_box = None
        best_dist = float("inf")
        y_cur = min_y
        while y_cur <= max_y + 1e-6:
            x_cur = min_x
            while x_cur <= max_x + 1e-6:
                cand = (x_cur, y_cur, x_cur + w, y_cur + h)
                if _is_box_conflict_free(cand, fixed_boxes, obstacles, bounds, margin, 0.5):
                    dist = math.hypot(x_cur - ox0, y_cur - oy0)
                    if dist < best_dist - 1e-6:
                        best_dist = dist
                        best_box = cand
                x_cur += step_x
            y_cur += step_y

        if best_box is not None:
            return best_box
        return (base_x, base_y, base_x + w, base_y + h)

    # 先收集已锁定标注，然后逐个求解未锁定标注并加入已放置集合
    placed_boxes: list[RectTuple] = [curr_boxes[i] for i in range(len(items)) if locked[i]]
    movable_indices = [i for i in range(len(items)) if not locked[i]]

    for idx in movable_indices:
        new_box = _find_min_displacement(idx, placed_boxes)
        curr_boxes[idx] = new_box
        placed_boxes.append(new_box)

    # 第二轮松弛校验：若仍有极少数残余冲突，再尝试单独移位消除
    for _ in range(2):
        a_dd, a_do, a_oob = _count_layout_conflicts(curr_boxes, obstacles, bounds)
        if a_dd + a_do + a_oob == 0:
            break
        for idx in range(len(items)):
            others = [curr_boxes[j] for j in range(len(items)) if j != idx]
            if not _is_box_conflict_free(curr_boxes[idx], others, obstacles, bounds, margin, 0.0):
                curr_boxes[idx] = _find_min_displacement(idx, others)

    a_dd, a_do, a_oob = _count_layout_conflicts(curr_boxes, obstacles, bounds)
    after_overlaps = a_dd + a_do + a_oob

    placements: list[dict[str, Any]] = []
    total_disp = 0.0
    max_disp = 0.0
    for i, it in enumerate(items):
        ox0, oy0, ox1, oy1 = it["orig"]
        nx0, ny0, nx1, ny1 = curr_boxes[i]
        dx = nx0 - ox0
        dy = ny0 - oy0
        disp = math.hypot(dx, dy)
        total_disp += disp
        if disp > max_disp:
            max_disp = disp
        placements.append(
            {
                "id": it["id"],
                "dx": round(dx, 2),
                "dy": round(dy, 2),
                "old_bbox": [round(v, 2) for v in (ox0, oy0, ox1, oy1)],
                "new_bbox": [round(v, 2) for v in (nx0, ny0, nx1, ny1)],
                "moved": disp > 1e-4,
            }
        )

    return {
        "solved": after_overlaps == 0,
        "before_overlaps": before_overlaps,
        "after_overlaps": after_overlaps,
        "before_dim_dim_overlaps": b_dd,
        "before_dim_obstacle_overlaps": b_do,
        "before_out_of_bounds": b_oob,
        "after_dim_dim_overlaps": a_dd,
        "after_dim_obstacle_overlaps": a_do,
        "after_out_of_bounds": a_oob,
        "total_displacement_pt": round(total_disp, 2),
        "max_displacement_pt": round(max_disp, 2),
        "placements": placements,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }

"""v0.6.0 阶段 2：B-Rep 面-边邻接拓扑图提取、几何语义选边/选面与导入 STEP 特征识别。"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from .sw_connect import get_com_member
    from .sw_part import _callout_variant
except ImportError:
    from sw_connect import get_com_member
    from sw_part import _callout_variant


def _safe_call(obj: Any, attr: str, *args: Any, default: Any = None) -> Any:
    try:
        return get_com_member(obj, attr, *args, default=default)
    except Exception:
        return default


def extract_brep_graph(model: Any, body_index: Optional[int] = None) -> Dict[str, Any]:
    """提取模型 B-Rep 面-边邻接拓扑图（faces, edges, adjacency）。"""
    bodies = list(_safe_call(model, "GetBodies2", 0, False, default=[]) or [])
    faces_out: List[Dict[str, Any]] = []
    edges_out: List[Dict[str, Any]] = []
    adjacency: List[Dict[str, int]] = []

    for b_idx, body in enumerate(bodies):
        if body_index is not None and b_idx != body_index:
            continue
        raw_faces = list(_safe_call(body, "GetFaces", default=[]) or [])
        face_id_map: Dict[int, int] = {}

        for f_idx, face in enumerate(raw_faces):
            surf = _safe_call(face, "GetSurface", default=None)
            is_plane = bool(_safe_call(surf, "IsPlane", default=False)) if surf is not None else False
            is_cyl = bool(_safe_call(surf, "IsCylinder", default=False)) if surf is not None else False
            area_m2 = float(_safe_call(face, "GetArea", default=0.0) or 0.0)
            normal = _safe_call(face, "Normal", default=None)
            normal_vec = [round(float(v), 6) for v in normal[:3]] if normal and len(normal) >= 3 else None

            fid = len(faces_out)
            face_id_map[id(face)] = fid
            faces_out.append({
                "face_id": fid,
                "body_index": b_idx,
                "face_index": f_idx,
                "surface_type": "plane" if is_plane else ("cylinder" if is_cyl else "other"),
                "area_mm2": round(area_m2 * 1e6, 6),
                "normal": normal_vec,
            })

        raw_edges = list(_safe_call(body, "GetEdges", default=[]) or [])
        for e_idx, edge in enumerate(raw_edges):
            cp = list(_safe_call(edge, "GetCurveParams2", default=[]) or [])
            len_m = _safe_call(edge, "GetLength", default=None)
            is_circle = bool(len(cp) > 6 and abs(float(cp[6])) > 1e-9)
            eid = len(edges_out)
            edges_out.append({
                "edge_id": eid,
                "body_index": b_idx,
                "edge_index": e_idx,
                "length_mm": round(float(len_m) * 1000.0, 6) if len_m is not None else None,
                "is_circle": is_circle,
            })
            adj_faces = list(_safe_call(edge, "GetTwoAdjacentFaces2", default=[]) or [])
            for af in adj_faces:
                fid = face_id_map.get(id(af))
                if fid is not None:
                    adjacency.append({"face_id": fid, "edge_id": eid})

    return {
        "status": "ok",
        "body_count": len(bodies),
        "face_count": len(faces_out),
        "edge_count": len(edges_out),
        "faces": faces_out,
        "edges": edges_out,
        "adjacency": adjacency,
    }


def select_face_by_semantics(
    model: Any,
    normal_dir: Optional[Sequence[float]] = None,
    surface_type: Optional[str] = None,
    min_area_mm2: Optional[float] = None,
    clear_first: bool = True,
) -> Optional[Dict[str, Any]]:
    """按几何语义（法向、曲面类型、最小面积）选中最佳匹配面，零索引盲猜。"""
    bodies = list(_safe_call(model, "GetBodies2", 0, False, default=[]) or [])
    target_norm = None
    if normal_dir is not None and len(normal_dir) >= 3:
        mag = math.sqrt(sum(float(x) ** 2 for x in normal_dir[:3]))
        if mag > 1e-12:
            target_norm = [float(x) / mag for x in normal_dir[:3]]

    best_face = None
    best_score = -1e9
    best_meta: Optional[Dict[str, Any]] = None

    for b_idx, body in enumerate(bodies):
        for f_idx, face in enumerate(_safe_call(body, "GetFaces", default=[]) or []):
            surf = _safe_call(face, "GetSurface", default=None)
            is_plane = bool(_safe_call(surf, "IsPlane", default=False)) if surf is not None else False
            is_cyl = bool(_safe_call(surf, "IsCylinder", default=False)) if surf is not None else False
            stype = "plane" if is_plane else ("cylinder" if is_cyl else "other")
            if surface_type and stype != surface_type:
                continue

            area_mm2 = float(_safe_call(face, "GetArea", default=0.0) or 0.0) * 1e6
            if min_area_mm2 is not None and area_mm2 < float(min_area_mm2):
                continue

            normal = _safe_call(face, "Normal", default=None)
            score = area_mm2 * 0.01
            if target_norm is not None:
                if not normal or len(normal) < 3:
                    continue
                dot = sum(float(normal[i]) * target_norm[i] for i in range(3))
                if dot < 0.7:
                    continue
                score += dot * 100.0

            if score > best_score:
                best_score = score
                best_face = face
                best_meta = {"body_index": b_idx, "face_index": f_idx, "surface_type": stype, "area_mm2": round(area_mm2, 4)}

    if best_face is None:
        return None
    if clear_first:
        model.ClearSelection2(True)
    try:
        best_face.Select4(not clear_first, _callout_variant())
    except Exception:
        best_face.Select2(not clear_first, 0)
    return best_meta


def recognize_step_features(model: Any) -> Dict[str, Any]:
    """对导入的 STEP/中性实体进行 B-Rep 几何特征识别（平面、圆柱孔/轴候选等）。"""
    graph = extract_brep_graph(model)
    planes = [f for f in graph["faces"] if f["surface_type"] == "plane"]
    cylinders = [f for f in graph["faces"] if f["surface_type"] == "cylinder"]
    circular_edges = [e for e in graph["edges"] if e["is_circle"]]
    return {
        "status": "ok",
        "face_count": graph["face_count"],
        "edge_count": graph["edge_count"],
        "recognized": {
            "planar_faces": len(planes),
            "cylindrical_faces": len(cylinders),
            "circular_edges": len(circular_edges),
            "hole_or_boss_candidates": len(cylinders),
        },
    }

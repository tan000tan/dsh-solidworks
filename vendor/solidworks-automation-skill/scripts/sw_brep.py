"""v0.6.0 阶段 2：B-Rep 面-边邻接拓扑图提取、几何语义选边/选面与导入 STEP 特征识别。"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from .sw_connect import get_com_member
    from .sw_part import _callout_variant
    from .sw_edge_select import _select_edge, filter_edges, iter_model_edges
except ImportError:
    from sw_connect import get_com_member
    from sw_part import _callout_variant
    from sw_edge_select import _select_edge, filter_edges, iter_model_edges


def _safe_call(obj: Any, attr: str, *args: Any, default: Any = None) -> Any:
    try:
        return get_com_member(obj, attr, *args, default=default)
    except Exception:
        return default


def _face_persist_key(model: Any, face: Any) -> Optional[Tuple[str, Any]]:
    """提取面的二级稳定键：合法非零整数 GetFaceId 或 GetPersistReference3 字节键。"""
    raw_fid = _safe_call(face, "GetFaceId", default=None)
    if isinstance(raw_fid, int) and not isinstance(raw_fid, bool) and raw_fid != 0:
        return ("face_id", raw_fid)
    ext = _safe_call(model, "Extension", default=None)
    if ext is not None:
        raw_ref = _safe_call(ext, "GetPersistReference3", face, default=None)
        if isinstance(raw_ref, (bytes, bytearray, memoryview)) and len(raw_ref) > 0:
            return ("persist_ref", bytes(raw_ref))
        if isinstance(raw_ref, (list, tuple)) and len(raw_ref) > 0 and all(isinstance(x, int) and not isinstance(x, bool) for x in raw_ref):
            return ("persist_ref", tuple(raw_ref))
    return None


def _normalize_vec3(vec: Any) -> Optional[List[float]]:
    """归一化三维向量，零向量或非法输入返回 None。"""
    if not isinstance(vec, (list, tuple)) or len(vec) < 3:
        return None
    try:
        vals = [float(vec[0]), float(vec[1]), float(vec[2])]
    except (TypeError, ValueError):
        return None
    mag = math.sqrt(sum(v * v for v in vals))
    if mag < 1e-12:
        return None
    return [round(v / mag, 6) for v in vals]


def _extract_face_normal(face: Any, surf: Any = None) -> Optional[List[float]]:
    """优先从 ISurface.PlaneParams[0:3] 提取法向并按 FaceInSurfaceSense() 校正外法向；不可用时兜底 face.Normal。"""
    if surf is None:
        surf = _safe_call(face, "GetSurface", default=None)
    if surf is not None and bool(_safe_call(surf, "IsPlane", default=False)):
        for attr in ("PlaneParams", "GetPlaneParams"):
            params = _safe_call(surf, attr, default=None)
            if isinstance(params, (list, tuple)) and len(params) >= 6:
                # SolidWorks API: PlaneParams = [nx, ny, nz, rootX, rootY, rootZ]
                norm = _normalize_vec3(params[0:3])
                if norm is None:
                    # 仅在 [0:3] 严格为零向量时兼容旧测试桩数据
                    norm = _normalize_vec3(params[3:6])
                if norm is not None:
                    sense = _safe_call(face, "FaceInSurfaceSense", default=None)
                    if isinstance(sense, bool) and sense:
                        norm = [round(-v, 6) if v != 0.0 else 0.0 for v in norm]
                    return norm
    raw_norm = _safe_call(face, "Normal", default=None)
    return _normalize_vec3(raw_norm)


def _extract_edge_geometry(edge: Any) -> Dict[str, Any]:
    """分级提取边线圆边判定、直径与长度，兼容晚绑定 COM 缺失。"""
    curve = _safe_call(edge, "GetCurve", default=None)
    cp = list(_safe_call(edge, "GetCurveParams2", default=[]) or [])

    is_circle_curve = _safe_call(curve, "IsCircle", default=None) if curve is not None else None
    circle_params = _safe_call(curve, "CircleParams", default=None) if curve is not None else None

    radius_m: Optional[float] = None
    if isinstance(circle_params, (list, tuple)) and len(circle_params) >= 7:
        try:
            r_cand = abs(float(circle_params[6]))
            if r_cand > 1e-9:
                radius_m = r_cand
        except (TypeError, ValueError):
            pass
    if radius_m is None and len(cp) > 6:
        try:
            r_cand = abs(float(cp[6]))
            if r_cand > 1e-9:
                radius_m = r_cand
        except (TypeError, ValueError):
            pass

    if isinstance(is_circle_curve, bool):
        is_circle = is_circle_curve
    else:
        is_circle = radius_m is not None

    diameter_mm = round(radius_m * 2.0 * 1000.0, 6) if (is_circle and radius_m is not None) else None

    length_mm: Optional[float] = None
    len_m = _safe_call(edge, "GetLength", default=None)
    if len_m is not None:
        try:
            len_val = float(len_m)
            if len_val > 0.0:
                length_mm = round(len_val * 1000.0, 6)
        except (TypeError, ValueError):
            pass

    if length_mm is None and curve is not None:
        start_param = end_param = None
        end_params = _safe_call(curve, "GetEndParams", default=None)
        if isinstance(end_params, (list, tuple)) and len(end_params) >= 2:
            try:
                start_param, end_param = float(end_params[0]), float(end_params[1])
            except (TypeError, ValueError):
                start_param = end_param = None
        elif len(cp) >= 11:
            try:
                start_param, end_param = float(cp[9]), float(cp[10])
            except (TypeError, ValueError):
                start_param = end_param = None
        if start_param is not None and end_param is not None:
            l3 = _safe_call(curve, "GetLength3", start_param, end_param, default=None)
            if l3 is not None:
                try:
                    l3_val = float(l3)
                    if l3_val > 0.0:
                        length_mm = round(l3_val * 1000.0, 6)
                except (TypeError, ValueError):
                    pass

    start_pt = _safe_call(_safe_call(edge, "GetStartVertex", default=None), "GetPoint", default=None)
    end_pt = _safe_call(_safe_call(edge, "GetEndVertex", default=None), "GetPoint", default=None)
    has_pts = (
        isinstance(start_pt, (list, tuple)) and len(start_pt) >= 3
        and isinstance(end_pt, (list, tuple)) and len(end_pt) >= 3
    )

    if length_mm is None and is_circle and radius_m is not None:
        is_closed = True
        if has_pts:
            try:
                gap = math.sqrt(sum((float(end_pt[i]) - float(start_pt[i])) ** 2 for i in range(3)))
                is_closed = gap < 1e-6
            except (TypeError, ValueError):
                pass
        if is_closed:
            length_mm = round(math.pi * (radius_m * 2.0) * 1000.0, 6)

    if length_mm is None and has_pts:
        try:
            dist_m = math.sqrt(sum((float(end_pt[i]) - float(start_pt[i])) ** 2 for i in range(3)))
            if dist_m > 0.0:
                length_mm = round(dist_m * 1000.0, 6)
        except (TypeError, ValueError):
            pass

    return {
        "length_mm": length_mm,
        "is_circle": is_circle,
        "diameter_mm": diameter_mm,
    }


def _face_geom_fingerprint(face: Any, body_index: int) -> Tuple[Any, ...]:
    """提取面的三级几何指纹：(body_index, surface_type, round(area_mm2, 4), normal_tuple[, box6_tuple])。"""
    surf = _safe_call(face, "GetSurface", default=None)
    is_plane = bool(_safe_call(surf, "IsPlane", default=False)) if surf is not None else False
    is_cyl = bool(_safe_call(surf, "IsCylinder", default=False)) if surf is not None else False
    stype = "plane" if is_plane else ("cylinder" if is_cyl else "other")
    area_mm2 = round(float(_safe_call(face, "GetArea", default=0.0) or 0.0) * 1e6, 4)
    normal_vec = _extract_face_normal(face, surf=surf)
    normal_tuple = tuple(round(float(v), 5) for v in normal_vec[:3]) if normal_vec is not None else None
    box = _safe_call(face, "GetBox", default=None)
    if isinstance(box, (list, tuple)) and len(box) >= 6:
        try:
            box6_tuple = tuple(round(float(v), 6) for v in box[:6])
            return (body_index, stype, area_mm2, normal_tuple, box6_tuple)
        except Exception:
            pass
    return (body_index, stype, area_mm2, normal_tuple)


def _register_unique_key(mapping: Dict[Any, Optional[int]], key: Any, fid: int) -> None:
    """向映射表写入唯一键；若同一键对应 >=2 个面则标记为 None（ambiguous），绝不静默覆盖。"""
    if key in mapping:
        if mapping[key] != fid:
            mapping[key] = None
    else:
        mapping[key] = fid


def extract_brep_graph(model: Any, body_index: Optional[int] = None) -> Dict[str, Any]:
    """提取模型 B-Rep 面-边邻接拓扑图（faces, edges, adjacency）。"""
    bodies = list(_safe_call(model, "GetBodies2", 0, False, default=[]) or [])
    faces_out: List[Dict[str, Any]] = []
    edges_out: List[Dict[str, Any]] = []
    adjacency: List[Dict[str, int]] = []
    ambiguous_adjacency_count = 0
    degraded_edge_count = 0

    for b_idx, body in enumerate(bodies):
        if body_index is not None and b_idx != body_index:
            continue
        raw_faces = list(_safe_call(body, "GetFaces", default=[]) or [])
        face_id_by_pyid: Dict[int, int] = {}
        face_id_by_persist: Dict[Tuple[str, Any], Optional[int]] = {}
        face_id_by_fp: Dict[Tuple[Any, ...], Optional[int]] = {}

        for f_idx, face in enumerate(raw_faces):
            surf = _safe_call(face, "GetSurface", default=None)
            is_plane = bool(_safe_call(surf, "IsPlane", default=False)) if surf is not None else False
            is_cyl = bool(_safe_call(surf, "IsCylinder", default=False)) if surf is not None else False
            area_m2 = float(_safe_call(face, "GetArea", default=0.0) or 0.0)
            normal_vec = _extract_face_normal(face, surf=surf)

            fid = len(faces_out)
            face_id_by_pyid[id(face)] = fid
            pkey = _face_persist_key(model, face)
            if pkey is not None:
                _register_unique_key(face_id_by_persist, pkey, fid)
            fp = _face_geom_fingerprint(face, b_idx)
            _register_unique_key(face_id_by_fp, fp, fid)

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
            edge_geom = _extract_edge_geometry(edge)
            if edge_geom["length_mm"] is None:
                degraded_edge_count += 1
            eid = len(edges_out)
            edge_entry: Dict[str, Any] = {
                "edge_id": eid,
                "body_index": b_idx,
                "edge_index": e_idx,
                "length_mm": edge_geom["length_mm"],
                "is_circle": edge_geom["is_circle"],
            }
            if edge_geom["diameter_mm"] is not None:
                edge_entry["diameter_mm"] = edge_geom["diameter_mm"]
            edges_out.append(edge_entry)
            adj_faces = list(_safe_call(edge, "GetTwoAdjacentFaces2", default=[]) or [])
            for af in adj_faces:
                # 1. 一级：id(face) 快路径
                fid = face_id_by_pyid.get(id(af))
                ambiguous = False
                # 2. 二级：合法整数 GetFaceId / GetPersistReference3 字节键
                if fid is None:
                    pkey = _face_persist_key(model, af)
                    if pkey is not None and pkey in face_id_by_persist:
                        cand = face_id_by_persist[pkey]
                        if cand is None:
                            ambiguous = True
                        else:
                            fid = cand
                # 3. 三级：几何指纹（含可选 GetBox 6 坐标）
                if fid is None and not ambiguous:
                    fp = _face_geom_fingerprint(af, b_idx)
                    if fp in face_id_by_fp:
                        cand = face_id_by_fp[fp]
                        if cand is None:
                            ambiguous = True
                        else:
                            fid = cand
                if ambiguous:
                    ambiguous_adjacency_count += 1
                elif fid is not None:
                    adjacency.append({"face_id": fid, "edge_id": eid})

    return {
        "status": "ok",
        "body_count": len(bodies),
        "face_count": len(faces_out),
        "edge_count": len(edges_out),
        "faces": faces_out,
        "edges": edges_out,
        "adjacency": adjacency,
        "ambiguous_adjacency_count": ambiguous_adjacency_count,
        "degraded_edge_count": degraded_edge_count,
    }


def select_face_by_semantics(
    model: Any,
    normal_dir: Optional[Sequence[float]] = None,
    surface_type: Optional[str] = None,
    min_area_mm2: Optional[float] = None,
    clear_first: bool = True,
    mark: int = 0,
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

            normal = _extract_face_normal(face, surf=surf)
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
    mark_val = int(mark or 0)
    try:
        if mark_val != 0:
            sm = getattr(model, "SelectionManager", None)
            if sm is not None and callable(getattr(sm, "CreateSelectData", None)):
                sd = sm.CreateSelectData()
                sd.Mark = mark_val
                best_face.Select4(not clear_first, sd)
            else:
                best_face.Select2(not clear_first, mark_val)
        else:
            best_face.Select4(not clear_first, _callout_variant())
    except Exception:
        best_face.Select2(not clear_first, mark_val)
    return best_meta


def select_edge_by_semantics(
    model: Any,
    normal_dir: Optional[Sequence[float]] = None,
    surface_type: Optional[str] = None,
    axis: str = "all",
    min_length_mm: Optional[float] = None,
    max_length_mm: Optional[float] = None,
    circular: Optional[bool] = None,
    diameter_mm: Optional[float] = None,
    convex_only: bool = False,
    concave_only: bool = False,
    body_index: Optional[int] = None,
    max_edges: int = 1,
    clear_first: bool = True,
    mark: int = 0,
) -> Dict[str, Any]:
    """按几何语义（邻接面法向/曲面类型 + 长度/轴向/圆边/凸凹）选择边线。"""
    descriptors, errors = iter_model_edges(model, body_index=body_index)
    if not descriptors:
        return {"status": "not_found", "selected_count": 0, "selected": [], "errors": errors}

    candidates, _rejected = filter_edges(
        descriptors,
        axis=axis,
        min_length_mm=min_length_mm,
        max_length_mm=max_length_mm,
        circular=circular,
        diameter_mm=diameter_mm,
        convex_only=convex_only,
        concave_only=concave_only,
    )

    target_norm = None
    if normal_dir is not None and len(normal_dir) >= 3:
        mag = math.sqrt(sum(float(x) ** 2 for x in normal_dir[:3]))
        if mag > 1e-12:
            target_norm = [float(x) / mag for x in normal_dir[:3]]

    matched: List[Dict[str, Any]] = []
    for desc in candidates:
        edge = desc.get("edge")
        if edge is None:
            continue
        if target_norm is not None or surface_type:
            adj_faces = list(_safe_call(edge, "GetTwoAdjacentFaces2", default=[]) or [])
            adj_ok = False
            for af in adj_faces:
                norm_ok = target_norm is None
                stype_ok = not surface_type
                if target_norm is not None:
                    fnorm = _extract_face_normal(af)
                    if fnorm is not None:
                        dot = sum(float(fnorm[i]) * target_norm[i] for i in range(3))
                        if dot >= 0.7:
                            norm_ok = True
                if surface_type:
                    surf = _safe_call(af, "GetSurface", default=None)
                    is_plane = bool(_safe_call(surf, "IsPlane", default=False)) if surf is not None else False
                    is_cyl = bool(_safe_call(surf, "IsCylinder", default=False)) if surf is not None else False
                    stype = "plane" if is_plane else ("cylinder" if is_cyl else "other")
                    if stype == surface_type:
                        stype_ok = True
                if norm_ok and stype_ok:
                    adj_ok = True
                    break
            if not adj_ok:
                continue
        matched.append(desc)

    if not matched:
        return {"status": "not_found", "selected_count": 0, "selected": [], "errors": errors}

    limit = max(1, int(max_edges))
    if clear_first:
        try:
            model.ClearSelection2(True)
        except Exception:
            pass

    selected_out: List[Dict[str, Any]] = []
    for desc in matched[:limit]:
        edge = desc.get("edge")
        if edge is not None and _select_edge(edge, append=len(selected_out) > 0, mark=mark):
            selected_out.append({
                "index": desc.get("index"),
                "body_index": desc.get("body_index"),
                "edge_index": desc.get("edge_index"),
                "length_mm": desc.get("length_mm"),
                "is_circle": desc.get("is_circle"),
                "diameter_mm": desc.get("diameter_mm"),
                "convexity": desc.get("convexity"),
            })

    if not selected_out:
        return {"status": "not_found", "selected_count": 0, "selected": [], "errors": errors}

    return {
        "status": "ok",
        "selected_count": len(selected_out),
        "selected": selected_out,
        "errors": errors,
    }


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

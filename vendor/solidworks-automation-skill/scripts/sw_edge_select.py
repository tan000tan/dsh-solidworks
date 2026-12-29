"""
SolidWorks 语义选边工具。

背景：SolidWorks 传统的选边方式 ``SelectByID2("Edge1", "EDGE", x, y, z, ...)``
依赖实体的"坐标魔法值"，这些坐标在模型稍作修改后就会失效，是自动化脚本最脆弱
的一环。本模块改为遍历 B-Rep 拓扑，按**几何条件**（方向、长度、位置、是否属于
某个圆柱面）挑选边线，然后通过对象自身 ``Select4`` 建立选择集——不依赖名称和
坐标字符串，模型重建后依然可用。

支持的边线筛选条件：
    axis        边线方向（"x" | "y" | "z" | "vertical" | "all"）
    min_length_mm / max_length_mm
    along_z     是否为平行于 Z 轴的竖直边
    circular    是否为圆边（配合 hole/min_diameter 用来选孔的入口边）
    diameter_mm 圆边直径（与 tolerance_mm 配合）
    position_mm 边中点必须靠近的坐标（配合 position_tolerance_mm）
    convex_only 只保留凸边（外轮廓），用于外圆角
    concave_only 只保留凹边（内角），用于内圆角
"""
from __future__ import annotations

import math

try:
    from .sw_connect import create_empty_dispatch_variant, get_com_member
except ImportError:
    from sw_connect import create_empty_dispatch_variant, get_com_member


_MM_PER_M = 1000.0

# swSelectType_e 中的边线类型
SW_SEL_EDGE = "EDGE"

_AXIS_VECTORS = {
    "x": (1.0, 0.0, 0.0),
    "y": (0.0, 1.0, 0.0),
    "z": (0.0, 0.0, 1.0),
}


def _wrap_com_object(obj):
    """@brief 若 COM 对象为裸 PyIDispatch，经 win32com.client.Dispatch 包装以暴露成员方法与属性。"""
    if obj is None:
        return None
    tname = type(obj).__name__
    tmod = getattr(type(obj), "__module__", "") or ""
    if tname == "PyIDispatch" or (tmod in ("pythoncom", "pywintypes") and hasattr(obj, "Invoke")):
        try:
            import win32com.client
            return win32com.client.Dispatch(obj)
        except Exception:
            return obj
    return obj


def _safe(obj, name, *args, default=None):
    """@brief 安全读取 COM 成员，统一经 get_com_member 兼容静态代理与裸 PyIDispatch。"""
    if obj is None:
        return default
    wrapped = _wrap_com_object(obj)
    try:
        value = get_com_member(wrapped, name, *args, default=None)
    except Exception:
        value = None
    if value is None and wrapped is not obj:
        try:
            value = get_com_member(obj, name, *args, default=None)
        except Exception:
            value = None
    return default if value is None else value


def _to_mm(values):
    """@brief 把长度序列从米换算为毫米。"""
    return [float(value) * _MM_PER_M for value in values]


def _normalize(vector):
    """@brief 归一化向量，零向量返回 None。"""
    length = math.sqrt(sum(component * component for component in vector))
    if length < 1e-12:
        return None
    return tuple(component / length for component in vector)


def _is_parallel(first, second, angle_tolerance_deg=1.0):
    """@brief 判断两个单位向量是否（反）平行。"""
    if first is None or second is None:
        return False
    dot = abs(sum(a * b for a, b in zip(first, second)))
    dot = max(-1.0, min(1.0, dot))
    return math.degrees(math.acos(dot)) <= angle_tolerance_deg


def describe_edge(edge, index=0):
    """
    读取一条边的几何描述。

    参数:
        edge: IEdge 对象。
        index: 该边在遍历顺序中的序号，仅用于标识。

    返回:
        dict，包含 length_mm / mid_point_mm / direction / is_line / is_circle /
        diameter_mm / convexity 等字段；读取失败时 errors 非空。
    """
    edge = _wrap_com_object(edge)
    descriptor = {
        "index": index,
        "length_mm": None,
        "mid_point_mm": None,
        "direction": None,
        "is_line": None,
        "is_circle": None,
        "diameter_mm": None,
        "convexity": None,
        "errors": [],
        "edge": edge,
    }

    geom = {}
    try:
        try:
            from .sw_brep import _extract_edge_geometry
        except ImportError:
            from sw_brep import _extract_edge_geometry
        geom = _extract_edge_geometry(edge) or {}
    except Exception:
        geom = {}

    curve = None
    curve_params = None
    try:
        curve = _wrap_com_object(get_com_member(edge, "GetCurve"))
        curve_params = list(get_com_member(edge, "GetCurveParams2") or [])
        is_line_val = _safe(curve, "IsLine")
        is_circle_val = _safe(curve, "IsCircle")
        descriptor["is_line"] = bool(is_line_val) if is_line_val is not None else False
        descriptor["is_circle"] = bool(is_circle_val) if is_circle_val is not None else geom.get("is_circle")
    except Exception as exc:
        descriptor["errors"].append(f"读取曲线类型失败: {exc}")
        if geom.get("is_circle") is not None:
            descriptor["is_circle"] = geom.get("is_circle")

    if geom.get("diameter_mm") is not None and descriptor["is_circle"]:
        descriptor["diameter_mm"] = geom["diameter_mm"]

    direct_len_ok = False
    try:
        raw_len = _safe(edge, "GetLength")
        if raw_len is not None:
            descriptor["length_mm"] = round(float(raw_len) * _MM_PER_M, 6)
            direct_len_ok = True
    except Exception as exc:
        if geom.get("length_mm") is None:
            descriptor["errors"].append(f"读取边长失败: {exc}")

    if not direct_len_ok and geom.get("length_mm") is not None:
        descriptor["length_mm"] = geom["length_mm"]

    # 中点优先用边的起止顶点（IEdge::GetStartVertex/GetEndVertex）；
    # 闭合圆边无顶点（返回 None），必须守卫 None 绝不调 GetPoint()。
    start_mm = end_mm = None
    try:
        start_v = _wrap_com_object(_safe(edge, "GetStartVertex"))
        end_v = _wrap_com_object(_safe(edge, "GetEndVertex"))
        if start_v is not None and end_v is not None:
            raw_start = get_com_member(start_v, "GetPoint")
            raw_end = get_com_member(end_v, "GetPoint")
            if raw_start is not None and raw_end is not None:
                start_mm = _to_mm(list(raw_start))
                end_mm = _to_mm(list(raw_end))
    except Exception as exc:
        descriptor["errors"].append(f"读取端点失败: {exc}")

    if start_mm and end_mm and len(start_mm) >= 3 and len(end_mm) >= 3:
        descriptor["mid_point_mm"] = [
            round((start_mm[axis] + end_mm[axis]) / 2.0, 6) for axis in range(3)
        ]
        if not descriptor["is_circle"]:
            descriptor["direction"] = _normalize(
                [end_mm[axis] - start_mm[axis] for axis in range(3)]
            )
            if descriptor["length_mm"] is None:
                descriptor["length_mm"] = round(
                    math.sqrt(sum((end_mm[axis] - start_mm[axis]) ** 2 for axis in range(3))),
                    6,
                )
        elif not direct_len_ok:
            # 非闭合圆弧在无 GetLength/GetLength3 时不以起止弦长冒充弧长
            gap_mm = math.sqrt(sum((end_mm[axis] - start_mm[axis]) ** 2 for axis in range(3)))
            if gap_mm >= 1e-4:
                curve_l3 = None
                try:
                    curve_obj = curve if curve is not None else _wrap_com_object(get_com_member(edge, "GetCurve"))
                    end_params = get_com_member(curve_obj, "GetEndParams") if curve_obj is not None else None
                    if isinstance(end_params, (list, tuple)) and len(end_params) >= 2:
                        curve_l3 = _safe(curve_obj, "GetLength3", float(end_params[0]), float(end_params[1]))
                except Exception:
                    curve_l3 = None
                if curve_l3 is None:
                    descriptor["length_mm"] = None

    # 闭合圆边圆心回填：CircleParams = [cx, cy, cz, ax, ay, az, radius]（单位米）
    if descriptor["is_circle"]:
        circle_params = _safe(curve, "CircleParams") if curve is not None else None
        if isinstance(circle_params, (list, tuple)):
            if descriptor["mid_point_mm"] is None and len(circle_params) >= 3:
                try:
                    descriptor["mid_point_mm"] = [
                        round(float(circle_params[axis]) * _MM_PER_M, 6) for axis in range(3)
                    ]
                except (TypeError, ValueError):
                    pass
            if len(circle_params) >= 6:
                try:
                    axis_dir = _normalize([float(circle_params[3 + axis]) for axis in range(3)])
                    if axis_dir is not None:
                        descriptor["axis_direction"] = axis_dir
                except (TypeError, ValueError):
                    pass
            if descriptor["diameter_mm"] is None and len(circle_params) >= 7:
                try:
                    radius_m = abs(float(circle_params[6]))
                    if radius_m > 1e-9:
                        descriptor["diameter_mm"] = round(radius_m * 2.0 * _MM_PER_M, 6)
                except (TypeError, ValueError):
                    pass

    # IEdge.GetCurveParams2() 返回 [startX, startY, startZ, endX, endY, endZ, ...]（单位米）。
    # 当顶点读取为空且 len(curve_params) >= 6 时，按起止点差值计算直边方向并回填中点，绝不直接拿 cp[3:6] 当方向。
    if not descriptor["is_circle"] and (start_mm is None or end_mm is None) and curve_params and len(curve_params) >= 6:
        try:
            cp_start_mm = [float(curve_params[axis]) * _MM_PER_M for axis in range(3)]
            cp_end_mm = [float(curve_params[3 + axis]) * _MM_PER_M for axis in range(3)]
            if descriptor["direction"] is None:
                descriptor["direction"] = _normalize(
                    [float(curve_params[3 + axis]) - float(curve_params[axis]) for axis in range(3)]
                )
            if descriptor["mid_point_mm"] is None:
                descriptor["mid_point_mm"] = [
                    round((cp_start_mm[axis] + cp_end_mm[axis]) / 2.0, 6) for axis in range(3)
                ]
            if descriptor["length_mm"] is None:
                seg_len = math.sqrt(sum((cp_end_mm[axis] - cp_start_mm[axis]) ** 2 for axis in range(3)))
                if seg_len > 1e-9:
                    descriptor["length_mm"] = round(seg_len, 6)
        except (TypeError, ValueError):
            pass

    if descriptor["length_mm"] is None and not descriptor["errors"]:
        descriptor["errors"].append("读取边长失败: GetLength 及兜底几何均返回 None")

    return descriptor


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _extract_curve_param_midpoint(obj):
    """读取 ICoEdge / IEdge / ICurve 参数区间中点 t_mid。"""
    for attr in ("GetCurveParams", "GetCurveParams2", "GetCurveParams3"):
        cp = _safe(obj, attr)
        if isinstance(cp, (list, tuple)):
            if len(cp) >= 8:
                try:
                    return 0.5 * (float(cp[6]) + float(cp[7]))
                except (TypeError, ValueError):
                    pass
            elif len(cp) == 2:
                try:
                    return 0.5 * (float(cp[0]) + float(cp[1]))
                except (TypeError, ValueError):
                    pass
    end_params = _safe(obj, "GetEndParams")
    if isinstance(end_params, (list, tuple)) and len(end_params) >= 2:
        try:
            return 0.5 * (float(end_params[0]) + float(end_params[1]))
        except (TypeError, ValueError):
            pass
    return None


def _sample_edge_midpoint_m(edge, coedge=None):
    """在边上采样用于 EvaluateAtPoint 的三维点（单位米）。"""
    if coedge is not None:
        t_mid = _extract_curve_param_midpoint(coedge)
        if t_mid is not None:
            ev = _safe(coedge, "Evaluate2", t_mid, 1)
            if isinstance(ev, (list, tuple)) and len(ev) >= 3:
                try:
                    return [float(ev[0]), float(ev[1]), float(ev[2])]
                except (TypeError, ValueError):
                    pass
    t_mid = _extract_curve_param_midpoint(edge)
    if t_mid is not None:
        ev = _safe(edge, "Evaluate2", t_mid, 0)
        if isinstance(ev, (list, tuple)) and len(ev) >= 3:
            try:
                return [float(ev[0]), float(ev[1]), float(ev[2])]
            except (TypeError, ValueError):
                pass
    curve = _safe(edge, "GetCurve")
    if curve is not None:
        c_mid = _extract_curve_param_midpoint(curve)
        if c_mid is not None:
            ev = _safe(curve, "Evaluate2", c_mid, 0)
            if isinstance(ev, (list, tuple)) and len(ev) >= 3:
                try:
                    return [float(ev[0]), float(ev[1]), float(ev[2])]
                except (TypeError, ValueError):
                    pass
    sv = _safe(edge, "GetStartVertex")
    evtx = _safe(edge, "GetEndVertex")
    if sv is not None and evtx is not None:
        p0 = _safe(sv, "GetPoint")
        p1 = _safe(evtx, "GetPoint")
        if isinstance(p0, (list, tuple)) and len(p0) >= 3 and isinstance(p1, (list, tuple)) and len(p1) >= 3:
            try:
                return [0.5 * (float(p0[i]) + float(p1[i])) for i in range(3)]
            except (TypeError, ValueError):
                pass
    return None


def _face_outward_normal_at_point(face, point_m=None):
    """
    获取面在采样点处的真实实体外法向：
    1. 曲面优先 EvaluateAtPoint(px, py, pz)[:3]；平面可用 PlaneParams[0:3]；
    2. 严格按 IFace2.FaceInSurfaceSense() 校正外法向符号（True 时取反）；
    3. 若无法确认 FaceInSurfaceSense，仅在平面且 IFace2.Normal 可用时使用已校正的 face.Normal，否则返回 None。
    """
    surf = _safe(face, "GetSurface")
    raw_normal = None
    if surf is not None and point_m is not None and len(point_m) >= 3:
        ev = _safe(surf, "EvaluateAtPoint", float(point_m[0]), float(point_m[1]), float(point_m[2]))
        if isinstance(ev, (list, tuple)) and len(ev) >= 3:
            try:
                raw_normal = _normalize([float(ev[0]), float(ev[1]), float(ev[2])])
            except (TypeError, ValueError):
                raw_normal = None

    is_plane = bool(_safe(surf, "IsPlane")) if surf is not None else False
    if raw_normal is None and surf is not None:
        # SolidWorks API: ISurface.PlaneParams = [nx, ny, nz, rootX, rootY, rootZ] -> 严格取 [0:3]
        for attr in ("GetPlaneParams", "PlaneParams"):
            params = _safe(surf, attr)
            if isinstance(params, (list, tuple)) and len(params) >= 6:
                try:
                    raw_normal = _normalize([float(params[0]), float(params[1]), float(params[2])])
                    if raw_normal is not None:
                        is_plane = True
                        break
                except (TypeError, ValueError):
                    pass

    if raw_normal is not None:
        sense = _safe(face, "FaceInSurfaceSense")
        if isinstance(sense, bool):
            return tuple(-c for c in raw_normal) if sense else raw_normal
        # 无法读取 FaceInSurfaceSense 时绝不猜符号，仅平面允许回读已校正的 IFace2.Normal
        if is_plane:
            fnorm = _safe(face, "Normal")
            if isinstance(fnorm, (list, tuple)) and len(fnorm) >= 3:
                try:
                    return _normalize([float(fnorm[0]), float(fnorm[1]), float(fnorm[2])])
                except (TypeError, ValueError):
                    pass
        return None

    if is_plane:
        fnorm = _safe(face, "Normal")
        if isinstance(fnorm, (list, tuple)) and len(fnorm) >= 3:
            try:
                return _normalize([float(fnorm[0]), float(fnorm[1]), float(fnorm[2])])
            except (TypeError, ValueError):
                pass
    return None


def _faces_topologically_same(face_a, face_b, model=None):
    """
    判定两个 COM 面代理是否指向同一拓扑面（严格顺序，移除不存在的 ext.IsSame）：
    1. 对象身份 face_a is face_b；
    2. IFace2.IsSame(FaceIn) 返回 True / 1；
    3. model.Extension.GetPersistReference3 字节/序列直接比对，或 IsSamePersistentID(pid_a, pid_b)；
    4. GetFaceId() 仅在两者均 > 0 时参与比对（避免未标记面同为 0 误判相等）。
    """
    if face_a is None or face_b is None:
        return False
    if face_a is face_b:
        return True

    wa = _wrap_com_object(face_a)
    wb = _wrap_com_object(face_b)
    if wa is wb:
        return True

    try:
        same_face = get_com_member(wa, "IsSame", wb, default=None)
        if same_face is None and wb is not face_b:
            same_face = get_com_member(wa, "IsSame", face_b, default=None)
    except Exception:
        same_face = None
    if isinstance(same_face, bool):
        return same_face
    if isinstance(same_face, int):
        return same_face == 1

    if model is not None:
        ext = getattr(model, "Extension", None)
        if ext is not None and callable(ext) and not hasattr(ext, "GetPersistReference3") and not hasattr(ext, "IsSamePersistentID"):
            try:
                ext = ext()
            except Exception:
                ext = None
        if ext is not None:
            ref_a = _safe(ext, "GetPersistReference3", wa)
            ref_b = _safe(ext, "GetPersistReference3", wb)
            if isinstance(ref_a, (bytes, bytearray, memoryview)) and isinstance(ref_b, (bytes, bytearray, memoryview)):
                if len(ref_a) > 0 and len(ref_b) > 0:
                    return bytes(ref_a) == bytes(ref_b)
            elif (
                isinstance(ref_a, (list, tuple)) and isinstance(ref_b, (list, tuple))
                and len(ref_a) > 0 and len(ref_b) > 0
            ):
                return tuple(ref_a) == tuple(ref_b)
            if ref_a is not None and ref_b is not None:
                pid_same = _safe(ext, "IsSamePersistentID", ref_a, ref_b)
                if isinstance(pid_same, bool):
                    return pid_same
                if isinstance(pid_same, int):
                    return pid_same == 1

    fid_a = _safe(wa, "GetFaceId")
    fid_b = _safe(wb, "GetFaceId")
    if (
        isinstance(fid_a, int) and not isinstance(fid_a, bool) and fid_a > 0
        and isinstance(fid_b, int) and not isinstance(fid_b, bool) and fid_b > 0
    ):
        return fid_a == fid_b
    return False


def _coedge_tangent_at_midpoint(coedge, edge):
    """读取归属 F0 的 ICoEdge 在中点处的有向单位切向量 t0。"""
    t_mid = _extract_curve_param_midpoint(coedge)
    if t_mid is None:
        t_mid = _extract_curve_param_midpoint(edge)
    if t_mid is not None:
        ev = _safe(coedge, "Evaluate2", t_mid, 1)
        if isinstance(ev, (list, tuple)) and len(ev) >= 6:
            try:
                tangent = _normalize([float(ev[3]), float(ev[4]), float(ev[5])])
                if tangent is not None:
                    return tangent
            except (TypeError, ValueError):
                pass
    # 直边备选：仅当存在有效起止点与显式布尔 GetSense() 时构造有向切向
    sense = _safe(coedge, "GetSense")
    if isinstance(sense, bool):
        sv = _safe(edge, "GetStartVertex")
        evtx = _safe(edge, "GetEndVertex")
        if sv is not None and evtx is not None:
            p0 = _safe(sv, "GetPoint")
            p1 = _safe(evtx, "GetPoint")
            if isinstance(p0, (list, tuple)) and len(p0) >= 3 and isinstance(p1, (list, tuple)) and len(p1) >= 3:
                try:
                    vec = [float(p1[i]) - float(p0[i]) for i in range(3)]
                    if not sense:
                        vec = [-c for c in vec]
                    return _normalize(vec)
                except (TypeError, ValueError):
                    pass
    return None


def describe_convexity(edge, model=None):
    """
    基于微分几何的精确凹凸判据：
    取两邻面外法向 n0, n1（按 FaceInSurfaceSense 校正）与归属 F0 的 ICoEdge 有向切向 t0，
    计算标量三重积 s = (n0 × t0) · n1：
        s < -1e-4 => "convex"
        s > +1e-4 => "concave"
        其余或无法取得可靠切向/法向 => None（严禁使用不可靠的 GetBox 兜底）。
    """
    edge_wrapped = _wrap_com_object(edge)
    try:
        faces = [_wrap_com_object(f) for f in (get_com_member(edge_wrapped, "GetTwoAdjacentFaces2", default=None) or [])]
    except Exception:
        return None
    if len(faces) < 2:
        return None

    f0, f1 = faces[0], faces[1]
    raw_coedges = _safe(edge_wrapped, "GetCoEdges")
    coedges = [_wrap_com_object(c) for c in (raw_coedges or [])]
    if not coedges:
        return None

    coedge_0 = None
    for ce in coedges:
        loop = _wrap_com_object(_safe(ce, "GetLoop"))
        if loop is None:
            loop = _wrap_com_object(_safe(ce, "GetLoop2"))
        ce_face = _wrap_com_object(_safe(loop, "GetFace")) if loop is not None else None
        if _faces_topologically_same(ce_face, f0, model=model):
            coedge_0 = ce
            break

    if coedge_0 is None:
        return None

    p_mid_m = _sample_edge_midpoint_m(edge_wrapped, coedge=coedge_0)
    t0 = _coedge_tangent_at_midpoint(coedge_0, edge_wrapped)
    if t0 is None:
        return None

    n0 = _face_outward_normal_at_point(f0, p_mid_m)
    n1 = _face_outward_normal_at_point(f1, p_mid_m)
    if n0 is None or n1 is None:
        return None

    s = _dot(_cross(n0, t0), n1)
    if s < -1e-4:
        return "convex"
    if s > 1e-4:
        return "concave"
    return None


def iter_model_edges(model, body_index=None):
    """
    遍历模型所有实体边线。

    参数:
        model: IModelDoc2 对象。
        body_index: 只遍历指定实体；None 表示全部实体。

    返回:
        (descriptors, errors)：边上描述列表与读取过程中的错误列表。
    """
    descriptors = []
    errors = []
    try:
        bodies = list(get_com_member(model, "GetBodies2", 0, False) or [])
    except Exception as exc:
        return descriptors, [f"读取实体列表失败: {exc}"]

    for index, body in enumerate(bodies):
        if body_index is not None and index != body_index:
            continue
        try:
            edges = list(get_com_member(body, "GetEdges") or [])
        except Exception as exc:
            errors.append(f"实体 {index} 读取边线失败: {exc}")
            continue
        for edge_index, edge in enumerate(edges):
            descriptor = describe_edge(edge, index=len(descriptors))
            descriptor["body_index"] = index
            descriptor["edge_index"] = edge_index
            descriptor["_model"] = model
            descriptors.append(descriptor)

    return descriptors, errors


def filter_edges(descriptors, axis="all", min_length_mm=None, max_length_mm=None,
                 circular=None, diameter_mm=None, diameter_tolerance_mm=0.05,
                 position_mm=None, position_tolerance_mm=0.1,
                 convex_only=False, concave_only=False, angle_tolerance_deg=1.0):
    """
    按几何条件筛选边线。

    参数:
        axis: "x" | "y" | "z" | "vertical"（等价 z）| "all"。仅对直边生效。
        min_length_mm / max_length_mm: 长度范围筛选。
        circular: True 只保留圆边，False 只保留非圆边，None 不筛选。
        diameter_mm: 圆边直径筛选（需 circular=True）。
        position_mm: 边中点必须靠近的坐标 [x, y, z]（mm）。
        convex_only / concave_only: 按凸凹筛选；凸凹判定失败时不做排除，
            避免因读取失败而漏选用户明确要求的边。

    返回:
        (selected, rejected_reasons)：选中的描述列表与每条边被排除的原因。
    """
    selected = []
    rejected = []

    normalized_axis = "z" if axis == "vertical" else axis
    target_vector = _AXIS_VECTORS.get(normalized_axis)

    for descriptor in descriptors:
        reasons = []

        if min_length_mm is not None:
            length = descriptor.get("length_mm")
            if length is None or length < min_length_mm:
                reasons.append(f"长度 {length} < {min_length_mm}")

        if max_length_mm is not None:
            length = descriptor.get("length_mm")
            if length is None or length > max_length_mm:
                reasons.append(f"长度 {length} > {max_length_mm}")

        if circular is not None and bool(descriptor.get("is_circle")) != bool(circular):
            reasons.append(f"圆边判定不符（要求 circular={circular}）")

        if diameter_mm is not None:
            actual = descriptor.get("diameter_mm")
            if actual is None:
                reasons.append("直径未知")
            elif abs(actual - diameter_mm) > diameter_tolerance_mm:
                reasons.append(f"直径 {actual} 偏离 {diameter_mm}±{diameter_tolerance_mm}")

        if position_mm is not None:
            midpoint = descriptor.get("mid_point_mm")
            if midpoint is None:
                reasons.append("中点未知")
            else:
                distance = max(abs(midpoint[axis] - position_mm[axis]) for axis in range(3))
                if distance > position_tolerance_mm:
                    reasons.append(f"中点偏离 {distance:.3f}mm > {position_tolerance_mm}mm")

        if target_vector is not None:
            if descriptor.get("is_circle"):
                reasons.append("圆边无轴向概念")
            elif not _is_parallel(descriptor.get("direction"), target_vector, angle_tolerance_deg):
                reasons.append(f"方向不平行于 {normalized_axis} 轴")

        if convex_only or concave_only:
            convexity = descriptor.get("convexity")
            if convexity is None:
                convexity = describe_convexity(descriptor.get("edge"), model=descriptor.get("_model"))
                descriptor["convexity"] = convexity
            if convexity is not None:
                if convex_only and convexity != "convex":
                    reasons.append(f"非凸边（{convexity}）")
                if concave_only and convexity != "concave":
                    reasons.append(f"非凹边（{convexity}）")

        if reasons:
            rejected.append({"index": descriptor.get("index"), "reasons": reasons})
        else:
            selected.append(descriptor)

    return selected, rejected


def select_edges(model, edge_spec, clear_first=True, mark=0):
    """
    按语义条件选择边线，供后续特征（圆角/倒角）使用。

    参数:
        model: IModelDoc2 对象。
        edge_spec: 筛选条件字典，键与 ``filter_edges`` 参数一致。
        clear_first: 选择前是否清空当前选择集。
        mark: 选择标记。SolidWorks 的特征 API 通过标记区分"要倒角的边"等语义；
            默认 0 适用于 FeatureFillet / InsertFeatureChamfer。

    返回:
        dict：status / selected_count / selected / rejected / errors。

    说明:
        必须至少选中一条边，否则返回 status="error" 而不是静默继续——空选择会让
        SolidWorks 对"当前轮廓"执行操作，产生难以排查的错误特征。
    """
    if clear_first:
        try:
            model.ClearSelection2(True)
        except Exception:
            pass

    descriptors, errors = iter_model_edges(model)
    if not descriptors:
        return {
            "status": "error",
            "selected_count": 0,
            "selected": [],
            "rejected": [],
            "errors": errors + ["模型中未找到任何边线；请确认活动文档是零件且已创建实体。"],
        }

    selected, rejected = filter_edges(descriptors, **(edge_spec or {}))
    if not selected:
        return {
            "status": "error",
            "selected_count": 0,
            "selected": [],
            "rejected_count": len(rejected),
            "rejected_sample": rejected[:50],
            "errors": errors + [
                f"没有边线满足条件 {edge_spec}。已检查 {len(descriptors)} 条边，"
                "请放宽筛选条件或先用 solidworks_list_edges 查看可用边线。"
            ],
        }

    selection_failures = []
    applied = []
    for descriptor in selected:
        edge = descriptor.get("edge")
        if edge is None:
            continue
        if _select_edge(edge, append=True, mark=mark):
            applied.append(descriptor)
        else:
            selection_failures.append(f"边 {descriptor['index']}: Select 返回 False")

    if not applied:
        return {
            "status": "error",
            "selected_count": 0,
            "selected": [],
            "rejected": rejected[:50],
            "errors": errors + selection_failures + ["所有候选边线均选择失败。"],
        }

    return {
        "status": "ok",
        "selected_count": len(applied),
        "selected": [
            {
                "index": item["index"],
                "length_mm": item.get("length_mm"),
                "mid_point_mm": item.get("mid_point_mm"),
                "is_circle": item.get("is_circle"),
                "diameter_mm": item.get("diameter_mm"),
                "convexity": item.get("convexity"),
            }
            for item in applied
        ],
        "rejected_count": len(rejected),
        "rejected_sample": rejected[:20],
        "errors": errors + selection_failures,
    }


def _select_edge(edge, append=True, mark=0):
    """
    选择一条边线。

    Select4 的第二个参数是 Callout，必须是 Dispatch VARIANT；传 Python 的 None 会
    得到 "类型不匹配"（0x80020005）。这与 sw_part._select_com_object 的处理保持一致：
    先用 Select2(append, mark)，失败再退到 Select4(append, callout)。
    """
    for method_name in ("Select2", "Select4"):
        method = getattr(edge, method_name, None)
        if not callable(method):
            continue
        try:
            if method_name == "Select2":
                if bool(method(append, mark)):
                    return True
            elif bool(method(append, create_empty_dispatch_variant())):
                return True
        except Exception:
            continue
    return False

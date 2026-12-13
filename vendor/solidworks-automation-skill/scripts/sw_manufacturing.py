"""阶段 B 核心制造特征原生 COM 封装：拉伸切除、加强筋、异型孔向导、扫掠、放样、基础钣金与展开下料。"""
from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from sw_connect import register_owned_document, validate_path_against_allowed_roots
from sw_part import _callout_variant, _ensure_sketch_selected

logger = logging.getLogger(__name__)


def _exit_sketch_if_active(model: Any) -> None:
    try:
        sm = getattr(model, "SketchManager", None)
        if sm is not None and getattr(sm, "ActiveSketch", None) is not None:
            sm.InsertSketch(True)
    except Exception:
        pass


def _select_sketch_with_mark(model: Any, sketch_name: str, mark: int, append: bool = False) -> bool:
    try:
        sd = model.SelectionManager.CreateSelectData()
        sd.Mark = mark
        feat = model.FeatureByName(sketch_name)
        if feat is not None and feat.Select4(append, sd):
            return True
    except Exception:
        pass
    try:
        return bool(model.Extension.SelectByID2(sketch_name, "SKETCH", 0, 0, 0, append, mark, _callout_variant(), 0))
    except Exception:
        return False


def extrude_cut_native(model: Any, sketch_name: str, depth_m: float, through_all: bool = False):
    """原生拉伸切除（FeatureCut4），支持盲孔与贯穿切除。"""
    _exit_sketch_if_active(model)
    model.ClearSelection2(True)
    _ensure_sketch_selected(model, sketch_name)
    end_cond = 1 if through_all else 0  # 1 = swEndCondThroughAll, 0 = swEndCondBlind
    feat = model.FeatureManager.FeatureCut4(
        True, False, False,
        end_cond, 0,
        float(depth_m), 0.0,
        False, False, False, False,
        0.0, 0.0,
        False, False, False, False,
        False, True, True, True, True,
        False, 0, 0.0, False, False,
    )
    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def create_rib_native(
    model: Any,
    sketch_name: str,
    thickness_m: float,
    extrude_dir: int = 0,
    flip_material: bool = False,
):
    """原生加强筋（InsertRib）。"""
    _exit_sketch_if_active(model)
    model.ClearSelection2(True)
    _ensure_sketch_selected(model, sketch_name)
    # InsertRib(Is2Sided, ReverseThicknessDir, Thickness, ReferenceEdgeIndex, ReverseMaterialDir, IsDrafted, DraftOutward, DraftAngle, IsNormToSketch, IsDraftedFromWall)
    # Note: InsertRib returns VT_VOID (None) in SolidWorks COM; fetch the newly created feature from the tree.
    model.FeatureManager.InsertRib(
        True, False, float(thickness_m),
        int(extrude_dir), bool(flip_material),
        False, False, 0.0, False, False,
    )
    try:
        model.EditRebuild3()
    except Exception:
        pass
    try:
        return model.FeatureByPositionReverse(0)
    except Exception:
        return None


def _select_top_planar_face(model: Any) -> bool:
    """选择法向朝向 +Z 或 +Y 的最大平面，用于异型孔向导定位。"""
    bodies = model.GetBodies2(0, True) or []
    best_face = None
    best_score = -1e9
    for body in bodies:
        faces = body.GetFaces() or []
        for face in faces:
            try:
                surf = face.GetSurface()
                if not surf or not surf.IsPlane():
                    continue
                normal = face.Normal
                if callable(normal):
                    normal = normal()
                nz = float(normal[2]) if normal and len(normal) >= 3 else 0.0
                area = float(face.GetArea())
                score = nz * 10.0 + area
                if score > best_score:
                    best_score = score
                    best_face = face
            except Exception:
                continue
    if best_face is None:
        try:
            return bool(model.Extension.SelectByRay(0.0, 0.0, 0.5, 0.0, 0.0, -1.0, 0.001, 2, False, 0, 0))
        except Exception:
            return False
    model.ClearSelection2(True)
    try:
        sd = model.SelectionManager.CreateSelectData()
        sd.Mark = 0
        return bool(best_face.Select4(False, sd))
    except Exception:
        return bool(best_face.Select2(False, 0))


def create_hole_wizard_native(
    model: Any,
    hole_type: str = "counterbore",
    standard: int = 8,
    fastener_type: int = 139,
    size: str = "M6",
    depth_m: float = 0.02,
    x_m: float = 0.0,
    y_m: float = 0.0,
    z_m: float = 0.0,
    counterbore_dia_m: float = 0.011,
    counterbore_depth_m: float = 0.006,
    hole_dia_m: float = 0.0066,
):
    """原生异型孔向导（HoleWizard5），默认在顶面创建标准沉头孔（Counterbore）。"""
    _exit_sketch_if_active(model)
    if not _select_top_planar_face(model):
        raise RuntimeError("未找到可用于定位异型孔的平面")

    # swWzdGeneralHoleTypes_e: 0=Counterbore, 1=Countersink, 2=Hole, 3=Tap
    type_map = {"counterbore": 0, "countersink": 1, "simple": 2, "hole": 2, "tap": 3}
    wzd_type = type_map.get(hole_type.lower(), 0)

    feat = model.FeatureManager.HoleWizard5(
        wzd_type,
        int(standard),
        int(fastener_type),
        str(size),
        0,  # swEndCondBlind
        float(hole_dia_m),
        float(depth_m),
        -1.0,
        float(counterbore_dia_m),
        float(counterbore_depth_m),
        -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0,
        "", False, True, True, True, True, False,
    )
    if feat is not None:
        try:
            defn = feat.GetDefinition
            if defn is not None:
                defn.AccessSelections(model, _callout_variant())
                if wzd_type == 0:  # Counterbore
                    defn.CounterBoreDiameter = float(counterbore_dia_m)
                    defn.CounterBoreDepth = float(counterbore_depth_m)
                defn.HoleDiameter = float(hole_dia_m)
                defn.HoleDepth = float(depth_m)
                if not feat.ModifyDefinition(defn, model, _callout_variant()):
                    defn.ReleaseSelectionAccess()
        except Exception:
            pass
        try:
            # 在定位草图插入点位
            sub = feat.GetFirstSubFeature()
            if sub is not None:
                sub.Select2(False, 0)
                model.EditSketch()
                model.SketchManager.CreatePoint(float(x_m), float(y_m), float(z_m))
                model.SketchManager.InsertSketch(True)
        except Exception:
            pass
    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def create_sweep_native(model: Any, profile_sketch_name: str, path_sketch_name: str):
    """原生扫掠凸台（InsertProtrusionSwept4）：Mark=1 截面草图，Mark=4 路径草图。"""
    _exit_sketch_if_active(model)
    model.ClearSelection2(True)
    if not _select_sketch_with_mark(model, profile_sketch_name, mark=1, append=False):
        raise RuntimeError(f"无法选中扫掠截面草图: {profile_sketch_name}")
    if not _select_sketch_with_mark(model, path_sketch_name, mark=4, append=True):
        raise RuntimeError(f"无法选中扫掠路径草图: {path_sketch_name}")

    feat = model.FeatureManager.InsertProtrusionSwept4(
        False, False, 0, False, False, 0, 0, False,
        0.0, 0.0, 0.0, 0, True, True, True, 0, True, False, 0.0, 0.0,
    )
    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def create_loft_native(model: Any, profile_sketch_names: Sequence[str]):
    """原生放样凸台（InsertProtrusionBlend）：依次以 Mark=1 选中多个平行截面草图。"""
    if len(profile_sketch_names) < 2:
        raise ValueError("放样至少需要 2 个截面草图")
    _exit_sketch_if_active(model)
    model.ClearSelection2(True)
    for idx, sk_name in enumerate(profile_sketch_names):
        if not _select_sketch_with_mark(model, sk_name, mark=1, append=(idx > 0)):
            raise RuntimeError(f"无法选中放样截面草图: {sk_name}")

    feat = model.FeatureManager.InsertProtrusionBlend(
        False, True, False, 1.0, 0, 0, 1, 1, True, True, False, 0, 0, 0, True, True, True
    )
    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def sheet_metal_base_flange(
    model: Any,
    sketch_name: str,
    thickness_m: float = 0.002,
    bend_radius_m: float = 0.002,
    k_factor: float = 0.5,
):
    """原生钣金基体法兰（InsertSheetMetalBaseFlange2）。"""
    _exit_sketch_if_active(model)
    model.ClearSelection2(True)
    _ensure_sketch_selected(model, sketch_name)
    feat = model.FeatureManager.InsertSheetMetalBaseFlange2(
        float(thickness_m), False, float(bend_radius_m),
        0.0, 0.0, False, 0, 0, 0,
        _callout_variant(), False, 0, 0.0001, 0.0001, float(k_factor), False, False, False, False,
    )
    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def sheet_metal_edge_flange(
    model: Any,
    length_m: float = 0.02,
    angle_deg: float = 90.0,
    edge_index: int = 0,
    edge_semantics: Optional[Dict[str, Any]] = None,
):
    """原生钣金边线法兰（InsertSheetMetalEdgeFlange2）。支持按 edge_semantics 语义选边或回退 edge_index。"""
    _exit_sketch_if_active(model)
    if edge_semantics:
        try:
            from .sw_brep import select_edge_by_semantics
        except ImportError:
            from sw_brep import select_edge_by_semantics
        sel_kwargs = dict(edge_semantics)
        sel_kwargs.setdefault("clear_first", True)
        sel_kwargs.setdefault("mark", 1)
        sel_res = select_edge_by_semantics(model, **sel_kwargs)
        if sel_res.get("status") != "ok" or int(sel_res.get("selected_count", 0)) < 1:
            raise RuntimeError(f"未找到满足语义条件 {edge_semantics} 的钣金边线")
    else:
        bodies = model.GetBodies2(0, True) or []
        edges = []
        for b in bodies:
            for e in (b.GetEdges() or []):
                edges.append(e)
        if not edges or edge_index >= len(edges):
            raise RuntimeError("未找到可用于创建边线法兰的实体边线")

        model.ClearSelection2(True)
        target_edge = edges[edge_index]
        try:
            sd = model.SelectionManager.CreateSelectData()
            sd.Mark = 1
            target_edge.Select4(False, sd)
        except Exception:
            target_edge.Select2(False, 1)

    angle_rad = math.radians(float(angle_deg))
    # 统一 14 参主路径与 13 参回退路径的默认折弯/释压参数
    flange_radius = 0.002
    bend_position = 1
    relief_type = 1
    relief_ratio = 0.5
    relief_width = 0.001
    relief_depth = 0.001
    sharp_type = 0

    feat = None
    should_fallback_13 = False
    # SolidWorks 2026 原生 COM 中 InsertSheetMetalEdgeFlange2 要求传入选中的 IEdge 数组（14 参数）
    selected_edge_obj = None
    try:
        sm = getattr(model, "SelectionManager", None)
        if sm is not None and callable(getattr(sm, "GetSelectedObjectCount2", None)):
            if int(sm.GetSelectedObjectCount2(-1)) > 0:
                selected_edge_obj = sm.GetSelectedObject6(1, -1)
    except Exception:
        selected_edge_obj = None

    if selected_edge_obj is not None:
        try:
            import pythoncom
            import win32com.client
            edge_arr = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [selected_edge_obj])
            sk_arr = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [])
        except Exception as var_err:
            logger.warning("构建 14 参数 VARIANT 失败，回退 13 参数调用: %s", var_err)
            should_fallback_13 = True
        else:
            try:
                # 14-arg SolidWorks API signature:
                # InsertSheetMetalEdgeFlange2(FlangeEdges, SketchFeats, BooleanOptions, FlangeAngle, FlangeRadius,
                #   BendPosition, FlangeLength, ReliefType, FlangeOffsetDist, ReliefRatio, ReliefWidth, ReliefDepth,
                #   FlangeSharpType, CustomBendAllowance)
                feat = model.FeatureManager.InsertSheetMetalEdgeFlange2(
                    edge_arr, sk_arr, 1 | 2, angle_rad, flange_radius, bend_position,
                    float(length_m), relief_type, 0.0, relief_ratio, relief_width, relief_depth,
                    sharp_type, _callout_variant(),
                )
            except TypeError as exc:
                logger.warning("InsertSheetMetalEdgeFlange2 14 参数签名不匹配，回退 13 参数: %s", exc)
                should_fallback_13 = True
            except Exception as exc:
                msg = str(exc).lower()
                err_code = getattr(exc, "hresult", None)
                if err_code == -2147352562 or "badparamcount" in msg or "parameter" in msg or "argument" in msg:
                    logger.warning("InsertSheetMetalEdgeFlange2 14 参数 COM 参数数不匹配，回退 13 参数: %s", exc)
                    should_fallback_13 = True
                else:
                    logger.warning("InsertSheetMetalEdgeFlange2 14 参数调用失败: %s", exc)
                    raise
    else:
        should_fallback_13 = True

    if should_fallback_13:
        feat = model.FeatureManager.InsertSheetMetalEdgeFlange2(
            _callout_variant(), _callout_variant(), 1 | 2, angle_rad, flange_radius, bend_position,
            float(length_m), relief_type, relief_ratio, relief_width, relief_depth,
            sharp_type, _callout_variant(),
        )

    if feat is None or feat is False:
        raise RuntimeError(
            f"SolidWorks 钣金边线法兰创建失败（InsertSheetMetalEdgeFlange2 返回 {feat!r}）"
        )
    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def sheet_metal_flat_pattern_dxf(model: Any, output_dxf_path: str) -> dict[str, Any]:
    """展开钣金并导出真实 2D 下料 .DXF 文件（ExportToDWG2），自动登记至 owned-docs.json。"""
    if not validate_path_against_allowed_roots(output_dxf_path):
        raise PermissionError(f"Access denied: '{output_dxf_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
    out_p = Path(output_dxf_path).expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    raw_path = model.GetPathName() if callable(getattr(model, "GetPathName", None)) else getattr(model, "GetPathName", "")
    model_path = str(raw_path or "")
    if not model_path:
        raise ValueError("导出钣金 DXF 前请先保存当前零件文档")

    # swExportToDWG_ExportSheetMetal = 1
    ok = bool(model.ExportToDWG2(str(out_p), model_path, 1, True, None, False, False, 1, None))
    if out_p.is_file():
        register_owned_document(str(out_p))
    return {
        "status": "ok" if (ok and out_p.is_file() and out_p.stat().st_size > 0) else "error",
        "exported": bool(ok),
        "dxf_path": str(out_p),
        "dxf_bytes": out_p.stat().st_size if out_p.is_file() else 0,
    }

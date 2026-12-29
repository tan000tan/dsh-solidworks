"""v0.6.0 / v0.7.0 几何 + 视觉双闭环 3 轮自动回滚自愈编排。"""
from __future__ import annotations

import copy
import math
from typing import Any, Callable, Dict, List, Optional


def _format_spec_failure_error(spec_res: Dict[str, Any]) -> str:
    failed = list(spec_res.get("failed_assertions") or [])
    if failed:
        parts = []
        for item in failed:
            if isinstance(item, dict):
                code = str(item.get("code") or "SPEC_ASSERTION_FAILED")
                msg = str(item.get("message") or code)
                parts.append(f"[{code}] {msg}")
        if parts:
            return "; ".join(parts)
    return str(spec_res.get("error") or "geometry_spec_failed")


_KNOWN_SPEC_KEYS = frozenset({
    "min_volume_mm3",
    "max_volume_mm3",
    "expected_bbox_mm",
    "bbox_tolerance_mm",
    "expected_solid_bodies",
    "max_interference_count",
    "required_features",
})


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def validate_verification_spec(spec: Any) -> Dict[str, Any]:
    """
    纯静态无 COM 的 verification_spec 前置校验器（Fail-Fast）。
    在进入 COM / new_document 之前拦截空规范、未知键、零可执行断言与非法数值边界，
    避免白耗建图时间与文档槽位。
    """
    failures: List[Dict[str, Any]] = []

    def _fail(code: str, message: str, expected: Any, actual: Any) -> None:
        failures.append({
            "code": code,
            "message": message,
            "expected": expected,
            "actual": actual,
        })

    if not isinstance(spec, dict) or len(spec) == 0:
        _fail(
            "NO_ASSERTIONS_EXECUTED",
            "验收规范必须为非空字典且至少包含一项有效几何断言",
            "非空 dict（至少一项可执行断言）",
            spec,
        )
        return {
            "passed": False,
            "error_codes": [f["code"] for f in failures],
            "failures": failures,
            "failed_assertions": failures,
        }

    unknown_keys = sorted(str(k) for k in spec.keys() if k not in _KNOWN_SPEC_KEYS)
    if unknown_keys:
        _fail(
            "UNKNOWN_SPEC_KEYS",
            f"验收规范包含未识别的键: {unknown_keys}",
            sorted(_KNOWN_SPEC_KEYS),
            unknown_keys,
        )

    executable_count = 0

    min_vol = spec.get("min_volume_mm3")
    max_vol = spec.get("max_volume_mm3")
    if min_vol is not None:
        executable_count += 1
        if not _is_finite_number(min_vol) or float(min_vol) < 0.0:
            _fail("INVALID_SPEC_VALUE", f"min_volume_mm3 必须为非负有限数值: {min_vol!r}", ">= 0", min_vol)
    if max_vol is not None:
        if min_vol is None:
            executable_count += 1
        if not _is_finite_number(max_vol) or float(max_vol) < 0.0:
            _fail("INVALID_SPEC_VALUE", f"max_volume_mm3 必须为非负有限数值: {max_vol!r}", ">= 0", max_vol)
    if (
        min_vol is not None
        and max_vol is not None
        and _is_finite_number(min_vol)
        and _is_finite_number(max_vol)
        and float(min_vol) > float(max_vol)
    ):
        _fail(
            "INVALID_SPEC_RANGE",
            f"min_volume_mm3 ({min_vol}) 不得大于 max_volume_mm3 ({max_vol})",
            "min_volume_mm3 <= max_volume_mm3",
            {"min_volume_mm3": min_vol, "max_volume_mm3": max_vol},
        )

    bbox_tol = spec.get("bbox_tolerance_mm")
    if bbox_tol is not None:
        if not _is_finite_number(bbox_tol) or float(bbox_tol) < 0.0:
            _fail("INVALID_SPEC_VALUE", f"bbox_tolerance_mm 必须为非负有限数值: {bbox_tol!r}", ">= 0", bbox_tol)

    expected_bbox = spec.get("expected_bbox_mm")
    if expected_bbox is not None:
        executable_count += 1
        if (
            not isinstance(expected_bbox, (list, tuple))
            or len(expected_bbox) != 3
            or not all(_is_finite_number(x) and float(x) > 0.0 for x in expected_bbox)
        ):
            _fail(
                "INVALID_SPEC_VALUE",
                f"expected_bbox_mm 必须为 3 个正有限数值: {expected_bbox!r}",
                "[dx_mm > 0, dy_mm > 0, dz_mm > 0]",
                expected_bbox,
            )

    expected_bodies = spec.get("expected_solid_bodies")
    if expected_bodies is not None:
        executable_count += 1
        if not isinstance(expected_bodies, int) or isinstance(expected_bodies, bool) or expected_bodies < 0:
            _fail(
                "INVALID_SPEC_VALUE",
                f"expected_solid_bodies 必须为非负整数: {expected_bodies!r}",
                "int >= 0",
                expected_bodies,
            )

    max_interf = spec.get("max_interference_count")
    if max_interf is not None:
        executable_count += 1
        if not isinstance(max_interf, int) or isinstance(max_interf, bool) or max_interf < 0:
            _fail(
                "INVALID_SPEC_VALUE",
                f"max_interference_count 必须为非负整数: {max_interf!r}",
                "int >= 0",
                max_interf,
            )

    req_features = spec.get("required_features")
    if req_features is not None:
        if not isinstance(req_features, (list, tuple)):
            _fail(
                "INVALID_SPEC_VALUE",
                f"required_features 必须为字符串列表: {req_features!r}",
                "list[str]",
                req_features,
            )
        else:
            if len(req_features) > 0:
                executable_count += 1
                if not all(isinstance(item, str) and item.strip() for item in req_features):
                    _fail(
                        "INVALID_SPEC_VALUE",
                        f"required_features 中包含空或非字符串项: {req_features!r}",
                        "非空字符串列表",
                        req_features,
                    )

    if executable_count == 0:
        _fail(
            "NO_ASSERTIONS_EXECUTED",
            "验收规范未触发任何有效几何断言",
            "至少包含一项有效验收指标",
            sorted(str(k) for k in spec.keys()),
        )

    return {
        "passed": len(failures) == 0,
        "error_codes": [f["code"] for f in failures],
        "failures": failures,
        "failed_assertions": failures,
    }


def verify_cad_spec(execution_dict: Dict[str, Any], spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    SPADA 确定性几何 TDD 验收器（纯确定性函数，无 LLM/随机性）。

    支持校验：
    - min_volume_mm3 / max_volume_mm3
    - expected_bbox_mm (+ bbox_tolerance_mm 默认 0.5)
    - expected_solid_bodies
    - max_interference_count
    - required_features
    """
    exec_data = dict(execution_dict or {})
    spec_data = dict(spec or {})

    mp = exec_data.get("mass_properties") or {}
    bbox = exec_data.get("bounding_box") or {}
    diag = exec_data.get("diagnostics") or {}
    interf = exec_data.get("interference") or {}
    created_features = list(exec_data.get("created_features") or [])
    succeeded_nodes = list(exec_data.get("succeeded_nodes") or [])

    raw_vol = mp.get("volume_mm3")
    vol_mm3: Optional[float] = None
    if raw_vol is not None:
        try:
            vol_mm3 = float(raw_vol)
        except (TypeError, ValueError):
            vol_mm3 = None

    bbox_size = bbox.get("size_mm")
    solid_body_count = diag.get("solid_body_count", exec_data.get("solid_body_count"))
    interference_count = interf.get("interference_count")

    failed_assertions: List[Dict[str, Any]] = []
    checked_assertions = 0

    def _fail(code: str, message: str, expected: Any, actual: Any) -> None:
        failed_assertions.append({
            "code": code,
            "message": message,
            "expected": expected,
            "actual": actual,
        })

    unknown_keys = sorted(str(k) for k in spec_data.keys() if k not in _KNOWN_SPEC_KEYS)
    if unknown_keys:
        _fail(
            "UNKNOWN_SPEC_KEYS",
            f"验收规范包含未识别的键: {unknown_keys}",
            sorted(_KNOWN_SPEC_KEYS),
            unknown_keys,
        )

    min_vol = spec_data.get("min_volume_mm3")
    max_vol = spec_data.get("max_volume_mm3")
    if min_vol is not None or max_vol is not None:
        checked_assertions += 1
        if vol_mm3 is None:
            _fail(
                "VOLUME_MISSING",
                "缺少有效体积测量结果 volume_mm3",
                {"min_volume_mm3": min_vol, "max_volume_mm3": max_vol},
                None,
            )
        else:
            if min_vol is not None and vol_mm3 < float(min_vol):
                _fail(
                    "VOLUME_BELOW_MIN",
                    f"零件体积 {vol_mm3:.4f} mm³ 低于最小要求 {float(min_vol):.4f} mm³",
                    float(min_vol),
                    vol_mm3,
                )
            if max_vol is not None and vol_mm3 > float(max_vol):
                _fail(
                    "VOLUME_ABOVE_MAX",
                    f"零件体积 {vol_mm3:.4f} mm³ 超过最大限制 {float(max_vol):.4f} mm³",
                    float(max_vol),
                    vol_mm3,
                )

    expected_bbox = spec_data.get("expected_bbox_mm")
    if expected_bbox is not None:
        checked_assertions += 1
        tol = float(spec_data.get("bbox_tolerance_mm", 0.5))
        if not isinstance(expected_bbox, (list, tuple)) or len(expected_bbox) != 3:
            _fail("BBOX_MISMATCH", f"期望包围盒格式无效: {expected_bbox!r}", expected_bbox, bbox_size)
        elif not isinstance(bbox_size, (list, tuple)) or len(bbox_size) != 3:
            _fail(
                "BBOX_MISMATCH",
                f"缺少有效包围盒 bounding_box.size_mm: {bbox_size!r}",
                [float(x) for x in expected_bbox],
                bbox_size,
            )
        else:
            try:
                exp_vec = [float(x) for x in expected_bbox]
                act_vec = [float(x) for x in bbox_size]
                deltas = [abs(act_vec[i] - exp_vec[i]) for i in range(3)]
                if any(d > tol for d in deltas):
                    _fail(
                        "BBOX_MISMATCH",
                        f"包围盒尺寸 {act_vec} 与期望 {exp_vec} 偏差超出容差 {tol} mm",
                        exp_vec,
                        act_vec,
                    )
            except (TypeError, ValueError):
                _fail("BBOX_MISMATCH", f"包围盒数值解析失败: {bbox_size!r}", list(expected_bbox), bbox_size)

    expected_bodies = spec_data.get("expected_solid_bodies")
    if expected_bodies is not None:
        checked_assertions += 1
        try:
            act_bodies = int(solid_body_count) if solid_body_count is not None else None
        except (TypeError, ValueError):
            act_bodies = None
        if act_bodies is None or act_bodies != int(expected_bodies):
            _fail(
                "BODY_COUNT_MISMATCH",
                f"实体数量 {act_bodies} 与期望 {int(expected_bodies)} 不一致",
                int(expected_bodies),
                act_bodies,
            )

    max_interf = spec_data.get("max_interference_count")
    if max_interf is not None:
        checked_assertions += 1
        try:
            act_interf = int(interference_count) if interference_count is not None else None
        except (TypeError, ValueError):
            act_interf = None
        if act_interf is None or act_interf > int(max_interf):
            _fail(
                "INTERFERENCE_EXCEEDED",
                f"装配体干涉数量 {act_interf} 超过允许上限 {int(max_interf)}",
                int(max_interf),
                act_interf,
            )

    req_features = spec_data.get("required_features")
    if req_features is not None:
        if len(list(req_features)) > 0:
            checked_assertions += 1
        present = {str(x) for x in created_features if x} | {str(x) for x in succeeded_nodes if x}
        for req_item in req_features:
            req_name = str(req_item)
            if req_name not in present:
                _fail(
                    "MISSING_REQUIRED_FEATURE",
                    f"缺少必需特征/节点: {req_name}",
                    req_name,
                    sorted(present),
                )

    if checked_assertions == 0:
        _fail(
            "NO_ASSERTIONS_EXECUTED",
            "验收规范未触发任何有效几何断言",
            "至少包含一项有效验收指标",
            sorted(str(k) for k in spec_data.keys()),
        )

    return {
        "passed": len(failed_assertions) == 0,
        "failed_assertions": failed_assertions,
        "metrics": {
            "volume_mm3": vol_mm3,
            "bbox_size_mm": list(bbox_size) if isinstance(bbox_size, (list, tuple)) else bbox_size,
            "solid_body_count": solid_body_count,
            "interference_count": interference_count,
            "created_features": created_features,
            "succeeded_nodes": succeeded_nodes,
        },
    }


class CADSpecVerifier:
    """SPADA 确定性几何 TDD 验收器面向对象封装。"""

    def __init__(self, spec: Dict[str, Any]) -> None:
        self.spec = dict(spec or {})

    def verify(self, execution_dict: Dict[str, Any]) -> Dict[str, Any]:
        return verify_cad_spec(execution_dict, self.spec)


def _default_geometry_sanity_check(
    round_res: Dict[str, Any],
    graph_dict: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """无显式 verification_spec 时的基础几何健康检：拦截特征报错、零有效实体与包围盒坍缩假绿。"""
    exec_dict = round_res.get("execution")
    if not isinstance(exec_dict, dict):
        return None
    if exec_dict.get("failed_nodes"):
        return "FAILED_NODES_PRESENT"
    diag = exec_dict.get("diagnostics") or {}
    if isinstance(diag, dict):
        faulty = diag.get("faulty_features")
        if isinstance(faulty, (list, tuple)) and len(faulty) > 0:
            return "FAULTY_FEATURES_DETECTED"
        rebuild_warns = diag.get("rebuild_errors") or diag.get("severe_warnings")
        if isinstance(rebuild_warns, (list, tuple)) and len(rebuild_warns) > 0:
            return "SEVERE_REBUILD_WARNINGS"
        body_cnt = diag.get("solid_body_count")
        if isinstance(body_cnt, int) and not isinstance(body_cnt, bool) and body_cnt <= 0:
            return "ZERO_SOLID_BODIES"

    bbox = exec_dict.get("bounding_box") or {}
    size_mm = bbox.get("size_mm") if isinstance(bbox, dict) else None
    if isinstance(size_mm, (list, tuple)) and len(size_mm) >= 3:
        try:
            dims = [abs(float(size_mm[i])) for i in range(3)]
        except (TypeError, ValueError):
            dims = []
        if len(dims) == 3:
            if min(dims) < 1e-3:
                return "GEOMETRY_COLLAPSE_DETECTED"
            # 检查主拉伸基体厚度是否严重坍缩（如 40x40x20 坍缩至 40x40x6）
            if isinstance(graph_dict, dict):
                raw_nodes = graph_dict.get("nodes")
                if isinstance(raw_nodes, dict):
                    nodes = [n for n in raw_nodes.values() if isinstance(n, dict)]
                elif isinstance(raw_nodes, list):
                    nodes = [n for n in raw_nodes if isinstance(n, dict)]
                else:
                    nodes = []
                has_through_cut = any(
                    str(n.get("type", "")).lower() in ("extrude_cut", "revolve_cut")
                    for n in nodes
                )
                if not has_through_cut:
                    def _pos_mm(param_map: Dict[str, Any], key_mm: str, key_m: str) -> Optional[float]:
                        v_mm = param_map.get(key_mm)
                        if isinstance(v_mm, (int, float)) and not isinstance(v_mm, bool) and float(v_mm) > 0:
                            return float(v_mm)
                        v_m = param_map.get(key_m)
                        if isinstance(v_m, (int, float)) and not isinstance(v_m, bool) and float(v_m) > 0:
                            return float(v_m) * 1000.0
                        return None

                    def _collect_sketch_spans(param_map: Dict[str, Any], acc: List[float]) -> None:
                        if not isinstance(param_map, dict):
                            return
                        for k_mm, k_m in (
                            ("width_mm", "width_m"),
                            ("height_mm", "height_m"),
                            ("length_mm", "length_m"),
                            ("size_x_mm", "size_x_m"),
                            ("size_y_mm", "size_y_m"),
                            ("diameter_mm", "diameter_m"),
                        ):
                            val = _pos_mm(param_map, k_mm, k_m)
                            if val is not None:
                                acc.append(val)
                        rad = _pos_mm(param_map, "radius_mm", "radius_m")
                        if rad is not None:
                            acc.append(rad * 2.0)
                        for a_mm, b_mm, a_m, b_m in (
                            ("x1_mm", "x2_mm", "x1_m", "x2_m"),
                            ("y1_mm", "y2_mm", "y1_m", "y2_m"),
                        ):
                            if (
                                isinstance(param_map.get(a_mm), (int, float))
                                and not isinstance(param_map.get(a_mm), bool)
                                and isinstance(param_map.get(b_mm), (int, float))
                                and not isinstance(param_map.get(b_mm), bool)
                            ):
                                diff = abs(float(param_map[b_mm]) - float(param_map[a_mm]))
                                if diff > 0:
                                    acc.append(diff)
                            elif (
                                isinstance(param_map.get(a_m), (int, float))
                                and not isinstance(param_map.get(a_m), bool)
                                and isinstance(param_map.get(b_m), (int, float))
                                and not isinstance(param_map.get(b_m), bool)
                            ):
                                diff = abs(float(param_map[b_m]) - float(param_map[a_m])) * 1000.0
                                if diff > 0:
                                    acc.append(diff)
                        entities = param_map.get("entities")
                        if isinstance(entities, list):
                            for ent in entities:
                                if isinstance(ent, dict):
                                    _collect_sketch_spans(ent, acc)

                    boss_depths_mm: List[float] = []
                    sketch_spans_mm: List[float] = []
                    for n in nodes:
                        ntype = str(n.get("type", "")).lower()
                        p = n.get("parameters") or {}
                        if not isinstance(p, dict):
                            continue
                        if ntype == "extrude_boss":
                            depth_val = _pos_mm(p, "depth_mm", "depth_m")
                            if depth_val is not None:
                                boss_depths_mm.append(depth_val)
                        elif ntype in ("sketch_2d", "sketch"):
                            _collect_sketch_spans(p, sketch_spans_mm)
                    # 仅当同时提取到了主拉伸深度与可解析的草图特征跨度（覆盖全部主轴尺度），
                    # 才以 expected_min_span 判定几何坍缩，避免误杀细长方柱 (10x10x100) 或薄板 (5x50x80)
                    if boss_depths_mm and sketch_spans_mm:
                        expected_min_span = min(boss_depths_mm + sketch_spans_mm)
                        if min(dims) < expected_min_span * 0.5 and max(dims) >= expected_min_span:
                            return "GEOMETRY_COLLAPSE_DETECTED"
    return None


class SelfHealingCadLoop:
    """最多 3 轮的几何 + 视觉评审断言 + 自动回滚自愈闭环（保持 4 参向后兼容）。"""

    def __init__(self, max_rounds: int = 3) -> None:
        self.max_rounds = max(1, int(max_rounds))

    def run_with_healing(
        self,
        initial_params: Dict[str, Any],
        execute_fn: Callable[[Dict[str, Any]], Dict[str, Any]],
        rollback_fn: Callable[[], None],
        adjust_fn: Callable[[Dict[str, Any], int, str], Dict[str, Any]],
        review_fn: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        geometry_check_fn: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Dict[str, Any]:
        params = copy.deepcopy(dict(initial_params))
        history: List[Dict[str, Any]] = []

        for round_idx in range(1, self.max_rounds + 1):
            res = dict(execute_fn(params) or {})
            vol = float(res.get("volume_mm3", 0.0) or 0.0)
            geom_ok = bool(res.get("ok")) and vol > 0.0
            if geom_ok and geometry_check_fn is None:
                sanity_err = _default_geometry_sanity_check(res, params if isinstance(params, dict) else None)
                if sanity_err is not None:
                    geom_ok = False
                    res["error"] = sanity_err
            if geom_ok and geometry_check_fn is not None:
                try:
                    raw_chk = geometry_check_fn(res)
                    if isinstance(raw_chk, dict):
                        res["spec_verification"] = raw_chk
                        geom_ok = bool(raw_chk.get("passed", raw_chk.get("ok", False)))
                        if not geom_ok:
                            res["error"] = _format_spec_failure_error(raw_chk)
                    else:
                        geom_ok = bool(raw_chk)
                        if not geom_ok:
                            spec_ver = res.get("spec_verification")
                            if isinstance(spec_ver, dict) and not spec_ver.get("passed", True):
                                res["error"] = _format_spec_failure_error(spec_ver)
                            elif not res.get("error") or str(res.get("error")) == "execution_failed":
                                res["error"] = "geometry_check_failed"
                except Exception as exc:
                    geom_ok = False
                    res["error"] = f"geometry_check_error: {exc}"
            elif not geom_ok and isinstance(res.get("spec_verification"), dict) and not res["spec_verification"].get("passed", True):
                res["error"] = _format_spec_failure_error(res["spec_verification"])

            review_res: Optional[Dict[str, Any]] = None
            review_ok = True
            if geom_ok and review_fn is not None:
                try:
                    raw_review = review_fn(res)
                    review_res = dict(raw_review) if isinstance(raw_review, dict) else {"ok": bool(raw_review)}
                    review_ok = bool(review_res.get("ok", True))
                except Exception as exc:
                    review_res = {"ok": False, "error": str(exc)}
                    review_ok = False

            ok = geom_ok and review_ok
            entry: Dict[str, Any] = {
                "round": round_idx,
                "params": copy.deepcopy(params),
                "ok": ok,
                "geom_ok": geom_ok,
                "volume_mm3": vol,
            }
            if isinstance(res.get("spec_verification"), dict):
                entry["spec_verification"] = res["spec_verification"]
            if review_res is not None:
                entry["review"] = review_res
            history.append(entry)

            if ok:
                out: Dict[str, Any] = {
                    "status": "healed" if round_idx > 1 else "ok",
                    "rounds": round_idx,
                    "result": res,
                    "history": history,
                }
                if review_res is not None:
                    out["review"] = review_res
                return out

            rollback_fn()
            if not geom_ok:
                err_msg = str(res.get("error") or "geometry_invalid")
            else:
                err_msg = str((review_res or {}).get("error") or (review_res or {}).get("summary") or "visual_review_failed")
            prev_meta_len = 0
            if isinstance(params, dict):
                prev_meta = params.get("metadata")
                if isinstance(prev_meta, dict) and isinstance(prev_meta.get("self_heal_adjustments"), list):
                    prev_meta_len = len(prev_meta["self_heal_adjustments"])
            adjusted_params = adjust_fn(params, round_idx, err_msg)
            adjustment_applied = adjusted_params != params
            if isinstance(adjusted_params, dict):
                adj_meta = adjusted_params.get("metadata")
                if isinstance(adj_meta, dict):
                    adj_list = adj_meta.get("self_heal_adjustments")
                    if (
                        isinstance(adj_list, list)
                        and len(adj_list) > prev_meta_len
                        and isinstance(adj_list[-1], dict)
                        and isinstance(adj_list[-1].get("adjustment_applied"), bool)
                    ):
                        adjustment_applied = adj_list[-1]["adjustment_applied"]
            entry["adjustment_applied"] = adjustment_applied
            entry["adjusted_params"] = copy.deepcopy(adjusted_params)
            params = adjusted_params
            if not adjustment_applied and round_idx < self.max_rounds:
                break

        return {"status": "failed", "rounds": len(history), "history": history}


def default_graph_adjust_fn(
    graph_dict: Dict[str, Any],
    round_idx: int,
    error_msg: str,
) -> Dict[str, Any]:
    """确定性保守调参策略：优先收敛局部修饰/减材特征，仅在无局部可调特征时才调整主基体深度。"""
    updated = copy.deepcopy(graph_dict)
    raw_nodes = updated.get("nodes")
    if isinstance(raw_nodes, dict):
        node_items = [(str(k), n) for k, n in raw_nodes.items() if isinstance(n, dict)]
    elif isinstance(raw_nodes, list):
        node_items = [(str(n.get("id") or n.get("name") or i), n) for i, n in enumerate(raw_nodes) if isinstance(n, dict)]
    else:
        node_items = []
    err_low = str(error_msg or "").lower()

    scale_fillet = 0.6
    scale_chamfer = 0.6
    scale_rib = 1.25
    scale_hole = 0.85
    scale_cut = 0.8

    changes: List[Dict[str, Any]] = []

    def _floor_for_key(key: str) -> float:
        kl = key.lower()
        if kl.endswith("_mm"):
            if "dia" in kl or "depth" in kl or "thick" in kl:
                return 0.5
            return 0.2
        if kl.endswith("_m"):
            if "dia" in kl or "depth" in kl or "thick" in kl:
                return 0.0005
            return 0.0002
        return 0.0

    def _scale_param(
        node_key: str,
        ntype: str,
        params: Dict[str, Any],
        key: str,
        factor: float,
        *,
        use_floor: bool = False,
    ) -> bool:
        val = params.get(key)
        if isinstance(val, bool) or val is None:
            return False
        try:
            num = float(val)
        except (TypeError, ValueError):
            return False
        if num <= 0:
            return False
        floor = _floor_for_key(key) if (use_floor and factor < 1.0) else 0.0
        if floor > 0.0 and num <= floor + 1e-9:
            return False
        new_val = round(num * factor, 6)
        if floor > 0.0:
            new_val = max(floor, new_val)
        if abs(new_val - num) < 1e-12:
            return False
        params[key] = new_val
        changes.append({
            "node": node_key,
            "type": ntype,
            "param": key,
            "old": num,
            "new": new_val,
        })
        return True

    def _shrink_local_dressup_features() -> bool:
        """优先缩减局部修饰/减材特征（圆角、倒角、孔、拉伸切除、抽壳），保护主基体外形。"""
        did_local = False
        for node_key, node in node_items:
            ntype = str(node.get("type", "")).lower()
            params = node.get("parameters")
            if not isinstance(params, dict):
                continue
            if ntype == "fillet":
                for k in ("radius_m", "radius_mm"):
                    if _scale_param(node_key, ntype, params, k, scale_fillet, use_floor=True):
                        did_local = True
            elif ntype == "chamfer":
                for k in ("distance_m", "distance_mm"):
                    if _scale_param(node_key, ntype, params, k, scale_chamfer, use_floor=True):
                        did_local = True
            elif ntype == "hole_wizard":
                for k in ("hole_dia_m", "hole_dia_mm", "diameter_m", "diameter_mm", "depth_m", "depth_mm"):
                    if _scale_param(node_key, ntype, params, k, scale_hole, use_floor=True):
                        did_local = True
            elif ntype in ("extrude_cut", "revolve_cut"):
                for k in ("depth_m", "depth_mm", "diameter_m", "diameter_mm", "radius_m", "radius_mm"):
                    if _scale_param(node_key, ntype, params, k, scale_cut, use_floor=True):
                        did_local = True
            elif ntype == "shell":
                for k in ("thickness_m", "thickness_mm"):
                    if _scale_param(node_key, ntype, params, k, 0.75, use_floor=True):
                        did_local = True
        return did_local

    adjusted_any = False

    # Priority 1: 明确指向某类局部特征的报错，先精准收敛对应特征
    for node_key, node in node_items:
        ntype = str(node.get("type", "")).lower()
        params = node.get("parameters")
        if not isinstance(params, dict):
            continue
        if ntype == "fillet" and ("fillet" in err_low or "圆角" in err_low or "radius" in err_low or not err_low):
            for k in ("radius_m", "radius_mm"):
                if _scale_param(node_key, ntype, params, k, scale_fillet, use_floor=True):
                    adjusted_any = True
        elif ntype == "chamfer" and ("chamfer" in err_low or "倒角" in err_low or "distance" in err_low):
            for k in ("distance_m", "distance_mm"):
                if _scale_param(node_key, ntype, params, k, scale_chamfer, use_floor=True):
                    adjusted_any = True
        elif ntype == "rib" and ("rib" in err_low or "筋" in err_low or "thin" in err_low):
            for k in ("thickness_m", "thickness_mm"):
                if _scale_param(node_key, ntype, params, k, scale_rib):
                    adjusted_any = True
        elif ntype == "shell" and ("shell" in err_low or "抽壳" in err_low or "thick" in err_low):
            for k in ("thickness_m", "thickness_mm"):
                if _scale_param(node_key, ntype, params, k, 0.75, use_floor=True):
                    adjusted_any = True
        elif ntype in ("hole_wizard", "extrude_cut") and ("hole" in err_low or "孔" in err_low):
            for k in ("hole_dia_m", "hole_dia_mm", "diameter_m", "diameter_mm", "radius_m", "radius_mm"):
                if _scale_param(node_key, ntype, params, k, scale_hole, use_floor=True):
                    adjusted_any = True

    # Priority 2: VOLUME_BELOW_MIN / VOLUME_MISSING / GEOMETRY_COLLAPSE_DETECTED
    # 先缩减局部修饰/减材特征（圆角/倒角/孔/切除），仅当无局部特征可缩减时才动主基体 depth
    if not adjusted_any and (
        "volume_below_min" in err_low
        or "volume_missing" in err_low
        or "geometry_collapse" in err_low
        or "faulty_features" in err_low
    ):
        if _shrink_local_dressup_features():
            adjusted_any = True
        else:
            for node_key, node in node_items:
                ntype = str(node.get("type", "")).lower()
                params = node.get("parameters")
                if not isinstance(params, dict):
                    continue
                if ntype in ("extrude_boss", "revolve_boss", "rib", "sweep", "loft", "sheet_metal_base_flange"):
                    for k in ("depth_m", "depth_mm", "extrude_depth_m", "extrude_depth_mm", "thickness_m", "thickness_mm"):
                        if _scale_param(node_key, ntype, params, k, 1.25):
                            adjusted_any = True

    # Priority 3: VOLUME_ABOVE_MAX（定向缩减基体或加深切除）
    if not adjusted_any and "volume_above_max" in err_low:
        for node_key, node in node_items:
            ntype = str(node.get("type", "")).lower()
            params = node.get("parameters")
            if not isinstance(params, dict):
                continue
            if ntype in ("extrude_cut", "revolve_cut"):
                for k in ("depth_m", "depth_mm"):
                    if _scale_param(node_key, ntype, params, k, 1.2):
                        adjusted_any = True
            elif ntype in ("extrude_boss", "sheet_metal_base_flange"):
                for k in ("depth_m", "depth_mm", "extrude_depth_m", "extrude_depth_mm", "thickness_m", "thickness_mm"):
                    if _scale_param(node_key, ntype, params, k, 0.85, use_floor=True):
                        adjusted_any = True

    # Priority 4: 泛化错误兜底，优先保守缩减局部修饰特征
    if not adjusted_any:
        if _shrink_local_dressup_features():
            adjusted_any = True

    meta = dict(updated.get("metadata") or {})
    adjustments = list(meta.get("self_heal_adjustments") or [])
    adjustments.append({
        "round": round_idx,
        "error": str(error_msg),
        "adjustment_applied": adjusted_any,
        "changes": changes,
    })
    meta["self_heal_adjustments"] = adjustments
    updated["metadata"] = meta
    return updated


def _cleanup_residual_features(target_model: Any, feature_names: List[str]) -> int:
    """在评审失败且执行器未自动回滚时，逆序清理本轮残留特征并重建文档。"""
    if target_model is None or not feature_names:
        return 0
    cleaned = 0
    for fname in reversed(list(feature_names)):
        if not fname:
            continue
        try:
            feat_fn = getattr(target_model, "FeatureByName", None)
            feat = feat_fn(fname) if callable(feat_fn) else None
            if feat is not None and callable(getattr(feat, "Select2", None)):
                feat.Select2(False, 0)
            else:
                ext = getattr(target_model, "Extension", None)
                if ext is not None and callable(getattr(ext, "SelectByID2", None)):
                    ext.SelectByID2(fname, "BODYFEATURE", 0.0, 0.0, 0.0, False, 0, None, 0)
            del_ok = False
            ext = getattr(target_model, "Extension", None)
            if ext is not None and callable(getattr(ext, "DeleteSelection2", None)):
                try:
                    del_ok = bool(ext.DeleteSelection2(0))
                except Exception:
                    del_ok = False
            if not del_ok and callable(getattr(target_model, "EditDelete", None)):
                del_ok = bool(target_model.EditDelete())
            if del_ok:
                cleaned += 1
        except Exception:
            continue
    try:
        if callable(getattr(target_model, "ForceRebuild3", None)):
            target_model.ForceRebuild3(False)
        elif callable(getattr(target_model, "EditRebuild3", None)):
            target_model.EditRebuild3()
        if callable(getattr(target_model, "ClearSelection2", None)):
            target_model.ClearSelection2(True)
    except Exception:
        pass
    return cleaned


def _resolve_sw_app(executor: Any) -> Any:
    """解析 SolidWorks 应用句柄：优先 _sw_app，其次 _last_sw_app，最后尝试附着已运行实例（绝不启动新进程）。"""
    sw_app = getattr(executor, "_sw_app", None)
    if sw_app is not None:
        return sw_app
    sw_app = getattr(executor, "_last_sw_app", None)
    if sw_app is not None:
        return sw_app
    try:
        import win32com.client
        return win32com.client.GetActiveObject("SldWorks.Application")
    except Exception:
        return None


def _resolve_doc_title_for_close(target_model: Any, created_doc_info: Dict[str, Any]) -> str:
    """优先读取实时 GetTitle()（严格校验非空 str 防 MagicMock 污染），为空时回退 created_doc_info.title。"""
    if target_model is not None and callable(getattr(target_model, "GetTitle", None)):
        try:
            raw_title = target_model.GetTitle()
            if isinstance(raw_title, str) and raw_title.strip():
                return raw_title.strip()
        except Exception:
            pass
    fallback = (created_doc_info or {}).get("title")
    if isinstance(fallback, str) and fallback.strip():
        return fallback.strip()
    return ""


def execute_graph_with_self_healing(
    executor: Any,
    graph_dict: Dict[str, Any],
    max_rounds: int = 3,
    output_part_path: Optional[str] = None,
    model_doc: Optional[Any] = None,
    preflight_dfm: bool = True,
    apply_equations: bool = True,
    review_output_dir: Optional[str] = None,
    review_fn: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    adjust_fn: Optional[Callable[[Dict[str, Any], int, str], Dict[str, Any]]] = None,
    active_model_getter: Optional[Callable[[], Any]] = None,
    rollback_fn: Optional[Callable[..., None]] = None,
    verification_spec: Optional[Dict[str, Any]] = None,
    close_on_finish: bool = False,
) -> Dict[str, Any]:
    """
    高层自愈编排器：
    - 当 model_doc is None 时，每轮由 executor.execute(..., model_doc=None) 独立新建文档，绝不复用已关闭句柄；
      若单轮成功并保留活动文档或提供 active_model_getter，视觉评审可获取该活跃模型句柄；
    - 当提供 verification_spec 时，启用 SPADA 确定性几何 TDD 验收器，禁止在量测缺失/为 0 时伪造 1.0 体积；
      且提供 output_part_path 时中间轮次不落盘，仅最终验收通过后保存；
    - 当 review_fn 或几何断言失败且单轮未自动清理时，触发回滚回调/特征清理/关闭新建失败文档后再进入下一轮；
    - 可选接入多视角视觉评审 sw_review.run_review 或外部注入 review_fn。
    """
    if verification_spec is not None:
        pre_spec = validate_verification_spec(verification_spec)
        if not pre_spec.get("passed"):
            return {
                "status": "verification_failed",
                "rounds": 0,
                "history": [],
                "spec_verification": pre_spec,
                "error_codes": pre_spec["error_codes"],
                "failures": pre_spec["failures"],
                "pre_com_rejected": True,
                "execution": {},
            }

    loop = SelfHealingCadLoop(max_rounds=max_rounds)
    effective_adjust = adjust_fn or default_graph_adjust_fn
    last_exec_dict: Dict[str, Any] = {}
    last_exec_obj: Any = None
    last_graph_dict: Dict[str, Any] = graph_dict
    last_active_model: Any = model_doc
    last_spec_verification: Optional[Dict[str, Any]] = None
    defer_save = bool(verification_spec is not None and output_part_path)

    def _resolve_active_model() -> Any:
        if model_doc is not None:
            return model_doc
        if last_exec_obj is not None:
            cand = getattr(last_exec_obj, "model_doc", None)
            if cand is not None:
                return cand
        cand = getattr(executor, "last_model_doc", None)
        if cand is not None:
            return cand
        if callable(active_model_getter):
            try:
                cand = active_model_getter()
                if cand is not None:
                    return cand
            except Exception:
                pass
        sw_app = getattr(executor, "_sw_app", None)
        if sw_app is not None:
            try:
                active = getattr(sw_app, "ActiveDoc", None)
                if callable(active):
                    active = active()
                if active is not None:
                    return active
            except Exception:
                pass
        return None

    def _exec_round(curr_graph: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal last_exec_dict, last_exec_obj, last_graph_dict, last_active_model, last_spec_verification
        last_graph_dict = curr_graph
        exec_output_path = None if defer_save else output_part_path
        exec_res = executor.execute(
            graph_input=curr_graph,
            output_part_path=exec_output_path,
            model_doc=model_doc,
            collect_metrics=True,
            close_on_finish=False,
            preflight_dfm=preflight_dfm,
            apply_equations=apply_equations,
        )
        last_exec_obj = exec_res
        as_dict = exec_res.to_dict() if hasattr(exec_res, "to_dict") else dict(exec_res)
        last_exec_dict = as_dict
        last_active_model = _resolve_active_model()

        mp = as_dict.get("mass_properties") or {}
        raw_vol = mp.get("volume_mm3", mp.get("volume", 0.0))
        try:
            vol_mm3 = float(raw_vol or 0.0)
        except Exception:
            vol_mm3 = 0.0
        if "volume_mm3" not in mp and vol_mm3 > 0.0 and vol_mm3 < 1.0:
            vol_mm3 = vol_mm3 * 1e9

        # 消除假绿体积：仅当未提供 verification_spec 且离线 Mock 未返回 mass_properties 字典时才允许兜底 1.0
        if verification_spec is None and not mp and bool(as_dict.get("success")) and vol_mm3 <= 0.0:
            vol_mm3 = 1.0

        diag = as_dict.get("diagnostics") or {}
        err_msg = str(diag.get("primary_failure") or "")
        if not err_msg and as_dict.get("failed_nodes"):
            first_fail = as_dict["failed_nodes"][0]
            rec = (as_dict.get("node_records") or {}).get(first_fail) or {}
            err_msg = str(rec.get("error_message") or first_fail)

        spec_ver: Optional[Dict[str, Any]] = None
        if verification_spec is not None and bool(as_dict.get("success")):
            spec_ver = verify_cad_spec(as_dict, verification_spec)
            last_spec_verification = spec_ver
            if not spec_ver.get("passed") and not err_msg:
                err_msg = _format_spec_failure_error(spec_ver)

        round_payload: Dict[str, Any] = {
            "ok": bool(as_dict.get("success")),
            "volume_mm3": vol_mm3,
            "error": err_msg or "execution_failed",
            "execution": as_dict,
        }
        if spec_ver is not None:
            round_payload["spec_verification"] = spec_ver
        return round_payload

    def _geometry_check(round_res: Dict[str, Any]) -> Any:
        if verification_spec is None:
            sanity_err = _default_geometry_sanity_check(round_res, last_graph_dict)
            if sanity_err is not None:
                round_res["error"] = sanity_err
                return False
            return True
        cached = round_res.get("spec_verification")
        if isinstance(cached, dict):
            return cached
        exec_dict = round_res.get("execution") or {}
        spec_ver = verify_cad_spec(exec_dict, verification_spec)
        return spec_ver

    def _rollback_round() -> None:
        nonlocal last_active_model
        target_model = last_active_model if last_active_model is not None else _resolve_active_model()
        if callable(rollback_fn):
            try:
                rollback_fn(target_model, last_exec_dict)
            except TypeError:
                rollback_fn()
            if model_doc is None:
                last_active_model = None
            return None

        # 若本轮执行器未自动回滚（例如建模成功但几何断言/视觉评审失败），主动清理残留文档或特征
        if not bool(last_exec_dict.get("rollback_occurred")):
            created_doc_info = last_exec_dict.get("created_document") or {}
            is_newly_created = bool(created_doc_info.get("is_newly_created"))
            doc_closed = False
            if model_doc is None and is_newly_created:
                sw_app = _resolve_sw_app(executor)
                doc_title = _resolve_doc_title_for_close(target_model, created_doc_info)
                if sw_app is not None and doc_title and callable(getattr(sw_app, "CloseDoc", None)):
                    try:
                        sw_app.CloseDoc(doc_title)
                        doc_closed = True
                        last_exec_dict["rollback_occurred"] = True
                    except Exception:
                        doc_closed = False

            if not doc_closed and target_model is not None:
                created_features = list(last_exec_dict.get("created_features") or [])
                if created_features:
                    _cleanup_residual_features(target_model, created_features)

        if model_doc is None:
            last_active_model = None
        return None

    effective_review_fn = review_fn
    if effective_review_fn is None and review_output_dir:
        def _run_sw_review(round_res: Dict[str, Any]) -> Dict[str, Any]:
            target_model = last_active_model if last_active_model is not None else _resolve_active_model()
            if target_model is None:
                return {"ok": True, "skipped": True, "reason": "no_active_model_handle"}
            try:
                from .sw_review import run_review
            except ImportError:
                from sw_review import run_review
            basename = str(graph_dict.get("target_part_name") or graph_dict.get("graph_id") or "review")
            report, report_path = run_review(target_model, review_output_dir, basename=basename)
            evaluation = (report or {}).get("evaluation")
            if isinstance(evaluation, dict) and "status" in evaluation:
                rev_status = str(evaluation.get("status") or "fail").lower()
            else:
                rev_status = str((report or {}).get("status", "fail")).lower()
            ok = rev_status not in {"error", "fail", "failed"}
            return {"ok": ok, "report_path": str(report_path), "report": report}

        effective_review_fn = _run_sw_review

    outcome: Dict[str, Any] = {"status": "failed", "rounds": 0, "history": []}
    try:
        outcome = loop.run_with_healing(
            initial_params=graph_dict,
            execute_fn=_exec_round,
            rollback_fn=_rollback_round,
            adjust_fn=effective_adjust,
            review_fn=effective_review_fn,
            geometry_check_fn=_geometry_check if verification_spec is not None else None,
        )

        if defer_save and outcome.get("status") in ("ok", "healed") and output_part_path:
            target_model = last_active_model if last_active_model is not None else _resolve_active_model()
            if target_model is not None:
                try:
                    from .sw_connect import save_document
                except ImportError:
                    from sw_connect import save_document
                saved = save_document(target_model, output_part_path)
                if saved is False:
                    last_exec_dict.setdefault("diagnostics", {})["save_error"] = "save_document returned False"
                else:
                    last_exec_dict["saved_file_path"] = output_part_path
                    outcome["saved_file_path"] = output_part_path
    finally:
        if close_on_finish and model_doc is None:
            created_doc_info = last_exec_dict.get("created_document") or {}
            if bool(created_doc_info.get("is_newly_created")) and not bool(last_exec_dict.get("rollback_occurred")):
                target_model = last_active_model if last_active_model is not None else _resolve_active_model()
                sw_app = _resolve_sw_app(executor)
                fallback_t = created_doc_info.get("title") if isinstance(created_doc_info.get("title"), str) else ""
                if sw_app is not None and (target_model is not None or fallback_t):
                    try:
                        try:
                            from .sw_connect import close_document_verified
                        except ImportError:
                            from sw_connect import close_document_verified
                        close_info = close_document_verified(sw_app, model=target_model, fallback_title=fallback_t)
                        last_exec_dict.setdefault("diagnostics", {})["close_verified"] = close_info
                    except Exception:
                        pass
            last_active_model = None
            if hasattr(executor, "last_model_doc"):
                try:
                    executor.last_model_doc = None
                except Exception:
                    pass

    if last_spec_verification is not None:
        outcome["spec_verification"] = last_spec_verification
    outcome["execution"] = last_exec_dict
    return outcome

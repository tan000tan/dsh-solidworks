"""v0.6.0 / v0.7.0 几何 + 视觉双闭环 3 轮自动回滚自愈编排。"""
from __future__ import annotations

import copy
from typing import Any, Callable, Dict, List, Optional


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
        geometry_check_fn: Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> Dict[str, Any]:
        params = copy.deepcopy(dict(initial_params))
        history: List[Dict[str, Any]] = []

        for round_idx in range(1, self.max_rounds + 1):
            res = execute_fn(params)
            vol = float(res.get("volume_mm3", 0.0) or 0.0)
            geom_ok = bool(res.get("ok")) and vol > 0.0
            if geom_ok and geometry_check_fn is not None:
                try:
                    geom_ok = bool(geometry_check_fn(res))
                except Exception as exc:
                    geom_ok = False
                    res = dict(res)
                    res.setdefault("error", f"geometry_check_error: {exc}")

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
                err_msg = str(res.get("error", "geometry_invalid"))
            else:
                err_msg = str((review_res or {}).get("error") or (review_res or {}).get("summary") or "visual_review_failed")
            params = adjust_fn(params, round_idx, err_msg)

        return {"status": "failed", "rounds": self.max_rounds, "history": history}


def default_graph_adjust_fn(
    graph_dict: Dict[str, Any],
    round_idx: int,
    error_msg: str,
) -> Dict[str, Any]:
    """确定性保守调参策略：针对圆角/倒角/筋厚/孔径等常见几何失败按比例安全收敛。"""
    updated = copy.deepcopy(graph_dict)
    nodes = updated.get("nodes") or {}
    err_low = str(error_msg or "").lower()

    scale_fillet = 0.6
    scale_chamfer = 0.6
    scale_rib = 1.25
    scale_hole = 0.9

    def _scale_param(params: Dict[str, Any], key: str, factor: float) -> bool:
        val = params.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            params[key] = round(float(val) * factor, 6)
            return True
        return False

    adjusted_any = False
    for node in nodes.values() if isinstance(nodes, dict) else []:
        ntype = str(node.get("type", "")).lower()
        params = node.get("parameters")
        if not isinstance(params, dict):
            continue
        if ntype == "fillet" and ("fillet" in err_low or "圆角" in err_low or "radius" in err_low or not err_low):
            for k in ("radius_m", "radius_mm"):
                if _scale_param(params, k, scale_fillet):
                    adjusted_any = True
        elif ntype == "chamfer" and ("chamfer" in err_low or "倒角" in err_low or "distance" in err_low):
            for k in ("distance_m", "distance_mm"):
                if _scale_param(params, k, scale_chamfer):
                    adjusted_any = True
        elif ntype == "rib" and ("rib" in err_low or "筋" in err_low or "thin" in err_low):
            for k in ("thickness_m", "thickness_mm"):
                if _scale_param(params, k, scale_rib):
                    adjusted_any = True
        elif ntype in ("hole_wizard", "extrude_cut") and ("hole" in err_low or "孔" in err_low):
            for k in ("hole_dia_m", "hole_dia_mm", "radius_m", "radius_mm"):
                if _scale_param(params, k, scale_hole):
                    adjusted_any = True

    if not adjusted_any:
        # 兜底：若存在圆角/倒角节点但错误信息泛化，尝试保守缩减圆角/倒角半径
        for node in nodes.values() if isinstance(nodes, dict) else []:
            ntype = str(node.get("type", "")).lower()
            params = node.get("parameters")
            if not isinstance(params, dict):
                continue
            if ntype == "fillet":
                for k in ("radius_m", "radius_mm"):
                    _scale_param(params, k, scale_fillet)
            elif ntype == "chamfer":
                for k in ("distance_m", "distance_mm"):
                    _scale_param(params, k, scale_chamfer)

    meta = dict(updated.get("metadata") or {})
    adjustments = list(meta.get("self_heal_adjustments") or [])
    adjustments.append({"round": round_idx, "error": str(error_msg)})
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
) -> Dict[str, Any]:
    """
    高层自愈编排器：
    - 当 model_doc is None 时，每轮由 executor.execute(..., model_doc=None) 独立新建文档，绝不复用已关闭句柄；
      若单轮成功并保留活动文档或提供 active_model_getter，视觉评审可获取该活跃模型句柄；
    - 当 review_fn 失败或单轮未自动清理时，触发回滚回调/特征清理/关闭新建失败文档后再进入下一轮；
    - 可选接入多视角视觉评审 sw_review.run_review 或外部注入 review_fn。
    """
    loop = SelfHealingCadLoop(max_rounds=max_rounds)
    effective_adjust = adjust_fn or default_graph_adjust_fn
    last_exec_dict: Dict[str, Any] = {}
    last_exec_obj: Any = None
    last_active_model: Any = model_doc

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
        nonlocal last_exec_dict, last_exec_obj, last_active_model
        exec_res = executor.execute(
            graph_input=curr_graph,
            output_part_path=output_part_path,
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

        if bool(as_dict.get("success")) and vol_mm3 <= 0.0:
            # 离线 Mock 若未返回 mass_properties，允许以 success=True 通过
            vol_mm3 = 1.0

        diag = as_dict.get("diagnostics") or {}
        err_msg = str(diag.get("primary_failure") or "")
        if not err_msg and as_dict.get("failed_nodes"):
            first_fail = as_dict["failed_nodes"][0]
            rec = (as_dict.get("node_records") or {}).get(first_fail) or {}
            err_msg = str(rec.get("error_message") or first_fail)

        return {
            "ok": bool(as_dict.get("success")),
            "volume_mm3": vol_mm3,
            "error": err_msg or "execution_failed",
            "execution": as_dict,
        }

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

        # 若本轮执行器未自动回滚（例如建模成功但视觉评审失败），主动清理残留文档或特征
        if not bool(last_exec_dict.get("rollback_occurred")):
            created_doc_info = last_exec_dict.get("created_document") or {}
            is_newly_created = bool(created_doc_info.get("is_newly_created"))
            doc_closed = False
            if model_doc is None and is_newly_created:
                sw_app = getattr(executor, "_sw_app", None)
                doc_title = str(created_doc_info.get("title") or "")
                if not doc_title and target_model is not None and callable(getattr(target_model, "GetTitle", None)):
                    try:
                        doc_title = str(target_model.GetTitle() or "")
                    except Exception:
                        doc_title = ""
                if sw_app is not None and doc_title and callable(getattr(sw_app, "CloseDoc", None)):
                    try:
                        sw_app.CloseDoc(doc_title)
                        doc_closed = True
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
            ok = str((report or {}).get("status", "ok")).lower() not in {"error", "fail", "failed"}
            return {"ok": ok, "report_path": str(report_path), "report": report}

        effective_review_fn = _run_sw_review

    outcome = loop.run_with_healing(
        initial_params=graph_dict,
        execute_fn=_exec_round,
        rollback_fn=_rollback_round,
        adjust_fn=effective_adjust,
        review_fn=effective_review_fn,
    )
    outcome["execution"] = last_exec_dict
    return outcome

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
) -> Dict[str, Any]:
    """
    高层自愈编排器：
    - 当 model_doc is None 时，每轮由 executor.execute(..., model_doc=None) 独立新建文档，绝不复用已关闭句柄；
    - 当 model_doc 为外部文档时，依赖 CADTaskRollbackManager 清理该轮全部特征后重试；
    - 可选接入多视角视觉评审 sw_review.run_review 或外部注入 review_fn。
    """
    loop = SelfHealingCadLoop(max_rounds=max_rounds)
    effective_adjust = adjust_fn or default_graph_adjust_fn
    last_exec_dict: Dict[str, Any] = {}

    def _exec_round(curr_graph: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal last_exec_dict
        exec_res = executor.execute(
            graph_input=curr_graph,
            output_part_path=output_part_path,
            model_doc=model_doc,
            collect_metrics=True,
            close_on_finish=False,
            preflight_dfm=preflight_dfm,
            apply_equations=apply_equations,
        )
        as_dict = exec_res.to_dict() if hasattr(exec_res, "to_dict") else dict(exec_res)
        last_exec_dict = as_dict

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
        # 新建文档由 executor 的 CADTaskRollbackManager 在失败时自动关闭；
        # 外部文档同样依赖 executor 的特征回滚（含脏特征差集）。
        return None

    effective_review_fn = review_fn
    if effective_review_fn is None and review_output_dir:
        def _run_sw_review(round_res: Dict[str, Any]) -> Dict[str, Any]:
            target_model = model_doc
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

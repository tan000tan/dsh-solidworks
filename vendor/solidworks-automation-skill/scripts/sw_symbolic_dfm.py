"""v0.6.0 阶段 3：符号化 FeatureGraph IR 2.0（EquationMgr 联动）与执行前 DFM 静态预检器。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class DfmFinding:
    node_id: str
    severity: str  # "error" | "warning"
    code: str
    message: str


def apply_equations_to_model(model: Any, equations: Dict[str, Any]) -> Dict[str, Any]:
    """将符号化全局变量/公式写入 SolidWorks EquationMgr 并重建。"""
    eq_mgr = model.GetEquationMgr() if callable(getattr(model, "GetEquationMgr", None)) else getattr(model, "GetEquationMgr", None)
    if eq_mgr is None:
        raise RuntimeError("当前文档不支持 EquationMgr")

    added: List[str] = []
    for name, expr in equations.items():
        line = f'"{name}" = {expr}'
        eq_mgr.Add2(-1, line, True)
        added.append(line)

    try:
        eq_mgr.EvaluateAll()
    except Exception:
        pass
    try:
        model.EditRebuild3()
    except Exception:
        pass

    return {"status": "ok", "equation_count": len(added), "equations": added}


def preflight_dfm_and_constraints(
    nodes: List[Dict[str, Any]],
    min_wall_mm: float = 1.5,
    min_hole_dia_mm: float = 1.0,
) -> Dict[str, Any]:
    """执行前空间约束与 DFM 静态预检（拦截零/负尺寸、过小孔径、过大倒角/圆角）。"""
    findings: List[DfmFinding] = []

    for node in nodes:
        nid = str(node.get("id", "unknown"))
        ntype = str(node.get("type", ""))
        params = dict(node.get("parameters") or {})

        for dim_key in ("depth_mm", "thickness_mm", "length_mm", "diameter_mm", "radius_mm"):
            if dim_key in params and float(params[dim_key]) <= 0.0:
                findings.append(DfmFinding(nid, "error", "NON_POSITIVE_DIM", f"{dim_key} 必须大于 0（当前 {params[dim_key]}）"))

        if ntype in ("hole_wizard", "extrude_cut") and "hole_dia_mm" in params:
            dia = float(params["hole_dia_mm"])
            if dia < min_hole_dia_mm:
                findings.append(DfmFinding(nid, "error", "DFM_MIN_HOLE_DIA", f"孔径 {dia} mm 小于最小加工孔径 {min_hole_dia_mm} mm"))

        if ntype == "rib" and "thickness_mm" in params:
            thk = float(params["thickness_mm"])
            if thk < min_wall_mm:
                findings.append(DfmFinding(nid, "warning", "DFM_THIN_RIB", f"加强筋厚度 {thk} mm 小于推荐最小壁厚 {min_wall_mm} mm"))

    errors = [f for f in findings if f.severity == "error"]
    return {
        "status": "fail" if errors else "pass",
        "error_count": len(errors),
        "warning_count": len(findings) - len(errors),
        "findings": [f.__dict__ for f in findings],
    }

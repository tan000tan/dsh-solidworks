"""v0.6.0 / v0.7.0 符号化 FeatureGraph IR 2.0（受限 AST 求值、EquationMgr 联动、DFM 预检与工业模板 IR 生成）。"""
from __future__ import annotations

import ast
import copy
import json
import math
import operator
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union


@dataclass
class DfmFinding:
    node_id: str
    severity: str  # "error" | "warning"
    code: str
    message: str


_ALLOWED_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_ALLOWED_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_ALLOWED_FUNCS = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
}

_QUOTED_VAR_RE = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*)"')
_MAX_EXPONENT = 16
_MAX_EXPR_LENGTH = 512
_MAX_AST_NODES = 128
_MAX_AST_DEPTH = 24


def _preprocess_solidworks_expr(expr: str) -> str:
    """将 SolidWorks 风格双引号变量引用（如 \"width\" * 0.5）转为标准标识符。"""
    return _QUOTED_VAR_RE.sub(r"\1", expr.strip())


def _validate_ast_limits(tree: ast.AST, expr: str) -> None:
    """非递归校验 AST 节点总数与最大嵌套深度，防止超深递归或复杂度爆炸。"""
    node_count = 0
    stack: List[Tuple[ast.AST, int]] = [(tree, 0)]
    while stack:
        current, depth = stack.pop()
        node_count += 1
        if node_count > _MAX_AST_NODES:
            raise ValueError(f"符号表达式 AST 节点数超限（上限 {_MAX_AST_NODES}）: '{expr[:64]}'")
        if depth > _MAX_AST_DEPTH:
            raise ValueError(f"符号表达式嵌套深度超限（上限 {_MAX_AST_DEPTH}）: '{expr[:64]}'")
        for child in ast.iter_child_nodes(current):
            stack.append((child, depth + 1))


def evaluate_symbolic_expression(
    expr: Union[int, float, str],
    env: Optional[Dict[str, float]] = None,
) -> float:
    """无 eval() 的受限 AST 算术求值器。仅允许常量、四则/整除/取模/幂、正负号、变量与白名单函数。"""
    if isinstance(expr, bool):
        raise ValueError(f"符号表达式不支持布尔值: {expr!r}")
    if isinstance(expr, (int, float)):
        val = float(expr)
        if not math.isfinite(val):
            raise ValueError(f"符号表达式数值非法（非有限数）: {expr!r}")
        return val
    if not isinstance(expr, str):
        raise ValueError(f"不支持的符号表达式类型: {type(expr).__name__}")

    if len(expr) > _MAX_EXPR_LENGTH:
        raise ValueError(f"符号表达式长度超限（上限 {_MAX_EXPR_LENGTH} 字符）")

    cleaned = _preprocess_solidworks_expr(expr)
    if not cleaned:
        raise ValueError("符号表达式不能为空")
    if len(cleaned) > _MAX_EXPR_LENGTH:
        raise ValueError(f"符号表达式长度超限（上限 {_MAX_EXPR_LENGTH} 字符）")

    try:
        tree = ast.parse(cleaned, mode="eval")
    except (SyntaxError, RecursionError, MemoryError) as exc:
        raise ValueError(f"符号表达式语法或嵌套错误 '{expr[:64]}': {exc}") from exc

    _validate_ast_limits(tree, expr)

    scope = env or {}

    def _eval_node(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval_node(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError(f"不支持的常量类型: {node.value!r}")
            val = float(node.value)
            if not math.isfinite(val):
                raise ValueError(f"不支持的非有限常量: {node.value!r}")
            return val
        if isinstance(node, ast.Name):
            if node.id not in scope:
                raise ValueError(f"未定义的符号变量: {node.id}")
            val = float(scope[node.id])
            if not math.isfinite(val):
                raise ValueError(f"符号变量数值非法（非有限数）: {node.id}")
            return val
        if isinstance(node, ast.UnaryOp):
            op_fn = _ALLOWED_UNARY_OPS.get(type(node.op))
            if op_fn is None:
                raise ValueError(f"不支持的一元运算符: {type(node.op).__name__}")
            return float(op_fn(_eval_node(node.operand)))
        if isinstance(node, ast.BinOp):
            op_fn = _ALLOWED_BIN_OPS.get(type(node.op))
            if op_fn is None:
                raise ValueError(f"不支持的二元运算符: {type(node.op).__name__}")
            left = _eval_node(node.left)
            right = _eval_node(node.right)
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0.0:
                raise ValueError(f"符号表达式除零错误: '{expr}'")
            if isinstance(node.op, ast.Pow) and abs(right) > _MAX_EXPONENT:
                raise ValueError(f"符号表达式指数过大（上限 {_MAX_EXPONENT}）: '{expr}'")
            res = float(op_fn(left, right))
            if not math.isfinite(res):
                raise ValueError(f"符号表达式计算溢出（非有限数）: '{expr}'")
            return res
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_FUNCS:
                raise ValueError(f"不允许调用未授权函数: {ast.dump(node.func)}")
            if node.keywords:
                raise ValueError("白名单函数不支持关键字参数")
            fn = _ALLOWED_FUNCS[node.func.id]
            args = [_eval_node(a) for a in node.args]
            res = float(fn(*args))
            if not math.isfinite(res):
                raise ValueError(f"符号表达式函数结果溢出（非有限数）: '{expr}'")
            return res
        raise ValueError(f"不支持的 AST 语法节点: {type(node).__name__}")

    try:
        result = _eval_node(tree)
    except ValueError:
        raise
    except (OverflowError, RecursionError, ArithmeticError, TypeError) as exc:
        raise ValueError(f"符号表达式求值异常 '{expr[:64]}': {exc}") from exc

    if not math.isfinite(result):
        raise ValueError(f"符号表达式计算结果溢出（非有限数）: '{expr[:64]}'")
    return result


def _extract_referenced_names(expr: Any) -> List[str]:
    if not isinstance(expr, str) or len(expr) > _MAX_EXPR_LENGTH:
        return []
    cleaned = _preprocess_solidworks_expr(expr)
    if not cleaned or len(cleaned) > _MAX_EXPR_LENGTH:
        return []
    try:
        tree = ast.parse(cleaned, mode="eval")
    except (SyntaxError, RecursionError, MemoryError):
        return []
    names: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id not in _ALLOWED_FUNCS:
            names.append(node.id)
    return names


def _resolve_equation_env(equations: Optional[Dict[str, Any]]) -> Dict[str, float]:
    """迭代收敛求解全局变量方程组，检测循环引用并抛出 ValueError。"""
    if not equations:
        return {}

    raw = dict(equations)
    # 先静态检查已知循环引用
    visiting: set[str] = set()
    visited: set[str] = set()

    def _check_cycle(key: str) -> None:
        if key in visiting:
            raise ValueError(f"检测到方程循环引用: {key}")
        if key in visited:
            return
        visiting.add(key)
        for dep in _extract_referenced_names(raw.get(key)):
            if dep in raw:
                _check_cycle(dep)
        visiting.remove(key)
        visited.add(key)

    for k in raw:
        _check_cycle(k)

    env: Dict[str, float] = {}
    pending = dict(raw)
    max_passes = len(pending) + 2
    for _ in range(max_passes):
        if not pending:
            break
        progressed = False
        last_err: Optional[Exception] = None
        for k in list(pending.keys()):
            try:
                env[k] = evaluate_symbolic_expression(pending[k], env)
                del pending[k]
                progressed = True
            except ValueError as exc:
                last_err = exc
                if "未定义的符号变量" not in str(exc):
                    raise
        if not progressed:
            raise ValueError(f"无法收敛求解方程组，剩余未决变量: {sorted(pending.keys())} ({last_err})")
    return env


_SYMBOLIC_SKIP_KEYS = frozenset({
    "plane", "base_plane", "shape", "type", "sketch_name", "profile_sketch_name",
    "path_sketch_name", "seed_feature", "axis", "hole_type", "size", "name",
    "operation", "mirror_plane_name", "mirror_plane", "feature_name",
    "axis_name", "axis_sketch_name", "normal_dir", "surface_type",
})

_SYMBOLIC_NUMERIC_KEYS = frozenset({
    "count", "sides", "k_factor", "profile_points", "points",
})


def _should_eval_symbolic_str(key_hint: str, val: str) -> bool:
    if key_hint in _SYMBOLIC_SKIP_KEYS:
        return False
    if (
        key_hint.endswith("_mm")
        or key_hint.endswith("_m")
        or key_hint.endswith("_deg")
        or key_hint.endswith("_rad")
        or key_hint in _SYMBOLIC_NUMERIC_KEYS
        or '"' in val
    ):
        return True
    return False


def _resolve_symbolic_value(
    val: Any,
    key_hint: str,
    nid: str,
    env: Dict[str, float],
    findings: List[DfmFinding],
) -> Any:
    if isinstance(val, dict):
        return {
            k: _resolve_symbolic_value(v, str(k), nid, env, findings)
            for k, v in val.items()
        }
    if isinstance(val, list):
        return [
            _resolve_symbolic_value(item, key_hint, nid, env, findings)
            for item in val
        ]
    if isinstance(val, str) and _should_eval_symbolic_str(key_hint, val):
        try:
            return evaluate_symbolic_expression(val, env)
        except ValueError as exc:
            findings.append(DfmFinding(nid, "error", "SYMBOLIC_EXPR_ERROR", f"参数 {key_hint} 表达式求值失败: {exc}"))
            return val
    return val


def resolve_symbolic_parameters(
    nodes: Union[List[Dict[str, Any]], Dict[str, Dict[str, Any]]],
    equations: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, float], List[DfmFinding]]:
    """
    先求值 equations 得到变量环境，再对节点参数生成求值后的深拷贝副本（不破坏原始节点）。
    支持递归求值嵌套 dict 与 list（如复合草图 entities、profile_points、sketch_fillets）。
    返回: (resolved_nodes_list, resolved_env, findings)
    """
    findings: List[DfmFinding] = []
    env: Dict[str, float] = {}
    try:
        env = _resolve_equation_env(equations)
    except ValueError as exc:
        findings.append(DfmFinding("__equations__", "error", "SYMBOLIC_EXPR_ERROR", str(exc)))

    if isinstance(nodes, dict):
        items = []
        for nid, nval in nodes.items():
            ncopy = copy.deepcopy(nval) if isinstance(nval, dict) else {"id": nid}
            ncopy.setdefault("id", nid)
            items.append(ncopy)
    else:
        items = [copy.deepcopy(n) for n in nodes]

    resolved_nodes: List[Dict[str, Any]] = []
    for node in items:
        nid = str(node.get("id", "unknown"))
        params = dict(node.get("parameters") or {})
        node["parameters"] = _resolve_symbolic_value(params, "", nid, env, findings)
        resolved_nodes.append(node)

    return resolved_nodes, env, findings


def _com_get(obj: Any, attr: str, *args: Any, default: Any = None) -> Any:
    """兼容 pywin32 CDispatch 属性/方法调用（避免把无参 COM 属性返回的 CDispatch 误当 callable 再次调用）。"""
    try:
        from .sw_connect import get_com_member
    except ImportError:
        try:
            from sw_connect import get_com_member
        except ImportError:
            get_com_member = None
    if get_com_member is not None:
        return get_com_member(obj, attr, *args, default=default)
    val = getattr(obj, attr, default)
    if callable(val):
        if not args:
            tname = type(val).__name__
            tmod = getattr(type(val), "__module__", "") or ""
            if tname == "CDispatch" or (
                tmod.startswith("win32com")
                and tname not in ("function", "method", "builtin_function_or_method")
            ):
                return val
        return val(*args)
    return val


def apply_equations_to_model(model: Any, equations: Dict[str, Any]) -> Dict[str, Any]:
    """将符号化全局变量/公式写入 SolidWorks EquationMgr（支持同名覆盖更新）并重建。"""
    eq_mgr = _com_get(model, "GetEquationMgr", default=None)
    if eq_mgr is None:
        raise RuntimeError("当前文档不支持 EquationMgr")

    existing_index_by_name: Dict[str, int] = {}
    raw_count = _com_get(eq_mgr, "GetCount", default=0)
    if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count > 0:
        for i in range(raw_count):
            try:
                eq_str = eq_mgr.Equation(i)
                if isinstance(eq_str, str) and "=" in eq_str:
                    lhs = eq_str.split("=", 1)[0].strip()
                    if lhs.startswith('"') and lhs.endswith('"'):
                        existing_index_by_name[lhs[1:-1]] = i
            except Exception:
                continue

    # 先收集所有待替换的旧方程索引并按降序删除，彻底避免前排删除导致后排索引前移错删
    indices_to_delete: List[Tuple[int, str]] = [
        (existing_index_by_name[name], name)
        for name in equations
        if name in existing_index_by_name
    ]
    deleted_names: set[str] = set()
    for idx, name in sorted(indices_to_delete, key=lambda item: item[0], reverse=True):
        try:
            eq_mgr.Delete(idx)
            deleted_names.add(name)
        except Exception:
            continue

    added: List[str] = []
    updated: List[str] = []
    for name, expr in equations.items():
        line = f'"{name}" = {expr}'
        eq_mgr.Add2(-1, line, True)
        if name in deleted_names:
            updated.append(line)
        else:
            added.append(line)

    try:
        eq_mgr.EvaluateAll()
    except Exception:
        pass
    try:
        model.EditRebuild3()
    except Exception:
        pass

    all_eqs = added + updated
    return {
        "status": "ok",
        "equation_count": len(all_eqs),
        "added_count": len(added),
        "updated_count": len(updated),
        "added": added,
        "updated": updated,
        "equations": all_eqs,
    }


def _get_dim_mm(params: Dict[str, Any], mm_key: str, m_key: str) -> Optional[float]:
    if mm_key in params and isinstance(params[mm_key], (int, float)) and not isinstance(params[mm_key], bool):
        return float(params[mm_key])
    if m_key in params and isinstance(params[m_key], (int, float)) and not isinstance(params[m_key], bool):
        return float(params[m_key]) * 1000.0
    return None


def preflight_dfm_and_constraints(
    nodes: List[Dict[str, Any]],
    min_wall_mm: float = 1.5,
    min_hole_dia_mm: float = 1.0,
    equations: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """执行前空间约束与 DFM 静态预检（支持符号表达式求值、*_mm/*_m 双单位兼容）。"""
    resolved_nodes, resolved_env, findings = resolve_symbolic_parameters(nodes, equations=equations)

    dim_pairs = (
        ("depth_mm", "depth_m"),
        ("thickness_mm", "thickness_m"),
        ("length_mm", "length_m"),
        ("diameter_mm", "diameter_m"),
        ("radius_mm", "radius_m"),
    )

    nested_dim_pairs = (
        ("radius_mm", "radius_m"),
        ("diameter_mm", "diameter_m"),
        ("width_mm", "width_m"),
        ("height_mm", "height_m"),
        ("length_mm", "length_m"),
    )

    for node in resolved_nodes:
        nid = str(node.get("id", "unknown"))
        ntype = str(node.get("type", ""))
        params = dict(node.get("parameters") or {})

        for mm_key, m_key in dim_pairs:
            val_mm = _get_dim_mm(params, mm_key, m_key)
            if val_mm is not None and val_mm <= 0.0:
                bad_key = mm_key if mm_key in params else m_key
                findings.append(DfmFinding(nid, "error", "NON_POSITIVE_DIM", f"{bad_key} 必须大于 0（当前 {params[bad_key]}）"))

        for container_key in ("entities", "sketch_fillets"):
            sub_items = params.get(container_key)
            if isinstance(sub_items, list):
                for idx, sub in enumerate(sub_items):
                    if not isinstance(sub, dict):
                        continue
                    for mm_key, m_key in nested_dim_pairs:
                        val_mm = _get_dim_mm(sub, mm_key, m_key)
                        if val_mm is not None and val_mm <= 0.0:
                            bad_key = mm_key if mm_key in sub else m_key
                            findings.append(
                                DfmFinding(
                                    nid,
                                    "error",
                                    "NON_POSITIVE_DIM",
                                    f"{container_key}[{idx}].{bad_key} 必须大于 0（当前 {sub[bad_key]}）",
                                )
                            )

        if ntype in ("hole_wizard", "extrude_cut"):
            dia = _get_dim_mm(params, "hole_dia_mm", "hole_dia_m")
            if dia is not None and dia < min_hole_dia_mm:
                findings.append(DfmFinding(nid, "error", "DFM_MIN_HOLE_DIA", f"孔径 {dia:.3f} mm 小于最小加工孔径 {min_hole_dia_mm} mm"))

        if ntype == "rib":
            thk = _get_dim_mm(params, "thickness_mm", "thickness_m")
            if thk is not None and thk < min_wall_mm:
                findings.append(DfmFinding(nid, "warning", "DFM_THIN_RIB", f"加强筋厚度 {thk:.3f} mm 小于推荐最小壁厚 {min_wall_mm} mm"))

    errors = [f for f in findings if f.severity == "error"]
    return {
        "status": "fail" if errors else "pass",
        "error_count": len(errors),
        "warning_count": len(findings) - len(errors),
        "resolved_equations": resolved_env,
        "findings": [f.__dict__ for f in findings],
    }


def _templates_json_path() -> Path:
    return Path(__file__).resolve().parent.parent / "templates" / "industrial_templates.json"


def load_industrial_templates() -> List[Dict[str, Any]]:
    """读取 templates/industrial_templates.json 返回 5 套工业零件模板列表。"""
    tpl_path = _templates_json_path()
    data = json.loads(tpl_path.read_text(encoding="utf-8"))
    templates = data.get("templates") or []
    return [dict(t) for t in templates]


def build_template_feature_graph(
    template_id: str,
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """根据模板 ID 与可选参数覆盖生成标准 FeatureGraphIR 字典（附 equations 与 dfm_preflight）。"""
    templates = {t["id"]: t for t in load_industrial_templates()}
    if template_id not in templates:
        raise ValueError(f"未知工业模板 ID: {template_id}，可选: {sorted(templates.keys())}")

    tpl = templates[template_id]
    p: Dict[str, Any] = dict(tpl.get("parameters") or {})
    if overrides:
        p.update(overrides)

    equations: Dict[str, Any] = {}
    nodes: Dict[str, Dict[str, Any]] = {}

    if template_id == "flange_bearing_housing":
        equations = {
            "outer_dia": float(p["outer_dia_mm"]),
            "bore_dia": float(p["bore_dia_mm"]),
            "thickness": float(p["thickness_mm"]),
            "bolt_pcd": float(p["bolt_pcd_mm"]),
        }
        nodes = {
            "sk_flange": {
                "type": "sketch_2d",
                "name": "Sketch_Flange",
                "parameters": {"plane": "Front Plane", "shape": "circle", "radius_m": '("outer_dia" / 2.0) / 1000.0'},
                "depends_on": [],
            },
            "boss_flange": {
                "type": "extrude_boss",
                "name": "Boss_Flange",
                "parameters": {"depth_m": '"thickness" / 1000.0'},
                "depends_on": ["sk_flange"],
            },
            "sk_bore": {
                "type": "sketch_2d",
                "name": "Sketch_Bore",
                "parameters": {"plane": "Front Plane", "shape": "circle", "radius_m": '("bore_dia" / 2.0) / 1000.0'},
                "depends_on": ["boss_flange"],
            },
            "cut_bore": {
                "type": "extrude_cut",
                "name": "Cut_Bore",
                "parameters": {"depth_m": '"thickness" / 1000.0', "hole_dia_mm": '"bore_dia"'},
                "depends_on": ["sk_bore"],
            },
        }
    elif template_id == "stepped_drive_shaft":
        equations = {
            "d1": float(p["d1_mm"]),
            "l1": float(p["l1_mm"]),
            "d2": float(p["d2_mm"]),
            "l2": float(p["l2_mm"]),
            "chamfer": float(p["chamfer_mm"]),
        }
        nodes = {
            "sk_stage1": {
                "type": "sketch_2d",
                "name": "Sketch_Stage1",
                "parameters": {"plane": "Front Plane", "shape": "circle", "radius_m": '("d1" / 2.0) / 1000.0'},
                "depends_on": [],
            },
            "boss_stage1": {
                "type": "extrude_boss",
                "name": "Boss_Stage1",
                "parameters": {"depth_m": '"l1" / 1000.0'},
                "depends_on": ["sk_stage1"],
            },
            "plane_step": {
                "type": "reference_plane",
                "name": "Plane_Step",
                "parameters": {"base_plane": "Front Plane", "offset_m": '"l1" / 1000.0'},
                "depends_on": ["boss_stage1"],
            },
            "sk_stage2": {
                "type": "sketch_2d",
                "name": "Sketch_Stage2",
                "parameters": {"plane": "Plane_Step", "shape": "circle", "radius_m": '("d2" / 2.0) / 1000.0'},
                "depends_on": ["plane_step"],
            },
            "boss_stage2": {
                "type": "extrude_boss",
                "name": "Boss_Stage2",
                "parameters": {"depth_m": '"l2" / 1000.0'},
                "depends_on": ["sk_stage2"],
            },
            "chamfer_end": {
                "type": "chamfer",
                "name": "Chamfer_End",
                "parameters": {
                    "distance_m": '"chamfer" / 1000.0',
                    "angle_deg": 45.0,
                    "edge_semantics": {"circular": True, "max_edges": 1},
                },
                "depends_on": ["boss_stage2"],
            },
        }
    elif template_id == "l_mounting_bracket":
        equations = {
            "width": float(p["width_mm"]),
            "height": float(p["height_mm"]),
            "wall": float(p["wall_mm"]),
            "rib_thickness": float(p["rib_thickness_mm"]),
        }
        nodes = {
            "sk_base": {
                "type": "sketch_2d",
                "name": "Sketch_Base",
                "parameters": {"plane": "Top Plane", "shape": "rectangle", "width_m": '"width" / 1000.0', "height_m": '"width" / 1000.0'},
                "depends_on": [],
            },
            "boss_base": {
                "type": "extrude_boss",
                "name": "Boss_Base",
                "parameters": {"depth_m": '"wall" / 1000.0'},
                "depends_on": ["sk_base"],
            },
            "sk_vertical": {
                "type": "sketch_2d",
                "name": "Sketch_Vertical",
                "parameters": {
                    "plane": "Front Plane",
                    "shape": "rectangle",
                    "width_m": '"width" / 1000.0',
                    "height_m": '"height" / 1000.0',
                    "cx_m": 0.0,
                    "cy_m": '("height" / 2.0) / 1000.0',
                },
                "depends_on": ["boss_base"],
            },
            "boss_vertical": {
                "type": "extrude_boss",
                "name": "Boss_Vertical",
                "parameters": {"depth_m": '"wall" / 1000.0'},
                "depends_on": ["sk_vertical"],
            },
            "sk_rib": {
                "type": "sketch_2d",
                "name": "Sketch_Rib",
                "parameters": {
                    "plane": "Right Plane",
                    "shape": "line",
                    "x1_m": '"wall" / 1000.0',
                    "y1_m": '"height" / 1000.0',
                    "x2_m": '"width" / 2000.0',
                    "y2_m": '"wall" / 1000.0',
                },
                "depends_on": ["boss_vertical"],
            },
            "rib_support": {
                "type": "rib",
                "name": "Rib_Support",
                "parameters": {"thickness_m": '"rib_thickness" / 1000.0'},
                "depends_on": ["sk_rib"],
            },
        }
    elif template_id == "sheet_metal_enclosure_tray":
        equations = {
            "length": float(p["length_mm"]),
            "width": float(p["width_mm"]),
            "thickness": float(p["thickness_mm"]),
            "bend_radius": float(p["bend_radius_mm"]),
        }
        nodes = {
            "sk_tray": {
                "type": "sketch_2d",
                "name": "Sketch_Tray",
                "parameters": {"plane": "Top Plane", "shape": "rectangle", "width_m": '"length" / 1000.0', "height_m": '"width" / 1000.0'},
                "depends_on": [],
            },
            "base_flange": {
                "type": "sheet_metal_base_flange",
                "name": "Base_Flange",
                "parameters": {"thickness_m": '"thickness" / 1000.0', "bend_radius_m": '"bend_radius" / 1000.0', "k_factor": 0.5},
                "depends_on": ["sk_tray"],
            },
            "edge_flange": {
                "type": "sheet_metal_edge_flange",
                "name": "Edge_Flange",
                "parameters": {"length_m": 0.02, "angle_deg": 90.0, "edge_index": 0},
                "depends_on": ["base_flange"],
            },
        }
    elif template_id == "manifold_valve_block":
        equations = {
            "x_len": float(p["x_mm"]),
            "y_len": float(p["y_mm"]),
            "z_len": float(p["z_mm"]),
            "port_dia": float(p["port_dia_mm"]),
        }
        nodes = {
            "sk_block": {
                "type": "sketch_2d",
                "name": "Sketch_Block",
                "parameters": {"plane": "Top Plane", "shape": "rectangle", "width_m": '"x_len" / 1000.0', "height_m": '"y_len" / 1000.0'},
                "depends_on": [],
            },
            "boss_block": {
                "type": "extrude_boss",
                "name": "Boss_Block",
                "parameters": {"depth_m": '"z_len" / 1000.0'},
                "depends_on": ["sk_block"],
            },
            "sk_port": {
                "type": "sketch_2d",
                "name": "Sketch_Port",
                "parameters": {"plane": "Top Plane", "shape": "circle", "radius_m": '("port_dia" / 2.0) / 1000.0'},
                "depends_on": ["boss_block"],
            },
            "cut_port": {
                "type": "extrude_cut",
                "name": "Cut_Port",
                "parameters": {"depth_m": '"z_len" / 1000.0', "hole_dia_mm": '"port_dia"'},
                "depends_on": ["sk_port"],
            },
        }

    node_list = [{"id": nid, **nval} for nid, nval in nodes.items()]
    dfm = preflight_dfm_and_constraints(node_list, equations=equations)
    return {
        "graph_id": f"tpl_{template_id}",
        "target_part_name": template_id,
        "equations": equations,
        "nodes": nodes,
        "metadata": {"template_id": template_id, "template_name": tpl.get("name", template_id)},
        "dfm_preflight": dfm,
    }

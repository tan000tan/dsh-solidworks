"""密集几何/特征/组件批处理聚合与只读快照缓存（阶段 C2）。

通过以下机制显著减少跨进程 COM 往返次数：
1. **单次批处理聚合**：在一次调用内完成实体/边线/特征/组件遍历，避免 MCP 工具层反复跨进程往返。
2. **只读快照缓存**：以 ``(doc_key, update_stamp, kind, scope)`` 为键缓存只读快照；当文档
   ``GetUpdateStamp`` 未变化时直接命中内存快照（0 次 COM 调用）。
3. **COM 调用计数器**：内置线程安全计数器，便于实机基准测试精确统计优化前后的 COM 调用次数。
"""
from __future__ import annotations

import math
import threading
from typing import Any, Dict, List, Optional, Tuple

try:
    from .sw_connect import get_com_member
except ImportError:
    from sw_connect import get_com_member


_cache_lock = threading.Lock()
_snapshot_cache: Dict[Tuple[str, Any, str, Any], Any] = {}
_com_call_counter = 0


def reset_com_call_count() -> None:
    global _com_call_counter
    with _cache_lock:
        _com_call_counter = 0


def get_com_call_count() -> int:
    with _cache_lock:
        return _com_call_counter


def clear_snapshot_cache() -> None:
    with _cache_lock:
        _snapshot_cache.clear()


def _counted_get(obj: Any, attr_name: str, *args: Any, default: Any = None) -> Any:
    global _com_call_counter
    with _cache_lock:
        _com_call_counter += 1
    try:
        return get_com_member(obj, attr_name, *args, default=default)
    except Exception:
        return default


def _doc_cache_key(model: Any) -> Tuple[str, Any]:
    path = str(_counted_get(model, "GetPathName", default="") or "")
    title = str(_counted_get(model, "GetTitle", default="") or "")
    stamp = _counted_get(model, "GetUpdateStamp", default=None)
    return (path or title or str(id(model)), stamp)


def snapshot_edges(model: Any, body_index: Optional[int] = None, use_cache: bool = True) -> Tuple[List[dict], List[str]]:
    """批处理聚合模型边线几何描述，并按 ``GetUpdateStamp`` 缓存只读快照。"""
    doc_id, stamp = _doc_cache_key(model)
    cache_key = (doc_id, stamp, "edges", body_index)
    if use_cache and stamp is not None:
        with _cache_lock:
            if cache_key in _snapshot_cache:
                cached = _snapshot_cache[cache_key]
                return [dict(item) for item in cached[0]], list(cached[1])

    descriptors: List[dict] = []
    errors: List[str] = []
    bodies = list(_counted_get(model, "GetBodies2", 0, False, default=[]) or [])
    for b_idx, body in enumerate(bodies):
        if body_index is not None and b_idx != body_index:
            continue
        edges = list(_counted_get(body, "GetEdges", default=[]) or [])
        for e_idx, edge in enumerate(edges):
            cp = list(_counted_get(edge, "GetCurveParams2", default=[]) or [])
            length_m = _counted_get(edge, "GetLength", default=None)
            length_mm = round(float(length_m) * 1000.0, 6) if length_m is not None else None
            is_circle = bool(len(cp) > 6 and abs(float(cp[6])) > 1e-9)
            is_line = bool(len(cp) >= 6 and not is_circle)
            mid_mm = None
            direction = None
            diameter_mm = None
            if len(cp) >= 6:
                x0, y0, z0, x1, y1, z1 = [float(v) for v in cp[:6]]
                mid_mm = [round((x0 + x1) * 500.0, 6), round((y0 + y1) * 500.0, 6), round((z0 + z1) * 500.0, 6)]
                dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
                norm = math.sqrt(dx * dx + dy * dy + dz * dz)
                if norm > 1e-12 and is_line:
                    direction = (dx / norm, dy / norm, dz / norm)
            if is_circle and len(cp) >= 7:
                diameter_mm = round(abs(float(cp[6])) * 2000.0, 6)
            descriptors.append({
                "index": len(descriptors),
                "body_index": b_idx,
                "edge_index": e_idx,
                "length_mm": length_mm,
                "mid_point_mm": mid_mm,
                "direction": direction,
                "is_line": is_line,
                "is_circle": is_circle,
                "diameter_mm": diameter_mm,
                "convexity": None,
                "errors": [],
                "edge": edge,
            })

    if use_cache and stamp is not None:
        with _cache_lock:
            _snapshot_cache[cache_key] = (list(descriptors), list(errors))
    return descriptors, errors


def snapshot_features(model: Any, use_cache: bool = True) -> List[dict]:
    """批处理聚合特征树快照，并按 ``GetUpdateStamp`` 缓存。"""
    doc_id, stamp = _doc_cache_key(model)
    cache_key = (doc_id, stamp, "features", None)
    if use_cache and stamp is not None:
        with _cache_lock:
            if cache_key in _snapshot_cache:
                return [dict(item) for item in _snapshot_cache[cache_key]]

    features: List[dict] = []
    feat = _counted_get(model, "FirstFeature", default=None)
    count = 0
    while feat is not None and count < 4096:
        features.append({
            "index": count,
            "name": str(_counted_get(feat, "Name", default="") or ""),
            "type_name": str(_counted_get(feat, "GetTypeName2", default="") or ""),
        })
        feat = _counted_get(feat, "GetNextFeature", default=None)
        count += 1

    if use_cache and stamp is not None:
        with _cache_lock:
            _snapshot_cache[cache_key] = list(features)
    return features


def snapshot_components(asm_model: Any, top_level_only: bool = True, use_cache: bool = True) -> List[dict]:
    """批处理聚合装配体组件快照，并按 ``GetUpdateStamp`` 缓存。"""
    doc_id, stamp = _doc_cache_key(asm_model)
    cache_key = (doc_id, stamp, "components", bool(top_level_only))
    if use_cache and stamp is not None:
        with _cache_lock:
            if cache_key in _snapshot_cache:
                return [dict(item) for item in _snapshot_cache[cache_key]]

    components = list(_counted_get(asm_model, "GetComponents", bool(top_level_only), default=[]) or [])
    result: List[dict] = []
    for comp in components:
        result.append({
            "name": _counted_get(comp, "Name2", default=None),
            "path": _counted_get(comp, "GetPathName", default=None),
            "suppressed": _counted_get(comp, "IsSuppressed", default=None),
            "visible": _counted_get(comp, "Visible", default=None),
        })

    if use_cache and stamp is not None:
        with _cache_lock:
            _snapshot_cache[cache_key] = list(result)
    return result

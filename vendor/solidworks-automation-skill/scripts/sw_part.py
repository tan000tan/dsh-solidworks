"""
SolidWorks 零件建模工具
提供草图绘制和特征创建的常用函数
"""
import math
import weakref
from dataclasses import dataclass
from contextlib import contextmanager

try:
    from .sw_connect import get_com_member
    from .sw_preflight import import_com_dependencies
    from .sw_compat import safe_extrude_boss, safe_extrude_cut, safe_mirror_feature
except ImportError:
    from sw_connect import get_com_member
    from sw_preflight import import_com_dependencies
    try:
        from sw_compat import safe_extrude_boss, safe_extrude_cut, safe_mirror_feature
    except ImportError:
        safe_extrude_boss = None
        safe_extrude_cut = None
        safe_mirror_feature = None


def _callout_variant():
    """
    构造 Select4 需要的空 Callout（Dispatch VARIANT）。

    sw_connect.create_empty_dispatch_variant 在测试替身里可能不存在，因此这里做
    防御式导入而不是模块级硬依赖：缺它就退回 None，Select4 仍可用（只是部分版本
    会报类型不匹配，此时 Select2 才是首选路径）。
    """
    try:
        from sw_connect import create_empty_dispatch_variant  # type: ignore
    except ImportError:
        try:
            from .sw_connect import create_empty_dispatch_variant  # type: ignore
        except ImportError:
            return None
    try:
        return create_empty_dispatch_variant()
    except Exception:
        return None

pythoncom, _win32com, VARIANT = import_com_dependencies()

PLANE_NAME_ALIASES = {
    "Front Plane": ["Front Plane", "前视基准面"],
    "Top Plane": ["Top Plane", "上视基准面"],
    "Right Plane": ["Right Plane", "右视基准面"],
    "前视基准面": ["前视基准面", "Front Plane"],
    "上视基准面": ["上视基准面", "Top Plane"],
    "右视基准面": ["右视基准面", "Right Plane"],
}

SKETCH_NAME_PREFIX_ALIASES = {
    "Sketch": "草图",
    "草图": "Sketch",
}


@dataclass
class SketchSelectionRef:
    """
    记录草图对象引用，避免后续只能靠 SelectByID2("SKETCH") 按名称反查。

    SolidWorks 2024 中文版中，按名称选择 SKETCH 可能持续返回 False。创建草图时
    保存对象引用，后续特征创建可直接 Select2 草图、草图特征或轮廓。
    """

    name: str
    sketch: object = None
    feature: object = None
    contours: tuple = ()
    regions: tuple = ()
    segments: tuple = ()
    source: str = ""

    def __str__(self):
        """保持与旧代码中普通草图名称字符串相近的表现。"""
        return self.name

    def __eq__(self, other):
        """与草图名字符串比较时按名称等价，保持向后兼容。"""
        if isinstance(other, SketchSelectionRef):
            return self.name == other.name
        if isinstance(other, str):
            return self.name == other
        return NotImplemented

    def __hash__(self):
        return hash(self.name)


class _SketchCacheEntry:
    """
    单个文档的草图选择缓存条目。

    同时保留 model 的弱引用与 ``_oleobj_`` 的标识，用于判定缓存是否仍然对应当前
    文档。仅用 ``id(ole_object)`` 作键是不可靠的：COM 代理被 GC 后 CPython 会复用
    内存地址，旧条目可能错误命中新文档，从而把草图特征建到错误的文档上。
    """

    __slots__ = ("model_ref", "ole_id", "sketches", "fingerprint")

    def __init__(self, model, ole_id):
        self.model_ref = _weak_model(model)
        self.ole_id = ole_id
        self.sketches = {}
        self.fingerprint = None

    def matches(self, model, ole_id):
        """@brief 判断该条目是否仍对应当前模型。"""
        if ole_id is not None and self.ole_id is not None:
            if ole_id != self.ole_id:
                return False
        if self.model_ref is None:
            # 该版本 COM 代理不支持弱引用，只能依赖 _oleobj_ 标识。
            return ole_id is not None and ole_id == self.ole_id
        alive = self.model_ref()
        if alive is None:
            return False
        return alive is model


def _weak_model(model):
    """@brief 尽力创建模型的弱引用；不支持时返回 None。"""
    try:
        return weakref.ref(model)
    except TypeError:
        return None


def _document_fingerprint(model):
    """
    读取所属文档的指纹（标题 + 路径）。

    用于检测"当前活动文档已经换成别的文档"，此时旧缓存必须整体失效。
    """
    try:
        document = get_com_member(model, "GetTitle"), get_com_member(model, "GetPathName")
    except Exception:
        return None
    return document


_SKETCH_SELECTION_CACHE = {}
_SKETCH_CACHE_LIMIT = 32


def clear_sketch_selection_cache(model=None):
    """
    清理草图选择缓存。

    参数:
        model: 指定文档时只清理该文档的条目；None 时清空全部。

    说明:
        长跑进程（例如常驻 MCP server）必须调用本函数，否则缓存会一直持有已关闭
        文档的 ISketch COM 对象，导致 SolidWorks 侧无法释放文档。
    """
    if model is None:
        _SKETCH_SELECTION_CACHE.clear()
        return
    key = _model_cache_key(model)
    _SKETCH_SELECTION_CACHE.pop(key, None)


def _prune_sketch_cache():
    """@brief 淘汰已失效条目；条目数超限时按插入顺序丢弃最旧项。"""
    for key, entry in list(_SKETCH_SELECTION_CACHE.items()):
        if entry.model_ref is not None and entry.model_ref() is None:
            _SKETCH_SELECTION_CACHE.pop(key, None)
    while len(_SKETCH_SELECTION_CACHE) > _SKETCH_CACHE_LIMIT:
        try:
            _SKETCH_SELECTION_CACHE.pop(next(iter(_SKETCH_SELECTION_CACHE)))
        except StopIteration:
            break


def _get_sketch_cache_entry(model, create=False):
    """@brief 取得（或创建）当前模型的缓存条目，自动识别文档切换。"""
    ole_id = _model_cache_key(model)
    entry = _SKETCH_SELECTION_CACHE.get(ole_id)
    if entry is not None and entry.matches(model, ole_id) and entry.fingerprint == _document_fingerprint(model):
        return entry
    if not create:
        return None
    # 文档已切换或地址已被复用：丢弃旧条目，避免跨文档误命中。
    _prune_sketch_cache()
    entry = _SketchCacheEntry(model, ole_id)
    entry.fingerprint = _document_fingerprint(model)
    _SKETCH_SELECTION_CACHE[ole_id] = entry
    return entry


# ============================================================
# 草图操作
# ============================================================

def _empty_callout():
    """创建兼容 SelectByID2 的空 Callout 参数。"""
    return VARIANT(pythoncom.VT_DISPATCH, None)


def _select_by_id(extension, entity_name, entity_type, append=False, mark=0):
    """
    统一封装 SelectByID2，避免 None 在部分 SolidWorks 版本中触发类型不匹配。

    参数:
        extension: ModelDocExtension 对象
        entity_name: 实体名称
        entity_type: 实体类型字符串
        append: 是否追加选择
        mark: 选择标记

    返回:
        bool
    """
    return extension.SelectByID2(
        entity_name, entity_type, 0, 0, 0, append, mark, _empty_callout(), 0
    )


def _get_plane_name_candidates(plane_name):
    """
    获取基准面的候选名称列表

    参数:
        plane_name: 用户提供的基准面名称

    返回:
        list[str]
    """
    return PLANE_NAME_ALIASES.get(plane_name, [plane_name])


def _get_sketch_name_candidates(sketch_name):
    """
    获取草图名称候选列表，自动兼容中英文前缀。

    参数:
        sketch_name: 草图名称

    返回:
        list[str]
    """
    sketch_name = str(sketch_name)
    candidates = [sketch_name]
    for prefix, alias in SKETCH_NAME_PREFIX_ALIASES.items():
        if sketch_name.startswith(prefix):
            alias_name = alias + sketch_name[len(prefix):]
            if alias_name not in candidates:
                candidates.append(alias_name)
    return candidates


def _as_tuple(value):
    """把 COM 返回的单对象、SAFEARRAY 或 None 统一成 tuple。"""
    if value is None:
        return ()
    if isinstance(value, tuple):
        return tuple(item for item in value if item is not None)
    if isinstance(value, list):
        return tuple(item for item in value if item is not None)
    return (value,)


def _safe_com_member(obj, attr_name, *args, default=None):
    """读取 COM 成员，失败时返回默认值，避免排障路径再次抛 COM 异常。"""
    if obj is None:
        return default
    try:
        value = get_com_member(obj, attr_name, *args)
        return default if value is None else value
    except Exception:
        return default


def _model_cache_key(model):
    """生成仅用于当前 Python 进程的模型缓存键。"""
    ole_object = getattr(model, "_oleobj_", None)
    if ole_object is not None:
        return id(ole_object)
    return id(model)


def _cache_name_variants(sketch_name):
    """生成草图缓存名称，兼容中英文默认草图名前缀。"""
    variants = []
    for candidate in _get_sketch_name_candidates(sketch_name):
        if candidate not in variants:
            variants.append(candidate)
    return variants


def _cache_sketch_ref(model, sketch_ref):
    """缓存草图对象引用，后续可跳过 SelectByID2("SKETCH")。"""
    if not sketch_ref or not sketch_ref.name:
        return sketch_ref
    entry = _get_sketch_cache_entry(model, create=True)
    for candidate in _cache_name_variants(sketch_ref.name):
        entry.sketches[candidate] = sketch_ref
    return sketch_ref


def _find_cached_sketch_ref(model, sketch_name):
    """从当前进程缓存中查找草图对象引用。"""
    if isinstance(sketch_name, SketchSelectionRef):
        return sketch_name

    entry = _get_sketch_cache_entry(model, create=False)
    if entry is None:
        return None
    for candidate in _cache_name_variants(sketch_name):
        cached = entry.sketches.get(candidate)
        if cached:
            return cached
    return None


def _capture_sketch_ref(model, sketch_obj=None, fallback="Sketch1", source=""):
    """从活动草图或给定草图对象中提取可复用的选择引用。"""
    if sketch_obj is None:
        sketch_obj = _safe_com_member(model.SketchManager, "ActiveSketch")
    if sketch_obj is None:
        return None

    sketch_name = _safe_com_member(sketch_obj, "Name", default=fallback) or fallback
    sketch_ref = SketchSelectionRef(
        name=sketch_name,
        sketch=sketch_obj,
        feature=_safe_com_member(sketch_obj, "GetFeature"),
        contours=_as_tuple(_safe_com_member(sketch_obj, "GetSketchContours")),
        regions=_as_tuple(_safe_com_member(sketch_obj, "GetSketchRegions")),
        segments=_as_tuple(_safe_com_member(sketch_obj, "GetSketchSegments")),
        source=source,
    )
    return _cache_sketch_ref(model, sketch_ref)


def _refresh_sketch_ref(sketch_ref):
    """退出草图后再次刷新 Feature/Contour 引用。"""
    if not sketch_ref or sketch_ref.sketch is None:
        return sketch_ref
    feature = _safe_com_member(sketch_ref.sketch, "GetFeature")
    contours = _as_tuple(_safe_com_member(sketch_ref.sketch, "GetSketchContours"))
    regions = _as_tuple(_safe_com_member(sketch_ref.sketch, "GetSketchRegions"))
    segments = _as_tuple(_safe_com_member(sketch_ref.sketch, "GetSketchSegments"))
    if feature is not None:
        sketch_ref.feature = feature
    if contours:
        sketch_ref.contours = contours
    if regions:
        sketch_ref.regions = regions
    if segments:
        sketch_ref.segments = segments
    return sketch_ref


def _select_first_candidate(extension, candidate_names, entity_type, append=False, mark=0):
    """
    按候选名称列表依次尝试选择实体。

    参数:
        extension: ModelDocExtension 对象
        candidate_names: 候选名称列表
        entity_type: 实体类型字符串
        append: 是否追加选择
        mark: 选择标记

    返回:
        str | None
    """
    for candidate_name in candidate_names:
        if _select_by_id(extension, candidate_name, entity_type, append=append, mark=mark):
            return candidate_name
    return None


def _get_selection_count(model):
    """
    获取当前选择集中的对象数量。

    参数:
        model: IModelDoc2 对象

    返回:
        int
    """
    selection_manager = model.SelectionManager
    count_member = getattr(selection_manager, "GetSelectedObjectCount2")
    return count_member(-1) if callable(count_member) else int(count_member)


def _select_com_object(obj, append=False, mark=0):
    """使用对象自身 Select2/Select4 选择，优先避开 SelectByID2 名称解析。"""
    if obj is None:
        return False
    for method_name in ("Select2", "Select4"):
        method = getattr(obj, method_name, None)
        if not method:
            continue
        try:
            if method_name == "Select2":
                if bool(method(append, mark)):
                    return True
            elif bool(method(append, _empty_callout())):
                return True
        except Exception:
            continue
    return False


def _select_any_object(objects, append=False, mark=0):
    """从一组 COM 对象里尽量选择全部对象，至少选中一个即视为成功。"""
    selected_count = 0
    for obj in _as_tuple(objects):
        if _select_com_object(obj, append=(append or selected_count > 0), mark=mark):
            selected_count += 1
    return selected_count > 0


def _select_sketch_ref(model, sketch_ref, mark=0):
    """
    按稳定优先级选择草图引用。

    轮廓/区域更接近 FeatureExtrusion3 需要的预选对象；不可用时再回退草图
    Feature 或 Sketch 对象。
    """
    if not sketch_ref:
        return False
    model.ClearSelection2(True)
    _refresh_sketch_ref(sketch_ref)
    for objects in (
        sketch_ref.feature,
        sketch_ref.sketch,
        sketch_ref.contours,
        sketch_ref.regions,
        sketch_ref.segments,
    ):
        if _select_any_object(objects, append=False, mark=mark):
            return True
        model.ClearSelection2(True)
    return False


def _select_sketch_feature_by_name(model, sketch_name, mark=0):
    """通过 FeatureByName 找到草图特征后对象级选择。"""
    for candidate in _get_sketch_name_candidates(sketch_name):
        feature = _safe_com_member(model, "FeatureByName", candidate)
        if feature and _select_com_object(feature, append=False, mark=mark):
            return candidate
    return None


def _ensure_sketch_selected(model, sketch_name):
    """
    确保拉伸/切除前已有可用的草图选择。

    参数:
        model: IModelDoc2 对象
        sketch_name: 草图名称

    返回:
        str
    """
    if str(sketch_name) == "__current_selection__" and _get_selection_count(model) > 0:
        return "__current_selection__"

    active_ref = _capture_sketch_ref(model, fallback=str(sketch_name), source="active")
    if active_ref and _select_sketch_ref(model, active_ref):
        return active_ref.name

    cached_ref = _find_cached_sketch_ref(model, sketch_name)
    if cached_ref and _select_sketch_ref(model, cached_ref):
        return cached_ref.name

    selected_feature = _select_sketch_feature_by_name(model, sketch_name)
    if selected_feature:
        return selected_feature

    selected_sketch = _select_first_candidate(
        model.Extension, _get_sketch_name_candidates(sketch_name), "SKETCH"
    )
    if not selected_sketch:
        model.ClearSelection2(True)
        raise ValueError(
            f"无法选择草图: {sketch_name}。已尝试活动草图对象、缓存草图对象、"
            "FeatureByName 和 SelectByID2('SKETCH')。"
        )
    return selected_sketch


def start_sketch(model, plane_name="Front Plane"):
    """
    在指定基准面上开始草图

    参数:
        model: IModelDoc2
        plane_name: 基准面名称
            英文: "Front Plane", "Top Plane", "Right Plane"
            中文: "前视基准面", "上视基准面", "右视基准面"
    """
    model.ClearSelection2(True)

    selected_plane = _select_first_candidate(
        model.Extension, _get_plane_name_candidates(plane_name), "PLANE"
    )
    if selected_plane:
        model.SketchManager.InsertSketch(True)
        return selected_plane

    raise ValueError(f"无法选择基准面: {plane_name}")


def end_sketch(model):
    """
    退出当前草图，并返回可复用的草图选择引用。

    返回值兼容旧调用：调用者可以忽略它；需要稳定选择时可传给
    `extrude_boss()` / `extrude_cut()` 等特征函数。
    """
    sketch_ref = _capture_sketch_ref(model, source="end_sketch")
    model.SketchManager.InsertSketch(True)
    return _cache_sketch_ref(model, _refresh_sketch_ref(sketch_ref))


@contextmanager
def sketch(model, plane_name="Front Plane"):
    """
    草图上下文管理器。

    示例:
        with sketch(model, "Front Plane") as sketch_ref:
            sketch_circle(model, 0, 0, mm(25))
        extrude_boss(model, sketch_ref, mm(50))

    产出值:
        SketchSelectionRef。它保留了草图对象引用和轮廓/区域集合，后续特征可直接
        用对象自身 Select2 建立选择集，无需依赖 SelectByID2 按名称反查——后者在
        中文版或重建后可能持续返回 False。它的 __str__ 返回草图名，所以把它当
        字符串传给旧代码（例如 "Sketch1" 的比较或格式化）同样成立。
    """
    start_sketch(model, plane_name)
    sketch_ref = None
    try:
        sketch_ref = _capture_sketch_ref(model, source="context")
        yield sketch_ref if sketch_ref else current_sketch_name(model)
    finally:
        finished_ref = end_sketch(model)
        if sketch_ref and finished_ref:
            sketch_ref.feature = finished_ref.feature
            sketch_ref.contours = finished_ref.contours
            sketch_ref.regions = finished_ref.regions
            sketch_ref.segments = finished_ref.segments
            _cache_sketch_ref(model, sketch_ref)


def current_sketch_name(model, fallback="Sketch1"):
    """
    获取当前草图名称。

    参数:
        model: IModelDoc2
        fallback: 无法读取当前草图时返回的默认名称
    """
    active_sketch = model.SketchManager.ActiveSketch
    if active_sketch:
        return active_sketch.Name
    return fallback


def sketch_line(model, x1, y1, x2, y2):
    """画直线（单位: 米）"""
    return model.SketchManager.CreateLine(x1, y1, 0, x2, y2, 0)


def sketch_rectangle(model, cx, cy, w, h):
    """以中心点画矩形（单位: 米）"""
    return model.SketchManager.CreateCenterRectangle(
        cx, cy, 0, cx + w / 2, cy + h / 2, 0
    )


def sketch_corner_rectangle(model, x1, y1, x2, y2):
    """以对角线画矩形（单位: 米）"""
    return model.SketchManager.CreateCornerRectangle(x1, y1, 0, x2, y2, 0)


def sketch_circle(model, cx, cy, radius):
    """画圆（单位: 米）"""
    return model.SketchManager.CreateCircleByRadius(cx, cy, 0, radius)


def sketch_arc(model, cx, cy, x1, y1, x2, y2, direction=1):
    """
    画圆弧

    参数:
        cx, cy: 圆心坐标（米）
        x1, y1: 起点坐标
        x2, y2: 终点坐标
        direction: 1=逆时针, -1=顺时针
    """
    return model.SketchManager.CreateArc(cx, cy, 0, x1, y1, 0, x2, y2, 0, direction)


def sketch_polygon(model, cx, cy, radius, sides=6):
    """画正多边形（内切圆方式）"""
    return model.SketchManager.CreatePolygon(cx, cy, 0, cx + radius, cy, 0, sides, True)


def sketch_slot(model, x1, y1, x2, y2, radius):
    """画槽口"""
    return model.SketchManager.CreateSketchSlot(
        0,  # swSketchSlotCreationType_e: 0=Straight
        radius, radius,  # 宽度
        x1, y1, 0,
        x2, y2, 0,
        0, 0, 0,
        1, False
    )


def sketch_spline(model, points):
    """
    画样条曲线

    参数:
        points: [(x1,y1), (x2,y2), ...] 控制点列表（单位: 米）
    """
    import array
    point_array = array.array('d')
    for x, y in points:
        point_array.extend([x, y, 0.0])
    return model.SketchManager.CreateSpline2(point_array, False)


def auto_dimension_sketch(model, sketch=None, sketch_segments=None):
    """@brief 按官方 AutoDimension2 流程为当前草图创建真实模型尺寸。

    SolidWorks 的工程图 ``InsertModelAnnotations`` 只能导入模型中已有的
    显示尺寸，不能凭空为拉伸深度或矩形轮廓生成尺寸。该函数在草图编辑态
    选择水平/垂直基准线，再调用 ``ISketch.AutoDimension2``，因此生成的尺寸
    会成为模型的真实 DisplayDimension，可被工程图导入并复核。

    返回值包含 ``status_code``（官方约定 0 表示成功）、选择数量和是否创建
    尺寸的可审计信息。函数不会把失败伪装成成功。
    """
    active = sketch or _safe_com_member(model.SketchManager, "ActiveSketch")
    if active is None:
        return {"status": "blocked", "status_code": None, "error_code": "SKETCH_NOT_ACTIVE", "selected": 0}

    def segments():
        supplied = _as_tuple(sketch_segments)
        if supplied:
            return supplied
        for name in ("GetSketchSegments", "IGetSketchSegments"):
            value = _safe_com_member(active, name)
            result = _as_tuple(value)
            if result:
                return result
        return ()

    horizontal = None
    vertical = None
    for segment in segments():
        try:
            start = get_com_member(segment, "GetStartPoint2")
            end = get_com_member(segment, "GetEndPoint2")
            dx = abs(float(get_com_member(start, "X")) - float(get_com_member(end, "X")))
            dy = abs(float(get_com_member(start, "Y")) - float(get_com_member(end, "Y")))
        except Exception:
            continue
        if dx > dy and horizontal is None:
            horizontal = segment
        elif dy > dx and vertical is None:
            vertical = segment

    model.ClearSelection2(True)
    selected = 0
    # SW2024 swAutodimMark_e：2=水平基准，4=垂直基准。
    # 官方示例要求垂直线作为水平基准、水平线作为垂直基准。
    for segment, mark in ((vertical, 2), (horizontal, 4)):
        if segment is None:
            continue
        try:
            if bool(segment.Select3(selected > 0, mark, _empty_callout())):
                selected += 1
        except Exception:
            try:
                if bool(segment.Select4(selected > 0, _empty_callout())):
                    selected += 1
            except Exception:
                pass

    status_code = None
    try:
        # swAutodimEntitiesAll=1, Baseline=1, Below=-1, Left=-1。
        status_code = int(get_com_member(active, "AutoDimension2", 1, 1, -1, 1, -1))
    except Exception as exc:
        model.ClearSelection2(True)
        return {
            "status": "failed",
            "status_code": None,
            "error_code": "SKETCH_AUTODIMENSION_CALL_FAILED",
            "error": str(exc),
            "selected": selected,
        }
    try:
        model.GraphicsRedraw2()
    except Exception:
        pass
    model.ClearSelection2(True)
    return {
        "status": "pass" if status_code == 0 else "blocked",
        "status_code": status_code,
        "error_code": None if status_code == 0 else "SKETCH_AUTODIMENSION_REJECTED",
        "selected": selected,
    }


def add_dimension(model, x, y):
    """在指定位置添加尺寸标注"""
    return model.AddDimension2(x, y, 0)


def add_sketch_relation(model, relation_type):
    """
    添加草图几何关系

    常用 relation_type:
        "sgFIXED", "sgHORIZONTAL", "sgVERTICAL", "sgCOLINEAR",
        "sgPARALLEL", "sgPERPENDICULAR", "sgTANGENT", "sgCONCENTRIC",
        "sgEQUAL", "sgSYMMETRIC", "sgMIDPOINT", "sgCOINCIDENT"
    """
    return model.SketchAddConstraints(relation_type)


# ============================================================
# 特征操作
# ============================================================

def extrude_boss(model, sketch_name, depth, direction=True, merge=True):
    """
    凸台拉伸（多版本自适应与降级保护）。

    参数:
        model: IModelDoc2
        sketch_name: 草图名称（如 "Sketch1"）
        depth: 拉伸深度（米）
        direction: True=反转默认方向；凸台默认沿草图法向
        merge: True=合并结果
    """
    _ensure_sketch_selected(model, sketch_name)
    if safe_extrude_boss is not None:
        return safe_extrude_boss(
            model.FeatureManager,
            single_dir=True,
            flip=False,
            direction=direction,
            termination1=0,
            termination2=0,
            depth1=depth,
            depth2=0.0,
            merge=merge
        )
    return model.FeatureManager.FeatureExtrusion3(
        True, False, direction, 0, 0, depth, 0.0,
        False, False, False, False, 0.0, 0.0,
        False, False, False, False, merge, False, True,
        0, 0.0, False
    )


def extrude_cut(model, sketch_name, depth, direction=True, flip=False):
    """
    切除拉伸（增强多版本兼容、方向自愈与特征校验版）。

    参数:
        model: IModelDoc2
        sketch_name: 草图名称
        depth: 切除深度（米），0 表示完全贯穿
        direction: True=反转默认方向；切除默认逆草图法向
        flip: True=切除轮廓外侧，False=切除轮廓内侧
    """
    _ensure_sketch_selected(model, sketch_name)
    if depth == 0:
        end_condition = 1  # swEndCondThroughAll
        actual_depth = 0.01  # 占位值
    else:
        end_condition = 0  # swEndCondBlind
        actual_depth = float(depth)

    if safe_extrude_cut is not None:
        return safe_extrude_cut(
            model.FeatureManager,
            single_dir=True,
            flip=bool(flip),
            direction=bool(direction),
            termination1=end_condition,
            termination2=0,
            depth1=actual_depth,
            depth2=0.0
        )

    # 兜底直接调用
    feat = model.FeatureManager.FeatureCut4(
        True, bool(flip), bool(direction),
        end_condition, 0, actual_depth, 0,
        False, False, False, False, 0.0, 0.0,
        False, False, False, False, False,
        True, True, False, False,
        False, 0, 0, False, False
    )
    if feat is None:
        _ensure_sketch_selected(model, sketch_name)
        feat = model.FeatureManager.FeatureCut4(
            True, bool(flip), not bool(direction),
            end_condition, 0, actual_depth, 0,
            False, False, False, False, 0.0, 0.0,
            False, False, False, False, False,
            True, True, False, False,
            False, 0, 0, False, False
        )
    return feat


def extrude_midplane(model, sketch_name, total_depth):
    """
    中面拉伸（两侧对称拉伸，多版本自适应）。

    参数:
        total_depth: 总深度（米），每侧为 total_depth/2
    """
    _ensure_sketch_selected(model, sketch_name)
    if safe_extrude_boss is not None:
        return safe_extrude_boss(
            model.FeatureManager,
            single_dir=True,
            flip=False,
            direction=True,
            termination1=6,  # swEndCondMidPlane
            termination2=0,
            depth1=total_depth,
            depth2=0.0,
            merge=True
        )
    return model.FeatureManager.FeatureExtrusion3(
        True, False, True, 6, 0, total_depth, 0.0,
        False, False, False, False, 0.0, 0.0,
        False, False, False, False, True, False, True,
        0, 0.0, False
    )


def _prepare_revolve_selection(model, sketch_name, axis_sketch_name=None):
    """确保退出草图、选中轮廓草图 (Mark=0) 与旋转轴线段 (Mark=4)，供 revolve_boss/revolve_cut 复用。"""
    try:
        sm = getattr(model, "SketchManager", None)
        if sm is not None and getattr(sm, "ActiveSketch", None) is not None:
            sm.InsertSketch(True)
    except Exception:
        pass

    try:
        model.ClearSelection2(True)
    except Exception:
        pass

    # 1) 选中轮廓草图 (Mark=0)
    _ensure_sketch_selected(model, sketch_name)

    # 2) 选中旋转轴线段 (Mark=4)
    axis_selected = False
    target_axis_sketch = axis_sketch_name or sketch_name
    try:
        feat = model.FeatureByName(target_axis_sketch)
        if feat is not None:
            sk = feat.GetSpecificFeature2()
            if callable(sk):
                sk = sk()
            if sk is not None:
                segs = sk.GetSketchSegments()
                if callable(segs):
                    segs = segs()
                if segs:
                    # 优先选择中心线/构造线 (ConstructionGeometry == True)；若指定了独立轴草图则选第一条直线段
                    chosen_seg = None
                    fallback_seg = None
                    for seg in segs:
                        is_const = False
                        try:
                            cg = getattr(seg, "ConstructionGeometry", False)
                            is_const = bool(cg() if callable(cg) else cg)
                        except Exception:
                            pass
                        if is_const:
                            chosen_seg = seg
                            break
                        if axis_sketch_name and fallback_seg is None:
                            fallback_seg = seg
                    seg_to_select = chosen_seg or fallback_seg
                    if seg_to_select is not None:
                        try:
                            sd = model.SelectionManager.CreateSelectData()
                            sd.Mark = 4
                            axis_selected = bool(seg_to_select.Select4(True, sd))
                        except Exception:
                            try:
                                seg_name = getattr(seg_to_select, "GetName", lambda: "")()
                                if seg_name:
                                    axis_selected = bool(model.Extension.SelectByID2(
                                        f"{seg_name}@{target_axis_sketch}", "SKETCHSEGMENT", 0, 0, 0, True, 4, None, 0
                                    ))
                            except Exception:
                                pass
    except Exception:
        pass

    if not axis_selected and axis_sketch_name:
        try:
            model.Extension.SelectByID2(axis_sketch_name, "SKETCH", 0, 0, 0, True, 4, None, 0)
        except Exception:
            pass


def revolve_boss(model, sketch_name, angle_rad, axis_sketch_name=None):
    """
    旋转凸台

    参数:
        sketch_name: 轮廓草图名称
        angle_rad: 旋转角度（弧度），2*pi 表示 360 度
        axis_sketch_name: 旋转轴草图名称（None 则自动查找轮廓草图内中心线或使用当前预选轴线）
    """
    _prepare_revolve_selection(model, sketch_name, axis_sketch_name=axis_sketch_name)

    feat = model.FeatureManager.FeatureRevolve2(
        True, True, False,
        False, False, False,
        0, 0,
        angle_rad, 0,
        False, False,
        0.0, 0.0,
        0, 0, 0, True, True, True
    )
    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def revolve_cut(model, sketch_name, angle_rad, axis_sketch_name=None):
    """
    旋转切除（复用构造线选轴逻辑，优先调用 FeatureRevolve2(..., IsCut=True)，回退 FeatureRevolveCut）。

    参数:
        sketch_name: 轮廓草图名称
        angle_rad: 旋转角度（弧度），2*pi 表示 360 度
        axis_sketch_name: 旋转轴草图名称（None 则自动查找轮廓草图内中心线或使用当前预选轴线）
    """
    _prepare_revolve_selection(model, sketch_name, axis_sketch_name=axis_sketch_name)

    fm = model.FeatureManager
    feat = None
    if hasattr(fm, "FeatureRevolve2") and callable(getattr(fm, "FeatureRevolve2", None)):
        feat = fm.FeatureRevolve2(
            True, True, False,
            True, False, False,
            0, 0,
            float(angle_rad), 0,
            False, False,
            0.0, 0.0,
            0, 0, 0, True, True, True,
        )
    elif hasattr(fm, "FeatureRevolveCut") and callable(getattr(fm, "FeatureRevolveCut", None)):
        feat = fm.FeatureRevolveCut(float(angle_rad), False, 0.0, 0, 0, False, True)
    else:
        raise AttributeError("SolidWorks FeatureManager 未暴露 FeatureRevolve2 或 FeatureRevolveCut 接口")

    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def _snapshot_tail_feature(model):
    """记录特征树末尾特征对象与名称，供创建后差分校验。"""
    try:
        feat = model.FeatureByPositionReverse(0)
    except Exception:
        return None, ""
    if feat is None:
        return None, ""
    try:
        raw_name = get_com_member(feat, "Name")
    except Exception:
        raw_name = ""
    feat_name = raw_name if isinstance(raw_name, str) else ""
    return feat, feat_name


def _is_new_tail_feature(before_feat, before_name, after_feat):
    """判断特征树末尾对象是否为本次新建的特征，防止将旧特征误判为新特征。"""
    if after_feat is None:
        return False
    if before_feat is not None and after_feat is before_feat:
        return False
    try:
        raw_after_name = get_com_member(after_feat, "Name")
    except Exception:
        raw_after_name = ""
    after_name = raw_after_name if isinstance(raw_after_name, str) else ""
    if (
        isinstance(before_name, str)
        and isinstance(after_name, str)
        and before_name.strip()
        and before_name.strip() == after_name.strip()
    ):
        return False
    return True


def fillet(model, radius, edges=None):
    """
    倒圆角（恒定半径）。

    参数:
        model: IModelDoc2
        radius: 圆角半径（米）
        edges: 预先选择的边线列表，None 则使用当前选择集

    返回:
        IFeature 或 None。

    说明:
        IFeatureManager::FeatureFillet 只接受 4 个参数：
        ``(Options, Radius, R1, R2)``。传 7 个参数（在末尾补 None）会在
        SolidWorks 2024/2026 上抛 "非选择性的参数"（0x8002000F），这是旧文档和
        早期封装误导的地方——已在真机实测确认。

        调用前必须先建立边线选择集；选择集为空时 SolidWorks 会对"当前轮廓"
        执行圆角，产生难以排查的错误特征。因此这里显式校验选择集。
    """
    if edges is not None:
        for edge in edges:
            try:
                edge.Select2(True, 0)
            except Exception:
                try:
                    edge.Select4(True, _callout_variant())
                except Exception:
                    continue
    if _get_selection_count(model) <= 0:
        raise ValueError(
            "圆角需要先选择边线。请用 select_edges() 按几何条件选边，"
            "或用 solidworks_list_edges 查看可用边线。"
        )
    before_feat, before_name = _snapshot_tail_feature(model)
    feat = model.FeatureManager.FeatureFillet(195, radius, 0, 0)
    if feat is None:
        try:
            model.EditRebuild3()
            candidate = model.FeatureByPositionReverse(0)
            if (
                candidate is not None
                and any(t in str(get_com_member(candidate, "GetTypeName2") or "").lower() for t in ["fillet", "圆角"])
                and _is_new_tail_feature(before_feat, before_name, candidate)
            ):
                feat = candidate
            else:
                feat = None
        except Exception:
            feat = None
    return feat


def chamfer(model, distance, angle_deg=45):
    """
    倒角

    参数:
        distance: 倒角距离（米）
        angle_deg: 倒角角度（度）
    """
    import math
    if _get_selection_count(model) <= 0:
        raise ValueError("倒角需要先选择边线。")
    angle_rad = angle_deg * math.pi / 180.0
    before_feat, before_name = _snapshot_tail_feature(model)
    feat = model.FeatureManager.InsertFeatureChamfer(
        4, 1, distance, angle_rad, 0, 0, 0, 0
    )
    if feat is None:
        try:
            model.EditRebuild3()
            candidate = model.FeatureByPositionReverse(0)
            if (
                candidate is not None
                and any(t in str(get_com_member(candidate, "GetTypeName2") or "").lower() for t in ["chamfer", "倒角"])
                and _is_new_tail_feature(before_feat, before_name, candidate)
            ):
                feat = candidate
            else:
                feat = None
        except Exception:
            feat = None
    return feat


def linear_pattern(model, feature_name, d1_x, d1_y, d1_z, d1_spacing, d1_count,
                    d2_x=0, d2_y=0, d2_z=0, d2_spacing=0, d2_count=1):
    """
    线性阵列

    参数:
        feature_name: 要阵列的特征名称
        d1_*: 方向1 的方向向量、间距（米）和数量
        d2_*: 方向2（可选）
    """
    try:
        from .sw_pattern import linear_pattern as create_pattern
    except ImportError:
        from sw_pattern import linear_pattern as create_pattern
    return create_pattern(model, feature_name, (d1_x, d1_y, d1_z), d1_spacing, d1_count,
        (d2_x, d2_y, d2_z), d2_spacing, d2_count)


def circular_pattern(model, feature_name, axis_name, angle_rad, count, equal_spacing=True):
    """
    圆形阵列

    参数:
        feature_name: 要阵列的特征名称
        axis_name: 旋转轴名称
        angle_rad: 总角度（弧度）
        count: 实例数量
        equal_spacing: True=等间距
    """
    try:
        from .sw_pattern import circular_pattern as create_pattern
    except ImportError:
        from sw_pattern import circular_pattern as create_pattern
    return create_pattern(model, feature_name, axis_name, angle_rad, count, equal_spacing)


def _snapshot_feature_names(model):
    """安全获取当前特征树名称列表（供无对象返回值特征如 InsertFeatureShell 前后对比）。"""
    names = []
    try:
        feat = get_com_member(model, "FirstFeature")
        guard = 0
        while feat is not None and guard < 2000:
            guard += 1
            n = get_com_member(feat, "Name")
            if n is not None:
                names.append(str(n))
            feat = get_com_member(feat, "GetNextFeature")
    except Exception:
        return None
    return names if names else None


def shell(model, thickness, faces_to_remove=None, outward=False):
    """
    抽壳特征（依据 SolidWorks TLB IModelDoc2.InsertFeatureShell(Thickness, Outward) 修复）。

    参数:
        thickness: 壁厚（米，必须为有限正数）
        faces_to_remove: 可选需移除的面名称（str 或 str 列表）；为 None 时使用当前已选面
        outward: False=向内抽壳，True=向外抽壳
    """
    thickness_val = float(thickness)
    if not math.isfinite(thickness_val) or thickness_val <= 0:
        raise ValueError(f"抽壳壁厚必须为有限正数（单位米），当前为: {thickness!r}")

    if faces_to_remove:
        face_list = [faces_to_remove] if isinstance(faces_to_remove, str) else list(faces_to_remove)
        model.ClearSelection2(True)
        for idx, face_name in enumerate(face_list):
            if not _select_by_id(model.Extension, str(face_name), "FACE", append=(idx > 0), mark=1):
                model.ClearSelection2(True)
                raise ValueError(f"无法选择抽壳移除面: {face_name!r}")

    before_names = _snapshot_feature_names(model)

    # 真实 SolidWorks 2026 sldworks.tlb: InsertFeatureShell 位于 IModelDoc2 上，而非 IFeatureManager。
    insert_fn = getattr(model, "InsertFeatureShell", None)
    if not callable(insert_fn):
        fm = getattr(model, "FeatureManager", None)
        insert_fn = getattr(fm, "InsertFeatureShell", None) if fm is not None else None
    if not callable(insert_fn):
        raise AttributeError("SolidWorks 模型及 FeatureManager 均未暴露 InsertFeatureShell 接口")

    raw_res = insert_fn(thickness_val, bool(outward))
    if raw_res is False:
        return None

    # SolidWorks 2026 sldworks.tlb: IModelDoc2.InsertFeatureShell 返回类型为 VT_VOID (Python 中为 None)；
    # 部分旧代理或测试桩可能返回 True。仅当特征树确有新增特征时才判定为成功，否则返回 None 防止假成功。
    if raw_res is None or raw_res is True:
        try:
            rebuild_fn = getattr(model, "EditRebuild3", None)
            if callable(rebuild_fn):
                rebuild_fn()
        except Exception:
            pass
        after_names = _snapshot_feature_names(model)
        if before_names is not None and after_names is not None:
            before_set = set(before_names)
            new_names = [n for n in after_names if n not in before_set]
            if not new_names:
                return None
            feat_obj = get_com_member(model, "FeatureByName", new_names[-1])
            if feat_obj is not None:
                return feat_obj
            return {"Name": new_names[-1], "created": True, "thickness_m": thickness_val}
        if raw_res is True:
            return {"Name": "Shell", "created": True, "thickness_m": thickness_val}
        return None

    return raw_res


def mirror_feature(model, feature_name, mirror_plane_name):
    """
    镜像特征（多版本自适应）。

    参数:
        feature_name: 要镜像的特征名称
        mirror_plane_name: 镜像基准面名称（支持中英文别名自动解析）
    """
    model.ClearSelection2(True)

    # FIX BUG-002：InsertMirrorFeature2 的选择集契约是“被镜像特征 mark=1、镜像面 mark=2”。
    # 旧实现先选基准面(mark=1) 再选特征(mark=2)，API 因前置条件不满足返回 None，
    # safe_mirror_feature 又把 None 误判为“接口不存在”，最终报成“版本不支持”。
    feat_selected = False
    feat_obj = get_com_member(model, "FeatureByName", str(feature_name))
    if feat_obj is not None:
        try:
            feat_selected = bool(get_com_member(feat_obj, "Select2", False, 1))
        except Exception:
            pass
    if not feat_selected:
        feat_selected = _select_by_id(model.Extension, feature_name, "BODYFEATURE", append=False, mark=1)

    if not feat_selected:
        raise ValueError(f"无法选择被镜像特征: {feature_name}")

    plane_selected = False
    for plane_candidate in _get_plane_name_candidates(mirror_plane_name):
        if _select_by_id(model.Extension, plane_candidate, "PLANE", append=True, mark=2):
            plane_selected = True
            break
    if not plane_selected:
        raise ValueError(f"无法选择镜像基准面: {mirror_plane_name}")

    if safe_mirror_feature is not None:
        feat = safe_mirror_feature(model.FeatureManager)
    else:
        feat = model.FeatureManager.InsertMirrorFeature2(False, False, False, False, 0)
    # BUG-B-01: SolidWorks 2026 晚期绑定下特征级 InsertMirrorFeature2(False, ...) 可能返回 None；
    # 若特征级镜像返回 None，自动尝试 GeometryPattern=True 变体。
    if feat is None and hasattr(model.FeatureManager, "InsertMirrorFeature2"):
        try:
            feat = model.FeatureManager.InsertMirrorFeature2(False, True, False, False, 0)
        except Exception:
            pass
    return feat


_COMBINE_OP_MAP = {
    "add": 15903,
    "subtract": 15902,
    "common": 15901,
}


def draft(
    model,
    angle_rad,
    flip_dir=False,
    edge_draft=False,
    prop_type=0,
    is_step_draft=False,
    is_body_draft=False,
    draft_type=None,
    step_draft_type=None,
):
    """
    拔模特征（依赖调用前已选中的中性面 Mark=1 与拔模面 Mark=2）。
    调用 SolidWorks 官方接口 IFeatureManager::InsertMultiFaceDraft(
        Angle, FlipDir, EdgeDraft, PropType, IsStepDraft, IsBodyDraft
    )。

    参数:
        angle_rad: 拔模角度（弧度，必须为有限正数）
        flip_dir: 是否反转拔模方向
        edge_draft: 是否为边线/分型线拔模（False=中性面拔模）
        prop_type: 拔模延伸类型（0=无）
        is_step_draft: 是否为阶梯拔模
        is_body_draft: 是否为实体拔模
        draft_type: 兼容旧参名（0=中性面拔模，非 0 映射为 edge_draft=True）
        step_draft_type: 兼容旧参名（0=无，非 0 映射为 is_step_draft=True）
    """
    angle_val = float(angle_rad)
    if not math.isfinite(angle_val) or angle_val <= 0.0:
        raise ValueError(f"拔模角度必须为有限正数（弧度），当前为: {angle_rad!r}")

    resolved_edge_draft = bool(edge_draft)
    if draft_type is not None and not resolved_edge_draft:
        resolved_edge_draft = int(draft_type) != 0

    resolved_is_step_draft = bool(is_step_draft)
    if step_draft_type is not None and not resolved_is_step_draft:
        resolved_is_step_draft = int(step_draft_type) != 0

    fm = getattr(model, "FeatureManager", None)
    if fm is None or not callable(getattr(fm, "InsertMultiFaceDraft", None)):
        raise AttributeError("SolidWorks FeatureManager 未暴露 InsertMultiFaceDraft 接口")

    feat = fm.InsertMultiFaceDraft(
        float(angle_val),
        bool(flip_dir),
        bool(resolved_edge_draft),
        int(prop_type),
        bool(resolved_is_step_draft),
        bool(is_body_draft),
    )

    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def combine(model, body_names=None, operation="add"):
    """
    实体组合特征（加/减/交：add=15903, subtract=15902, common=15901）。

    参数:
        body_names: 可选实体名称列表；传入时自动按 SolidWorks Mark 契约选中
        operation: "add" | "subtract" | "common"
    """
    op_key = str(operation or "add").strip().lower()
    if op_key not in _COMBINE_OP_MAP:
        raise ValueError(f"不支持的组合操作类型: {operation!r}，可选: {sorted(_COMBINE_OP_MAP.keys())}")
    op_code = _COMBINE_OP_MAP[op_key]

    if body_names:
        names = [body_names] if isinstance(body_names, str) else list(body_names)
        model.ClearSelection2(True)
        for idx, bname in enumerate(names):
            # Subtract: 主实体 Mark=1，被减实体 Mark=2；Add/Common: 所有实体 Mark=2
            mark = 1 if (op_key == "subtract" and idx == 0) else 2
            ok = _select_by_id(model.Extension, str(bname), "SOLIDBODY", append=(idx > 0), mark=mark)
            if not ok:
                model.ClearSelection2(True)
                raise ValueError(f"无法选择组合实体: {bname!r}")

    fm = getattr(model, "FeatureManager", None)
    if fm is None or not callable(getattr(fm, "InsertCombineFeature", None)):
        raise AttributeError("SolidWorks FeatureManager 未暴露 InsertCombineFeature 接口")

    empty_var = _callout_variant()
    feat = fm.InsertCombineFeature(op_code, empty_var, empty_var)
    try:
        model.EditRebuild3()
    except Exception:
        pass
    return feat


def hole_wizard(model, hole_type, standard, fastener_type, size, depth, x, y, z):
    """异型孔向导：委派调用 sw_manufacturing.create_hole_wizard_native。"""
    try:
        from .sw_manufacturing import create_hole_wizard_native
    except ImportError:
        from sw_manufacturing import create_hole_wizard_native
    int_to_type = {0: "counterbore", 1: "countersink", 2: "simple", 3: "tap"}
    ht_str = (
        int_to_type.get(hole_type, "counterbore")
        if isinstance(hole_type, int)
        else str(hole_type or "counterbore")
    )
    feat = create_hole_wizard_native(
        model,
        hole_type=ht_str,
        standard=int(standard),
        fastener_type=int(fastener_type),
        size=str(size),
        depth_m=float(depth),
        x_m=float(x),
        y_m=float(y),
        z_m=float(z),
    )
    if feat is None or feat is False:
        raise RuntimeError(f"异型孔向导 HoleWizard5 创建失败: size={size}, hole_type={ht_str}")
    return feat


def rib(model, sketch_name, thickness, direction=True):
    """
    筋特征

    参数:
        sketch_name: 筋轮廓草图名称
        thickness: 筋厚度（米）
        direction: 拉伸方向
    """
    _ensure_sketch_selected(model, sketch_name)
    return model.FeatureManager.InsertRib(
        direction, False, thickness, 0, False, False, False, 0, False
    )


def verify_feature_tree(model, target_feature_name=None):
    """
    检查文档特征树有效性，避免'返回成功但实际上是空特征或错误特征'的假阳性。

    返回:
        dict: {
            "valid": bool,
            "feature_count": int,
            "target_found": bool,
            "suppressed_count": int,
            "has_errors": bool,
            "features": list[dict]
        }
    """
    features = []
    feat = get_com_member(model, "FirstFeature")
    target_found = False
    has_errors = False
    suppressed_count = 0

    while feat is not None:
        try:
            name = str(get_com_member(feat, "Name") or "")
        except Exception:
            name = "UnknownFeature"
        try:
            type_name = str(get_com_member(feat, "GetTypeName2") or "")
        except Exception:
            type_name = "UnknownType"
        try:
            is_supp = bool(get_com_member(feat, "IsSuppressed"))
        except Exception:
            is_supp = False
        if is_supp:
            suppressed_count += 1

        # 检查错误码
        err_code = 0
        try:
            err_code = int(get_com_member(feat, "GetErrorCode2") or 0)
        except Exception:
            pass
        
        feat_info = {
            "name": name,
            "type": type_name,
            "suppressed": is_supp,
            "error_code": err_code
        }
        features.append(feat_info)

        if target_feature_name and (name == target_feature_name or name.lower() == str(target_feature_name).lower()):
            target_found = True
            if err_code != 0 or is_supp:
                has_errors = True

        try:
            feat = get_com_member(feat, "GetNextFeature")
        except Exception:
            break

    is_valid = True
    if target_feature_name and not target_found:
        is_valid = False
    if has_errors:
        is_valid = False

    return {
        "valid": is_valid,
        "feature_count": len(features),
        "target_found": target_found if target_feature_name else None,
        "suppressed_count": suppressed_count,
        "has_errors": has_errors,
        "features": features
    }

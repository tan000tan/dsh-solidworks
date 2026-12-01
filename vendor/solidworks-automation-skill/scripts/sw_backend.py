"""SolidWorks 后端抽象层（阶段 C1）。

把 MCP 工具层与底层 SolidWorks 访问方式解耦：

* ``SolidWorksBackend``：后端协议（抽象基类），定义连接与几何/特征/组件快照查询的标准插槽。
* ``LocalComBackend``：默认实现，行为与此前直接调用本地 COM 的 ``connect_solidworks`` 完全一致。
* ``get_backend`` / ``set_backend`` / ``reset_backend``：进程级后端注册表，供测试注入
  Mock Backend，或后续接入进程内快路径、远程工作站、云端 API。

安全约束：本模块不监听任何端口、不导入网络库、不执行 Shell；远程后端由独立模块在
显式配置后注册（见 ``sw_remote_bridge``），默认始终是 ``LocalComBackend``。
"""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Tuple


class SolidWorksBackend(ABC):
    """SolidWorks 后端协议。

    子类至少需实现 :meth:`connect`；三个快照查询插槽有基于 COM 对象的默认实现，
    远程/进程内后端可按需覆盖以走更快的路径。
    """

    #: 后端标识，用于诊断输出
    name: str = "abstract"

    @abstractmethod
    def connect(self, **kwargs: Any) -> Tuple[Any, Any]:
        """返回 ``(sw_app, active_model)``，参数与 ``connect_solidworks`` 保持一致。"""

    # ---- 可选快照查询插槽（C2） ----
    def query_edges(self, model: Any, body_index: Optional[int] = None) -> Tuple[List[dict], List[str]]:
        from . import sw_batch_query  # 延迟导入，避免无 pywin32 环境下失败
        return sw_batch_query.snapshot_edges(model, body_index=body_index)

    def query_features(self, model: Any) -> List[dict]:
        from . import sw_batch_query
        return sw_batch_query.snapshot_features(model)

    def query_components(self, asm_model: Any, top_level_only: bool = True) -> List[dict]:
        from . import sw_batch_query
        return sw_batch_query.snapshot_components(asm_model, top_level_only=top_level_only)

    def describe(self) -> Dict[str, Any]:
        return {"backend": self.name}

    def close(self) -> None:  # pragma: no cover - 默认无资源
        return None


class LocalComBackend(SolidWorksBackend):
    """默认后端：本机 COM（pywin32）。

    ``connector`` 可显式注入连接函数；未注入时延迟导入 ``sw_connect.connect_solidworks``。
    """

    name = "local-com"

    def __init__(self, connector: Optional[Callable[..., Tuple[Any, Any]]] = None) -> None:
        self._connector = connector

    @property
    def connector(self) -> Optional[Callable[..., Tuple[Any, Any]]]:
        return self._connector

    def bind_connector(self, connector: Callable[..., Tuple[Any, Any]]) -> None:
        """仅当尚未绑定连接函数时绑定（服务端用它保持原有可 patch 的 connect_solidworks）。"""
        if self._connector is None:
            self._connector = connector

    def connect(self, **kwargs: Any) -> Tuple[Any, Any]:
        if self._connector is not None:
            return self._connector(**kwargs)
        try:
            from .sw_connect import connect_solidworks
        except ImportError:  # 以脚本目录直接导入时
            from sw_connect import connect_solidworks
        return connect_solidworks(**kwargs)


_registry_lock = threading.Lock()
_active_backend: Optional[SolidWorksBackend] = None


def get_backend() -> SolidWorksBackend:
    """返回当前后端；未设置时惰性创建默认 ``LocalComBackend``。"""
    global _active_backend
    with _registry_lock:
        if _active_backend is None:
            _active_backend = LocalComBackend()
        return _active_backend


def set_backend(backend: SolidWorksBackend) -> SolidWorksBackend:
    """注入后端（测试 Mock、远程瘦客户端等），返回之前的后端以便恢复。"""
    if not isinstance(backend, SolidWorksBackend):
        raise TypeError("backend 必须是 SolidWorksBackend 的实例")
    global _active_backend
    with _registry_lock:
        previous = _active_backend
        _active_backend = backend
    return previous if previous is not None else LocalComBackend()


def reset_backend() -> None:
    """恢复为默认 ``LocalComBackend``。"""
    global _active_backend
    with _registry_lock:
        _active_backend = None

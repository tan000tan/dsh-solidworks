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

import os
import sys
import threading

if __name__ == "sw_backend" and "scripts.sw_backend" not in sys.modules:
    sys.modules["scripts.sw_backend"] = sys.modules[__name__]
elif __name__ == "scripts.sw_backend" and "sw_backend" not in sys.modules:
    sys.modules["sw_backend"] = sys.modules[__name__]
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


class CSharpPipeBackend(SolidWorksBackend):
    """C# 独立进程早绑定 Named Pipe 代理后端（Early-Bound Named Pipe Proxy，阶段 1.1）。

    对应 ``native/SwFastPathAddin/`` 独立进程早绑定代理（区别于进程内 ``ISwAddin`` 宿主
    ``sw_addin_host.py``）。当本机命名管道（默认 ``\\\\.\\pipe\\dsh_sw_fastpath``）
    可用时，优先通过命名管道执行高频只读拓扑/边面查询；当管道未连接或遇到未下沉的接口
    时，无缝透明回退到 ``LocalComBackend``，确保 100% 向后兼容。
    """

    name = "csharp-pipe"

    def __init__(
        self,
        pipe_name: str = r"\\.\pipe\dsh_sw_fastpath",
        fallback: Optional[LocalComBackend] = None,
    ) -> None:
        self.pipe_name = pipe_name
        self._fallback = fallback or LocalComBackend()

    def bind_connector(self, fn: Callable[..., Tuple[Any, Any]]) -> None:
        """透传连接函数至回退后端，保持与服务端 ``connect_solidworks`` 打桩兼容。"""
        self._fallback.bind_connector(fn)

    def is_pipe_available(self) -> bool:
        if os.name != "nt":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            wait_fn = kernel32.WaitNamedPipeW
            wait_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
            wait_fn.restype = wintypes.BOOL
            return bool(wait_fn(self.pipe_name, 50))
        except Exception:
            return False

    def _call_pipe(self, method: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        import json as _json

        try:
            req = _json.dumps({"method": method, "params": params or {}}, ensure_ascii=False).encode("utf-8") + b"\n"
            with open(self.pipe_name, "r+b", buffering=0) as pipe:
                pipe.write(req)
                pipe.flush()
                raw = pipe.readline()
            if not raw:
                return None
            data = _json.loads(raw.decode("utf-8"))
            if isinstance(data, dict) and data.get("status") == "ok":
                return data
        except Exception:
            return None
        return None

    def connect(self, **kwargs: Any) -> Tuple[Any, Any]:
        return self._fallback.connect(**kwargs)

    def query_edges(self, model: Any, body_index: Optional[int] = None) -> Tuple[List[dict], List[str]]:
        res = self._call_pipe("query_edges", {"body_index": body_index})
        if res is not None and isinstance(res.get("edges"), list):
            return list(res["edges"]), []
        return self._fallback.query_edges(model, body_index=body_index)

    def describe(self) -> Dict[str, Any]:
        return {"backend": self.name, "pipe_name": self.pipe_name, "pipe_available": self.is_pipe_available()}


_registry_lock = threading.Lock()
_active_backend: Optional[SolidWorksBackend] = None


def get_backend() -> SolidWorksBackend:
    """返回当前后端；未设置时按 ``DSH_SW_BACKEND`` 受控惰性创建（默认 ``LocalComBackend``）。"""
    global _active_backend
    with _registry_lock:
        if _active_backend is None:
            mode = os.environ.get("DSH_SW_BACKEND", "com").strip().lower()
            if mode in {"auto", "pipe"}:
                _active_backend = CSharpPipeBackend(fallback=LocalComBackend())
            else:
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

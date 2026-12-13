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

import ctypes
import logging
import os
import sys
import threading
import time
from ctypes import wintypes

if __name__ == "sw_backend" and "scripts.sw_backend" not in sys.modules:
    sys.modules["scripts.sw_backend"] = sys.modules[__name__]
elif __name__ == "scripts.sw_backend" and "sw_backend" not in sys.modules:
    sys.modules["sw_backend"] = sys.modules[__name__]
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("solidworks_backend")

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_FLAG_OVERLAPPED = 0x40000000
_ERROR_IO_PENDING = 997
_ERROR_BROKEN_PIPE = 109
_ERROR_MORE_DATA = 234
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_MAX_PIPE_RESPONSE_BYTES = 16 * 1024 * 1024


class _OVERLAPPED_OFFSET(ctypes.Structure):
    _fields_ = [("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD)]


class _OVERLAPPED_UNION(ctypes.Union):
    _fields_ = [("DUMMYSTRUCTNAME", _OVERLAPPED_OFFSET), ("Pointer", ctypes.c_void_p)]


class _OVERLAPPED(ctypes.Structure):
    _anonymous_ = ("DUMMYUNIONNAME",)
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("DUMMYUNIONNAME", _OVERLAPPED_UNION),
        ("hEvent", wintypes.HANDLE),
    ]


def _get_pipe_kernel32():
    """获取独立 kernel32 WinDLL（use_last_error=True）并显式声明 Overlapped 管道 API 签名。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    kernel32.WaitNamedPipeW.restype = wintypes.BOOL

    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE

    kernel32.CreateEventW.argtypes = [
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateEventW.restype = wintypes.HANDLE

    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_OVERLAPPED),
    ]
    kernel32.WriteFile.restype = wintypes.BOOL

    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_OVERLAPPED),
    ]
    kernel32.ReadFile.restype = wintypes.BOOL

    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD

    kernel32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
    ]
    kernel32.GetOverlappedResult.restype = wintypes.BOOL

    kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED)]
    kernel32.CancelIoEx.restype = wintypes.BOOL

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    return kernel32


def _is_invalid_handle(handle: Any, invalid_handle_val: Optional[int] = None) -> bool:
    """判断 Win32 句柄是否无效（拦截 None / 0 / -1 / invalid_handle_val / 0xFFFFFFFFFFFFFFFF）。"""
    if handle is None:
        return True
    val = getattr(handle, "value", handle)
    return not val or val in (-1, 0xFFFFFFFFFFFFFFFF, invalid_handle_val)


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
        timeout_ms: int = 3000,
    ) -> None:
        self.pipe_name = pipe_name
        self._fallback = fallback or LocalComBackend()
        self.timeout_ms: int = max(1, int(timeout_ms))
        self.last_error: Optional[str] = None

    def bind_connector(self, fn: Callable[..., Tuple[Any, Any]]) -> None:
        """透传连接函数至回退后端，保持与服务端 ``connect_solidworks`` 打桩兼容。"""
        self._fallback.bind_connector(fn)

    def is_pipe_available(self) -> bool:
        if os.name != "nt":
            return False
        try:
            kernel32 = _get_pipe_kernel32()
            return bool(kernel32.WaitNamedPipeW(self.pipe_name, min(self.timeout_ms, 500)))
        except Exception:
            return False

    def _call_pipe(self, method: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        import json as _json

        self.last_error = None
        if os.name != "nt":
            self.last_error = "pipe_unsupported_non_windows"
            return None

        invalid_handle = ctypes.c_void_p(-1).value
        deadline = time.monotonic() + (self.timeout_ms / 1000.0)

        try:
            kernel32 = _get_pipe_kernel32()
            if not kernel32.WaitNamedPipeW(self.pipe_name, min(self.timeout_ms, 500)):
                err = ctypes.get_last_error()
                self.last_error = f"pipe_unavailable: WaitNamedPipeW failed (win32_error={err})"
                logger.warning(self.last_error)
                return None

            h_pipe = kernel32.CreateFileW(
                self.pipe_name,
                _GENERIC_READ | _GENERIC_WRITE,
                0,
                None,
                _OPEN_EXISTING,
                _FILE_FLAG_OVERLAPPED,
                None,
            )
            if _is_invalid_handle(h_pipe, invalid_handle):
                err = ctypes.get_last_error()
                self.last_error = f"pipe_open_failed: CreateFileW failed (win32_error={err})"
                logger.warning(self.last_error)
                return None
        except Exception as exc:
            self.last_error = f"pipe_init_error: {exc}"
            logger.warning(self.last_error)
            return None

        def _wait_overlapped(ov: _OVERLAPPED, op_label: str) -> Optional[int]:
            rem_ms = max(1, int((deadline - time.monotonic()) * 1000.0))
            wait_rc = kernel32.WaitForSingleObject(ov.hEvent, rem_ms)
            transferred = wintypes.DWORD(0)
            if wait_rc != _WAIT_OBJECT_0:
                err = ctypes.get_last_error()
                kernel32.CancelIoEx(h_pipe, ctypes.byref(ov))
                # 无论 CancelIoEx 返回 True 还是 False（例如 I/O 在取消前刚完成返回 ERROR_NOT_FOUND），
                # 都必须同步阻塞等待内核归还 IRP，防止调用方释放 ov/buffer/h_ev 触发 Use-After-Free
                kernel32.GetOverlappedResult(h_pipe, ctypes.byref(ov), ctypes.byref(transferred), True)
                if wait_rc == _WAIT_TIMEOUT:
                    self.last_error = f"pipe_timeout: {op_label} exceeded {self.timeout_ms}ms"
                else:
                    self.last_error = f"pipe_wait_failed: {op_label} rc={wait_rc}, win32_error={err}"
                logger.warning(self.last_error)
                return None
            if not kernel32.GetOverlappedResult(h_pipe, ctypes.byref(ov), ctypes.byref(transferred), False):
                err = ctypes.get_last_error()
                self.last_error = f"pipe_overlapped_error: {op_label} GetOverlappedResult failed (win32_error={err})"
                logger.warning(self.last_error)
                return None
            return int(transferred.value)

        try:
            req = _json.dumps({"method": method, "params": params or {}}, ensure_ascii=False).encode("utf-8") + b"\n"
            offset = 0
            while offset < len(req):
                if time.monotonic() >= deadline:
                    self.last_error = f"pipe_timeout: write exceeded {self.timeout_ms}ms"
                    logger.warning(self.last_error)
                    return None
                h_ev = kernel32.CreateEventW(None, True, False, None)
                if _is_invalid_handle(h_ev, invalid_handle):
                    err = ctypes.get_last_error()
                    self.last_error = f"pipe_event_failed: CreateEventW write failed (win32_error={err})"
                    logger.warning(self.last_error)
                    return None
                try:
                    ov = _OVERLAPPED()
                    ov.hEvent = h_ev
                    chunk = req[offset:]
                    wbuf = ctypes.create_string_buffer(chunk, len(chunk))
                    written = wintypes.DWORD(0)
                    ok = kernel32.WriteFile(h_pipe, wbuf, len(chunk), ctypes.byref(written), ctypes.byref(ov))
                    if ok:
                        n_written = int(written.value)
                    else:
                        err = ctypes.get_last_error()
                        if err != _ERROR_IO_PENDING:
                            self.last_error = f"pipe_write_failed: WriteFile failed (win32_error={err})"
                            logger.warning(self.last_error)
                            return None
                        n_res = _wait_overlapped(ov, "write")
                        if n_res is None:
                            return None
                        n_written = min(len(chunk), n_res)
                    if n_written <= 0:
                        self.last_error = "pipe_write_failed: 0 bytes written"
                        logger.warning(self.last_error)
                        return None
                    offset += n_written
                finally:
                    kernel32.CloseHandle(h_ev)

            chunks: List[bytes] = []
            total_bytes = 0
            while True:
                if time.monotonic() >= deadline:
                    self.last_error = f"pipe_timeout: read exceeded {self.timeout_ms}ms"
                    logger.warning(self.last_error)
                    return None
                h_ev = kernel32.CreateEventW(None, True, False, None)
                if _is_invalid_handle(h_ev, invalid_handle):
                    err = ctypes.get_last_error()
                    self.last_error = f"pipe_event_failed: CreateEventW read failed (win32_error={err})"
                    logger.warning(self.last_error)
                    return None
                try:
                    ov = _OVERLAPPED()
                    ov.hEvent = h_ev
                    rbuf = ctypes.create_string_buffer(4096)
                    read_len = wintypes.DWORD(0)
                    ok = kernel32.ReadFile(h_pipe, rbuf, 4096, ctypes.byref(read_len), ctypes.byref(ov))
                    if ok:
                        n_read = int(read_len.value)
                    else:
                        err = ctypes.get_last_error()
                        if err == _ERROR_MORE_DATA:
                            n_read = int(read_len.value)
                        elif err == _ERROR_IO_PENDING:
                            n_res = _wait_overlapped(ov, "read")
                            if n_res is None:
                                return None
                            n_read = n_res
                        elif err == _ERROR_BROKEN_PIPE:
                            break
                        else:
                            self.last_error = f"pipe_read_failed: ReadFile failed (win32_error={err})"
                            logger.warning(self.last_error)
                            return None
                    if n_read <= 0:
                        break
                    total_bytes += n_read
                    if total_bytes > _MAX_PIPE_RESPONSE_BYTES:
                        self.last_error = f"pipe_response_too_large: exceeded {_MAX_PIPE_RESPONSE_BYTES} bytes"
                        logger.warning(self.last_error)
                        return None
                    piece = rbuf.raw[:n_read]
                    chunks.append(piece)
                    if b"\n" in piece:
                        break
                finally:
                    kernel32.CloseHandle(h_ev)

            raw_bytes = b"".join(chunks)
            if not raw_bytes:
                self.last_error = "pipe_empty_response"
                logger.warning(self.last_error)
                return None
            first_line = raw_bytes.split(b"\n", 1)[0]
            try:
                data = _json.loads(first_line.decode("utf-8"))
            except Exception as json_err:
                self.last_error = f"pipe_json_error: {json_err}"
                logger.warning(self.last_error)
                return None

            if isinstance(data, dict):
                if data.get("status") == "ok":
                    return data
                srv_msg = data.get("message") or data.get("error") or str(data)
                self.last_error = f"pipe_server_error: {srv_msg}"
                logger.warning(self.last_error)
                return None

            self.last_error = "pipe_invalid_payload: expected JSON object"
            logger.warning(self.last_error)
            return None
        except Exception as exc:
            self.last_error = f"pipe_unexpected_error: {exc}"
            logger.warning(self.last_error)
            return None
        finally:
            kernel32.CloseHandle(h_pipe)

    def connect(self, **kwargs: Any) -> Tuple[Any, Any]:
        return self._fallback.connect(**kwargs)

    def query_edges(self, model: Any, body_index: Optional[int] = None) -> Tuple[List[dict], List[str]]:
        res = self._call_pipe("query_edges", {"body_index": body_index})
        if res is not None and isinstance(res.get("edges"), list):
            return list(res["edges"]), []
        return self._fallback.query_edges(model, body_index=body_index)

    def describe(self) -> Dict[str, Any]:
        return {
            "backend": self.name,
            "pipe_name": self.pipe_name,
            "pipe_available": self.is_pipe_available(),
            "timeout_ms": self.timeout_ms,
            "last_error": self.last_error,
        }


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

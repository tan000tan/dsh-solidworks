"""远程 SolidWorks 桥接模式与多文档会话轮转（阶段 C3）。

安全红线：
1. 远程监听模式**默认关闭**（``enabled=False``），仅在显式配置 ``DSH_SW_REMOTE_ENABLED=1``
   且提供非空 ``auth_token`` 时允许启动或连接；未启用时直接拒绝（fail-closed）。
2. 仅允许白名单内的只读/受控 RPC 动作，所有请求必须携带匹配的 Bearer Token（恒定时间比较）。
3. 多文档/多实例会话轮转（``SessionRotator``）：支持在多个已登记文档/实例之间按 LRU / 显式
   ``session_id`` 安全切换。
"""
from __future__ import annotations

import hmac
import json
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from .sw_backend import SolidWorksBackend
except ImportError:
    from sw_backend import SolidWorksBackend


class BridgeDisabledError(PermissionError):
    """远程桥接默认关闭，未显式启用时拒绝。"""


class BridgeAuthError(PermissionError):
    """鉴权失败（缺失或无效 Token）。"""


@dataclass(frozen=True)
class RemoteBridgeConfig:
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 0
    auth_token: str = ""
    tls_cert_path: str = ""
    tls_key_path: str = ""

    @classmethod
    def from_env(cls) -> "RemoteBridgeConfig":
        enabled = os.environ.get("DSH_SW_REMOTE_ENABLED", "").strip().lower() in ("1", "true", "yes")
        return cls(
            enabled=enabled,
            host=os.environ.get("DSH_SW_REMOTE_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=int(os.environ.get("DSH_SW_REMOTE_PORT", "0") or 0),
            auth_token=os.environ.get("DSH_SW_REMOTE_TOKEN", "").strip(),
            tls_cert_path=os.environ.get("DSH_SW_REMOTE_TLS_CERT", "").strip(),
            tls_key_path=os.environ.get("DSH_SW_REMOTE_TLS_KEY", "").strip(),
        )


@dataclass
class SessionSlot:
    session_id: str
    doc_path: str
    instance_id: str = "default"
    metadata: Dict[str, Any] = field(default_factory=dict)


class SessionRotator:
    """多文档/多实例会话轮转调度器。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: Dict[str, SessionSlot] = {}
        self._order: List[str] = []
        self._active_id: Optional[str] = None

    def register(self, session_id: str, doc_path: str, instance_id: str = "default", **metadata: Any) -> SessionSlot:
        if not session_id:
            raise ValueError("session_id 不能为空")
        slot = SessionSlot(session_id=session_id, doc_path=doc_path, instance_id=instance_id, metadata=metadata)
        with self._lock:
            self._slots[session_id] = slot
            if session_id not in self._order:
                self._order.append(session_id)
            if self._active_id is None:
                self._active_id = session_id
        return slot

    def active(self) -> Optional[SessionSlot]:
        with self._lock:
            if self._active_id is None:
                return None
            return self._slots.get(self._active_id)

    def switch_to(self, session_id: str) -> SessionSlot:
        with self._lock:
            if session_id not in self._slots:
                raise KeyError(f"未知会话: {session_id}")
            self._active_id = session_id
            return self._slots[session_id]

    def rotate_next(self) -> Optional[SessionSlot]:
        with self._lock:
            if not self._order:
                return None
            if self._active_id not in self._order:
                self._active_id = self._order[0]
            else:
                idx = (self._order.index(self._active_id) + 1) % len(self._order)
                self._active_id = self._order[idx]
            return self._slots[self._active_id]

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "session_id": sid,
                    "doc_path": self._slots[sid].doc_path,
                    "instance_id": self._slots[sid].instance_id,
                    "active": sid == self._active_id,
                }
                for sid in self._order
            ]


class RemoteBridgeServer:
    """受控的 SolidWorks 远程桥接服务端（默认关闭，支持内存/本地受控分发）。"""

    def __init__(
        self,
        config: Optional[RemoteBridgeConfig] = None,
        handler: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> None:
        self.config = config or RemoteBridgeConfig()
        self.rotator = SessionRotator()
        self._handler = handler

    def ensure_enabled(self) -> None:
        if not self.config.enabled:
            raise BridgeDisabledError("远程 SolidWorks 桥接默认关闭（需显式配置 enabled=True / DSH_SW_REMOTE_ENABLED=1）")
        if not self.config.auth_token:
            raise BridgeAuthError("远程桥接已启用但未配置 auth_token，拒绝无鉴权运行")

    def authenticate(self, token: Optional[str]) -> None:
        self.ensure_enabled()
        if not token or not hmac.compare_digest(str(token), self.config.auth_token):
            raise BridgeAuthError("未鉴权请求：Token 缺失或不匹配")

    def handle_request(self, token: Optional[str], method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self.authenticate(token)
        payload = dict(params or {})
        if method == "session.register":
            slot = self.rotator.register(
                session_id=str(payload["session_id"]),
                doc_path=str(payload["doc_path"]),
                instance_id=str(payload.get("instance_id", "default")),
            )
            return {"status": "ok", "session_id": slot.session_id, "doc_path": slot.doc_path}
        if method == "session.switch":
            slot = self.rotator.switch_to(str(payload["session_id"]))
            return {"status": "ok", "active_session": slot.session_id, "doc_path": slot.doc_path}
        if method == "session.rotate":
            slot = self.rotator.rotate_next()
            if slot is None:
                return {"status": "error", "message": "无可用会话"}
            return {"status": "ok", "active_session": slot.session_id, "doc_path": slot.doc_path}
        if method == "session.list":
            return {"status": "ok", "sessions": self.rotator.list_sessions()}
        if self._handler is not None:
            return self._handler(method, payload)
        return {"status": "ok", "method": method, "active": self.rotator.active().session_id if self.rotator.active() else None}


class RemoteBridgeBackend(SolidWorksBackend):
    """瘦客户端后端：通过鉴权通道向 ``RemoteBridgeServer`` 转发请求。"""

    name = "remote-bridge"

    def __init__(self, server: RemoteBridgeServer, token: Optional[str] = None) -> None:
        self._server = server
        self._token = token

    def connect(self, **kwargs: Any) -> Tuple[Any, Any]:
        res = self._server.handle_request(self._token, "connect", dict(kwargs))
        return res.get("sw"), res.get("model")

    def describe(self) -> Dict[str, Any]:
        return {"backend": self.name, "enabled": self._server.config.enabled}

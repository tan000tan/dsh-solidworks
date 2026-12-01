"""事务级系统设置保护（SystemOptionGuard）与长会话健康探针（SessionHealthMonitor）。

- ``SystemOptionGuard``：在临时修改 SolidWorks 用户系统设置前将原值持久化至
  ``.dsh-sw-guard.json``，退出时自动还原；若上次进程异常崩溃，下次启动时自动检测
  残留日志并恢复原设置。
- ``SessionHealthMonitor``：统计连续文档操作次数与 COM 响应延迟，超过退化阈值时
  发出健康预警并支持安全会话重置。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


class SystemOptionGuard:
    """事务级 SolidWorks 用户系统设置保护。"""

    def __init__(self, sw_app: Any, journal_path: Optional[Path] = None) -> None:
        self._sw = sw_app
        self.journal_path = Path(journal_path) if journal_path else (Path.cwd() / ".dsh-sw-guard.json")
        self._saved: Dict[str, Any] = {}

    def recover_if_dirty(self) -> List[int]:
        """检测残留事务日志并恢复上次崩溃前的系统设置。"""
        if not self.journal_path.is_file():
            return []
        try:
            data = json.loads(self.journal_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        restored: List[int] = []
        for pref_id_str, orig_val in (data.get("prefs") or {}).items():
            pref_id = int(pref_id_str)
            try:
                if isinstance(orig_val, bool):
                    self._sw.SetUserPreferenceToggle(pref_id, orig_val)
                elif isinstance(orig_val, int):
                    self._sw.SetUserPreferenceIntegerValue(pref_id, orig_val)
                restored.append(pref_id)
            except Exception:
                pass
        try:
            self.journal_path.unlink(missing_ok=True)
        except Exception:
            pass
        return restored

    def set_toggle(self, pref_id: int, new_value: bool) -> None:
        orig = bool(self._sw.GetUserPreferenceToggle(pref_id))
        self._saved[str(pref_id)] = orig
        self._flush_journal()
        self._sw.SetUserPreferenceToggle(pref_id, bool(new_value))

    def _flush_journal(self) -> None:
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        self.journal_path.write_text(
            json.dumps({"prefs": self._saved}, indent=2),
            encoding="utf-8",
        )

    def restore(self) -> None:
        for pref_id_str, orig_val in self._saved.items():
            pref_id = int(pref_id_str)
            try:
                if isinstance(orig_val, bool):
                    self._sw.SetUserPreferenceToggle(pref_id, orig_val)
                elif isinstance(orig_val, int):
                    self._sw.SetUserPreferenceIntegerValue(pref_id, orig_val)
            except Exception:
                pass
        self._saved.clear()
        try:
            self.journal_path.unlink(missing_ok=True)
        except Exception:
            pass

    def __enter__(self) -> "SystemOptionGuard":
        self.recover_if_dirty()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.restore()


class SessionHealthMonitor:
    """长会话健康探针：统计连续操作次数与 COM 响应延迟，超过阈值发出预警。"""

    def __init__(self, max_ops_threshold: int = 100, max_latency_ms: float = 5000.0) -> None:
        self.max_ops_threshold = max_ops_threshold
        self.max_latency_ms = max_latency_ms
        self._lock = threading.Lock()
        self._op_count = 0
        self._last_latency_ms = 0.0
        self._max_observed_ms = 0.0

    def record(self, latency_ms: float) -> Dict[str, Any]:
        with self._lock:
            self._op_count += 1
            self._last_latency_ms = float(latency_ms)
            if latency_ms > self._max_observed_ms:
                self._max_observed_ms = float(latency_ms)
            return self.status()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            degraded = (
                self._op_count >= self.max_ops_threshold
                or self._last_latency_ms >= self.max_latency_ms
            )
            return {
                "op_count": self._op_count,
                "last_latency_ms": round(self._last_latency_ms, 2),
                "max_observed_ms": round(self._max_observed_ms, 2),
                "degraded": degraded,
                "warning": "COM 会话接近或超过退化阈值，建议重置会话" if degraded else None,
            }

    def reset(self) -> None:
        with self._lock:
            self._op_count = 0
            self._last_latency_ms = 0.0
            self._max_observed_ms = 0.0

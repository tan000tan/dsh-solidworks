"""事务级系统设置保护（SystemOptionGuard）与长会话健康探针（SessionHealthMonitor）。

- ``SystemOptionGuard``：在临时修改 SolidWorks 用户系统设置前将原值以原子方式持久化至
  ``sw-guard.json``，退出时自动还原；若上次进程异常崩溃，下次启动时自动检测
  残留日志并恢复原设置。
- ``SessionHealthMonitor``：统计连续文档操作次数与 COM 响应延迟，超过退化阈值时
  发出健康预警并支持安全会话重置。

约束：本模块 100% 使用 Python 标准库，严禁导入 ``pywin32`` / ``win32com`` / ``pythoncom``。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

if __name__ == "sw_guard" and "scripts.sw_guard" not in sys.modules:
    sys.modules["scripts.sw_guard"] = sys.modules[__name__]
elif __name__ == "scripts.sw_guard" and "sw_guard" not in sys.modules:
    sys.modules["sw_guard"] = sys.modules[__name__]


_ACTIVE_GUARD_LOCK = threading.Lock()
_ACTIVE_GUARD_DEPTH: Dict[str, int] = {}


def resolve_guard_journal_path(journal_path: Optional[Union[str, Path]] = None) -> Path:
    """解析系统设置保护事务日志路径。

    优先级：显式参数 ``journal_path`` -> 环境变量 ``DSH_SW_GUARD_PATH`` ->
    ``%LOCALAPPDATA%/dsh-solidworks/sw-guard.json``（缺省回退至用户主目录）。
    严禁落盘至 ``Path.cwd()`` 或插件源码目录。
    """
    if journal_path is not None and str(journal_path).strip():
        return Path(journal_path)
    override = os.environ.get("DSH_SW_GUARD_PATH", "").strip()
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA", "").strip() or str(Path.home())
    return Path(base) / "dsh-solidworks" / "sw-guard.json"


class SystemOptionGuard:
    """事务级 SolidWorks 用户系统设置保护。"""

    def __init__(self, sw_app: Any, journal_path: Optional[Union[str, Path]] = None) -> None:
        self._sw = sw_app
        self.journal_path = resolve_guard_journal_path(journal_path)
        self._saved: Dict[str, Any] = {}
        self._types: Dict[str, str] = {}
        self._is_nested = False
        self._depth_key: Optional[str] = None

    def _restore_pref(self, pref_id: int, orig_val: Any, pref_type: Optional[str] = None) -> None:
        if pref_type == "toggle":
            self._sw.SetUserPreferenceToggle(pref_id, bool(orig_val))
        elif pref_type == "integer":
            self._sw.SetUserPreferenceIntegerValue(pref_id, int(orig_val))
        elif isinstance(orig_val, bool):
            self._sw.SetUserPreferenceToggle(pref_id, orig_val)
        elif isinstance(orig_val, int):
            self._sw.SetUserPreferenceIntegerValue(pref_id, orig_val)

    def recover_if_dirty(self) -> Dict[str, Any]:
        """检测残留事务日志并恢复上次崩溃前的系统设置（全流程容错，绝不向上抛异常）。"""
        try:
            if not self.journal_path.is_file():
                return {"recovered": 0, "restored": [], "errors": 0}
            try:
                data = json.loads(self.journal_path.read_text(encoding="utf-8"))
            except Exception:
                data = None

            if not isinstance(data, dict) or not isinstance(data.get("prefs"), dict):
                corrupt_path = self.journal_path.with_name(self.journal_path.name + ".corrupt")
                try:
                    os.replace(self.journal_path, corrupt_path)
                except Exception:
                    pass
                return {"recovered": 0, "corrupt": True}

            if data.get("pid") == os.getpid():
                return {"recovered": 0, "skipped_active_pid": True}

            prefs = data["prefs"]
            types = data.get("types") if isinstance(data.get("types"), dict) else {}
            restored: List[int] = []
            errors = 0
            for pref_id_str, orig_val in prefs.items():
                try:
                    pref_id = int(pref_id_str)
                except (TypeError, ValueError):
                    continue
                try:
                    self._restore_pref(pref_id, orig_val, types.get(str(pref_id_str)))
                    restored.append(pref_id)
                except Exception:
                    errors += 1

            if errors == 0:
                try:
                    self.journal_path.unlink(missing_ok=True)
                except Exception:
                    pass
            return {"recovered": len(restored), "restored": restored, "errors": errors}
        except Exception as exc:
            return {"recovered": 0, "restored": [], "errors": 1, "error": str(exc)}

    def set_toggle(self, pref_id: int, new_value: bool) -> None:
        key = str(pref_id)
        if key not in self._saved:
            orig = bool(self._sw.GetUserPreferenceToggle(pref_id))
            self._saved[key] = orig
            self._types[key] = "toggle"
            self._flush_journal(merge_existing=self._is_nested)
        self._sw.SetUserPreferenceToggle(pref_id, bool(new_value))

    def set_integer(self, pref_id: int, value: int) -> None:
        key = str(pref_id)
        if key not in self._saved:
            orig = int(self._sw.GetUserPreferenceIntegerValue(pref_id))
            self._saved[key] = orig
            self._types[key] = "integer"
            self._flush_journal(merge_existing=self._is_nested)
        self._sw.SetUserPreferenceIntegerValue(pref_id, int(value))

    def _flush_journal(self, merge_existing: bool = False) -> None:
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        prefs_to_write = dict(self._saved)
        types_to_write = dict(self._types)
        if merge_existing and self.journal_path.exists():
            try:
                existing = json.loads(self.journal_path.read_text(encoding="utf-8"))
                if isinstance(existing, dict) and existing.get("pid") == os.getpid():
                    old_prefs = existing.get("prefs") if isinstance(existing.get("prefs"), dict) else {}
                    old_types = existing.get("types") if isinstance(existing.get("types"), dict) else {}
                    merged_prefs = dict(old_prefs)
                    merged_types = dict(old_types)
                    for k, v in self._saved.items():
                        if k not in merged_prefs:
                            merged_prefs[k] = v
                            merged_types[k] = self._types.get(k, "toggle")
                    prefs_to_write = merged_prefs
                    types_to_write = merged_types
            except Exception:
                pass
        payload = json.dumps(
            {"pid": os.getpid(), "prefs": prefs_to_write, "types": types_to_write},
            indent=2,
            ensure_ascii=False,
        )
        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.journal_path.parent),
                prefix=".sw-guard-",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                tmp.write(payload)
                tmp.flush()
            os.replace(tmp_path, self.journal_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

    def restore(self) -> None:
        errors = 0
        for pref_id_str, orig_val in self._saved.items():
            try:
                pref_id = int(pref_id_str)
            except (TypeError, ValueError):
                continue
            try:
                self._restore_pref(pref_id, orig_val, self._types.get(str(pref_id_str)))
            except Exception:
                errors += 1
        self._saved.clear()
        self._types.clear()
        if errors == 0 and not self._is_nested:
            try:
                self.journal_path.unlink(missing_ok=True)
            except Exception:
                pass

    def __enter__(self) -> "SystemOptionGuard":
        key = str(self.journal_path.resolve())
        with _ACTIVE_GUARD_LOCK:
            depth = _ACTIVE_GUARD_DEPTH.get(key, 0) + 1
            _ACTIVE_GUARD_DEPTH[key] = depth
            self._depth_key = key
            self._is_nested = depth > 1
        if not self._is_nested:
            self.recover_if_dirty()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            self.restore()
        finally:
            if self._depth_key is not None:
                with _ACTIVE_GUARD_LOCK:
                    remaining = _ACTIVE_GUARD_DEPTH.get(self._depth_key, 1) - 1
                    if remaining <= 0:
                        _ACTIVE_GUARD_DEPTH.pop(self._depth_key, None)
                    else:
                        _ACTIVE_GUARD_DEPTH[self._depth_key] = remaining
                self._depth_key = None


class SessionHealthMonitor:
    """长会话健康探针：统计连续操作次数与 COM 响应延迟，超过阈值发出预警。"""

    def __init__(self, max_ops_threshold: int = 100, max_latency_ms: float = 5000.0) -> None:
        self.max_ops_threshold = max_ops_threshold
        self.max_latency_ms = max_latency_ms
        self._lock = threading.RLock()
        self._op_count = 0
        self._last_latency_ms = 0.0
        self._max_observed_ms = 0.0

    def _status_unlocked(self) -> Dict[str, Any]:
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

    def record(self, latency_ms: float) -> Dict[str, Any]:
        with self._lock:
            self._op_count += 1
            self._last_latency_ms = float(latency_ms)
            if self._last_latency_ms > self._max_observed_ms:
                self._max_observed_ms = self._last_latency_ms
            return self._status_unlocked()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return self._status_unlocked()

    def reset(self) -> None:
        with self._lock:
            self._op_count = 0
            self._last_latency_ms = 0.0
            self._max_observed_ms = 0.0

"""@brief 只读枚举 SolidWorks PID 与可识别版本；支持多实例元数据、窗口标题、模态弹窗与 UIPI 提权状态检测（纯 Win32 无 COM）。"""
import ctypes
from ctypes import wintypes
import os
import re
from typing import Any, Dict, List, Optional, Tuple


def _get_isolated_user32():
    """返回独立的 user32 WinDLL 实例（use_last_error=True 并显式声明 argtypes/restype）。"""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    if hasattr(user32, "IsHungAppWindow"):
        user32.IsHungAppWindow.argtypes = [wintypes.HWND]
        user32.IsHungAppWindow.restype = wintypes.BOOL
    return user32


def get_instance_window_title(pid: int) -> str:
    """获取指定 PID 的主窗口标题，未找到或失败返回空字符串。"""
    if os.name != "nt":
        return ""

    user32 = _get_isolated_user32()
    found_title = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    def enum_proc(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        window_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
        if window_pid.value == pid:
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
                if "solidworks" in title.lower():
                    found_title.append(title)
                    return False  # stop enumeration
        return True

    cb = WNDENUMPROC(enum_proc)
    user32.EnumWindows(cb, 0)
    return found_title[0] if found_title else ""


def is_instance_responding(pid: int) -> bool:
    """检测指定 PID 的主窗口是否处于响应状态（避免与假死/模态弹窗挂起的实例死锁）。"""
    if os.name != "nt":
        return True

    user32 = _get_isolated_user32()
    is_hung = False

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    def enum_proc(hwnd, lparam):
        nonlocal is_hung
        if not user32.IsWindowVisible(hwnd):
            return True
        window_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
        if window_pid.value == pid:
            if hasattr(user32, "IsHungAppWindow"):
                if user32.IsHungAppWindow(hwnd):
                    is_hung = True
                    return False
        return True

    cb = WNDENUMPROC(enum_proc)
    user32.EnumWindows(cb, 0)
    return not is_hung


def _collect_window_z_order(target_pids: set) -> Dict[int, Tuple[int, bool]]:
    """
    通过 Win32 EnumWindows 按真实桌面 Z-Order（从最前排到后台）为目标 PID 列表标记 z_order 与可见性。
    返回: {pid: (z_order_rank, has_visible_window)}；无可见顶层窗口的 PID 不在返回表中。
    """
    if os.name != "nt" or not target_pids:
        return {}

    user32 = _get_isolated_user32()
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    z_map: Dict[int, Tuple[int, bool]] = {}
    rank_counter = [0]

    def enum_proc(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        window_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
        pid = int(window_pid.value)
        rank = rank_counter[0]
        rank_counter[0] += 1
        if pid in target_pids and pid not in z_map:
            z_map[pid] = (rank, True)
        return True

    cb = WNDENUMPROC(enum_proc)
    try:
        user32.EnumWindows(cb, 0)
    except Exception:
        return {}
    return z_map


def sort_solidworks_instances_by_z_order(instances: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按可见前台优先（has_visible_window -> responding -> z_order 升序 -> pid）排列实例清单。"""
    return sorted(
        instances,
        key=lambda inst: (
            not bool(inst.get("has_visible_window", False)),
            not bool(inst.get("responding", True)),
            int(inst.get("z_order", 999999)),
            int(inst.get("pid", 0)),
        ),
    )


def list_solidworks_instances():
    """
    返回系统中所有运行的 SolidWorks 实例的详细信息列表（按 Win32 Z-Order 可见前台优先排序）。
    每个条目包含：pid, year, exe_path, window_title, responding, z_order, z_order_rank, has_visible_window
    """
    if os.name != "nt":
        return []

    class Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260)
        ]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    api.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    api.Process32FirstW.restype = wintypes.BOOL
    api.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    api.Process32NextW.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenProcess.restype = wintypes.HANDLE
    api.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    api.QueryFullProcessImageNameW.restype = wintypes.BOOL

    snapshot = api.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        return []

    instances = []
    entry = Entry()
    entry.dwSize = ctypes.sizeof(Entry)

    try:
        valid = api.Process32FirstW(snapshot, ctypes.byref(entry))
        while valid:
            if entry.name.casefold() == "sldworks.exe":
                pid = int(entry.pid)
                year = None
                exe_path = ""
                handle = api.OpenProcess(0x1000, False, pid)
                if handle:
                    try:
                        buffer = ctypes.create_unicode_buffer(32768)
                        size = wintypes.DWORD(len(buffer))
                        if api.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                            exe_path = buffer.value
                            try:
                                import win32api
                                version_info = win32api.GetFileVersionInfo(exe_path, "\\")
                                major = version_info["FileVersionMS"] >> 16
                                year = major if 2000 <= major <= 2035 else major + 1992 if 18 <= major <= 43 else None
                            except Exception:
                                pass
                    except Exception:
                        pass
                    finally:
                        api.CloseHandle(handle)

                title = get_instance_window_title(pid)
                responding = is_instance_responding(pid)

                instances.append({
                    "pid": pid,
                    "year": year,
                    "exe_path": exe_path,
                    "window_title": title,
                    "responding": responding,
                    "z_order": 999999,
                    "z_order_rank": 999999,
                    "has_visible_window": bool(title),
                })
            valid = api.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        api.CloseHandle(snapshot)

    if instances:
        z_map = _collect_window_z_order({int(inst["pid"]) for inst in instances})
        for inst in instances:
            z_info = z_map.get(int(inst["pid"]))
            if z_info is not None:
                z_rank, has_vis = z_info
                inst["z_order"] = z_rank
                inst["z_order_rank"] = z_rank
                inst["has_visible_window"] = bool(has_vis)
        instances = sort_solidworks_instances_by_z_order(instances)

    return instances


def solidworks_processes():
    """@brief 保持向后兼容：返回 PID→年份；枚举失败返回 None，避免猜测进程所有权。"""
    instances = list_solidworks_instances()
    if not instances and os.name == "nt":
        # Check snapshot failure vs 0 processes
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        snapshot = api.CreateToolhelp32Snapshot(2, 0)
        if snapshot == ctypes.c_void_p(-1).value:
            return None
        api.CloseHandle(snapshot)
    return {inst["pid"]: inst["year"] for inst in instances}


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION_CLASS = 20
_ERR_ACCESS_DENIED = 5
_ERR_INVALID_PARAMETER = 87


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


def _get_isolated_win_dlls():
    """返回独立的 kernel32 与 advapi32 WinDLL 实例（use_last_error=True 并显式声明 argtypes/restype）。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    return kernel32, advapi32


def _query_token_elevation(advapi32, kernel32, h_proc) -> Tuple[str, Optional[bool]]:
    """查询已打开进程句柄的 TokenIsElevated，负责安全关闭 token 句柄。"""
    h_token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(h_proc, _TOKEN_QUERY, ctypes.byref(h_token)):
        err = ctypes.get_last_error()
        if err == _ERR_ACCESS_DENIED:
            return ("token_access_denied_elevated", True)
        return (f"token_open_error_{err}", None)
    try:
        elev = _TOKEN_ELEVATION()
        ret_len = wintypes.DWORD(0)
        ok = advapi32.GetTokenInformation(
            h_token,
            _TOKEN_ELEVATION_CLASS,
            ctypes.byref(elev),
            ctypes.sizeof(elev),
            ctypes.byref(ret_len),
        )
        if not ok:
            err = ctypes.get_last_error()
            return (f"token_info_error_{err}", None)
        is_elev = bool(elev.TokenIsElevated != 0)
        return ("elevated" if is_elev else "standard", is_elev)
    finally:
        if h_token and h_token.value:
            kernel32.CloseHandle(h_token)


def _query_process_elevation(pid: int) -> Tuple[str, Optional[bool]]:
    """查询目标 PID 是否处于提权（管理员）状态。返回 (elevation_state, is_elevated)。"""
    if os.name != "nt":
        return ("non_windows", None)
    try:
        kernel32, advapi32 = _get_isolated_win_dlls()
    except Exception:
        return ("dll_unavailable", None)

    h_proc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        err = ctypes.get_last_error()
        if err == _ERR_INVALID_PARAMETER:
            return ("process_exited", None)
        if err == _ERR_ACCESS_DENIED:
            return ("access_denied_likely_elevated", True)
        return (f"open_process_error_{err}", None)
    try:
        return _query_token_elevation(advapi32, kernel32, h_proc)
    finally:
        kernel32.CloseHandle(h_proc)


def _is_current_process_elevated() -> Optional[bool]:
    """查询当前 Python 进程是否处于提权（管理员）状态。"""
    if os.name != "nt":
        return None
    try:
        kernel32, advapi32 = _get_isolated_win_dlls()
        h_self = kernel32.GetCurrentProcess()
        _state, is_elev = _query_token_elevation(advapi32, kernel32, h_self)
        return is_elev
    except Exception:
        return None


_ACTIVE_DOC_BRACKET_RE = re.compile(r"\[([^\[\]]+)\]")


def _parse_active_doc_title(window_title: str) -> str:
    """纯文本解析 SolidWorks 主窗口标题中的活跃文档名（零 COM）。"""
    title = (window_title or "").strip()
    if not title:
        return ""
    m = _ACTIVE_DOC_BRACKET_RE.search(title)
    if m:
        return m.group(1).strip()
    if " - " in title:
        parts = [p.strip() for p in title.split(" - ") if p.strip()]
        if len(parts) >= 2:
            return parts[-1]
    return ""


def _enumerate_pid_windows(pid: int) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """纯 Win32 枚举指定 PID 的主窗口与全部可见 #32770 弹窗（完整捕获中文弹窗）。"""
    if os.name != "nt":
        return None, []

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL

    main_win: Optional[Dict[str, Any]] = None
    fallback_win: Optional[Dict[str, Any]] = None
    modal_dialogs: List[Dict[str, Any]] = []

    def _read_rect(hwnd) -> Optional[Dict[str, int]]:
        rect = _RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return {
                "left": int(rect.left),
                "top": int(rect.top),
                "right": int(rect.right),
                "bottom": int(rect.bottom),
                "width": int(rect.right - rect.left),
                "height": int(rect.bottom - rect.top),
            }
        return None

    def enum_proc(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        wpid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if int(wpid.value) != int(pid):
            return True

        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        class_name = cls_buf.value

        tlen = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if tlen > 0:
            tbuf = ctypes.create_unicode_buffer(tlen + 1)
            user32.GetWindowTextW(hwnd, tbuf, tlen + 1)
            title = tbuf.value

        rect = _read_rect(hwnd)
        info = {
            "hwnd": int(hwnd),
            "title": title,
            "class_name": class_name,
            "rect": rect,
        }

        if class_name == "#32770":
            modal_dialogs.append(info)
            return True

        nonlocal main_win, fallback_win
        if "solidworks" in title.lower() or ("solidworks" in class_name.lower() and "sldworks" in class_name.lower()):
            if main_win is None:
                main_win = info
        elif title and fallback_win is None:
            fallback_win = info
        return True

    cb = WNDENUMPROC(enum_proc)
    user32.EnumWindows(cb, 0)
    return (main_win or fallback_win), modal_dialogs


_GWL_STYLE = -16
_WS_CAPTION = 0x00C00000

_SW_BLOCKING_PROCESS_NAMES = frozenset({
    "sldworks.exe",
    "swlmwiz.exe",
    "sldim.exe",
    "swactivation.exe",
    "swactivationwizard.exe",
    "solidworkslicensing.exe",
    "sldlicensing.exe",
    "slderrorreport.exe",
    "swerrreport.exe",
})

_BLOCKING_DIALOG_KEYWORDS = (
    "产品激活",
    "激活",
    "许可证",
    "activation",
    "license",
    "sign in",
    "登录",
    "trial",
    "试用",
    "solidworks 错误",
    "solidworks error",
    "solidworks 警告",
    "solidworks warning",
)

_NON_DIALOG_WINDOW_CLASSES = frozenset({
    "chrome_widgetwin_1",
    "chrome_widgetwin_0",
    "mozillawindowclass",
    "cabinetwclass",
    "notepad",
    "consolewindowclass",
    "cascadia_hosting_window_class",
    "applicationframewindow",
    "progman",
    "workerw",
    "shell_traywnd",
})


def _snapshot_process_table() -> Dict[int, Tuple[str, int]]:
    """纯 Win32 64 位安全枚举当前系统进程表，返回 {pid: (process_name, parent_pid)}。"""
    if os.name != "nt":
        return {}

    class _ProcEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t),
            ("module", wintypes.DWORD),
            ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD),
            ("priority", wintypes.LONG),
            ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcEntry)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcEntry)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(2, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return {}

    table: Dict[int, Tuple[str, int]] = {}
    entry = _ProcEntry()
    entry.dwSize = ctypes.sizeof(_ProcEntry)
    try:
        valid = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while valid:
            table[int(entry.pid)] = (str(entry.name or ""), int(entry.parent))
            valid = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def _enumerate_top_level_windows() -> List[Dict[str, Any]]:
    """纯 Win32 64 位安全枚举可见顶层窗口元数据（含 IsWindowEnabled 与 WS_CAPTION 样式）。"""
    if os.name != "nt":
        return []

    user32 = _get_isolated_user32()
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int

    if hasattr(user32, "GetWindowLongPtrW"):
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t

        def _get_style(hwnd) -> int:
            return int(user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)) & 0xFFFFFFFF
    else:
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = wintypes.LONG

        def _get_style(hwnd) -> int:
            return int(user32.GetWindowLongW(hwnd, _GWL_STYLE)) & 0xFFFFFFFF

    windows: List[Dict[str, Any]] = []

    def enum_proc(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        enabled = bool(user32.IsWindowEnabled(hwnd))
        if not enabled:
            return True

        wpid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))

        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        class_name = cls_buf.value

        tlen = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if tlen > 0:
            tbuf = ctypes.create_unicode_buffer(tlen + 1)
            user32.GetWindowTextW(hwnd, tbuf, tlen + 1)
            title = tbuf.value

        style = _get_style(hwnd)
        windows.append({
            "hwnd": int(hwnd),
            "pid": int(wpid.value),
            "class_name": class_name,
            "title": title,
            "style": style,
            "visible": True,
            "enabled": enabled,
            "has_caption": bool((style & _WS_CAPTION) == _WS_CAPTION),
        })
        return True

    cb = WNDENUMPROC(enum_proc)
    try:
        user32.EnumWindows(cb, 0)
    except Exception:
        return []
    return windows


def _is_sw_companion_process_name(process_name: str) -> bool:
    low = (process_name or "").strip().casefold()
    if not low:
        return False
    if low in _SW_BLOCKING_PROCESS_NAMES:
        return True
    if low.startswith("swlmwiz") or ("solidworks" in low and low.endswith(".exe")):
        return True
    return False


def _resolve_sw_related_pids(
    process_map: Dict[int, Tuple[str, int]],
    target_pids=None,
) -> set:
    """汇总目标 SolidWorks 进程、其子进程树与 SolidWorks 许可/激活辅助进程 PID 集合。"""
    explicit_targets: Optional[set] = None
    if target_pids is not None:
        explicit_targets = {
            int(p)
            for p in target_pids
            if isinstance(p, int) and not isinstance(p, bool) and p > 0
        }

    root_pids = set()
    companion_pids = set()
    for pid, (proc_name, _ppid) in process_map.items():
        low = (proc_name or "").casefold()
        if explicit_targets is None:
            if low == "sldworks.exe" or _is_sw_companion_process_name(low):
                root_pids.add(int(pid))
        else:
            if int(pid) in explicit_targets:
                root_pids.add(int(pid))
            elif low != "sldworks.exe" and _is_sw_companion_process_name(low):
                companion_pids.add(int(pid))

    if explicit_targets is not None:
        root_pids.update(explicit_targets)

    related = set(root_pids) | set(companion_pids)
    if not root_pids:
        return related

    # 向下/向上追溯最多 4 层父进程，捕获 SLDWORKS.exe 派生的激活/许可向导子进程
    for pid, (_proc_name, ppid) in process_map.items():
        if pid in related:
            continue
        cur = ppid
        depth = 0
        seen = {pid}
        while cur and cur not in seen and depth < 4:
            if cur in root_pids:
                related.add(int(pid))
                break
            seen.add(cur)
            parent_info = process_map.get(cur)
            if not parent_info:
                break
            cur = parent_info[1]
            depth += 1

    return related


def _match_blocking_keyword(title: str) -> Optional[str]:
    low = (title or "").casefold()
    for kw in _BLOCKING_DIALOG_KEYWORDS:
        if kw.casefold() in low:
            return kw
    return None


def _classify_blocking_modal_window(
    win: Dict[str, Any],
    *,
    sw_related_pids: set,
    process_map: Dict[int, Tuple[str, int]],
    scoped_target_pids: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    判定单个顶层窗口是否为真实阻塞性 SolidWorks 模态弹窗。
    严防误杀无标题窗、无 WS_CAPTION 的 Splash 启动画面及 SolidWorks 主框架窗口（Afx:）。
    """
    if not bool(win.get("visible", False)) or not bool(win.get("enabled", False)):
        return None

    title = str(win.get("title") or "").strip()
    if not title:
        return None

    if "has_caption" in win:
        has_caption = bool(win["has_caption"])
    elif "style" in win:
        has_caption = bool((int(win["style"]) & _WS_CAPTION) == _WS_CAPTION)
    else:
        has_caption = False
    if not has_caption:
        return None

    class_name = str(win.get("class_name") or "").strip()
    cls_low = class_name.casefold()
    # 绝不误杀 SolidWorks MFC 主框架窗口 (Afx:...) 或显式 Splash 窗口类
    if cls_low.startswith("afx:") or "splash" in cls_low:
        return None

    pid = int(win.get("pid") or 0)
    hwnd = int(win.get("hwnd") or 0)
    proc_info = process_map.get(pid)
    process_name = str(win.get("process_name") or (proc_info[0] if proc_info else "") or "")
    proc_low = process_name.casefold()
    if scoped_target_pids:
        is_sw_proc = (pid in sw_related_pids) or (
            proc_low != "sldworks.exe" and _is_sw_companion_process_name(process_name)
        )
    else:
        is_sw_proc = (pid in sw_related_pids) or _is_sw_companion_process_name(process_name)
    matched_kw = _match_blocking_keyword(title)

    reason: Optional[str] = None
    # 类型 (a)：归属 SLDWORKS.exe 或其子进程/许可激活进程的 #32770 带标题标准模态对话框
    if is_sw_proc and class_name == "#32770":
        reason = f"sw_modal_dialog+keyword:{matched_kw}" if matched_kw else "sw_modal_dialog"
    # 类型 (b)：标题命中明确阻断关键词的可见顶层对话框（排除常规浏览器/编辑器/终端主窗）
    elif matched_kw is not None:
        is_std_dialog = class_name == "#32770"
        title_mentions_sw = ("solidworks" in title.casefold()) or ("3dexperience" in title.casefold())
        is_non_dialog_shell = cls_low in _NON_DIALOG_WINDOW_CLASSES
        if is_sw_proc or is_std_dialog or (title_mentions_sw and not is_non_dialog_shell):
            reason = f"blocking_keyword_dialog:{matched_kw}"

    if reason is None:
        return None

    return {
        "pid": pid,
        "process_name": process_name,
        "hwnd": hwnd,
        "class_name": class_name,
        "title": title,
        "reason": reason,
    }


def detect_blocking_modal_dialogs(target_pids=None) -> List[Dict[str, Any]]:
    """
    纯 Win32 只读探测阻塞 SolidWorks 冷启动或 COM 就绪的模态弹窗（如激活/许可/警告对话框）。

    参数:
        target_pids: 可选目标 PID 集合/列表；为 None 时扫描全部 SLDWORKS.exe 及其子进程与许可激活进程。

    返回:
        [{ pid, process_name, hwnd, class_name, title, reason }]
    """
    if os.name != "nt":
        return []

    if target_pids is not None:
        normalized_targets = {
            int(p)
            for p in target_pids
            if isinstance(p, int) and not isinstance(p, bool) and p > 0
        }
        if not normalized_targets:
            return []
    else:
        normalized_targets = None

    process_map = _snapshot_process_table()
    windows = _enumerate_top_level_windows()
    if not windows:
        return []

    sw_related_pids = _resolve_sw_related_pids(process_map, target_pids=normalized_targets)
    results: List[Dict[str, Any]] = []
    for win in windows:
        classified = _classify_blocking_modal_window(
            win,
            sw_related_pids=sw_related_pids,
            process_map=process_map,
            scoped_target_pids=(normalized_targets is not None),
        )
        if classified is not None:
            results.append(classified)
    return results


def get_solidworks_window_context(target_pid: Optional[int] = None) -> Dict[str, Any]:
    """
    纯 Win32 无 COM 探测 SolidWorks 窗口上下文、可见 #32770 模态弹窗与 UIPI 提权风险。
    供官方 CUA (cua_run_code) 救场前快速确认窗口坐标、弹窗阻塞与权限边界。
    """
    is_self_elevated = _is_current_process_elevated()
    instances = list_solidworks_instances()
    chosen = None
    if target_pid is not None:
        for inst in instances:
            if int(inst.get("pid", -1)) == int(target_pid):
                chosen = inst
                break
    elif instances:
        chosen = instances[0]

    if chosen is None:
        return {
            "status": "not_running",
            "running": False,
            "pid": int(target_pid) if target_pid is not None else None,
            "exe_path": "",
            "year": None,
            "hwnd": None,
            "window_title": "",
            "window_rect": None,
            "active_doc_title": "",
            "responding": False,
            "modal_dialogs": [],
            "has_modal_dialog": False,
            "is_elevated": None,
            "is_self_elevated": is_self_elevated,
            "elevation_state": "not_running",
            "uipi_blocked": False,
            "cua_ready": False,
            "cua_warnings": ["未检测到正在运行的 SolidWorks (SLDWORKS.exe) 实例"],
        }

    pid = int(chosen["pid"])
    exe_path = str(chosen.get("exe_path") or "")
    year = chosen.get("year")
    responding = bool(chosen.get("responding", True))

    main_win, modal_dialogs = _enumerate_pid_windows(pid)
    hwnd = main_win["hwnd"] if main_win else None
    window_title = (main_win["title"] if main_win else "") or str(chosen.get("window_title") or "")
    window_rect = main_win["rect"] if main_win else None
    active_doc_title = _parse_active_doc_title(window_title)

    elevation_state, is_elevated = _query_process_elevation(pid)
    uipi_blocked = bool(is_elevated is True and is_self_elevated is False)
    has_modal_dialog = len(modal_dialogs) > 0

    warnings: List[str] = []
    if uipi_blocked:
        warnings.append(
            "UIPI 风险：SolidWorks 以管理员权限运行而当前 Agent 进程为普通权限，CUA 键鼠输入将被 Windows UIPI 拦截。"
        )
    if has_modal_dialog:
        titles = [d.get("title") or "<无标题弹窗>" for d in modal_dialogs]
        warnings.append(f"检测到 {len(modal_dialogs)} 个可见模态弹窗 (#32770): {', '.join(titles)}")
    if not responding:
        warnings.append("SolidWorks 主窗口当前无响应 (IsHungAppWindow=True)，COM 调用可能阻塞。")
    if hwnd is None:
        warnings.append("未找到可见的 SolidWorks 顶层主窗口句柄。")

    cua_ready = bool(hwnd is not None and not uipi_blocked)
    return {
        "status": "ok",
        "running": True,
        "pid": pid,
        "exe_path": exe_path,
        "year": year,
        "hwnd": hwnd,
        "window_title": window_title,
        "window_rect": window_rect,
        "active_doc_title": active_doc_title,
        "responding": responding,
        "modal_dialogs": modal_dialogs,
        "has_modal_dialog": has_modal_dialog,
        "is_elevated": is_elevated,
        "is_self_elevated": is_self_elevated,
        "elevation_state": elevation_state,
        "uipi_blocked": uipi_blocked,
        "cua_ready": cua_ready,
        "cua_warnings": warnings,
    }

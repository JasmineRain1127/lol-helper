from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path


# Keep geometry helpers importable for tests on non-Windows hosts.
user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if hasattr(ctypes, "WinDLL") else None


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


if user32 is not None:
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetParent.argtypes = (wintypes.HWND,)
    user32.GetParent.restype = wintypes.HWND
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetWindow.restype = wintypes.HWND
    user32.SetWindowPos.argtypes = (
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    )
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetClassNameW.restype = ctypes.c_int
    user32.MonitorFromRect.argtypes = (ctypes.POINTER(wintypes.RECT), wintypes.DWORD)
    user32.MonitorFromRect.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
    user32.GetMonitorInfoW.restype = wintypes.BOOL

if _kernel32 is not None:
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
GA_ROOT = 2
GW_HWNDPREV = 3
MONITOR_DEFAULTTONEAREST = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SPI_GETCLIENTAREAANIMATION = 0x1042
DWMWA_TRANSITIONS_FORCEDISABLED = 3

LEAGUE_PROCESS_NAME = "leagueclientux.exe"
LEAGUE_WINDOW_CLASS = "rclient"
IGNORED_WINDOW_CLASSES = frozenset({
    "chrome_widgetwin_1",
    "mozillawindowclass",
    "applicationframewindow",
    "cabinetwclass",
})
IGNORED_TITLE_MARKERS = ("google chrome", "microsoft edge", "firefox", "wegame", "visual studio")


def native_window_handle(tk_window_id: int) -> int:
    """Return Tk's outermost native window instead of its child drawing window."""
    return user32.GetAncestor(tk_window_id, GA_ROOT) or user32.GetParent(tk_window_id) or tk_window_id


def show_in_taskbar(tk_window_id: int) -> None:
    """Expose a borderless Tk window as a normal Windows taskbar app without stealing focus."""
    hwnd = native_window_handle(tk_window_id)
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    style = (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW | WS_EX_NOACTIVATE
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
    user32.SetWindowPos(
        hwnd,
        0,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


def enable_native_window_transitions(tk_window_id: int) -> None:
    """Keep DWM minimize/restore transitions enabled for the custom-framed window."""
    try:
        disabled = wintypes.BOOL(False)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            native_window_handle(tk_window_id),
            DWMWA_TRANSITIONS_FORCEDISABLED,
            ctypes.byref(disabled),
            ctypes.sizeof(disabled),
        )
    except (AttributeError, OSError):
        pass


def system_window_animations_enabled() -> bool:
    """Respect the user's Windows 'show animations' accessibility preference."""
    if user32 is None:
        return True
    enabled = wintypes.BOOL()
    if not user32.SystemParametersInfoW(
        SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(enabled), 0
    ):
        return True
    return bool(enabled.value)


def _window_process_name(hwnd: int) -> str:
    if user32 is None or _kernel32 is None:
        return ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(512)
        buffer = ctypes.create_unicode_buffer(size.value)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return Path(buffer.value).name.lower()
        return ""
    finally:
        _kernel32.CloseHandle(handle)


def _window_class_name(hwnd: int) -> str:
    if user32 is None:
        return ""
    buffer = ctypes.create_unicode_buffer(128)
    length = user32.GetClassNameW(hwnd, buffer, 128)
    return buffer.value[:length].lower() if length > 0 else ""


def _is_candidate_league_window(
    title: str,
    process_name: str,
    class_name: str,
) -> int:
    """Return match priority (2 = exact process/class, 1 = safe title fallback, 0 = reject)."""
    proc = process_name.lower()
    cls = class_name.lower()
    if proc == LEAGUE_PROCESS_NAME or cls == LEAGUE_WINDOW_CLASS:
        return 2
    if proc and proc != LEAGUE_PROCESS_NAME:
        return 0
    if cls in IGNORED_WINDOW_CLASSES:
        return 0
    lowered = title.lower()
    if any(marker in lowered for marker in IGNORED_TITLE_MARKERS):
        return 0
    if "league of legends" in lowered or "英雄联盟" in lowered:
        return 1
    return 0


def inspect_client_window(hwnd: int | None) -> tuple[str, tuple[int, int, int, int] | None]:
    """Fast O(1) state check for a cached client HWND without enumerating all windows."""
    if user32 is None or not hwnd:
        return ("invalid", None)
    if not user32.IsWindow(hwnd):
        return ("invalid", None)
    if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        return ("minimized", None)
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return ("invalid", None)
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width < 600 or height < 400:
        return ("invalid", None)
    return ("visible", (rect.left, rect.top, rect.right, rect.bottom))


def league_client_window() -> tuple[int, tuple[int, int, int, int]] | None:
    if user32 is None:
        return None
    matches: list[tuple[int, int, int, tuple[int, int, int, int]]] = []
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width < 600 or height < 400:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            title = buffer.value
        class_name = _window_class_name(hwnd)
        process_name = _window_process_name(hwnd)
        priority = _is_candidate_league_window(title, process_name, class_name)
        if priority > 0:
            matches.append((priority, width * height, int(hwnd), (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    user32.EnumWindows(callback_type(callback), 0)
    if not matches:
        return None
    best = max(matches, key=lambda item: (item[0], item[1]))
    return best[2], best[3]


def monitor_work_area(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """Return (left, top, right, bottom) of the monitor work area containing rect."""
    if user32 is None:
        return None
    win_rect = wintypes.RECT(rect[0], rect[1], rect[2], rect[3])
    monitor = user32.MonitorFromRect(ctypes.byref(win_rect), MONITOR_DEFAULTTONEAREST)
    if not monitor:
        return None
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    work = info.rcWork
    return (work.left, work.top, work.right, work.bottom)


def top_bar_geometry(
    rect: tuple[int, int, int, int],
    height: int = 72,
    monitor_bounds: tuple[int, int, int, int] | None = None,
) -> str:
    """Attach a horizontal bar above the League client, clamping inside monitor bounds if provided."""
    left, top, right, _bottom = rect
    width = max(1, right - left)
    bar_height = max(1, height)
    bar_top = top - bar_height
    if monitor_bounds is not None:
        min_top = monitor_bounds[1]
        max_top = max(min_top, monitor_bounds[3] - bar_height)
        bar_top = max(min_top, min(bar_top, max_top))
    return f"{width}x{bar_height}{left:+d}{bar_top:+d}"


def league_client_rect() -> tuple[int, int, int, int] | None:
    window = league_client_window()
    return window[1] if window else None


def sync_bar_z_order(tk_window_id: int, client_hwnd: int) -> None:
    """Place the bar directly above the client without activating either window.

    Use the ordinary Z-order band, never HWND_TOPMOST. In the background,
    insert after the window immediately above the client so other apps stay above us.
    """
    if user32 is None:
        return
    hwnd = native_window_handle(tk_window_id)
    if not user32.IsWindow(client_hwnd) or user32.IsIconic(client_hwnd):
        return
    predecessor = user32.GetWindow(client_hwnd, GW_HWNDPREV)
    if predecessor == hwnd:
        return
    foreground = user32.GetForegroundWindow()
    if foreground in (client_hwnd, hwnd):
        insert_after = 0  # HWND_TOP in the non-topmost band
    else:
        insert_after = predecessor
        # A topmost predecessor would promote us into its band. Stay below it.
        if insert_after and user32.GetWindowLongW(insert_after, GWL_EXSTYLE) & WS_EX_TOPMOST:
            insert_after = -2  # HWND_NOTOPMOST
    user32.SetWindowPos(
        hwnd,
        insert_after,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )

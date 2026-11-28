from __future__ import annotations

import ctypes
import tkinter as tk
from ctypes import wintypes
from typing import Callable

from .config import Settings
from .window_docking import native_window_handle


user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32

WM_APP = 0x8000
WM_COMMAND = 0x0111
WM_GETICON = 0x007F
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
ICON_SMALL = 0
ICON_SMALL2 = 2
GWLP_WNDPROC = -4

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIM_SETVERSION = 0x00000004
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NOTIFYICON_VERSION_4 = 4

IMAGE_ICON = 1
IDI_APPLICATION = 32512
LR_SHARED = 0x00008000

MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_CHECKED = 0x00000008
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

TRAY_MESSAGE = WM_APP + 1
CMD_STATUS = 1000
CMD_EXIT = 1001
CMD_TOGGLE_ACCEPT = 1002
CMD_TOGGLE_SWAP = 1003
CMD_TOGGLE_AUTOSTART = 1004
CMD_OPEN_FOLDER = 1005


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HANDLE),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HANDLE),
    ]


WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)

user32.SetWindowLongPtrW.argtypes = (
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_void_p,
)
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.CallWindowProcW.argtypes = (
    ctypes.c_void_p,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)
user32.CallWindowProcW.restype = ctypes.c_ssize_t
user32.LoadImageW.argtypes = (
    wintypes.HINSTANCE,
    ctypes.c_void_p,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
)
user32.LoadImageW.restype = wintypes.HANDLE
shell32.Shell_NotifyIconW.argtypes = (
    wintypes.DWORD,
    ctypes.POINTER(NOTIFYICONDATAW),
)
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


class TrayIcon:
    """Native notification-area icon with live status, quick toggles, and safe exit."""

    def __init__(
        self,
        root: tk.Tk,
        on_exit: Callable[[], None],
        *,
        get_settings: Callable[[], Settings] | None = None,
        on_toggle: Callable[[str], None] | None = None,
        on_open_folder: Callable[[], None] | None = None,
    ):
        self.root = root
        self.on_exit = on_exit
        self.get_settings = get_settings
        self.on_toggle = on_toggle
        self.on_open_folder = on_open_folder
        self._status_text = "○ 等待英雄联盟客户端"
        self._tip_text = "LOL Helper · 等待客户端"
        self.hwnd = native_window_handle(root.winfo_id())
        self.icon_handle = (
            user32.SendMessageW(self.hwnd, WM_GETICON, ICON_SMALL2, 0)
            or user32.SendMessageW(self.hwnd, WM_GETICON, ICON_SMALL, 0)
            or user32.LoadImageW(
                None,
                ctypes.c_void_p(IDI_APPLICATION),
                IMAGE_ICON,
                16,
                16,
                LR_SHARED,
            )
        )
        self.taskbar_created_message = user32.RegisterWindowMessageW("TaskbarCreated")
        self._wndproc = WNDPROC(self._window_proc)
        self._original_wndproc = user32.SetWindowLongPtrW(
            self.hwnd,
            GWLP_WNDPROC,
            ctypes.cast(self._wndproc, ctypes.c_void_p),
        )
        self._closing = False
        self._add_icon()

    def _notification_data(self, tip: str | None = None) -> NOTIFYICONDATAW:
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = self.hwnd
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = TRAY_MESSAGE
        data.hIcon = self.icon_handle
        data.szTip = (tip or self._tip_text)[:127]
        return data

    def _add_icon(self) -> None:
        data = self._notification_data()
        if shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)):
            data.uTimeoutOrVersion = NOTIFYICON_VERSION_4
            shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(data))

    def set_status(self, menu_label: str, tooltip: str) -> None:
        self._status_text = menu_label
        if tooltip != self._tip_text:
            self._tip_text = tooltip
            if not self._closing:
                data = self._notification_data(tooltip)
                shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    def _build_menu(self) -> int:
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, CMD_STATUS, self._status_text)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        if self.get_settings is not None:
            settings = self.get_settings()
            accept_flags = MF_STRING | (MF_CHECKED if settings.auto_accept else 0)
            swap_flags = MF_STRING | (MF_CHECKED if settings.auto_bench_swap else 0)
            auto_flags = MF_STRING | (MF_CHECKED if settings.auto_start_with_lol else 0)
            user32.AppendMenuW(menu, accept_flags, CMD_TOGGLE_ACCEPT, "自动接受对局")
            user32.AppendMenuW(menu, swap_flags, CMD_TOGGLE_SWAP, "自动交换公共池")
            user32.AppendMenuW(menu, auto_flags, CMD_TOGGLE_AUTOSTART, "随 LOL 关联启动")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        if self.on_open_folder is not None:
            user32.AppendMenuW(menu, MF_STRING, CMD_OPEN_FOLDER, "打开配置与日志目录")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_EXIT, "退出")
        return menu

    def _show_menu(self) -> None:
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(self.hwnd)
        menu = self._build_menu()
        try:
            command = user32.TrackPopupMenu(
                menu,
                TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD,
                point.x,
                point.y,
                0,
                self.hwnd,
                None,
            )
        finally:
            user32.DestroyMenu(menu)
        self._dispatch_command(int(command))
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)

    def _dispatch_command(self, command: int) -> None:
        if command == CMD_EXIT:
            self._request_exit()
        elif command == CMD_TOGGLE_ACCEPT and self.on_toggle is not None:
            self.root.after(0, lambda: self.on_toggle("auto_accept"))
        elif command == CMD_TOGGLE_SWAP and self.on_toggle is not None:
            self.root.after(0, lambda: self.on_toggle("auto_bench_swap"))
        elif command == CMD_TOGGLE_AUTOSTART and self.on_toggle is not None:
            self.root.after(0, lambda: self.on_toggle("auto_start_with_lol"))
        elif command == CMD_OPEN_FOLDER and self.on_open_folder is not None:
            self.root.after(0, self.on_open_folder)

    def _request_exit(self) -> None:
        if not self._closing:
            self._closing = True
            self.root.after(0, self.on_exit)

    def _window_proc(
        self,
        hwnd: int,
        message: int,
        wparam: int,
        lparam: int,
    ) -> int:
        if message == self.taskbar_created_message:
            self._add_icon()
            return 0
        if message == TRAY_MESSAGE:
            event = int(lparam) & 0xFFFF
            if event in (WM_RBUTTONUP, WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._show_menu()
                return 0
        if message == WM_COMMAND:
            cmd = int(wparam) & 0xFFFF
            if cmd in (
                CMD_EXIT,
                CMD_TOGGLE_ACCEPT,
                CMD_TOGGLE_SWAP,
                CMD_TOGGLE_AUTOSTART,
                CMD_OPEN_FOLDER,
            ):
                self._dispatch_command(cmd)
                return 0
        return user32.CallWindowProcW(
            ctypes.c_void_p(self._original_wndproc),
            hwnd,
            message,
            wparam,
            lparam,
        )

    def close(self) -> None:
        self._closing = True
        data = self._notification_data()
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
        if self._original_wndproc:
            user32.SetWindowLongPtrW(
                self.hwnd,
                GWLP_WNDPROC,
                ctypes.c_void_p(self._original_wndproc),
            )
            self._original_wndproc = 0

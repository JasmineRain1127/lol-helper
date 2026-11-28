from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape

from .config import Settings
from .launcher import _external_environment, _system_dll_search_path
from .logging_setup import configure_logging


TASK_NAME = "LOLHelperAutoWatch"
APP_MUTEX_NAME = r"Local\LOLHelper_App_SingleInstance"
WATCHER_MUTEX_NAME = r"Local\LOLHelper_Watcher_SingleInstance"
WATCHER_STOP_EVENT_NAME = r"Local\LOLHelper_Watcher_Stop"
LOL_PROCESS_NAMES = frozenset({"leagueclientux.exe", "leagueclient.exe"})

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_ALREADY_EXISTS = 183
SYNCHRONIZE = 0x00100000
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
MAX_PATH = 260


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * MAX_PATH),
    ]


def _kernel32():
    if sys.platform != "win32":
        return None
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    dll.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    dll.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    dll.Process32FirstW.restype = wintypes.BOOL
    dll.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    dll.Process32NextW.restype = wintypes.BOOL
    dll.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    dll.CreateMutexW.restype = wintypes.HANDLE
    dll.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    dll.OpenMutexW.restype = wintypes.HANDLE
    dll.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    dll.CreateEventW.restype = wintypes.HANDLE
    dll.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    dll.OpenEventW.restype = wintypes.HANDLE
    dll.SetEvent.argtypes = (wintypes.HANDLE,)
    dll.SetEvent.restype = wintypes.BOOL
    dll.ResetEvent.argtypes = (wintypes.HANDLE,)
    dll.ResetEvent.restype = wintypes.BOOL
    dll.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    dll.WaitForSingleObject.restype = wintypes.DWORD
    dll.CloseHandle.argtypes = (wintypes.HANDLE,)
    dll.CloseHandle.restype = wintypes.BOOL
    return dll


_KERNEL32 = _kernel32()


def find_lol_pids() -> set[int] | None:
    """Return running League client PIDs using Win32 Toolhelp snapshot without subprocesses."""
    if _KERNEL32 is None:
        return None
    snapshot = _KERNEL32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        return None
    pids: set[int] = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not _KERNEL32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return pids
        while True:
            if entry.szExeFile.lower() in LOL_PROCESS_NAMES:
                pids.add(int(entry.th32ProcessID))
            if not _KERNEL32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        _KERNEL32.CloseHandle(snapshot)
    return pids


def is_lol_running() -> bool:
    pids = find_lol_pids()
    return bool(pids)


class SingleInstanceGuard:
    """Named Windows mutex guard preventing duplicate app or watcher processes."""

    def __init__(self, name: str):
        self.name = name
        self._handle: int | None = None

    def acquire(self) -> bool:
        if _KERNEL32 is None:
            return True
        ctypes.set_last_error(0)
        handle = _KERNEL32.CreateMutexW(None, False, self.name)
        if not handle:
            return True
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            _KERNEL32.CloseHandle(handle)
            return False
        self._handle = int(handle)
        return True

    def release(self) -> None:
        if _KERNEL32 is not None and self._handle:
            _KERNEL32.CloseHandle(self._handle)
            self._handle = None


def is_mutex_held(name: str) -> bool:
    if _KERNEL32 is None:
        return False
    handle = _KERNEL32.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        _KERNEL32.CloseHandle(handle)
        return True
    return False


class LolWatcherState:
    """Pure state machine deciding when a newly started League client triggers helper launch."""

    def __init__(self) -> None:
        self._session_handled = False

    def evaluate(self, lol_pids: set[int], app_running: bool) -> bool:
        if not lol_pids:
            self._session_handled = False
            return False
        if app_running:
            self._session_handled = True
            return False
        if not self._session_handled:
            self._session_handled = True
            return True
        return False


def build_helper_command(
    mode: str,
    *,
    frozen: bool | None = None,
    executable: str | None = None,
    script_path: Path | None = None,
) -> tuple[str, list[str], str]:
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    exe = Path(executable or sys.executable).resolve()
    if is_frozen:
        return str(exe), [mode], str(exe.parent)
    pythonw = exe.with_name("pythonw.exe")
    runner = pythonw if pythonw.is_file() else exe
    target_script = (script_path or (Path(__file__).resolve().parent.parent / "main.py")).resolve()
    return str(runner), [str(target_script), mode], str(target_script.parent)


def build_task_xml(executable: str, arguments: list[str], working_directory: str) -> str:
    args_text = subprocess.list2cmdline(arguments)
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <RegistrationInfo>\n"
        "    <Description>Automatically launch LOL Helper when League of Legends starts.</Description>\n"
        "  </RegistrationInfo>\n"
        "  <Triggers>\n"
        "    <LogonTrigger>\n"
        "      <Enabled>true</Enabled>\n"
        "    </LogonTrigger>\n"
        "  </Triggers>\n"
        "  <Principals>\n"
        '    <Principal id="Author">\n'
        "      <LogonType>InteractiveToken</LogonType>\n"
        "      <RunLevel>HighestAvailable</RunLevel>\n"
        "    </Principal>\n"
        "  </Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
        "    <IdleSettings>\n"
        "      <StopOnIdleEnd>false</StopOnIdleEnd>\n"
        "      <RestartOnIdle>false</RestartOnIdle>\n"
        "    </IdleSettings>\n"
        "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
        "    <Enabled>true</Enabled>\n"
        "    <Hidden>false</Hidden>\n"
        "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n"
        "    <WakeToRun>false</WakeToRun>\n"
        "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n"
        "    <Priority>7</Priority>\n"
        "  </Settings>\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{escape(executable)}</Command>\n"
        f"      <Arguments>{escape(args_text)}</Arguments>\n"
        f"      <WorkingDirectory>{escape(working_directory)}</WorkingDirectory>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


def install_auto_start_task(logger: logging.Logger | None = None) -> bool:
    if sys.platform != "win32":
        return False
    executable, args, working_dir = build_helper_command("--watch")
    xml_text = build_task_xml(executable, args, working_dir)
    temp_path: Path | None = None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with NamedTemporaryFile(
            mode="wb", suffix=".xml", prefix="lol-helper-task-", delete=False
        ) as file:
            temp_path = Path(file.name)
            file.write(xml_text.encode("utf-16"))
        result = subprocess.run(
            ["schtasks.exe", "/Create", "/TN", TASK_NAME, "/XML", str(temp_path), "/F"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            creationflags=flags,
            check=False,
        )
        if result.returncode == 0:
            if logger:
                logger.info("已注册 LOL 关联启动计划任务：%s", TASK_NAME)
            return True
        if logger:
            logger.warning("注册计划任务失败（退出码 %s）：%s", result.returncode, result.stderr.strip())
        return False
    except (OSError, subprocess.TimeoutExpired) as exc:
        if logger:
            logger.warning("注册计划任务异常：%s", exc)
        return False
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def uninstall_auto_start_task(logger: logging.Logger | None = None) -> bool:
    if sys.platform != "win32":
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["schtasks.exe", "/Delete", "/TN", TASK_NAME, "/F"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            creationflags=flags,
            check=False,
        )
        if result.returncode == 0 and logger:
            logger.info("已取消 LOL 关联启动计划任务：%s", TASK_NAME)
        return True
    except (OSError, subprocess.TimeoutExpired) as exc:
        if logger:
            logger.warning("取消计划任务异常：%s", exc)
        return False


def spawn_helper(mode: str, logger: logging.Logger | None = None) -> bool:
    if sys.platform != "win32":
        return False
    executable, args, working_dir = build_helper_command(mode)
    flags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
    )
    try:
        with _system_dll_search_path():
            subprocess.Popen(
                [executable, *args],
                cwd=working_dir,
                env=_external_environment(),
                creationflags=flags,
                close_fds=True,
            )
        if logger:
            logger.info("已启动助手进程模式 %s", mode)
        return True
    except OSError as exc:
        if logger:
            logger.warning("启动助手进程模式 %s 失败：%s", mode, exc)
        return False


def ensure_watcher_running(logger: logging.Logger | None = None) -> bool:
    if sys.platform != "win32":
        return False
    if is_mutex_held(WATCHER_MUTEX_NAME):
        return True
    return spawn_helper("--watch", logger=logger)


def stop_watcher() -> None:
    if _KERNEL32 is None:
        return
    handle = _KERNEL32.OpenEventW(EVENT_MODIFY_STATE, False, WATCHER_STOP_EVENT_NAME)
    if handle:
        try:
            _KERNEL32.SetEvent(handle)
        finally:
            _KERNEL32.CloseHandle(handle)


def sync_auto_start(enabled: bool, logger: logging.Logger | None = None) -> bool:
    """Register or remove the logon watcher task and keep the live watcher in sync."""
    if sys.platform != "win32":
        return True
    if enabled:
        ok = install_auto_start_task(logger=logger)
        ensure_watcher_running(logger=logger)
        return ok
    stop_watcher()
    return uninstall_auto_start_task(logger=logger)


def run_watcher(poll_interval_ms: int = 2000) -> None:
    """Silent, lightweight background watcher that launches LOL Helper when League starts."""
    if _KERNEL32 is None:
        return
    guard = SingleInstanceGuard(WATCHER_MUTEX_NAME)
    if not guard.acquire():
        return
    logger = configure_logging()
    stop_event = _KERNEL32.CreateEventW(None, True, False, WATCHER_STOP_EVENT_NAME)
    if stop_event:
        _KERNEL32.ResetEvent(stop_event)
    state = LolWatcherState()
    logger.info("LOL 关联启动守护已就绪，等待英雄联盟启动")
    try:
        while True:
            if not Settings.load().auto_start_with_lol:
                logger.info("关联启动已关闭，退出守护进程")
                break
            pids = find_lol_pids() or set()
            app_running = is_mutex_held(APP_MUTEX_NAME)
            if state.evaluate(pids, app_running):
                logger.info("检测到英雄联盟进程（PID %s），正在关联启动助手", sorted(pids))
                spawn_helper("--from-lol", logger=logger)
            if stop_event:
                if _KERNEL32.WaitForSingleObject(stop_event, poll_interval_ms) == WAIT_OBJECT_0:
                    logger.info("收到停止信号，退出关联启动守护")
                    break
            else:
                break
    finally:
        if stop_event:
            _KERNEL32.CloseHandle(stop_event)
        guard.release()

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .config import Settings


@contextmanager
def _system_dll_search_path() -> Iterator[None]:
    """Keep PyInstaller's bundled DLL directory out of the external process."""
    bundle = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) else None
    if not bundle:
        yield
        return

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    set_directory = kernel32.SetDllDirectoryW
    set_directory.argtypes = (ctypes.c_wchar_p,)
    set_directory.restype = ctypes.c_int
    if not set_directory(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not set_directory(str(bundle)):
            raise ctypes.WinError(ctypes.get_last_error())


def _external_environment() -> dict[str, str]:
    environment = os.environ.copy()
    bundle = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) else None
    if bundle:
        environment["PATH"] = os.pathsep.join(
            entry for entry in environment.get("PATH", "").split(os.pathsep)
            if not entry or not Path(entry).is_relative_to(Path(bundle))
        )
        for key in list(environment):
            if key.startswith("_PYI_"):
                del environment[key]
    return environment


def launch_game(settings: Settings, logger: logging.Logger) -> str | None:
    """Start WeGame directly, retaining its own working directory and DLLs."""
    if not settings.launch_game_on_startup or sys.platform != "win32":
        return None

    executable = Path(os.path.expandvars(settings.game_executable)).expanduser()
    try:
        if not executable.is_file():
            message = f"未找到游戏启动器：{executable}"
            logger.warning(message)
            return message
        with _system_dll_search_path():
            process = subprocess.Popen(
                [str(executable)], cwd=str(executable.parent),
                env=_external_environment(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    except OSError as exc:
        message = f"无法启动游戏启动器：{executable}"
        logger.warning("%s (%s)", message, exc)
        return message

    logger.info("已创建 WeGame 启动器进程：%s（PID %s，工作目录 %s）",
                executable, process.pid, executable.parent)
    try:
        exit_code = process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        return None
    logger.info("WeGame 启动器进程 PID %s 已退出，退出码 %s", process.pid, exit_code)
    if exit_code:
        message = f"游戏启动器异常退出（退出码 {exit_code}）"
        logger.warning(message)
        return message
    return None

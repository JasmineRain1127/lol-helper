import ctypes
import sys

from lol_helper.autostart import APP_MUTEX_NAME, SingleInstanceGuard, run_watcher
from lol_helper.lcu import is_elevated, restart_as_admin


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (-4)
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def main(argv: list[str] | None = None) -> None:
    args = set(sys.argv[1:] if argv is None else argv)
    _enable_dpi_awareness()
    if not is_elevated():
        restart_as_admin()
        return
    if "--watch" in args:
        run_watcher()
        return

    guard = SingleInstanceGuard(APP_MUTEX_NAME)
    if not guard.acquire():
        return
    try:
        from lol_helper.ui import run_app

        from_lol = "--from-lol" in args
        no_launch_game = from_lol or "--no-launch-game" in args
        run_app(from_lol=from_lol, no_launch_game=no_launch_game)
    finally:
        guard.release()


if __name__ == "__main__":
    main()

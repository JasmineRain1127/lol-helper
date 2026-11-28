from __future__ import annotations

import tkinter as tk
from typing import Any


BG = "#07131f"
SURFACE = "#0e2030"
BORDER = "#785a28"
GOLD = "#c99b3d"
GOLD_LIGHT = "#e2bc61"
TEXT = "#edf3f7"
MUTED = "#94a8b8"
WARN_BG = "#2b2010"
WARN_FG = "#fcd34d"


class StartupNotice:
    """Brief, non-modal confirmation that the background helper is running."""

    def __init__(
        self,
        root: tk.Tk,
        duration_ms: int = 8000,
        launch_error: str | None = None,
        *,
        from_lol: bool = False,
    ):
        self.window = tk.Toplevel(root)
        self.window.title("LOL Helper · 已启动")
        self.window.configure(bg=BG)
        self.window.resizable(False, False)
        self.closed = False
        self._remaining_seconds = max(1, round(duration_ms / 1000))
        self._paused = False
        self._has_error = False
        self._timer: str | None = None

        outer = tk.Frame(
            self.window,
            bg=BG,
            padx=22,
            pady=18,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        outer.pack(fill="both", expand=True)

        header = tk.Frame(outer, bg=BG)
        header.pack(fill="x")
        title_text = "✓ 检测到英雄联盟 · 助手已关联启动" if from_lol else "✓ 助手已启动"
        tk.Label(
            header,
            text=title_text,
            bg=BG,
            fg=GOLD,
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(side="left")

        self.pause_badge = tk.Label(
            header,
            text="",
            bg=BG,
            fg=GOLD_LIGHT,
            font=("Microsoft YaHei UI", 9),
        )
        self.pause_badge.pack(side="right", padx=(12, 0))

        self.status = tk.Label(
            outer,
            text="正在连接英雄联盟客户端…",
            bg=BG,
            fg=TEXT,
            wraplength=400,
            height=2,
            anchor="w",
            justify="left",
            font=("Microsoft YaHei UI", 10),
        )
        self.status.pack(anchor="w", pady=(10, 6))

        self.error_label = tk.Label(
            outer,
            text="",
            bg=WARN_BG,
            fg=WARN_FG,
            wraplength=384,
            justify="left",
            padx=10,
            pady=6,
            font=("Microsoft YaHei UI", 9),
        )

        self.hint = tk.Label(
            outer,
            text="",
            bg=BG,
            fg=MUTED,
            justify="left",
            font=("Microsoft YaHei UI", 9),
        )
        self.hint.pack(anchor="w", pady=(0, 14))

        footer = tk.Frame(outer, bg=BG)
        footer.pack(fill="x")
        self.ok_button = tk.Button(
            footer,
            text="知道了，后台运行",
            command=self.close,
            bg=GOLD,
            fg=BG,
            activebackground=GOLD_LIGHT,
            activeforeground=BG,
            relief="flat",
            bd=0,
            padx=14,
            pady=6,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.ok_button.pack(side="right")

        self.window.bind("<Enter>", self._on_enter)
        self.window.bind("<Leave>", self._on_leave)
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        if launch_error:
            self.set_launch_error(launch_error)
        else:
            self._refresh_hint()
            self._schedule_tick()
        self._center_window()

    def _center_window(self) -> None:
        self.window.update_idletasks()
        width = max(420, self.window.winfo_reqwidth())
        height = self.window.winfo_reqheight()
        x = max(0, (self.window.winfo_screenwidth() - width) // 2)
        y = max(0, (self.window.winfo_screenheight() - height) // 2)
        self.window.geometry(f"{width}x{height}+{x}+{y}")

    def _refresh_hint(self) -> None:
        base = (
            "进入大乱斗选角后自动显示英雄横条。\n"
            "右键系统托盘图标可随时切换功能开关或退出。\n"
        )
        if self._has_error:
            tail = "检测到启动异常，已停用自动关闭以便查看。"
        elif self._paused:
            tail = f"已暂停倒计时（剩 {self._remaining_seconds} 秒），移开鼠标后继续。"
        else:
            tail = f"此提示将在 {self._remaining_seconds} 秒后自动关闭（悬停可暂停）。"
        self.hint.configure(text=base + tail)
        self.pause_badge.configure(text="已暂停" if (self._paused and not self._has_error) else "")

    def _schedule_tick(self) -> None:
        if self.closed or self._has_error:
            return
        if self._timer is not None:
            self.window.after_cancel(self._timer)
        self._timer = self.window.after(1000, self._tick)

    def _tick(self) -> None:
        self._timer = None
        if self.closed or self._has_error:
            return
        if not self._paused:
            self._remaining_seconds -= 1
            if self._remaining_seconds <= 0:
                self.close()
                return
        self._refresh_hint()
        self._schedule_tick()

    def _on_enter(self, _event: tk.Event | None = None) -> None:
        if self.closed or self._has_error:
            return
        self._paused = True
        self._refresh_hint()

    def _on_leave(self, _event: tk.Event | None = None) -> None:
        if self.closed or self._has_error:
            return
        try:
            px, py = self.window.winfo_pointerxy()
            wx, wy = self.window.winfo_rootx(), self.window.winfo_rooty()
            ww, wh = self.window.winfo_width(), self.window.winfo_height()
            if wx <= px < wx + ww and wy <= py < wy + wh:
                return
        except tk.TclError:
            return
        self._paused = False
        self._refresh_hint()

    def set_launch_error(self, error: str) -> None:
        if self.closed or not error:
            return
        self._has_error = True
        if self._timer is not None:
            self.window.after_cancel(self._timer)
            self._timer = None
        self.error_label.configure(
            text=f"{error}\n助手会继续在后台运行，可手动启动游戏。"
        )
        if not self.error_label.winfo_manager():
            self.error_label.pack(anchor="w", fill="x", pady=(0, 10), before=self.hint)
        self._refresh_hint()
        self._center_window()

    def update_status(self, level: str, payload: Any) -> None:
        if self.closed:
            return
        if level in {"offline", "permission"}:
            message = str(payload)
        elif level == "status":
            message = "已连接客户端 · 进入大乱斗选角后显示横条"
            if payload == "ChampSelect":
                message = "已进入选角 · 正在准备英雄横条"
        elif level == "error":
            message = "连接暂时异常，助手仍在运行并将继续重试"
        else:
            return
        self.status.configure(text=message)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._timer is not None:
            self.window.after_cancel(self._timer)
            self._timer = None
        try:
            self.window.destroy()
        except tk.TclError:
            pass

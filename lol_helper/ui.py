from __future__ import annotations

import concurrent.futures
import os
import queue
import sys
import time
import tkinter as tk
from collections.abc import Collection
from dataclasses import replace
from pathlib import Path
from typing import Any

from .automation import AutomationEngine
from .autostart import is_lol_running, sync_auto_start
from .config import ROOT, Settings
from .ddragon import ChampionSummary, DataDragon
from .launcher import launch_game
from .logging_setup import configure_logging
from .portrait_scaler import resize_png_to_ppm
from .startup import StartupNotice
from .window_docking import (
    enable_native_window_transitions,
    inspect_client_window,
    league_client_window,
    monitor_work_area,
    show_in_taskbar,
    sync_bar_z_order,
    system_window_animations_enabled,
    top_bar_geometry,
)


BG = "#07131f"
BG_TOP = "#0d2033"
CARD = "#102638"
FRAME_BORDER = "#785a28"
TOP_ACCENT = "#c89b3c"
IDLE_BORDER = "#2b4a5e"
HOVER_BORDER = "#7db2d1"
GOLD = "#e5bd60"
GOLD_SOFT = "#c99b3d"
GOLD_PILL_BG = "#231f16"
AMBER = "#fbbf24"
AMBER_PILL_BG = "#2b2110"
SUCCESS = "#34d399"
SUCCESS_PILL_BG = "#0d2922"
MUTED = "#8da4b8"
TEXT_LIGHT = "#edf3f7"
APP_ICON_PATH = Path(__file__).resolve().parent / "assets" / "league.ico"

BAR_HEIGHT = 72
DOCK_ACTIVE_MS = 35
DOCK_IDLE_MS = 350
ENUM_THROTTLE_SECONDS = 0.35
TRANSIENT_STATE_GRACE_SECONDS = 0.8
PORTRAIT_RETRY_SECONDS = 5.0
AUTO_EXIT_OFFLINE_SECONDS = 15.0

# League's ARAM bench is laid out on a 1280-wide design canvas. These values
# were measured from the client at 1280x720 and scale with its outer width.
DESIGN_CLIENT_WIDTH = 1280
DESIGN_FIRST_SLOT_CENTER = 377.0
DESIGN_SLOT_PITCH = 58.4
DESIGN_SLOT_SIZE = 50.0
MIN_SLOT_SIZE = 40
MAX_SLOT_SIZE = 62

PHASE_LABELS = {
    "None": "大厅",
    "Lobby": "房间中",
    "Matchmaking": "匹配中",
    "ReadyCheck": "等待接受",
    "ChampSelect": "选角中",
    "GameStart": "正在进入游戏",
    "InProgress": "对局中",
    "WaitingForStats": "结算中",
    "EndOfGame": "对局结束",
    "Reconnect": "等待重连",
}


def bench_slot_layout(
    client_width: int,
    champion_count: int,
) -> list[tuple[int, int]]:
    """Return left/size pairs aligned with League's fixed ARAM bench slots."""
    scale = max(0.1, client_width / DESIGN_CLIENT_WIDTH)
    slot_size = max(
        MIN_SLOT_SIZE,
        min(MAX_SLOT_SIZE, round(DESIGN_SLOT_SIZE * scale)),
    )
    result: list[tuple[int, int]] = []
    for index in range(max(0, champion_count)):
        center = round(
            (DESIGN_FIRST_SLOT_CENTER + DESIGN_SLOT_PITCH * index) * scale
        )
        left = center - slot_size // 2
        if client_width > slot_size + 12:
            left = min(left, client_width - slot_size - 6)
        result.append((left, slot_size))
    return result


def bar_height_for_client(client_width: int) -> int:
    """Scale bar height gently around the slot size to keep proportions balanced."""
    scale = max(0.1, client_width / DESIGN_CLIENT_WIDTH)
    slot_size = max(MIN_SLOT_SIZE, min(MAX_SLOT_SIZE, round(DESIGN_SLOT_SIZE * scale)))
    return max(60, min(84, slot_size + 22))


def should_show_bar(
    phase: str | None,
    bench: Collection[int],
    client_rect: tuple[int, int, int, int] | None,
    available_portraits: Collection[int] | None = None,
) -> bool:
    """Show the bar whenever in ChampSelect with a non-empty bench and known client rect.

    Missing or still-downloading portraits render clean per-slot placeholders
    instead of hiding the entire bar.
    """
    _ = available_portraits
    return phase == "ChampSelect" and bool(bench) and client_rect is not None


class App:
    def __init__(
        self,
        root: tk.Tk,
        *,
        from_lol: bool = False,
        no_launch_game: bool = False,
    ):
        from .tray import TrayIcon

        self.root = root
        self.from_lol = from_lol
        self.root.title("LOL Helper")
        self.root.configure(bg=BG)
        self.root.geometry(f"600x{BAR_HEIGHT}+0+0")
        self.root.attributes("-topmost", False)
        self.root.overrideredirect(True)
        if sys.platform == "win32" and APP_ICON_PATH.is_file():
            self.root.iconbitmap(default=str(APP_ICON_PATH))
        else:
            self._app_icon = self._create_app_icon()
            self.root.iconphoto(True, self._app_icon)

        self.settings = Settings.load()
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="assets"
        )
        self.ddragon = DataDragon()
        self.summaries: dict[int, ChampionSummary] = {}
        self.fallback_names: dict[int, str] = {}
        self.portrait_paths: dict[int, str] = {}
        self.portrait_bytes: dict[int, bytes] = {}
        self.portrait_failed_at: dict[int, float] = {}
        self.photo_cache: dict[tuple[int, int], tk.PhotoImage] = {}
        self.asset_batch: tuple[int, ...] = ()
        self.preload_started = False

        self.session_state: dict[str, Any] | None = None
        self.current_phase: str | None = None
        self.client_rect: tuple[int, int, int, int] | None = None
        self.client_missing_since: float | None = None
        self.bench_empty_since: float | None = None
        self.last_enum_at: float = 0.0
        self.lol_seen_connected = False
        self.lol_offline_since: float | None = None

        self.bar_visible = False
        self.bar_height = BAR_HEIGHT
        self.client_hwnd: int | None = None
        self.hovered_champion: int | None = None
        self.cancel_notice_active = False
        self.rendered_layout_key: tuple[Any, ...] | None = None
        self.last_render_signature: tuple[Any, ...] | None = None
        self.slot_items: dict[int, dict[str, int]] = {}
        self.slot_bounds: dict[int, tuple[int, int, int, int]] = {}
        self.slot_sizes: dict[int, int] = {}
        self.cancel_bounds: tuple[int, int, int, int] | None = None
        self.status_items: list[int] = []
        self.pulse_dot_item: int | None = None
        self.hover_text_item: int | None = None
        self.animation_jobs: dict[int, str] = {}
        self.pulse_job: str | None = None
        self.pulse_phase = False
        self.animations_enabled = system_window_animations_enabled()
        self._closing = False

        self.logger = configure_logging()
        self.engine = AutomationEngine(
            self._settings_snapshot, self._on_event, self.logger
        )

        self._build()
        self.root.update_idletasks()
        show_in_taskbar(self.root.winfo_id())
        enable_native_window_transitions(self.root.winfo_id())
        self.root.bind("<Map>", self._restore_window_style, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self._close)

        self.tray = TrayIcon(
            self.root,
            self._close,
            get_settings=self._settings_snapshot,
            on_toggle=self._toggle_setting,
            on_open_folder=self._open_data_folder,
        )
        self.root.withdraw()
        self.startup_notice = StartupNotice(self.root, from_lol=from_lol)

        # Launch WeGame asynchronously so startup notice & tray appear immediately.
        if (
            not no_launch_game
            and self.settings.launch_game_on_startup
            and not is_lol_running()
        ):
            self.executor.submit(
                launch_game, self._settings_snapshot(), self.logger
            ).add_done_callback(self._future_to_event("launch_result"))

        # Keep Windows auto-start watcher synchronized in the background.
        self.executor.submit(
            sync_auto_start, self.settings.auto_start_with_lol, self.logger
        )

        self.root.after(60, self._drain_events)
        self.root.after(DOCK_IDLE_MS, self._dock_to_client)
        self.root.after(100, self._sync_focus)
        self.engine.start()
        self.executor.submit(self.ddragon.load).add_done_callback(
            self._future_to_event("ddragon")
        )

    def _build(self) -> None:
        self.canvas = tk.Canvas(
            self.root,
            bg=BG,
            bd=0,
            highlightthickness=0,
            takefocus=False,
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Motion>", self._on_canvas_motion)
        self.canvas.bind("<Leave>", self._on_canvas_leave)
        self.canvas.bind("<Button-1>", self._on_canvas_click)

    def _create_app_icon(self) -> tk.PhotoImage:
        icon = tk.PhotoImage(width=32, height=32)
        icon.put(GOLD_SOFT, to=(0, 0, 32, 32))
        icon.put(BG, to=(8, 6, 13, 25))
        icon.put(BG, to=(8, 20, 24, 25))
        return icon

    def _restore_window_style(self, _event: tk.Event | None = None) -> None:
        self.root.after_idle(self._apply_borderless_window_style)

    def _apply_borderless_window_style(self) -> None:
        if self._closing or self.root.state() != "normal":
            return
        self.root.attributes("-topmost", False)
        show_in_taskbar(self.root.winfo_id())

    def _settings_snapshot(self) -> Settings:
        return replace(
            self.settings,
            preferred_champions=list(self.settings.preferred_champions),
        )

    def _toggle_setting(self, key: str) -> None:
        if not hasattr(self.settings, key):
            return
        new_value = not bool(getattr(self.settings, key))
        setattr(self.settings, key, new_value)
        try:
            self.settings.save()
        except OSError as exc:
            self.logger.warning("保存配置失败：%s", exc)
        if key == "auto_start_with_lol":
            self.executor.submit(sync_auto_start, new_value, self.logger)
        self.logger.info("设置 %s 已切换为 %s", key, new_value)

    def _open_data_folder(self) -> None:
        ROOT.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(str(ROOT))
        except OSError as exc:
            self.logger.warning("打开目录失败：%s", exc)

    def _champion_name(self, champion_id: int) -> str:
        summary = getattr(self, "summaries", {}).get(champion_id)
        if summary:
            return summary.name
        fallback = getattr(self, "fallback_names", {})
        if champion_id in fallback:
            return fallback[champion_id]
        return f"英雄 {champion_id}"

    def _hit_slot(self, x: int, y: int) -> int | None:
        for champion_id, (x1, y1, x2, y2) in self.slot_bounds.items():
            if x1 <= x <= x2 and y1 <= y <= y2:
                return champion_id
        return None

    def _hit_cancel(self, x: int, y: int) -> bool:
        if self.cancel_bounds is None:
            return False
        x1, y1, x2, y2 = self.cancel_bounds
        return x1 <= x <= x2 and y1 <= y <= y2

    def _on_canvas_motion(self, event: tk.Event) -> None:
        hit_slot = self._hit_slot(event.x, event.y)
        over_cancel = self._hit_cancel(event.x, event.y)
        self.canvas.configure(cursor="hand2" if (hit_slot is not None or over_cancel) else "")
        if hit_slot != self.hovered_champion:
            prev = self.hovered_champion
            self.hovered_champion = hit_slot
            if prev is not None:
                self._refresh_slot_border(prev)
            if hit_slot is not None:
                self._refresh_slot_border(hit_slot)
            self._update_hover_readout()

    def _on_canvas_leave(self, _event: tk.Event) -> None:
        self.canvas.configure(cursor="")
        if self.hovered_champion is not None:
            prev = self.hovered_champion
            self.hovered_champion = None
            self._refresh_slot_border(prev)
            self._update_hover_readout()

    def _on_canvas_click(self, event: tk.Event) -> None:
        if self._hit_cancel(event.x, event.y):
            self._clear_target()
            return
        hit_slot = self._hit_slot(event.x, event.y)
        if hit_slot is not None:
            self._choose(hit_slot)

    def _refresh_slot_border(self, champion_id: int) -> None:
        items = self.slot_items.get(champion_id)
        if not items or champion_id in self.animation_jobs:
            return
        target = self.session_state.get("target") if self.session_state else None
        color = (
            GOLD
            if target == champion_id
            else (HOVER_BORDER if self.hovered_champion == champion_id else IDLE_BORDER)
        )
        self.canvas.itemconfigure(items["bg"], outline=color)

    def _dock_to_client(self) -> None:
        if self._closing:
            return
        now = time.monotonic()

        # When auto-started by LOL, exit cleanly once LOL has been completely closed.
        if self.from_lol and self.lol_seen_connected and self.current_phase is None:
            if not is_lol_running():
                if self.lol_offline_since is None:
                    self.lol_offline_since = now
                elif now - self.lol_offline_since >= AUTO_EXIT_OFFLINE_SECONDS:
                    self.logger.info("英雄联盟已关闭，关联启动的助手自动退出")
                    self._close()
                    return
            else:
                self.lol_offline_since = None

        if self.current_phase != "ChampSelect":
            self.client_rect = None
            self.client_missing_since = None
            self._hide_bar()
            self.root.after(DOCK_IDLE_MS, self._dock_to_client)
            return

        detected_rect: tuple[int, int, int, int] | None = None
        explicitly_minimized = False

        if self.client_hwnd is not None:
            state, rect = inspect_client_window(self.client_hwnd)
            if state == "visible":
                detected_rect = rect
            elif state == "minimized":
                explicitly_minimized = True
            else:
                self.client_hwnd = None

        if detected_rect is None and not explicitly_minimized:
            if now - self.last_enum_at >= ENUM_THROTTLE_SECONDS:
                self.last_enum_at = now
                window = league_client_window()
                if window:
                    self.client_hwnd, detected_rect = window

        if explicitly_minimized:
            self.client_rect = None
            self.client_missing_since = None
        elif detected_rect is not None:
            self.client_rect = detected_rect
            self.client_missing_since = None
        elif self.client_rect is not None:
            if self.client_missing_since is None:
                self.client_missing_since = now
            elif now - self.client_missing_since >= TRANSIENT_STATE_GRACE_SECONDS:
                self.client_rect = None

        if self.client_rect is not None:
            self._apply_bar_geometry()
        self._render_session()
        next_delay = DOCK_ACTIVE_MS if self.client_rect is not None else DOCK_IDLE_MS
        self.root.after(next_delay, self._dock_to_client)

    def _apply_bar_geometry(self) -> None:
        if self.client_rect is None:
            return
        bar_width = max(1, self.client_rect[2] - self.client_rect[0])
        self.bar_height = bar_height_for_client(bar_width)
        bounds = monitor_work_area(self.client_rect)
        geometry = top_bar_geometry(self.client_rect, self.bar_height, monitor_bounds=bounds)
        if self.root.geometry() != geometry:
            self.root.geometry(geometry)

    def _load_portraits(self, champion_ids: tuple[int, ...]) -> dict[int, tuple[str, bytes | None]]:
        result: dict[int, tuple[str, bytes | None]] = {}
        for champion_id in champion_ids:
            path_str = ""
            raw_bytes: bytes | None = None
            if champion_id in self.summaries:
                try:
                    path_str = str(self.ddragon.portrait(champion_id))
                except (OSError, ValueError, KeyError):
                    path_str = ""
            if not path_str:
                raw_bytes = self.engine.fetch_local_portrait(champion_id)
            result[champion_id] = (path_str, raw_bytes)
        return result

    def _request_portraits(self, champion_ids: Collection[int]) -> None:
        now = time.monotonic()
        wanted = tuple(
            champion_id
            for champion_id in champion_ids
            if not self.portrait_paths.get(champion_id)
            and champion_id not in self.portrait_bytes
            and (now - self.portrait_failed_at.get(champion_id, 0.0) >= PORTRAIT_RETRY_SECONDS)
        )
        if not wanted or wanted == self.asset_batch:
            return
        self.asset_batch = wanted
        self.executor.submit(self._load_portraits, wanted).add_done_callback(
            self._future_to_event("portraits")
        )

    def _future_to_event(self, level: str):
        def callback(future: concurrent.futures.Future) -> None:
            try:
                payload = future.result()
            except Exception as exc:
                self.events.put(("asset_error", exc))
            else:
                self.events.put((level, payload))

        return callback

    def _bench(self) -> list[int]:
        if not self.session_state:
            return []
        return [int(value) for value in self.session_state.get("bench", [])]

    def _get_portrait_photo(self, champion_id: int, inner_size: int) -> tk.PhotoImage | None:
        cache_key = (champion_id, inner_size)
        cached = self.photo_cache.get(cache_key)
        if cached is not None:
            return cached

        raw_bytes: bytes | None = self.portrait_bytes.get(champion_id)
        path = self.portrait_paths.get(champion_id, "")
        if raw_bytes is None and path:
            try:
                raw_bytes = Path(path).read_bytes()
            except OSError:
                self.portrait_paths.pop(champion_id, None)
                self.portrait_failed_at[champion_id] = time.monotonic()
                return None

        if raw_bytes is not None:
            ppm = resize_png_to_ppm(raw_bytes, inner_size)
            if ppm is not None:
                try:
                    photo = tk.PhotoImage(data=ppm)
                    self.photo_cache[cache_key] = photo
                    return photo
                except tk.TclError:
                    pass

        if path:
            try:
                source = tk.PhotoImage(file=path)
                divisor = max(1, round(max(source.width(), source.height()) / max(1, inner_size)))
                photo = source.subsample(divisor, divisor)
                self.photo_cache[cache_key] = photo
                return photo
            except tk.TclError:
                self.portrait_paths.pop(champion_id, None)
                self.portrait_failed_at[champion_id] = time.monotonic()
        return None

    def _selection_state(self, target: int | None) -> tuple[str, str, str, str]:
        """Return (mode, label_text, fg_color, pill_bg) for the current target state."""
        if target is None:
            if getattr(self, "cancel_notice_active", False):
                return ("cancelled", "已取消目标 · 点击头像重选", MUTED, "")
            return ("idle", "点击头像设为抢选", MUTED, "")
        name = self._champion_name(target)
        current = self.session_state.get("current") if self.session_state else None
        if current == target:
            return ("swapped", f"✓ 已换到 {name}", SUCCESS, SUCCESS_PILL_BG)
        bench = self._bench()
        if target in bench:
            if self.session_state and self.session_state.get("bench_enabled") is False:
                return ("targeting", f"等待解锁 · {name}", GOLD, GOLD_PILL_BG)
            return ("targeting", f"抢选中 · {name}", GOLD, GOLD_PILL_BG)
        return ("waiting", f"等待回池 · {name}", AMBER, AMBER_PILL_BG)

    def _selection_text(self, target: int | None) -> str:
        if target is None:
            return "点击头像设为抢选"
        name = self._champion_name(target)
        if self.session_state and self.session_state.get("current") == target:
            return f"✓ 已换到 {name}"
        bench = self._bench()
        if bench and target not in bench:
            return f"等待回池 · {name}"
        return f"✓ 已选 {name}\n再次点击取消"

    def _render_session(self) -> None:
        bench = self._bench()
        target = self.session_state.get("target") if self.session_state else None
        current = self.session_state.get("current") if self.session_state else None
        if bench:
            self._request_portraits(bench)

        ready = should_show_bar(
            self.current_phase,
            bench,
            self.client_rect,
        )
        if not ready:
            self._hide_bar()
            return

        assert self.client_rect is not None
        bar_width = max(1, self.client_rect[2] - self.client_rect[0])
        bar_height = bar_height_for_client(bar_width)
        self.bar_height = bar_height
        slot_layout = bench_slot_layout(bar_width, len(bench))
        layout_key = (tuple(bench), tuple(slot_layout), bar_width, bar_height)

        portrait_flags = tuple(
            bool(self.portrait_paths.get(cid) or cid in self.portrait_bytes)
            for cid in bench
        )
        bench_enabled = self.session_state.get("bench_enabled", True) if self.session_state else True
        render_sig = (
            layout_key,
            target,
            current,
            bench_enabled,
            portrait_flags,
            self.cancel_notice_active,
        )
        if render_sig == self.last_render_signature:
            self._show_bar()
            return

        self.last_render_signature = render_sig
        if layout_key != self.rendered_layout_key:
            self._rebuild_canvas(bench, slot_layout, bar_width, bar_height)
            self.rendered_layout_key = layout_key

        self._update_canvas_state(bench, slot_layout, bar_width, bar_height, target)
        self._apply_bar_geometry()
        self._show_bar()

    def _rebuild_canvas(
        self,
        bench: list[int],
        slot_layout: list[tuple[int, int]],
        bar_width: int,
        bar_height: int,
    ) -> None:
        for job in self.animation_jobs.values():
            self.root.after_cancel(job)
        self.animation_jobs.clear()
        self.slot_items.clear()
        self.slot_bounds.clear()
        self.slot_sizes.clear()
        self.status_items.clear()
        self.pulse_dot_item = None
        self.cancel_bounds = None
        self.canvas.delete("all")

        # Hextech bar background + subtle top sheen + gold frame
        self.canvas.create_rectangle(0, 0, bar_width, bar_height // 2, fill=BG_TOP, outline="")
        self.canvas.create_rectangle(0, bar_height // 2, bar_width, bar_height, fill=BG, outline="")
        self.canvas.create_rectangle(
            0, 0, bar_width - 1, bar_height - 1, fill="", outline=FRAME_BORDER, width=1
        )
        self.canvas.create_line(1, 1, bar_width - 1, 1, fill=TOP_ACCENT, width=1)

        # Build each champion slot once for this layout
        for champion_id, (slot_left, slot_size) in zip(bench, slot_layout):
            top = (bar_height - slot_size) // 2
            right = slot_left + slot_size
            bottom = top + slot_size
            inner = max(20, slot_size - 4)
            cx = slot_left + slot_size // 2
            cy = top + slot_size // 2

            bg_rect = self.canvas.create_rectangle(
                slot_left, top, right, bottom,
                fill=CARD, outline=IDLE_BORDER, width=2,
            )
            img_item = self.canvas.create_image(
                cx, cy, image="", anchor="center",
            )
            placeholder_text = self.canvas.create_text(
                cx, cy,
                text="",
                fill=TEXT_LIGHT,
                font=("Microsoft YaHei UI", 8),
                width=inner - 4,
                justify="center",
            )
            badge_bg = self.canvas.create_rectangle(
                slot_left + 2, bottom - 15, right - 2, bottom - 2,
                fill=GOLD, outline="", state="hidden",
            )
            badge_text = self.canvas.create_text(
                cx, bottom - 8,
                text="目标",
                fill=BG,
                font=("Microsoft YaHei UI", 8, "bold"),
                state="hidden",
            )

            self.slot_items[champion_id] = {
                "bg": bg_rect,
                "img": img_item,
                "placeholder": placeholder_text,
                "badge_bg": badge_bg,
                "badge_text": badge_text,
            }
            self.slot_bounds[champion_id] = (slot_left, top, right, bottom)
            self.slot_sizes[champion_id] = inner

        # Quiet right-side hover preview text (only if room exists)
        right_edge = slot_layout[-1][0] + slot_layout[-1][1] if slot_layout else 0
        if bar_width - right_edge >= 86:
            self.hover_text_item = self.canvas.create_text(
                bar_width - 16,
                bar_height // 2,
                text="",
                fill=MUTED,
                anchor="e",
                font=("Microsoft YaHei UI", 9),
            )
        else:
            self.hover_text_item = None

    def _update_canvas_state(
        self,
        bench: list[int],
        slot_layout: list[tuple[int, int]],
        bar_width: int,
        bar_height: int,
        target: int | None,
    ) -> None:
        # Update portraits, borders & selection badges in-place (zero widget rebuild!)
        for champion_id in bench:
            items = self.slot_items.get(champion_id)
            if not items:
                continue
            inner = self.slot_sizes[champion_id]
            photo = self._get_portrait_photo(champion_id, inner)
            if photo is not None:
                self.canvas.itemconfigure(items["img"], image=photo, state="normal")
                self.canvas.itemconfigure(items["placeholder"], state="hidden")
            else:
                name = self._champion_name(champion_id)
                self.canvas.itemconfigure(items["img"], image="", state="hidden")
                self.canvas.itemconfigure(items["placeholder"], text=f"{name}\n…", state="normal")

            self._refresh_slot_border(champion_id)
            is_target = champion_id == target
            badge_state = "normal" if is_target else "hidden"
            self.canvas.itemconfigure(items["badge_bg"], state=badge_state)
            self.canvas.itemconfigure(items["badge_text"], state=badge_state)

        # Update left status zone in-place
        for item_id in self.status_items:
            self.canvas.delete(item_id)
        self.status_items.clear()
        self.pulse_dot_item = None
        self.cancel_bounds = None

        left_limit = max(130, (slot_layout[0][0] - 14) if slot_layout else 260)
        mode, label_text, fg_color, pill_bg = self._selection_state(target)
        cy = bar_height // 2

        if pill_bg:
            pill_h = 30
            pill_y1 = cy - pill_h // 2
            pill_y2 = cy + pill_h // 2
            pill_x1 = 14
            text_x = pill_x1 + (22 if mode == "targeting" else 10)
            txt = self.canvas.create_text(
                text_x, cy,
                text=label_text,
                fill=fg_color,
                anchor="w",
                font=("Microsoft YaHei UI", 9, "bold"),
            )
            bbox = self.canvas.bbox(txt)
            text_right = bbox[2] if bbox else (text_x + 96)
            pill_x2 = min(left_limit, max(pill_x1 + 116, text_right + 30))

            pill_rect = self.canvas.create_rectangle(
                pill_x1, pill_y1, pill_x2, pill_y2,
                fill=pill_bg, outline=fg_color, width=1,
            )
            self.canvas.tag_lower(pill_rect, txt)
            self.status_items.extend([pill_rect, txt])

            if mode == "targeting":
                dot_color = GOLD if not self.pulse_phase else "#fff0b3"
                dot = self.canvas.create_oval(
                    pill_x1 + 9, cy - 3, pill_x1 + 15, cy + 3,
                    fill=dot_color, outline="",
                )
                self.pulse_dot_item = dot
                self.status_items.append(dot)

            # Clickable cancel button directly on status pill (works even when target left bench!)
            cx_right = pill_x2 - 14
            c_txt = self.canvas.create_text(
                cx_right, cy - 1,
                text="×",
                fill=fg_color,
                font=("Segoe UI", 11, "bold"),
            )
            self.status_items.append(c_txt)
            self.cancel_bounds = (cx_right - 10, pill_y1, pill_x2, pill_y2)
        else:
            txt = self.canvas.create_text(
                16, cy,
                text=label_text,
                fill=fg_color,
                anchor="w",
                width=left_limit - 16,
                font=("Microsoft YaHei UI", 9),
            )
            self.status_items.append(txt)

        self._update_pulse_timer(active=(mode == "targeting" and self.animations_enabled))
        self._update_hover_readout()

    def _update_pulse_timer(self, active: bool) -> None:
        if not active:
            if self.pulse_job is not None:
                self.root.after_cancel(self.pulse_job)
                self.pulse_job = None
            return
        if self.pulse_job is None:
            self.pulse_job = self.root.after(650, self._pulse_tick)

    def _pulse_tick(self) -> None:
        self.pulse_job = None
        if self._closing or not self.bar_visible or self.pulse_dot_item is None:
            return
        self.pulse_phase = not self.pulse_phase
        dot_color = GOLD if not self.pulse_phase else "#fff0b3"
        try:
            self.canvas.itemconfigure(self.pulse_dot_item, fill=dot_color)
        except tk.TclError:
            return
        self.pulse_job = self.root.after(650, self._pulse_tick)

    def _update_hover_readout(self) -> None:
        if self.hover_text_item is None:
            return
        if self.hovered_champion is not None:
            name = self._champion_name(self.hovered_champion)
            self.canvas.itemconfigure(self.hover_text_item, text=name, fill=GOLD)
        else:
            self.canvas.itemconfigure(self.hover_text_item, text="", fill=MUTED)

    def _clear_target(self) -> None:
        self.engine.set_target_champion(None)
        self.cancel_notice_active = True
        if self.session_state is not None:
            self.session_state["target"] = None
        self.last_render_signature = None
        self._render_session()

    def _choose(self, champion_id: int) -> None:
        current_target = (
            self.session_state.get("target") if self.session_state else None
        )
        target = None if current_target == champion_id else champion_id
        self.cancel_notice_active = target is None
        self.engine.set_target_champion(target)
        if self.session_state is not None:
            self.session_state["target"] = target
            self.last_render_signature = None
            self._render_session()
            if target is None and hasattr(self, "feedback"):
                self.feedback.configure(text="已取消目标 · 点击头像重新选择")
            self._animate_click(champion_id)

    def _animate_click(self, champion_id: int, frame: int = 0) -> None:
        items = self.slot_items.get(champion_id)
        if not items or not self.animations_enabled:
            return
        colors = ("#fff4c4", "#ffe19a", "#efd080", GOLD)
        if frame < len(colors):
            self.canvas.itemconfigure(items["bg"], outline=colors[frame])
            self.animation_jobs[champion_id] = self.root.after(
                50, lambda: self._animate_click(champion_id, frame + 1)
            )
        else:
            self.animation_jobs.pop(champion_id, None)
            self._refresh_slot_border(champion_id)

    def _sync_focus(self) -> None:
        if self._closing:
            return
        if self.bar_visible and self.client_hwnd is not None:
            sync_bar_z_order(self.root.winfo_id(), self.client_hwnd)
        self.root.after(100, self._sync_focus)

    def _show_bar(self) -> None:
        if self.bar_visible:
            return
        self._apply_bar_geometry()
        self.bar_visible = True
        if self.root.state() == "withdrawn":
            self.root.deiconify()
            self.root.after_idle(self._apply_borderless_window_style)
        if self.client_hwnd is not None:
            sync_bar_z_order(self.root.winfo_id(), self.client_hwnd)

    def _hide_bar(self) -> None:
        if self.pulse_job is not None:
            self.root.after_cancel(self.pulse_job)
            self.pulse_job = None
        if not self.bar_visible and self.root.state() == "withdrawn":
            return
        self.bar_visible = False
        self.hovered_champion = None
        self.root.withdraw()

    def _update_tray_status(self, level: str, payload: Any) -> None:
        if level == "status":
            phase_label = PHASE_LABELS.get(str(payload), str(payload))
            self.tray.set_status(
                f"● 已连接客户端 · {phase_label}",
                f"LOL Helper · 已连接 ({phase_label})",
            )
        elif level == "offline":
            self.tray.set_status("○ 等待英雄联盟客户端", "LOL Helper · 等待客户端")
        elif level == "permission":
            self.tray.set_status("⚠ 需要管理员权限读取客户端", "LOL Helper · 权限不足")

    def _on_event(self, level: str, payload: Any) -> None:
        self.events.put((level, payload))

    def _drain_events(self) -> None:
        if self._closing:
            return
        try:
            while True:
                level, payload = self.events.get_nowait()
                self.startup_notice.update_status(level, payload)
                self._update_tray_status(level, payload)

                if level == "launch_result" and isinstance(payload, str) and payload:
                    self.startup_notice.set_launch_error(payload)
                elif level == "champions" and isinstance(payload, list):
                    for item in payload:
                        if isinstance(item, dict) and item.get("id") and item.get("name"):
                            self.fallback_names[int(item["id"])] = str(item["name"])
                    if self.bar_visible:
                        self.last_render_signature = None
                        self._render_session()
                elif level == "ddragon" and isinstance(payload, dict):
                    self.summaries = payload
                    self._request_portraits(self._bench())
                    if not self.preload_started:
                        self.preload_started = True
                        self.executor.submit(
                            self.ddragon.preload_portraits
                        ).add_done_callback(self._future_to_event("preload_done"))
                elif level == "preload_done" and isinstance(payload, dict):
                    for cid, path in payload.items():
                        if path:
                            self.portrait_paths[cid] = path
                            self.portrait_failed_at.pop(cid, None)
                    self.asset_batch = ()
                    self.last_render_signature = None
                    self._render_session()
                elif level == "portraits" and isinstance(payload, dict):
                    now = time.monotonic()
                    for cid, entry in payload.items():
                        path_str, raw_bytes = entry
                        if path_str:
                            self.portrait_paths[cid] = path_str
                            self.portrait_failed_at.pop(cid, None)
                        elif raw_bytes:
                            self.portrait_bytes[cid] = raw_bytes
                            self.portrait_failed_at.pop(cid, None)
                        else:
                            self.portrait_failed_at[cid] = now
                    self.asset_batch = ()
                    self.last_render_signature = None
                    self._render_session()
                elif level == "champ_select" and isinstance(payload, dict):
                    payload = dict(payload, target=self.engine.target_champion())
                    new_bench = list(payload.get("bench", []))
                    if not new_bench and self._bench():
                        now = time.monotonic()
                        if self.bench_empty_since is None:
                            self.bench_empty_since = now
                        if now - self.bench_empty_since < TRANSIENT_STATE_GRACE_SECONDS:
                            continue
                    else:
                        self.bench_empty_since = None

                    if payload.get("target") is not None:
                        self.cancel_notice_active = False

                    old_signature = (
                        tuple(self._bench()),
                        self.session_state.get("current") if self.session_state else None,
                        self.session_state.get("target") if self.session_state else None,
                        self.session_state.get("bench_enabled", True) if self.session_state else True,
                    )
                    new_signature = (
                        tuple(new_bench),
                        payload.get("current"),
                        payload.get("target"),
                        payload.get("bench_enabled", True),
                    )
                    self.session_state = payload
                    if old_signature == new_signature and self.last_render_signature is not None:
                        continue
                    self.last_render_signature = None
                    self._request_portraits(self._bench())
                    self._render_session()
                elif level == "target_cleared":
                    self.session_state = None
                    self.bench_empty_since = None
                    self.cancel_notice_active = False
                    self.last_render_signature = None
                    self._hide_bar()
                elif level == "status":
                    self.lol_seen_connected = True
                    self.lol_offline_since = None
                    self.current_phase = str(payload)
                    if self.current_phase != "ChampSelect":
                        self.session_state = None
                        self.bench_empty_since = None
                        self.cancel_notice_active = False
                        self.last_render_signature = None
                    self._render_session()
                elif level in {"offline", "permission"}:
                    self.current_phase = None
                    self.client_rect = None
                    self.client_missing_since = None
                    self.session_state = None
                    self.bench_empty_since = None
                    self.cancel_notice_active = False
                    self.last_render_signature = None
                    self._hide_bar()
                elif level == "asset_error":
                    # Never hide an active overlay just because a background asset fetch failed.
                    self.asset_batch = ()
        except queue.Empty:
            pass
        self.root.after(60, self._drain_events)

    def _close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self.pulse_job is not None:
            self.root.after_cancel(self.pulse_job)
            self.pulse_job = None
        for job in self.animation_jobs.values():
            self.root.after_cancel(job)
        self.animation_jobs.clear()
        self.startup_notice.close()
        self.tray.close()
        self.engine.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def run_app(*, from_lol: bool = False, no_launch_game: bool = False) -> None:
    root = tk.Tk()
    App(root, from_lol=from_lol, no_launch_game=no_launch_game)
    root.mainloop()

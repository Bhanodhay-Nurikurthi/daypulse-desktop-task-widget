"""Frameless, translucent, draggable Windows 11 desktop task-manager widget."""

from __future__ import annotations

import threading
import time
import tkinter as tk
from datetime import date, datetime
from typing import Callable

from .config import (
    APP_NAME,
    APP_TITLE,
    COLORS,
    FONT_DISPLAY,
    FONT_FAMILY,
    format_time_display,
)
from .database import Database
from .google_sync import GoogleSyncEngine, post_apps_script
from .models import PendingTaskItem, Task, UndoRecord
from .notifications import ToastManager
from .scheduler import TaskScheduler, describe_schedule
from .task_dialog import TaskDialog
from .win_utils import (
    DesktopWindowPinner,
    TrayIcon,
    apply_win11_window_style,
    clamp_to_virtual_screen,
    disable_startup,
    enable_startup,
    ensure_app_icon,
    get_work_area,
    is_startup_enabled,
)


class DesktopWidget:
    """Main floating widget window sitting cleanly on the Windows 11 desktop."""

    MIN_WIDTH = 300
    MAX_WIDTH = 460
    MIN_HEIGHT = 200
    MAX_HEIGHT = 780
    TICK_MS = 15_000

    def __init__(
        self,
        db: Database,
        scheduler: TaskScheduler,
        *,
        on_open_manage: Callable[[str], None] | None = None,
    ) -> None:
        self.db = db
        self.scheduler = scheduler
        self.on_open_manage_cb = on_open_manage

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_TITLE)
        self.root.overrideredirect(True)
        self.root.configure(bg=COLORS["bg"])

        try:
            self.root.iconbitmap(str(ensure_app_icon()))
        except Exception:
            pass

        self._toasts = ToastManager(self.root)
        self._pinner = DesktopWindowPinner(self.root)
        self._sync_engine = GoogleSyncEngine(db, scheduler)
        self._sync_in_flight: bool = False
        self._sync_debounce_id: str | None = None
        self._last_sync_attempt_ts: float = 0.0
        self._manage_win = None
        self._tick_after_id: str | None = None
        self._undo_after_id: str | None = None
        self._undo_record: UndoRecord | None = None
        self._last_render_date: date = date.today()
        self._last_overdue_sig: tuple[tuple[int, bool], ...] = ()
        self._visible: bool = True
        self._drag_origin: tuple[int, int, int, int] | None = None
        self._dragging: bool = False

        # Initial sync & rollover
        now = datetime.now()
        self.scheduler.sync_for_date(now.date(), now)

        self._apply_window_preferences()
        self._build_ui()
        self.refresh(check_notifications=False)
        self._position_initial()

        desktop_only = not self.db.get_bool_setting("always_on_top", False)
        target_alpha = max(0.55, min(1.0, self.db.get_float_setting("opacity", 0.90)))
        self.root.attributes("-alpha", 0.0)
        self.root.deiconify()
        apply_win11_window_style(
            self.root,
            toolwindow=True,
            rounded=True,
            dark_titlebar=True,
            border_hex=COLORS["border"],
        )
        self._pinner.apply(desktop_only=desktop_only)
        self.root.attributes("-alpha", target_alpha)

        # Start optional system tray icon for quick hide/restore
        self._tray = TrayIcon(
            tooltip=f"{APP_NAME} — Desktop Tasks",
            on_toggle_widget=lambda: self.root.after(0, self.toggle_visibility),
            on_open_manage=lambda: self.root.after(0, lambda: self.open_manage("tasks")),
            on_add_task=lambda: self.root.after(0, self.open_add_task),
            on_exit=lambda: self.root.after(0, self.quit_app),
        )
        self._tray.start()

        # Keep widget alive 24/7 against accidental Alt+F4; exit cleanly via tray / menu.
        self.root.protocol("WM_DELETE_WINDOW", lambda: None)
        self._schedule_tick()
        # Run a subtle initial notification check, desktop-layer recheck, and optional Google Tasks sync
        self.root.after(2000, self._tick_check)
        self.root.after(3000, lambda: self.trigger_google_sync(force=True))
        self.root.after(5000, self._pinner.ensure_attached)

    # ---- Manage Window Wiring ----

    def set_manage_opener(self, opener: Callable[[str], None]) -> None:
        self.on_open_manage_cb = opener

    def open_manage(self, tab: str = "tasks") -> None:
        if self.on_open_manage_cb:
            self.on_open_manage_cb(tab)

    # ---- Window Preferences & Geometry ----

    def _widget_width(self) -> int:
        raw = self.db.get_int_setting("widget_width", 352)
        return max(self.MIN_WIDTH, min(self.MAX_WIDTH, raw))

    def _apply_window_preferences(self) -> None:
        opacity = max(0.55, min(1.0, self.db.get_float_setting("opacity", 0.90)))
        topmost = self.db.get_bool_setting("always_on_top", False)
        self.root.attributes("-alpha", opacity)
        self.root.attributes("-topmost", topmost)

    def apply_settings(self) -> None:
        """Called by Settings tab when appearance or behavior preferences change."""
        self._apply_window_preferences()
        self._update_pin_button()
        self.refresh(check_notifications=False)
        apply_win11_window_style(
            self.root,
            toolwindow=True,
            rounded=True,
            dark_titlebar=True,
            border_hex=COLORS["border"],
        )
        self._pinner.apply(desktop_only=not self.db.get_bool_setting("always_on_top", False))

    def reset_position(self) -> None:
        left, top, right, bottom = get_work_area()
        w = self._widget_width()
        h = max(self.MIN_HEIGHT, min(self._desired_height(), bottom - top - 40))
        x = right - w - 24
        y = top + 28
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.db.set_setting("widget_x", x)
        self.db.set_setting("widget_y", y)

    def _position_initial(self) -> None:
        w = self._widget_width()
        h = self._desired_height()
        sx = self.db.get_setting("widget_x", "")
        sy = self.db.get_setting("widget_y", "")
        if sx and sy:
            try:
                x, y = int(float(sx)), int(float(sy))
                x, y = clamp_to_virtual_screen(x, y, w, h)
                self.root.geometry(f"{w}x{h}+{x}+{y}")
                return
            except ValueError:
                pass
        self.reset_position()

    def _desired_height(self) -> int:
        self._tasks_inner.update_idletasks()
        self.root.update_idletasks()
        _, top, _, bottom = get_work_area()
        max_h = min(self.MAX_HEIGHT, max(320, bottom - top - 64))
        hdr_h = self._header.winfo_reqheight()
        ftr_h = self._footer.winfo_reqheight()
        undo_h = self._undo_bar.winfo_reqheight() if self._undo_bar.winfo_ismapped() else 0
        list_h = self._tasks_inner.winfo_reqheight()
        total = hdr_h + ftr_h + undo_h + list_h + 24
        return max(self.MIN_HEIGHT, min(max_h, total))

    def _resize_to_content(self) -> None:
        w = self._widget_width()
        h = self._desired_height()
        cur_x = self.root.winfo_x()
        cur_y = self.root.winfo_y()
        cx, cy = clamp_to_virtual_screen(cur_x, cur_y, w, h)
        self.root.geometry(f"{w}x{h}+{cx}+{cy}")

    # ---- UI Build ----

    def _build_ui(self) -> None:
        self._outer = tk.Frame(
            self.root,
            bg=COLORS["bg"],
            highlightthickness=1,
            highlightbackground=COLORS["border"],
        )
        self._outer.pack(fill="both", expand=True)

        # Subtle top status bar (highlighted in amber when Exam Mode is ON)
        self._exam_top_strip = tk.Frame(self._outer, bg=COLORS["bg_header"], height=2)
        self._exam_top_strip.pack(fill="x")

        # Header
        self._header = tk.Frame(
            self._outer,
            bg=COLORS["bg_header"],
            padx=14,
            pady=11,
        )
        self._header.pack(fill="x")

        hdr_top = tk.Frame(self._header, bg=COLORS["bg_header"])
        hdr_top.pack(fill="x")

        left_hdr = tk.Frame(hdr_top, bg=COLORS["bg_header"])
        left_hdr.pack(side="left", fill="x", expand=True)

        self._date_label = tk.Label(
            left_hdr,
            text="",
            bg=COLORS["bg_header"],
            fg=COLORS["text"],
            font=(FONT_DISPLAY, 14, "bold"),
            anchor="w",
        )
        self._date_label.pack(side="left")

        self._count_pill = tk.Label(
            left_hdr,
            text="",
            bg=COLORS["accent_soft"],
            fg=COLORS["accent_text"],
            font=(FONT_FAMILY, 8, "bold"),
            padx=7,
            pady=2,
        )
        self._count_pill.pack(side="left", padx=(8, 0))

        # Header icon controls
        ctrl = tk.Frame(hdr_top, bg=COLORS["bg_header"])
        ctrl.pack(side="right")

        self._add_btn = self._make_icon_btn(ctrl, "+", "Quick add task", self.open_add_task, size=13)
        self._add_btn.pack(side="left", padx=(0, 3))

        self._pin_btn = self._make_icon_btn(ctrl, "▽", "Toggle Always on Top", self.toggle_pin, size=10)
        self._pin_btn.pack(side="left", padx=(0, 3))
        self._update_pin_button()

        self._menu_btn = self._make_icon_btn(ctrl, "⋮", "Widget menu", self._show_context_menu, size=12)
        self._menu_btn.pack(side="left")

        hdr_sub_row = tk.Frame(self._header, bg=COLORS["bg_header"])
        hdr_sub_row.pack(fill="x", pady=(6, 0))

        self._sub_label = tk.Label(
            hdr_sub_row,
            text="",
            bg=COLORS["bg_header"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
            anchor="w",
        )
        self._sub_label.pack(side="left", fill="x", expand=True)

        self._exam_btn = tk.Label(
            hdr_sub_row,
            text="Exam Mode",
            bg=COLORS["bg_button"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 7, "bold"),
            padx=8,
            pady=3,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=COLORS["border"],
        )
        self._exam_btn.pack(side="right", padx=(8, 0))
        self._exam_btn.bind("<Button-1>", lambda _e: self.toggle_exam_mode())
        self._exam_btn.bind("<Enter>", self._on_exam_btn_enter)
        self._exam_btn.bind("<Leave>", lambda _e: self._update_exam_button())
        self._update_exam_button()

        # Subtle hairline divider
        tk.Frame(self._outer, bg=COLORS["border_subtle"], height=1).pack(side="top", fill="x")

        # Pack footer & divider BEFORE expandable body so Manage & Stats is never clipped.
        self._footer = tk.Frame(self._outer, bg=COLORS["bg_header"], padx=12, pady=8)
        self._footer.pack(side="bottom", fill="x")
        self._footer_divider = tk.Frame(self._outer, bg=COLORS["border_subtle"], height=1)
        self._footer_divider.pack(side="bottom", fill="x")

        # Scrollable body
        self._body = tk.Frame(self._outer, bg=COLORS["bg"])
        self._body.pack(side="top", fill="both", expand=True)

        self._canvas = tk.Canvas(
            self._body,
            bg=COLORS["bg"],
            highlightthickness=0,
            bd=0,
        )
        self._canvas.pack(side="left", fill="both", expand=True)

        self._scrollbar = tk.Scrollbar(
            self._body,
            orient="vertical",
            command=self._canvas.yview,
            width=7,
            bg="#3A4256",
            troughcolor=COLORS["bg"],
            activebackground=COLORS["accent"],
            relief="flat",
            bd=0,
        )
        self._canvas.configure(yscrollcommand=self._scrollbar.set)

        self._tasks_inner = tk.Frame(self._canvas, bg=COLORS["bg"], padx=10, pady=10)
        self._canvas_win = self._canvas.create_window(
            (0, 0), window=self._tasks_inner, anchor="nw"
        )

        self._tasks_inner.bind("<Configure>", self._on_inner_configure)
        self._canvas.bind("<Configure>", self._on_canvas_configure)
        self._bind_mousewheel(self._canvas)
        self._bind_mousewheel(self._tasks_inner)

        # Transient undo banner (hidden by default)
        self._undo_bar = tk.Frame(
            self._outer,
            bg="#1F2433",
            padx=12,
            pady=6,
            highlightthickness=1,
            highlightbackground=COLORS["border"],
        )
        self._undo_label = tk.Label(
            self._undo_bar,
            text="",
            bg="#1F2433",
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 8),
            anchor="w",
        )
        self._undo_label.pack(side="left", fill="x", expand=True)
        self._undo_btn = tk.Label(
            self._undo_bar,
            text="Undo",
            bg="#1F2433",
            fg=COLORS["accent_text"],
            font=(FONT_FAMILY, 8, "bold"),
            cursor="hand2",
            padx=6,
        )
        self._undo_btn.pack(side="right")
        self._undo_btn.bind("<Button-1>", lambda _e: self._perform_undo())

        # Footer controls (container packed at bottom before _body)

        self._manage_btn = tk.Label(
            self._footer,
            text="Manage & Stats",
            bg=COLORS["bg_button"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 8, "bold"),
            padx=11,
            pady=5,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=COLORS["border"],
        )
        self._manage_btn.pack(side="left")
        self._manage_btn.bind("<Button-1>", lambda _e: self.open_manage("tasks"))
        self._manage_btn.bind("<Enter>", lambda _e: self._manage_btn.configure(bg=COLORS["bg_button_hover"]))
        self._manage_btn.bind("<Leave>", lambda _e: self._manage_btn.configure(bg=COLORS["bg_button"]))

        self._footer_info = tk.Label(
            self._footer,
            text="Drag header to move",
            bg=COLORS["bg_header"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
        )
        self._footer_info.pack(side="right")

        # Enable smooth dragging from header, labels, and footer background
        for drag_widget in (
            self._exam_top_strip,
            self._header,
            hdr_top,
            hdr_sub_row,
            left_hdr,
            self._date_label,
            self._count_pill,
            self._sub_label,
            self._footer,
            self._footer_info,
        ):
            self._bind_drag(drag_widget)
            drag_widget.bind("<Button-3>", self._show_context_menu_event)

    def _make_icon_btn(
        self, parent, symbol: str, tooltip_text: str, cmd: Callable[[], None], size: int = 11
    ) -> tk.Label:
        btn = tk.Label(
            parent,
            text=symbol,
            bg=COLORS["bg_header"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, size, "bold"),
            width=2,
            pady=2,
            cursor="hand2",
            anchor="center",
        )
        btn.bind("<Button-1>", lambda _e: cmd())
        btn.bind("<Enter>", lambda _e: btn.configure(bg=COLORS["bg_button_hover"], fg=COLORS["text"]))
        btn.bind("<Leave>", lambda _e: self._restore_icon_btn(btn))
        btn._base_fg = COLORS["text_secondary"]  # type: ignore[attr-defined]
        btn._tooltip = tooltip_text  # type: ignore[attr-defined]
        return btn

    def _restore_icon_btn(self, btn: tk.Label) -> None:
        base_fg = getattr(btn, "_base_fg", COLORS["text_secondary"])
        btn.configure(bg=COLORS["bg_header"], fg=base_fg)

    def _update_pin_button(self) -> None:
        topmost = self.db.get_bool_setting("always_on_top", False)
        if topmost:
            self._pin_btn.configure(text="◆", fg=COLORS["accent_text"])
            self._pin_btn._base_fg = COLORS["accent_text"]  # type: ignore[attr-defined]
        else:
            self._pin_btn.configure(text="◇", fg=COLORS["text_secondary"])
            self._pin_btn._base_fg = COLORS["text_secondary"]  # type: ignore[attr-defined]

    def _is_exam_mode(self) -> bool:
        return self.db.get_bool_setting("exam_mode_enabled", False)

    def _update_exam_button(self) -> None:
        if not hasattr(self, "_exam_btn"):
            return
        exam_on = self._is_exam_mode()
        if exam_on:
            self._exam_btn.configure(
                text="Exam Mode: ON",
                bg=COLORS["exam_bg"],
                fg=COLORS["exam"],
                highlightbackground=COLORS["exam_border"],
            )
            self._exam_top_strip.configure(bg=COLORS["exam"])
            self._outer.configure(highlightbackground=COLORS["exam_border"])
        else:
            self._exam_btn.configure(
                text="Exam Mode",
                bg=COLORS["bg_button"],
                fg=COLORS["text_secondary"],
                highlightbackground=COLORS["border"],
            )
            self._exam_top_strip.configure(bg=COLORS["bg_header"])
            self._outer.configure(highlightbackground=COLORS["border"])

    def _on_exam_btn_enter(self, _e=None) -> None:
        if self._is_exam_mode():
            self._exam_btn.configure(bg=COLORS["exam_bg_hover"])
        else:
            self._exam_btn.configure(bg=COLORS["bg_button_hover"], fg=COLORS["text"])

    def toggle_exam_mode(self) -> None:
        new_state = not self._is_exam_mode()
        self.db.set_setting("exam_mode_enabled", new_state)
        self._update_exam_button()
        self.refresh(check_notifications=False)
        self._notify_manage_changed()

    # ---- Drag & Scroll Helpers ----

    def _bind_drag(self, widget: tk.Misc) -> None:
        widget.bind("<ButtonPress-1>", self._start_drag)
        widget.bind("<B1-Motion>", self._on_drag)
        widget.bind("<ButtonRelease-1>", self._end_drag)

    def _start_drag(self, event) -> None:
        self._drag_origin = (
            event.x_root,
            event.y_root,
            self.root.winfo_x(),
            self.root.winfo_y(),
        )
        self._dragging = True

    def _on_drag(self, event) -> None:
        if not self._dragging or self._drag_origin is None:
            return
        ox, oy, wx, wy = self._drag_origin
        nx = wx + (event.x_root - ox)
        ny = wy + (event.y_root - oy)
        self.root.geometry(f"+{nx}+{ny}")

    def _end_drag(self, _event) -> None:
        if not self._dragging:
            return
        self._dragging = False
        self._drag_origin = None
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        cx, cy = clamp_to_virtual_screen(self.root.winfo_x(), self.root.winfo_y(), w, h)
        self.root.geometry(f"+{cx}+{cy}")
        self.db.set_setting("widget_x", cx)
        self.db.set_setting("widget_y", cy)

    def _on_inner_configure(self, _event=None) -> None:
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        req_h = self._tasks_inner.winfo_reqheight()
        vis_h = self._canvas.winfo_height()
        if vis_h > 10 and req_h > vis_h + 2:
            if not self._scrollbar.winfo_ismapped():
                self._scrollbar.pack(side="right", fill="y", pady=6, padx=(0, 2))
        else:
            if self._scrollbar.winfo_ismapped():
                self._scrollbar.pack_forget()

    def _on_canvas_configure(self, event) -> None:
        self._canvas.itemconfigure(self._canvas_win, width=event.width)

    def _bind_mousewheel(self, widget: tk.Misc) -> None:
        widget.bind("<MouseWheel>", self._on_mousewheel)

    def _on_mousewheel(self, event) -> None:
        if self._tasks_inner.winfo_reqheight() > self._canvas.winfo_height():
            self._canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    # ---- Rendering ----

    def refresh(self, *, check_notifications: bool = False) -> None:
        """Re-render header date, subtitle, Exam Mode state, and active task cards."""
        now = datetime.now()
        today = now.date()
        self._last_render_date = today

        exam_on = self._is_exam_mode()
        self._update_exam_button()

        all_items = self.scheduler.get_pending_items(now=now, exam_mode_only=False)
        items = [it for it in all_items if (not exam_on or it.exam_mode_exception)]
        hidden_count = len(all_items) - len(items)

        time_fmt = self.db.get_setting("time_format", "12h")
        highlight_overdue = self.db.get_bool_setting("highlight_overdue", True)

        self._date_label.configure(text=today.strftime("%a, %b %d"))
        pending_count = len(items)
        postponed_count = sum(1 for it in items if it.is_postponed)
        overdue_count = sum(1 for it in items if it.is_overdue and highlight_overdue)

        if exam_on and pending_count == 0:
            self._count_pill.configure(
                text="0 exam",
                bg=COLORS["exam_bg"],
                fg=COLORS["exam"],
            )
        elif exam_on:
            self._count_pill.configure(
                text=f"{pending_count} exam",
                bg=COLORS["exam_bg"],
                fg=COLORS["exam"],
            )
        else:
            self._count_pill.configure(
                text=f"{pending_count} left" if pending_count > 0 else "Clear",
                bg=COLORS["accent_soft"] if pending_count > 0 else COLORS["done_bg"],
                fg=COLORS["accent_text"] if pending_count > 0 else COLORS["done"],
            )

        sub_parts = [today.strftime("%Y")]
        if postponed_count > 0:
            sub_parts.append(f"{postponed_count} postponed")
        if overdue_count > 0:
            sub_parts.append(f"{overdue_count} overdue")
        if exam_on and hidden_count > 0:
            sub_parts.append(f"{hidden_count} hidden")
        elif not exam_on:
            mode_lbl = "Pinned" if self.db.get_bool_setting("always_on_top", False) else "Desktop"
            sub_parts.append(mode_lbl)
        self._sub_label.configure(text=" · ".join(sub_parts))

        self._last_overdue_sig = tuple((it.task_id, it.is_overdue) for it in items)

        # Clear list container
        for child in self._tasks_inner.winfo_children():
            child.destroy()

        if not items:
            self._render_empty_state(exam_on=exam_on, hidden_count=hidden_count)
        else:
            for item in items:
                self._render_task_card(item, time_fmt, highlight_overdue)

        # Sync footer summary
        summary = self.scheduler.get_analytics(today=today)
        if summary.total_done + summary.total_dismissed > 0:
            self._footer_info.configure(text=f"{summary.completion_rate:.0f}% completion")
        else:
            self._footer_info.configure(text="Drag header to move")

        self.root.after_idle(self._resize_to_content)
        self.root.after_idle(self._on_inner_configure)

        if check_notifications:
            self._check_due_notifications(now)
        self._maybe_auto_sync()

    # ---- Google Tasks Two-Way Sync (Background Thread) ----

    def _notify_sync_status(self, state: str, message: str) -> None:
        if self._manage_win is not None:
            try:
                if self._manage_win.winfo_exists() and hasattr(self._manage_win, "update_google_sync_status"):
                    self._manage_win.update_google_sync_status(state, message)
            except tk.TclError:
                pass

    def _maybe_auto_sync(self) -> None:
        if not self._sync_engine.is_enabled() or self._sync_in_flight:
            return
        interval = max(30, self.db.get_int_setting("google_sync_interval", 60))
        if (time.monotonic() - self._last_sync_attempt_ts) >= interval:
            self.trigger_google_sync(force=True)

    def schedule_google_sync(self, delay_ms: int = 1200) -> None:
        if not self._sync_engine.is_enabled():
            return
        if self._sync_debounce_id is not None:
            try:
                self.root.after_cancel(self._sync_debounce_id)
            except tk.TclError:
                pass
        self._sync_debounce_id = self.root.after(delay_ms, self._run_debounced_sync)

    def _run_debounced_sync(self) -> None:
        self._sync_debounce_id = None
        self.trigger_google_sync(force=True)

    def trigger_google_sync(self, *, force: bool = False) -> None:
        if self._sync_in_flight:
            return
        if not self._sync_engine.is_enabled():
            if force:
                self._notify_sync_status("off", "Sync is disabled or missing URL / secret key.")
            return

        prepared = self._sync_engine.prepare_sync(now=datetime.now())
        if prepared is None:
            return

        self._sync_in_flight = True
        self._last_sync_attempt_ts = time.monotonic()
        self._notify_sync_status("syncing", "Syncing with Google Tasks…")

        def _worker() -> None:
            try:
                resp = post_apps_script(prepared.url, prepared.payload, timeout=20.0)
                self.root.after(0, lambda: self._on_google_sync_ok(prepared, resp))
            except Exception as exc:
                err_text = str(exc)
                self.root.after(0, lambda: self._on_google_sync_err(err_text))

        threading.Thread(target=_worker, name="DayPulseGoogleSync", daemon=True).start()

    def _on_google_sync_ok(self, prepared, response: dict) -> None:
        self._sync_in_flight = False
        try:
            result = self._sync_engine.apply_sync_response(prepared, response, now=datetime.now())
            self._notify_sync_status("ok" if result.ok else "error", result.message)
            if result.changed:
                self.refresh(check_notifications=False)
                self._notify_manage_changed()
        except Exception as exc:
            self._sync_engine.record_error(str(exc))
            self._notify_sync_status("error", f"Error: {exc}")

    def _on_google_sync_err(self, error_text: str) -> None:
        self._sync_in_flight = False
        self._sync_engine.record_error(error_text)
        self._notify_sync_status("error", self.db.get_setting("google_last_status", f"Error: {error_text}"))

    def _render_empty_state(self, *, exam_on: bool = False, hidden_count: int = 0) -> None:
        all_tasks = self.db.list_tasks(include_inactive=True)
        card = tk.Frame(
            self._tasks_inner,
            bg=COLORS["bg_card"],
            padx=16,
            pady=20,
            highlightthickness=1,
            highlightbackground=COLORS["exam_border"] if exam_on else COLORS["border_subtle"],
        )
        card.pack(fill="x", pady=4)
        self._bind_drag(card)

        if exam_on:
            title = "Exam Mode is active"
            if hidden_count > 0:
                noun = "task is" if hidden_count == 1 else "tasks are"
                msg = (
                    f"No Exceptional Exam Mode tasks due right now. "
                    f"{hidden_count} regular {noun} queued and will return when Exam Mode is OFF."
                )
            else:
                msg = "No Exceptional Exam Mode tasks are due right now."
        else:
            title = "All caught up for today" if all_tasks else "No tasks scheduled yet"
            msg = (
                "Completed and dismissed tasks are logged in Manage & Stats."
                if all_tasks
                else "Add your daily habits, weekly routines, or one-time reminders."
            )
        lbl_t = tk.Label(
            card,
            text=title,
            bg=COLORS["bg_card"],
            fg=COLORS["exam"] if exam_on else COLORS["text"],
            font=(FONT_FAMILY, 10, "bold"),
        )
        lbl_t.pack(pady=(0, 4))
        self._bind_drag(lbl_t)

        lbl_m = tk.Label(
            card,
            text=msg,
            bg=COLORS["bg_card"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
            wraplength=260,
            justify="center",
        )
        lbl_m.pack(pady=(0, 12))
        self._bind_drag(lbl_m)

        btn_row = tk.Frame(card, bg=COLORS["bg_card"])
        btn_row.pack()

        if exam_on:
            exit_exam = tk.Label(
                btn_row,
                text="Turn off Exam Mode",
                bg=COLORS["exam_bg"],
                fg=COLORS["exam"],
                font=(FONT_FAMILY, 8, "bold"),
                padx=12,
                pady=6,
                cursor="hand2",
                highlightthickness=1,
                highlightbackground=COLORS["exam_border"],
            )
            exit_exam.pack(side="left", padx=(0, 6))
            exit_exam.bind("<Button-1>", lambda _e: self.toggle_exam_mode())
            exit_exam.bind("<Enter>", lambda _e: exit_exam.configure(bg=COLORS["exam_bg_hover"]))
            exit_exam.bind("<Leave>", lambda _e: exit_exam.configure(bg=COLORS["exam_bg"]))

        add_cta = tk.Label(
            btn_row,
            text="+ Add Task",
            bg=COLORS["accent"],
            fg="#FFFFFF",
            font=(FONT_FAMILY, 8, "bold"),
            padx=12,
            pady=6,
            cursor="hand2",
        )
        add_cta.pack(side="left", padx=(0, 6 if (not all_tasks and not exam_on) else 0))
        add_cta.bind("<Button-1>", lambda _e: self.open_add_task())
        add_cta.bind("<Enter>", lambda _e: add_cta.configure(bg=COLORS["accent_hover"]))
        add_cta.bind("<Leave>", lambda _e: add_cta.configure(bg=COLORS["accent"]))

        if not all_tasks and not exam_on:
            sample_cta = tk.Label(
                btn_row,
                text="Load samples",
                bg=COLORS["bg_button"],
                fg=COLORS["text_secondary"],
                font=(FONT_FAMILY, 8, "bold"),
                padx=10,
                pady=6,
                cursor="hand2",
            )
            sample_cta.pack(side="left")
            sample_cta.bind("<Button-1>", lambda _e: self.load_samples())
            sample_cta.bind("<Enter>", lambda _e: sample_cta.configure(bg=COLORS["bg_button_hover"]))
            sample_cta.bind("<Leave>", lambda _e: sample_cta.configure(bg=COLORS["bg_button"]))

    def _render_task_card(
        self, item: PendingTaskItem, time_fmt: str, highlight_overdue: bool
    ) -> None:
        is_overdue_hl = bool(highlight_overdue and item.is_overdue)
        card_bg = COLORS["bg_card_overdue"] if is_overdue_hl else COLORS["bg_card"]
        hover_bg = COLORS["bg_card_overdue_hover"] if is_overdue_hl else COLORS["bg_card_hover"]
        border_col = COLORS["border_overdue"] if is_overdue_hl else COLORS["border_subtle"]

        if is_overdue_hl:
            accent_col = COLORS["overdue_bar"]
        elif item.is_postponed:
            accent_col = COLORS["postponed"]
        elif item.scheduled_time:
            accent_col = COLORS["accent"]
        else:
            accent_col = COLORS["border"]

        card = tk.Frame(
            self._tasks_inner,
            bg=card_bg,
            highlightthickness=1,
            highlightbackground=border_col,
        )
        card.pack(fill="x", pady=(0, 8))

        bar = tk.Frame(card, bg=accent_col, width=3)
        bar.pack(side="left", fill="y")

        content = tk.Frame(card, bg=card_bg, padx=11, pady=9)
        content.pack(side="left", fill="both", expand=True)

        # Row 1: Title + optional time pill
        top_row = tk.Frame(content, bg=card_bg)
        top_row.pack(fill="x")

        wrap_w = max(160, self._widget_width() - (128 if item.scheduled_time else 64))
        title_lbl = tk.Label(
            top_row,
            text=item.title,
            bg=card_bg,
            fg=COLORS["text"],
            font=(FONT_FAMILY, 10, "bold"),
            anchor="w",
            justify="left",
            wraplength=wrap_w,
        )
        title_lbl.pack(side="left", fill="x", expand=True, anchor="w")

        time_pill: tk.Label | None = None
        if item.scheduled_time:
            t_display = format_time_display(item.scheduled_time, time_fmt)
            t_bg = COLORS["overdue_bg"] if is_overdue_hl else COLORS["time_bg"]
            t_fg = COLORS["overdue"] if is_overdue_hl else COLORS["time"]
            time_pill = tk.Label(
                top_row,
                text=t_display,
                bg=t_bg,
                fg=t_fg,
                font=(FONT_FAMILY, 8, "bold"),
                padx=6,
                pady=2,
            )
            time_pill.pack(side="right", anchor="n", padx=(8, 0))

        # Row 2: Postponed badge, overdue badge, recurrence label
        meta_row = tk.Frame(content, bg=card_bg)
        meta_row.pack(fill="x", pady=(4, 7))

        meta_widgets: list[tk.Misc] = [card, content, top_row, title_lbl, meta_row]

        if item.is_postponed:
            p_badge = tk.Label(
                meta_row,
                text=f"Postponed from {item.original_due_date}",
                bg=COLORS["postponed_bg"],
                fg=COLORS["postponed"],
                font=(FONT_FAMILY, 7, "bold"),
                padx=6,
                pady=2,
                highlightthickness=1,
                highlightbackground=COLORS["postponed_border"],
            )
            p_badge.pack(side="left", padx=(0, 6))
            meta_widgets.append(p_badge)
        elif is_overdue_hl:
            o_badge = tk.Label(
                meta_row,
                text="Time passed",
                bg=COLORS["overdue_bg"],
                fg=COLORS["overdue"],
                font=(FONT_FAMILY, 7, "bold"),
                padx=6,
                pady=2,
            )
            o_badge.pack(side="left", padx=(0, 6))
            meta_widgets.append(o_badge)

        if item.exam_mode_exception:
            e_badge = tk.Label(
                meta_row,
                text="Exam",
                bg=COLORS["exam_bg"],
                fg=COLORS["exam"],
                font=(FONT_FAMILY, 7, "bold"),
                padx=5,
                pady=2,
                highlightthickness=1,
                highlightbackground=COLORS["exam_border"],
            )
            e_badge.pack(side="left", padx=(0, 6))
            meta_widgets.append(e_badge)

        temp_task = Task(
            id=item.task_id,
            title=item.title,
            recurrence_type=item.recurrence_type,
            weekly_days=item.weekly_days,
            yearly_month=item.yearly_month,
            yearly_day=item.yearly_day,
            one_time_date=item.one_time_date,
            scheduled_time=item.scheduled_time,
        )
        rec_lbl = tk.Label(
            meta_row,
            text=describe_schedule(temp_task),
            bg=card_bg,
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
        )
        rec_lbl.pack(side="left")
        meta_widgets.append(rec_lbl)

        # Row 3: Two explicit action buttons (Done & Dismiss)
        btn_row = tk.Frame(content, bg=card_bg)
        btn_row.pack(fill="x")
        meta_widgets.append(btn_row)

        done_btn = tk.Label(
            btn_row,
            text="✓ Done",
            bg=COLORS["done_bg"],
            fg=COLORS["done"],
            font=(FONT_FAMILY, 8, "bold"),
            pady=5,
            cursor="hand2",
            anchor="center",
            highlightthickness=1,
            highlightbackground=COLORS["done_border"],
        )
        done_btn.pack(side="left", fill="x", expand=True, padx=(0, 4))
        done_btn.bind("<Button-1>", lambda _e, tid=item.task_id: self._resolve_task(tid, "done"))
        done_btn.bind("<Enter>", lambda _e: done_btn.configure(bg=COLORS["done_bg_hover"]))
        done_btn.bind("<Leave>", lambda _e: done_btn.configure(bg=COLORS["done_bg"]))

        dismiss_btn = tk.Label(
            btn_row,
            text="× Dismiss",
            bg=COLORS["dismiss_bg"],
            fg=COLORS["dismiss"],
            font=(FONT_FAMILY, 8, "bold"),
            pady=5,
            cursor="hand2",
            anchor="center",
            highlightthickness=1,
            highlightbackground=COLORS["dismiss_border"],
        )
        dismiss_btn.pack(side="left", fill="x", expand=True, padx=(4, 0))
        dismiss_btn.bind("<Button-1>", lambda _e, tid=item.task_id: self._resolve_task(tid, "dismissed"))
        dismiss_btn.bind("<Enter>", lambda _e: dismiss_btn.configure(bg=COLORS["dismiss_bg_hover"]))
        dismiss_btn.bind("<Leave>", lambda _e: dismiss_btn.configure(bg=COLORS["dismiss_bg"]))

        # Hover background shading & right-click menu
        bg_targets = [card, content, top_row, title_lbl, meta_row, rec_lbl, btn_row]

        def _on_enter(_e) -> None:
            for w in bg_targets:
                w.configure(bg=hover_bg)

        def _on_leave(_e) -> None:
            for w in bg_targets:
                w.configure(bg=card_bg)

        for w in meta_widgets:
            self._bind_mousewheel(w)
            w.bind("<Enter>", _on_enter)
            w.bind("<Leave>", _on_leave)
            w.bind("<Button-3>", lambda e, it=item: self._show_task_menu(e, it))
        if time_pill is not None:
            self._bind_mousewheel(time_pill)
            time_pill.bind("<Button-3>", lambda e, it=item: self._show_task_menu(e, it))
        self._bind_mousewheel(done_btn)
        self._bind_mousewheel(dismiss_btn)

    # ---- Task Actions & Undo ----

    def _resolve_task(self, task_id: int, status: str) -> None:
        record = self.scheduler.resolve_task(task_id, status, now=datetime.now())
        if record is None:
            return
        self._show_undo_banner(record)
        self.refresh(check_notifications=False)
        self._notify_manage_changed()
        # Delay slightly beyond Undo window so accidental clicks can cancel locally before pushing.
        self.schedule_google_sync(delay_ms=5000)

    def _show_undo_banner(self, record: UndoRecord) -> None:
        self._undo_record = record
        verb = "Done" if record.status == "done" else "Dismissed"
        short_title = record.title if len(record.title) <= 24 else record.title[:22] + "…"
        self._undo_label.configure(text=f"{verb}: {short_title}")
        if not self._undo_bar.winfo_ismapped():
            self._undo_bar.pack(side="bottom", fill="x", before=self._body)
            self.root.after_idle(self._resize_to_content)
        if self._undo_after_id:
            try:
                self.root.after_cancel(self._undo_after_id)
            except tk.TclError:
                pass
        self._undo_after_id = self.root.after(4500, self._hide_undo_banner)

    def _hide_undo_banner(self) -> None:
        self._undo_record = None
        self._undo_after_id = None
        if self._undo_bar.winfo_ismapped():
            self._undo_bar.pack_forget()
            self.root.after_idle(self._resize_to_content)

    def _perform_undo(self) -> None:
        if self._undo_record is None:
            return
        rec = self._undo_record
        self._hide_undo_banner()
        if self.scheduler.undo_resolution(rec):
            self.refresh(check_notifications=False)
            self._notify_manage_changed()
            self.schedule_google_sync(delay_ms=1500)

    def _notify_manage_changed(self) -> None:
        if self._manage_win is not None:
            try:
                if self._manage_win.winfo_exists():
                    self._manage_win.refresh_all()
            except tk.TclError:
                pass

    def bind_manage_window(self, win) -> None:
        self._manage_win = win

    # ---- Dialogs & Menus ----

    def open_add_task(self) -> None:
        self.show_widget()
        time_fmt = self.db.get_setting("time_format", "12h")

        def _on_save(new_task: Task) -> None:
            now = datetime.now()
            created = self.db.create_task(new_task, now=now)
            if created.id is not None:
                self.scheduler.sync_single_task(created.id, now.date(), now)
            self.refresh(check_notifications=False)
            self._notify_manage_changed()
            self.schedule_google_sync(delay_ms=1200)

        TaskDialog(self.root, time_format=time_fmt, on_save=_on_save)

    def open_edit_task(self, task_id: int) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        time_fmt = self.db.get_setting("time_format", "12h")

        def _on_save(updated: Task) -> None:
            now = datetime.now()
            saved = self.db.update_task(updated, now=now)
            if saved.id is not None:
                self.scheduler.sync_single_task(saved.id, now.date(), now)
            self.refresh(check_notifications=False)
            self._notify_manage_changed()
            self.schedule_google_sync(delay_ms=1200)

        TaskDialog(self.root, task=task, time_format=time_fmt, on_save=_on_save)

    def load_samples(self) -> None:
        now = datetime.now()
        self.db.seed_sample_tasks(today=now.date())
        self.scheduler.sync_for_date(now.date(), now)
        self.refresh(check_notifications=False)
        self._notify_manage_changed()
        self.schedule_google_sync(delay_ms=1500)

    def toggle_pin(self) -> None:
        cur = self.db.get_bool_setting("always_on_top", False)
        self.db.set_setting("always_on_top", not cur)
        self.apply_settings()
        self._notify_manage_changed()

    def toggle_visibility(self) -> None:
        if self._visible:
            self.hide_widget()
        else:
            self.show_widget()

    def hide_widget(self) -> None:
        self._visible = False
        self.root.withdraw()

    def show_widget(self) -> None:
        self._visible = True
        self.root.deiconify()
        apply_win11_window_style(
            self.root,
            toolwindow=True,
            rounded=True,
            dark_titlebar=True,
            border_hex=COLORS["border"],
        )
        desktop_only = not self.db.get_bool_setting("always_on_top", False)
        self._pinner.apply(desktop_only=desktop_only)
        if not desktop_only:
            self.root.lift()

    def _toggle_startup_from_menu(self) -> None:
        if is_startup_enabled():
            disable_startup()
        else:
            enable_startup()
        self._notify_manage_changed()

    def _build_dark_menu(self) -> tk.Menu:
        return tk.Menu(
            self.root,
            tearoff=0,
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            activebackground=COLORS["accent"],
            activeforeground="#FFFFFF",
            bd=1,
            relief="flat",
            font=(FONT_FAMILY, 9),
        )

    def _show_context_menu(self) -> None:
        x = self._menu_btn.winfo_rootx() - 120
        y = self._menu_btn.winfo_rooty() + self._menu_btn.winfo_height() + 4
        self._popup_widget_menu(x, y)

    def _show_context_menu_event(self, event) -> None:
        self._popup_widget_menu(event.x_root, event.y_root)

    def _popup_widget_menu(self, x: int, y: int) -> None:
        menu = self._build_dark_menu()
        menu.add_command(label="New Task...", command=self.open_add_task)
        menu.add_command(label="Manage && Stats...", command=lambda: self.open_manage("tasks"))
        menu.add_command(label="Performance Analytics", command=lambda: self.open_manage("performance"))
        menu.add_separator()

        topmost = self.db.get_bool_setting("always_on_top", False)
        menu.add_command(
            label="Turn Off Exam Mode" if self._is_exam_mode() else "Turn On Exam Mode",
            command=self.toggle_exam_mode,
        )
        menu.add_command(
            label="Switch to Keep on Desktop" if topmost else "Pin Always on Top",
            command=self.toggle_pin,
        )
        startup_on = is_startup_enabled()
        menu.add_command(
            label="Disable Launch on Startup" if startup_on else "Launch on Windows Startup",
            command=self._toggle_startup_from_menu,
        )
        menu.add_command(label="Reset Position", command=self.reset_position)
        menu.add_command(label="Refresh Now", command=lambda: self._tick_check(force_refresh=True))
        if self._sync_engine.is_enabled():
            menu.add_command(
                label="Sync Google Tasks Now",
                command=lambda: self.trigger_google_sync(force=True),
            )
        menu.add_separator()
        menu.add_command(label="Hide to System Tray", command=self.hide_widget)
        menu.add_command(label="Exit DayPulse", command=self.quit_app)
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _show_task_menu(self, event, item: PendingTaskItem) -> None:
        menu = self._build_dark_menu()
        menu.add_command(
            label="Mark Done", command=lambda: self._resolve_task(item.task_id, "done")
        )
        menu.add_command(
            label="Dismiss", command=lambda: self._resolve_task(item.task_id, "dismissed")
        )
        menu.add_separator()
        menu.add_command(label="Edit Task...", command=lambda: self.open_edit_task(item.task_id))
        menu.add_command(label="Pause Task", command=lambda: self._pause_task(item.task_id))
        menu.add_command(label="Delete Task", command=lambda: self._delete_task(item.task_id))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _pause_task(self, task_id: int) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        task.is_active = False
        self.db.update_task(task)
        self.scheduler.sync_single_task(task_id)
        self.refresh(check_notifications=False)
        self._notify_manage_changed()

    def _delete_task(self, task_id: int) -> None:
        self.db.delete_task(task_id)
        self.refresh(check_notifications=False)
        self._notify_manage_changed()
        self.schedule_google_sync(delay_ms=1200)

    # ---- Timers, Rollover, Notifications ----

    def _schedule_tick(self) -> None:
        self._tick_after_id = self.root.after(self.TICK_MS, self._on_tick)

    def _on_tick(self) -> None:
        self._tick_check()
        self._schedule_tick()

    def _tick_check(self, *, force_refresh: bool = False) -> None:
        self._pinner.ensure_attached()
        now = datetime.now()
        today = now.date()
        rolled_or_added = self.scheduler.sync_for_date(today, now)
        exam_on = self._is_exam_mode()
        items = self.scheduler.get_pending_items(now=now, exam_mode_only=exam_on)
        new_sig = tuple((it.task_id, it.is_overdue) for it in items)

        if (
            force_refresh
            or rolled_or_added > 0
            or today != self._last_render_date
            or new_sig != self._last_overdue_sig
        ):
            self.refresh(check_notifications=False)
            self._notify_manage_changed()

        self._check_due_notifications(now)
        self._maybe_auto_sync()

    # ---- Google Tasks Two-Way Sync (Background Thread) ----

    def _notify_sync_status(self, state: str, message: str) -> None:
        if self._manage_win is not None:
            try:
                if self._manage_win.winfo_exists() and hasattr(self._manage_win, "update_google_sync_status"):
                    self._manage_win.update_google_sync_status(state, message)
            except tk.TclError:
                pass

    def _maybe_auto_sync(self) -> None:
        if not self._sync_engine.is_enabled() or self._sync_in_flight:
            return
        interval = max(30, self.db.get_int_setting("google_sync_interval", 60))
        if (time.monotonic() - self._last_sync_attempt_ts) >= interval:
            self.trigger_google_sync(force=True)

    def schedule_google_sync(self, delay_ms: int = 1200) -> None:
        if not self._sync_engine.is_enabled():
            return
        if self._sync_debounce_id is not None:
            try:
                self.root.after_cancel(self._sync_debounce_id)
            except tk.TclError:
                pass
        self._sync_debounce_id = self.root.after(delay_ms, self._run_debounced_sync)

    def _run_debounced_sync(self) -> None:
        self._sync_debounce_id = None
        self.trigger_google_sync(force=True)

    def trigger_google_sync(self, *, force: bool = False) -> None:
        if self._sync_in_flight:
            return
        if not self._sync_engine.is_enabled():
            if force:
                self._notify_sync_status("off", "Sync is disabled or missing URL / secret key.")
            return

        prepared = self._sync_engine.prepare_sync(now=datetime.now())
        if prepared is None:
            return

        self._sync_in_flight = True
        self._last_sync_attempt_ts = time.monotonic()
        self._notify_sync_status("syncing", "Syncing with Google Tasks…")

        def _worker() -> None:
            try:
                resp = post_apps_script(prepared.url, prepared.payload, timeout=20.0)
                self.root.after(0, lambda: self._on_google_sync_ok(prepared, resp))
            except Exception as exc:
                err_text = str(exc)
                self.root.after(0, lambda: self._on_google_sync_err(err_text))

        threading.Thread(target=_worker, name="DayPulseGoogleSync", daemon=True).start()

    def _on_google_sync_ok(self, prepared, response: dict) -> None:
        self._sync_in_flight = False
        try:
            result = self._sync_engine.apply_sync_response(prepared, response, now=datetime.now())
            self._notify_sync_status("ok" if result.ok else "error", result.message)
            if result.changed:
                self.refresh(check_notifications=False)
                self._notify_manage_changed()
        except Exception as exc:
            self._sync_engine.record_error(str(exc))
            self._notify_sync_status("error", f"Error: {exc}")

    def _on_google_sync_err(self, error_text: str) -> None:
        self._sync_in_flight = False
        self._sync_engine.record_error(error_text)
        self._notify_sync_status("error", self.db.get_setting("google_last_status", f"Error: {error_text}"))

    def _check_due_notifications(self, now: datetime) -> None:
        if not self.db.get_bool_setting("notify_enabled", True):
            return
        exam_on = self._is_exam_mode()
        due_items = self.scheduler.get_due_notifications(now=now, exam_mode_only=exam_on)
        if not due_items:
            return
        time_fmt = self.db.get_setting("time_format", "12h")
        play_sound = self.db.get_bool_setting("notify_sound", False)

        for item in due_items:
            self.scheduler.mark_notified(item.task_id, now.date())
            t_str = format_time_display(item.scheduled_time, time_fmt)
            subtitle = f"Scheduled for {t_str}"
            if item.is_postponed:
                subtitle += f" · Postponed from {item.original_due_date}"
            tid = item.task_id
            self._toasts.show_toast(
                title=item.title,
                subtitle=subtitle,
                play_sound=play_sound,
                on_done=lambda i=tid: self._resolve_task(i, "done"),
                on_dismiss=lambda i=tid: self._resolve_task(i, "dismissed"),
                on_open=self.show_widget,
            )

    def test_notification(self) -> None:
        play_sound = self.db.get_bool_setting("notify_sound", False)
        now_t = format_time_display(datetime.now().strftime("%H:%M"), self.db.get_setting("time_format", "12h"))
        self._toasts.show_toast(
            title="DayPulse notification test",
            subtitle=f"Scheduled reminder preview ({now_t})",
            play_sound=play_sound,
            on_open=self.show_widget,
        )

    # ---- App Loop & Exit ----

    def run(self) -> None:
        self.root.mainloop()

    def quit_app(self) -> None:
        if self._tick_after_id:
            try:
                self.root.after_cancel(self._tick_after_id)
            except tk.TclError:
                pass
        if self._undo_after_id:
            try:
                self.root.after_cancel(self._undo_after_id)
            except tk.TclError:
                pass
        if self._sync_debounce_id:
            try:
                self.root.after_cancel(self._sync_debounce_id)
            except tk.TclError:
                pass
        self._toasts.close_all()
        self._tray.stop()
        self._pinner.uninstall()
        try:
            self.db.set_setting("widget_x", self.root.winfo_x())
            self.db.set_setting("widget_y", self.root.winfo_y())
        except tk.TclError:
            pass
        self.db.close()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

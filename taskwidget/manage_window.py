"""Separate 'Manage & Stats' window with Tasks CRUD, Performance Analytics, and Settings."""

from __future__ import annotations

import csv
import threading
import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING

from .charts import HabitDotStrip, TrendBarChart
from .config import (
    APPS_SCRIPT_PATH,
    COLORS,
    DATA_DIR,
    DB_PATH,
    FONT_DISPLAY,
    FONT_FAMILY,
    format_time_display,
)
from .database import Database
from .google_sync import test_connection
from .models import Task
from .scheduler import TaskScheduler, describe_schedule, next_due_date
from .task_dialog import TaskDialog
from .win_utils import (
    apply_win11_window_style,
    detach_standalone_window,
    disable_startup,
    enable_startup,
    ensure_app_icon,
    get_startup_dir,
    get_startup_shortcut_path,
    is_startup_enabled,
    open_folder,
)

if TYPE_CHECKING:
    from .widget_window import DesktopWidget


class ManageWindow(tk.Toplevel):
    """Comprehensive Task Manager, Performance Analytics, and Settings window."""

    def __init__(
        self,
        widget: DesktopWidget,
        db: Database,
        scheduler: TaskScheduler,
        initial_tab: str = "tasks",
    ) -> None:
        super().__init__(widget.root)
        self.withdraw()
        self.widget = widget
        self.db = db
        self.scheduler = scheduler

        self.title("DayPulse — Manage & Stats")
        self.configure(bg=COLORS["bg"])
        self.minsize(820, 560)

        try:
            self.iconbitmap(str(ensure_app_icon()))
        except Exception:
            pass

        self._active_tab = initial_tab if initial_tab in ("tasks", "performance", "settings") else "tasks"
        self._task_filter = "all"
        self._trend_mode = "daily"
        self._history_task_map: dict[str, int | None] = {"All tasks": None}
        self._selected_task_id: int | None = None

        self._search_var = tk.StringVar()
        self._hist_search_var = tk.StringVar()
        self._hist_task_var = tk.StringVar(value="All tasks")
        self._hist_status_var = tk.StringVar(value="All")

        self._opacity_var = tk.DoubleVar(value=self.db.get_float_setting("opacity", 0.90))
        self._width_var = tk.IntVar(value=self.db.get_int_setting("widget_width", 352))
        self._time_fmt_var = tk.StringVar(value=self.db.get_setting("time_format", "12h"))
        self._topmost_var = tk.BooleanVar(value=self.db.get_bool_setting("always_on_top", False))
        self._overdue_var = tk.BooleanVar(value=self.db.get_bool_setting("highlight_overdue", True))
        self._notify_var = tk.BooleanVar(value=self.db.get_bool_setting("notify_enabled", True))
        self._sound_var = tk.BooleanVar(value=self.db.get_bool_setting("notify_sound", False))

        self._gs_enabled_var = tk.BooleanVar(value=self.db.get_bool_setting("google_sync_enabled", False))
        self._gs_url_var = tk.StringVar(value=self.db.get_setting("google_script_url", ""))
        self._gs_key_var = tk.StringVar(value=self.db.get_setting("google_api_key", ""))
        self._gs_list_var = tk.StringVar(value=self.db.get_setting("google_list_name", "My Tasks"))
        self._gs_interval_var = tk.StringVar(value=f"{self.db.get_int_setting('google_sync_interval', 60)}s")
        self._gs_dismiss_map = {
            "Keep in Google Tasks": "keep",
            "Delete from Google Tasks": "delete",
            "Mark completed in Google Tasks": "complete",
        }
        self._gs_dismiss_rev = {v: k for k, v in self._gs_dismiss_map.items()}
        cur_dis = self.db.get_setting("google_dismiss_behavior", "delete")
        self._gs_dismiss_var = tk.StringVar(value=self._gs_dismiss_rev.get(cur_dis, "Delete from Google Tasks"))
        self._gs_show_key = False

        self._configure_ttk_styles()
        self._build_shell()
        self.switch_tab(self._active_tab)

        # Center on screen
        w, h = 980, 680
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = max(24, (sw - w) // 2)
        y = max(24, (sh - h) // 2 - 20)
        self.geometry(f"{w}x{h}+{x}+{y}")

        self.deiconify()
        detach_standalone_window(self)
        apply_win11_window_style(self, toolwindow=False, rounded=True, dark_titlebar=True)
        self.lift()
        self.focus_force()

    def _configure_ttk_styles(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(
            "Dark.Treeview",
            background=COLORS["bg_elevated"],
            fieldbackground=COLORS["bg_elevated"],
            foreground=COLORS["text"],
            rowheight=30,
            borderwidth=0,
            relief="flat",
            font=(FONT_FAMILY, 9),
        )
        style.configure(
            "Dark.Treeview.Heading",
            background=COLORS["bg_header"],
            foreground=COLORS["text_secondary"],
            borderwidth=0,
            relief="flat",
            padding=(8, 7),
            font=(FONT_FAMILY, 8, "bold"),
        )
        style.map(
            "Dark.Treeview",
            background=[("selected", COLORS["bg_selected"])],
            foreground=[("selected", COLORS["text"])],
        )
        style.map(
            "Dark.Treeview.Heading",
            background=[("active", COLORS["bg_button"])],
        )
        style.configure(
            "Dark.TCombobox",
            fieldbackground=COLORS["bg_input"],
            background=COLORS["bg_button"],
            foreground=COLORS["text"],
            arrowcolor=COLORS["text_secondary"],
            bordercolor=COLORS["border"],
            darkcolor=COLORS["border"],
            lightcolor=COLORS["border"],
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", COLORS["bg_input"])],
            foreground=[("readonly", COLORS["text"])],
        )
        style.configure(
            "Dark.Vertical.TScrollbar",
            background=COLORS["bg_button"],
            troughcolor=COLORS["bg_elevated"],
            bordercolor=COLORS["bg_elevated"],
            arrowcolor=COLORS["text_muted"],
            relief="flat",
        )

    # ---- Shell & Tab Navigation ----

    def _build_shell(self) -> None:
        hdr = tk.Frame(self, bg=COLORS["bg_header"], padx=20, pady=14)
        hdr.pack(fill="x")

        title_box = tk.Frame(hdr, bg=COLORS["bg_header"])
        title_box.pack(side="left")
        tk.Label(
            title_box,
            text="DayPulse",
            bg=COLORS["bg_header"],
            fg=COLORS["text"],
            font=(FONT_DISPLAY, 15, "bold"),
        ).pack(side="left")
        tk.Label(
            title_box,
            text="  Manage & Stats",
            bg=COLORS["bg_header"],
            fg=COLORS["text_muted"],
            font=(FONT_DISPLAY, 13),
        ).pack(side="left")

        new_btn = tk.Label(
            hdr,
            text="+ New Task",
            bg=COLORS["accent"],
            fg="#FFFFFF",
            font=(FONT_FAMILY, 9, "bold"),
            padx=14,
            pady=7,
            cursor="hand2",
        )
        new_btn.pack(side="right")
        new_btn.bind("<Button-1>", lambda _e: self._add_task())
        new_btn.bind("<Enter>", lambda _e: new_btn.configure(bg=COLORS["accent_hover"]))
        new_btn.bind("<Leave>", lambda _e: new_btn.configure(bg=COLORS["accent"]))

        # Tab bar
        nav = tk.Frame(hdr, bg=COLORS["bg_input"], padx=3, pady=3)
        nav.pack(side="right", padx=(0, 16))
        self._tab_buttons: dict[str, tk.Label] = {}
        for key, label in [
            ("tasks", "Tasks"),
            ("performance", "Performance"),
            ("settings", "Settings"),
        ]:
            btn = tk.Label(
                nav,
                text=label,
                font=(FONT_FAMILY, 9, "bold"),
                padx=14,
                pady=5,
                cursor="hand2",
            )
            btn.pack(side="left", padx=2)
            btn.bind("<Button-1>", lambda _e, k=key: self.switch_tab(k))
            self._tab_buttons[key] = btn

        tk.Frame(self, bg=COLORS["border_subtle"], height=1).pack(fill="x")

        self._content = tk.Frame(self, bg=COLORS["bg"])
        self._content.pack(fill="both", expand=True)

        self._tasks_frame = tk.Frame(self._content, bg=COLORS["bg"], padx=20, pady=16)
        self._perf_frame = tk.Frame(self._content, bg=COLORS["bg"])
        self._settings_frame = tk.Frame(self._content, bg=COLORS["bg"])

        self._build_tasks_tab()
        self._build_performance_tab()
        self._build_settings_tab()

    def switch_tab(self, tab: str) -> None:
        if tab not in ("tasks", "performance", "settings"):
            tab = "tasks"
        self._active_tab = tab
        for key, btn in self._tab_buttons.items():
            if key == tab:
                btn.configure(bg=COLORS["accent_soft"], fg=COLORS["accent_text"])
            else:
                btn.configure(bg=COLORS["bg_input"], fg=COLORS["text_secondary"])

        for f in (self._tasks_frame, self._perf_frame, self._settings_frame):
            f.pack_forget()

        if tab == "tasks":
            self._tasks_frame.pack(fill="both", expand=True)
            self._refresh_tasks_tab()
        elif tab == "performance":
            self._perf_frame.pack(fill="both", expand=True)
            self._refresh_performance_tab()
        else:
            self._settings_frame.pack(fill="both", expand=True)
            self._refresh_settings_tab()

    def refresh_all(self) -> None:
        """Refresh active view whenever widget mutates data."""
        if self._active_tab == "tasks":
            self._refresh_tasks_tab()
        elif self._active_tab == "performance":
            self._refresh_performance_tab()
        else:
            self._refresh_settings_tab()

    # ---- Tab 1: Tasks CRUD ----

    def _build_tasks_tab(self) -> None:
        bar = tk.Frame(self._tasks_frame, bg=COLORS["bg"])
        bar.pack(fill="x", pady=(0, 12))

        self._task_filter_btns: dict[str, tk.Label] = {}
        for key, label in [
            ("all", "All"),
            ("daily", "Daily"),
            ("weekly", "Weekly"),
            ("yearly", "Yearly"),
            ("once", "One-time"),
            ("exam", "Exam Mode"),
            ("paused", "Paused"),
        ]:
            chip = tk.Label(
                bar,
                text=label,
                font=(FONT_FAMILY, 8, "bold"),
                padx=10,
                pady=5,
                cursor="hand2",
                highlightthickness=1,
            )
            chip.pack(side="left", padx=(0, 6))
            chip.bind("<Button-1>", lambda _e, k=key: self._set_task_filter(k))
            self._task_filter_btns[key] = chip

        search_entry = tk.Entry(
            bar,
            textvariable=self._search_var,
            bg=COLORS["bg_input"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            relief="flat",
            width=26,
            font=(FONT_FAMILY, 9),
            highlightthickness=1,
            highlightbackground=COLORS["border"],
            highlightcolor=COLORS["border_focus"],
        )
        search_entry.pack(side="right", ipady=4)
        tk.Label(
            bar,
            text="Search:",
            bg=COLORS["bg"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
        ).pack(side="right", padx=(0, 6))
        self._search_var.trace_add("write", lambda *_a: self._refresh_tasks_tab())

        # Table container
        tbl_card = tk.Frame(
            self._tasks_frame,
            bg=COLORS["bg_elevated"],
            highlightthickness=1,
            highlightbackground=COLORS["border_subtle"],
        )
        tbl_card.pack(fill="both", expand=True)

        cols = ("title", "schedule", "time", "exam", "next_due", "status", "rate")
        self._tasks_tree = ttk.Treeview(
            tbl_card, columns=cols, show="headings", style="Dark.Treeview", selectmode="browse"
        )
        headings = [
            ("title", "Task", 250, "w"),
            ("schedule", "Schedule", 165, "w"),
            ("time", "Time", 88, "center"),
            ("exam", "Exam Mode", 82, "center"),
            ("next_due", "Next / Due", 105, "center"),
            ("status", "Status", 90, "center"),
            ("rate", "Rate", 75, "center"),
        ]
        for col, text, width, anchor in headings:
            self._tasks_tree.heading(col, text=text, anchor=anchor)
            self._tasks_tree.column(col, width=width, minwidth=70, anchor=anchor)

        self._tasks_tree.tag_configure("paused", foreground=COLORS["text_muted"])
        self._tasks_tree.tag_configure("pending", foreground=COLORS["text"])
        self._tasks_tree.tag_configure("postponed", foreground=COLORS["postponed"])

        vsb = ttk.Scrollbar(
            tbl_card, orient="vertical", command=self._tasks_tree.yview, style="Dark.Vertical.TScrollbar"
        )
        self._tasks_tree.configure(yscrollcommand=vsb.set)
        self._tasks_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self._tasks_tree.bind("<Double-1>", lambda _e: self._edit_selected_task())
        self._tasks_tree.bind("<Delete>", lambda _e: self._delete_selected_task())

        # Bottom action toolbar
        actions = tk.Frame(self._tasks_frame, bg=COLORS["bg"])
        actions.pack(fill="x", pady=(12, 0))

        self._make_action_btn(actions, "Edit", self._edit_selected_task).pack(side="left", padx=(0, 8))
        self._make_action_btn(actions, "Pause / Resume", self._toggle_selected_task).pack(side="left", padx=(0, 8))
        self._make_action_btn(actions, "View History", self._view_selected_history).pack(side="left", padx=(0, 8))
        self._make_action_btn(actions, "Delete", self._delete_selected_task, danger=True).pack(side="left")

        self._tasks_count_lbl = tk.Label(
            actions,
            text="",
            bg=COLORS["bg"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
        )
        self._tasks_count_lbl.pack(side="right")

        self._make_action_btn(actions, "Load Samples", self._load_samples).pack(side="right", padx=(0, 12))

    def _make_action_btn(self, parent, text: str, cmd, danger: bool = False) -> tk.Label:
        bg = COLORS["dismiss_bg"] if danger else COLORS["bg_button"]
        bg_h = COLORS["dismiss_bg_hover"] if danger else COLORS["bg_button_hover"]
        fg = COLORS["dismiss"] if danger else COLORS["text"]
        bdr = COLORS["dismiss_border"] if danger else COLORS["border"]
        btn = tk.Label(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            font=(FONT_FAMILY, 8, "bold"),
            padx=12,
            pady=6,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=bdr,
        )
        btn.bind("<Button-1>", lambda _e: cmd())
        btn.bind("<Enter>", lambda _e: btn.configure(bg=bg_h))
        btn.bind("<Leave>", lambda _e: btn.configure(bg=bg))
        return btn

    def _set_task_filter(self, key: str) -> None:
        self._task_filter = key
        self._refresh_tasks_tab()

    def _get_selected_task_id(self) -> int | None:
        sel = self._tasks_tree.selection()
        if not sel:
            return None
        try:
            return int(sel[0])
        except ValueError:
            return None

    def _refresh_tasks_tab(self) -> None:
        for key, chip in self._task_filter_btns.items():
            if key == self._task_filter:
                chip.configure(
                    bg=COLORS["accent_soft"],
                    fg=COLORS["accent_text"],
                    highlightbackground=COLORS["accent"],
                )
            else:
                chip.configure(
                    bg=COLORS["bg_elevated"],
                    fg=COLORS["text_secondary"],
                    highlightbackground=COLORS["border_subtle"],
                )

        tasks = self.db.list_tasks(include_inactive=True)
        query = self._search_var.get().strip().lower()
        time_fmt = self.db.get_setting("time_format", "12h")
        today = date.today()
        pending_map = {it.task_id: it for it in self.scheduler.get_pending_items(datetime.now())}

        for item in self._tasks_tree.get_children():
            self._tasks_tree.delete(item)

        shown = 0
        for task in tasks:
            if task.id is None:
                continue
            if self._task_filter == "paused" and task.is_active:
                continue
            if self._task_filter == "exam" and not task.exam_mode_exception:
                continue
            if self._task_filter in ("daily", "weekly", "yearly", "once"):
                if task.recurrence_type != self._task_filter:
                    continue
            if query and query not in task.title.lower() and query not in task.notes.lower():
                continue

            sched_txt = describe_schedule(task)
            time_txt = format_time_display(task.scheduled_time, time_fmt) if task.scheduled_time else "Anytime"
            exam_txt = "Allowed" if task.exam_mode_exception else "—"

            p_item = pending_map.get(task.id)
            if not task.is_active:
                status_txt = "Paused"
                due_txt = "—"
                tag = "paused"
            elif p_item is not None:
                if p_item.is_postponed:
                    status_txt = "Postponed"
                    due_txt = p_item.original_due_date
                    tag = "postponed"
                else:
                    status_txt = "Due Today"
                    due_txt = today.isoformat()
                    tag = "pending"
            else:
                nxt = next_due_date(task, today + timedelta(days=1))
                if task.recurrence_type == "once" and task.one_time_date and task.one_time_date <= today.isoformat():
                    status_txt = "Resolved"
                    due_txt = task.one_time_date
                else:
                    status_txt = "Active"
                    due_txt = nxt.isoformat() if nxt else "—"
                tag = "pending"

            stats = self.scheduler.get_task_stats(task.id)
            resolved = int(stats["done"]) + int(stats["dismissed"])
            rate_txt = f"{stats['rate']:.0f}%" if resolved > 0 else "—"

            self._tasks_tree.insert(
                "",
                "end",
                iid=str(task.id),
                values=(task.title, sched_txt, time_txt, exam_txt, due_txt, status_txt, rate_txt),
                tags=(tag,),
            )
            shown += 1

        exam_suffix = "  ·  Exam Mode ON" if self.db.get_bool_setting("exam_mode_enabled", False) else ""
        self._tasks_count_lbl.configure(text=f"{shown} of {len(tasks)} tasks{exam_suffix}")

    def _add_task(self) -> None:
        time_fmt = self.db.get_setting("time_format", "12h")

        def _on_save(new_task: Task) -> None:
            now = datetime.now()
            created = self.db.create_task(new_task, now=now)
            if created.id is not None:
                self.scheduler.sync_single_task(created.id, now.date(), now)
            self.widget.refresh(check_notifications=False)
            self.refresh_all()
            self.widget.schedule_google_sync(delay_ms=1200)

        TaskDialog(self, time_format=time_fmt, on_save=_on_save)

    def _edit_selected_task(self) -> None:
        tid = self._get_selected_task_id()
        if tid is None:
            return
        task = self.db.get_task(tid)
        if task is None:
            return
        time_fmt = self.db.get_setting("time_format", "12h")

        def _on_save(updated: Task) -> None:
            now = datetime.now()
            saved = self.db.update_task(updated, now=now)
            if saved.id is not None:
                self.scheduler.sync_single_task(saved.id, now.date(), now)
            self.widget.refresh(check_notifications=False)
            self.refresh_all()
            self.widget.schedule_google_sync(delay_ms=1200)

        TaskDialog(self, task=task, time_format=time_fmt, on_save=_on_save)

    def _toggle_selected_task(self) -> None:
        tid = self._get_selected_task_id()
        if tid is None:
            return
        task = self.db.get_task(tid)
        if task is None:
            return
        task.is_active = not task.is_active
        self.db.update_task(task)
        self.scheduler.sync_single_task(tid)
        self.widget.refresh(check_notifications=False)
        self.refresh_all()
        self.widget.schedule_google_sync(delay_ms=1200)

    def _delete_selected_task(self) -> None:
        tid = self._get_selected_task_id()
        if tid is None:
            return
        task = self.db.get_task(tid)
        if task is None:
            return
        ok = messagebox.askyesno(
            "Delete Task",
            f"Delete \"{task.title}\"?\n\nIts past completion history will be preserved in Performance analytics.",
            parent=self,
        )
        if not ok:
            return
        self.db.delete_task(tid)
        self.widget.refresh(check_notifications=False)
        self.refresh_all()
        self.widget.schedule_google_sync(delay_ms=1200)

    def _view_selected_history(self) -> None:
        tid = self._get_selected_task_id()
        self.switch_tab("performance")
        if tid is not None:
            for label, mapped_id in self._history_task_map.items():
                if mapped_id == tid:
                    self._hist_task_var.set(label)
                    self._refresh_history_table()
                    break

    def _load_samples(self) -> None:
        self.widget.load_samples()
        self.refresh_all()

    # ---- Tab 2: Performance Analytics ----

    def _make_scrollable_tab(self, parent: tk.Frame) -> tk.Frame:
        canvas = tk.Canvas(parent, bg=COLORS["bg"], highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(
            parent, orient="vertical", command=canvas.yview, style="Dark.Vertical.TScrollbar"
        )
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        inner = tk.Frame(canvas, bg=COLORS["bg"], padx=20, pady=16)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))

        def _on_wheel(event):
            if inner.winfo_reqheight() > canvas.winfo_height():
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        canvas.bind("<MouseWheel>", _on_wheel)
        inner.bind("<MouseWheel>", _on_wheel)
        canvas._wheel_cb = _on_wheel  # type: ignore[attr-defined]
        return inner

    def _build_performance_tab(self) -> None:
        self._perf_inner = self._make_scrollable_tab(self._perf_frame)

        # KPI Cards Row
        kpi_row = tk.Frame(self._perf_inner, bg=COLORS["bg"])
        kpi_row.pack(fill="x", pady=(0, 14))
        for i in range(5):
            kpi_row.columnconfigure(i, weight=1, uniform="kpi")

        self._kpi_labels: dict[str, tuple[tk.Label, tk.Label]] = {}
        kpi_defs = [
            ("done", "DONE", COLORS["done"]),
            ("dismissed", "DISMISSED", COLORS["dismiss"]),
            ("postponed", "POSTPONED", COLORS["postponed"]),
            ("rate", "COMPLETION RATE", COLORS["accent_text"]),
            ("streak", "TOP DAILY STREAK", COLORS["amber"]),
        ]
        for idx, (key, title, color) in enumerate(kpi_defs):
            card = tk.Frame(
                kpi_row,
                bg=COLORS["bg_elevated"],
                padx=14,
                pady=12,
                highlightthickness=1,
                highlightbackground=COLORS["border_subtle"],
            )
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 5, 0 if idx == 4 else 5))
            tk.Label(
                card,
                text=title,
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_muted"],
                font=(FONT_FAMILY, 7, "bold"),
                anchor="w",
            ).pack(fill="x")
            val_lbl = tk.Label(
                card,
                text="0",
                bg=COLORS["bg_elevated"],
                fg=color,
                font=(FONT_DISPLAY, 20, "bold"),
                anchor="w",
            )
            val_lbl.pack(fill="x", pady=(2, 1))
            sub_lbl = tk.Label(
                card,
                text="",
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_secondary"],
                font=(FONT_FAMILY, 8),
                anchor="w",
            )
            sub_lbl.pack(fill="x")
            self._kpi_labels[key] = (val_lbl, sub_lbl)

        # Trends Chart Card
        chart_card = tk.Frame(
            self._perf_inner,
            bg=COLORS["bg_elevated"],
            padx=16,
            pady=14,
            highlightthickness=1,
            highlightbackground=COLORS["border_subtle"],
        )
        chart_card.pack(fill="x", pady=(0, 14))

        chart_hdr = tk.Frame(chart_card, bg=COLORS["bg_elevated"])
        chart_hdr.pack(fill="x", pady=(0, 6))
        tk.Label(
            chart_hdr,
            text="Completion Trends",
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 11, "bold"),
        ).pack(side="left")

        mode_box = tk.Frame(chart_hdr, bg=COLORS["bg_input"], padx=2, pady=2)
        mode_box.pack(side="right")
        self._trend_btns: dict[str, tk.Label] = {}
        for key, label in [("daily", "Daily (14d)"), ("weekly", "Weekly (8w)")]:
            b = tk.Label(
                mode_box,
                text=label,
                font=(FONT_FAMILY, 8, "bold"),
                padx=10,
                pady=4,
                cursor="hand2",
            )
            b.pack(side="left", padx=1)
            b.bind("<Button-1>", lambda _e, k=key: self._set_trend_mode(k))
            self._trend_btns[key] = b

        self._trend_chart = TrendBarChart(chart_card, height=225)
        self._trend_chart.pack(fill="x")

        # Daily Habit Streaks Card
        streaks_card = tk.Frame(
            self._perf_inner,
            bg=COLORS["bg_elevated"],
            padx=16,
            pady=14,
            highlightthickness=1,
            highlightbackground=COLORS["border_subtle"],
        )
        streaks_card.pack(fill="x", pady=(0, 14))

        sh = tk.Frame(streaks_card, bg=COLORS["bg_elevated"])
        sh.pack(fill="x", pady=(0, 8))
        tk.Label(
            sh,
            text="Daily Habit Streaks",
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 11, "bold"),
        ).pack(side="left")
        tk.Label(
            sh,
            text="Last 7 days  (green = done, red = dismissed, violet = postponed)",
            bg=COLORS["bg_elevated"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
        ).pack(side="right")

        self._streaks_container = tk.Frame(streaks_card, bg=COLORS["bg_elevated"])
        self._streaks_container.pack(fill="x")

        # History Log Card
        hist_card = tk.Frame(
            self._perf_inner,
            bg=COLORS["bg_elevated"],
            padx=16,
            pady=14,
            highlightthickness=1,
            highlightbackground=COLORS["border_subtle"],
        )
        hist_card.pack(fill="x")

        hh = tk.Frame(hist_card, bg=COLORS["bg_elevated"])
        hh.pack(fill="x", pady=(0, 8))
        tk.Label(
            hh,
            text="Per-Task Completion History",
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 11, "bold"),
        ).pack(side="left")

        export_btn = self._make_action_btn(hh, "Export CSV", self._export_history_csv)
        export_btn.pack(side="right")

        # History filters
        hf = tk.Frame(hist_card, bg=COLORS["bg_elevated"])
        hf.pack(fill="x", pady=(0, 8))

        tk.Label(hf, text="Task:", bg=COLORS["bg_elevated"], fg=COLORS["text_muted"], font=(FONT_FAMILY, 8)).pack(side="left", padx=(0, 5))
        self._hist_task_cb = ttk.Combobox(
            hf, textvariable=self._hist_task_var, state="readonly", width=26, style="Dark.TCombobox", font=(FONT_FAMILY, 8)
        )
        self._hist_task_cb.pack(side="left", padx=(0, 12))
        self._hist_task_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_history_table())

        tk.Label(hf, text="Status:", bg=COLORS["bg_elevated"], fg=COLORS["text_muted"], font=(FONT_FAMILY, 8)).pack(side="left", padx=(0, 5))
        self._hist_status_cb = ttk.Combobox(
            hf,
            textvariable=self._hist_status_var,
            values=["All", "Done", "Dismissed", "Postponed"],
            state="readonly",
            width=12,
            style="Dark.TCombobox",
            font=(FONT_FAMILY, 8),
        )
        self._hist_status_cb.pack(side="left", padx=(0, 12))
        self._hist_status_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_history_table())

        tk.Label(hf, text="Search:", bg=COLORS["bg_elevated"], fg=COLORS["text_muted"], font=(FONT_FAMILY, 8)).pack(side="left", padx=(0, 5))
        hs_entry = tk.Entry(
            hf,
            textvariable=self._hist_search_var,
            bg=COLORS["bg_input"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            relief="flat",
            width=18,
            font=(FONT_FAMILY, 8),
            highlightthickness=1,
            highlightbackground=COLORS["border"],
        )
        hs_entry.pack(side="left", ipady=3)
        self._hist_search_var.trace_add("write", lambda *_a: self._refresh_history_table())

        self._hist_summary_lbl = tk.Label(
            hf,
            text="",
            bg=COLORS["bg_elevated"],
            fg=COLORS["accent_text"],
            font=(FONT_FAMILY, 8, "bold"),
        )
        self._hist_summary_lbl.pack(side="right")

        h_tbl_box = tk.Frame(hist_card, bg=COLORS["bg_elevated"])
        h_tbl_box.pack(fill="x")
        h_cols = ("date", "logged_at", "task", "time", "due", "status")
        self._hist_tree = ttk.Treeview(
            h_tbl_box,
            columns=h_cols,
            show="headings",
            style="Dark.Treeview",
            height=9,
            selectmode="browse",
        )
        for col, text, width, anchor in [
            ("date", "Date", 100, "center"),
            ("logged_at", "Logged At", 145, "center"),
            ("task", "Task", 270, "w"),
            ("time", "Time", 90, "center"),
            ("due", "Due Date", 100, "center"),
            ("status", "Status", 95, "center"),
        ]:
            self._hist_tree.heading(col, text=text, anchor=anchor)
            self._hist_tree.column(col, width=width, minwidth=70, anchor=anchor)

        self._hist_tree.tag_configure("done", foreground=COLORS["done"])
        self._hist_tree.tag_configure("dismissed", foreground=COLORS["dismiss"])
        self._hist_tree.tag_configure("postponed", foreground=COLORS["postponed"])

        h_vsb = ttk.Scrollbar(
            h_tbl_box, orient="vertical", command=self._hist_tree.yview, style="Dark.Vertical.TScrollbar"
        )
        self._hist_tree.configure(yscrollcommand=h_vsb.set)
        self._hist_tree.pack(side="left", fill="both", expand=True)
        h_vsb.pack(side="right", fill="y")

    def _set_trend_mode(self, mode: str) -> None:
        self._trend_mode = mode
        self._refresh_performance_tab()

    def _refresh_performance_tab(self) -> None:
        summary = self.scheduler.get_analytics(date.today())
        time_fmt = self.db.get_setting("time_format", "12h")

        resolved = summary.total_done + summary.total_dismissed
        self._kpi_labels["done"][0].configure(text=str(summary.total_done))
        self._kpi_labels["done"][1].configure(text="completed tasks")

        self._kpi_labels["dismissed"][0].configure(text=str(summary.total_dismissed))
        self._kpi_labels["dismissed"][1].configure(text="dismissed tasks")

        self._kpi_labels["postponed"][0].configure(text=str(summary.total_postponed))
        self._kpi_labels["postponed"][1].configure(
            text=f"{summary.currently_postponed} pending now"
        )

        rate_txt = f"{summary.completion_rate:.1f}%" if resolved > 0 else "—"
        self._kpi_labels["rate"][0].configure(text=rate_txt)
        self._kpi_labels["rate"][1].configure(
            text=f"{summary.total_done} of {resolved} resolved" if resolved > 0 else "No resolved yet"
        )

        self._kpi_labels["streak"][0].configure(
            text=f"{summary.top_streak}d"
        )
        short_name = (
            summary.top_streak_task
            if len(summary.top_streak_task) <= 22
            else summary.top_streak_task[:20] + "…"
        )
        self._kpi_labels["streak"][1].configure(text=short_name)

        # Trend mode toggle & chart
        for key, btn in self._trend_btns.items():
            if key == self._trend_mode:
                btn.configure(bg=COLORS["accent_soft"], fg=COLORS["accent_text"])
            else:
                btn.configure(bg=COLORS["bg_input"], fg=COLORS["text_secondary"])

        buckets = summary.daily_trends if self._trend_mode == "daily" else summary.weekly_trends
        self._trend_chart.set_data(buckets)

        # Daily Habit Streaks
        for child in self._streaks_container.winfo_children():
            child.destroy()

        if not summary.daily_streaks:
            tk.Label(
                self._streaks_container,
                text="Create a Daily task to track consecutive completion streaks here.",
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_muted"],
                font=(FONT_FAMILY, 9),
                anchor="w",
                pady=6,
            ).pack(fill="x")
        else:
            for streak in summary.daily_streaks:
                row = tk.Frame(
                    self._streaks_container,
                    bg=COLORS["bg_card"],
                    padx=12,
                    pady=8,
                    highlightthickness=1,
                    highlightbackground=COLORS["border_subtle"],
                )
                row.pack(fill="x", pady=(0, 6))

                left = tk.Frame(row, bg=COLORS["bg_card"])
                left.pack(side="left", fill="x", expand=True)
                tk.Label(
                    left,
                    text=streak.title,
                    bg=COLORS["bg_card"],
                    fg=COLORS["text"],
                    font=(FONT_FAMILY, 9, "bold"),
                    anchor="w",
                ).pack(side="left")
                if streak.scheduled_time:
                    tk.Label(
                        left,
                        text=f"  {format_time_display(streak.scheduled_time, time_fmt)}",
                        bg=COLORS["bg_card"],
                        fg=COLORS["time"],
                        font=(FONT_FAMILY, 8),
                    ).pack(side="left")

                right = tk.Frame(row, bg=COLORS["bg_card"])
                right.pack(side="right")

                strip = HabitDotStrip(right, streak.recent_days, bg=COLORS["bg_card"])
                strip.pack(side="left", padx=(0, 14))

                cur_color = COLORS["amber"] if streak.current_streak > 0 else COLORS["text_muted"]
                tk.Label(
                    right,
                    text=f"Current: {streak.current_streak}d",
                    bg=COLORS["amber_bg"] if streak.current_streak > 0 else COLORS["bg_input"],
                    fg=cur_color,
                    font=(FONT_FAMILY, 8, "bold"),
                    padx=8,
                    pady=3,
                ).pack(side="left", padx=(0, 6))

                tk.Label(
                    right,
                    text=f"Best: {streak.best_streak}d",
                    bg=COLORS["bg_input"],
                    fg=COLORS["text_secondary"],
                    font=(FONT_FAMILY, 8),
                    padx=8,
                    pady=3,
                ).pack(side="left")

        # Refresh task filter dropdown
        prev_choice = self._hist_task_var.get()
        self._history_task_map = {"All tasks": None}
        for t in self.db.list_tasks(include_inactive=True):
            if t.id is None:
                continue
            label = t.title if t.is_active else f"{t.title} (paused)"
            if label in self._history_task_map:
                label = f"{label} #{t.id}"
            self._history_task_map[label] = t.id
        vals = list(self._history_task_map.keys())
        self._hist_task_cb.configure(values=vals)
        if prev_choice not in self._history_task_map:
            self._hist_task_var.set("All tasks")

        self._refresh_history_table()

    def _refresh_history_table(self) -> None:
        task_id = self._history_task_map.get(self._hist_task_var.get())
        status_raw = self._hist_status_var.get().lower()
        status_filter = None if status_raw == "all" else status_raw
        search = self._hist_search_var.get().strip() or None
        time_fmt = self.db.get_setting("time_format", "12h")

        if task_id is not None:
            st = self.scheduler.get_task_stats(task_id)
            resolved = int(st["done"]) + int(st["dismissed"])
            rate_str = f"{st['rate']:.1f}%" if resolved > 0 else "—"
            self._hist_summary_lbl.configure(
                text=f"Done {st['done']} · Dismissed {st['dismissed']} · Postponed {st['postponed']} · Rate {rate_str}"
            )
        else:
            self._hist_summary_lbl.configure(text="")

        entries = self.db.list_history(
            task_id=task_id, status=status_filter, search=search, limit=500
        )
        for item in self._hist_tree.get_children():
            self._hist_tree.delete(item)

        for entry in entries:
            logged_short = entry.logged_at.replace("T", " ")[:19]
            t_str = format_time_display(entry.scheduled_time, time_fmt) if entry.scheduled_time else "Anytime"
            self._hist_tree.insert(
                "",
                "end",
                values=(
                    entry.action_date,
                    logged_short,
                    entry.task_name,
                    t_str,
                    entry.original_due_date,
                    entry.status.title(),
                ),
                tags=(entry.status,),
            )

    def _export_history_csv(self) -> None:
        dest = filedialog.asksaveasfilename(
            parent=self,
            title="Export History to CSV",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            initialfile=f"daypulse_history_{date.today().isoformat()}.csv",
        )
        if not dest:
            return
        entries = self.db.list_history(limit=100_000)
        with open(dest, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                ["id", "action_date", "logged_at", "task_name", "scheduled_time", "original_due_date", "status"]
            )
            for e in entries:
                writer.writerow(
                    [e.id, e.action_date, e.logged_at, e.task_name, e.scheduled_time or "", e.original_due_date, e.status]
                )
        messagebox.showinfo("Export Complete", f"Saved {len(entries)} history rows to:\n{dest}", parent=self)

    # ---- Tab 3: Settings ----

    def _make_settings_card(self, title: str, subtitle: str) -> tk.Frame:
        card = tk.Frame(
            self._settings_inner,
            bg=COLORS["bg_elevated"],
            padx=18,
            pady=14,
            highlightthickness=1,
            highlightbackground=COLORS["border_subtle"],
        )
        card.pack(fill="x", pady=(0, 12))
        tk.Label(
            card,
            text=title,
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 11, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            card,
            text=subtitle,
            bg=COLORS["bg_elevated"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
            anchor="w",
        ).pack(fill="x", pady=(1, 10))
        return card

    def _build_settings_tab(self) -> None:
        self._settings_inner = self._make_scrollable_tab(self._settings_frame)

        # Appearance card
        c_app = self._make_settings_card(
            "Widget Appearance & Behavior",
            "Changes apply immediately to the floating desktop widget.",
        )

        # Opacity slider
        op_row = tk.Frame(c_app, bg=COLORS["bg_elevated"])
        op_row.pack(fill="x", pady=(0, 8))
        tk.Label(op_row, text="Widget opacity", bg=COLORS["bg_elevated"], fg=COLORS["text_secondary"], font=(FONT_FAMILY, 9), width=18, anchor="w").pack(side="left")
        self._op_val_lbl = tk.Label(op_row, text="", bg=COLORS["bg_elevated"], fg=COLORS["text"], font=(FONT_FAMILY, 9, "bold"), width=6)
        self._op_val_lbl.pack(side="right")
        op_scale = tk.Scale(
            op_row,
            from_=0.60,
            to=1.00,
            resolution=0.02,
            orient="horizontal",
            variable=self._opacity_var,
            showvalue=False,
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            troughcolor=COLORS["bg_input"],
            activebackground=COLORS["accent"],
            highlightthickness=0,
            bd=0,
            command=lambda _v: self._save_appearance(),
        )
        op_scale.pack(side="left", fill="x", expand=True, padx=(0, 8))

        # Width slider
        wd_row = tk.Frame(c_app, bg=COLORS["bg_elevated"])
        wd_row.pack(fill="x", pady=(0, 10))
        tk.Label(wd_row, text="Widget width", bg=COLORS["bg_elevated"], fg=COLORS["text_secondary"], font=(FONT_FAMILY, 9), width=18, anchor="w").pack(side="left")
        self._wd_val_lbl = tk.Label(wd_row, text="", bg=COLORS["bg_elevated"], fg=COLORS["text"], font=(FONT_FAMILY, 9, "bold"), width=6)
        self._wd_val_lbl.pack(side="right")
        wd_scale = tk.Scale(
            wd_row,
            from_=300,
            to=460,
            resolution=4,
            orient="horizontal",
            variable=self._width_var,
            showvalue=False,
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            troughcolor=COLORS["bg_input"],
            activebackground=COLORS["accent"],
            highlightthickness=0,
            bd=0,
            command=lambda _v: self._save_appearance(),
        )
        wd_scale.pack(side="left", fill="x", expand=True, padx=(0, 8))

        # Time format + layer
        tf_row = tk.Frame(c_app, bg=COLORS["bg_elevated"])
        tf_row.pack(fill="x", pady=(0, 8))
        tk.Label(tf_row, text="Time display", bg=COLORS["bg_elevated"], fg=COLORS["text_secondary"], font=(FONT_FAMILY, 9), width=18, anchor="w").pack(side="left")
        for val, label in [("12h", "12-hour (07:00 AM)"), ("24h", "24-hour (07:00)")]:
            rb = tk.Radiobutton(
                tf_row,
                text=label,
                variable=self._time_fmt_var,
                value=val,
                bg=COLORS["bg_elevated"],
                fg=COLORS["text"],
                selectcolor=COLORS["bg_input"],
                activebackground=COLORS["bg_elevated"],
                activeforeground=COLORS["text"],
                font=(FONT_FAMILY, 9),
                command=self._save_appearance,
            )
            rb.pack(side="left", padx=(0, 14))

        chk_row = tk.Frame(c_app, bg=COLORS["bg_elevated"])
        chk_row.pack(fill="x", pady=(2, 0))
        tk.Checkbutton(
            chk_row,
            text="Keep widget always on top of other windows (disable to sit on desktop)",
            variable=self._topmost_var,
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            selectcolor=COLORS["bg_input"],
            activebackground=COLORS["bg_elevated"],
            activeforeground=COLORS["text"],
            font=(FONT_FAMILY, 9),
            command=self._save_appearance,
        ).pack(side="left")
        self._make_action_btn(chk_row, "Reset Position", self.widget.reset_position).pack(side="right")

        # Notifications card
        c_not = self._make_settings_card(
            "Timed Reminders & Notifications",
            "Optional highlights and subtle desktop popups when a scheduled time passes.",
        )
        for var, text in [
            (self._overdue_var, "Highlight timed tasks on the widget when their scheduled time has passed"),
            (self._notify_var, "Show a subtle desktop toast notification when a timed task is due"),
            (self._sound_var, "Play a gentle Windows sound with notifications"),
        ]:
            tk.Checkbutton(
                c_not,
                text=text,
                variable=var,
                bg=COLORS["bg_elevated"],
                fg=COLORS["text"],
                selectcolor=COLORS["bg_input"],
                activebackground=COLORS["bg_elevated"],
                activeforeground=COLORS["text"],
                font=(FONT_FAMILY, 9),
                command=self._save_notifications,
            ).pack(anchor="w", pady=2)

        self._make_action_btn(c_not, "Test Notification", self.widget.test_notification).pack(anchor="w", pady=(10, 0))

        # Google Tasks Sync card (Apps Script Web App)
        c_gs = self._make_settings_card(
            "Google Tasks Two-Way Sync (Apps Script)",
            "Sync tasks with the official Google Tasks phone widget — no Google Cloud Console or 7-day expiry.",
        )

        gs_hdr = tk.Frame(c_gs, bg=COLORS["bg_elevated"])
        gs_hdr.pack(fill="x", pady=(0, 8))
        self._gs_badge = tk.Label(
            gs_hdr, text="Off", bg=COLORS["bg_input"], fg=COLORS["text_muted"], font=(FONT_FAMILY, 8, "bold"), padx=9, pady=4
        )
        self._gs_badge.pack(side="left")
        self._gs_status_lbl = tk.Label(
            gs_hdr,
            text=self.db.get_setting("google_last_status", "Not configured"),
            bg=COLORS["bg_elevated"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 8),
            anchor="w",
        )
        self._gs_status_lbl.pack(side="left", padx=(10, 0), fill="x", expand=True)

        tk.Checkbutton(
            c_gs,
            text="Enable automatic two-way sync with Google Tasks",
            variable=self._gs_enabled_var,
            bg=COLORS["bg_elevated"],
            fg=COLORS["text"],
            selectcolor=COLORS["bg_input"],
            activebackground=COLORS["bg_elevated"],
            activeforeground=COLORS["text"],
            font=(FONT_FAMILY, 9),
            command=self._save_google_settings,
        ).pack(anchor="w", pady=(0, 8))

        def _make_gs_entry(label_txt: str, var: tk.StringVar, show: str = "") -> tuple[tk.Frame, tk.Entry]:
            row = tk.Frame(c_gs, bg=COLORS["bg_elevated"])
            row.pack(fill="x", pady=(0, 6))
            tk.Label(
                row,
                text=label_txt,
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_secondary"],
                font=(FONT_FAMILY, 8),
                width=22,
                anchor="w",
            ).pack(side="left")
            ent = tk.Entry(
                row,
                textvariable=var,
                show=show,
                bg=COLORS["bg_input"],
                fg=COLORS["text"],
                insertbackground=COLORS["text"],
                relief="flat",
                font=(FONT_FAMILY, 9),
                highlightthickness=1,
                highlightbackground=COLORS["border"],
                highlightcolor=COLORS["border_focus"],
            )
            ent.pack(side="left", fill="x", expand=True, ipady=4)
            return row, ent

        _make_gs_entry("Apps Script Web App URL", self._gs_url_var)
        key_row, self._gs_key_entry = _make_gs_entry("Secret Key (API_KEY)", self._gs_key_var, show="•")

        def _toggle_key_vis():
            self._gs_show_key = not self._gs_show_key
            self._gs_key_entry.configure(show="" if self._gs_show_key else "•")
            show_btn.configure(text="Hide" if self._gs_show_key else "Show")

        show_btn = self._make_action_btn(key_row, "Show", _toggle_key_vis)
        show_btn.pack(side="left", padx=(6, 0))

        _make_gs_entry("Google Tasks list name", self._gs_list_var)

        opt_row = tk.Frame(c_gs, bg=COLORS["bg_elevated"])
        opt_row.pack(fill="x", pady=(2, 10))
        tk.Label(
            opt_row, text="Sync interval", bg=COLORS["bg_elevated"], fg=COLORS["text_secondary"], font=(FONT_FAMILY, 8), width=22, anchor="w"
        ).pack(side="left")
        int_cb = ttk.Combobox(
            opt_row,
            textvariable=self._gs_interval_var,
            values=["30s", "60s", "120s", "300s"],
            state="readonly",
            width=8,
            style="Dark.TCombobox",
            font=(FONT_FAMILY, 8),
        )
        int_cb.pack(side="left", padx=(0, 16))
        int_cb.bind("<<ComboboxSelected>>", lambda _e: self._save_google_settings())

        tk.Label(
            opt_row, text="On local Dismiss:", bg=COLORS["bg_elevated"], fg=COLORS["text_secondary"], font=(FONT_FAMILY, 8)
        ).pack(side="left", padx=(0, 6))
        dis_cb = ttk.Combobox(
            opt_row,
            textvariable=self._gs_dismiss_var,
            values=list(self._gs_dismiss_map.keys()),
            state="readonly",
            width=26,
            style="Dark.TCombobox",
            font=(FONT_FAMILY, 8),
        )
        dis_cb.pack(side="left")
        dis_cb.bind("<<ComboboxSelected>>", lambda _e: self._save_google_settings())

        gs_btns = tk.Frame(c_gs, bg=COLORS["bg_elevated"])
        gs_btns.pack(fill="x")
        self._make_action_btn(gs_btns, "Save & Test", self._save_and_test_google).pack(side="left", padx=(0, 8))
        self._make_action_btn(gs_btns, "Sync Now", self._sync_google_now).pack(side="left", padx=(0, 8))
        self._make_action_btn(gs_btns, "Copy Code.gs", self._copy_apps_script).pack(side="left", padx=(0, 8))
        self._make_action_btn(
            gs_btns, "Open Script Folder", lambda: open_folder(APPS_SCRIPT_PATH.parent)
        ).pack(side="left")

        tk.Label(
            c_gs,
            text=(
                "Setup: Click 'Copy Code.gs' -> paste at script.google.com -> Services (+) > Tasks API > Add -> "
                "Deploy > Web app (Execute as: Me, Access: Anyone) -> paste URL & API_KEY above.\n"
                "Note: Google Tasks stores dates only (DayPulse keeps clock times locally)."
            ),
            bg=COLORS["bg_elevated"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
            anchor="w",
            justify="left",
            wraplength=820,
        ).pack(fill="x", pady=(8, 0))

        # Windows Startup card
        c_st = self._make_settings_card(
            "Windows Startup (No Terminal Window)",
            "Automatically launch DayPulse silently at Windows sign-in (via HKCU Run key for instant startup).",
        )
        st_top = tk.Frame(c_st, bg=COLORS["bg_elevated"])
        st_top.pack(fill="x", pady=(0, 8))
        self._startup_badge = tk.Label(
            st_top,
            text="",
            font=(FONT_FAMILY, 8, "bold"),
            padx=9,
            pady=4,
        )
        self._startup_badge.pack(side="left")
        self._startup_path_lbl = tk.Label(
            st_top,
            text=r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run\DayPulse",
            bg=COLORS["bg_elevated"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
        )
        self._startup_path_lbl.pack(side="left", padx=(10, 0))

        st_btns = tk.Frame(c_st, bg=COLORS["bg_elevated"])
        st_btns.pack(fill="x")
        self._startup_toggle_btn = self._make_action_btn(st_btns, "Enable Startup", self._toggle_startup)
        self._startup_toggle_btn.pack(side="left", padx=(0, 8))
        self._make_action_btn(st_btns, "Open Startup Folder", lambda: open_folder(get_startup_dir())).pack(side="left")

        self._startup_msg_lbl = tk.Label(
            c_st, text="", bg=COLORS["bg_elevated"], fg=COLORS["text_secondary"], font=(FONT_FAMILY, 8), anchor="w"
        )
        self._startup_msg_lbl.pack(fill="x", pady=(6, 0))

        # Data card
        c_data = self._make_settings_card(
            "Local Storage & Backup",
            "All tasks, history, pending queue, and widget settings are stored offline in SQLite.",
        )
        tk.Label(
            c_data,
            text=f"Database: {DB_PATH}",
            bg=COLORS["bg_elevated"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 8),
            anchor="w",
        ).pack(fill="x", pady=(0, 10))

        d_btns = tk.Frame(c_data, bg=COLORS["bg_elevated"])
        d_btns.pack(fill="x")
        self._make_action_btn(d_btns, "Open Data Folder", lambda: open_folder(DATA_DIR)).pack(side="left", padx=(0, 8))
        self._make_action_btn(d_btns, "Export JSON Backup", self._export_json_backup).pack(side="left", padx=(0, 8))
        self._make_action_btn(d_btns, "Load Sample Tasks", self._load_samples).pack(side="left")

    def _refresh_settings_tab(self) -> None:
        self._opacity_var.set(self.db.get_float_setting("opacity", 0.90))
        self._width_var.set(self.db.get_int_setting("widget_width", 352))
        self._time_fmt_var.set(self.db.get_setting("time_format", "12h"))
        self._topmost_var.set(self.db.get_bool_setting("always_on_top", False))
        self._overdue_var.set(self.db.get_bool_setting("highlight_overdue", True))
        self._notify_var.set(self.db.get_bool_setting("notify_enabled", True))
        self._sound_var.set(self.db.get_bool_setting("notify_sound", False))

        self._gs_enabled_var.set(self.db.get_bool_setting("google_sync_enabled", False))
        self._gs_url_var.set(self.db.get_setting("google_script_url", ""))
        self._gs_key_var.set(self.db.get_setting("google_api_key", ""))
        self._gs_list_var.set(self.db.get_setting("google_list_name", "My Tasks"))
        self._gs_interval_var.set(f"{self.db.get_int_setting('google_sync_interval', 60)}s")
        cur_dis = self.db.get_setting("google_dismiss_behavior", "delete")
        self._gs_dismiss_var.set(self._gs_dismiss_rev.get(cur_dis, "Delete from Google Tasks"))

        status_txt = self.db.get_setting("google_last_status", "Not configured")
        if not self.db.get_bool_setting("google_sync_enabled", False):
            self.update_google_sync_status("off", status_txt)
        elif status_txt.startswith("Error"):
            self.update_google_sync_status("error", status_txt)
        elif status_txt.startswith("Synced"):
            self.update_google_sync_status("ok", status_txt)
        else:
            self.update_google_sync_status("ready", status_txt)

        self._op_val_lbl.configure(text=f"{int(round(self._opacity_var.get() * 100))}%")
        self._wd_val_lbl.configure(text=f"{self._width_var.get()}px")

        enabled = is_startup_enabled()
        if enabled:
            self._startup_badge.configure(text="Enabled", bg=COLORS["done_bg"], fg=COLORS["done"])
            self._startup_toggle_btn.configure(text="Disable Startup")
        else:
            self._startup_badge.configure(text="Disabled", bg=COLORS["bg_input"], fg=COLORS["text_muted"])
            self._startup_toggle_btn.configure(text="Enable Startup")

    def _save_appearance(self) -> None:
        op = max(0.60, min(1.00, float(self._opacity_var.get())))
        wd = max(300, min(460, int(self._width_var.get())))
        self._op_val_lbl.configure(text=f"{int(round(op * 100))}%")
        self._wd_val_lbl.configure(text=f"{wd}px")
        self.db.set_setting("opacity", f"{op:.2f}")
        self.db.set_setting("widget_width", wd)
        self.db.set_setting("time_format", self._time_fmt_var.get())
        self.db.set_setting("always_on_top", self._topmost_var.get())
        self.widget.apply_settings()

    def _save_notifications(self) -> None:
        self.db.set_setting("highlight_overdue", self._overdue_var.get())
        self.db.set_setting("notify_enabled", self._notify_var.get())
        self.db.set_setting("notify_sound", self._sound_var.get())
        self.widget.apply_settings()

    def update_google_sync_status(self, state: str, message: str) -> None:
        if not hasattr(self, "_gs_badge"):
            return
        palette = {
            "ok": ("Connected", COLORS["done_bg"], COLORS["done"]),
            "syncing": ("Syncing…", COLORS["accent_soft"], COLORS["accent_text"]),
            "error": ("Error", COLORS["dismiss_bg"], COLORS["dismiss"]),
            "ready": ("Enabled", COLORS["exam_bg"], COLORS["exam"]),
            "off": ("Off", COLORS["bg_input"], COLORS["text_muted"]),
        }
        badge_txt, bg, fg = palette.get(state, palette["off"])
        self._gs_badge.configure(text=badge_txt, bg=bg, fg=fg)
        self._gs_status_lbl.configure(
            text=message, fg=COLORS["dismiss"] if state == "error" else COLORS["text_secondary"]
        )

    def _save_google_settings(self) -> tuple[str, str, str]:
        url = self._gs_url_var.get().strip()
        key = self._gs_key_var.get().strip()
        list_name = self._gs_list_var.get().strip() or "DayPulse"
        raw_int = self._gs_interval_var.get().rstrip("s").strip()
        try:
            interval = max(30, min(600, int(raw_int)))
        except ValueError:
            interval = 60
        dismiss_behavior = self._gs_dismiss_map.get(self._gs_dismiss_var.get(), "delete")

        prev_list = self.db.get_setting("google_list_name", "My Tasks").strip() or "My Tasks"
        if list_name.lower() != prev_list.lower():
            self.db.reset_google_links_for_list_change()

        self.db.set_setting("google_sync_enabled", self._gs_enabled_var.get())
        self.db.set_setting("google_script_url", url)
        self.db.set_setting("google_api_key", key)
        self.db.set_setting("google_list_name", list_name)
        self.db.set_setting("google_sync_interval", interval)
        self.db.set_setting("google_dismiss_behavior", dismiss_behavior)
        return url, key, list_name

    def _save_and_test_google(self) -> None:
        url, key, list_name = self._save_google_settings()
        if not url or not key:
            self.update_google_sync_status("error", "Enter both Web App URL and Secret Key first.")
            return
        self.update_google_sync_status("syncing", "Testing connection to Google Apps Script…")

        def _worker() -> None:
            try:
                res = test_connection(url, key, list_name)
                title = str(res.get("listTitle") or list_name)
                self.after(0, lambda: self._on_google_test_ok(title))
            except Exception as exc:
                err = str(exc)
                self.after(0, lambda: self.update_google_sync_status("error", f"Error: {err}"))

        threading.Thread(target=_worker, name="DayPulseGoogleTest", daemon=True).start()

    def _on_google_test_ok(self, list_title: str) -> None:
        self.db.set_setting("google_last_status", f"Connected to '{list_title}'")
        self.update_google_sync_status("ok", f"Connected to Google Tasks list '{list_title}'")
        if self._gs_enabled_var.get():
            self.widget.trigger_google_sync(force=True)

    def _sync_google_now(self) -> None:
        self._save_google_settings()
        self.widget.trigger_google_sync(force=True)

    def _copy_apps_script(self) -> None:
        try:
            code = APPS_SCRIPT_PATH.read_text(encoding="utf-8")
            self.clipboard_clear()
            self.clipboard_append(code)
            self.update_google_sync_status(
                "ready", "Copied Code.gs to clipboard — paste it at script.google.com!"
            )
        except OSError as exc:
            self.update_google_sync_status("error", f"Could not read Code.gs: {exc}")

    def _toggle_startup(self) -> None:
        if is_startup_enabled():
            ok, msg = disable_startup()
        else:
            ok, msg = enable_startup()
        self._startup_msg_lbl.configure(
            text=msg, fg=COLORS["done"] if ok else COLORS["dismiss"]
        )
        self._refresh_settings_tab()

    def _export_json_backup(self) -> None:
        dest = filedialog.asksaveasfilename(
            parent=self,
            title="Export JSON Backup",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            initialfile=f"daypulse_backup_{date.today().isoformat()}.json",
        )
        if not dest:
            return
        self.db.export_json(dest)
        messagebox.showinfo("Backup Saved", f"Exported full local backup to:\n{dest}", parent=self)

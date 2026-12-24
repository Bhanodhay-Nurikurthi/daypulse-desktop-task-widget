"""Modal dark-mode dialog for creating and editing scheduled tasks."""

from __future__ import annotations

import calendar
import tkinter as tk
from datetime import date, timedelta
from tkinter import ttk
from typing import Callable

from .config import (
    COLORS,
    FONT_FAMILY,
    MONTH_NAMES,
    WEEKDAY_NAMES,
    format_time_display,
    parse_time_input,
)
from .models import Task
from .win_utils import (
    apply_win11_window_style,
    detach_standalone_window,
    ensure_app_icon,
)


class TaskDialog(tk.Toplevel):
    """Add/Edit task dialog supporting Daily, Weekly, Yearly, One-time + optional time."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        task: Task | None = None,
        time_format: str = "12h",
        on_save: Callable[[Task], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.withdraw()
        self.task = task
        self.time_format = time_format
        self.on_save = on_save
        self.result: Task | None = None

        is_edit = task is not None
        self.title("Edit Task" if is_edit else "New Task")
        self.configure(bg=COLORS["bg"])
        self.resizable(False, False)
        parent_is_widget_root = isinstance(parent, tk.Tk)
        if not parent_is_widget_root:
            self.transient(parent.winfo_toplevel())
        self.grab_set()

        try:
            self.iconbitmap(str(ensure_app_icon()))
        except Exception:
            pass

        today = date.today()
        self._title_var = tk.StringVar(value=task.title if task else "")
        self._notes_var = tk.StringVar(value=task.notes if task else "")
        self._recurrence_var = tk.StringVar(value=task.recurrence_type if task else "daily")
        self._active_var = tk.BooleanVar(value=task.is_active if task else True)
        self._exam_exception_var = tk.BooleanVar(
            value=task.exam_mode_exception if task else False
        )

        # Weekly toggles
        initial_days = set(task.weekly_days) if (task and task.weekly_days) else {today.weekday()}
        self._weekly_vars: list[tk.BooleanVar] = [
            tk.BooleanVar(value=(i in initial_days)) for i in range(7)
        ]

        # Yearly fields
        init_month = (task.yearly_month if (task and task.yearly_month) else today.month)
        init_day = (task.yearly_day if (task and task.yearly_day) else today.day)
        self._month_var = tk.StringVar(value=MONTH_NAMES[max(1, min(12, init_month)) - 1])
        self._day_var = tk.StringVar(value=str(init_day))

        # One-time date
        init_once = (task.one_time_date if (task and task.one_time_date) else today.isoformat())
        self._once_var = tk.StringVar(value=init_once)

        # Optional time
        init_time = (
            format_time_display(task.scheduled_time, self.time_format)
            if (task and task.scheduled_time)
            else ""
        )
        self._time_var = tk.StringVar(value=init_time)
        self._error_var = tk.StringVar(value="")

        self._style_ttk()
        self._build_ui()
        self._update_schedule_panel()

        self.bind("<Escape>", lambda _e: self._cancel())
        self.update_idletasks()

        w = 468
        h = self.winfo_reqheight()
        # Center relative to screen/parent
        try:
            px = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
            py = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        except Exception:
            px, py = 200, 160
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        px = max(20, min(px, sw - w - 20))
        py = max(20, min(py, sh - h - 48))
        self.geometry(f"{w}x{h}+{px}+{py}")

        self.deiconify()
        if isinstance(parent, tk.Tk):
            detach_standalone_window(self)
        apply_win11_window_style(self, toolwindow=False, rounded=True, dark_titlebar=True)
        self.lift()
        self._title_entry.focus_set()
        self._title_entry.icursor("end")

    def _style_ttk(self) -> None:
        style = ttk.Style(self)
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
            selectbackground=[("readonly", COLORS["accent_soft"])],
            selectforeground=[("readonly", COLORS["text"])],
        )

    def _make_entry(self, parent, var: tk.StringVar, width: int = 30) -> tk.Entry:
        entry = tk.Entry(
            parent,
            textvariable=var,
            width=width,
            bg=COLORS["bg_input"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            relief="flat",
            font=(FONT_FAMILY, 10),
            highlightthickness=1,
            highlightbackground=COLORS["border"],
            highlightcolor=COLORS["border_focus"],
        )
        return entry

    def _build_ui(self) -> None:
        root = tk.Frame(self, bg=COLORS["bg"], padx=22, pady=18)
        root.pack(fill="both", expand=True)

        # Header
        tk.Label(
            root,
            text="Edit task" if self.task else "Create new task",
            bg=COLORS["bg"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 14, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            root,
            text="Choose a schedule and optionally set a specific reminder time.",
            bg=COLORS["bg"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 9),
            anchor="w",
        ).pack(fill="x", pady=(2, 14))

        # Task Name
        tk.Label(
            root,
            text="TASK NAME",
            bg=COLORS["bg"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        self._title_entry = self._make_entry(root, self._title_var)
        self._title_entry.pack(fill="x", ipady=6)
        self._title_entry.bind("<Return>", lambda _e: self._submit())

        # Notes
        tk.Label(
            root,
            text="NOTES (OPTIONAL)",
            bg=COLORS["bg"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(12, 4))
        notes_entry = self._make_entry(root, self._notes_var)
        notes_entry.pack(fill="x", ipady=5)

        # Recurrence Type selector pills
        tk.Label(
            root,
            text="SCHEDULE",
            bg=COLORS["bg"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(14, 6))

        pill_bar = tk.Frame(root, bg=COLORS["bg_input"], padx=3, pady=3)
        pill_bar.pack(fill="x")
        self._rec_buttons: dict[str, tk.Label] = {}
        options = [
            ("daily", "Daily"),
            ("weekly", "Weekly"),
            ("yearly", "Yearly"),
            ("once", "One-time"),
        ]
        for key, label in options:
            btn = tk.Label(
                pill_bar,
                text=label,
                font=(FONT_FAMILY, 9, "bold"),
                pady=6,
                cursor="hand2",
                anchor="center",
            )
            btn.pack(side="left", fill="x", expand=True, padx=2)
            btn.bind("<Button-1>", lambda _e, k=key: self._select_recurrence(k))
            self._rec_buttons[key] = btn

        # Dynamic schedule panel
        self._schedule_card = tk.Frame(
            root,
            bg=COLORS["bg_elevated"],
            padx=12,
            pady=12,
            highlightthickness=1,
            highlightbackground=COLORS["border_subtle"],
        )
        self._schedule_card.pack(fill="x", pady=(8, 0))

        # Optional Time section
        time_hdr = tk.Frame(root, bg=COLORS["bg"])
        time_hdr.pack(fill="x", pady=(14, 4))
        tk.Label(
            time_hdr,
            text="TIME (OPTIONAL)",
            bg=COLORS["bg"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 8, "bold"),
        ).pack(side="left")

        hint_text = "e.g. 07:00 AM or 18:30 (leave blank for anytime)"
        tk.Label(
            time_hdr,
            text=hint_text,
            bg=COLORS["bg"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
        ).pack(side="right")

        time_row = tk.Frame(root, bg=COLORS["bg"])
        time_row.pack(fill="x")
        time_entry = self._make_entry(time_row, self._time_var, width=18)
        time_entry.pack(side="left", ipady=5)
        time_entry.bind("<Return>", lambda _e: self._submit())

        clear_btn = tk.Label(
            time_row,
            text="Clear",
            bg=COLORS["bg_button"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 8, "bold"),
            padx=10,
            pady=5,
            cursor="hand2",
        )
        clear_btn.pack(side="left", padx=(8, 0))
        clear_btn.bind("<Button-1>", lambda _e: self._time_var.set(""))
        clear_btn.bind("<Enter>", lambda _e: clear_btn.configure(bg=COLORS["bg_button_hover"]))
        clear_btn.bind("<Leave>", lambda _e: clear_btn.configure(bg=COLORS["bg_button"]))

        # Quick time preset chips
        presets = ["07:00", "09:00", "13:00", "18:30", "21:00"]
        preset_row = tk.Frame(root, bg=COLORS["bg"])
        preset_row.pack(fill="x", pady=(7, 0))
        tk.Label(
            preset_row,
            text="Quick:",
            bg=COLORS["bg"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
        ).pack(side="left", padx=(0, 6))
        for p_24 in presets:
            display = format_time_display(p_24, self.time_format)
            chip = tk.Label(
                preset_row,
                text=display,
                bg=COLORS["bg_elevated"],
                fg=COLORS["time"],
                font=(FONT_FAMILY, 8),
                padx=7,
                pady=3,
                cursor="hand2",
                highlightthickness=1,
                highlightbackground=COLORS["border_subtle"],
            )
            chip.pack(side="left", padx=(0, 5))
            chip.bind("<Button-1>", lambda _e, d=display: self._time_var.set(d))
            chip.bind("<Enter>", lambda _e, c=chip: c.configure(bg=COLORS["time_bg"]))
            chip.bind("<Leave>", lambda _e, c=chip: c.configure(bg=COLORS["bg_elevated"]))

        # Exceptional Exam Mode checkbox
        exam_box = tk.Frame(
            root,
            bg=COLORS["bg_elevated"],
            padx=10,
            pady=8,
            highlightthickness=1,
            highlightbackground=COLORS["border_subtle"],
        )
        exam_box.pack(fill="x", pady=(12, 0))
        exam_chk = tk.Checkbutton(
            exam_box,
            text="Exceptional Exam Mode",
            variable=self._exam_exception_var,
            bg=COLORS["bg_elevated"],
            fg=COLORS["exam"],
            selectcolor=COLORS["bg_input"],
            activebackground=COLORS["bg_elevated"],
            activeforeground=COLORS["exam"],
            font=(FONT_FAMILY, 9, "bold"),
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        exam_chk.pack(anchor="w")
        tk.Label(
            exam_box,
            text="Keep this task visible on the widget even when Exam Mode is ON.",
            bg=COLORS["bg_elevated"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 8),
            anchor="w",
        ).pack(fill="x", padx=(22, 0))

        # Active toggle when editing
        if self.task is not None:
            active_chk = tk.Checkbutton(
                root,
                text="Task is active (shows up on schedule)",
                variable=self._active_var,
                bg=COLORS["bg"],
                fg=COLORS["text_secondary"],
                selectcolor=COLORS["bg_input"],
                activebackground=COLORS["bg"],
                activeforeground=COLORS["text"],
                font=(FONT_FAMILY, 9),
                bd=0,
                highlightthickness=0,
            )
            active_chk.pack(anchor="w", pady=(12, 0))

        # Validation error label
        err_lbl = tk.Label(
            root,
            textvariable=self._error_var,
            bg=COLORS["bg"],
            fg=COLORS["dismiss"],
            font=(FONT_FAMILY, 9),
            anchor="w",
            wraplength=420,
            justify="left",
        )
        err_lbl.pack(fill="x", pady=(10, 0))

        # Action footer
        footer = tk.Frame(root, bg=COLORS["bg"])
        footer.pack(fill="x", pady=(10, 0))

        cancel_btn = tk.Label(
            footer,
            text="Cancel",
            bg=COLORS["bg_button"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 9, "bold"),
            padx=16,
            pady=8,
            cursor="hand2",
        )
        cancel_btn.pack(side="right", padx=(8, 0))
        cancel_btn.bind("<Button-1>", lambda _e: self._cancel())
        cancel_btn.bind("<Enter>", lambda _e: cancel_btn.configure(bg=COLORS["bg_button_hover"]))
        cancel_btn.bind("<Leave>", lambda _e: cancel_btn.configure(bg=COLORS["bg_button"]))

        save_btn = tk.Label(
            footer,
            text="Save Changes" if self.task else "Create Task",
            bg=COLORS["accent"],
            fg="#FFFFFF",
            font=(FONT_FAMILY, 9, "bold"),
            padx=18,
            pady=8,
            cursor="hand2",
        )
        save_btn.pack(side="right")
        save_btn.bind("<Button-1>", lambda _e: self._submit())
        save_btn.bind("<Enter>", lambda _e: save_btn.configure(bg=COLORS["accent_hover"]))
        save_btn.bind("<Leave>", lambda _e: save_btn.configure(bg=COLORS["accent"]))

    def _select_recurrence(self, rec: str) -> None:
        self._recurrence_var.set(rec)
        self._error_var.set("")
        self._update_schedule_panel()

    def _refresh_rec_pills(self) -> None:
        selected = self._recurrence_var.get()
        for key, btn in self._rec_buttons.items():
            if key == selected:
                btn.configure(bg=COLORS["accent"], fg="#FFFFFF")
            else:
                btn.configure(bg=COLORS["bg_input"], fg=COLORS["text_secondary"])

    def _update_schedule_panel(self) -> None:
        self._refresh_rec_pills()
        for child in self._schedule_card.winfo_children():
            child.destroy()

        rec = self._recurrence_var.get()
        if rec == "daily":
            tk.Label(
                self._schedule_card,
                text="Repeats every day. Tracked in Daily Habit Streaks.",
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_secondary"],
                font=(FONT_FAMILY, 9),
                anchor="w",
            ).pack(fill="x")

        elif rec == "weekly":
            tk.Label(
                self._schedule_card,
                text="Repeat on days:",
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_secondary"],
                font=(FONT_FAMILY, 9),
                anchor="w",
            ).pack(fill="x", pady=(0, 8))

            days_row = tk.Frame(self._schedule_card, bg=COLORS["bg_elevated"])
            days_row.pack(fill="x")

            day_labels: list[tk.Label] = []

            def _paint_day(idx: int) -> None:
                lbl = day_labels[idx]
                active = self._weekly_vars[idx].get()
                lbl.configure(
                    bg=COLORS["accent"] if active else COLORS["bg_input"],
                    fg="#FFFFFF" if active else COLORS["text_secondary"],
                    highlightbackground=COLORS["accent"] if active else COLORS["border"],
                )

            def _toggle_day(idx: int) -> None:
                self._weekly_vars[idx].set(not self._weekly_vars[idx].get())
                _paint_day(idx)

            for i, name in enumerate(WEEKDAY_NAMES):
                lbl = tk.Label(
                    days_row,
                    text=name,
                    font=(FONT_FAMILY, 9, "bold"),
                    pady=6,
                    cursor="hand2",
                    highlightthickness=1,
                    anchor="center",
                )
                lbl.pack(side="left", fill="x", expand=True, padx=2)
                lbl.bind("<Button-1>", lambda _e, idx=i: _toggle_day(idx))
                day_labels.append(lbl)
                _paint_day(i)

        elif rec == "yearly":
            row = tk.Frame(self._schedule_card, bg=COLORS["bg_elevated"])
            row.pack(fill="x")
            tk.Label(
                row,
                text="Month:",
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_secondary"],
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 6))
            month_cb = ttk.Combobox(
                row,
                textvariable=self._month_var,
                values=MONTH_NAMES,
                state="readonly",
                width=14,
                style="Dark.TCombobox",
                font=(FONT_FAMILY, 9),
            )
            month_cb.pack(side="left", padx=(0, 16))

            tk.Label(
                row,
                text="Day:",
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_secondary"],
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 6))
            day_cb = ttk.Combobox(
                row,
                textvariable=self._day_var,
                values=[str(d) for d in range(1, 32)],
                state="readonly",
                width=6,
                style="Dark.TCombobox",
                font=(FONT_FAMILY, 9),
            )
            day_cb.pack(side="left")

            tk.Label(
                self._schedule_card,
                text="Triggers once every year (Feb 29 runs on Feb 28 in non-leap years).",
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_muted"],
                font=(FONT_FAMILY, 8),
                anchor="w",
            ).pack(fill="x", pady=(8, 0))

        elif rec == "once":
            row = tk.Frame(self._schedule_card, bg=COLORS["bg_elevated"])
            row.pack(fill="x")
            tk.Label(
                row,
                text="Date (YYYY-MM-DD):",
                bg=COLORS["bg_elevated"],
                fg=COLORS["text_secondary"],
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 8))
            date_entry = self._make_entry(row, self._once_var, width=14)
            date_entry.pack(side="left", ipady=4)

            presets = [
                ("Today", date.today()),
                ("Tomorrow", date.today() + timedelta(days=1)),
                ("+1 Wk", date.today() + timedelta(days=7)),
            ]
            quick_row = tk.Frame(self._schedule_card, bg=COLORS["bg_elevated"])
            quick_row.pack(fill="x", pady=(8, 0))
            for lbl_txt, d_obj in presets:
                chip = tk.Label(
                    quick_row,
                    text=lbl_txt,
                    bg=COLORS["bg_button"],
                    fg=COLORS["text_secondary"],
                    font=(FONT_FAMILY, 8),
                    padx=8,
                    pady=3,
                    cursor="hand2",
                )
                chip.pack(side="left", padx=(0, 6))
                chip.bind("<Button-1>", lambda _e, s=d_obj.isoformat(): self._once_var.set(s))
                chip.bind("<Enter>", lambda _e, c=chip: c.configure(bg=COLORS["bg_button_hover"]))
                chip.bind("<Leave>", lambda _e, c=chip: c.configure(bg=COLORS["bg_button"]))

            self._past_note = tk.Label(
                self._schedule_card,
                text="",
                bg=COLORS["bg_elevated"],
                fg=COLORS["postponed"],
                font=(FONT_FAMILY, 8),
                anchor="w",
            )
            self._past_note.pack(fill="x", pady=(6, 0))

            def _check_past(*_args):
                try:
                    d_val = date.fromisoformat(self._once_var.get().strip())
                    if d_val < date.today():
                        self._past_note.configure(
                            text=f"Past date — will appear immediately as postponed from {d_val.isoformat()}."
                        )
                    else:
                        self._past_note.configure(text="")
                except ValueError:
                    self._past_note.configure(text="")

            self._once_var.trace_add("write", _check_past)
            _check_past()

        self.update_idletasks()
        new_h = self.winfo_reqheight()
        cur_w = max(468, self.winfo_width())
        self.geometry(f"{cur_w}x{new_h}")

    def _submit(self) -> None:
        title = self._title_var.get().strip()
        if not title:
            self._error_var.set("Please enter a task name.")
            return

        notes = self._notes_var.get().strip()
        rec = self._recurrence_var.get()

        try:
            sched_time = parse_time_input(self._time_var.get())
        except ValueError as exc:
            self._error_var.set(str(exc))
            return

        weekly_days: list[int] = []
        yearly_month: int | None = None
        yearly_day: int | None = None
        one_time_date: str | None = None

        if rec == "weekly":
            weekly_days = [i for i, v in enumerate(self._weekly_vars) if v.get()]
            if not weekly_days:
                self._error_var.set("Select at least one day of the week.")
                return
        elif rec == "yearly":
            try:
                yearly_month = MONTH_NAMES.index(self._month_var.get()) + 1
            except ValueError:
                self._error_var.set("Choose a valid month.")
                return
            try:
                yearly_day = int(self._day_var.get())
            except ValueError:
                self._error_var.set("Choose a valid day of the month.")
                return
            # Validate day against leap-year max (allowing Feb 29).
            max_day = calendar.monthrange(2024, yearly_month)[1]
            if not (1 <= yearly_day <= max_day):
                self._error_var.set(
                    f"{MONTH_NAMES[yearly_month - 1]} only has up to {max_day} days."
                )
                return
        elif rec == "once":
            raw_date = self._once_var.get().strip()
            try:
                parsed_date = date.fromisoformat(raw_date)
            except ValueError:
                self._error_var.set("Enter a valid date in YYYY-MM-DD format.")
                return
            one_time_date = parsed_date.isoformat()

        saved = Task(
            id=self.task.id if self.task else None,
            title=title,
            notes=notes,
            recurrence_type=rec,  # type: ignore[arg-type]
            weekly_days=weekly_days,
            yearly_month=yearly_month,
            yearly_day=yearly_day,
            one_time_date=one_time_date,
            scheduled_time=sched_time,
            is_active=self._active_var.get() if self.task else True,
            exam_mode_exception=bool(self._exam_exception_var.get()),
            created_date=self.task.created_date if self.task else date.today().isoformat(),
        )
        self.result = saved
        if self.on_save:
            self.on_save(saved)
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()

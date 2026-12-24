"""Subtle frameless dark-mode toast notification popup for timed tasks."""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from .config import COLORS, FONT_FAMILY
from .win_utils import apply_win11_window_style, get_work_area, play_subtle_sound


class ToastManager:
    """Stacks sleek non-intrusive bottom-right notifications that auto-dismiss."""

    TOAST_WIDTH = 336
    GAP = 10

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self._active: list[tk.Toplevel] = []

    def show_toast(
        self,
        title: str,
        subtitle: str,
        *,
        play_sound: bool = False,
        on_done: Callable[[], None] | None = None,
        on_dismiss: Callable[[], None] | None = None,
        on_open: Callable[[], None] | None = None,
        duration_ms: int = 8500,
    ) -> None:
        if play_sound:
            play_subtle_sound()

        toast = tk.Toplevel(self.root)
        toast.withdraw()
        toast.overrideredirect(True)
        toast.configure(bg=COLORS["bg_toast"])
        toast.attributes("-topmost", True)
        toast.attributes("-alpha", 0.96)

        outer = tk.Frame(
            toast,
            bg=COLORS["bg_toast"],
            highlightthickness=1,
            highlightbackground=COLORS["border"],
        )
        outer.pack(fill="both", expand=True)

        accent_bar = tk.Frame(outer, bg=COLORS["accent"], width=4)
        accent_bar.pack(side="left", fill="y")

        body = tk.Frame(outer, bg=COLORS["bg_toast"], padx=14, pady=12)
        body.pack(side="left", fill="both", expand=True)

        top_row = tk.Frame(body, bg=COLORS["bg_toast"])
        top_row.pack(fill="x")

        tk.Label(
            top_row,
            text="TASK DUE",
            bg=COLORS["bg_toast"],
            fg=COLORS["accent_text"],
            font=(FONT_FAMILY, 8, "bold"),
        ).pack(side="left")

        closed = {"done": False}
        timer_id: list[str | None] = [None]

        def close_toast() -> None:
            if closed["done"]:
                return
            closed["done"] = True
            if timer_id[0]:
                try:
                    toast.after_cancel(timer_id[0])
                except tk.TclError:
                    pass
            if toast in self._active:
                self._active.remove(toast)
            try:
                toast.destroy()
            except tk.TclError:
                pass
            self._reposition_all()

        close_btn = tk.Label(
            top_row,
            text="×",
            bg=COLORS["bg_toast"],
            fg=COLORS["text_muted"],
            font=(FONT_FAMILY, 12),
            cursor="hand2",
            padx=4,
        )
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: close_toast())
        close_btn.bind("<Enter>", lambda _e: close_btn.configure(fg=COLORS["text"]))
        close_btn.bind("<Leave>", lambda _e: close_btn.configure(fg=COLORS["text_muted"]))

        tk.Label(
            body,
            text=title,
            bg=COLORS["bg_toast"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 10, "bold"),
            anchor="w",
            justify="left",
            wraplength=self.TOAST_WIDTH - 48,
        ).pack(fill="x", pady=(3, 1))

        tk.Label(
            body,
            text=subtitle,
            bg=COLORS["bg_toast"],
            fg=COLORS["text_secondary"],
            font=(FONT_FAMILY, 9),
            anchor="w",
            justify="left",
        ).pack(fill="x")

        if on_done or on_dismiss or on_open:
            btn_row = tk.Frame(body, bg=COLORS["bg_toast"])
            btn_row.pack(fill="x", pady=(10, 0))

            if on_done:
                def _handle_done():
                    close_toast()
                    on_done()
                b_done = tk.Label(
                    btn_row,
                    text="Done",
                    bg=COLORS["done_bg"],
                    fg=COLORS["done"],
                    font=(FONT_FAMILY, 8, "bold"),
                    padx=10,
                    pady=4,
                    cursor="hand2",
                    highlightthickness=1,
                    highlightbackground=COLORS["done_border"],
                )
                b_done.pack(side="left", padx=(0, 6))
                b_done.bind("<Button-1>", lambda _e: _handle_done())
                b_done.bind("<Enter>", lambda _e: b_done.configure(bg=COLORS["done_bg_hover"]))
                b_done.bind("<Leave>", lambda _e: b_done.configure(bg=COLORS["done_bg"]))

            if on_dismiss:
                def _handle_dismiss():
                    close_toast()
                    on_dismiss()
                b_dis = tk.Label(
                    btn_row,
                    text="Dismiss",
                    bg=COLORS["dismiss_bg"],
                    fg=COLORS["dismiss"],
                    font=(FONT_FAMILY, 8, "bold"),
                    padx=10,
                    pady=4,
                    cursor="hand2",
                    highlightthickness=1,
                    highlightbackground=COLORS["dismiss_border"],
                )
                b_dis.pack(side="left", padx=(0, 6))
                b_dis.bind("<Button-1>", lambda _e: _handle_dismiss())
                b_dis.bind("<Enter>", lambda _e: b_dis.configure(bg=COLORS["dismiss_bg_hover"]))
                b_dis.bind("<Leave>", lambda _e: b_dis.configure(bg=COLORS["dismiss_bg"]))

            if on_open:
                def _handle_open():
                    close_toast()
                    on_open()
                b_open = tk.Label(
                    btn_row,
                    text="Open",
                    bg=COLORS["bg_button"],
                    fg=COLORS["text_secondary"],
                    font=(FONT_FAMILY, 8),
                    padx=9,
                    pady=4,
                    cursor="hand2",
                )
                b_open.pack(side="right")
                b_open.bind("<Button-1>", lambda _e: _handle_open())
                b_open.bind("<Enter>", lambda _e: b_open.configure(bg=COLORS["bg_button_hover"]))
                b_open.bind("<Leave>", lambda _e: b_open.configure(bg=COLORS["bg_button"]))

        # Pause auto-dismiss on hover
        def _pause(_e=None):
            if timer_id[0]:
                try:
                    toast.after_cancel(timer_id[0])
                except tk.TclError:
                    pass
                timer_id[0] = None

        def _resume(_e=None):
            if not closed["done"] and timer_id[0] is None:
                timer_id[0] = toast.after(3500, close_toast)

        toast.bind("<Enter>", _pause)
        toast.bind("<Leave>", _resume)

        # Keep at most 4 stacked toasts
        while len(self._active) >= 4:
            oldest = self._active.pop(0)
            try:
                oldest.destroy()
            except tk.TclError:
                pass

        self._active.append(toast)
        toast.update_idletasks()
        self._reposition_all()
        toast.deiconify()
        apply_win11_window_style(
            toast, toolwindow=True, rounded=True, dark_titlebar=True, border_hex=COLORS["border"]
        )
        toast.lift()
        timer_id[0] = toast.after(duration_ms, close_toast)

    def _reposition_all(self) -> None:
        _, _, right, bottom = get_work_area()
        y_cursor = bottom - 18
        for toast in reversed(self._active):
            try:
                toast.update_idletasks()
                h = max(toast.winfo_reqheight(), 86)
                w = self.TOAST_WIDTH
                x = right - w - 18
                y = y_cursor - h
                toast.geometry(f"{w}x{h}+{x}+{y}")
                y_cursor = y - self.GAP
            except tk.TclError:
                continue

    def close_all(self) -> None:
        for toast in list(self._active):
            try:
                toast.destroy()
            except tk.TclError:
                pass
        self._active.clear()

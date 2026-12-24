"""Custom dark-mode Canvas charts for completion trends and daily habit streaks."""

from __future__ import annotations

import tkinter as tk

from .config import COLORS, FONT_FAMILY
from .models import TrendBucket


class TrendBarChart(tk.Canvas):
    """Interactive stacked bar chart showing Done / Dismissed / Postponed trends."""

    def __init__(self, master, height: int = 230, **kwargs) -> None:
        super().__init__(
            master,
            height=height,
            bg=COLORS["bg_elevated"],
            highlightthickness=0,
            bd=0,
            **kwargs,
        )
        self._buckets: list[TrendBucket] = []
        self._bar_hitboxes: list[tuple[float, float, TrendBucket]] = []
        self._hovered_idx: int | None = None
        self._tooltip_items: list[int] = []

        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)

    def set_data(self, buckets: list[TrendBucket]) -> None:
        self._buckets = buckets
        self._hovered_idx = None
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        self._bar_hitboxes.clear()
        self._tooltip_items.clear()

        w = self.winfo_width()
        h = self.winfo_height()
        if w < 120 or h < 100:
            return

        pad_left = 36
        pad_right = 18
        pad_top = 24
        pad_bottom = 34

        plot_w = w - pad_left - pad_right
        plot_h = h - pad_top - pad_bottom

        # Legend at top-right
        legend_items = [
            ("Done", COLORS["chart_done"]),
            ("Dismissed", COLORS["chart_dismiss"]),
            ("Postponed", COLORS["chart_postponed"]),
        ]
        lx = w - pad_right
        for label, color in reversed(legend_items):
            txt_id = self.create_text(
                lx,
                11,
                text=label,
                anchor="e",
                fill=COLORS["text_secondary"],
                font=(FONT_FAMILY, 8),
            )
            bbox = self.bbox(txt_id)
            lx = (bbox[0] if bbox else lx - 40) - 6
            self.create_rectangle(lx - 8, 7, lx, 15, fill=color, outline="")
            lx -= 20

        if not self._buckets:
            self.create_text(
                w / 2,
                h / 2,
                text="No activity data yet",
                fill=COLORS["text_muted"],
                font=(FONT_FAMILY, 10),
            )
            return

        max_total = max((b.done + b.dismissed + b.postponed for b in self._buckets), default=0)
        if max_total <= 0:
            y_max = 4
        elif max_total <= 4:
            y_max = 4
        else:
            step = max(1, (max_total + 3) // 4)
            y_max = step * 4

        # Horizontal gridlines + Y labels
        for i in range(5):
            frac = i / 4.0
            y = pad_top + plot_h * (1.0 - frac)
            val = int(round(y_max * frac))
            self.create_line(
                pad_left,
                y,
                w - pad_right,
                y,
                fill=COLORS["chart_grid"],
                dash=() if i == 0 else (2, 3),
            )
            self.create_text(
                pad_left - 8,
                y,
                text=str(val),
                anchor="e",
                fill=COLORS["text_muted"],
                font=(FONT_FAMILY, 8),
            )

        n = len(self._buckets)
        slot_w = plot_w / n
        bar_w = max(8.0, min(34.0, slot_w * 0.56))

        for idx, bucket in enumerate(self._buckets):
            x_center = pad_left + slot_w * (idx + 0.5)
            x0 = x_center - bar_w / 2.0
            x1 = x_center + bar_w / 2.0
            self._bar_hitboxes.append((pad_left + slot_w * idx, pad_left + slot_w * (idx + 1), bucket))

            # Subtle hover highlight column
            if idx == self._hovered_idx:
                self.create_rectangle(
                    pad_left + slot_w * idx + 2,
                    pad_top,
                    pad_left + slot_w * (idx + 1) - 2,
                    pad_top + plot_h,
                    fill="#23283A",
                    outline="",
                )

            # Stacked segments: Done (bottom), Dismissed (middle), Postponed (top)
            y_cursor = pad_top + plot_h
            segments = [
                (bucket.done, COLORS["chart_done"]),
                (bucket.dismissed, COLORS["chart_dismiss"]),
                (bucket.postponed, COLORS["chart_postponed"]),
            ]
            for val, color in segments:
                if val <= 0:
                    continue
                seg_h = (val / y_max) * plot_h
                y_top = y_cursor - seg_h
                gap = 1 if y_cursor < (pad_top + plot_h) else 0
                self.create_rectangle(
                    x0,
                    y_top,
                    x1,
                    y_cursor - gap,
                    fill=color,
                    outline="",
                )
                y_cursor = y_top

            # Thin baseline tick if zero
            if bucket.done + bucket.dismissed + bucket.postponed == 0:
                self.create_rectangle(
                    x0,
                    pad_top + plot_h - 2,
                    x1,
                    pad_top + plot_h,
                    fill=COLORS["border"],
                    outline="",
                )

            # X label (skip every other label on narrow widths when > 10 bars)
            show_label = True
            if n > 10 and w < 560 and idx % 2 == 1 and idx != n - 1:
                show_label = False
            if show_label:
                self.create_text(
                    x_center,
                    pad_top + plot_h + 15,
                    text=bucket.label,
                    fill=COLORS["text"] if idx == self._hovered_idx else COLORS["text_muted"],
                    font=(FONT_FAMILY, 8, "bold" if idx == self._hovered_idx else "normal"),
                )

        if max_total == 0:
            self.create_text(
                pad_left + plot_w / 2,
                pad_top + plot_h / 2 - 4,
                text="Complete or dismiss tasks to populate trend bars",
                fill=COLORS["text_muted"],
                font=(FONT_FAMILY, 9),
            )

        if self._hovered_idx is not None and 0 <= self._hovered_idx < n:
            self._draw_tooltip(self._hovered_idx, w, pad_top)

    def _draw_tooltip(self, idx: int, canvas_w: int, pad_top: int) -> None:
        bucket = self._buckets[idx]
        hit_x0, hit_x1, _ = self._bar_hitboxes[idx]
        center_x = (hit_x0 + hit_x1) / 2.0

        resolved = bucket.done + bucket.dismissed
        rate_str = f"{bucket.completion_rate:.0f}%" if resolved > 0 else "—"
        lines = [
            bucket.full_label,
            f"Done: {bucket.done}   Dismissed: {bucket.dismissed}",
            f"Postponed: {bucket.postponed}   Rate: {rate_str}",
        ]
        tip_w = 196
        tip_h = 56
        tx0 = center_x - tip_w / 2.0
        if tx0 < 8:
            tx0 = 8
        if tx0 + tip_w > canvas_w - 8:
            tx0 = canvas_w - 8 - tip_w
        ty0 = max(2, pad_top - 4)

        self._tooltip_items.append(
            self.create_rectangle(
                tx0,
                ty0,
                tx0 + tip_w,
                ty0 + tip_h,
                fill="#0F1117",
                outline=COLORS["border"],
                width=1,
            )
        )
        self._tooltip_items.append(
            self.create_text(
                tx0 + 10,
                ty0 + 12,
                text=lines[0],
                anchor="w",
                fill=COLORS["text"],
                font=(FONT_FAMILY, 8, "bold"),
            )
        )
        self._tooltip_items.append(
            self.create_text(
                tx0 + 10,
                ty0 + 29,
                text=lines[1],
                anchor="w",
                fill=COLORS["text_secondary"],
                font=(FONT_FAMILY, 8),
            )
        )
        self._tooltip_items.append(
            self.create_text(
                tx0 + 10,
                ty0 + 44,
                text=lines[2],
                anchor="w",
                fill=COLORS["accent_text"],
                font=(FONT_FAMILY, 8),
            )
        )

    def _on_motion(self, event) -> None:
        new_idx: int | None = None
        for idx, (x0, x1, _) in enumerate(self._bar_hitboxes):
            if x0 <= event.x <= x1:
                new_idx = idx
                break
        if new_idx != self._hovered_idx:
            self._hovered_idx = new_idx
            self._draw()

    def _on_leave(self, _event) -> None:
        if self._hovered_idx is not None:
            self._hovered_idx = None
            self._draw()


class HabitDotStrip(tk.Canvas):
    """Compact 7-day status strip for daily habit streaks."""

    DOT_COLORS = {
        "done": COLORS["done"],
        "dismissed": COLORS["dismiss"],
        "postponed": COLORS["postponed"],
        "none": "#2A3040",
    }

    def __init__(self, master, recent_days: list[tuple[str, str]], **kwargs) -> None:
        width = len(recent_days) * 18 + 2
        super().__init__(
            master,
            width=width,
            height=18,
            bg=kwargs.pop("bg", COLORS["bg_elevated"]),
            highlightthickness=0,
            bd=0,
            **kwargs,
        )
        for i, (_day_iso, status) in enumerate(recent_days):
            x0 = i * 18 + 3
            y0 = 3
            fill = self.DOT_COLORS.get(status, "#2A3040")
            self.create_oval(x0, y0, x0 + 12, y0 + 12, fill=fill, outline="")

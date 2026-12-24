"""Configuration constants, paths, palette, and default settings."""

from __future__ import annotations

from pathlib import Path

APP_NAME = "DayPulse"
APP_TITLE = "DayPulse — Desktop Tasks"
APP_MUTEX_NAME = "Local\\DayPulseDesktopTaskWidgetMutex_v1"

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"
DB_PATH = DATA_DIR / "task_widget.db"
ENTRY_PYW = PROJECT_DIR / "app.pyw"
ENTRY_PY = PROJECT_DIR / "app.py"
APPS_SCRIPT_PATH = PROJECT_DIR / "google_apps_script" / "Code.gs"

DEFAULT_SETTINGS: dict[str, str] = {
    "widget_x": "",
    "widget_y": "",
    "widget_width": "352",
    "opacity": "0.90",
    "always_on_top": "0",
    "time_format": "12h",          # "12h" or "24h"
    "highlight_overdue": "1",
    "notify_enabled": "1",
    "notify_sound": "0",
    "last_sync_date": "",
    "sample_prompt_dismissed": "0",
    "exam_mode_enabled": "0",
    # Google Tasks two-way sync via Google Apps Script Web App
    "google_sync_enabled": "0",
    "google_script_url": "",
    "google_api_key": "",
    "google_list_name": "My Tasks",
    "google_sync_interval": "60",
    "google_dismiss_behavior": "delete", # "delete" | "complete" | "keep"
    "google_last_sync": "",
    "google_last_status": "Not configured",
}

# Windows 11 dark glass palette
COLORS = {
    # Surfaces
    "bg": "#13151C",
    "bg_header": "#171A23",
    "bg_elevated": "#1C202B",
    "bg_card": "#1B1F29",
    "bg_card_hover": "#232836",
    "bg_card_overdue": "#251C22",
    "bg_card_overdue_hover": "#2E2128",
    "bg_input": "#12141B",
    "bg_button": "#232735",
    "bg_button_hover": "#2D3345",
    "bg_selected": "#283048",
    "bg_toast": "#1B1E29",

    # Borders
    "border": "#2A3040",
    "border_subtle": "#222735",
    "border_focus": "#6366F1",
    "border_overdue": "#7F3B3B",

    # Text
    "text": "#F1F5F9",
    "text_secondary": "#A0AEC0",
    "text_muted": "#6B7890",

    # Accents
    "accent": "#6366F1",
    "accent_hover": "#818CF8",
    "accent_soft": "#242744",
    "accent_text": "#C7D2FE",

    # Semantic: Done
    "done": "#34D399",
    "done_bg": "#143028",
    "done_bg_hover": "#1B4236",
    "done_border": "#235C49",

    # Semantic: Dismiss
    "dismiss": "#F87171",
    "dismiss_bg": "#2E1C22",
    "dismiss_bg_hover": "#3E232B",
    "dismiss_border": "#5D2B36",

    # Semantic: Postponed
    "postponed": "#C4B5FD",
    "postponed_bg": "#292040",
    "postponed_border": "#42336A",

    # Semantic: Timed / Overdue
    "time": "#93C5FD",
    "time_bg": "#1A273D",
    "overdue": "#FCA5A5",
    "overdue_bg": "#3A1F24",
    "overdue_bar": "#F59E0B",

    # Semantic: Warning / Streak
    "amber": "#FBBF24",
    "amber_bg": "#332712",
    "amber_border": "#6B4F1A",

    # Semantic: Exam Mode
    "exam": "#FCD34D",
    "exam_bg": "#36270E",
    "exam_bg_hover": "#463313",
    "exam_border": "#8F651A",

    # Chart colors
    "chart_done": "#34D399",
    "chart_dismiss": "#F87171",
    "chart_postponed": "#A78BFA",
    "chart_grid": "#252A38",
}

FONT_FAMILY = "Segoe UI"
FONT_DISPLAY = "Segoe UI Variable Display"

WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAY_FULL = [
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
]
MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
MONTH_SHORT = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]


def format_time_display(time_24: str | None, fmt: str = "12h") -> str:
    """Format canonical 'HH:MM' into '07:00 AM' or '07:00'."""
    if not time_24:
        return ""
    try:
        parts = time_24.strip().split(":")
        hour = int(parts[0])
        minute = int(parts[1])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return time_24
    except (ValueError, IndexError):
        return time_24
    if fmt == "24h":
        return f"{hour:02d}:{minute:02d}"
    suffix = "AM" if hour < 12 else "PM"
    hour12 = hour % 12 or 12
    return f"{hour12:02d}:{minute:02d} {suffix}"


def parse_time_input(raw: str) -> str | None:
    """Parse flexible user time input into canonical 'HH:MM' or None.

    Accepts blank (returns None), '18:30', '7:05', '07:00 AM', '6:30 pm', '12:00 am'.
    Raises ValueError on invalid input.
    """
    text = (raw or "").strip()
    if not text:
        return None
    upper = text.upper().replace(".", "")
    is_am = upper.endswith("AM")
    is_pm = upper.endswith("PM")
    if is_am or is_pm:
        core = upper[:-2].strip()
    else:
        core = upper

    if ":" in core:
        parts = core.split(":")
        if len(parts) != 2:
            raise ValueError("Use HH:MM format (e.g., 07:00 AM or 18:30).")
        hour_str, min_str = parts[0].strip(), parts[1].strip()
    else:
        hour_str, min_str = core, "00"

    if not (hour_str.isdigit() and min_str.isdigit()):
        raise ValueError("Time must contain valid numbers (e.g., 07:00 AM or 18:30).")

    hour = int(hour_str)
    minute = int(min_str)
    if not (0 <= minute <= 59):
        raise ValueError("Minutes must be between 00 and 59.")

    if is_am or is_pm:
        if not (1 <= hour <= 12):
            raise ValueError("12-hour clock hour must be between 1 and 12.")
        if is_am:
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    else:
        if not (0 <= hour <= 23):
            raise ValueError("Hour must be between 0 and 23.")

    return f"{hour:02d}:{minute:02d}"

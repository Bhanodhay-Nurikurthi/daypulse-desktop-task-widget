"""Windowless entry point for DayPulse Desktop Task Widget (launch with pythonw.exe)."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure package imports work regardless of current working directory (e.g., Windows Startup).
ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from taskwidget.config import APP_MUTEX_NAME, DB_PATH  # noqa: E402
from taskwidget.database import Database  # noqa: E402
from taskwidget.manage_window import ManageWindow  # noqa: E402
from taskwidget.scheduler import TaskScheduler  # noqa: E402
from taskwidget.widget_window import DesktopWidget  # noqa: E402
from taskwidget.win_utils import acquire_single_instance, enable_dpi_awareness  # noqa: E402


def main() -> int:
    enable_dpi_awareness()
    mutex_handle = acquire_single_instance(APP_MUTEX_NAME)
    if mutex_handle is None:
        # Already running in another process.
        return 0

    db = Database(DB_PATH)
    scheduler = TaskScheduler(db)
    widget = DesktopWidget(db, scheduler)

    manage_holder: list[ManageWindow | None] = [None]

    def open_manage(tab: str = "tasks") -> None:
        existing = manage_holder[0]
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.switch_tab(tab)
                    existing.lift()
                    existing.focus_force()
                    return
            except Exception:
                pass
        win = ManageWindow(widget, db, scheduler, initial_tab=tab)
        manage_holder[0] = win
        widget.bind_manage_window(win)

    widget.set_manage_opener(open_manage)
    widget.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

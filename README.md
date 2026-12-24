# DayPulse — Windows 11 Desktop Task-Manager Widget

A lightweight, offline-first Windows 11 floating desktop task widget built with **Python 3.10+ standard library only** (Tkinter + SQLite + native Windows 11 DWM APIs). **Zero third-party runtime dependencies required.**

## Features

- **Frameless Translucent Dark-Mode Widget**:
  - Native Windows 11 rounded corners and subtle border styling (`DwmSetWindowAttribute`).
  - Hidden from taskbar / Alt+Tab clutter (`WS_EX_TOOLWINDOW`), with a system tray icon to toggle visibility, add a task, open Manage & Stats, or exit.
  - Draggable from the header, empty area, or footer — position is saved across restarts and safely clamped if monitors change.
  - Toggle between **Keep on Desktop** and **Always on Top** (`◇` / `◆` button in the header).
- **Flexible Task Scheduling with Optional Time**:
  - **Daily**, **Weekly** (multi-select days), **Yearly** (month & day; Feb 29 maps to Feb 28 in non-leap years), and **One-time** (single date).
  - Optional time (`07:00 AM`, `18:30`, or leave blank for anytime).
  - Timed tasks are automatically sorted chronologically ahead of untimed tasks.
  - Optional highlighting when a scheduled time passes and subtle bottom-right toast notifications (with quick **Done** / **Dismiss** / **Open** buttons and optional Windows chime).
- **Exam Mode Focus Filter**:
  - Dedicated **Exam Mode** toggle button directly on the widget header bar (highlighted amber state when ON; remembered across restarts).
  - Mark any task as **Exceptional Exam Mode** when creating or editing it.
  - When Exam Mode is **ON**, regular tasks are hidden without being dismissed or deleted (they remain queued and roll over normally at midnight), while Exam Mode tasks stay visible with full Done/Dismiss logging and notifications.
- **Google Tasks Two-Way Sync (Phone Home-Screen Widget)**:
  - Lightweight optional sync via `google_apps_script/Code.gs` on Google Apps Script — **no Google Cloud Console, no `credentials.json`, no 7-day expiry**.
  - Works anywhere on mobile data even when your laptop is off, using the official **Google Tasks** phone app & home-screen widget.
  - Setup takes ~2 minutes from **Manage & Stats → Settings → Google Tasks Two-Way Sync**.
- **Two Explicit Actions per Task**:
  - **Done** logs completion with date/time, updates analytics & streaks, and removes the task from today's widget.
  - **Dismiss** logs dismissal with date/time, updates analytics, and removes the task from today's widget.
  - Includes a brief 4.5-second **Undo** banner to reverse accidental clicks.
- **Automatic Next-Day Postponement (No Duplicates)**:
  - Unfinished tasks automatically carry over across midnight rollover or whenever the laptop wakes/reopens after days away.
  - Badged clearly as `Postponed from YYYY-MM-DD`.
  - Enforced `UNIQUE(task_id)` in `pending_queue` guarantees the same recurring task never duplicates.
- **Manage & Stats Window**:
  - **Tasks Tab**: Create, edit, pause/resume, delete, filter, and search all tasks.
  - **Performance Tab**: Total Done / Dismissed / Postponed KPI cards, overall completion rate, interactive Daily (14-day) & Weekly (8-week) stacked trend chart with hover tooltips, Daily Habit Streaks with 7-day dot strips, and filterable per-task completion history (+ CSV export).
  - **Settings Tab**: Opacity, width, 12h/24h time format, desktop/pinned mode, overdue highlight, notifications & sound, one-click **Windows Startup (`shell:startup`)** toggle, and JSON backup export.
- **Local Offline Persistence**:
  - Stored locally in `data/task_widget.db` (SQLite with WAL mode). No internet connection required.

## Requirements

- **Windows 11** (also works on Windows 10)
- **Python 3.10+** (includes `tkinter`, `sqlite3`, `ctypes` — no `pip install` needed!)
- *(Optional)* `pytest` if you want to run the automated test suite.

## How to Run

### Silent Launch (recommended — no terminal window)
Use `pythonw.exe` with `app.pyw`:

```powershell
%LOCALAPPDATA%\Python\bin\pythonw.exe "C:\path\to\daypulse-desktop-task-widget\app.pyw"
```

Or if `pythonw` in your `PATH` points to your Python installation (not the Windows Store stub):

```powershell
pythonw app.pyw
```

### Launch with Console (for debugging)
```powershell
cd "C:\path\to\daypulse-desktop-task-widget"
python app.py
```
*(If `python` invokes the Microsoft Store stub on your machine, use the full path `%LOCALAPPDATA%\Python\bin\python.exe app.py`.)*

## Add to Windows Startup (`shell:startup`)

You have three easy options to launch automatically with **no terminal window**:

### Option 1: One-click inside the App (Easiest)
1. Click **Manage & Stats** on the widget (or open the `⋮` menu).
2. Go to the **Settings** tab.
3. Under **Windows Startup**, click **Enable Startup**.

### Option 2: PowerShell Helper Script
```powershell
cd "C:\path\to\daypulse-desktop-task-widget"
powershell -ExecutionPolicy Bypass -File .\setup_startup.ps1 -Action enable
```
To check status or remove it later:
```powershell
powershell -ExecutionPolicy Bypass -File .\setup_startup.ps1 -Action status
powershell -ExecutionPolicy Bypass -File .\setup_startup.ps1 -Action disable
```

### Option 3: Manual `shell:startup` Shortcut
1. Press `Win + R`, type `shell:startup`, and press **Enter**.
2. Right-click inside the Startup folder → **New** → **Shortcut**.
3. For **location**, enter:
   ```
   "%LOCALAPPDATA%\Python\bin\pythonw.exe" "C:\path\to\daypulse-desktop-task-widget\app.pyw"
   ```
4. Name it **DayPulse** and click **Finish**.
5. Right-click the new shortcut → **Properties** → set **Start in** to:
   ```
   C:\path\to\daypulse-desktop-task-widget
   ```

## Google Tasks Two-Way Sync Setup (~2 minutes, one-time)

1. Open **Manage & Stats → Settings → Google Tasks Two-Way Sync** and click **Copy Code.gs** (or open `google_apps_script/Code.gs`).
2. Go to https://script.google.com and click **New project**.
3. Replace the default code with the copied script and change `API_KEY` at the top to your own secret phrase.
4. On the left sidebar, click **+** next to **Services**, select **Tasks API**, and click **Add**.
5. Click **Deploy → New deployment**:
   - Type: **Web app**
   - Execute as: **Me**
   - Who has access: **Anyone** *(protected by your `API_KEY`)*
6. Click **Deploy**, authorize your Google account once, and copy the Web app URL (ends in `/exec`).
7. Paste the URL and your `API_KEY` into DayPulse **Settings**, check **Enable automatic two-way sync**, and click **Save & Test**.
8. On your phone, install **Google Tasks** and add the official **Google Tasks widget** to your home screen (uses your default **`My Tasks`** list by default, or change **Google Tasks list name** in Settings to use a separate list like `DayPulse`).

**Notes:**
- Google Tasks stores due **dates only**, so DayPulse keeps your clock times (`07:00 AM`, `18:30`) locally.
- Repeating tasks create one task per due occurrence in Google Tasks; checking it completed on either side completes it in both.
- Deleting a task on either side deletes it on the other (history logs stay preserved in DayPulse).
- Clicking **Dismiss** removes the task from Google Tasks by default (configurable in Settings between **Delete**, **Mark completed**, and **Keep**).

## Project Structure

```
desktop_task_widget/
├── app.pyw                 # Silent windowless entry point (pythonw.exe)
├── app.py                  # CLI entry point
├── setup_startup.ps1       # PowerShell helper for shell:startup
├── README.md               # Documentation & setup guide
├── google_apps_script/
│   └── Code.gs             # Ready-to-paste Google Apps Script bridge
├── data/                   # Created automatically (task_widget.db, daypulse.ico)
├── taskwidget/
│   ├── config.py           # Palette, defaults, paths, time formatting/parsing
│   ├── models.py           # Dataclasses
│   ├── database.py         # SQLite persistence, migrations & JSON backup
│   ├── scheduler.py        # Recurrence, rollover, dedupe, streaks, analytics
│   ├── google_sync.py      # Two-way Google Tasks sync engine (pure stdlib)
│   ├── win_utils.py        # Win11 DWM rounded corners, desktop pinning, startup, tray
│   ├── notifications.py    # Subtle dark toast notifications
│   ├── charts.py           # Interactive Canvas trend chart & habit dot strip
│   ├── task_dialog.py      # Add/Edit task modal dialog
│   ├── manage_window.py    # Manage & Stats window (Tasks, Performance, Settings)
│   └── widget_window.py    # Main frameless translucent desktop widget
└── tests/
    └── test_scheduler.py   # Automated pytest suite
```

## Running Tests

```powershell
pytest -v
```

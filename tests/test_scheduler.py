"""Comprehensive tests for scheduling, rollover, duplicate prevention, streaks, and analytics."""

from __future__ import annotations

import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from taskwidget.config import format_time_display, parse_time_input
from taskwidget.database import Database
from taskwidget.models import Task
from taskwidget.scheduler import TaskScheduler, describe_schedule, is_task_due_on
from taskwidget.win_utils import ensure_app_icon


@pytest.fixture
def env(tmp_path: Path):
    db = Database(tmp_path / "test_tasks.db")
    scheduler = TaskScheduler(db)
    yield db, scheduler, tmp_path
    db.close()


# ---- Time Parsing & Formatting ----

def test_parse_and_format_time():
    assert parse_time_input("") is None
    assert parse_time_input("   ") is None
    assert parse_time_input("07:00 AM") == "07:00"
    assert parse_time_input("7:05 am") == "07:05"
    assert parse_time_input("12:00 am") == "00:00"
    assert parse_time_input("12:30 PM") == "12:30"
    assert parse_time_input("6:30pm") == "18:30"
    assert parse_time_input("18:30") == "18:30"
    assert parse_time_input("9") == "09:00"
    assert parse_time_input("7am") == "07:00"

    assert format_time_display("07:00", "12h") == "07:00 AM"
    assert format_time_display("18:30", "12h") == "06:30 PM"
    assert format_time_display("00:15", "12h") == "12:15 AM"
    assert format_time_display("18:30", "24h") == "18:30"
    assert format_time_display(None, "12h") == ""

    for bad in ("25:00", "13:00 PM", "07:60", "abc", "12:00:00"):
        with pytest.raises(ValueError):
            parse_time_input(bad)


# ---- Recurrence Rules ----

def test_recurrence_rules():
    created = "2026-01-01"
    daily = Task(id=1, title="Hydrate", recurrence_type="daily", created_date=created)
    assert is_task_due_on(daily, date(2026, 1, 1))
    assert is_task_due_on(daily, date(2026, 12, 20))
    assert not is_task_due_on(daily, date(2025, 12, 31))

    # Weekly: Mon (0) and Thu (3)
    weekly = Task(id=2, title="Gym", recurrence_type="weekly", weekly_days=[0, 3], created_date=created)
    assert is_task_due_on(weekly, date(2026, 12, 21))  # Monday
    assert is_task_due_on(weekly, date(2026, 12, 24))  # Thursday
    assert not is_task_due_on(weekly, date(2026, 12, 20))  # Sunday
    assert describe_schedule(weekly) == "Weekly (Mon, Thu)"

    # Yearly: March 29
    yearly = Task(id=3, title="Birthday", recurrence_type="yearly", yearly_month=3, yearly_day=29, created_date=created)
    assert is_task_due_on(yearly, date(2026, 3, 29))
    assert not is_task_due_on(yearly, date(2026, 3, 30))

    # Yearly Feb 29 -> Feb 28 in non-leap year 2026, Feb 29 in leap year 2028
    leap = Task(id=4, title="Leap check", recurrence_type="yearly", yearly_month=2, yearly_day=29, created_date=created)
    assert is_task_due_on(leap, date(2026, 2, 28))
    assert not is_task_due_on(leap, date(2028, 2, 28))
    assert is_task_due_on(leap, date(2028, 2, 29))

    # One-time
    once = Task(id=5, title="Submit tax", recurrence_type="once", one_time_date="2026-12-25", created_date=created)
    assert is_task_due_on(once, date(2026, 12, 25))
    assert not is_task_due_on(once, date(2026, 12, 26))


# ---- Chronological Sorting ----

def test_sorting_timed_ahead_of_untimed(env):
    db, scheduler, _ = env
    today = date(2026, 12, 20)
    now = datetime(2026, 12, 20, 10, 0)

    db.create_task(Task(id=None, title="Untimed A", recurrence_type="daily", created_date=today.isoformat()), now=now)
    db.create_task(Task(id=None, title="Evening task", recurrence_type="daily", scheduled_time="18:30", created_date=today.isoformat()), now=now)
    db.create_task(Task(id=None, title="Morning task", recurrence_type="daily", scheduled_time="07:00", created_date=today.isoformat()), now=now)
    db.create_task(Task(id=None, title="Noon task", recurrence_type="daily", scheduled_time="12:00", created_date=today.isoformat()), now=now)

    scheduler.sync_for_date(today, now)
    items = scheduler.get_pending_items(now)
    assert [it.title for it in items] == [
        "Morning task",
        "Noon task",
        "Evening task",
        "Untimed A",
    ]
    assert items[0].is_overdue is True
    assert items[1].is_overdue is False
    assert items[2].is_overdue is False
    assert items[3].is_overdue is False


# ---- Rollover, Postponement & Duplicate Prevention ----

def test_midnight_rollover_and_no_duplicates(env):
    db, scheduler, _ = env
    d1 = date(2026, 12, 18)
    t_daily = db.create_task(
        Task(id=None, title="Morning walk", recurrence_type="daily", scheduled_time="07:00", created_date=d1.isoformat()),
        now=datetime(2026, 12, 18, 6, 0),
    )
    t_once = db.create_task(
        Task(id=None, title="Pay rent", recurrence_type="once", one_time_date="2026-12-19", created_date=d1.isoformat()),
        now=datetime(2026, 12, 18, 6, 0),
    )

    scheduler.sync_for_date(d1, datetime(2026, 12, 18, 6, 0))
    assert len(scheduler.get_pending_items(datetime(2026, 12, 18, 8, 0))) == 1

    # Skip Dec 19, reopen on Dec 20
    d3 = date(2026, 12, 20)
    scheduler.sync_for_date(d3, datetime(2026, 12, 20, 9, 0))
    items = scheduler.get_pending_items(datetime(2026, 12, 20, 9, 0))
    assert len(items) == 2

    by_id = {it.task_id: it for it in items}
    assert by_id[t_daily.id].is_postponed is True
    assert by_id[t_daily.id].original_due_date == "2026-12-18"
    assert by_id[t_once.id].is_postponed is True
    assert by_id[t_once.id].original_due_date == "2026-12-19"

    postponed_logs_first = db.list_history(status="postponed")
    assert len(postponed_logs_first) == 2

    # Repeated restarts on Dec 20 must NOT duplicate pending tasks or postpone logs!
    scheduler.sync_for_date(d3, datetime(2026, 12, 20, 12, 0))
    scheduler.sync_for_date(d3, datetime(2026, 12, 20, 19, 0))
    assert len(scheduler.get_pending_items(datetime(2026, 12, 20, 19, 0))) == 2
    assert len(db.list_history(status="postponed")) == 2

    # Completing postponed daily task today removes it and prevents reappearing today on restart
    scheduler.resolve_task(t_daily.id, "done", now=datetime(2026, 12, 20, 19, 5))
    scheduler.sync_for_date(d3, datetime(2026, 12, 20, 20, 0))
    remaining = scheduler.get_pending_items(datetime(2026, 12, 20, 20, 0))
    assert [it.task_id for it in remaining] == [t_once.id]

    # Next day (Dec 21): daily task returns freshly (not postponed), one-time stays postponed
    d4 = date(2026, 12, 21)
    scheduler.sync_for_date(d4, datetime(2026, 12, 21, 7, 30))
    items_d4 = {it.task_id: it for it in scheduler.get_pending_items(datetime(2026, 12, 21, 7, 30))}
    assert items_d4[t_daily.id].is_postponed is False
    assert items_d4[t_daily.id].original_due_date == "2026-12-21"
    assert items_d4[t_once.id].is_postponed is True
    assert items_d4[t_once.id].original_due_date == "2026-12-19"


def test_offline_gap_recurring_enqueues_once(env):
    db, scheduler, _ = env
    d_start = date(2026, 12, 10)
    task = db.create_task(
        Task(id=None, title="Read", recurrence_type="daily", created_date=d_start.isoformat()),
        now=datetime(2026, 12, 10, 8, 0),
    )
    scheduler.sync_for_date(d_start, datetime(2026, 12, 10, 8, 0))
    scheduler.resolve_task(task.id, "done", now=datetime(2026, 12, 10, 21, 0))

    # Laptop stays closed until Dec 15
    scheduler.sync_for_date(date(2026, 12, 15), datetime(2026, 12, 15, 9, 0))
    items = scheduler.get_pending_items(datetime(2026, 12, 15, 9, 0))
    assert len(items) == 1
    assert items[0].task_id == task.id
    assert items[0].is_postponed is True
    assert items[0].original_due_date == "2026-12-11"


# ---- Undo, Edit, Pause, Delete ----

def test_undo_and_delete_preserves_history(env):
    db, scheduler, _ = env
    d1 = date(2026, 12, 19)
    d2 = date(2026, 12, 20)
    task = db.create_task(
        Task(id=None, title="Write notes", recurrence_type="daily", scheduled_time="08:00", created_date=d1.isoformat()),
        now=datetime(2026, 12, 19, 7, 0),
    )
    scheduler.sync_for_date(d1, datetime(2026, 12, 19, 7, 0))
    scheduler.sync_for_date(d2, datetime(2026, 12, 20, 9, 0))

    rec = scheduler.resolve_task(task.id, "dismissed", now=datetime(2026, 12, 20, 9, 5))
    assert rec is not None
    assert len(scheduler.get_pending_items(datetime(2026, 12, 20, 9, 5))) == 0

    # Undo restores exact postponed metadata
    assert scheduler.undo_resolution(rec) is True
    items = scheduler.get_pending_items(datetime(2026, 12, 20, 9, 6))
    assert len(items) == 1
    assert items[0].is_postponed is True
    assert items[0].original_due_date == "2026-12-19"
    assert items[0].postpone_count == 1

    # Re-resolve as done, then delete task -> history snapshot survives!
    scheduler.resolve_task(task.id, "done", now=datetime(2026, 12, 20, 9, 10))
    db.delete_task(task.id)
    assert db.get_task(task.id) is None
    done_logs = db.list_history(status="done")
    assert len(done_logs) == 1
    assert done_logs[0].task_name == "Write notes"
    assert done_logs[0].scheduled_time == "08:00"
    assert done_logs[0].task_id is None


def test_edit_pause_and_reschedule_once(env):
    db, scheduler, _ = env
    today = date(2026, 12, 20)
    now = datetime(2026, 12, 20, 10, 0)

    t = db.create_task(
        Task(id=None, title="Old title", recurrence_type="once", one_time_date=today.isoformat(), created_date=today.isoformat()),
        now=now,
    )
    scheduler.sync_single_task(t.id, today, now)
    assert len(scheduler.get_pending_items(now)) == 1

    # Edit title -> reflects immediately on pending queue
    t.title = "New title"
    t.scheduled_time = "14:00"
    db.update_task(t, now=now)
    scheduler.sync_single_task(t.id, today, now)
    it = scheduler.get_pending_items(now)[0]
    assert it.title == "New title"
    assert it.scheduled_time == "14:00"

    # Reschedule to future date -> removed from today's widget
    t.one_time_date = "2026-12-25"
    db.update_task(t, now=now)
    scheduler.sync_single_task(t.id, today, now)
    assert scheduler.get_pending_items(now) == []

    # Pause recurring task removes it from widget
    r = db.create_task(
        Task(id=None, title="Habit", recurrence_type="daily", created_date=today.isoformat()), now=now
    )
    scheduler.sync_single_task(r.id, today, now)
    assert len(scheduler.get_pending_items(now)) == 1
    r.is_active = False
    db.update_task(r, now=now)
    scheduler.sync_single_task(r.id, today, now)
    assert scheduler.get_pending_items(now) == []


# ---- Notifications Deduplication ----

def test_due_notifications_fire_once_per_day(env):
    db, scheduler, _ = env
    today = date(2026, 12, 20)
    t = db.create_task(
        Task(id=None, title="Standup", recurrence_type="daily", scheduled_time="10:00", created_date=today.isoformat()),
        now=datetime(2026, 12, 20, 8, 0),
    )
    scheduler.sync_for_date(today, datetime(2026, 12, 20, 8, 0))
    assert scheduler.get_due_notifications(datetime(2026, 12, 20, 9, 59)) == []

    due = scheduler.get_due_notifications(datetime(2026, 12, 20, 10, 0))
    assert [d.task_id for d in due] == [t.id]

    scheduler.mark_notified(t.id, today)
    assert scheduler.get_due_notifications(datetime(2026, 12, 20, 10, 5)) == []


# ---- Streaks & Analytics ----

def test_streaks_and_analytics_summary(env):
    db, scheduler, tmp_path = env
    start = date(2026, 12, 10)
    habit = db.create_task(
        Task(id=None, title="Meditate", recurrence_type="daily", created_date=start.isoformat()),
        now=datetime(2026, 12, 10, 7, 0),
    )

    # Historical run in chronological order: Dec 12-14 done (3d), Dec 15 missed, Dec 16 dismissed, Dec 18-19 done (2d, alive on Dec 20)
    for d in (date(2026, 12, 12), date(2026, 12, 13), date(2026, 12, 14)):
        scheduler.sync_for_date(d, datetime(d.year, d.month, d.day, 8, 0))
        scheduler.resolve_task(habit.id, "done", now=datetime(d.year, d.month, d.day, 8, 30))

    # Dismiss one on Dec 16 (Dec 15 missed -> rolled over from Dec 15)
    scheduler.sync_for_date(date(2026, 12, 16), datetime(2026, 12, 16, 8, 0))
    scheduler.resolve_task(habit.id, "dismissed", now=datetime(2026, 12, 16, 9, 0))

    for d in (date(2026, 12, 18), date(2026, 12, 19)):
        scheduler.sync_for_date(d, datetime(d.year, d.month, d.day, 8, 0))
        scheduler.resolve_task(habit.id, "done", now=datetime(d.year, d.month, d.day, 8, 30))

    today = date(2026, 12, 20)
    scheduler.sync_for_date(today, datetime(2026, 12, 20, 9, 0))

    cur_s, best_s, done_today, recent = scheduler.compute_daily_streak(habit.id, today=today)
    assert cur_s == 2
    assert best_s == 3
    assert done_today is False
    assert len(recent) == 7

    summary = scheduler.get_analytics(today=today)
    assert summary.total_done == 5
    assert summary.total_dismissed == 1
    assert summary.completion_rate == pytest.approx(5 / 6 * 100.0)
    assert summary.top_streak == 2
    assert summary.top_streak_task == "Meditate"
    assert len(summary.daily_trends) == 14
    assert len(summary.weekly_trends) == 8

    # Complete today -> streak bumps to 3
    scheduler.resolve_task(habit.id, "done", now=datetime(2026, 12, 20, 10, 0))
    cur_s2, best_s2, done_today2, _ = scheduler.compute_daily_streak(habit.id, today=today)
    assert cur_s2 == 3
    assert best_s2 == 3
    assert done_today2 is True

    # JSON export & icon generation
    backup = db.export_json(tmp_path / "backup.json")
    data = json.loads(backup.read_text(encoding="utf-8"))
    assert len(data["tasks"]) == 1
    assert len(data["history_logs"]) >= 7

    icon_file = ensure_app_icon(tmp_path / "daypulse.ico")
    assert icon_file.exists() and icon_file.stat().st_size > 100


# ---- Exam Mode ----

def test_exam_mode_filtering_persistence_rollover_and_notifications(env):
    db, scheduler, _ = env
    d1 = date(2026, 12, 19)
    d2 = date(2026, 12, 20)

    exam_task = db.create_task(
        Task(
            id=None,
            title="Revise physics formulas",
            recurrence_type="daily",
            scheduled_time="08:00",
            exam_mode_exception=True,
            created_date=d1.isoformat(),
        ),
        now=datetime(2026, 12, 19, 7, 0),
    )
    regular_task = db.create_task(
        Task(
            id=None,
            title="Clean garage",
            recurrence_type="daily",
            scheduled_time="08:30",
            exam_mode_exception=False,
            created_date=d1.isoformat(),
        ),
        now=datetime(2026, 12, 19, 7, 0),
    )
    exam_once = db.create_task(
        Task(
            id=None,
            title="Mock exam paper",
            recurrence_type="once",
            one_time_date=d1.isoformat(),
            exam_mode_exception=True,
            created_date=d1.isoformat(),
        ),
        now=datetime(2026, 12, 19, 7, 0),
    )

    scheduler.sync_for_date(d1, datetime(2026, 12, 19, 7, 0))
    # Persist Exam Mode ON
    db.set_setting("exam_mode_enabled", True)
    assert db.get_bool_setting("exam_mode_enabled", False) is True

    # Roll over into next day while Exam Mode stays ON
    scheduler.sync_for_date(d2, datetime(2026, 12, 20, 9, 0))

    # Visible in Exam Mode: ONLY exam tasks (including postponed ones)
    exam_visible = scheduler.get_pending_items(datetime(2026, 12, 20, 9, 0), exam_mode_only=True)
    assert {it.task_id for it in exam_visible} == {exam_task.id, exam_once.id}
    assert all(it.is_postponed and it.original_due_date == "2026-12-19" for it in exam_visible)

    # Notifications while Exam Mode is ON skip hidden regular tasks
    due_exam = scheduler.get_due_notifications(datetime(2026, 12, 20, 9, 0), exam_mode_only=True)
    assert [it.task_id for it in due_exam] == [exam_task.id]

    # Resolving an exam task logs Done and updates stats normally
    scheduler.resolve_task(exam_task.id, "done", now=datetime(2026, 12, 20, 9, 10))
    assert len(db.list_history(status="done")) == 1
    assert len(db.list_history(status="dismissed")) == 0

    # Turn Exam Mode OFF: regular task was NOT dismissed/deleted and rolled over as postponed!
    db.set_setting("exam_mode_enabled", False)
    all_visible = scheduler.get_pending_items(datetime(2026, 12, 20, 9, 15), exam_mode_only=False)
    by_id = {it.task_id: it for it in all_visible}
    assert set(by_id.keys()) == {regular_task.id, exam_once.id}
    assert by_id[regular_task.id].is_postponed is True
    assert by_id[regular_task.id].original_due_date == "2026-12-19"
    assert by_id[regular_task.id].exam_mode_exception is False

    # Editing task toggles exam_mode_exception cleanly
    regular_task.exam_mode_exception = True
    db.update_task(regular_task, now=datetime(2026, 12, 20, 9, 20))
    assert db.get_task(regular_task.id).exam_mode_exception is True


def test_legacy_db_migrates_exam_mode_column(tmp_path: Path):
    import sqlite3

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            recurrence_type TEXT NOT NULL,
            weekly_days TEXT NOT NULL DEFAULT '[]',
            yearly_month INTEGER,
            yearly_day INTEGER,
            one_time_date TEXT,
            scheduled_time TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO tasks (title, recurrence_type, created_date, created_at, updated_at)
        VALUES ('Existing task', 'daily', '2026-12-18', '2026-12-18T08:00:00', '2026-12-18T08:00:00')
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    try:
        tasks = db.list_tasks()
        assert len(tasks) == 1
        assert tasks[0].title == "Existing task"
        assert tasks[0].exam_mode_exception is False
        assert db.get_bool_setting("exam_mode_enabled", False) is False
    finally:
        db.close()


# ---- Google Tasks Two-Way Sync ----

def test_google_sync_bidirectional_lifecycle(env):
    from taskwidget.google_sync import GoogleSyncEngine

    db, scheduler, _ = env
    engine = GoogleSyncEngine(db, scheduler)
    db.set_setting("google_sync_enabled", True)
    db.set_setting("google_script_url", "https://script.google.com/macros/s/demo/exec")
    db.set_setting("google_api_key", "secret-123")
    db.set_setting("google_list_name", "DayPulse")

    d1 = date(2026, 12, 20)
    now1 = datetime(2026, 12, 20, 9, 0)
    t_daily = db.create_task(
        Task(
            id=None,
            title="Morning stretch",
            notes="10 min",
            recurrence_type="daily",
            scheduled_time="07:30",
            exam_mode_exception=True,
            created_date=d1.isoformat(),
        ),
        now=now1,
    )
    scheduler.sync_for_date(d1, now1)

    # 1. Push local task to Google + import a brand-new phone task in same sync round-trip
    prep1 = engine.prepare_sync(now1)
    assert prep1 is not None
    # Regression guard: completedMin causes Google Tasks API to omit needsAction tasks.
    assert "completedMin" not in prep1.payload
    create_ops = [op for op in prep1.payload["ops"] if op["op"] == "create"]
    assert len(create_ops) == 1
    assert create_ops[0]["title"] == "Morning stretch"

    resp1 = {
        "ok": True,
        "opResults": [
            {"op": "create", "ok": True, "localKey": create_ops[0]["localKey"], "id": "gt_daily_d1"}
        ],
        "tasks": [
            {
                "id": "gt_daily_d1",
                "title": "Morning stretch",
                "notes": "10 min",
                "status": "needsAction",
                "due": "2026-12-20",
            },
            {
                "id": "gt_phone_1",
                "title": "Buy notebook",
                "notes": "Grid paper",
                "status": "needsAction",
                "due": "2026-12-20",
            },
        ],
    }
    res1 = engine.apply_sync_response(prep1, resp1, now=now1)
    assert res1.ok is True
    assert res1.created_remote == 1
    assert res1.imported_local == 1

    pending = {it.google_task_id: it for it in scheduler.get_pending_items(now1)}
    assert set(pending.keys()) == {"gt_daily_d1", "gt_phone_1"}
    assert pending["gt_phone_1"].title == "Buy notebook"

    # 2. Next sync must NOT duplicate either task; remote completion marks local Done!
    prep2 = engine.prepare_sync(now1)
    assert prep2 is not None
    assert prep2.payload["ops"] == []
    resp2 = {
        "ok": True,
        "opResults": [],
        "tasks": [
            {
                "id": "gt_daily_d1",
                "title": "Morning stretch",
                "notes": "10 min",
                "status": "completed",
                "due": "2026-12-20",
            },
            {
                "id": "gt_phone_1",
                "title": "Buy grid notebook",  # Edited on phone!
                "notes": "Grid paper",
                "status": "needsAction",
                "due": "2026-12-20",
            },
        ],
    }
    res2 = engine.apply_sync_response(prep2, resp2, now=now1)
    assert res2.completed_local == 1
    assert len(db.list_history(status="done")) == 1

    remaining = scheduler.get_pending_items(now1)
    assert len(remaining) == 1
    assert remaining[0].title == "Buy grid notebook"
    phone_task_id = remaining[0].task_id

    # 3. Local Done + Undo before push cancels unsent outbox op cleanly
    undo_rec = scheduler.resolve_task(phone_task_id, "done", now=now1)
    assert db.conn.execute("SELECT COUNT(*) FROM google_sync_outbox").fetchone()[0] == 1
    assert scheduler.undo_resolution(undo_rec) is True
    assert db.conn.execute("SELECT COUNT(*) FROM google_sync_outbox").fetchone()[0] == 0

    # 4. Local Done pushed -> outbox complete acknowledged; Undo after push queues reopen!
    undo_rec2 = scheduler.resolve_task(phone_task_id, "done", now=now1)
    prep3 = engine.prepare_sync(now1)
    complete_ops = [op for op in prep3.payload["ops"] if op["op"] == "complete"]
    assert len(complete_ops) == 1 and complete_ops[0]["id"] == "gt_phone_1"
    engine.apply_sync_response(
        prep3,
        {
            "ok": True,
            "opResults": [{"op": "complete", "ok": True, "outboxId": complete_ops[0]["outboxId"], "id": "gt_phone_1"}],
            "tasks": [{"id": "gt_phone_1", "title": "Buy grid notebook", "status": "completed", "due": "2026-12-20"}],
        },
        now=now1,
    )
    assert db.conn.execute("SELECT COUNT(*) FROM google_sync_outbox").fetchone()[0] == 0
    assert scheduler.undo_resolution(undo_rec2) is True
    reopen_rows = db.conn.execute("SELECT op, google_task_id FROM google_sync_outbox").fetchall()
    assert [(r["op"], r["google_task_id"]) for r in reopen_rows] == [("reopen", "gt_phone_1")]

    # 5. Next day rollover creates a fresh occurrence for the daily task (no duplicate ID reuse)
    d2 = date(2026, 12, 21)
    now2 = datetime(2026, 12, 21, 8, 0)
    scheduler.sync_for_date(d2, now2)
    prep4 = engine.prepare_sync(now2)
    new_creates = [op for op in prep4.payload["ops"] if op["op"] == "create"]
    assert len(new_creates) == 1
    assert new_creates[0]["title"] == "Morning stretch"
    assert new_creates[0]["due"] == "2026-12-21"


def test_google_sync_dismiss_keep_prevents_reimport_and_preserves_local_time(env):
    from taskwidget.google_sync import GoogleSyncEngine

    db, scheduler, _ = env
    engine = GoogleSyncEngine(db, scheduler)
    db.set_setting("google_sync_enabled", True)
    db.set_setting("google_script_url", "https://script.google.com/macros/s/demo/exec")
    db.set_setting("google_api_key", "secret-123")
    db.set_setting("google_dismiss_behavior", "keep")

    today = date(2026, 12, 20)
    now = datetime(2026, 12, 20, 9, 0)
    t = db.create_task(
        Task(
            id=None,
            title="Study notes",
            recurrence_type="daily",
            scheduled_time="18:30",
            exam_mode_exception=True,
            created_date=today.isoformat(),
        ),
        now=now,
    )
    scheduler.sync_for_date(today, now)
    prep = engine.prepare_sync(now)
    c_op = prep.payload["ops"][0]
    engine.apply_sync_response(
        prep,
        {
            "ok": True,
            "opResults": [{"op": "create", "ok": True, "localKey": c_op["localKey"], "id": "gt_study"}],
            "tasks": [{"id": "gt_study", "title": "Study notes updated", "notes": "", "status": "needsAction", "due": "2026-12-20"}],
        },
        now=now,
    )

    # Remote pull updates title while preserving local scheduled_time & Exam Mode flag!
    prep_pull = engine.prepare_sync(now)
    engine.apply_sync_response(
        prep_pull,
        {
            "ok": True,
            "opResults": [],
            "tasks": [{"id": "gt_study", "title": "Study notes updated", "notes": "", "status": "needsAction", "due": "2026-12-20"}],
        },
        now=now,
    )
    updated_task = db.get_task(t.id)
    assert updated_task.title == "Study notes updated"
    assert updated_task.scheduled_time == "18:30"
    assert updated_task.exam_mode_exception is True

    # Local Dismiss with behavior='keep' -> no remote outbox op AND next sync won't re-import gt_study!
    scheduler.resolve_task(t.id, "dismissed", now=now)
    assert db.conn.execute("SELECT COUNT(*) FROM google_sync_outbox").fetchone()[0] == 0
    prep_after = engine.prepare_sync(now)
    res_after = engine.apply_sync_response(
        prep_after,
        {
            "ok": True,
            "opResults": [],
            "tasks": [{"id": "gt_study", "title": "Study notes updated", "notes": "", "status": "needsAction", "due": "2026-12-20"}],
        },
        now=now,
    )
    assert res_after.imported_local == 0
    assert scheduler.get_pending_items(now) == []


def test_reset_google_links_for_list_change(env):
    db, scheduler, _ = env
    today = date(2026, 12, 21)
    now = datetime(2026, 12, 21, 9, 0)
    t = db.create_task(
        Task(
            id=None,
            title="Daily coding",
            recurrence_type="daily",
            google_task_id="old_list_gid",
            created_date=today.isoformat(),
        ),
        now=now,
    )
    scheduler.sync_for_date(today, now)
    with db.conn:
        db.conn.execute(
            "UPDATE pending_queue SET google_task_id = 'old_pq_gid', google_synced_title = 'Daily coding' WHERE task_id = ?",
            (t.id,),
        )
    db.enqueue_google_outbox("complete", "old_pq_gid")
    db.reset_google_links_for_list_change()

    assert db.get_task(t.id).google_task_id is None
    assert scheduler.get_pending_items(now)[0].google_task_id is None
    assert db.conn.execute("SELECT COUNT(*) FROM google_sync_outbox").fetchone()[0] == 0


def test_google_sync_two_way_delete_and_safety_guards(env):
    from taskwidget.google_sync import GoogleSyncEngine

    db, scheduler, _ = env
    engine = GoogleSyncEngine(db, scheduler)
    db.set_setting("google_sync_enabled", True)
    db.set_setting("google_script_url", "https://script.google.com/macros/s/demo/exec")
    db.set_setting("google_api_key", "secret-123")

    today = date(2026, 12, 21)
    now = datetime(2026, 12, 21, 10, 0)

    # Create one pending task (linked to gt_remote_del) and one kept task (gt_local_del)
    t_remote = db.create_task(
        Task(id=None, title="Phone deleted me", recurrence_type="once", one_time_date=today.isoformat(), google_task_id="gt_remote_del", created_date=today.isoformat()),
        now=now,
    )
    t_local = db.create_task(
        Task(id=None, title="PC deleted me", recurrence_type="daily", created_date=today.isoformat()),
        now=now,
    )
    t_future = db.create_task(
        Task(id=None, title="Future remote delete", recurrence_type="once", one_time_date="2026-12-29", google_task_id="gt_future_del", created_date=today.isoformat()),
        now=now,
    )
    scheduler.sync_for_date(today, now)
    with db.conn:
        db.conn.execute(
            "UPDATE pending_queue SET google_task_id = 'gt_local_del', google_synced_title = 'PC deleted me' WHERE task_id = ?",
            (t_local.id,),
        )

    # Guard: if opResults has an error, remote deletion must NOT fire!
    prep_err = engine.prepare_sync(now)
    res_err = engine.apply_sync_response(
        prep_err,
        {
            "ok": True,
            "opResults": [{"op": "update", "ok": False, "error": "temp failure"}],
            "tasks": [],
        },
        now=now,
    )
    assert res_err.deleted_local == 0
    assert db.get_task(t_remote.id) is not None

    # Now remote list genuinely returns only gt_local_del -> gt_remote_del and gt_future_del get deleted locally!
    prep_del = engine.prepare_sync(now)
    res_del = engine.apply_sync_response(
        prep_del,
        {
            "ok": True,
            "opResults": [],
            "tasks": [{"id": "gt_local_del", "title": "PC deleted me", "status": "needsAction", "due": today.isoformat()}],
        },
        now=now,
    )
    assert res_del.deleted_local == 2
    assert db.get_task(t_remote.id) is None
    assert db.get_task(t_future.id) is None
    assert db.get_task(t_local.id) is not None
    assert [it.task_id for it in scheduler.get_pending_items(now)] == [t_local.id]

    # Deleting locally queues 'delete' in google_sync_outbox and removes it on Google next sync!
    db.delete_task(t_local.id)
    outbox = db.conn.execute("SELECT op, google_task_id FROM google_sync_outbox").fetchall()
    assert [(r["op"], r["google_task_id"]) for r in outbox] == [("delete", "gt_local_del")]
    prep_push_del = engine.prepare_sync(now)
    assert any(op["op"] == "delete" and op["id"] == "gt_local_del" for op in prep_push_del.payload["ops"])

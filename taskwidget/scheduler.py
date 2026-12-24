"""Task scheduling, midnight rollover, postponement, undo, and analytics engine."""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta

from .config import MONTH_SHORT, WEEKDAY_NAMES
from .database import Database
from .models import (
    AnalyticsSummary,
    DailyStreak,
    PendingTaskItem,
    Task,
    TrendBucket,
    UndoRecord,
)


def is_yearly_match(year: int, month: int | None, day: int | None, target: date) -> bool:
    """Return True if a yearly (month, day) falls on target date (Feb 29 -> Feb 28 in non-leap years)."""
    if month is None or day is None:
        return False
    if target.month != month:
        return False
    max_day = calendar.monthrange(year, month)[1]
    effective_day = min(day, max_day)
    return target.day == effective_day


def is_task_due_on(task: Task, target: date) -> bool:
    """Return True if the task's recurrence schedule triggers on `target`."""
    if not task.is_active:
        return False
    if task.recurrence_type == "once":
        if not task.one_time_date:
            return False
        try:
            return target == date.fromisoformat(task.one_time_date)
        except ValueError:
            return False

    if task.created_date:
        try:
            if target < date.fromisoformat(task.created_date):
                return False
        except ValueError:
            pass

    if task.recurrence_type == "daily":
        return True
    if task.recurrence_type == "weekly":
        return target.weekday() in task.weekly_days
    if task.recurrence_type == "yearly":
        return is_yearly_match(target.year, task.yearly_month, task.yearly_day, target)
    return False


def describe_schedule(task: Task) -> str:
    """Human-readable recurrence summary for lists and badges."""
    if task.recurrence_type == "daily":
        return "Daily"
    if task.recurrence_type == "weekly":
        if not task.weekly_days:
            return "Weekly (no days)"
        names = [WEEKDAY_NAMES[d] for d in sorted(task.weekly_days) if 0 <= d <= 6]
        if len(names) == 7:
            return "Daily (every day)"
        return f"Weekly ({', '.join(names)})"
    if task.recurrence_type == "yearly":
        if task.yearly_month and task.yearly_day:
            m = MONTH_SHORT[max(1, min(12, task.yearly_month)) - 1]
            return f"Yearly ({m} {task.yearly_day})"
        return "Yearly"
    if task.recurrence_type == "once":
        return f"Once ({task.one_time_date or 'unset'})"
    return task.recurrence_type.title()


def is_time_passed(scheduled_time: str | None, now: datetime) -> bool:
    """Return True if canonical 'HH:MM' has passed on the current local clock."""
    if not scheduled_time:
        return False
    try:
        hh, mm = map(int, scheduled_time.split(":"))
    except ValueError:
        return False
    return (now.hour, now.minute) >= (hh, mm)


def next_due_date(task: Task, from_date: date | None = None) -> date | None:
    """Compute the next calendar date >= from_date when this task is scheduled."""
    if not task.is_active:
        return None
    today = from_date or date.today()
    if task.recurrence_type == "once":
        if not task.one_time_date:
            return None
        try:
            d = date.fromisoformat(task.one_time_date)
        except ValueError:
            return None
        return d
    for offset in range(0, 367):
        candidate = today + timedelta(days=offset)
        if is_task_due_on(task, candidate):
            return candidate
    return None


class TaskScheduler:
    """Coordinates queue rollover, duplicate prevention, task resolution, and stats."""

    MAX_LOOKBACK_DAYS = 90

    def __init__(self, db: Database) -> None:
        self.db = db

    def _has_resolved_on_or_after(self, task_id: int, due_iso: str) -> bool:
        row = self.db.conn.execute(
            """
            SELECT 1 FROM history_logs
            WHERE task_id = ?
              AND status IN ('done', 'dismissed')
              AND (original_due_date >= ? OR action_date >= ?)
            LIMIT 1
            """,
            (task_id, due_iso, due_iso),
        ).fetchone()
        return row is not None

    def _has_resolved_once(self, task_id: int, due_iso: str) -> bool:
        row = self.db.conn.execute(
            """
            SELECT 1 FROM history_logs
            WHERE task_id = ?
              AND status IN ('done', 'dismissed')
              AND original_due_date = ?
            LIMIT 1
            """,
            (task_id, due_iso),
        ).fetchone()
        return row is not None

    def _has_postponed_log(self, task_id: int, orig_due_iso: str, target_iso: str) -> bool:
        row = self.db.conn.execute(
            """
            SELECT 1 FROM history_logs
            WHERE task_id = ?
              AND status = 'postponed'
              AND original_due_date = ?
              AND action_date = ?
            LIMIT 1
            """,
            (task_id, orig_due_iso, target_iso),
        ).fetchone()
        return row is not None

    def _mark_rollover(
        self,
        task_id: int,
        title: str,
        scheduled_time: str | None,
        orig_due_iso: str,
        target_iso: str,
        now_iso: str,
    ) -> None:
        if not self._has_postponed_log(task_id, orig_due_iso, target_iso):
            self.db.conn.execute(
                """
                INSERT INTO history_logs (
                    task_id, task_name_snapshot, scheduled_time_snapshot,
                    original_due_date, action_date, logged_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, 'postponed')
                """,
                (task_id, title, scheduled_time, orig_due_iso, target_iso, now_iso),
            )
        self.db.conn.execute(
            """
            UPDATE pending_queue
            SET last_rolled_date = ?,
                postpone_count = postpone_count + 1
            WHERE task_id = ?
            """,
            (target_iso, task_id),
        )

    def sync_for_date(self, today: date | None = None, now: datetime | None = None) -> int:
        """Roll over unfinished pending tasks and enqueue newly due tasks without duplicates.

        Returns the number of pending items rolled over or newly enqueued.
        """
        now = now or datetime.now()
        today = today or now.date()
        today_iso = today.isoformat()
        now_iso = now.isoformat(timespec="seconds")

        last_sync_raw = self.db.get_setting("last_sync_date", "")
        try:
            last_sync = date.fromisoformat(last_sync_raw) if last_sync_raw else today
        except ValueError:
            last_sync = today
        if last_sync > today:
            last_sync = today

        changed = 0
        with self.db.conn:
            # 1. Remove inactive tasks from pending queue.
            self.db.conn.execute(
                """
                DELETE FROM pending_queue
                WHERE task_id IN (SELECT id FROM tasks WHERE is_active = 0)
                """
            )

            # 2. Roll over existing pending items from earlier days.
            rows = self.db.conn.execute(
                """
                SELECT pq.task_id, pq.original_due_date, pq.last_rolled_date,
                       t.title, t.scheduled_time
                FROM pending_queue pq
                JOIN tasks t ON t.id = pq.task_id
                """
            ).fetchall()

            existing_ids: set[int] = set()
            for row in rows:
                task_id = int(row["task_id"])
                existing_ids.add(task_id)
                orig_due = str(row["original_due_date"])
                last_rolled = str(row["last_rolled_date"]) if row["last_rolled_date"] else None
                if orig_due < today_iso and (last_rolled is None or last_rolled < today_iso):
                    self._mark_rollover(
                        task_id=task_id,
                        title=str(row["title"]),
                        scheduled_time=str(row["scheduled_time"]) if row["scheduled_time"] else None,
                        orig_due_iso=orig_due,
                        target_iso=today_iso,
                        now_iso=now_iso,
                    )
                    changed += 1

            # 3. Enqueue active tasks due in [lookback, today] if not already pending.
            tasks = self.db.list_tasks(include_inactive=False)
            min_recurring_start = max(last_sync, today - timedelta(days=self.MAX_LOOKBACK_DAYS))

            for task in tasks:
                if task.id is None or task.id in existing_ids:
                    continue
                if self._enqueue_if_due(task, min_recurring_start, today, now_iso):
                    existing_ids.add(task.id)
                    changed += 1

            # 4. Update sync watermark.
            self.db.conn.execute(
                """
                INSERT INTO settings(key, value) VALUES ('last_sync_date', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (today_iso,),
            )

        return changed

    def _enqueue_if_due(
        self, task: Task, window_start: date, today: date, now_iso: str
    ) -> bool:
        if task.id is None or not task.is_active:
            return False
        today_iso = today.isoformat()

        if task.recurrence_type == "once":
            if not task.one_time_date:
                return False
            try:
                due_date = date.fromisoformat(task.one_time_date)
            except ValueError:
                return False
            if due_date > today:
                return False
            due_iso = due_date.isoformat()
            if self._has_resolved_once(task.id, due_iso):
                return False
            is_past = due_iso < today_iso
            # When a one-time task with an existing Google ID enters pending_queue, link it directly.
            init_gid = task.google_task_id if task.recurrence_type == "once" else None
            self.db.conn.execute(
                """
                INSERT OR IGNORE INTO pending_queue (
                    task_id, original_due_date, last_rolled_date,
                    postpone_count, notified_date, google_task_id, created_at
                ) VALUES (?, ?, NULL, 0, NULL, ?, ?)
                """,
                (task.id, due_iso, init_gid, now_iso),
            )
            if is_past:
                self._mark_rollover(
                    task_id=task.id,
                    title=task.title,
                    scheduled_time=task.scheduled_time,
                    orig_due_iso=due_iso,
                    target_iso=today_iso,
                    now_iso=now_iso,
                )
            return True

        # Recurring task: find earliest unresolved due date in [window_start, today].
        start = window_start
        if task.created_date:
            try:
                created_d = date.fromisoformat(task.created_date)
                if created_d > start:
                    start = created_d
            except ValueError:
                pass
        if start > today:
            return False

        cursor = start
        earliest_due: date | None = None
        while cursor <= today:
            if is_task_due_on(task, cursor):
                cursor_iso = cursor.isoformat()
                if not self._has_resolved_on_or_after(task.id, cursor_iso):
                    earliest_due = cursor
                    break
            cursor += timedelta(days=1)

        if earliest_due is None:
            return False

        due_iso = earliest_due.isoformat()
        self.db.conn.execute(
            """
            INSERT OR IGNORE INTO pending_queue (
                task_id, original_due_date, last_rolled_date,
                postpone_count, notified_date, created_at
            ) VALUES (?, ?, NULL, 0, NULL, ?)
            """,
            (task.id, due_iso, now_iso),
        )
        if due_iso < today_iso:
            self._mark_rollover(
                task_id=task.id,
                title=task.title,
                scheduled_time=task.scheduled_time,
                orig_due_iso=due_iso,
                target_iso=today_iso,
                now_iso=now_iso,
            )
        return True

    def sync_single_task(self, task_id: int, today: date | None = None, now: datetime | None = None) -> None:
        """Reconcile a single task immediately after create, edit, or pause/resume."""
        now = now or datetime.now()
        today = today or now.date()
        today_iso = today.isoformat()
        now_iso = now.isoformat(timespec="seconds")

        task = self.db.get_task(task_id)
        if task is None:
            return

        with self.db.conn:
            if not task.is_active:
                self.db.conn.execute("DELETE FROM pending_queue WHERE task_id = ?", (task_id,))
                return

            pending = self.db.conn.execute(
                "SELECT * FROM pending_queue WHERE task_id = ?", (task_id,)
            ).fetchone()

            if pending is not None:
                # If a one-time task was rescheduled into the future, remove it from today's widget.
                if task.recurrence_type == "once" and task.one_time_date:
                    if task.one_time_date > today_iso:
                        self.db.conn.execute(
                            "DELETE FROM pending_queue WHERE task_id = ?", (task_id,)
                        )
                    elif task.one_time_date != str(pending["original_due_date"]):
                        self.db.conn.execute(
                            "UPDATE pending_queue SET original_due_date = ? WHERE task_id = ?",
                            (task.one_time_date, task_id),
                        )
                return

            self._enqueue_if_due(task, today, today, now_iso)

    def get_pending_items(
        self, now: datetime | None = None, *, exam_mode_only: bool = False
    ) -> list[PendingTaskItem]:
        """Return active widget tasks sorted chronologically (timed before untimed).

        When `exam_mode_only` is True, only tasks flagged as `exam_mode_exception` are returned
        while all other pending tasks remain safely queued in the database.
        """
        now = now or datetime.now()
        today_iso = now.date().isoformat()
        rows = self.db.conn.execute(
            """
            SELECT pq.task_id, pq.original_due_date, pq.last_rolled_date,
                   pq.postpone_count, pq.notified_date, pq.google_task_id,
                   t.title, t.notes, t.recurrence_type, t.weekly_days,
                   t.yearly_month, t.yearly_day, t.one_time_date, t.scheduled_time,
                   t.exam_mode_exception
            FROM pending_queue pq
            JOIN tasks t ON t.id = pq.task_id
            WHERE t.is_active = 1
            """
        ).fetchall()

        import json

        items: list[PendingTaskItem] = []
        for row in rows:
            is_exam_exception = bool(row["exam_mode_exception"])
            if exam_mode_only and not is_exam_exception:
                continue
            orig_due = str(row["original_due_date"])
            sched_time = str(row["scheduled_time"]) if row["scheduled_time"] else None
            is_postponed = orig_due < today_iso
            is_overdue = bool(sched_time and (is_postponed or is_time_passed(sched_time, now)))
            try:
                weekly_days = sorted({int(d) for d in json.loads(row["weekly_days"] or "[]")})
            except (ValueError, TypeError):
                weekly_days = []
            items.append(
                PendingTaskItem(
                    task_id=int(row["task_id"]),
                    title=str(row["title"]),
                    notes=str(row["notes"] or ""),
                    recurrence_type=str(row["recurrence_type"]),  # type: ignore[arg-type]
                    weekly_days=weekly_days,
                    yearly_month=int(row["yearly_month"]) if row["yearly_month"] is not None else None,
                    yearly_day=int(row["yearly_day"]) if row["yearly_day"] is not None else None,
                    one_time_date=str(row["one_time_date"]) if row["one_time_date"] else None,
                    scheduled_time=sched_time,
                    original_due_date=orig_due,
                    last_rolled_date=str(row["last_rolled_date"]) if row["last_rolled_date"] else None,
                    postpone_count=int(row["postpone_count"]),
                    notified_date=str(row["notified_date"]) if row["notified_date"] else None,
                    is_postponed=is_postponed,
                    is_overdue=is_overdue,
                    exam_mode_exception=is_exam_exception,
                    google_task_id=str(row["google_task_id"]) if row["google_task_id"] else None,
                )
            )

        # Timed tasks chronologically ahead of untimed tasks; postponed earlier dates first on ties.
        items.sort(
            key=lambda it: (
                0 if it.scheduled_time else 1,
                it.scheduled_time or "99:99",
                it.original_due_date,
                it.title.lower(),
            )
        )
        return items

    def resolve_task(
        self,
        task_id: int,
        status: str,
        now: datetime | None = None,
        *,
        from_google_sync: bool = False,
    ) -> UndoRecord | None:
        """Mark a pending task as 'done' or 'dismissed', log it, and remove from queue."""
        if status not in ("done", "dismissed"):
            raise ValueError(f"Invalid resolution status: {status}")
        now = now or datetime.now()
        today_iso = now.date().isoformat()
        now_iso = now.isoformat(timespec="seconds")
        google_outbox_id: int | None = None
        google_gid: str | None = None

        with self.db.conn:
            row = self.db.conn.execute(
                """
                SELECT pq.*, t.title, t.scheduled_time, t.google_task_id AS t_google_id
                FROM pending_queue pq
                JOIN tasks t ON t.id = pq.task_id
                WHERE pq.task_id = ?
                """,
                (task_id,),
            ).fetchone()
            if row is None:
                return None

            raw_gid = row["google_task_id"] or row["t_google_id"]
            google_gid = str(raw_gid) if raw_gid else None

            previous_pending = {
                "task_id": int(row["task_id"]),
                "original_due_date": str(row["original_due_date"]),
                "last_rolled_date": str(row["last_rolled_date"]) if row["last_rolled_date"] else None,
                "postpone_count": int(row["postpone_count"]),
                "notified_date": str(row["notified_date"]) if row["notified_date"] else None,
                "google_task_id": str(row["google_task_id"]) if row["google_task_id"] else None,
                "google_synced_title": str(row["google_synced_title"]) if row["google_synced_title"] else None,
                "google_synced_notes": str(row["google_synced_notes"]) if row["google_synced_notes"] else None,
                "google_synced_due": str(row["google_synced_due"]) if row["google_synced_due"] else None,
                "created_at": str(row["created_at"]),
            }
            cur = self.db.conn.execute(
                """
                INSERT INTO history_logs (
                    task_id, task_name_snapshot, scheduled_time_snapshot,
                    original_due_date, action_date, logged_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    str(row["title"]),
                    str(row["scheduled_time"]) if row["scheduled_time"] else None,
                    str(row["original_due_date"]),
                    today_iso,
                    now_iso,
                    status,
                ),
            )
            history_id = int(cur.lastrowid)
            self.db.conn.execute("DELETE FROM pending_queue WHERE task_id = ?", (task_id,))

            if google_gid:
                self.db.conn.execute(
                    "INSERT OR REPLACE INTO google_known_completed (google_task_id, status, recorded_at) VALUES (?, ?, ?)",
                    (google_gid, status, now_iso),
                )
                if not from_google_sync and self.db.get_bool_setting("google_sync_enabled", False):
                    if status == "done":
                        out_cur = self.db.conn.execute(
                            "INSERT INTO google_sync_outbox (op, google_task_id, created_at) VALUES ('complete', ?, ?)",
                            (google_gid, now_iso),
                        )
                        google_outbox_id = int(out_cur.lastrowid)
                    elif status == "dismissed":
                        behavior = self.db.get_setting("google_dismiss_behavior", "delete")
                        if behavior in ("delete", "complete"):
                            out_cur = self.db.conn.execute(
                                "INSERT INTO google_sync_outbox (op, google_task_id, created_at) VALUES (?, ?, ?)",
                                (behavior, google_gid, now_iso),
                            )
                            google_outbox_id = int(out_cur.lastrowid)

        return UndoRecord(
            task_id=task_id,
            title=str(row["title"]),
            status=status,  # type: ignore[arg-type]
            history_id=history_id,
            previous_pending=previous_pending,
            google_outbox_id=google_outbox_id,
            google_task_id=google_gid,
        )

    def undo_resolution(self, record: UndoRecord) -> bool:
        """Undo a recent Done/Dismiss click if the task still exists."""
        task = self.db.get_task(record.task_id)
        if task is None:
            return False
        prev = record.previous_pending
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self.db.conn:
            self.db.conn.execute("DELETE FROM history_logs WHERE id = ?", (record.history_id,))
            self.db.conn.execute(
                """
                INSERT OR REPLACE INTO pending_queue (
                    task_id, original_due_date, last_rolled_date,
                    postpone_count, notified_date,
                    google_task_id, google_synced_title, google_synced_notes, google_synced_due,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prev["task_id"],
                    prev["original_due_date"],
                    prev["last_rolled_date"],
                    prev["postpone_count"],
                    prev["notified_date"],
                    prev.get("google_task_id"),
                    prev.get("google_synced_title"),
                    prev.get("google_synced_notes"),
                    prev.get("google_synced_due"),
                    prev["created_at"],
                ),
            )
            if record.google_task_id:
                self.db.conn.execute(
                    "DELETE FROM google_known_completed WHERE google_task_id = ?",
                    (record.google_task_id,),
                )
                if record.google_outbox_id is not None:
                    # Cancel unsent outbox op if still queued; otherwise enqueue reopen.
                    cur = self.db.conn.execute(
                        "DELETE FROM google_sync_outbox WHERE id = ?",
                        (record.google_outbox_id,),
                    )
                    if cur.rowcount == 0 and self.db.get_bool_setting("google_sync_enabled", False):
                        self.db.conn.execute(
                            "INSERT INTO google_sync_outbox (op, google_task_id, created_at) VALUES ('reopen', ?, ?)",
                            (record.google_task_id, now_iso),
                        )
        return True

    def get_due_notifications(
        self, now: datetime | None = None, *, exam_mode_only: bool = False
    ) -> list[PendingTaskItem]:
        """Return timed pending tasks whose scheduled time has arrived and not yet notified today."""
        now = now or datetime.now()
        today_iso = now.date().isoformat()
        due: list[PendingTaskItem] = []
        for item in self.get_pending_items(now=now, exam_mode_only=exam_mode_only):
            if not item.scheduled_time:
                continue
            if item.notified_date == today_iso:
                continue
            if is_time_passed(item.scheduled_time, now):
                due.append(item)
        return due

    def mark_notified(self, task_id: int, today: date | None = None) -> None:
        today_iso = (today or date.today()).isoformat()
        with self.db.conn:
            self.db.conn.execute(
                "UPDATE pending_queue SET notified_date = ? WHERE task_id = ?",
                (today_iso, task_id),
            )

    # ---- Analytics & Streaks ----

    def compute_daily_streak(
        self, task_id: int, today: date | None = None
    ) -> tuple[int, int, bool, list[tuple[str, str]]]:
        """Return (current_streak, best_streak, done_today, last_7_days) for a daily task."""
        today = today or date.today()
        rows = self.db.conn.execute(
            """
            SELECT action_date, status FROM history_logs
            WHERE task_id = ?
            ORDER BY action_date ASC, logged_at ASC
            """,
            (task_id,),
        ).fetchall()

        done_dates: set[date] = set()
        day_status: dict[str, str] = {}
        priority = {"none": 0, "postponed": 1, "dismissed": 2, "done": 3}

        for row in rows:
            d_str = str(row["action_date"])
            st = str(row["status"])
            if priority.get(st, 0) >= priority.get(day_status.get(d_str, "none"), 0):
                day_status[d_str] = st
            if st == "done":
                try:
                    done_dates.add(date.fromisoformat(d_str))
                except ValueError:
                    pass

        done_today = today in done_dates

        # Current streak stays alive if yesterday was completed even if today isn't done yet.
        current_streak = 0
        cursor = today if done_today else (today - timedelta(days=1))
        while cursor in done_dates:
            current_streak += 1
            cursor -= timedelta(days=1)

        # Best consecutive streak across all recorded history.
        best_streak = 0
        run = 0
        prev_d: date | None = None
        for d in sorted(done_dates):
            if prev_d is not None and (d - prev_d).days == 1:
                run += 1
            else:
                run = 1
            if run > best_streak:
                best_streak = run
            prev_d = d

        recent_days: list[tuple[str, str]] = []
        for offset in range(6, -1, -1):
            d_obj = today - timedelta(days=offset)
            iso = d_obj.isoformat()
            recent_days.append((iso, day_status.get(iso, "none")))

        return current_streak, best_streak, done_today, recent_days

    def get_analytics(self, today: date | None = None) -> AnalyticsSummary:
        """Compute KPI totals, completion rate, daily/weekly trends, and daily habit streaks."""
        today = today or date.today()

        counts_rows = self.db.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM history_logs GROUP BY status"
        ).fetchall()
        counts = {"done": 0, "dismissed": 0, "postponed": 0}
        for row in counts_rows:
            st = str(row["status"])
            if st in counts:
                counts[st] = int(row["cnt"])

        total_done = counts["done"]
        total_dismissed = counts["dismissed"]
        total_postponed = counts["postponed"]
        resolved = total_done + total_dismissed
        completion_rate = (total_done / resolved * 100.0) if resolved > 0 else 0.0

        pending_rows = self.db.conn.execute(
            """
            SELECT pq.original_due_date FROM pending_queue pq
            JOIN tasks t ON t.id = pq.task_id
            WHERE t.is_active = 1
            """
        ).fetchall()
        today_iso = today.isoformat()
        currently_pending = len(pending_rows)
        currently_postponed = sum(
            1 for r in pending_rows if str(r["original_due_date"]) < today_iso
        )

        # Daily trends (last 14 days).
        daily_start = today - timedelta(days=13)
        daily_map: dict[str, TrendBucket] = {}
        daily_trends: list[TrendBucket] = []
        for offset in range(14):
            d_obj = daily_start + timedelta(days=offset)
            iso = d_obj.isoformat()
            bucket = TrendBucket(
                label=f"{d_obj.month}/{d_obj.day}",
                full_label=d_obj.strftime("%a, %b %d, %Y"),
            )
            daily_map[iso] = bucket
            daily_trends.append(bucket)

        daily_rows = self.db.conn.execute(
            """
            SELECT action_date, status, COUNT(*) AS cnt
            FROM history_logs
            WHERE action_date >= ? AND action_date <= ?
            GROUP BY action_date, status
            """,
            (daily_start.isoformat(), today_iso),
        ).fetchall()
        for row in daily_rows:
            bucket = daily_map.get(str(row["action_date"]))
            if bucket is None:
                continue
            st = str(row["status"])
            cnt = int(row["cnt"])
            if st == "done":
                bucket.done += cnt
            elif st == "dismissed":
                bucket.dismissed += cnt
            elif st == "postponed":
                bucket.postponed += cnt

        # Weekly trends (last 8 ISO weeks, Mon-Sun).
        current_week_start = today - timedelta(days=today.weekday())
        weekly_start = current_week_start - timedelta(weeks=7)
        weekly_trends: list[TrendBucket] = []
        weekly_map: dict[date, TrendBucket] = {}
        for w in range(8):
            w_start = weekly_start + timedelta(weeks=w)
            w_end = w_start + timedelta(days=6)
            bucket = TrendBucket(
                label=f"{MONTH_SHORT[w_start.month - 1]} {w_start.day}",
                full_label=f"{w_start.strftime('%b %d')} – {w_end.strftime('%b %d, %Y')}",
            )
            weekly_map[w_start] = bucket
            weekly_trends.append(bucket)

        weekly_rows = self.db.conn.execute(
            """
            SELECT action_date, status, COUNT(*) AS cnt
            FROM history_logs
            WHERE action_date >= ? AND action_date <= ?
            GROUP BY action_date, status
            """,
            (weekly_start.isoformat(), (current_week_start + timedelta(days=6)).isoformat()),
        ).fetchall()
        for row in weekly_rows:
            try:
                d_obj = date.fromisoformat(str(row["action_date"]))
            except ValueError:
                continue
            w_start = d_obj - timedelta(days=d_obj.weekday())
            bucket = weekly_map.get(w_start)
            if bucket is None:
                continue
            st = str(row["status"])
            cnt = int(row["cnt"])
            if st == "done":
                bucket.done += cnt
            elif st == "dismissed":
                bucket.dismissed += cnt
            elif st == "postponed":
                bucket.postponed += cnt

        # Daily habit streaks.
        daily_streaks: list[DailyStreak] = []
        for task in self.db.list_tasks(include_inactive=False):
            if task.recurrence_type != "daily" or task.id is None:
                continue
            cur_s, best_s, done_today, recent = self.compute_daily_streak(task.id, today=today)
            daily_streaks.append(
                DailyStreak(
                    task_id=task.id,
                    title=task.title,
                    scheduled_time=task.scheduled_time,
                    current_streak=cur_s,
                    best_streak=best_s,
                    done_today=done_today,
                    recent_days=recent,
                )
            )
        daily_streaks.sort(key=lambda s: (-s.current_streak, -s.best_streak, s.title.lower()))
        top_streak = daily_streaks[0].current_streak if daily_streaks else 0
        top_streak_task = daily_streaks[0].title if daily_streaks and top_streak > 0 else "No active streak"

        return AnalyticsSummary(
            total_done=total_done,
            total_dismissed=total_dismissed,
            total_postponed=total_postponed,
            currently_pending=currently_pending,
            currently_postponed=currently_postponed,
            completion_rate=completion_rate,
            top_streak=top_streak,
            top_streak_task=top_streak_task,
            daily_trends=daily_trends,
            weekly_trends=weekly_trends,
            daily_streaks=daily_streaks,
        )

    def get_task_stats(self, task_id: int) -> dict[str, float | int]:
        rows = self.db.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM history_logs WHERE task_id = ? GROUP BY status",
            (task_id,),
        ).fetchall()
        counts = {"done": 0, "dismissed": 0, "postponed": 0}
        for r in rows:
            st = str(r["status"])
            if st in counts:
                counts[st] = int(r["cnt"])
        resolved = counts["done"] + counts["dismissed"]
        rate = (counts["done"] / resolved * 100.0) if resolved > 0 else 0.0
        return {
            "done": counts["done"],
            "dismissed": counts["dismissed"],
            "postponed": counts["postponed"],
            "rate": rate,
        }

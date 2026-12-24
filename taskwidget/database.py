"""SQLite persistence layer for tasks, pending queue, history logs, and settings."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .config import DB_PATH, DEFAULT_SETTINGS
from .models import HistoryEntry, Task


class Database:
    """Thread-safe local SQLite storage with zero external dependencies."""

    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def _init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    recurrence_type TEXT NOT NULL
                        CHECK (recurrence_type IN ('daily', 'weekly', 'yearly', 'once')),
                    weekly_days TEXT NOT NULL DEFAULT '[]',
                    yearly_month INTEGER,
                    yearly_day INTEGER,
                    one_time_date TEXT,
                    scheduled_time TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    exam_mode_exception INTEGER NOT NULL DEFAULT 0,
                    google_task_id TEXT,
                    google_synced_title TEXT,
                    google_synced_notes TEXT,
                    google_synced_due TEXT,
                    created_date TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_queue (
                    task_id INTEGER PRIMARY KEY,
                    original_due_date TEXT NOT NULL,
                    last_rolled_date TEXT,
                    postpone_count INTEGER NOT NULL DEFAULT 0,
                    notified_date TEXT,
                    google_task_id TEXT,
                    google_synced_title TEXT,
                    google_synced_notes TEXT,
                    google_synced_due TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS history_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER,
                    task_name_snapshot TEXT NOT NULL,
                    scheduled_time_snapshot TEXT,
                    original_due_date TEXT NOT NULL,
                    action_date TEXT NOT NULL,
                    logged_at TEXT NOT NULL,
                    status TEXT NOT NULL
                        CHECK (status IN ('done', 'dismissed', 'postponed')),
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_history_task_dates
                    ON history_logs(task_id, original_due_date, action_date, status);
                CREATE INDEX IF NOT EXISTS idx_history_action_date
                    ON history_logs(action_date, status);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS google_sync_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    op TEXT NOT NULL CHECK (op IN ('complete', 'reopen', 'delete')),
                    google_task_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS google_known_completed (
                    google_task_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                """
            )
            # Lightweight migrations for existing databases.
            task_cols = {
                str(row["name"])
                for row in self.conn.execute("PRAGMA table_info(tasks)").fetchall()
            }
            for col_name, col_def in (
                ("exam_mode_exception", "INTEGER NOT NULL DEFAULT 0"),
                ("google_task_id", "TEXT"),
                ("google_synced_title", "TEXT"),
                ("google_synced_notes", "TEXT"),
                ("google_synced_due", "TEXT"),
            ):
                if col_name not in task_cols:
                    self.conn.execute(f"ALTER TABLE tasks ADD COLUMN {col_name} {col_def}")

            pq_cols = {
                str(row["name"])
                for row in self.conn.execute("PRAGMA table_info(pending_queue)").fetchall()
            }
            for col_name, col_def in (
                ("google_task_id", "TEXT"),
                ("google_synced_title", "TEXT"),
                ("google_synced_notes", "TEXT"),
                ("google_synced_due", "TEXT"),
            ):
                if col_name not in pq_cols:
                    self.conn.execute(f"ALTER TABLE pending_queue ADD COLUMN {col_name} {col_def}")
            for key, value in DEFAULT_SETTINGS.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, value),
                )

    # ---- Settings ----

    def get_setting(self, key: str, default: str | None = None) -> str:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        if row is not None:
            return str(row["value"])
        if default is not None:
            return default
        return DEFAULT_SETTINGS.get(key, "")

    def get_bool_setting(self, key: str, default: bool = False) -> bool:
        val = self.get_setting(key, "1" if default else "0")
        return val.strip().lower() in ("1", "true", "yes", "on")

    def get_int_setting(self, key: str, default: int = 0) -> int:
        val = self.get_setting(key, str(default))
        try:
            return int(val)
        except (TypeError, ValueError):
            return default

    def get_float_setting(self, key: str, default: float = 0.0) -> float:
        val = self.get_setting(key, str(default))
        try:
            return float(val)
        except (TypeError, ValueError):
            return default

    def set_setting(self, key: str, value: Any) -> None:
        if isinstance(value, bool):
            text = "1" if value else "0"
        else:
            text = str(value)
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO settings(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, text),
            )

    def get_all_settings(self) -> dict[str, str]:
        rows = self.conn.execute("SELECT key, value FROM settings").fetchall()
        data = dict(DEFAULT_SETTINGS)
        for row in rows:
            data[str(row["key"])] = str(row["value"])
        return data

    # ---- Tasks CRUD ----

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        try:
            weekly_days = json.loads(row["weekly_days"] or "[]")
            if not isinstance(weekly_days, list):
                weekly_days = []
            weekly_days = sorted({int(d) for d in weekly_days if 0 <= int(d) <= 6})
        except (ValueError, TypeError):
            weekly_days = []
        return Task(
            id=int(row["id"]),
            title=str(row["title"]),
            notes=str(row["notes"] or ""),
            recurrence_type=str(row["recurrence_type"]),  # type: ignore[arg-type]
            weekly_days=weekly_days,
            yearly_month=int(row["yearly_month"]) if row["yearly_month"] is not None else None,
            yearly_day=int(row["yearly_day"]) if row["yearly_day"] is not None else None,
            one_time_date=str(row["one_time_date"]) if row["one_time_date"] else None,
            scheduled_time=str(row["scheduled_time"]) if row["scheduled_time"] else None,
            is_active=bool(row["is_active"]),
            exam_mode_exception=bool(row["exam_mode_exception"]),
            google_task_id=str(row["google_task_id"]) if row["google_task_id"] else None,
            created_date=str(row["created_date"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def create_task(self, task: Task, now: datetime | None = None) -> Task:
        now = now or datetime.now()
        created_date = task.created_date or now.date().isoformat()
        now_iso = now.isoformat(timespec="seconds")
        weekly_json = json.dumps(sorted({int(d) for d in task.weekly_days if 0 <= int(d) <= 6}))
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT INTO tasks (
                    title, notes, recurrence_type, weekly_days,
                    yearly_month, yearly_day, one_time_date, scheduled_time,
                    is_active, exam_mode_exception, google_task_id,
                    created_date, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.title.strip(),
                    task.notes.strip(),
                    task.recurrence_type,
                    weekly_json,
                    task.yearly_month,
                    task.yearly_day,
                    task.one_time_date,
                    task.scheduled_time,
                    1 if task.is_active else 0,
                    1 if task.exam_mode_exception else 0,
                    task.google_task_id,
                    created_date,
                    now_iso,
                    now_iso,
                ),
            )
            task_id = int(cur.lastrowid)
        return self.get_task(task_id)  # type: ignore[return-value]

    def update_task(self, task: Task, now: datetime | None = None) -> Task:
        if task.id is None:
            raise ValueError("Cannot update a task without an id.")
        now = now or datetime.now()
        now_iso = now.isoformat(timespec="seconds")
        weekly_json = json.dumps(sorted({int(d) for d in task.weekly_days if 0 <= int(d) <= 6}))
        with self.conn:
            self.conn.execute(
                """
                UPDATE tasks SET
                    title = ?,
                    notes = ?,
                    recurrence_type = ?,
                    weekly_days = ?,
                    yearly_month = ?,
                    yearly_day = ?,
                    one_time_date = ?,
                    scheduled_time = ?,
                    is_active = ?,
                    exam_mode_exception = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    task.title.strip(),
                    task.notes.strip(),
                    task.recurrence_type,
                    weekly_json,
                    task.yearly_month,
                    task.yearly_day,
                    task.one_time_date,
                    task.scheduled_time,
                    1 if task.is_active else 0,
                    1 if task.exam_mode_exception else 0,
                    now_iso,
                    task.id,
                ),
            )
        return self.get_task(task.id)  # type: ignore[return-value]

    def delete_task(self, task_id: int, *, delete_remote: bool = True) -> None:
        """Delete a task and its pending item while keeping history snapshots intact."""
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self.conn:
            row = self.conn.execute(
                """
                SELECT t.google_task_id AS t_gid, pq.google_task_id AS pq_gid
                FROM tasks t
                LEFT JOIN pending_queue pq ON pq.task_id = t.id
                WHERE t.id = ?
                """,
                (task_id,),
            ).fetchone()
            if delete_remote and row is not None and self.get_bool_setting("google_sync_enabled", False):
                for gid in {row["t_gid"], row["pq_gid"]}:
                    if gid:
                        self.conn.execute(
                            "INSERT INTO google_sync_outbox (op, google_task_id, created_at) VALUES ('delete', ?, ?)",
                            (str(gid), now_iso),
                        )
                        self.conn.execute(
                            "INSERT OR REPLACE INTO google_known_completed (google_task_id, status, recorded_at) VALUES (?, 'deleted', ?)",
                            (str(gid), now_iso),
                        )
            self.conn.execute("DELETE FROM pending_queue WHERE task_id = ?", (task_id,))
            self.conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    # ---- Google Tasks Sync Helpers ----

    def enqueue_google_outbox(self, op: str, google_task_id: str, now_iso: str | None = None) -> int:
        if op not in ("complete", "reopen", "delete"):
            raise ValueError(f"Invalid outbox op: {op}")
        ts = now_iso or datetime.now().isoformat(timespec="seconds")
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO google_sync_outbox (op, google_task_id, created_at) VALUES (?, ?, ?)",
                (op, google_task_id, ts),
            )
            return int(cur.lastrowid)

    def reset_google_links_for_list_change(self) -> None:
        """Clear linked Google task IDs when switching the target Google Tasks list name."""
        with self.conn:
            self.conn.execute(
                """
                UPDATE tasks
                SET google_task_id = NULL,
                    google_synced_title = NULL,
                    google_synced_notes = NULL,
                    google_synced_due = NULL
                """
            )
            self.conn.execute(
                """
                UPDATE pending_queue
                SET google_task_id = NULL,
                    google_synced_title = NULL,
                    google_synced_notes = NULL,
                    google_synced_due = NULL
                """
            )
            self.conn.execute("DELETE FROM google_sync_outbox")

    def mark_google_known(self, google_task_id: str, status: str, now_iso: str | None = None) -> None:
        ts = now_iso or datetime.now().isoformat(timespec="seconds")
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO google_known_completed (google_task_id, status, recorded_at) VALUES (?, ?, ?)",
                (google_task_id, status, ts),
            )

    def clear_google_known(self, google_task_id: str) -> None:
        with self.conn:
            self.conn.execute(
                "DELETE FROM google_known_completed WHERE google_task_id = ?",
                (google_task_id,),
            )

    def get_task(self, task_id: int) -> Task | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self, include_inactive: bool = True) -> list[Task]:
        if include_inactive:
            rows = self.conn.execute(
                "SELECT * FROM tasks ORDER BY is_active DESC, lower(title) ASC"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM tasks WHERE is_active = 1 ORDER BY lower(title) ASC"
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    # ---- History Logs ----

    @staticmethod
    def _row_to_history(row: sqlite3.Row) -> HistoryEntry:
        return HistoryEntry(
            id=int(row["id"]),
            task_id=int(row["task_id"]) if row["task_id"] is not None else None,
            task_name=str(row["task_name_snapshot"]),
            scheduled_time=str(row["scheduled_time_snapshot"]) if row["scheduled_time_snapshot"] else None,
            original_due_date=str(row["original_due_date"]),
            action_date=str(row["action_date"]),
            logged_at=str(row["logged_at"]),
            status=str(row["status"]),  # type: ignore[arg-type]
        )

    def list_history(
        self,
        task_id: int | None = None,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        search: str | None = None,
        limit: int = 500,
    ) -> list[HistoryEntry]:
        clauses: list[str] = []
        params: list[Any] = []
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        if status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if start_date:
            clauses.append("action_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("action_date <= ?")
            params.append(end_date)
        if search:
            clauses.append("lower(task_name_snapshot) LIKE ?")
            params.append(f"%{search.strip().lower()}%")

        sql = "SELECT * FROM history_logs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY logged_at DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_history(row) for row in rows]

    # ---- Export & Sample Data ----

    def export_json(self, dest_path: Path | str) -> Path:
        dest = Path(dest_path)
        payload = {
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "settings": self.get_all_settings(),
            "tasks": [
                dict(row) for row in self.conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
            ],
            "pending_queue": [
                dict(row)
                for row in self.conn.execute("SELECT * FROM pending_queue ORDER BY task_id").fetchall()
            ],
            "history_logs": [
                dict(row)
                for row in self.conn.execute("SELECT * FROM history_logs ORDER BY id").fetchall()
            ],
            "google_sync_outbox": [
                dict(row)
                for row in self.conn.execute("SELECT * FROM google_sync_outbox ORDER BY id").fetchall()
            ],
            "google_known_completed": [
                dict(row)
                for row in self.conn.execute("SELECT * FROM google_known_completed ORDER BY google_task_id").fetchall()
            ],
        }
        dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return dest

    def seed_sample_tasks(self, today: date | None = None) -> int:
        """Create a small starter set of example tasks if none already match."""
        today = today or date.today()
        existing = {t.title.lower() for t in self.list_tasks()}
        samples = [
            Task(
                id=None,
                title="Morning stretch & hydration",
                notes="10 minutes of mobility and a full glass of water.",
                recurrence_type="daily",
                scheduled_time="07:30",
                exam_mode_exception=True,
                created_date=today.isoformat(),
            ),
            Task(
                id=None,
                title="Deep work sprint",
                notes="90 minutes focused block without notifications.",
                recurrence_type="daily",
                scheduled_time="09:30",
                created_date=today.isoformat(),
            ),
            Task(
                id=None,
                title="Evening journal & plan tomorrow",
                notes="Review completed tasks and set top priority.",
                recurrence_type="daily",
                scheduled_time="20:30",
                created_date=today.isoformat(),
            ),
            Task(
                id=None,
                title="Weekly desk reset",
                notes="Clear downloads, inbox, and physical desk.",
                recurrence_type="weekly",
                weekly_days=[today.weekday()],
                created_date=today.isoformat(),
            ),
            Task(
                id=None,
                title="Annual health checkup reminder",
                notes="Book appointment and review lab results.",
                recurrence_type="yearly",
                yearly_month=3,
                yearly_day=29,
                created_date=today.isoformat(),
            ),
        ]
        added = 0
        for sample in samples:
            if sample.title.lower() not in existing:
                self.create_task(sample, now=datetime.combine(today, datetime.now().time()))
                added += 1
        return added

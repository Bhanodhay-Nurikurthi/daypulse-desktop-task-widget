"""Dataclasses representing tasks, pending queue items, logs, and analytics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

RecurrenceType = Literal["daily", "weekly", "yearly", "once"]
HistoryStatus = Literal["done", "dismissed", "postponed"]


@dataclass
class Task:
    id: int | None
    title: str
    recurrence_type: RecurrenceType
    notes: str = ""
    weekly_days: list[int] = field(default_factory=list)  # 0=Mon .. 6=Sun
    yearly_month: int | None = None
    yearly_day: int | None = None
    one_time_date: str | None = None  # YYYY-MM-DD
    scheduled_time: str | None = None  # HH:MM (24h canonical) or None
    is_active: bool = True
    exam_mode_exception: bool = False
    google_task_id: str | None = None
    created_date: str = ""  # YYYY-MM-DD
    created_at: str = ""
    updated_at: str = ""


@dataclass
class PendingTaskItem:
    task_id: int
    title: str
    notes: str
    recurrence_type: RecurrenceType
    weekly_days: list[int]
    yearly_month: int | None
    yearly_day: int | None
    one_time_date: str | None
    scheduled_time: str | None
    original_due_date: str  # YYYY-MM-DD
    last_rolled_date: str | None
    postpone_count: int
    notified_date: str | None
    is_postponed: bool
    is_overdue: bool = False
    exam_mode_exception: bool = False
    google_task_id: str | None = None


@dataclass
class HistoryEntry:
    id: int
    task_id: int | None
    task_name: str
    scheduled_time: str | None
    original_due_date: str
    action_date: str  # YYYY-MM-DD
    logged_at: str    # ISO datetime string
    status: HistoryStatus


@dataclass
class UndoRecord:
    task_id: int
    title: str
    status: Literal["done", "dismissed"]
    history_id: int
    previous_pending: dict
    google_outbox_id: int | None = None
    google_task_id: str | None = None


@dataclass
class TrendBucket:
    label: str
    full_label: str
    done: int = 0
    dismissed: int = 0
    postponed: int = 0

    @property
    def completion_rate(self) -> float:
        resolved = self.done + self.dismissed
        return (self.done / resolved * 100.0) if resolved > 0 else 0.0


@dataclass
class DailyStreak:
    task_id: int
    title: str
    scheduled_time: str | None
    current_streak: int
    best_streak: int
    done_today: bool
    recent_days: list[tuple[str, str]]  # [(YYYY-MM-DD, 'done'|'dismissed'|'postponed'|'none')]


@dataclass
class AnalyticsSummary:
    total_done: int
    total_dismissed: int
    total_postponed: int
    currently_pending: int
    currently_postponed: int
    completion_rate: float
    top_streak: int
    top_streak_task: str
    daily_trends: list[TrendBucket]
    weekly_trends: list[TrendBucket]
    daily_streaks: list[DailyStreak]

"""Two-way Google Tasks sync engine using pure stdlib + Google Apps Script Web App."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .database import Database
from .models import Task
from .scheduler import TaskScheduler


@dataclass
class PreparedSync:
    url: str
    payload: dict[str, Any]
    local_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_outbox_ids: set[int] = field(default_factory=set)
    updated_local_keys: set[str] = field(default_factory=set)
    pushed_gids: set[str] = field(default_factory=set)


@dataclass
class SyncResult:
    ok: bool
    message: str
    changed: bool = False
    pulled_count: int = 0
    created_remote: int = 0
    completed_local: int = 0
    imported_local: int = 0
    deleted_local: int = 0


def post_apps_script(url: str, payload: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
    """POST JSON to a Google Apps Script Web App endpoint and parse the JSON response.

    Uses text/plain to keep Google's Apps Script redirect pipeline smooth with zero extra packages.
    """
    clean_url = (url or "").strip()
    if not clean_url.startswith(("https://", "http://")):
        raise ValueError("Web App URL must start with https://")
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        clean_url,
        data=body,
        headers={"Content-Type": "text/plain;charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {exc.code}: {detail or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error: {exc.reason}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        snippet = raw.strip().replace("\n", " ")[:140]
        raise RuntimeError(
            f"Unexpected non-JSON response from Apps Script (check deployment access is 'Anyone'): {snippet}"
        ) from exc

    if not isinstance(data, dict):
        raise RuntimeError("Invalid response format from Apps Script.")
    if not data.get("ok"):
        raise RuntimeError(str(data.get("error") or "Apps Script returned an error."))
    return data


def test_connection(url: str, api_key: str, list_name: str = "DayPulse") -> dict[str, Any]:
    """Verify Web App URL, secret key, and Tasks API access without modifying tasks."""
    return post_apps_script(
        url,
        {
            "key": api_key,
            "action": "ping",
            "listName": list_name.strip() or "DayPulse",
        },
        timeout=15.0,
    )


class GoogleSyncEngine:
    """Thread-safe split sync: prepare on main thread -> HTTP on worker -> apply on main thread."""

    def __init__(self, db: Database, scheduler: TaskScheduler) -> None:
        self.db = db
        self.scheduler = scheduler

    def is_configured(self) -> bool:
        url = self.db.get_setting("google_script_url", "").strip()
        key = self.db.get_setting("google_api_key", "").strip()
        return bool(url and key)

    def is_enabled(self) -> bool:
        return self.db.get_bool_setting("google_sync_enabled", False) and self.is_configured()

    def prepare_sync(self, now: datetime | None = None) -> PreparedSync | None:
        """Build a pure-Python sync request snapshot (safe to pass to a worker thread)."""
        if not self.is_enabled():
            return None
        now = now or datetime.now()
        url = self.db.get_setting("google_script_url", "").strip()
        key = self.db.get_setting("google_api_key", "").strip()
        list_name = self.db.get_setting("google_list_name", "My Tasks").strip() or "My Tasks"

        ops: list[dict[str, Any]] = []
        local_meta: dict[str, dict[str, Any]] = {}
        pending_outbox_ids: set[int] = set()
        updated_local_keys: set[str] = set()
        pushed_gids: set[str] = set()

        # 1. Outbox operations (complete / reopen / delete queued while user clicked locally).
        outbox_rows = self.db.conn.execute(
            "SELECT id, op, google_task_id FROM google_sync_outbox ORDER BY id ASC"
        ).fetchall()
        for row in outbox_rows:
            oid = int(row["id"])
            gid = str(row["google_task_id"])
            pending_outbox_ids.add(oid)
            pushed_gids.add(gid)
            ops.append({"op": str(row["op"]), "outboxId": oid, "id": gid})

        # 2. Active pending_queue items -> create or update remote Google Tasks.
        pq_rows = self.db.conn.execute(
            """
            SELECT pq.task_id, pq.original_due_date,
                   pq.google_task_id AS pq_gid,
                   pq.google_synced_title AS pq_title,
                   pq.google_synced_notes AS pq_notes,
                   pq.google_synced_due AS pq_due,
                   t.title, t.notes, t.recurrence_type, t.google_task_id AS t_gid
            FROM pending_queue pq
            JOIN tasks t ON t.id = pq.task_id
            WHERE t.is_active = 1
            """
        ).fetchall()

        with self.db.conn:
            for row in pq_rows:
                task_id = int(row["task_id"])
                orig_due = str(row["original_due_date"])
                title = str(row["title"])
                notes = str(row["notes"] or "")
                pq_gid = str(row["pq_gid"]) if row["pq_gid"] else None
                t_gid = str(row["t_gid"]) if row["t_gid"] else None
                rec_type = str(row["recurrence_type"])

                # If a one-time task already has a Google ID on tasks, link it to pending_queue first.
                if not pq_gid and rec_type == "once" and t_gid:
                    pq_gid = t_gid
                    self.db.conn.execute(
                        "UPDATE pending_queue SET google_task_id = ? WHERE task_id = ?",
                        (pq_gid, task_id),
                    )

                local_key = f"pq:{task_id}:{orig_due}"
                local_meta[local_key] = {
                    "task_id": task_id,
                    "original_due_date": orig_due,
                    "title": title,
                    "notes": notes,
                    "due": orig_due,
                    "recurrence_type": rec_type,
                }

                if not pq_gid:
                    ops.append(
                        {
                            "op": "create",
                            "localKey": local_key,
                            "title": title,
                            "notes": notes,
                            "due": orig_due,
                        }
                    )
                    updated_local_keys.add(local_key)
                else:
                    if pq_gid in pushed_gids:
                        continue
                    synced_title = row["pq_title"]
                    synced_notes = row["pq_notes"] if row["pq_notes"] is not None else ""
                    synced_due = row["pq_due"]
                    # Only push update when we previously synced and local fields changed.
                    if synced_title is not None and (
                        title != str(synced_title)
                        or notes != str(synced_notes)
                        or orig_due != str(synced_due or "")
                    ):
                        ops.append(
                            {
                                "op": "update",
                                "localKey": local_key,
                                "id": pq_gid,
                                "title": title,
                                "notes": notes,
                                "due": orig_due,
                            }
                        )
                        updated_local_keys.add(local_key)
                        pushed_gids.add(pq_gid)

        # NOTE: Do NOT send completedMin — Google Tasks API drops all needsAction tasks when completedMin is set!
        payload = {
            "key": key,
            "action": "sync",
            "listName": list_name,
            "ops": ops,
        }
        return PreparedSync(
            url=url,
            payload=payload,
            local_meta=local_meta,
            pending_outbox_ids=pending_outbox_ids,
            updated_local_keys=updated_local_keys,
            pushed_gids=pushed_gids,
        )

    def apply_sync_response(
        self, prepared: PreparedSync, response: dict[str, Any], now: datetime | None = None
    ) -> SyncResult:
        """Apply Apps Script sync response cleanly onto the local SQLite database (main thread)."""
        now = now or datetime.now()
        today = now.date()
        now_iso = now.isoformat(timespec="seconds")

        changed = False
        created_remote = 0
        completed_local = 0
        imported_local = 0
        deleted_local = 0
        op_errors: list[str] = []
        touched_gids: set[str] = set()

        # 1. Reconcile pushed op results.
        with self.db.conn:
            for res in response.get("opResults") or []:
                op = str(res.get("op") or "")
                if not res.get("ok"):
                    op_errors.append(str(res.get("error") or f"{op} failed"))
                    continue

                if op in ("complete", "reopen", "delete"):
                    outbox_id = res.get("outboxId")
                    if outbox_id is not None:
                        self.db.conn.execute(
                            "DELETE FROM google_sync_outbox WHERE id = ?",
                            (int(outbox_id),),
                        )
                    continue

                if op in ("create", "update"):
                    local_key = str(res.get("localKey") or "")
                    gid = str(res.get("id") or "")
                    if gid:
                        touched_gids.add(gid)
                    meta = prepared.local_meta.get(local_key)
                    if not meta or not gid:
                        continue
                    task_id = int(meta["task_id"])
                    orig_due = str(meta["original_due_date"])

                    pq_row = self.db.conn.execute(
                        "SELECT task_id, original_due_date FROM pending_queue WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    if pq_row is not None and str(pq_row["original_due_date"]) == orig_due:
                        self.db.conn.execute(
                            """
                            UPDATE pending_queue
                            SET google_task_id = ?,
                                google_synced_title = ?,
                                google_synced_notes = ?,
                                google_synced_due = ?
                            WHERE task_id = ?
                            """,
                            (gid, meta["title"], meta["notes"], meta["due"], task_id),
                        )
                        if meta["recurrence_type"] == "once":
                            self.db.conn.execute(
                                """
                                UPDATE tasks
                                SET google_task_id = ?,
                                    google_synced_title = ?,
                                    google_synced_notes = ?,
                                    google_synced_due = ?
                                WHERE id = ?
                                """,
                                (gid, meta["title"], meta["notes"], meta["due"], task_id),
                            )
                        if op == "create":
                            created_remote += 1
                    elif op == "create":
                        # User resolved/deleted the task locally while create was in flight!
                        self.db.conn.execute(
                            "INSERT OR REPLACE INTO google_known_completed (google_task_id, status, recorded_at) VALUES (?, 'done', ?)",
                            (gid, now_iso),
                        )
                        self.db.conn.execute(
                            "INSERT INTO google_sync_outbox (op, google_task_id, created_at) VALUES ('complete', ?, ?)",
                            (gid, now_iso),
                        )

        # 2. Reconcile pulled Google Tasks list.
        remote_tasks_raw = response.get("tasks")
        remote_tasks = remote_tasks_raw if isinstance(remote_tasks_raw, list) else []
        remote_ids = {str(gt.get("id") or "") for gt in remote_tasks if gt.get("id")}
        outbox_gids = {
            str(r["google_task_id"])
            for r in self.db.conn.execute("SELECT google_task_id FROM google_sync_outbox").fetchall()
        }
        known_completed = {
            str(r["google_task_id"])
            for r in self.db.conn.execute("SELECT google_task_id FROM google_known_completed").fetchall()
        }
        pq_by_gid: dict[str, Any] = {}
        for r in self.db.conn.execute(
            """
            SELECT pq.task_id, pq.google_task_id, pq.original_due_date,
                   pq.google_synced_title, pq.google_synced_notes, pq.google_synced_due,
                   t.title, t.notes, t.recurrence_type
            FROM pending_queue pq
            JOIN tasks t ON t.id = pq.task_id
            WHERE pq.google_task_id IS NOT NULL
            """
        ).fetchall():
            pq_by_gid[str(r["google_task_id"])] = r

        tasks_by_gid: dict[str, Any] = {}
        for r in self.db.conn.execute(
            "SELECT * FROM tasks WHERE google_task_id IS NOT NULL"
        ).fetchall():
            tasks_by_gid[str(r["google_task_id"])] = r

        for gt in remote_tasks:
            gid = str(gt.get("id") or "")
            if not gid or gid in outbox_gids:
                continue
            r_title = str(gt.get("title") or "").strip()
            r_notes = str(gt.get("notes") or "")
            r_status = str(gt.get("status") or "needsAction")
            r_due_raw = gt.get("due")
            r_due = str(r_due_raw)[:10] if r_due_raw else None

            # Case A: Linked to an active pending_queue item.
            if gid in pq_by_gid:
                pq_row = pq_by_gid[gid]
                task_id = int(pq_row["task_id"])
                local_key = f"pq:{task_id}:{pq_row['original_due_date']}"
                if r_status == "completed":
                    rec = self.scheduler.resolve_task(
                        task_id, "done", now=now, from_google_sync=True
                    )
                    if rec is not None:
                        completed_local += 1
                        changed = True
                elif local_key not in prepared.updated_local_keys and r_title:
                    cur_title = str(pq_row["title"])
                    cur_notes = str(pq_row["notes"] or "")
                    cur_due = str(pq_row["original_due_date"])
                    rec_type = str(pq_row["recurrence_type"])

                    # Check if remote genuinely changed relative to our last synced state.
                    need_update = (
                        r_title != cur_title
                        or r_notes != cur_notes
                        or (rec_type == "once" and r_due is not None and r_due != cur_due)
                    )
                    if need_update:
                        with self.db.conn:
                            self.db.conn.execute(
                                "UPDATE tasks SET title = ?, notes = ?, updated_at = ? WHERE id = ?",
                                (r_title, r_notes, now_iso, task_id),
                            )
                            if rec_type == "once" and r_due:
                                self.db.conn.execute(
                                    "UPDATE tasks SET one_time_date = ? WHERE id = ?",
                                    (r_due, task_id),
                                )
                            self.db.conn.execute(
                                """
                                UPDATE pending_queue
                                SET google_synced_title = ?,
                                    google_synced_notes = ?,
                                    google_synced_due = ?
                                WHERE task_id = ?
                                """,
                                (r_title, r_notes, r_due or cur_due, task_id),
                            )
                        self.scheduler.sync_single_task(task_id, today, now)
                        changed = True
                continue

            # Case B: Linked to an existing non-pending one-time task (e.g., future due date).
            if gid in tasks_by_gid:
                t_row = tasks_by_gid[gid]
                task_id = int(t_row["id"])
                if r_status == "completed":
                    self.db.mark_google_known(gid, "done", now_iso)
                elif gid not in known_completed and bool(t_row["is_active"]):
                    cur_due = str(t_row["one_time_date"] or "")
                    cur_title = str(t_row["title"])
                    cur_notes = str(t_row["notes"] or "")
                    new_due = r_due or cur_due
                    if (
                        (r_title and r_title != cur_title)
                        or r_notes != cur_notes
                        or new_due != cur_due
                    ):
                        with self.db.conn:
                            self.db.conn.execute(
                                """
                                UPDATE tasks
                                SET title = ?, notes = ?, one_time_date = ?,
                                    google_synced_title = ?, google_synced_notes = ?, google_synced_due = ?,
                                    updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    r_title or cur_title,
                                    r_notes,
                                    new_due or None,
                                    r_title or cur_title,
                                    r_notes,
                                    new_due or None,
                                    now_iso,
                                    task_id,
                                ),
                            )
                        self.scheduler.sync_single_task(task_id, today, now)
                        changed = True
                continue

            # Case C: Brand-new task created directly in Google Tasks!
            if r_status != "needsAction" or gid in known_completed or not r_title:
                continue

            due_iso = today.isoformat()
            if r_due:
                try:
                    due_iso = date.fromisoformat(r_due).isoformat()
                except ValueError:
                    due_iso = today.isoformat()

            new_task = self.db.create_task(
                Task(
                    id=None,
                    title=r_title,
                    notes=r_notes,
                    recurrence_type="once",
                    one_time_date=due_iso,
                    scheduled_time=None,
                    is_active=True,
                    exam_mode_exception=False,
                    google_task_id=gid,
                    created_date=min(due_iso, today.isoformat()),
                ),
                now=now,
            )
            if new_task.id is not None:
                with self.db.conn:
                    self.db.conn.execute(
                        """
                        UPDATE tasks
                        SET google_synced_title = ?, google_synced_notes = ?, google_synced_due = ?
                        WHERE id = ?
                        """,
                        (r_title, r_notes, due_iso, new_task.id),
                    )
                self.scheduler.sync_single_task(new_task.id, today, now)
                with self.db.conn:
                    self.db.conn.execute(
                        """
                        UPDATE pending_queue
                        SET google_task_id = ?,
                            google_synced_title = ?,
                            google_synced_notes = ?,
                            google_synced_due = ?
                        WHERE task_id = ?
                        """,
                        (gid, r_title, r_notes, due_iso, new_task.id),
                    )
                imported_local += 1
                changed = True

        # 3. Remote deletion sync: if a linked task vanished from Google Tasks, delete it locally too.
        # Guard strictly: only when the pull list is valid, no op errors occurred, and ID isn't
        # currently queued in outbox or just touched in this round-trip.
        if response.get("ok") is True and isinstance(remote_tasks_raw, list) and not op_errors:
            protected_gids = outbox_gids | known_completed | touched_gids | prepared.pushed_gids
            to_delete_local: list[tuple[int, str]] = []
            seen_task_ids: set[int] = set()

            for gid, pq_row in pq_by_gid.items():
                if gid in remote_ids or gid in protected_gids:
                    continue
                tid = int(pq_row["task_id"])
                if tid not in seen_task_ids:
                    seen_task_ids.add(tid)
                    to_delete_local.append((tid, gid))

            for gid, t_row in tasks_by_gid.items():
                if gid in remote_ids or gid in protected_gids:
                    continue
                if not bool(t_row["is_active"]):
                    continue
                tid = int(t_row["id"])
                if tid not in seen_task_ids:
                    seen_task_ids.add(tid)
                    to_delete_local.append((tid, gid))

            for tid, gid in to_delete_local:
                self.db.mark_google_known(gid, "deleted", now_iso)
                self.db.delete_task(tid, delete_remote=False)
                deleted_local += 1
                changed = True

        ts_label = now.strftime("%Y-%m-%d %H:%M:%S")
        self.db.set_setting("google_last_sync", ts_label)
        if op_errors:
            msg = f"Synced with {len(op_errors)} issue(s): {op_errors[0]}"
        else:
            parts = []
            if created_remote:
                parts.append(f"+{created_remote} sent")
            if imported_local:
                parts.append(f"+{imported_local} imported")
            if completed_local:
                parts.append(f"{completed_local} completed")
            if deleted_local:
                parts.append(f"{deleted_local} deleted")
            detail = ", ".join(parts) if parts else f"{len(remote_tasks)} up to date"
            msg = f"Synced ({detail}) at {now.strftime('%H:%M:%S')}"
        self.db.set_setting("google_last_status", msg)

        return SyncResult(
            ok=not op_errors,
            message=msg,
            changed=changed,
            pulled_count=len(remote_tasks),
            created_remote=created_remote,
            completed_local=completed_local,
            imported_local=imported_local,
            deleted_local=deleted_local,
        )

    def record_error(self, error_msg: str) -> None:
        short = str(error_msg).strip()
        if len(short) > 180:
            short = short[:177] + "…"
        self.db.set_setting("google_last_status", f"Error: {short}")

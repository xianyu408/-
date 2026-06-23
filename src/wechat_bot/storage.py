from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .models import HttpAction, TaskRecord, TaskSchedule


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Storage:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner TEXT NOT NULL,
                    room_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    original_text TEXT NOT NULL,
                    action_json TEXT NOT NULL,
                    schedule_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    next_run_at TEXT,
                    last_result TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tasks_owner_status ON tasks(owner, status);
                CREATE INDEX IF NOT EXISTS idx_tasks_next_run ON tasks(status, next_run_at);

                CREATE TABLE IF NOT EXISTS execution_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER,
                    owner TEXT NOT NULL,
                    room_id TEXT NOT NULL,
                    original_text TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result TEXT,
                    error TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    room_id TEXT PRIMARY KEY,
                    workdir TEXT NOT NULL,
                    thread_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def count_active_tasks(self, owner: str) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM tasks WHERE owner = ? AND status IN ('active', 'paused')",
                (owner,),
            ).fetchone()
            return int(row["c"])

    def add_message(self, room_id: str, sender: str, content: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO messages(room_id, sender, content, created_at) VALUES (?, ?, ?, ?)",
                (room_id, sender, content, utc_now().isoformat()),
            )

    def get_session(self, room_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT room_id, workdir, thread_id FROM sessions WHERE room_id = ?",
                (room_id,),
            ).fetchone()
        if row is None:
            return None
        return {"room_id": row["room_id"], "workdir": row["workdir"], "thread_id": row["thread_id"]}

    def upsert_session_workdir(self, room_id: str, workdir: str) -> None:
        now = utc_now().isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions(room_id, workdir, thread_id, created_at, updated_at)
                VALUES (?, ?, NULL, ?, ?)
                ON CONFLICT(room_id) DO UPDATE SET workdir = excluded.workdir, updated_at = excluded.updated_at
                """,
                (room_id, workdir, now, now),
            )

    def set_session_thread(self, room_id: str, thread_id: str) -> None:
        now = utc_now().isoformat()
        with self.connect() as conn:
            conn.execute(
                "UPDATE sessions SET thread_id = ?, updated_at = ? WHERE room_id = ?",
                (thread_id, now, room_id),
            )

    def clear_session_thread(self, room_id: str) -> None:
        now = utc_now().isoformat()
        with self.connect() as conn:
            conn.execute(
                "UPDATE sessions SET thread_id = NULL, updated_at = ? WHERE room_id = ?",
                (now, room_id),
            )

    def add_task(
        self,
        owner: str,
        room_id: str,
        title: str,
        original_text: str,
        action: HttpAction,
        schedule: TaskSchedule,
        next_run_at: datetime | None,
    ) -> TaskRecord:
        now = utc_now().isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO tasks(owner, room_id, title, original_text, action_json, schedule_json,
                                  status, next_run_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
                """,
                (
                    owner,
                    room_id,
                    title,
                    original_text,
                    action.model_dump_json(),
                    schedule.model_dump_json(),
                    next_run_at.isoformat() if next_run_at else None,
                    now,
                    now,
                ),
            )
            task_id = int(cursor.lastrowid)
        task = self.get_task(task_id)
        if task is None:
            raise RuntimeError("Task was inserted but could not be read back")
        return task

    def get_task(self, task_id: int) -> TaskRecord | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self, owner: str) -> list[TaskRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE owner = ? AND status != 'deleted' ORDER BY id DESC",
                (owner,),
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def list_active_tasks(self) -> list[TaskRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status = 'active' ORDER BY id ASC"
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def set_task_status(self, owner: str, task_id: int, status: str) -> bool:
        now = utc_now().isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ? AND owner = ? AND status != 'deleted'",
                (status, now, task_id, owner),
            )
            return cursor.rowcount > 0

    def update_task_run(self, task_id: int, next_run_at: datetime | None, last_result: str) -> None:
        now = utc_now().isoformat()
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET next_run_at = ?, last_result = ?, updated_at = ? WHERE id = ?",
                (next_run_at.isoformat() if next_run_at else None, last_result[:4000], now, task_id),
            )

    def add_execution_log(
        self,
        task_id: int | None,
        owner: str,
        room_id: str,
        original_text: str,
        status: str,
        result: str | None,
        error: str | None,
        started_at: datetime,
        finished_at: datetime,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO execution_logs(task_id, owner, room_id, original_text, status, result, error, started_at, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    owner,
                    room_id,
                    original_text,
                    status,
                    result,
                    error,
                    started_at.isoformat(),
                    finished_at.isoformat(),
                ),
            )

    def list_recent_execution_results(self, limit: int = 200) -> list[dict[str, str]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT room_id, result
                FROM execution_logs
                WHERE result IS NOT NULL AND result != ''
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [{"room_id": row["room_id"], "result": row["result"]} for row in rows]

    def _row_to_task(self, row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=int(row["id"]),
            owner=row["owner"],
            room_id=row["room_id"],
            title=row["title"],
            original_text=row["original_text"],
            action=HttpAction.model_validate(json.loads(row["action_json"])),
            schedule=TaskSchedule.model_validate(json.loads(row["schedule_json"])),
            status=row["status"],
            next_run_at=datetime.fromisoformat(row["next_run_at"]) if row["next_run_at"] else None,
            last_result=row["last_result"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

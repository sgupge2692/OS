"""学習記録・タスク・試験日の永続化。

講義処理の `jobs.db` とは分離した `study.db` を使う。既存 DB は変更しない。
日付はローカル日付の `YYYY-MM-DD`、作成時刻は UTC ISO で保存する。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

SCHEMA_VERSION = 1
TASK_STATUSES = ("open", "done", "cancelled")

SCHEMA = """
CREATE TABLE IF NOT EXISTS study_sessions (
    id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL UNIQUE,
    studied_on TEXT NOT NULL,
    course TEXT NOT NULL,
    material TEXT,
    start_page INTEGER,
    end_page INTEGER,
    minutes INTEGER NOT NULL,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (minutes > 0),
    CHECK (start_page IS NULL OR start_page >= 0),
    CHECK (end_page IS NULL OR end_page >= 0),
    CHECK (start_page IS NULL OR end_page IS NULL OR end_page >= start_page)
);
CREATE INDEX IF NOT EXISTS idx_sessions_date ON study_sessions(studied_on);
CREATE INDEX IF NOT EXISTS idx_sessions_course ON study_sessions(course);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    course TEXT NOT NULL,
    title TEXT NOT NULL,
    due_on TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    CHECK (status IN ('open', 'done', 'cancelled'))
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_on);

CREATE TABLE IF NOT EXISTS exams (
    id TEXT PRIMARY KEY,
    course TEXT NOT NULL,
    title TEXT,
    exam_on TEXT NOT NULL,
    exam_range TEXT,
    location TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exams_date ON exams(exam_on);
CREATE INDEX IF NOT EXISTS idx_exams_course ON exams(course);
"""


class StudyError(Exception):
    """学習データの検証・保存の失敗。"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _today() -> date:
    return date.today()


def _parse_date(value: str | date | None, field_name: str, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise StudyError(f"{field_name} は必須です")
        return None
    if isinstance(value, date):
        return value.isoformat()
    try:
        parsed = date.fromisoformat(str(value))
    except ValueError as e:
        raise StudyError(f"{field_name} は YYYY-MM-DD で指定してください: {value}") from e
    return parsed.isoformat()


def _optional_int(value: int | str | None, field_name: str) -> int | None:
    if value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as e:
        raise StudyError(f"{field_name} は整数で指定してください: {value}") from e
    if parsed < 0:
        raise StudyError(f"{field_name} は 0 以上で指定してください: {value}")
    return parsed


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _fingerprint(
    studied_on: str,
    course: str,
    material: str | None,
    start_page: int | None,
    end_page: int | None,
    minutes: int,
    notes: str | None,
) -> str:
    payload = json.dumps(
        [studied_on, course, material, start_page, end_page, minutes, notes],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class StudySession:
    id: str
    studied_on: str
    course: str
    minutes: int
    material: str | None = None
    start_page: int | None = None
    end_page: int | None = None
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> StudySession:
        return cls(
            id=row["id"],
            studied_on=row["studied_on"],
            course=row["course"],
            minutes=row["minutes"],
            material=row["material"],
            start_page=row["start_page"],
            end_page=row["end_page"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "studied_on": self.studied_on,
            "course": self.course,
            "minutes": self.minutes,
            "material": self.material,
            "start_page": self.start_page,
            "end_page": self.end_page,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class StudyTask:
    id: str
    course: str
    title: str
    status: str = "open"
    due_on: str | None = None
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""
    completed_at: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> StudyTask:
        return cls(
            id=row["id"],
            course=row["course"],
            title=row["title"],
            status=row["status"],
            due_on=row["due_on"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "course": self.course,
            "title": self.title,
            "status": self.status,
            "due_on": self.due_on,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "completed_at": self.completed_at,
        }


@dataclass
class Exam:
    id: str
    course: str
    exam_on: str
    title: str | None = None
    exam_range: str | None = None
    location: str | None = None
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Exam:
        return cls(
            id=row["id"],
            course=row["course"],
            exam_on=row["exam_on"],
            title=row["title"],
            exam_range=row["exam_range"],
            location=row["location"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "course": self.course,
            "exam_on": self.exam_on,
            "title": self.title,
            "exam_range": self.exam_range,
            "location": self.location,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class StudyStore:
    def __init__(self, database: str | Path):
        self.database = Path(database).expanduser()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            self._migrate(conn)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.database), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """commit/rollback し、必ず close する接続。"""
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _migrate(self, conn: sqlite3.Connection) -> None:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        if current > SCHEMA_VERSION:
            raise StudyError(
                f"学習DBのスキーマが新しすぎます (db={current}, app={SCHEMA_VERSION})"
            )
        if current < 1:
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def add_session(
        self,
        *,
        studied_on: str | date,
        course: str,
        minutes: int,
        material: str | None = None,
        start_page: int | str | None = None,
        end_page: int | str | None = None,
        notes: str | None = None,
    ) -> StudySession:
        studied_on_value = _parse_date(studied_on, "studied_on", required=True)
        assert studied_on_value is not None
        course_value = _clean_text(course)
        if not course_value:
            raise StudyError("course は必須です")
        try:
            minutes_value = int(minutes)
        except (TypeError, ValueError) as e:
            raise StudyError(f"minutes は整数で指定してください: {minutes}") from e
        if minutes_value <= 0:
            raise StudyError("minutes は 1 以上で指定してください")

        start = _optional_int(start_page, "start_page")
        end = _optional_int(end_page, "end_page")
        if start is not None and end is not None and end < start:
            raise StudyError("end_page は start_page 以上で指定してください")

        material_value = _clean_text(material)
        notes_value = _clean_text(notes)
        fingerprint = _fingerprint(
            studied_on_value, course_value, material_value, start, end, minutes_value, notes_value
        )
        session_id = uuid.uuid4().hex
        now = _now()
        try:
            with self._connection() as conn:
                conn.execute(
                    """
                    INSERT INTO study_sessions
                        (id, fingerprint, studied_on, course, material, start_page,
                         end_page, minutes, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        fingerprint,
                        studied_on_value,
                        course_value,
                        material_value,
                        start,
                        end,
                        minutes_value,
                        notes_value,
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as e:
            raise StudyError("同じ学習記録が既にあります") from e

        session = self.get_session(session_id)
        assert session is not None
        return session

    def get_session(self, session_id: str) -> StudySession | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM study_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return StudySession.from_row(row) if row else None

    def list_sessions(
        self,
        *,
        course: str | None = None,
        since: str | date | None = None,
        limit: int = 50,
    ) -> list[StudySession]:
        if limit < 1:
            raise StudyError("limit は 1 以上で指定してください")
        query = "SELECT * FROM study_sessions"
        clauses: list[str] = []
        params: list = []
        if course:
            clauses.append("course = ?")
            params.append(course)
        if since is not None:
            since_value = _parse_date(since, "since", required=True)
            clauses.append("studied_on >= ?")
            params.append(since_value)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY studied_on DESC, created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [StudySession.from_row(row) for row in rows]

    def summary(
        self,
        *,
        course: str | None = None,
        since: str | date | None = None,
    ) -> dict:
        where: list[str] = []
        params: list = []
        if course:
            where.append("course = ?")
            params.append(course)
        if since is not None:
            since_value = _parse_date(since, "since", required=True)
            where.append("studied_on >= ?")
            params.append(since_value)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        pages_expr = (
            "CASE WHEN start_page IS NOT NULL AND end_page IS NOT NULL "
            "THEN end_page - start_page + 1 ELSE 0 END"
        )

        with self._connection() as conn:
            total = conn.execute(
                f"""
                SELECT COUNT(*) AS sessions,
                       COALESCE(SUM(minutes), 0) AS minutes,
                       COALESCE(SUM({pages_expr}), 0) AS pages
                FROM study_sessions{clause}
                """,
                params,
            ).fetchone()
            rows = conn.execute(
                f"""
                SELECT course,
                       COUNT(*) AS sessions,
                       COALESCE(SUM(minutes), 0) AS minutes,
                       COALESCE(SUM({pages_expr}), 0) AS pages
                FROM study_sessions{clause}
                GROUP BY course
                ORDER BY minutes DESC, course
                """,
                params,
            ).fetchall()

        return {
            "sessions": int(total["sessions"]),
            "minutes": int(total["minutes"]),
            "pages": int(total["pages"]),
            "by_course": [
                {
                    "course": row["course"],
                    "sessions": int(row["sessions"]),
                    "minutes": int(row["minutes"]),
                    "pages": int(row["pages"]),
                }
                for row in rows
            ],
        }

    def add_task(
        self,
        *,
        course: str,
        title: str,
        due_on: str | date | None = None,
        notes: str | None = None,
    ) -> StudyTask:
        course_value = _clean_text(course)
        title_value = _clean_text(title)
        if not course_value:
            raise StudyError("course は必須です")
        if not title_value:
            raise StudyError("title は必須です")
        due_value = _parse_date(due_on, "due_on", required=False)
        task_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO tasks (id, course, title, due_on, status, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'open', ?, ?, ?)
                """,
                (task_id, course_value, title_value, due_value, _clean_text(notes), now, now),
            )
        task = self.get_task(task_id)
        assert task is not None
        return task

    def get_task(self, task_id: str) -> StudyTask | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return StudyTask.from_row(row) if row else None

    def list_tasks(
        self,
        *,
        status: str | None = None,
        course: str | None = None,
        limit: int = 100,
    ) -> list[StudyTask]:
        if status is not None and status not in TASK_STATUSES:
            raise StudyError(f"不正な status です: {status}")
        if limit < 1:
            raise StudyError("limit は 1 以上で指定してください")
        query = "SELECT * FROM tasks"
        clauses: list[str] = []
        params: list = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if course:
            clauses.append("course = ?")
            params.append(course)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += (
            " ORDER BY CASE WHEN status = 'open' THEN 0 ELSE 1 END,"
            " due_on IS NULL, due_on, created_at, rowid LIMIT ?"
        )
        params.append(limit)
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [StudyTask.from_row(row) for row in rows]

    def complete_task(self, task_id: str) -> StudyTask:
        task = self.get_task(task_id)
        if task is None:
            raise StudyError(f"タスクが見つかりません: {task_id}")
        if task.status == "done":
            return task
        if task.status != "open":
            raise StudyError(f"{task.status} のタスクは完了できません: {task_id}")
        now = _now()
        with self._connection() as conn:
            conn.execute(
                "UPDATE tasks SET status = 'done', completed_at = ?, updated_at = ? WHERE id = ?",
                (now, now, task_id),
            )
        completed = self.get_task(task_id)
        assert completed is not None
        return completed

    def carryover_tasks(
        self,
        *,
        today: str | date | None = None,
        course: str | None = None,
    ) -> int:
        today_value = _parse_date(today or _today(), "today", required=True)
        assert today_value is not None
        query = (
            "UPDATE tasks SET due_on = ?, updated_at = ? "
            "WHERE status = 'open' AND due_on IS NOT NULL AND due_on < ?"
        )
        params: list = [today_value, _now(), today_value]
        if course:
            query += " AND course = ?"
            params.append(course)
        with self._connection() as conn:
            cur = conn.execute(query, params)
        return cur.rowcount

    def add_exam(
        self,
        *,
        course: str,
        exam_on: str | date,
        title: str | None = None,
        exam_range: str | None = None,
        location: str | None = None,
        notes: str | None = None,
    ) -> Exam:
        course_value = _clean_text(course)
        if not course_value:
            raise StudyError("course は必須です")
        exam_on_value = _parse_date(exam_on, "exam_on", required=True)
        assert exam_on_value is not None
        exam_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO exams
                    (id, course, title, exam_on, exam_range, location, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exam_id,
                    course_value,
                    _clean_text(title),
                    exam_on_value,
                    _clean_text(exam_range),
                    _clean_text(location),
                    _clean_text(notes),
                    now,
                    now,
                ),
            )
        exam = self.get_exam(exam_id)
        assert exam is not None
        return exam

    def get_exam(self, exam_id: str) -> Exam | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        return Exam.from_row(row) if row else None

    def list_exams(
        self,
        *,
        course: str | None = None,
        upcoming_only: bool = False,
        today: str | date | None = None,
    ) -> list[Exam]:
        query = "SELECT * FROM exams"
        clauses: list[str] = []
        params: list = []
        if course:
            clauses.append("course = ?")
            params.append(course)
        if upcoming_only:
            today_value = _parse_date(today or _today(), "today", required=True)
            clauses.append("exam_on >= ?")
            params.append(today_value)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY exam_on, created_at, rowid"
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [Exam.from_row(row) for row in rows]

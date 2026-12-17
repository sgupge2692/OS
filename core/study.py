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

SCHEMA_VERSION = 3
TASK_STATUSES = ("open", "done", "cancelled")
TASK_PRIORITIES = ("high", "normal", "low")
PLAN_STATUSES = ("active", "superseded", "completed")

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
    plan_id TEXT,
    plan_date TEXT,
    priority TEXT NOT NULL DEFAULT 'normal',
    estimated_minutes INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    CHECK (status IN ('open', 'done', 'cancelled'))
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_on);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_plan_day
    ON tasks(plan_id, plan_date) WHERE plan_id IS NOT NULL;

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

CREATE TABLE IF NOT EXISTS study_plans (
    id TEXT PRIMARY KEY,
    course TEXT NOT NULL,
    material TEXT,
    start_page INTEGER NOT NULL,
    end_page INTEGER NOT NULL,
    exam_on TEXT NOT NULL,
    daily_minutes INTEGER NOT NULL,
    difficulty TEXT NOT NULL,
    rest_weekdays TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    revision INTEGER NOT NULL DEFAULT 1,
    parent_id TEXT,
    plan_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status IN ('active', 'superseded', 'completed')),
    CHECK (revision >= 1)
);
CREATE INDEX IF NOT EXISTS idx_plans_course ON study_plans(course);
CREATE INDEX IF NOT EXISTS idx_plans_status ON study_plans(status);
CREATE INDEX IF NOT EXISTS idx_plans_exam ON study_plans(exam_on);

CREATE TABLE IF NOT EXISTS planning_capacity (
    date TEXT PRIMARY KEY,
    available_minutes INTEGER NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (available_minutes >= 0)
);

CREATE TABLE IF NOT EXISTS planning_reviews (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    review_date TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (kind IN ('daily', 'weekly'))
);
CREATE INDEX IF NOT EXISTS idx_reviews_kind_date
    ON planning_reviews(kind, review_date, created_at);

CREATE TABLE IF NOT EXISTS task_moves (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    from_due TEXT,
    to_due TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_moves_task ON task_moves(task_id);
"""

MIGRATION_V2 = """
ALTER TABLE tasks ADD COLUMN plan_id TEXT;
ALTER TABLE tasks ADD COLUMN plan_date TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_plan_day
    ON tasks(plan_id, plan_date) WHERE plan_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS study_plans (
    id TEXT PRIMARY KEY,
    course TEXT NOT NULL,
    material TEXT,
    start_page INTEGER NOT NULL,
    end_page INTEGER NOT NULL,
    exam_on TEXT NOT NULL,
    daily_minutes INTEGER NOT NULL,
    difficulty TEXT NOT NULL,
    rest_weekdays TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    revision INTEGER NOT NULL DEFAULT 1,
    parent_id TEXT,
    plan_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status IN ('active', 'superseded', 'completed')),
    CHECK (revision >= 1)
);
CREATE INDEX IF NOT EXISTS idx_plans_course ON study_plans(course);
CREATE INDEX IF NOT EXISTS idx_plans_status ON study_plans(status);
CREATE INDEX IF NOT EXISTS idx_plans_exam ON study_plans(exam_on);
"""

MIGRATION_V3 = """
ALTER TABLE tasks ADD COLUMN priority TEXT NOT NULL DEFAULT 'normal';
ALTER TABLE tasks ADD COLUMN estimated_minutes INTEGER;

CREATE TABLE IF NOT EXISTS planning_capacity (
    date TEXT PRIMARY KEY,
    available_minutes INTEGER NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (available_minutes >= 0)
);

CREATE TABLE IF NOT EXISTS planning_reviews (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    review_date TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (kind IN ('daily', 'weekly'))
);
CREATE INDEX IF NOT EXISTS idx_reviews_kind_date
    ON planning_reviews(kind, review_date, created_at);

CREATE TABLE IF NOT EXISTS task_moves (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    from_due TEXT,
    to_due TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_moves_task ON task_moves(task_id);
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
    plan_id: str | None = None
    plan_date: str | None = None
    priority: str = "normal"
    estimated_minutes: int | None = None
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
            plan_id=row["plan_id"],
            plan_date=row["plan_date"],
            priority=row["priority"],
            estimated_minutes=row["estimated_minutes"],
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
            "plan_id": self.plan_id,
            "plan_date": self.plan_date,
            "priority": self.priority,
            "estimated_minutes": self.estimated_minutes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "completed_at": self.completed_at,
        }


@dataclass
class StudyPlan:
    id: str
    course: str
    material: str | None
    start_page: int
    end_page: int
    exam_on: str
    daily_minutes: int
    difficulty: str
    rest_weekdays: str | None
    status: str
    revision: int
    parent_id: str | None
    plan: dict
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> StudyPlan:
        try:
            plan = json.loads(row["plan_json"])
        except (TypeError, json.JSONDecodeError) as e:
            raise StudyError(f"計画データが不正です: {row['id']}") from e
        return cls(
            id=row["id"],
            course=row["course"],
            material=row["material"],
            start_page=row["start_page"],
            end_page=row["end_page"],
            exam_on=row["exam_on"],
            daily_minutes=row["daily_minutes"],
            difficulty=row["difficulty"],
            rest_weekdays=row["rest_weekdays"],
            status=row["status"],
            revision=row["revision"],
            parent_id=row["parent_id"],
            plan=plan,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        data = dict(self.plan)
        data.update(
            {
                "id": self.id,
                "status": self.status,
                "revision": self.revision,
                "parent_id": self.parent_id,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }
        )
        return data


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


@dataclass
class PlanningCapacity:
    date: str
    available_minutes: int
    note: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> PlanningCapacity:
        return cls(
            date=row["date"],
            available_minutes=row["available_minutes"],
            note=row["note"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "available_minutes": self.available_minutes,
            "note": self.note,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class PlanningReview:
    id: str
    kind: str
    review_date: str
    period_start: str
    period_end: str
    summary: dict
    created_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> PlanningReview:
        try:
            summary = json.loads(row["summary_json"])
        except (TypeError, json.JSONDecodeError) as e:
            raise StudyError(f"レビューデータが不正です: {row['id']}") from e
        return cls(
            id=row["id"],
            kind=row["kind"],
            review_date=row["review_date"],
            period_start=row["period_start"],
            period_end=row["period_end"],
            summary=summary,
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "review_date": self.review_date,
            "period_start": self.period_start,
            "period_end": self.period_end,
            "summary": self.summary,
            "created_at": self.created_at,
        }


@dataclass
class TaskMove:
    id: str
    task_id: str
    from_due: str | None
    to_due: str
    reason: str | None = None
    created_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> TaskMove:
        return cls(
            id=row["id"],
            task_id=row["task_id"],
            from_due=row["from_due"],
            to_due=row["to_due"],
            reason=row["reason"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "task_id": self.task_id,
            "from_due": self.from_due,
            "to_due": self.to_due,
            "reason": self.reason,
            "created_at": self.created_at,
        }


class StudyStore:
    def __init__(self, database: str | Path, *, readonly: bool = False):
        self.database = Path(database).expanduser()
        self.readonly = readonly
        if readonly:
            if not self.database.exists():
                raise StudyError(f"学習DBが見つかりません: {self.database}")
            return
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            self._migrate(conn)

    def _connect(self) -> sqlite3.Connection:
        if self.readonly:
            uri = f"{self.database.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA foreign_keys=ON")
            return conn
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
            return
        if current < 2:
            conn.executescript(MIGRATION_V2)
            current = 2
            conn.execute("PRAGMA user_version = 2")
        if current < 3:
            conn.executescript(MIGRATION_V3)
            conn.execute("PRAGMA user_version = 3")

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
        plan_id: str | None = None,
        plan_date: str | date | None = None,
        priority: str = "normal",
        estimated_minutes: int | str | None = None,
    ) -> StudyTask:
        course_value = _clean_text(course)
        title_value = _clean_text(title)
        if not course_value:
            raise StudyError("course は必須です")
        if not title_value:
            raise StudyError("title は必須です")
        due_value = _parse_date(due_on, "due_on", required=False)
        plan_date_value = _parse_date(plan_date, "plan_date", required=False)
        plan_id_value = _clean_text(plan_id)
        if plan_id_value and not plan_date_value:
            raise StudyError("plan_id を指定する場合は plan_date も必要です")
        if plan_date_value and not plan_id_value:
            raise StudyError("plan_date を指定する場合は plan_id も必要です")
        priority_value = _clean_text(priority) or "normal"
        if priority_value not in TASK_PRIORITIES:
            raise StudyError(
                f"priority は {', '.join(TASK_PRIORITIES)} から指定してください: {priority}"
            )
        estimated_value = _optional_int(estimated_minutes, "estimated_minutes")
        if estimated_value is not None and estimated_value <= 0:
            raise StudyError("estimated_minutes は 1 以上で指定してください")
        task_id = uuid.uuid4().hex
        now = _now()
        try:
            with self._connection() as conn:
                conn.execute(
                    """
                    INSERT INTO tasks
                        (id, course, title, due_on, status, notes, plan_id, plan_date,
                         priority, estimated_minutes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        course_value,
                        title_value,
                        due_value,
                        _clean_text(notes),
                        plan_id_value,
                        plan_date_value,
                        priority_value,
                        estimated_value,
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as e:
            raise StudyError("同じ計画日のタスクが既にあります") from e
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
        plan_id: str | None = None,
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
        if plan_id:
            clauses.append("plan_id = ?")
            params.append(plan_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += (
            " ORDER BY CASE WHEN status = 'open' THEN 0 ELSE 1 END,"
            " CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,"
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

    def carryover_task(
        self,
        task_id: str,
        *,
        to_due: str | date | None = None,
        remaining_minutes: int | str | None = None,
        reason: str | None = None,
    ) -> StudyTask:
        task = self.get_task(task_id)
        if task is None:
            raise StudyError(f"タスクが見つかりません: {task_id}")
        if task.status != "open":
            raise StudyError(f"{task.status} のタスクは繰り越せません: {task_id}")
        to_value = _parse_date(to_due or _today(), "to_due", required=True)
        assert to_value is not None
        remaining_value = None
        if remaining_minutes is not None:
            remaining_value = _optional_int(remaining_minutes, "remaining_minutes")
            if remaining_value is not None and remaining_value <= 0:
                raise StudyError("remaining_minutes は 1 以上で指定してください")
        now = _now()
        with self._connection() as conn:
            if task.due_on != to_value:
                conn.execute(
                    "INSERT INTO task_moves (id, task_id, from_due, to_due, reason, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (uuid.uuid4().hex, task_id, task.due_on, to_value, _clean_text(reason), now),
                )
            if remaining_value is not None:
                conn.execute(
                    "UPDATE tasks SET due_on = ?, estimated_minutes = ?, updated_at = ? WHERE id = ?",
                    (to_value, remaining_value, now, task_id),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET due_on = ?, updated_at = ? WHERE id = ?",
                    (to_value, now, task_id),
                )
        updated = self.get_task(task_id)
        assert updated is not None
        return updated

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
    def add_plan(
        self,
        *,
        course: str,
        start_page: int,
        end_page: int,
        exam_on: str | date,
        daily_minutes: int,
        difficulty: str,
        plan: dict,
        material: str | None = None,
        rest_weekdays: str | list[int] | tuple[int, ...] | None = None,
        status: str = "active",
        revision: int = 1,
        parent_id: str | None = None,
    ) -> StudyPlan:
        course_value = _clean_text(course)
        if not course_value:
            raise StudyError("course は必須です")
        if status not in PLAN_STATUSES:
            raise StudyError(f"不正な計画 status です: {status}")
        if int(revision) < 1:
            raise StudyError("revision は 1 以上で指定してください")
        exam_value = _parse_date(exam_on, "exam_on", required=True)
        assert exam_value is not None
        try:
            daily_value = int(daily_minutes)
        except (TypeError, ValueError) as e:
            raise StudyError("daily_minutes は整数で指定してください") from e
        if daily_value < 1:
            raise StudyError("daily_minutes は 1 以上で指定してください")
        if isinstance(rest_weekdays, str):
            rest_value = rest_weekdays.strip() or None
        elif rest_weekdays is None:
            rest_value = None
        else:
            rest_value = ",".join(str(day) for day in rest_weekdays)
        plan_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO study_plans
                    (id, course, material, start_page, end_page, exam_on, daily_minutes,
                     difficulty, rest_weekdays, status, revision, parent_id, plan_json,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    course_value,
                    _clean_text(material),
                    int(start_page),
                    int(end_page),
                    exam_value,
                    daily_value,
                    difficulty,
                    rest_value,
                    status,
                    int(revision),
                    _clean_text(parent_id),
                    json.dumps(plan, ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                ),
            )
        saved = self.get_plan(plan_id)
        assert saved is not None
        return saved

    def get_plan(self, plan_id: str) -> StudyPlan | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM study_plans WHERE id = ?", (plan_id,)).fetchone()
        return StudyPlan.from_row(row) if row else None

    def list_plans(
        self,
        *,
        course: str | None = None,
        material: str | None = None,
        active_only: bool = False,
        limit: int = 100,
    ) -> list[StudyPlan]:
        if limit < 1:
            raise StudyError("limit は 1 以上で指定してください")
        query = "SELECT * FROM study_plans"
        clauses: list[str] = []
        params: list = []
        if course:
            clauses.append("course = ?")
            params.append(course)
        if material:
            clauses.append("material = ?")
            params.append(material)
        if active_only:
            clauses.append("status = 'active'")
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC, revision DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [StudyPlan.from_row(row) for row in rows]

    def find_active_plan(
        self, *, course: str, material: str | None = None
    ) -> StudyPlan | None:
        query = "SELECT * FROM study_plans WHERE status = 'active' AND course = ?"
        params: list = [course]
        if material is not None:
            query += " AND material = ?"
            params.append(material)
        query += " ORDER BY created_at DESC, revision DESC, rowid DESC LIMIT 1"
        with self._connection() as conn:
            row = conn.execute(query, params).fetchone()
        return StudyPlan.from_row(row) if row else None

    def set_plan_status(self, plan_id: str, status: str) -> StudyPlan:
        if status not in PLAN_STATUSES:
            raise StudyError(f"不正な計画 status です: {status}")
        plan = self.get_plan(plan_id)
        if plan is None:
            raise StudyError(f"計画が見つかりません: {plan_id}")
        if plan.status == status:
            return plan
        with self._connection() as conn:
            conn.execute(
                "UPDATE study_plans SET status = ?, updated_at = ? WHERE id = ?",
                (status, _now(), plan_id),
            )
        updated = self.get_plan(plan_id)
        assert updated is not None
        return updated

    def cancel_open_tasks_for_plan(self, plan_id: str) -> int:
        with self._connection() as conn:
            cur = conn.execute(
                "UPDATE tasks SET status = 'cancelled', updated_at = ? "
                "WHERE plan_id = ? AND status = 'open'",
                (_now(), plan_id),
            )
        return cur.rowcount

    def get_plan_task(self, plan_id: str, plan_date: str | date) -> StudyTask | None:
        date_value = _parse_date(plan_date, "plan_date", required=True)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE plan_id = ? AND plan_date = ?",
                (plan_id, date_value),
            ).fetchone()
        return StudyTask.from_row(row) if row else None

    def latest_page(self, course: str, material: str | None = None) -> int | None:
        query = "SELECT MAX(end_page) AS page FROM study_sessions WHERE course = ?"
        params: list = [course]
        if material is not None:
            query += " AND material = ?"
            params.append(material)
        query += " AND end_page IS NOT NULL"
        with self._connection() as conn:
            row = conn.execute(query, params).fetchone()
        return int(row["page"]) if row and row["page"] is not None else None

    def set_capacity(
        self,
        *,
        date: str | date,
        available_minutes: int | str,
        note: str | None = None,
    ) -> PlanningCapacity:
        date_value = _parse_date(date, "date", required=True)
        assert date_value is not None
        try:
            minutes_value = int(available_minutes)
        except (TypeError, ValueError) as e:
            raise StudyError("available_minutes は整数で指定してください") from e
        if minutes_value < 0:
            raise StudyError("available_minutes は 0 以上で指定してください")
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO planning_capacity
                    (date, available_minutes, note, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    available_minutes = excluded.available_minutes,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (date_value, minutes_value, _clean_text(note), now, now),
            )
        capacity = self.get_capacity(date_value)
        assert capacity is not None
        return capacity

    def get_capacity(self, date: str | date) -> PlanningCapacity | None:
        date_value = _parse_date(date, "date", required=True)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM planning_capacity WHERE date = ?", (date_value,)
            ).fetchone()
        return PlanningCapacity.from_row(row) if row else None

    def list_capacity(
        self,
        *,
        start: str | date | None = None,
        end: str | date | None = None,
    ) -> list[PlanningCapacity]:
        query = "SELECT * FROM planning_capacity"
        clauses: list[str] = []
        params: list = []
        if start is not None:
            clauses.append("date >= ?")
            params.append(_parse_date(start, "start", required=True))
        if end is not None:
            clauses.append("date <= ?")
            params.append(_parse_date(end, "end", required=True))
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY date"
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [PlanningCapacity.from_row(row) for row in rows]

    def add_review(
        self,
        *,
        kind: str,
        review_date: str | date,
        period_start: str | date,
        period_end: str | date,
        summary: dict,
    ) -> PlanningReview:
        if kind not in ("daily", "weekly"):
            raise StudyError("kind は daily または weekly で指定してください")
        review_value = _parse_date(review_date, "review_date", required=True)
        start_value = _parse_date(period_start, "period_start", required=True)
        end_value = _parse_date(period_end, "period_end", required=True)
        assert review_value is not None and start_value is not None and end_value is not None
        if start_value > end_value:
            raise StudyError("period_start は period_end 以前にしてください")
        review_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO planning_reviews
                    (id, kind, review_date, period_start, period_end, summary_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review_id,
                    kind,
                    review_value,
                    start_value,
                    end_value,
                    json.dumps(summary, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
        saved = self.get_review(review_id)
        assert saved is not None
        return saved

    def get_review(self, review_id: str) -> PlanningReview | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM planning_reviews WHERE id = ?", (review_id,)
            ).fetchone()
        return PlanningReview.from_row(row) if row else None

    def list_reviews(
        self,
        *,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[PlanningReview]:
        if kind is not None and kind not in ("daily", "weekly"):
            raise StudyError("kind は daily または weekly で指定してください")
        if limit < 1:
            raise StudyError("limit は 1 以上で指定してください")
        query = "SELECT * FROM planning_reviews"
        params: list = []
        if kind:
            query += " WHERE kind = ?"
            params.append(kind)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [PlanningReview.from_row(row) for row in rows]

    def move_task_due(
        self,
        task_id: str,
        *,
        to_due: str | date,
        reason: str | None = None,
    ) -> StudyTask:
        task = self.get_task(task_id)
        if task is None:
            raise StudyError(f"タスクが見つかりません: {task_id}")
        if task.status != "open":
            raise StudyError(f"{task.status} のタスクは繰り越せません: {task_id}")
        if task.plan_id:
            raise StudyError(
                "計画タスクは直接繰り越せません。study plan replan を使用してください: "
                f"{task_id}"
            )
        to_value = _parse_date(to_due, "to_due", required=True)
        assert to_value is not None
        if task.due_on == to_value:
            return task
        now = _now()
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO task_moves (id, task_id, from_due, to_due, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex, task_id, task.due_on, to_value, _clean_text(reason), now),
            )
            conn.execute(
                "UPDATE tasks SET due_on = ?, updated_at = ? WHERE id = ?",
                (to_value, now, task_id),
            )
        updated = self.get_task(task_id)
        assert updated is not None
        return updated

    def list_task_moves(
        self,
        *,
        task_id: str | None = None,
        limit: int = 100,
    ) -> list[TaskMove]:
        if limit < 1:
            raise StudyError("limit は 1 以上で指定してください")
        query = "SELECT * FROM task_moves"
        params: list = []
        if task_id:
            query += " WHERE task_id = ?"
            params.append(task_id)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [TaskMove.from_row(row) for row in rows]

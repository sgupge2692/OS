"""就職活動の企業・応募・選考・面接・TODOの永続化。

講義処理の `jobs.db`、学習の `study.db`、フィットネスの `fitness.db` とは分離した
`career.db` を使う。日付は Asia/Tokyo の `YYYY-MM-DD`、日時は Asia/Tokyo の
ISO 8601（+09:00）、作成時刻は UTC ISO で保存する。

個人情報を含むため、外部 API への送信は行わない。既存データは削除せず、
ステータス変更は `status_events` に履歴として残す。
"""

from __future__ import annotations

import sqlite3
import unicodedata
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 1
TIMEZONE = ZoneInfo("Asia/Tokyo")

STATUSES = (
    "INTERESTED",
    "APPLIED",
    "DOCUMENT_SCREENING",
    "APTITUDE_TEST",
    "INTERVIEW",
    "OFFER",
    "REJECTED",
    "WITHDRAWN",
)
TERMINAL_STATUSES = ("OFFER", "REJECTED", "WITHDRAWN")
PRIORITIES = ("high", "normal", "low")
TASK_STATUSES = ("open", "done", "cancelled")
INTERVIEW_STATUSES = ("scheduled", "done", "cancelled")
QUESTION_KINDS = ("asked", "reverse")
QUESTION_STATUSES = ("open", "asked", "answered")

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    industry TEXT,
    location TEXT,
    website TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_companies_industry ON companies(industry);

CREATE TABLE IF NOT EXISTS applications (
    id TEXT PRIMARY KEY,
    company_id TEXT NOT NULL REFERENCES companies(id),
    role TEXT NOT NULL,
    role_key TEXT NOT NULL,
    source TEXT,
    status TEXT NOT NULL DEFAULT 'INTERESTED',
    applied_on TEXT,
    es_deadline TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (company_id, role_key),
    CHECK (status IN ('INTERESTED', 'APPLIED', 'DOCUMENT_SCREENING', 'APTITUDE_TEST',
                      'INTERVIEW', 'OFFER', 'REJECTED', 'WITHDRAWN'))
);
CREATE INDEX IF NOT EXISTS idx_applications_company ON applications(company_id);
CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status);
CREATE INDEX IF NOT EXISTS idx_applications_deadline ON applications(es_deadline);

CREATE TABLE IF NOT EXISTS status_events (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    status TEXT NOT NULL,
    occurred_on TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    CHECK (status IN ('INTERESTED', 'APPLIED', 'DOCUMENT_SCREENING', 'APTITUDE_TEST',
                      'INTERVIEW', 'OFFER', 'REJECTED', 'WITHDRAWN'))
);
CREATE INDEX IF NOT EXISTS idx_events_application ON status_events(application_id);
CREATE INDEX IF NOT EXISTS idx_events_date ON status_events(occurred_on);

CREATE TABLE IF NOT EXISTS interviews (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    round TEXT,
    scheduled_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    format TEXT,
    location TEXT,
    interviewer TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (status IN ('scheduled', 'done', 'cancelled'))
);
CREATE INDEX IF NOT EXISTS idx_interviews_application ON interviews(application_id);
CREATE INDEX IF NOT EXISTS idx_interviews_scheduled ON interviews(scheduled_at);

CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    interview_id TEXT REFERENCES interviews(id),
    kind TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (kind IN ('asked', 'reverse')),
    CHECK (status IN ('open', 'asked', 'answered'))
);
CREATE INDEX IF NOT EXISTS idx_questions_application ON questions(application_id);
CREATE INDEX IF NOT EXISTS idx_questions_kind ON questions(kind, status);

CREATE TABLE IF NOT EXISTS career_tasks (
    id TEXT PRIMARY KEY,
    application_id TEXT REFERENCES applications(id),
    title TEXT NOT NULL,
    due_on TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    priority TEXT NOT NULL DEFAULT 'normal',
    estimated_minutes INTEGER,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    CHECK (status IN ('open', 'done', 'cancelled')),
    CHECK (priority IN ('high', 'normal', 'low'))
);
CREATE INDEX IF NOT EXISTS idx_career_tasks_status ON career_tasks(status);
CREATE INDEX IF NOT EXISTS idx_career_tasks_due ON career_tasks(due_on);
CREATE INDEX IF NOT EXISTS idx_career_tasks_application ON career_tasks(application_id);
"""

UNSET = object()


class CareerError(Exception):
    """就活データの検証・保存の失敗。"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _today() -> date:
    return datetime.now(TIMEZONE).date()


def _parse_date(value: str | date | None, field_name: str, *, required: bool) -> str | None:
    if value is None or value == "":
        if required:
            raise CareerError(f"{field_name} は必須です")
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(TIMEZONE)
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    try:
        parsed = date.fromisoformat(str(value).strip())
    except ValueError as e:
        raise CareerError(f"{field_name} は YYYY-MM-DD で指定してください: {value}") from e
    return parsed.isoformat()


def _parse_datetime(value: str | datetime | None, field_name: str) -> str:
    if value is None or value == "":
        raise CareerError(f"{field_name} は必須です")
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as e:
            raise CareerError(
                f"{field_name} は YYYY-MM-DD HH:MM または ISO 8601 で指定してください: {value}"
            ) from e
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TIMEZONE)
    else:
        parsed = parsed.astimezone(TIMEZONE)
    return parsed.isoformat(timespec="minutes")


def _parse_status(value: str | None, *, required: bool, default: str | None = None) -> str | None:
    status = (value or default or "").strip().upper()
    if not status:
        if required:
            raise CareerError("status は必須です")
        return None
    if status not in STATUSES:
        raise CareerError(f"status は {', '.join(STATUSES)} のいずれかです: {value}")
    return status


def _normalize_key(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value)).strip().casefold()
    return " ".join(text.split())


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value, field_name: str) -> int | None:
    if value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as e:
        raise CareerError(f"{field_name} は整数で指定してください: {value}") from e
    if parsed < 0:
        raise CareerError(f"{field_name} は 0 以上で指定してください: {value}")
    return parsed


def _date_diff(value: str, base: str) -> int:
    return (date.fromisoformat(value) - date.fromisoformat(base)).days


@dataclass
class Company:
    id: str
    name: str
    industry: str | None = None
    location: str | None = None
    website: str | None = None
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Company:
        return cls(
            id=row["id"],
            name=row["name"],
            industry=row["industry"],
            location=row["location"],
            website=row["website"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "industry": self.industry,
            "location": self.location,
            "website": self.website,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class Application:
    id: str
    company_id: str
    role: str
    status: str
    company_name: str = ""
    source: str | None = None
    applied_on: str | None = None
    es_deadline: str | None = None
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Application:
        return cls(
            id=row["id"],
            company_id=row["company_id"],
            role=row["role"],
            status=row["status"],
            company_name=row["company_name"],
            source=row["source"],
            applied_on=row["applied_on"],
            es_deadline=row["es_deadline"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "company_id": self.company_id,
            "company": self.company_name,
            "role": self.role,
            "status": self.status,
            "source": self.source,
            "applied_on": self.applied_on,
            "es_deadline": self.es_deadline,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class StatusEvent:
    id: str
    application_id: str
    status: str
    occurred_on: str
    note: str | None = None
    created_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> StatusEvent:
        return cls(
            id=row["id"],
            application_id=row["application_id"],
            status=row["status"],
            occurred_on=row["occurred_on"],
            note=row["note"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "application_id": self.application_id,
            "status": self.status,
            "occurred_on": self.occurred_on,
            "note": self.note,
            "created_at": self.created_at,
        }


@dataclass
class Interview:
    id: str
    application_id: str
    scheduled_at: str
    status: str = "scheduled"
    round: str | None = None
    format: str | None = None
    location: str | None = None
    interviewer: str | None = None
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""
    company_name: str = ""
    role: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Interview:
        return cls(
            id=row["id"],
            application_id=row["application_id"],
            scheduled_at=row["scheduled_at"],
            status=row["status"],
            round=row["round"],
            format=row["format"],
            location=row["location"],
            interviewer=row["interviewer"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            company_name=row["company_name"],
            role=row["role"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "application_id": self.application_id,
            "company": self.company_name,
            "role": self.role,
            "round": self.round,
            "scheduled_at": self.scheduled_at,
            "status": self.status,
            "format": self.format,
            "location": self.location,
            "interviewer": self.interviewer,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class Question:
    id: str
    application_id: str
    kind: str
    question: str
    status: str
    interview_id: str | None = None
    answer: str | None = None
    created_at: str = ""
    updated_at: str = ""
    company_name: str = ""
    role: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Question:
        return cls(
            id=row["id"],
            application_id=row["application_id"],
            kind=row["kind"],
            question=row["question"],
            status=row["status"],
            interview_id=row["interview_id"],
            answer=row["answer"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            company_name=row["company_name"],
            role=row["role"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "application_id": self.application_id,
            "company": self.company_name,
            "role": self.role,
            "interview_id": self.interview_id,
            "kind": self.kind,
            "question": self.question,
            "answer": self.answer,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class CareerTask:
    id: str
    title: str
    status: str = "open"
    priority: str = "normal"
    application_id: str | None = None
    due_on: str | None = None
    estimated_minutes: int | None = None
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""
    completed_at: str | None = None
    company_name: str = ""
    role: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> CareerTask:
        return cls(
            id=row["id"],
            title=row["title"],
            status=row["status"],
            priority=row["priority"],
            application_id=row["application_id"],
            due_on=row["due_on"],
            estimated_minutes=row["estimated_minutes"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            company_name=row["company_name"] or "",
            role=row["role"] or "",
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "application_id": self.application_id,
            "company": self.company_name,
            "role": self.role,
            "title": self.title,
            "due_on": self.due_on,
            "status": self.status,
            "priority": self.priority,
            "estimated_minutes": self.estimated_minutes,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "completed_at": self.completed_at,
        }


_APPLICATION_SELECT = """
    SELECT a.*, c.name AS company_name
    FROM applications a
    JOIN companies c ON c.id = a.company_id
"""

_INTERVIEW_SELECT = """
    SELECT i.*, c.name AS company_name, a.role AS role
    FROM interviews i
    JOIN applications a ON a.id = i.application_id
    JOIN companies c ON c.id = a.company_id
"""

_QUESTION_SELECT = """
    SELECT q.*, c.name AS company_name, a.role AS role
    FROM questions q
    JOIN applications a ON a.id = q.application_id
    JOIN companies c ON c.id = a.company_id
"""

_TASK_SELECT = """
    SELECT t.*, COALESCE(c.name, '') AS company_name, COALESCE(a.role, '') AS role
    FROM career_tasks t
    LEFT JOIN applications a ON a.id = t.application_id
    LEFT JOIN companies c ON c.id = a.company_id
"""


class CareerStore:
    def __init__(self, database: str | Path, *, readonly: bool = False):
        self.database = Path(database).expanduser()
        self.readonly = readonly
        if readonly:
            if not self.database.exists():
                raise CareerError(f"就活DBがありません: {self.database}")
            return
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            self._migrate(conn)

    def _connect(self) -> sqlite3.Connection:
        if self.readonly:
            conn = sqlite3.connect(
                f"{self.database.resolve().as_uri()}?mode=ro", uri=True, timeout=10
            )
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
            raise CareerError(
                f"就活DBのスキーマが新しすぎます (db={current}, app={SCHEMA_VERSION})"
            )
        if current < 1:
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    # -- 企業 -------------------------------------------------------------

    def add_company(
        self,
        *,
        name: str,
        industry: str | None = None,
        location: str | None = None,
        website: str | None = None,
        notes: str | None = None,
    ) -> Company:
        name_value = _clean_text(name)
        if not name_value:
            raise CareerError("name は必須です")
        company_id = uuid.uuid4().hex
        now = _now()
        try:
            with self._connection() as conn:
                conn.execute(
                    """
                    INSERT INTO companies
                        (id, name, name_key, industry, location, website, notes,
                         created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        company_id,
                        name_value,
                        _normalize_key(name_value),
                        _clean_text(industry),
                        _clean_text(location),
                        _clean_text(website),
                        _clean_text(notes),
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as e:
            raise CareerError(f"同じ企業が既にあります: {name_value}") from e
        company = self.get_company(company_id)
        assert company is not None
        return company

    def get_company(self, company_id: str) -> Company | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM companies WHERE id = ?", (company_id,)
            ).fetchone()
        return Company.from_row(row) if row else None

    def find_company(self, name_or_id: str) -> Company | None:
        value = _clean_text(name_or_id)
        if not value:
            return None
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM companies WHERE id = ? OR name_key = ?",
                (value, _normalize_key(value)),
            ).fetchone()
            if row is None and len(value) >= 6:
                rows = conn.execute(
                    "SELECT * FROM companies WHERE id LIKE ? LIMIT 2", (f"{value}%",)
                ).fetchall()
                if len(rows) == 1:
                    row = rows[0]
        return Company.from_row(row) if row else None

    def resolve_company(self, name_or_id: str) -> Company:
        company = self.find_company(name_or_id)
        if company is None:
            raise CareerError(f"企業が見つかりません: {name_or_id}")
        return company

    def update_company(
        self,
        company: str,
        *,
        name=UNSET,
        industry=UNSET,
        location=UNSET,
        website=UNSET,
        notes=UNSET,
    ) -> Company:
        current = self.resolve_company(company)
        updates: dict[str, object] = {}
        if name is not UNSET:
            name_value = _clean_text(name)
            if not name_value:
                raise CareerError("name は必須です")
            updates["name"] = name_value
            updates["name_key"] = _normalize_key(name_value)
        for field, value in (
            ("industry", industry),
            ("location", location),
            ("website", website),
            ("notes", notes),
        ):
            if value is not UNSET:
                updates[field] = _clean_text(value)
        if not updates:
            raise CareerError("更新する項目がありません")
        updates["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        try:
            with self._connection() as conn:
                conn.execute(
                    f"UPDATE companies SET {assignments} WHERE id = ?",
                    (*updates.values(), current.id),
                )
        except sqlite3.IntegrityError as e:
            raise CareerError(f"同じ企業が既にあります: {updates.get('name', current.name)}") from e
        updated = self.get_company(current.id)
        assert updated is not None
        return updated

    def list_companies(
        self, *, query: str | None = None, industry: str | None = None
    ) -> list[Company]:
        clauses: list[str] = []
        params: list = []
        if query:
            key = f"%{_normalize_key(query)}%"
            clauses.append(
                "(name_key LIKE ? OR LOWER(COALESCE(industry, '')) LIKE ? "
                "OR LOWER(COALESCE(location, '')) LIKE ?)"
            )
            params.extend([key, key, key])
        if industry:
            clauses.append("industry = ?")
            params.append(industry)
        sql = "SELECT * FROM companies"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY name"
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [Company.from_row(row) for row in rows]

    # -- 応募 -------------------------------------------------------------

    def add_application(
        self,
        *,
        company: str,
        role: str,
        status: str = "INTERESTED",
        source: str | None = None,
        applied_on: str | date | None = None,
        es_deadline: str | date | None = None,
        notes: str | None = None,
        occurred_on: str | date | None = None,
    ) -> Application:
        company_row = self.resolve_company(company)
        role_value = _clean_text(role)
        if not role_value:
            raise CareerError("role は必須です")
        status_value = _parse_status(status, required=True)
        assert status_value is not None
        applied_value = _parse_date(applied_on, "applied_on", required=False)
        event_on = _parse_date(occurred_on, "occurred_on", required=False)
        if status_value == "APPLIED" and applied_value is None:
            applied_value = event_on or _today().isoformat()
        if event_on is None:
            event_on = applied_value or _today().isoformat()
        deadline_value = _parse_date(es_deadline, "es_deadline", required=False)

        application_id = uuid.uuid4().hex
        now = _now()
        try:
            with self._connection() as conn:
                conn.execute(
                    """
                    INSERT INTO applications
                        (id, company_id, role, role_key, source, status, applied_on,
                         es_deadline, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        application_id,
                        company_row.id,
                        role_value,
                        _normalize_key(role_value),
                        _clean_text(source),
                        status_value,
                        applied_value,
                        deadline_value,
                        _clean_text(notes),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO status_events
                        (id, application_id, status, occurred_on, note, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uuid.uuid4().hex,
                        application_id,
                        status_value,
                        event_on,
                        "応募を登録",
                        now,
                    ),
                )
        except sqlite3.IntegrityError as e:
            raise CareerError(
                f"同じ企業・職種の応募が既にあります: {company_row.name} / {role_value}"
            ) from e
        application = self.get_application(application_id)
        assert application is not None
        return application

    def get_application(self, application_id: str) -> Application | None:
        with self._connection() as conn:
            row = conn.execute(
                _APPLICATION_SELECT + " WHERE a.id = ?", (application_id,)
            ).fetchone()
        return Application.from_row(row) if row else None

    def find_application(self, application_id: str) -> Application | None:
        value = _clean_text(application_id)
        if not value:
            return None
        with self._connection() as conn:
            row = conn.execute(
                _APPLICATION_SELECT + " WHERE a.id = ?", (value,)
            ).fetchone()
            if row is None and len(value) >= 6:
                rows = conn.execute(
                    _APPLICATION_SELECT + " WHERE a.id LIKE ? LIMIT 2", (f"{value}%",)
                ).fetchall()
                if len(rows) == 1:
                    row = rows[0]
        return Application.from_row(row) if row else None

    def resolve_application(self, application_id: str) -> Application:
        application = self.find_application(application_id)
        if application is None:
            raise CareerError(f"応募が見つかりません: {application_id}")
        return application

    def list_applications(
        self, *, company: str | None = None, status: str | None = None
    ) -> list[Application]:
        clauses: list[str] = []
        params: list = []
        if company:
            clauses.append("a.company_id = ?")
            params.append(self.resolve_company(company).id)
        if status:
            clauses.append("a.status = ?")
            params.append(_parse_status(status, required=True))
        sql = _APPLICATION_SELECT
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY a.updated_at DESC, a.rowid DESC"
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [Application.from_row(row) for row in rows]

    def update_application(
        self,
        application: str,
        *,
        role=UNSET,
        source=UNSET,
        applied_on=UNSET,
        es_deadline=UNSET,
        notes=UNSET,
    ) -> Application:
        current = self.resolve_application(application)
        updates: dict[str, object] = {}
        if role is not UNSET:
            role_value = _clean_text(role)
            if not role_value:
                raise CareerError("role は必須です")
            updates["role"] = role_value
            updates["role_key"] = _normalize_key(role_value)
        if source is not UNSET:
            updates["source"] = _clean_text(source)
        if applied_on is not UNSET:
            updates["applied_on"] = _parse_date(applied_on, "applied_on", required=False)
        if es_deadline is not UNSET:
            updates["es_deadline"] = _parse_date(es_deadline, "es_deadline", required=False)
        if notes is not UNSET:
            updates["notes"] = _clean_text(notes)
        if not updates:
            raise CareerError("更新する項目がありません")
        updates["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        try:
            with self._connection() as conn:
                conn.execute(
                    f"UPDATE applications SET {assignments} WHERE id = ?",
                    (*updates.values(), current.id),
                )
        except sqlite3.IntegrityError as e:
            raise CareerError("同じ企業・職種の応募が既にあります") from e
        updated = self.get_application(current.id)
        assert updated is not None
        return updated

    def change_status(
        self,
        application: str,
        status: str,
        *,
        occurred_on: str | date | None = None,
        note: str | None = None,
    ) -> tuple[Application, StatusEvent]:
        current = self.resolve_application(application)
        status_value = _parse_status(status, required=True)
        assert status_value is not None
        if status_value == current.status:
            raise CareerError(f"既に {status_value} です")
        event_on = _parse_date(occurred_on or _today(), "occurred_on", required=True)
        assert event_on is not None
        now = _now()
        applied_on = current.applied_on
        if status_value == "APPLIED" and applied_on is None:
            applied_on = event_on
        event_id = uuid.uuid4().hex
        with self._connection() as conn:
            conn.execute(
                """
                UPDATE applications
                SET status = ?, applied_on = ?, updated_at = ?
                WHERE id = ?
                """,
                (status_value, applied_on, now, current.id),
            )
            conn.execute(
                """
                INSERT INTO status_events
                    (id, application_id, status, occurred_on, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    current.id,
                    status_value,
                    event_on,
                    _clean_text(note),
                    now,
                ),
            )
        updated = self.get_application(current.id)
        assert updated is not None
        event = self._get_event(event_id)
        assert event is not None
        return updated, event

    def _get_event(self, event_id: str) -> StatusEvent | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM status_events WHERE id = ?", (event_id,)
            ).fetchone()
        return StatusEvent.from_row(row) if row else None

    def list_status_events(self, application: str) -> list[StatusEvent]:
        application_row = self.resolve_application(application)
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM status_events
                WHERE application_id = ?
                ORDER BY occurred_on DESC, created_at DESC, rowid DESC
                """,
                (application_row.id,),
            ).fetchall()
        return [StatusEvent.from_row(row) for row in rows]

    # -- 面接 -------------------------------------------------------------

    def add_interview(
        self,
        *,
        application: str,
        scheduled_at: str | datetime,
        round: str | None = None,
        format: str | None = None,
        location: str | None = None,
        interviewer: str | None = None,
        notes: str | None = None,
    ) -> Interview:
        application_row = self.resolve_application(application)
        scheduled_value = _parse_datetime(scheduled_at, "scheduled_at")
        interview_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO interviews
                    (id, application_id, round, scheduled_at, status, format,
                     location, interviewer, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'scheduled', ?, ?, ?, ?, ?, ?)
                """,
                (
                    interview_id,
                    application_row.id,
                    _clean_text(round),
                    scheduled_value,
                    _clean_text(format),
                    _clean_text(location),
                    _clean_text(interviewer),
                    _clean_text(notes),
                    now,
                    now,
                ),
            )
        interview = self.get_interview(interview_id)
        assert interview is not None
        return interview

    def get_interview(self, interview_id: str) -> Interview | None:
        with self._connection() as conn:
            row = conn.execute(
                _INTERVIEW_SELECT + " WHERE i.id = ?", (interview_id,)
            ).fetchone()
        return Interview.from_row(row) if row else None

    def resolve_interview(self, interview_id: str) -> Interview:
        interview = self.get_interview(interview_id)
        if interview is None and _clean_text(interview_id) and len(str(interview_id)) >= 6:
            with self._connection() as conn:
                rows = conn.execute(
                    _INTERVIEW_SELECT + " WHERE i.id LIKE ? LIMIT 2",
                    (f"{interview_id}%",),
                ).fetchall()
            if len(rows) == 1:
                interview = Interview.from_row(rows[0])
        if interview is None:
            raise CareerError(f"面接が見つかりません: {interview_id}")
        return interview

    def list_interviews(
        self,
        *,
        application: str | None = None,
        upcoming: bool = False,
        today: str | date | None = None,
        limit: int = 50,
    ) -> list[Interview]:
        if limit < 1:
            raise CareerError("limit は 1 以上で指定してください")
        clauses: list[str] = []
        params: list = []
        if application:
            clauses.append("i.application_id = ?")
            params.append(self.resolve_application(application).id)
        if upcoming:
            today_value = _parse_date(today or _today(), "today", required=True)
            clauses.append("i.status = 'scheduled' AND substr(i.scheduled_at, 1, 10) >= ?")
            params.append(today_value)
        sql = _INTERVIEW_SELECT
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY i.scheduled_at, i.rowid LIMIT ?"
        params.append(limit)
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [Interview.from_row(row) for row in rows]

    def set_interview_status(
        self, interview: str, status: str, *, notes: str | None = None
    ) -> Interview:
        current = self.resolve_interview(interview)
        status_value = (status or "").strip().lower()
        if status_value not in INTERVIEW_STATUSES:
            raise CareerError(
                f"面接の status は {', '.join(INTERVIEW_STATUSES)} のいずれかです: {status}"
            )
        updates: dict[str, object] = {"status": status_value, "updated_at": _now()}
        if notes is not None:
            updates["notes"] = _clean_text(notes)
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with self._connection() as conn:
            conn.execute(
                f"UPDATE interviews SET {assignments} WHERE id = ?",
                (*updates.values(), current.id),
            )
        updated = self.get_interview(current.id)
        assert updated is not None
        return updated

    # -- 質問・逆質問 -----------------------------------------------------

    def add_question(
        self,
        *,
        application: str,
        question: str,
        kind: str = "asked",
        answer: str | None = None,
        status: str | None = None,
        interview: str | None = None,
    ) -> Question:
        application_row = self.resolve_application(application)
        question_value = _clean_text(question)
        if not question_value:
            raise CareerError("question は必須です")
        kind_value = (kind or "").strip().lower()
        if kind_value not in QUESTION_KINDS:
            raise CareerError(
                f"kind は {', '.join(QUESTION_KINDS)} のいずれかです: {kind}"
            )
        interview_id = None
        if interview:
            interview_row = self.resolve_interview(interview)
            if interview_row.application_id != application_row.id:
                raise CareerError("面接が指定した応募に属していません")
            interview_id = interview_row.id
        if status:
            status_value = (status or "").strip().lower()
            if status_value not in QUESTION_STATUSES:
                raise CareerError(
                    f"status は {', '.join(QUESTION_STATUSES)} のいずれかです: {status}"
                )
        elif _clean_text(answer):
            status_value = "answered"
        else:
            status_value = "asked" if kind_value == "asked" else "open"

        question_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO questions
                    (id, application_id, interview_id, kind, question, answer,
                     status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    question_id,
                    application_row.id,
                    interview_id,
                    kind_value,
                    question_value,
                    _clean_text(answer),
                    status_value,
                    now,
                    now,
                ),
            )
        result = self.get_question(question_id)
        assert result is not None
        return result

    def get_question(self, question_id: str) -> Question | None:
        with self._connection() as conn:
            row = conn.execute(
                _QUESTION_SELECT + " WHERE q.id = ?", (question_id,)
            ).fetchone()
        return Question.from_row(row) if row else None

    def resolve_question(self, question_id: str) -> Question:
        question = self.get_question(question_id)
        if question is None and _clean_text(question_id) and len(str(question_id)) >= 6:
            with self._connection() as conn:
                rows = conn.execute(
                    _QUESTION_SELECT + " WHERE q.id LIKE ? LIMIT 2",
                    (f"{question_id}%",),
                ).fetchall()
            if len(rows) == 1:
                question = Question.from_row(rows[0])
        if question is None:
            raise CareerError(f"質問が見つかりません: {question_id}")
        return question

    def list_questions(
        self,
        *,
        application: str | None = None,
        kind: str | None = None,
        status: str | None = None,
    ) -> list[Question]:
        clauses: list[str] = []
        params: list = []
        if application:
            clauses.append("q.application_id = ?")
            params.append(self.resolve_application(application).id)
        if kind:
            kind_value = kind.strip().lower()
            if kind_value not in QUESTION_KINDS:
                raise CareerError(
                    f"kind は {', '.join(QUESTION_KINDS)} のいずれかです: {kind}"
                )
            clauses.append("q.kind = ?")
            params.append(kind_value)
        if status:
            status_value = status.strip().lower()
            if status_value not in QUESTION_STATUSES:
                raise CareerError(
                    f"status は {', '.join(QUESTION_STATUSES)} のいずれかです: {status}"
                )
            clauses.append("q.status = ?")
            params.append(status_value)
        sql = _QUESTION_SELECT
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY q.created_at DESC, q.rowid DESC"
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [Question.from_row(row) for row in rows]

    def update_question(
        self,
        question: str,
        *,
        answer=UNSET,
        status=UNSET,
    ) -> Question:
        current = self.resolve_question(question)
        updates: dict[str, object] = {}
        if answer is not UNSET:
            updates["answer"] = _clean_text(answer)
        if status is not UNSET:
            status_value = (status or "").strip().lower()
            if status_value not in QUESTION_STATUSES:
                raise CareerError(
                    f"status は {', '.join(QUESTION_STATUSES)} のいずれかです: {status}"
                )
            updates["status"] = status_value
        if not updates:
            raise CareerError("更新する項目がありません")
        updates["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with self._connection() as conn:
            conn.execute(
                f"UPDATE questions SET {assignments} WHERE id = ?",
                (*updates.values(), current.id),
            )
        updated = self.get_question(current.id)
        assert updated is not None
        return updated

    # -- TODO -------------------------------------------------------------

    def add_task(
        self,
        *,
        title: str,
        application: str | None = None,
        due_on: str | date | None = None,
        priority: str = "normal",
        estimated_minutes: int | str | None = None,
        notes: str | None = None,
    ) -> CareerTask:
        title_value = _clean_text(title)
        if not title_value:
            raise CareerError("title は必須です")
        application_id = None
        if application:
            application_id = self.resolve_application(application).id
        due_value = _parse_date(due_on, "due_on", required=False)
        priority_value = (priority or "").strip().lower()
        if priority_value not in PRIORITIES:
            raise CareerError(
                f"priority は {', '.join(PRIORITIES)} のいずれかです: {priority}"
            )
        minutes_value = _optional_int(estimated_minutes, "estimated_minutes")
        task_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO career_tasks
                    (id, application_id, title, due_on, status, priority,
                     estimated_minutes, notes, created_at, updated_at, completed_at)
                VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, NULL)
                """,
                (
                    task_id,
                    application_id,
                    title_value,
                    due_value,
                    priority_value,
                    minutes_value,
                    _clean_text(notes),
                    now,
                    now,
                ),
            )
        task = self.get_task(task_id)
        assert task is not None
        return task

    def get_task(self, task_id: str) -> CareerTask | None:
        with self._connection() as conn:
            row = conn.execute(
                _TASK_SELECT + " WHERE t.id = ?", (task_id,)
            ).fetchone()
        return CareerTask.from_row(row) if row else None

    def resolve_task(self, task_id: str) -> CareerTask:
        task = self.get_task(task_id)
        if task is None and _clean_text(task_id) and len(str(task_id)) >= 6:
            with self._connection() as conn:
                rows = conn.execute(
                    _TASK_SELECT + " WHERE t.id LIKE ? LIMIT 2", (f"{task_id}%",)
                ).fetchall()
            if len(rows) == 1:
                task = CareerTask.from_row(rows[0])
        if task is None:
            raise CareerError(f"TODOが見つかりません: {task_id}")
        return task

    def list_tasks(
        self,
        *,
        application: str | None = None,
        status: str | None = None,
        due_within: int | None = None,
        today: str | date | None = None,
    ) -> list[CareerTask]:
        clauses: list[str] = []
        params: list = []
        if application:
            clauses.append("t.application_id = ?")
            params.append(self.resolve_application(application).id)
        if status:
            status_value = (status or "").strip().lower()
            if status_value not in TASK_STATUSES:
                raise CareerError(
                    f"status は {', '.join(TASK_STATUSES)} のいずれかです: {status}"
                )
            clauses.append("t.status = ?")
            params.append(status_value)
        if due_within is not None:
            if due_within < 0:
                raise CareerError("due_within は 0 以上で指定してください")
            today_value = _parse_date(today or _today(), "today", required=True)
            assert today_value is not None
            end = (date.fromisoformat(today_value) + timedelta(days=due_within)).isoformat()
            clauses.append("t.due_on IS NOT NULL AND t.due_on <= ?")
            params.append(end)
        sql = _TASK_SELECT
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += """
            ORDER BY t.status, COALESCE(t.due_on, '9999-12-31'), t.rowid
        """
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [CareerTask.from_row(row) for row in rows]

    def complete_task(self, task: str) -> CareerTask:
        current = self.resolve_task(task)
        if current.status == "done":
            return current
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                UPDATE career_tasks
                SET status = 'done', completed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, current.id),
            )
        updated = self.get_task(current.id)
        assert updated is not None
        return updated

    # -- 期限・集計 -------------------------------------------------------

    def deadlines(
        self,
        *,
        days: int = 14,
        today: str | date | None = None,
        company: str | None = None,
    ) -> list[dict]:
        if days < 0 or days > 365:
            raise CareerError("days は 0〜365 で指定してください")
        today_value = _parse_date(today or _today(), "today", required=True)
        assert today_value is not None
        end = (date.fromisoformat(today_value) + timedelta(days=days)).isoformat()
        company_id = self.resolve_company(company).id if company else None

        items: list[dict] = []
        with self._connection() as conn:
            es_clauses = [
                "a.es_deadline IS NOT NULL",
                "a.es_deadline <= ?",
                "a.status NOT IN (?, ?, ?)",
            ]
            es_params: list = [end, *TERMINAL_STATUSES]
            if company_id:
                es_clauses.append("a.company_id = ?")
                es_params.append(company_id)
            rows = conn.execute(
                _APPLICATION_SELECT + " WHERE " + " AND ".join(es_clauses),
                es_params,
            ).fetchall()
            for row in rows:
                application = Application.from_row(row)
                items.append(
                    {
                        "kind": "es_deadline",
                        "date": application.es_deadline,
                        "time": None,
                        "title": f"ES提出期限: {application.company_name} / {application.role}",
                        "company": application.company_name,
                        "role": application.role,
                        "application_id": application.id,
                        "interview_id": None,
                        "task_id": None,
                        "overdue": application.es_deadline < today_value,
                        "days_left": _date_diff(application.es_deadline, today_value),
                    }
                )

            interview_clauses = [
                "i.status = 'scheduled'",
                "substr(i.scheduled_at, 1, 10) >= ?",
                "substr(i.scheduled_at, 1, 10) <= ?",
            ]
            interview_params: list = [today_value, end]
            if company_id:
                interview_clauses.append("a.company_id = ?")
                interview_params.append(company_id)
            rows = conn.execute(
                _INTERVIEW_SELECT + " WHERE " + " AND ".join(interview_clauses),
                interview_params,
            ).fetchall()
            for row in rows:
                interview = Interview.from_row(row)
                scheduled_date = interview.scheduled_at[:10]
                items.append(
                    {
                        "kind": "interview",
                        "date": scheduled_date,
                        "time": interview.scheduled_at[11:16],
                        "title": (
                            f"面接: {interview.company_name} / {interview.role}"
                            + (f" ({interview.round})" if interview.round else "")
                        ),
                        "company": interview.company_name,
                        "role": interview.role,
                        "application_id": interview.application_id,
                        "interview_id": interview.id,
                        "task_id": None,
                        "overdue": False,
                        "days_left": _date_diff(scheduled_date, today_value),
                    }
                )

            task_clauses = ["t.status = 'open'", "t.due_on IS NOT NULL", "t.due_on <= ?"]
            task_params: list = [end]
            if company_id:
                task_clauses.append("a.company_id = ?")
                task_params.append(company_id)
            rows = conn.execute(
                _TASK_SELECT + " WHERE " + " AND ".join(task_clauses), task_params
            ).fetchall()
            for row in rows:
                task = CareerTask.from_row(row)
                items.append(
                    {
                        "kind": "task",
                        "date": task.due_on,
                        "time": None,
                        "title": f"TODO: {task.title}",
                        "company": task.company_name,
                        "role": task.role,
                        "application_id": task.application_id,
                        "interview_id": None,
                        "task_id": task.id,
                        "overdue": task.due_on < today_value,
                        "days_left": _date_diff(task.due_on, today_value),
                    }
                )

        items.sort(key=lambda item: (item["date"], item["time"] or "", item["kind"]))
        return items

    def summary(self, *, days: int = 30, today: str | date | None = None) -> dict:
        if days < 1 or days > 365:
            raise CareerError("days は 1〜365 で指定してください")
        today_value = _parse_date(today or _today(), "today", required=True)
        assert today_value is not None
        since = (date.fromisoformat(today_value) - timedelta(days=days - 1)).isoformat()
        soon = (date.fromisoformat(today_value) + timedelta(days=7)).isoformat()

        with self._connection() as conn:
            company_count = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
            app_rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM applications GROUP BY status"
            ).fetchall()
            by_status = {status: 0 for status in STATUSES}
            for row in app_rows:
                by_status[row["status"]] = int(row["count"])
            total_applications = sum(by_status.values())

            by_company_rows = conn.execute(
                """
                SELECT c.name AS company,
                       COUNT(a.id) AS applications,
                       SUM(CASE WHEN a.status NOT IN (?, ?, ?) THEN 1 ELSE 0 END) AS active
                FROM companies c
                JOIN applications a ON a.company_id = c.id
                GROUP BY c.id
                ORDER BY applications DESC, c.name
                """,
                TERMINAL_STATUSES,
            ).fetchall()

            interview_upcoming = conn.execute(
                """
                SELECT COUNT(*) FROM interviews
                WHERE status = 'scheduled'
                  AND substr(scheduled_at, 1, 10) >= ?
                  AND substr(scheduled_at, 1, 10) <= ?
                """,
                (today_value, soon),
            ).fetchone()[0]
            interview_done = conn.execute(
                """
                SELECT COUNT(*) FROM interviews
                WHERE status = 'done'
                  AND substr(scheduled_at, 1, 10) >= ?
                  AND substr(scheduled_at, 1, 10) <= ?
                """,
                (since, today_value),
            ).fetchone()[0]
            events_in_period = conn.execute(
                "SELECT COUNT(*) FROM status_events WHERE occurred_on >= ? AND occurred_on <= ?",
                (since, today_value),
            ).fetchone()[0]
            tasks = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open,
                    SUM(CASE WHEN status = 'open' AND due_on < ? THEN 1 ELSE 0 END) AS overdue,
                    SUM(CASE WHEN status = 'open' AND due_on = ? THEN 1 ELSE 0 END) AS due_today,
                    SUM(CASE WHEN status = 'open' AND due_on > ? AND due_on <= ? THEN 1 ELSE 0 END) AS next7
                FROM career_tasks
                """,
                (today_value, today_value, today_value, soon),
            ).fetchone()
            stale_rows = conn.execute(
                """
                SELECT c.name AS company, a.role, a.status,
                       COALESCE(MAX(e.occurred_on), substr(a.created_at, 1, 10)) AS last_on
                FROM applications a
                JOIN companies c ON c.id = a.company_id
                LEFT JOIN status_events e ON e.application_id = a.id
                WHERE a.status NOT IN (?, ?, ?)
                GROUP BY a.id
                HAVING last_on < ?
                ORDER BY last_on
                """,
                (*TERMINAL_STATUSES, (date.fromisoformat(today_value) - timedelta(days=14)).isoformat()),
            ).fetchall()

        deadlines = self.deadlines(days=14, today=today_value)
        overdue_items = [item for item in deadlines if item["overdue"]]
        upcoming_deadlines = [item for item in deadlines if not item["overdue"]]
        active = total_applications - sum(by_status[status] for status in TERMINAL_STATUSES)
        stale = [
            {
                "company": row["company"],
                "role": row["role"],
                "status": row["status"],
                "last_status_on": row["last_on"],
            }
            for row in stale_rows
        ]

        warnings: list[str] = []
        if total_applications == 0:
            warnings.append("応募が登録されていません")
        if overdue_items:
            warnings.append(f"期限切れが {len(overdue_items)} 件あります")
        if interview_upcoming:
            warnings.append(f"7日以内の面接が {interview_upcoming} 件あります")
        if int(tasks["overdue"] or 0):
            warnings.append(f"期限切れのTODOが {int(tasks['overdue'])} 件あります")
        if stale:
            warnings.append(f"14日以上動きのない応募が {len(stale)} 件あります")

        recommendations: list[str] = []
        if overdue_items:
            recommendations.append("期限切れのES・TODOを確認し、優先的に完了してください")
        if interview_upcoming:
            recommendations.append("面接前に質問・逆質問と企業研究メモを見直してください")
        if stale:
            recommendations.append("停滞中の応募は次アクションを決めてステータスを更新してください")
        if active and int(tasks["open"] or 0) == 0:
            recommendations.append("応募ごとのTODOを登録すると抜け漏れを防げます")
        if not recommendations:
            recommendations.append("現在のペースを維持してください")

        return {
            "period": {"days": days, "start": since, "end": today_value},
            "companies": int(company_count),
            "applications": {
                "total": total_applications,
                "active": active,
                "by_status": by_status,
            },
            "by_company": [
                {
                    "company": row["company"],
                    "applications": int(row["applications"]),
                    "active": int(row["active"] or 0),
                }
                for row in by_company_rows
            ],
            "interviews": {
                "upcoming_7d": int(interview_upcoming),
                "done_in_period": int(interview_done),
            },
            "status_events_in_period": int(events_in_period),
            "deadlines": {
                "upcoming": upcoming_deadlines,
                "overdue": overdue_items,
            },
            "tasks": {
                "open": int(tasks["open"] or 0),
                "overdue": int(tasks["overdue"] or 0),
                "due_today": int(tasks["due_today"] or 0),
                "next_7d": int(tasks["next7"] or 0),
            },
            "stale_applications": stale,
            "warnings": warnings,
            "recommendations": recommendations,
        }

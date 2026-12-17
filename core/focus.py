"""Focus & Behavior Optimization System（Soft Focus MVP）。

集中セッション・学習目標・同意ベースのアプリ使用ログ・期間分析・振り返り・
改善提案をローカルの `focus.db` に保存する。外部送信・LLM・アプリ強制制限は行わない。
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 5
LOCAL_TIMEZONE = ZoneInfo("Asia/Tokyo")
EXPERIMENT_METRICS = (
    "focus_minutes",
    "interruptions",
    "progress_pct",
    "focus_rating",
    "fatigue",
)
SESSION_STATUSES = ("active", "completed", "abandoned")
INTERRUPTION_CATEGORIES = ("internal", "external", "notification", "other")
APP_CATEGORIES = ("study", "communication", "entertainment", "other")
DEFAULT_SESSION_MINUTES = 45

SCHEMA = """
CREATE TABLE IF NOT EXISTS focus_goals (
    id TEXT PRIMARY KEY,
    daily_minutes INTEGER NOT NULL CHECK (daily_minutes > 0),
    weekly_minutes INTEGER,
    description TEXT,
    subject TEXT,
    default_session_minutes INTEGER NOT NULL DEFAULT 45,
    created_at TEXT NOT NULL,
    CHECK (weekly_minutes IS NULL OR weekly_minutes >= daily_minutes)
);

CREATE TABLE IF NOT EXISTS focus_consent (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS focus_sessions (
    id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    started_on TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    planned_minutes INTEGER NOT NULL CHECK (planned_minutes > 0),
    actual_minutes INTEGER CHECK (actual_minutes IS NULL OR actual_minutes >= 0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'completed', 'abandoned')),
    reflection TEXT,
    rating INTEGER CHECK (rating IS NULL OR (rating >= 1 AND rating <= 5)),
    paused_at TEXT,
    study_task_id TEXT,
    study_session_id TEXT,
    study_outcome TEXT,
    carryover_task_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_focus_sessions_date ON focus_sessions(started_on);
CREATE INDEX IF NOT EXISTS idx_focus_sessions_status ON focus_sessions(status);

CREATE TABLE IF NOT EXISTS focus_interruptions (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES focus_sessions(id),
    occurred_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other'
        CHECK (category IN ('internal', 'external', 'notification', 'other')),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_focus_interruptions_session
    ON focus_interruptions(session_id);

CREATE TABLE IF NOT EXISTS focus_app_usage (
    id TEXT PRIMARY KEY,
    used_on TEXT NOT NULL,
    app_name TEXT NOT NULL,
    minutes INTEGER NOT NULL CHECK (minutes > 0),
    category TEXT NOT NULL DEFAULT 'other'
        CHECK (category IN ('study', 'communication', 'entertainment', 'other')),
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_focus_app_usage_date ON focus_app_usage(used_on);

CREATE TABLE IF NOT EXISTS focus_breaks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES focus_sessions(id),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_focus_breaks_session ON focus_breaks(session_id);

CREATE TABLE IF NOT EXISTS focus_app_switches (
    id TEXT PRIMARY KEY,
    session_id TEXT REFERENCES focus_sessions(id),
    occurred_at TEXT NOT NULL,
    from_app TEXT NOT NULL,
    to_app TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_focus_app_switches_occurred
    ON focus_app_switches(occurred_at);

CREATE TABLE IF NOT EXISTS focus_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    suggestion_id TEXT,
    session_minutes INTEGER NOT NULL DEFAULT 45,
    break_minutes INTEGER NOT NULL DEFAULT 10,
    preferred_start_hour INTEGER,
    app_warning_enabled INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS focus_experiments (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    hypothesis TEXT,
    variant_a TEXT NOT NULL,
    variant_b TEXT NOT NULL,
    metric TEXT NOT NULL DEFAULT 'focus_minutes',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS focus_experiment_runs (
    id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES focus_experiments(id),
    variant TEXT NOT NULL CHECK (variant IN ('a', 'b')),
    session_id TEXT REFERENCES focus_sessions(id),
    occurred_on TEXT NOT NULL,
    focus_minutes INTEGER NOT NULL,
    interruptions INTEGER NOT NULL DEFAULT 0,
    progress_pct INTEGER,
    focus_rating INTEGER,
    fatigue INTEGER,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_focus_experiment_runs_exp
    ON focus_experiment_runs(experiment_id);
"""


class FocusError(Exception):
    """Focus データの検証・保存の失敗。"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _today() -> date:
    return date.today()


def _parse_date(value: str | date | None, field_name: str, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise FocusError(f"{field_name} は必須です")
        return None
    if isinstance(value, date):
        return value.isoformat()
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError as e:
        raise FocusError(f"{field_name} は YYYY-MM-DD で指定してください: {value}") from e


def _parse_datetime(value: str | datetime | None, field_name: str) -> str:
    if value is None:
        return _now()
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as e:
            raise FocusError(f"{field_name} は ISO 形式で指定してください: {value}") from e
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat(timespec="seconds")


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _positive_int(value: int | str, field_name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as e:
        raise FocusError(f"{field_name} は整数で指定してください: {value}") from e
    if parsed <= 0:
        raise FocusError(f"{field_name} は 1 以上で指定してください")
    return parsed


def _validate_hour(value: int | str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as e:
        raise FocusError(f"preferred_start_hour は整数で指定してください: {value}") from e
    if parsed < 0 or parsed > 23:
        raise FocusError("preferred_start_hour は 0〜23 で指定してください")
    return parsed


def _bounded_int(
    value: int | str | None, field_name: str, *, minimum: int, maximum: int
) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as e:
        raise FocusError(f"{field_name} は整数で指定してください: {value}") from e
    if parsed < minimum or parsed > maximum:
        raise FocusError(f"{field_name} は {minimum}〜{maximum} で指定してください")
    return parsed


def _non_negative_int(value: int | str | None, field_name: str) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as e:
        raise FocusError(f"{field_name} は整数で指定してください: {value}") from e
    if parsed < 0:
        raise FocusError(f"{field_name} は 0 以上で指定してください")
    return parsed


@dataclass
class FocusGoal:
    id: str
    daily_minutes: int
    weekly_minutes: int | None
    description: str | None
    created_at: str
    subject: str | None = None
    default_session_minutes: int = DEFAULT_SESSION_MINUTES

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> FocusGoal:
        keys = row.keys()
        return cls(
            id=row["id"],
            daily_minutes=row["daily_minutes"],
            weekly_minutes=row["weekly_minutes"],
            description=row["description"],
            created_at=row["created_at"],
            subject=row["subject"] if "subject" in keys else None,
            default_session_minutes=(
                row["default_session_minutes"]
                if "default_session_minutes" in keys and row["default_session_minutes"]
                else DEFAULT_SESSION_MINUTES
            ),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "daily_minutes": self.daily_minutes,
            "weekly_minutes": self.weekly_minutes,
            "description": self.description,
            "subject": self.subject,
            "default_session_minutes": self.default_session_minutes,
            "created_at": self.created_at,
        }


@dataclass
class Consent:
    enabled: bool
    updated_at: str | None = None

    def to_dict(self) -> dict:
        return {"enabled": self.enabled, "updated_at": self.updated_at}


@dataclass
class FocusSession:
    id: str
    topic: str
    started_on: str
    started_at: str
    ended_at: str | None
    planned_minutes: int
    actual_minutes: int | None
    status: str
    reflection: str | None
    rating: int | None
    created_at: str
    updated_at: str
    interruption_count: int = 0
    paused_at: str | None = None
    break_count: int = 0
    study_task_id: str | None = None
    study_session_id: str | None = None
    study_outcome: str | None = None
    carryover_task_id: str | None = None

    @property
    def paused(self) -> bool:
        return self.paused_at is not None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> FocusSession:
        keys = row.keys()
        return cls(
            id=row["id"],
            topic=row["topic"],
            started_on=row["started_on"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            planned_minutes=row["planned_minutes"],
            actual_minutes=row["actual_minutes"],
            status=row["status"],
            reflection=row["reflection"],
            rating=row["rating"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            interruption_count=row["interruption_count"] if "interruption_count" in keys else 0,
            paused_at=row["paused_at"] if "paused_at" in keys else None,
            break_count=row["break_count"] if "break_count" in keys else 0,
            study_task_id=row["study_task_id"] if "study_task_id" in keys else None,
            study_session_id=row["study_session_id"] if "study_session_id" in keys else None,
            study_outcome=row["study_outcome"] if "study_outcome" in keys else None,
            carryover_task_id=row["carryover_task_id"] if "carryover_task_id" in keys else None,
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "topic": self.topic,
            "started_on": self.started_on,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "planned_minutes": self.planned_minutes,
            "actual_minutes": self.actual_minutes,
            "status": self.status,
            "reflection": self.reflection,
            "rating": self.rating,
            "interruption_count": self.interruption_count,
            "paused": self.paused_at is not None,
            "paused_at": self.paused_at,
            "break_count": self.break_count,
            "study_task_id": self.study_task_id,
            "study_session_id": self.study_session_id,
            "study_outcome": self.study_outcome,
            "carryover_task_id": self.carryover_task_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class FocusInterruption:
    id: str
    session_id: str
    occurred_at: str
    reason: str
    category: str
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> FocusInterruption:
        return cls(
            id=row["id"],
            session_id=row["session_id"],
            occurred_at=row["occurred_at"],
            reason=row["reason"],
            category=row["category"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "occurred_at": self.occurred_at,
            "reason": self.reason,
            "category": self.category,
            "created_at": self.created_at,
        }


@dataclass
class FocusBreak:
    id: str
    session_id: str
    started_at: str
    ended_at: str | None
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> FocusBreak:
        return cls(
            id=row["id"],
            session_id=row["session_id"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "created_at": self.created_at,
            "return_minutes": _minutes_between(self.started_at, self.ended_at)
            if self.ended_at
            else None,
        }


@dataclass
class FocusExperiment:
    id: str
    name: str
    hypothesis: str | None
    variant_a: str
    variant_b: str
    metric: str
    status: str
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> FocusExperiment:
        return cls(
            id=row["id"],
            name=row["name"],
            hypothesis=row["hypothesis"],
            variant_a=row["variant_a"],
            variant_b=row["variant_b"],
            metric=row["metric"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "hypothesis": self.hypothesis,
            "variant_a": self.variant_a,
            "variant_b": self.variant_b,
            "metric": self.metric,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class FocusExperimentRun:
    id: str
    experiment_id: str
    variant: str
    session_id: str | None
    occurred_on: str
    focus_minutes: int
    interruptions: int
    progress_pct: int | None
    focus_rating: int | None
    fatigue: int | None
    note: str | None
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> FocusExperimentRun:
        return cls(
            id=row["id"],
            experiment_id=row["experiment_id"],
            variant=row["variant"],
            session_id=row["session_id"],
            occurred_on=row["occurred_on"],
            focus_minutes=row["focus_minutes"],
            interruptions=row["interruptions"],
            progress_pct=row["progress_pct"],
            focus_rating=row["focus_rating"],
            fatigue=row["fatigue"],
            note=row["note"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "experiment_id": self.experiment_id,
            "variant": self.variant,
            "session_id": self.session_id,
            "occurred_on": self.occurred_on,
            "focus_minutes": self.focus_minutes,
            "interruptions": self.interruptions,
            "progress_pct": self.progress_pct,
            "focus_rating": self.focus_rating,
            "fatigue": self.fatigue,
            "note": self.note,
            "created_at": self.created_at,
        }


@dataclass
class AppSwitch:
    id: str
    session_id: str | None
    occurred_at: str
    from_app: str
    to_app: str
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> AppSwitch:
        return cls(
            id=row["id"],
            session_id=row["session_id"],
            occurred_at=row["occurred_at"],
            from_app=row["from_app"],
            to_app=row["to_app"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "occurred_at": self.occurred_at,
            "from_app": self.from_app,
            "to_app": self.to_app,
            "created_at": self.created_at,
        }


@dataclass
class AppUsage:
    id: str
    used_on: str
    app_name: str
    minutes: int
    category: str
    note: str | None
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> AppUsage:
        return cls(
            id=row["id"],
            used_on=row["used_on"],
            app_name=row["app_name"],
            minutes=row["minutes"],
            category=row["category"],
            note=row["note"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "used_on": self.used_on,
            "app_name": self.app_name,
            "minutes": self.minutes,
            "category": self.category,
            "note": self.note,
            "created_at": self.created_at,
        }


def _minutes_between(start: str, end: str) -> int:
    delta = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    return max(0, int(delta.total_seconds() // 60))


def _local_hour(timestamp: str) -> int:
    parsed = datetime.fromisoformat(timestamp)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(LOCAL_TIMEZONE).hour


def _time_window(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 22:
        return "evening"
    return "night"


SESSION_SELECT = """
SELECT s.*,
       (SELECT COUNT(*) FROM focus_interruptions i WHERE i.session_id = s.id)
           AS interruption_count,
       (SELECT COUNT(*) FROM focus_breaks b WHERE b.session_id = s.id)
           AS break_count
FROM focus_sessions s
"""


class FocusStore:
    def __init__(self, database: str | Path, *, readonly: bool = False):
        self.database = Path(database).expanduser()
        self.readonly = readonly
        if readonly:
            if not self.database.exists():
                raise FocusError(f"Focus DB がありません: {self.database}")
        else:
            self.database.parent.mkdir(parents=True, exist_ok=True)
            with self._connection() as conn:
                self._migrate(conn)

    def _connect(self) -> sqlite3.Connection:
        if self.readonly:
            uri = f"{self.database.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=10)
            conn.execute("PRAGMA query_only=ON")
        else:
            conn = sqlite3.connect(str(self.database), timeout=10)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _migrate(self, conn: sqlite3.Connection) -> None:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        if current > SCHEMA_VERSION:
            raise FocusError(
                f"Focus DB のスキーマが新しすぎます (db={current}, app={SCHEMA_VERSION})"
            )
        if current < 1:
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            return
        if current < 2:
            goal_columns = {row["name"] for row in conn.execute("PRAGMA table_info(focus_goals)")}
            if "subject" not in goal_columns:
                conn.execute("ALTER TABLE focus_goals ADD COLUMN subject TEXT")
            if "default_session_minutes" not in goal_columns:
                conn.execute(
                    "ALTER TABLE focus_goals ADD COLUMN default_session_minutes "
                    "INTEGER NOT NULL DEFAULT 45"
                )
            session_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(focus_sessions)")
            }
            if "paused_at" not in session_columns:
                conn.execute("ALTER TABLE focus_sessions ADD COLUMN paused_at TEXT")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS focus_breaks ("
                " id TEXT PRIMARY KEY,"
                " session_id TEXT NOT NULL REFERENCES focus_sessions(id),"
                " started_at TEXT NOT NULL,"
                " ended_at TEXT,"
                " created_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_focus_breaks_session ON focus_breaks(session_id)"
            )
            conn.execute("PRAGMA user_version = 2")
            current = 2
        if current < 3:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS focus_app_switches ("
                " id TEXT PRIMARY KEY,"
                " session_id TEXT REFERENCES focus_sessions(id),"
                " occurred_at TEXT NOT NULL,"
                " from_app TEXT NOT NULL,"
                " to_app TEXT NOT NULL,"
                " created_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_focus_app_switches_occurred "
                "ON focus_app_switches(occurred_at)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS focus_settings ("
                " id INTEGER PRIMARY KEY CHECK (id = 1),"
                " suggestion_id TEXT,"
                " session_minutes INTEGER NOT NULL DEFAULT 45,"
                " break_minutes INTEGER NOT NULL DEFAULT 10,"
                " preferred_start_hour INTEGER,"
                " app_warning_enabled INTEGER NOT NULL DEFAULT 0,"
                " updated_at TEXT NOT NULL)"
            )
            conn.execute("PRAGMA user_version = 3")
            current = 3
        if current < 4:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS focus_experiments ("
                " id TEXT PRIMARY KEY,"
                " name TEXT NOT NULL,"
                " hypothesis TEXT,"
                " variant_a TEXT NOT NULL,"
                " variant_b TEXT NOT NULL,"
                " metric TEXT NOT NULL DEFAULT 'focus_minutes',"
                " status TEXT NOT NULL DEFAULT 'active',"
                " created_at TEXT NOT NULL,"
                " updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS focus_experiment_runs ("
                " id TEXT PRIMARY KEY,"
                " experiment_id TEXT NOT NULL REFERENCES focus_experiments(id),"
                " variant TEXT NOT NULL CHECK (variant IN ('a', 'b')),"
                " session_id TEXT REFERENCES focus_sessions(id),"
                " occurred_on TEXT NOT NULL,"
                " focus_minutes INTEGER NOT NULL,"
                " interruptions INTEGER NOT NULL DEFAULT 0,"
                " progress_pct INTEGER,"
                " focus_rating INTEGER,"
                " fatigue INTEGER,"
                " note TEXT,"
                " created_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_focus_experiment_runs_exp "
                "ON focus_experiment_runs(experiment_id)"
            )
            conn.execute("PRAGMA user_version = 4")
            current = 4
        if current < 5:
            session_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(focus_sessions)")
            }
            for column in ("study_task_id", "study_session_id", "study_outcome", "carryover_task_id"):
                if column not in session_columns:
                    conn.execute(f"ALTER TABLE focus_sessions ADD COLUMN {column} TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_focus_sessions_study_task "
                "ON focus_sessions(study_task_id)"
            )
            conn.execute("PRAGMA user_version = 5")

    # ---- goals ---------------------------------------------------------
    def _ensure_writable(self) -> None:
        if self.readonly:
            raise FocusError("読み取り専用の FocusStore では変更できません")

    def set_goal(
        self,
        *,
        daily_minutes: int,
        weekly_minutes: int | None = None,
        description: str | None = None,
        subject: str | None = None,
        default_session_minutes: int | None = None,
    ) -> FocusGoal:
        self._ensure_writable()
        daily = _positive_int(daily_minutes, "daily_minutes")
        weekly = None
        if weekly_minutes is not None:
            weekly = _positive_int(weekly_minutes, "weekly_minutes")
            if weekly < daily:
                raise FocusError("weekly_minutes は daily_minutes 以上にしてください")
        subject_value = _clean_text(subject)
        if subject_value and len(subject_value) > 100:
            raise FocusError("subject は 100 文字以内にしてください")
        default_minutes = (
            _positive_int(default_session_minutes, "default_session_minutes")
            if default_session_minutes is not None
            else DEFAULT_SESSION_MINUTES
        )
        if default_minutes > 600:
            raise FocusError("default_session_minutes は 600 以下にしてください")
        goal = FocusGoal(
            id=uuid.uuid4().hex,
            daily_minutes=daily,
            weekly_minutes=weekly,
            description=_clean_text(description),
            created_at=_now(),
            subject=subject_value,
            default_session_minutes=default_minutes,
        )
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_goals "
                "(id, daily_minutes, weekly_minutes, description, subject, "
                " default_session_minutes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    goal.id,
                    goal.daily_minutes,
                    goal.weekly_minutes,
                    goal.description,
                    goal.subject,
                    goal.default_session_minutes,
                    goal.created_at,
                ),
            )
        return goal

    def get_goal(self) -> FocusGoal | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM focus_goals ORDER BY created_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        return FocusGoal.from_row(row) if row else None

    # ---- consent & app usage ------------------------------------------
    def consent_status(self) -> Consent:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM focus_consent WHERE id = 1").fetchone()
        if row is None:
            return Consent(enabled=False)
        return Consent(enabled=bool(row["enabled"]), updated_at=row["updated_at"])

    def set_consent(self, enabled: bool, *, confirmed: bool = False) -> Consent:
        self._ensure_writable()
        if enabled and not confirmed:
            raise FocusError("アプリ使用ログの収集を有効にするには明示的な確認 (--confirm) が必要です")
        updated_at = _now()
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_consent (id, enabled, updated_at) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET enabled = excluded.enabled, updated_at = excluded.updated_at",
                (1 if enabled else 0, updated_at),
            )
        return Consent(enabled=enabled, updated_at=updated_at)

    def record_app_usage(
        self,
        app_name: str,
        minutes: int,
        *,
        used_on: str | date | None = None,
        category: str = "other",
        note: str | None = None,
    ) -> AppUsage:
        self._ensure_writable()
        if not self.consent_status().enabled:
            raise FocusError("アプリ使用ログの収集には明示的な同意が必要です")
        name = _clean_text(app_name)
        if not name:
            raise FocusError("app_name は必須です")
        if len(name) > 100:
            raise FocusError("app_name は 100 文字以内にしてください")
        minutes_value = _positive_int(minutes, "minutes")
        if category not in APP_CATEGORIES:
            raise FocusError(f"category は {', '.join(APP_CATEGORIES)} のいずれかです")
        used_on_value = _parse_date(used_on, "used_on", required=False) or _today().isoformat()
        usage = AppUsage(
            id=uuid.uuid4().hex,
            used_on=used_on_value,
            app_name=name,
            minutes=minutes_value,
            category=category,
            note=_clean_text(note),
            created_at=_now(),
        )
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_app_usage (id, used_on, app_name, minutes, category, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    usage.id,
                    usage.used_on,
                    usage.app_name,
                    usage.minutes,
                    usage.category,
                    usage.note,
                    usage.created_at,
                ),
            )
        return usage

    def list_app_usage(self, *, since: str | date | None = None, limit: int = 100) -> list[AppUsage]:
        since_value = _parse_date(since, "since", required=False)
        query = "SELECT * FROM focus_app_usage"
        params: list[object] = []
        if since_value:
            query += " WHERE used_on >= ?"
            params.append(since_value)
        query += " ORDER BY used_on DESC, created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [AppUsage.from_row(row) for row in rows]

    def record_app_switch(
        self,
        from_app: str,
        to_app: str,
        *,
        session_id: str | None = None,
        occurred_at: str | datetime | None = None,
    ) -> AppSwitch:
        self._ensure_writable()
        if not self.consent_status().enabled:
            raise FocusError("アプリ切り替えログの収集には明示的な同意が必要です")
        from_value = _clean_text(from_app)
        to_value = _clean_text(to_app)
        if not from_value or not to_value:
            raise FocusError("from_app と to_app は必須です")
        if len(from_value) > 100 or len(to_value) > 100:
            raise FocusError("アプリ名は 100 文字以内にしてください")
        if session_id is not None:
            self.get_session(session_id)
        switch = AppSwitch(
            id=uuid.uuid4().hex,
            session_id=session_id,
            occurred_at=_parse_datetime(occurred_at, "occurred_at"),
            from_app=from_value,
            to_app=to_value,
            created_at=_now(),
        )
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_app_switches "
                "(id, session_id, occurred_at, from_app, to_app, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    switch.id,
                    switch.session_id,
                    switch.occurred_at,
                    switch.from_app,
                    switch.to_app,
                    switch.created_at,
                ),
            )
        return switch

    def list_app_switches(
        self,
        *,
        since: str | date | None = None,
        until: str | date | None = None,
        limit: int = 500,
    ) -> list[AppSwitch]:
        since_value = _parse_date(since, "since", required=False)
        until_value = _parse_date(until, "until", required=False)
        clauses: list[str] = []
        params: list[object] = []
        if since_value:
            clauses.append("occurred_at >= ?")
            params.append(since_value)
        if until_value:
            clauses.append("occurred_at < ?")
            params.append((date.fromisoformat(until_value) + timedelta(days=1)).isoformat())
        query = "SELECT * FROM focus_app_switches"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY occurred_at ASC, rowid ASC LIMIT ?"
        params.append(int(limit))
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [AppSwitch.from_row(row) for row in rows]

    def get_settings(self) -> dict:
        defaults = {
            "suggestion_id": None,
            "session_minutes": DEFAULT_SESSION_MINUTES,
            "break_minutes": 10,
            "preferred_start_hour": None,
            "app_warning_enabled": False,
            "updated_at": None,
        }
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM focus_settings WHERE id = 1").fetchone()
        if row is None:
            return defaults
        return {
            "suggestion_id": row["suggestion_id"],
            "session_minutes": row["session_minutes"],
            "break_minutes": row["break_minutes"],
            "preferred_start_hour": row["preferred_start_hour"],
            "app_warning_enabled": bool(row["app_warning_enabled"]),
            "updated_at": row["updated_at"],
        }

    # ---- sessions ------------------------------------------------------
    def get_session(self, session_id: str) -> FocusSession:
        with self._connection() as conn:
            row = conn.execute(
                SESSION_SELECT + " WHERE s.id = ?", (session_id,)
            ).fetchone()
        if row is None:
            raise FocusError(f"集中セッションが見つかりません: {session_id}")
        return FocusSession.from_row(row)

    def active_session(self) -> FocusSession | None:
        with self._connection() as conn:
            row = conn.execute(
                SESSION_SELECT + " WHERE s.status = 'active' ORDER BY s.started_at DESC LIMIT 1"
            ).fetchone()
        return FocusSession.from_row(row) if row else None

    def list_sessions(
        self,
        *,
        limit: int = 100,
        status: str | None = None,
        since: str | date | None = None,
    ) -> list[FocusSession]:
        query = SESSION_SELECT
        clauses: list[str] = []
        params: list[object] = []
        if status is not None:
            if status not in SESSION_STATUSES:
                raise FocusError(f"status は {', '.join(SESSION_STATUSES)} のいずれかです")
            clauses.append("s.status = ?")
            params.append(status)
        since_value = _parse_date(since, "since", required=False)
        if since_value:
            clauses.append("s.started_on >= ?")
            params.append(since_value)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY s.started_on DESC, s.started_at DESC LIMIT ?"
        params.append(int(limit))
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [FocusSession.from_row(row) for row in rows]

    def start_session(
        self,
        topic: str,
        planned_minutes: int,
        *,
        started_on: str | date | None = None,
        started_at: str | datetime | None = None,
        study_task_id: str | None = None,
    ) -> FocusSession:
        self._ensure_writable()
        topic_value = _clean_text(topic)
        if not topic_value:
            raise FocusError("topic は必須です")
        task_id_value = _clean_text(study_task_id)
        if task_id_value and len(task_id_value) > 64:
            raise FocusError("study_task_id は 64 文字以内にしてください")
        planned = _positive_int(planned_minutes, "planned_minutes")
        if self.active_session() is not None:
            raise FocusError("進行中の集中セッションがあります。先に終了してください")
        started_at_value = _parse_datetime(started_at, "started_at")
        started_on_value = (
            _parse_date(started_on, "started_on", required=False)
            or _parse_datetime(started_at_value, "started_at")[:10]
        )
        now = _now()
        session = FocusSession(
            id=uuid.uuid4().hex,
            topic=topic_value,
            started_on=started_on_value,
            started_at=started_at_value,
            ended_at=None,
            planned_minutes=planned,
            actual_minutes=None,
            status="active",
            reflection=None,
            rating=None,
            created_at=now,
            updated_at=now,
            interruption_count=0,
            study_task_id=task_id_value,
        )
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_sessions "
                "(id, topic, started_on, started_at, ended_at, planned_minutes, actual_minutes, "
                " status, reflection, rating, study_task_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session.id,
                    session.topic,
                    session.started_on,
                    session.started_at,
                    session.ended_at,
                    session.planned_minutes,
                    session.actual_minutes,
                    session.status,
                    session.reflection,
                    session.rating,
                    session.study_task_id,
                    session.created_at,
                    session.updated_at,
                ),
            )
        return session

    def add_interruption(
        self,
        reason: str,
        *,
        session_id: str | None = None,
        category: str = "other",
        occurred_at: str | datetime | None = None,
    ) -> FocusInterruption:
        self._ensure_writable()
        if session_id is None:
            active = self.active_session()
            if active is None:
                raise FocusError("進行中の集中セッションがありません")
            session = active
        else:
            session = self.get_session(session_id)
        if session.status != "active":
            raise FocusError("終了したセッションには中断を追加できません")
        reason_value = _clean_text(reason)
        if not reason_value:
            raise FocusError("reason は必須です")
        if category not in INTERRUPTION_CATEGORIES:
            raise FocusError(
                f"category は {', '.join(INTERRUPTION_CATEGORIES)} のいずれかです"
            )
        interruption = FocusInterruption(
            id=uuid.uuid4().hex,
            session_id=session.id,
            occurred_at=_parse_datetime(occurred_at, "occurred_at"),
            reason=reason_value,
            category=category,
            created_at=_now(),
        )
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_interruptions "
                "(id, session_id, occurred_at, reason, category, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    interruption.id,
                    interruption.session_id,
                    interruption.occurred_at,
                    interruption.reason,
                    interruption.category,
                    interruption.created_at,
                ),
            )
            conn.execute(
                "UPDATE focus_sessions SET updated_at = ? WHERE id = ?",
                (_now(), session.id),
            )
        return interruption

    def pause_session(
        self,
        session_id: str | None = None,
        *,
        paused_at: str | datetime | None = None,
    ) -> FocusSession:
        self._ensure_writable()
        session = self._active_target(session_id)
        if session.paused_at is not None:
            raise FocusError("このセッションはすでに一時停止中です")
        paused_value = _parse_datetime(paused_at, "paused_at")
        now = _now()
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_breaks (id, session_id, started_at, ended_at, created_at) "
                "VALUES (?, ?, ?, NULL, ?)",
                (uuid.uuid4().hex, session.id, paused_value, now),
            )
            conn.execute(
                "UPDATE focus_sessions SET paused_at = ?, updated_at = ? WHERE id = ?",
                (paused_value, now, session.id),
            )
        return self.get_session(session.id)

    def resume_session(
        self,
        session_id: str | None = None,
        *,
        resumed_at: str | datetime | None = None,
    ) -> FocusSession:
        self._ensure_writable()
        session = self._active_target(session_id)
        if session.paused_at is None:
            raise FocusError("このセッションは一時停止していません")
        resumed_value = _parse_datetime(resumed_at, "resumed_at")
        if datetime.fromisoformat(resumed_value) < datetime.fromisoformat(session.paused_at):
            raise FocusError("resumed_at は paused_at 以降にしてください")
        now = _now()
        with self._connection() as conn:
            row = conn.execute(
                "SELECT id FROM focus_breaks WHERE session_id = ? AND ended_at IS NULL "
                "ORDER BY started_at DESC, rowid DESC LIMIT 1",
                (session.id,),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE focus_breaks SET ended_at = ? WHERE id = ?",
                    (resumed_value, row["id"]),
                )
            conn.execute(
                "UPDATE focus_sessions SET paused_at = NULL, updated_at = ? WHERE id = ?",
                (now, session.id),
            )
        return self.get_session(session.id)

    def list_breaks(self, *, session_id: str | None = None) -> list[FocusBreak]:
        query = "SELECT * FROM focus_breaks"
        params: list[object] = []
        if session_id is not None:
            query += " WHERE session_id = ?"
            params.append(session_id)
        query += " ORDER BY started_at ASC, rowid ASC"
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [FocusBreak.from_row(row) for row in rows]

    def _active_target(self, session_id: str | None) -> FocusSession:
        if session_id is None:
            active = self.active_session()
            if active is None:
                raise FocusError("進行中の集中セッションがありません")
            return active
        session = self.get_session(session_id)
        if session.status != "active":
            raise FocusError("終了したセッションは操作できません")
        return session

    def active_focus_minutes(self, *, now: str | datetime | None = None) -> int | None:
        active = self.active_session()
        if active is None:
            return None
        now_value = _parse_datetime(now, "now")
        until = active.paused_at or now_value
        with self._connection() as conn:
            break_seconds = self._break_seconds(conn, active.id, until)
        started = datetime.fromisoformat(active.started_at)
        end = datetime.fromisoformat(until)
        seconds = max(0.0, (end - started).total_seconds() - break_seconds)
        return int(seconds // 60)

    @staticmethod
    def _break_seconds(
        conn: sqlite3.Connection,
        session_id: str,
        until: str | None = None,
    ) -> float:
        rows = conn.execute(
            "SELECT started_at, ended_at FROM focus_breaks WHERE session_id = ?",
            (session_id,),
        ).fetchall()
        total = 0.0
        for row in rows:
            start = datetime.fromisoformat(row["started_at"])
            end_text = row["ended_at"] or until
            if end_text is None:
                continue
            end = datetime.fromisoformat(end_text)
            total += max(0.0, (end - start).total_seconds())
        return total

    @staticmethod
    def _close_open_break(
        conn: sqlite3.Connection,
        session_id: str,
        ended_at: str,
    ) -> None:
        row = conn.execute(
            "SELECT id, started_at FROM focus_breaks WHERE session_id = ? AND ended_at IS NULL "
            "ORDER BY started_at DESC, rowid DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if row is None:
            return
        if datetime.fromisoformat(ended_at) < datetime.fromisoformat(row["started_at"]):
            raise FocusError("ended_at は一時停止時刻以降にしてください")
        conn.execute(
            "UPDATE focus_breaks SET ended_at = ? WHERE id = ?",
            (ended_at, row["id"]),
        )

    def end_session(
        self,
        session_id: str | None = None,
        *,
        actual_minutes: int | None = None,
        abandon: bool = False,
        ended_at: str | datetime | None = None,
    ) -> FocusSession:
        self._ensure_writable()
        session = self._active_target(session_id)
        ended_at_value = _parse_datetime(ended_at, "ended_at")
        if datetime.fromisoformat(ended_at_value) < datetime.fromisoformat(session.started_at):
            raise FocusError("ended_at は started_at 以降にしてください")
        minutes = _non_negative_int(actual_minutes, "actual_minutes")
        status = "abandoned" if abandon else "completed"
        now = _now()
        with self._connection() as conn:
            self._close_open_break(conn, session.id, ended_at_value)
            if minutes is None:
                started = datetime.fromisoformat(session.started_at)
                ended = datetime.fromisoformat(ended_at_value)
                break_seconds = self._break_seconds(conn, session.id, ended_at_value)
                minutes = max(
                    0, int(((ended - started).total_seconds() - break_seconds) // 60)
                )
            conn.execute(
                "UPDATE focus_sessions SET ended_at = ?, actual_minutes = ?, status = ?, "
                "paused_at = NULL, updated_at = ? WHERE id = ?",
                (ended_at_value, minutes, status, now, session.id),
            )
        return self.get_session(session.id)

    def list_interruptions(self, *, session_id: str | None = None) -> list[FocusInterruption]:
        query = "SELECT * FROM focus_interruptions"
        params: list = []
        if session_id is not None:
            query += " WHERE session_id = ?"
            params.append(session_id)
        query += " ORDER BY occurred_at, rowid"
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [FocusInterruption.from_row(row) for row in rows]

    def record_study_result(
        self,
        session_id: str,
        *,
        study_session_id: str | None,
        outcome: str,
        carryover_task_id: str | None = None,
    ) -> FocusSession:
        self._ensure_writable()
        if outcome not in ("completed", "not_completed", "carried_over"):
            raise FocusError(f"不正な study outcome です: {outcome}")
        session = self.get_session(session_id)
        if session.status == "active":
            raise FocusError("進行中のセッションは先に終了してください")
        if session.study_task_id is None:
            raise FocusError("このセッションは学習タスクに紐付いていません")
        if session.study_outcome is not None:
            raise FocusError("このセッションの学習結果は既に確定しています")
        with self._connection() as conn:
            conn.execute(
                "UPDATE focus_sessions SET study_session_id = ?, study_outcome = ?, "
                "carryover_task_id = ?, updated_at = ? WHERE id = ?",
                (
                    _clean_text(study_session_id),
                    outcome,
                    _clean_text(carryover_task_id),
                    _now(),
                    session_id,
                ),
            )
        return self.get_session(session_id)

    def reflect_session(
        self,
        note: str,
        *,
        rating: int | None = None,
        session_id: str | None = None,
    ) -> FocusSession:
        self._ensure_writable()
        note_value = _clean_text(note)
        if not note_value:
            raise FocusError("note は必須です")
        rating_value: int | None = None
        if rating is not None:
            try:
                rating_value = int(rating)
            except (TypeError, ValueError) as e:
                raise FocusError(f"rating は整数で指定してください: {rating}") from e
            if rating_value < 1 or rating_value > 5:
                raise FocusError("rating は 1〜5 で指定してください")
        with self._connection() as conn:
            if session_id is None:
                row = conn.execute(
                    SESSION_SELECT
                    + " WHERE s.status != 'active' ORDER BY s.started_at DESC LIMIT 1"
                ).fetchone()
                if row is None:
                    raise FocusError("振り返り対象の完了セッションがありません")
                target_id = row["id"]
            else:
                row = conn.execute(
                    SESSION_SELECT + " WHERE s.id = ?", (session_id,)
                ).fetchone()
                if row is None:
                    raise FocusError(f"集中セッションが見つかりません: {session_id}")
                if row["status"] == "active":
                    raise FocusError("進行中のセッションは先に終了してください")
                target_id = session_id
            conn.execute(
                "UPDATE focus_sessions SET reflection = ?, rating = ?, updated_at = ? WHERE id = ?",
                (note_value, rating_value, _now(), target_id),
            )
        return self.get_session(target_id)

    # ---- analysis ------------------------------------------------------
    def status(self, *, day: str | date | None = None) -> dict:
        day_value = _parse_date(day, "day", required=False) or _today().isoformat()
        sessions = [
            item
            for item in self.list_sessions(limit=1000, since=day_value)
            if item.started_on == day_value
        ]
        completed = [item for item in sessions if item.status == "completed"]
        focus_minutes = sum(item.actual_minutes or 0 for item in completed)
        interruptions = sum(item.interruption_count for item in sessions)
        goal = self.get_goal()
        usage = [item for item in self.list_app_usage(since=day_value, limit=1000) if item.used_on == day_value]
        active = self.active_session()
        return {
            "date": day_value,
            "sessions": len(completed),
            "abandoned_sessions": len([item for item in sessions if item.status == "abandoned"]),
            "focus_minutes": focus_minutes,
            "interruptions": interruptions,
            "goal": goal.to_dict() if goal else None,
            "daily_progress": (
                round(focus_minutes / goal.daily_minutes, 2)
                if goal and goal.daily_minutes
                else None
            ),
            "app_usage_minutes": sum(item.minutes for item in usage),
            "active_session": active.to_dict() if active else None,
            "active_focus_minutes": self.active_focus_minutes(),
        }

    def analyze(self, *, days: int = 7, today: str | date | None = None) -> dict:
        try:
            days_value = int(days)
        except (TypeError, ValueError) as e:
            raise FocusError(f"days は整数で指定してください: {days}") from e
        if days_value < 1 or days_value > 366:
            raise FocusError("days は 1〜366 で指定してください")
        end = date.fromisoformat(
            _parse_date(today, "today", required=False) or _today().isoformat()
        )
        start = end - timedelta(days=days_value - 1)
        start_text, end_text = start.isoformat(), end.isoformat()

        sessions = [
            item
            for item in self.list_sessions(limit=10000, since=start_text)
            if start_text <= item.started_on <= end_text
        ]
        completed = [item for item in sessions if item.status == "completed"]
        abandoned = [item for item in sessions if item.status == "abandoned"]
        ended = completed + abandoned
        focus_minutes = sum(item.actual_minutes or 0 for item in completed)
        total_interruptions = sum(item.interruption_count for item in sessions)

        with self._connection() as conn:
            interruption_rows = conn.execute(
                "SELECT i.reason, i.category, i.session_id, s.started_on "
                "FROM focus_interruptions i JOIN focus_sessions s ON s.id = i.session_id "
                "WHERE s.started_on >= ? AND s.started_on <= ?",
                (start_text, end_text),
            ).fetchall()
            usage_rows = conn.execute(
                "SELECT * FROM focus_app_usage WHERE used_on >= ? AND used_on <= ? "
                "ORDER BY used_on DESC, created_at DESC",
                (start_text, end_text),
            ).fetchall()
            switch_rows = conn.execute(
                "SELECT * FROM focus_app_switches "
                "WHERE occurred_at >= ? AND occurred_at < ? "
                "ORDER BY occurred_at ASC, rowid ASC",
                (start_text, (end + timedelta(days=1)).isoformat()),
            ).fetchall()
            break_rows = conn.execute(
                "SELECT b.started_at, b.ended_at FROM focus_breaks b "
                "JOIN focus_sessions s ON s.id = b.session_id "
                "WHERE s.started_on >= ? AND s.started_on <= ? "
                "AND b.ended_at IS NOT NULL",
                (start_text, end_text),
            ).fetchall()

        by_reason: dict[str, int] = {}
        by_category: dict[str, int] = {}
        for row in interruption_rows:
            by_reason[row["reason"]] = by_reason.get(row["reason"], 0) + 1
            by_category[row["category"]] = by_category.get(row["category"], 0) + 1

        by_day_map = {
            (start + timedelta(days=offset)).isoformat(): {
                "date": (start + timedelta(days=offset)).isoformat(),
                "focus_minutes": 0,
                "sessions": 0,
                "interruptions": 0,
            }
            for offset in range(days_value)
        }
        for session in completed:
            if session.started_on in by_day_map:
                by_day_map[session.started_on]["focus_minutes"] += session.actual_minutes or 0
                by_day_map[session.started_on]["sessions"] += 1
        for row in interruption_rows:
            if row["started_on"] in by_day_map:
                by_day_map[row["started_on"]]["interruptions"] += 1

        by_topic: dict[str, dict] = {}
        for session in completed:
            bucket = by_topic.setdefault(
                session.topic, {"topic": session.topic, "sessions": 0, "focus_minutes": 0}
            )
            bucket["sessions"] += 1
            bucket["focus_minutes"] += session.actual_minutes or 0

        usage_items = [AppUsage.from_row(row) for row in usage_rows]
        app_totals: dict[str, int] = {}
        category_totals: dict[str, int] = {}
        for item in usage_items:
            app_totals[item.app_name] = app_totals.get(item.app_name, 0) + item.minutes
            category_totals[item.category] = category_totals.get(item.category, 0) + item.minutes

        interruption_counts: dict[str, int] = {}
        for row in interruption_rows:
            interruption_counts[row["session_id"]] = (
                interruption_counts.get(row["session_id"], 0) + 1
            )
        window_meta = [
            ("morning", "午前", 5, 9),
            ("afternoon", "午後", 12, 13),
            ("evening", "夕方", 17, 18),
            ("night", "夜間", 22, 21),
        ]
        time_buckets = {
            key: {
                "window": key,
                "label": label,
                "suggested_start_hour": hour,
                "sessions": 0,
                "focus_minutes": 0,
                "interruptions": 0,
            }
            for key, label, _, hour in window_meta
        }
        for session in ended:
            key = _time_window(_local_hour(session.started_at))
            bucket = time_buckets[key]
            bucket["sessions"] += 1
            if session.status == "completed":
                bucket["focus_minutes"] += session.actual_minutes or 0
            bucket["interruptions"] += interruption_counts.get(session.id, 0)
        for bucket in time_buckets.values():
            bucket["avg_session_minutes"] = (
                round(bucket["focus_minutes"] / bucket["sessions"], 1)
                if bucket["sessions"]
                else 0.0
            )

        switches = [AppSwitch.from_row(row) for row in switch_rows]
        pair_counts: dict[tuple[str, str], int] = {}
        for switch in switches:
            pair = (switch.from_app, switch.to_app)
            pair_counts[pair] = pair_counts.get(pair, 0) + 1

        return_minutes = sorted(
            _minutes_between(row["started_at"], row["ended_at"])
            for row in break_rows
            if row["ended_at"] is not None
        )
        ratings = [item.rating for item in ended if item.rating is not None]
        reflections = [item for item in ended if item.reflection]
        goal = self.get_goal()
        today_focus = next(
            (entry["focus_minutes"] for entry in by_day_map.values() if entry["date"] == end_text),
            0,
        )
        days_met = (
            sum(1 for entry in by_day_map.values() if entry["focus_minutes"] >= goal.daily_minutes)
            if goal
            else 0
        )
        return {
            "period": {"start": start_text, "end": end_text, "days": days_value},
            "sessions": len(completed),
            "abandoned_sessions": len(abandoned),
            "active_sessions": len([item for item in sessions if item.status == "active"]),
            "focus_minutes": focus_minutes,
            "avg_session_minutes": round(focus_minutes / len(completed), 1) if completed else 0.0,
            "interruptions": total_interruptions,
            "interruptions_per_session": (
                round(total_interruptions / len(ended), 2) if ended else 0.0
            ),
            "interruptions_by_reason": [
                {"reason": reason, "count": count}
                for reason, count in sorted(by_reason.items(), key=lambda pair: (-pair[1], pair[0]))
            ],
            "interruptions_by_category": [
                {"category": category, "count": count}
                for category, count in sorted(
                    by_category.items(), key=lambda pair: (-pair[1], pair[0])
                )
            ],
            "completion_rate": (
                round(len(completed) / len(ended), 2) if ended else 0.0
            ),
            "by_day": [by_day_map[key] for key in sorted(by_day_map)],
            "by_topic": sorted(
                by_topic.values(), key=lambda item: (-item["focus_minutes"], item["topic"])
            ),
            "reflections": {
                "count": len(reflections),
                "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
                "entries": [
                    {
                        "session_id": item.id,
                        "topic": item.topic,
                        "reflection": item.reflection,
                        "rating": item.rating,
                    }
                    for item in reflections[-5:]
                ],
            },
            "app_usage": {
                "total_minutes": sum(item.minutes for item in usage_items),
                "by_app": [
                    {"app_name": name, "minutes": minutes}
                    for name, minutes in sorted(
                        app_totals.items(), key=lambda pair: (-pair[1], pair[0])
                    )
                ],
                "by_category": [
                    {"category": category, "minutes": minutes}
                    for category, minutes in sorted(
                        category_totals.items(), key=lambda pair: (-pair[1], pair[0])
                    )
                ],
            },
            "app_switches": {
                "count": len(switches),
                "by_pair": [
                    {"from_app": pair[0], "to_app": pair[1], "count": count}
                    for pair, count in sorted(
                        pair_counts.items(), key=lambda pair: (-pair[1], pair[0])
                    )
                ],
            },
            "time_of_day": [time_buckets[key] for key, _, _, _ in window_meta],
            "break_return": {
                "count": len(return_minutes),
                "avg_minutes": (
                    round(sum(return_minutes) / len(return_minutes), 1)
                    if return_minutes
                    else None
                ),
                "median_minutes": (
                    return_minutes[len(return_minutes) // 2]
                    if return_minutes
                    else None
                ),
                "min_minutes": return_minutes[0] if return_minutes else None,
                "max_minutes": return_minutes[-1] if return_minutes else None,
            },
            "goal": goal.to_dict() if goal else None,
            "goal_progress": {
                "today_focus_minutes": today_focus,
                "period_focus_minutes": focus_minutes,
                "daily_target": goal.daily_minutes if goal else None,
                "weekly_target": goal.weekly_minutes if goal else None,
                "achievement": (
                    round(today_focus / goal.daily_minutes, 2)
                    if goal and goal.daily_minutes
                    else None
                ),
                "days_met": days_met,
                "days_counted": days_value,
                "period_achievement": (
                    round(focus_minutes / goal.daily_minutes / days_value, 2)
                    if goal and goal.daily_minutes
                    else None
                ),
                "weekly_achievement": (
                    round(focus_minutes / goal.weekly_minutes, 2)
                    if goal and goal.weekly_minutes
                    else None
                ),
            },
        }

    def suggest(self, *, days: int = 7, today: str | date | None = None) -> dict:
        analysis = self.analyze(days=days, today=today)
        suggestions: list[str] = []
        goal = analysis["goal"]
        today_minutes = analysis["goal_progress"]["today_focus_minutes"]
        if analysis["sessions"] == 0 and analysis["active_sessions"] == 0:
            suggestions.append("まずは 25 分の集中セッションを 1 回記録しましょう。")
        if goal is None:
            suggestions.append(
                "日次の学習目標を設定しましょう（例: focus goal set --daily-minutes 60）。"
            )
        elif today_minutes < goal["daily_minutes"]:
            remaining = goal["daily_minutes"] - today_minutes
            suggestions.append(f"今日の目標まであと {remaining} 分です。短いセッションに分けて進めましょう。")
        if analysis["interruptions_per_session"] >= 1.5:
            suggestions.append(
                "1 セッションあたりの中断が多い状態です。通知をオフにし、25 分など短い区切りを試しましょう。"
            )
        if (
            analysis["abandoned_sessions"] + analysis["sessions"] > 0
            and analysis["completion_rate"] < 0.7
        ):
            suggestions.append(
                "中断・放棄が多いため、計画時間を短くして完了率を上げるのが有効です。"
            )
        entertainment = next(
            (
                item["minutes"]
                for item in analysis["app_usage"]["by_category"]
                if item["category"] == "entertainment"
            ),
            0,
        )
        if entertainment > 0:
            suggestions.append(
                f"娯楽系アプリの使用が {entertainment} 分あります。"
                "作業前に通知を切り、Soft Focus として使用順を決めましょう。"
            )
        avg_rating = analysis["reflections"]["avg_rating"]
        if avg_rating is not None and avg_rating < 3:
            suggestions.append(
                "振り返り評価が低めです。時間帯や環境を変えて、短いセッションから試しましょう。"
            )
        if not suggestions:
            suggestions.append("現在のペースは良好です。セッションの振り返りを継続しましょう。")

        avg_minutes = analysis["avg_session_minutes"]
        if avg_minutes > 0:
            recommended = min(50, max(25, int(round(avg_minutes / 5)) * 5))
        else:
            recommended = 25
        return {
            "period": analysis["period"],
            "suggestions": suggestions,
            "soft_focus": {
                "enforce_app_blocking": False,
                "recommended_session_minutes": recommended,
                "recommended_break_minutes": 5,
                "actions": list(suggestions),
                "note": (
                    "Soft Focus は記録・分析・提案のみで、アプリを強制終了しません。"
                    "macOS のアプリ制限は OS 権限/API 制約を確認後に別途実装します。"
                ),
            },
            "analysis": analysis,
        }

    def adaptive_suggest(self, *, days: int = 7, today: str | date | None = None) -> dict:
        analysis = self.analyze(days=days, today=today)
        settings = self.get_settings()
        suggestions: list[dict] = []
        sessions = analysis["sessions"]
        ended_sessions = sessions + analysis["abandoned_sessions"]
        avg_minutes = analysis["avg_session_minutes"]
        interruptions_per_session = analysis["interruptions_per_session"]
        completion_rate = analysis["completion_rate"]

        if ended_sessions > 0 and (avg_minutes >= 40 or interruptions_per_session >= 1.0):
            suggestions.append(
                {
                    "id": "break_45_10",
                    "title": "45分集中＋10分休憩",
                    "reason": (
                        f"平均集中時間は {avg_minutes} 分、1セッションあたりの中断は "
                        f"{interruptions_per_session} 回です。長すぎる区切りを短くし休憩を挟みます。"
                    ),
                    "evidence": {
                        "avg_session_minutes": avg_minutes,
                        "interruptions_per_session": interruptions_per_session,
                        "sessions": sessions,
                    },
                    "proposed_settings": {"session_minutes": 45, "break_minutes": 10},
                    "requires_user_approval": True,
                }
            )

        if ended_sessions > 0 and (
            interruptions_per_session >= 1.5 or completion_rate < 0.7
        ):
            suggestions.append(
                {
                    "id": "task_split",
                    "title": "25分単位にタスクを分割",
                    "reason": (
                        f"完了率は {round(completion_rate * 100)}%、中断は1セッションあたり "
                        f"{interruptions_per_session} 回です。作業を25分で切れる単位に分けます。"
                    ),
                    "evidence": {
                        "completion_rate": completion_rate,
                        "interruptions_per_session": interruptions_per_session,
                        "abandoned_sessions": analysis["abandoned_sessions"],
                    },
                    "proposed_settings": {"session_minutes": 25, "break_minutes": 5},
                    "requires_user_approval": True,
                }
            )

        app_usage = analysis["app_usage"]
        entertainment = sum(
            item["minutes"]
            for item in app_usage["by_category"]
            if item["category"] == "entertainment"
        )
        total_app_minutes = app_usage["total_minutes"]
        if entertainment >= 20 or (
            total_app_minutes > 0 and entertainment / total_app_minutes >= 0.2
        ):
            suggestions.append(
                {
                    "id": "sns_warning",
                    "title": "娯楽アプリ利用前の警告を有効化",
                    "reason": (
                        f"期間中の娯楽系アプリ利用は {entertainment} 分"
                        f"（アプリ利用合計 {total_app_minutes} 分）です。"
                        "開始前の警告だけを表示し、強制終了は行いません。"
                    ),
                    "evidence": {
                        "entertainment_minutes": entertainment,
                        "total_app_minutes": total_app_minutes,
                    },
                    "proposed_settings": {"app_warning_enabled": True},
                    "requires_user_approval": True,
                }
            )

        active_windows = [item for item in analysis["time_of_day"] if item["sessions"] > 0]
        if active_windows:
            best = sorted(
                active_windows,
                key=lambda item: (-item["avg_session_minutes"], -item["focus_minutes"], item["window"]),
            )[0]
            if settings["preferred_start_hour"] != best["suggested_start_hour"]:
                suggestions.append(
                    {
                        "id": "start_time",
                        "title": f"{best['label']}（{best['suggested_start_hour']}時台）から開始",
                        "reason": (
                            f"時間帯別の平均集中時間は「{best['label']}」が "
                            f"{best['avg_session_minutes']} 分で最も長く、"
                            f"集中は {best['focus_minutes']} 分でした。"
                        ),
                        "evidence": {
                            "window": best["window"],
                            "label": best["label"],
                            "avg_session_minutes": best["avg_session_minutes"],
                            "focus_minutes": best["focus_minutes"],
                            "sessions": best["sessions"],
                        },
                        "proposed_settings": {
                            "preferred_start_hour": best["suggested_start_hour"]
                        },
                        "requires_user_approval": True,
                    }
                )

        if not suggestions:
            suggestions.append(
                {
                    "id": "start_small",
                    "title": "25分のセッションから開始",
                    "reason": "十分な記録がまだありません。まず25分の集中と5分の休憩を試します。",
                    "evidence": {"sessions": sessions, "days": analysis["period"]["days"]},
                    "proposed_settings": {"session_minutes": 25, "break_minutes": 5},
                    "requires_user_approval": True,
                }
            )

        return {
            "period": analysis["period"],
            "observations": {
                "time_of_day": analysis["time_of_day"],
                "app_switches": analysis["app_switches"],
                "break_return": analysis["break_return"],
                "goal_progress": analysis["goal_progress"],
                "avg_session_minutes": avg_minutes,
                "interruptions_per_session": interruptions_per_session,
            },
            "suggestions": suggestions,
            "settings": settings,
            "automatic_changes": False,
            "requires_user_approval_for_changes": True,
            "enforce_app_blocking": False,
            "disclaimer": (
                "提案は記録の傾向に基づく仮説です。設定変更はユーザーが確認した場合のみ行い、"
                "アプリの強制終了や制限は行いません。"
            ),
        }

    def apply_adaptive_suggestion(
        self,
        suggestion_id: str,
        *,
        days: int = 7,
        today: str | date | None = None,
        confirmed: bool = False,
    ) -> dict:
        self._ensure_writable()
        if not confirmed:
            raise FocusError("提案の適用には明示的な確認が必要です")
        suggestion_key = _clean_text(suggestion_id)
        if not suggestion_key:
            raise FocusError("suggestion_id は必須です")
        adaptive = self.adaptive_suggest(days=days, today=today)
        match = next(
            (item for item in adaptive["suggestions"] if item["id"] == suggestion_key),
            None,
        )
        if match is None:
            raise FocusError(f"適用可能な提案が見つかりません: {suggestion_key}")
        proposed = match["proposed_settings"]
        current = adaptive["settings"]
        merged = {
            "session_minutes": current["session_minutes"],
            "break_minutes": current["break_minutes"],
            "preferred_start_hour": current["preferred_start_hour"],
            "app_warning_enabled": current["app_warning_enabled"],
        }
        for key, value in proposed.items():
            if key not in merged:
                continue
            if key == "app_warning_enabled":
                merged[key] = bool(value)
            elif key == "preferred_start_hour":
                merged[key] = _validate_hour(value)
            else:
                merged[key] = _positive_int(value, key)
        if merged["session_minutes"] > 600:
            raise FocusError("session_minutes は 600 以下にしてください")
        if merged["break_minutes"] > 120:
            raise FocusError("break_minutes は 120 以下にしてください")
        updated_at = _now()
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_settings "
                "(id, suggestion_id, session_minutes, break_minutes, preferred_start_hour, "
                " app_warning_enabled, updated_at) VALUES (1, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET suggestion_id = excluded.suggestion_id, "
                " session_minutes = excluded.session_minutes, "
                " break_minutes = excluded.break_minutes, "
                " preferred_start_hour = excluded.preferred_start_hour, "
                " app_warning_enabled = excluded.app_warning_enabled, "
                " updated_at = excluded.updated_at",
                (
                    suggestion_key,
                    merged["session_minutes"],
                    merged["break_minutes"],
                    merged["preferred_start_hour"],
                    int(merged["app_warning_enabled"]),
                    updated_at,
                ),
            )
        return {
            "applied": suggestion_key,
            "title": match["title"],
            "reason": match["reason"],
            "settings": self.get_settings(),
            "requires_user_approval": True,
            "auto_applied": False,
            "enforce_app_blocking": False,
        }

    # ---- experiments ---------------------------------------------------
    def create_experiment(
        self,
        name: str,
        *,
        hypothesis: str | None = None,
        variant_a: str = "A",
        variant_b: str = "B",
        metric: str = "focus_minutes",
    ) -> FocusExperiment:
        self._ensure_writable()
        name_value = _clean_text(name)
        if not name_value:
            raise FocusError("name は必須です")
        if len(name_value) > 100:
            raise FocusError("name は 100 文字以内にしてください")
        hypothesis_value = _clean_text(hypothesis)
        if hypothesis_value and len(hypothesis_value) > 1000:
            raise FocusError("hypothesis は 1000 文字以内にしてください")
        a_value = _clean_text(variant_a) or "A"
        b_value = _clean_text(variant_b) or "B"
        if len(a_value) > 40 or len(b_value) > 40:
            raise FocusError("variant 名は 40 文字以内にしてください")
        if a_value == b_value:
            raise FocusError("variant_a と variant_b は別の名前にしてください")
        if metric not in EXPERIMENT_METRICS:
            raise FocusError(
                "metric は " + ", ".join(EXPERIMENT_METRICS) + " から指定してください"
            )
        now = _now()
        experiment = FocusExperiment(
            id=uuid.uuid4().hex,
            name=name_value,
            hypothesis=hypothesis_value,
            variant_a=a_value,
            variant_b=b_value,
            metric=metric,
            status="active",
            created_at=now,
            updated_at=now,
        )
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_experiments "
                "(id, name, hypothesis, variant_a, variant_b, metric, status, "
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    experiment.id,
                    experiment.name,
                    experiment.hypothesis,
                    experiment.variant_a,
                    experiment.variant_b,
                    experiment.metric,
                    experiment.status,
                    experiment.created_at,
                    experiment.updated_at,
                ),
            )
        return experiment

    def get_experiment(self, experiment_id: str) -> FocusExperiment:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM focus_experiments WHERE id = ?", (experiment_id,)
            ).fetchone()
        if row is None:
            raise FocusError(f"実験が見つかりません: {experiment_id}")
        return FocusExperiment.from_row(row)

    def list_experiments(self, *, limit: int = 100) -> list[FocusExperiment]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM focus_experiments ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [FocusExperiment.from_row(row) for row in rows]

    def record_experiment_run(
        self,
        experiment_id: str,
        variant: str,
        *,
        session_id: str | None = None,
        focus_minutes: int | str | None = None,
        interruptions: int | str | None = None,
        progress_pct: int | str | None = None,
        focus_rating: int | str | None = None,
        fatigue: int | str | None = None,
        note: str | None = None,
        occurred_on: str | date | None = None,
    ) -> FocusExperimentRun:
        self._ensure_writable()
        experiment = self.get_experiment(experiment_id)
        if experiment.status != "active":
            raise FocusError("終了した実験には記録を追加できません")
        variant_value = (_clean_text(variant) or "").lower()
        if variant_value not in ("a", "b"):
            raise FocusError("variant は a または b で指定してください")
        session = None
        if session_id is not None:
            session = self.get_session(session_id)
            if session.status == "active":
                raise FocusError("進行中のセッションは終了してから記録してください")
        minutes_value = _bounded_int(
            focus_minutes, "focus_minutes", minimum=0, maximum=1440
        )
        if minutes_value is None and session is not None:
            minutes_value = session.actual_minutes
        if minutes_value is None:
            raise FocusError("focus_minutes は必須です（または終了済み session_id を指定）")
        interruptions_value = _bounded_int(
            interruptions, "interruptions", minimum=0, maximum=1000
        )
        if interruptions_value is None:
            interruptions_value = (
                session.interruption_count if session is not None else 0
            )
        progress_value = _bounded_int(
            progress_pct, "progress_pct", minimum=0, maximum=100
        )
        rating_value = _bounded_int(
            focus_rating, "focus_rating", minimum=1, maximum=5
        )
        fatigue_value = _bounded_int(fatigue, "fatigue", minimum=1, maximum=5)
        note_value = _clean_text(note)
        if note_value and len(note_value) > 2000:
            raise FocusError("note は 2000 文字以内にしてください")
        if occurred_on is None and session is not None:
            occurred_value = session.started_on
        else:
            occurred_value = _parse_date(
                occurred_on, "occurred_on", required=False
            ) or _today().isoformat()
        run = FocusExperimentRun(
            id=uuid.uuid4().hex,
            experiment_id=experiment.id,
            variant=variant_value,
            session_id=session.id if session is not None else None,
            occurred_on=occurred_value,
            focus_minutes=minutes_value,
            interruptions=interruptions_value,
            progress_pct=progress_value,
            focus_rating=rating_value,
            fatigue=fatigue_value,
            note=note_value,
            created_at=_now(),
        )
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO focus_experiment_runs "
                "(id, experiment_id, variant, session_id, occurred_on, focus_minutes, "
                " interruptions, progress_pct, focus_rating, fatigue, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run.id,
                    run.experiment_id,
                    run.variant,
                    run.session_id,
                    run.occurred_on,
                    run.focus_minutes,
                    run.interruptions,
                    run.progress_pct,
                    run.focus_rating,
                    run.fatigue,
                    run.note,
                    run.created_at,
                ),
            )
            conn.execute(
                "UPDATE focus_experiments SET updated_at = ? WHERE id = ?",
                (run.created_at, experiment.id),
            )
        return run

    def list_experiment_runs(
        self, experiment_id: str, *, variant: str | None = None
    ) -> list[FocusExperimentRun]:
        self.get_experiment(experiment_id)
        params: list[object] = [experiment_id]
        query = (
            "SELECT * FROM focus_experiment_runs WHERE experiment_id = ?"
        )
        if variant is not None:
            variant_value = (_clean_text(variant) or "").lower()
            if variant_value not in ("a", "b"):
                raise FocusError("variant は a または b で指定してください")
            query += " AND variant = ?"
            params.append(variant_value)
        query += " ORDER BY occurred_on ASC, created_at ASC, rowid ASC"
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [FocusExperimentRun.from_row(row) for row in rows]

    def compare_experiment(self, experiment_id: str) -> dict:
        experiment = self.get_experiment(experiment_id)
        runs = self.list_experiment_runs(experiment.id)
        grouped = {"a": [item for item in runs if item.variant == "a"], "b": []}
        grouped["b"] = [item for item in runs if item.variant == "b"]
        by_variant: dict[str, dict] = {}
        for key, items in grouped.items():
            count = len(items)
            metrics: dict[str, float | None] = {}
            for metric in EXPERIMENT_METRICS:
                values = [
                    getattr(item, metric)
                    for item in items
                    if getattr(item, metric) is not None
                ]
                metrics[metric] = (
                    round(sum(values) / len(values), 2) if values else None
                )
            by_variant[key] = {
                "label": experiment.variant_a if key == "a" else experiment.variant_b,
                "count": count,
                **metrics,
            }
        deltas: dict[str, float | None] = {}
        for metric in EXPERIMENT_METRICS:
            a_value = by_variant["a"][metric]
            b_value = by_variant["b"][metric]
            deltas[metric] = (
                round(b_value - a_value, 2)
                if a_value is not None and b_value is not None
                else None
            )
        sufficient = by_variant["a"]["count"] >= 3 and by_variant["b"]["count"] >= 3
        primary = experiment.metric
        primary_delta = deltas[primary]
        higher_is_better = primary in (
            "focus_minutes",
            "progress_pct",
            "focus_rating",
        )
        if primary_delta is None or primary_delta == 0:
            direction = "tie" if primary_delta == 0 else "insufficient"
        elif (primary_delta > 0) == higher_is_better:
            direction = "b_better"
        else:
            direction = "a_better"
        if not sufficient:
            interpretation = (
                f"各条件の記録がまだ少ないため（{experiment.variant_a}: "
                f"{by_variant['a']['count']} 回 / {experiment.variant_b}: "
                f"{by_variant['b']['count']} 回）、現時点の差は判断材料として不十分です。"
                "目安として各3回以上を記録してから比較してください。"
            )
        elif direction == "tie":
            interpretation = "主要指標の平均は同等です。記録を増やして再確認してください。"
        elif direction == "insufficient":
            interpretation = "主要指標の比較に必要なデータが不足しています。"
        else:
            label = (
                experiment.variant_b if direction == "b_better" else experiment.variant_a
            )
            interpretation = (
                f"現時点では「{label}」の主要指標平均が優位ですが、"
                "少数の自己記録による比較であり因果関係は断定できません。"
                "引き続き記録して再確認してください。"
            )
        return {
            "experiment": experiment.to_dict(),
            "counts": {
                "a": by_variant["a"]["count"],
                "b": by_variant["b"]["count"],
                "total": len(runs),
            },
            "by_variant": by_variant,
            "deltas": deltas,
            "primary_metric": primary,
            "primary_delta": primary_delta,
            "direction": direction,
            "sufficient_data": sufficient,
            "conclusive": False,
            "interpretation": interpretation,
            "disclaimer": (
                "Focus Experiment は自己記録の傾向比較であり、因果効果を主張しません。"
                "結果は今後の実験仮説の参考として扱ってください。"
            ),
        }

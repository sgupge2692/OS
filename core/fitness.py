"""筋トレ・体重・体調の永続化。

講義処理の `jobs.db`、学習の `study.db` とは分離した `fitness.db` を使う。
日付はローカル日付の `YYYY-MM-DD`、作成時刻は UTC ISO で保存する。
漸進的負荷は決定論的な目安であり、医療的な助言ではない。
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

SCHEMA_VERSION = 1
SESSION_KINDS = ("push", "pull", "legs", "upper", "lower", "full", "cardio", "other")
EXERCISE_UNITS = ("kg", "bodyweight", "machine", "other")
LEG_MUSCLE_GROUPS = ("legs", "lower", "quadriceps", "hamstrings", "glutes", "calves")
DEFAULT_INCREMENT_KG = 2.5
LEG_INCREMENT_KG = 5.0
TARGET_REPS = 8
HIGH_RPE = 9.0
MAX_SUGGESTION_REPS = 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS exercises (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    muscle_group TEXT,
    unit TEXT NOT NULL DEFAULT 'kg',
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (unit IN ('kg', 'bodyweight', 'machine', 'other'))
);

CREATE TABLE IF NOT EXISTS workout_sessions (
    id TEXT PRIMARY KEY,
    performed_on TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'other',
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (performed_on, kind),
    CHECK (kind IN ('push', 'pull', 'legs', 'upper', 'lower', 'full', 'cardio', 'other'))
);
CREATE INDEX IF NOT EXISTS idx_sessions_date ON workout_sessions(performed_on);

CREATE TABLE IF NOT EXISTS workout_sets (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES workout_sessions(id) ON DELETE CASCADE,
    exercise_id TEXT NOT NULL REFERENCES exercises(id),
    set_index INTEGER NOT NULL,
    weight_kg REAL,
    reps INTEGER NOT NULL,
    rpe REAL,
    is_warmup INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (session_id, exercise_id, set_index),
    CHECK (set_index >= 1),
    CHECK (weight_kg IS NULL OR weight_kg > 0),
    CHECK (reps >= 1),
    CHECK (rpe IS NULL OR (rpe >= 1 AND rpe <= 10))
);
CREATE INDEX IF NOT EXISTS idx_sets_session ON workout_sets(session_id);
CREATE INDEX IF NOT EXISTS idx_sets_exercise ON workout_sets(exercise_id);

CREATE TABLE IF NOT EXISTS body_metrics (
    id TEXT PRIMARY KEY,
    measured_on TEXT NOT NULL,
    weight_kg REAL,
    body_fat_pct REAL,
    notes TEXT,
    created_at TEXT NOT NULL,
    CHECK (weight_kg IS NULL OR weight_kg > 0),
    CHECK (body_fat_pct IS NULL OR (body_fat_pct > 0 AND body_fat_pct < 100))
);
CREATE INDEX IF NOT EXISTS idx_body_date ON body_metrics(measured_on);

CREATE TABLE IF NOT EXISTS wellness_logs (
    id TEXT PRIMARY KEY,
    logged_on TEXT NOT NULL,
    sleep_hours REAL,
    fatigue INTEGER,
    notes TEXT,
    created_at TEXT NOT NULL,
    CHECK (sleep_hours IS NULL OR (sleep_hours >= 0 AND sleep_hours <= 24)),
    CHECK (fatigue IS NULL OR (fatigue >= 1 AND fatigue <= 10))
);
CREATE INDEX IF NOT EXISTS idx_wellness_date ON wellness_logs(logged_on);
"""


class FitnessError(Exception):
    """フィットネスデータの検証・保存の失敗。"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _today() -> date:
    return date.today()


def _parse_date(value: str | date | None, field_name: str, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise FitnessError(f"{field_name} は必須です")
        return None
    if isinstance(value, date):
        return value.isoformat()
    try:
        parsed = date.fromisoformat(str(value))
    except ValueError as e:
        raise FitnessError(f"{field_name} は YYYY-MM-DD で指定してください: {value}") from e
    return parsed.isoformat()


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _require_int(value, field_name: str, *, minimum: int = 1) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as e:
        raise FitnessError(f"{field_name} は整数で指定してください: {value}") from e
    if parsed < minimum:
        raise FitnessError(f"{field_name} は {minimum} 以上で指定してください: {value}")
    return parsed


def _optional_float(value, field_name: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError) as e:
        raise FitnessError(f"{field_name} は数値で指定してください: {value}") from e
    return parsed


def _optional_int(value, field_name: str) -> int | None:
    if value is None or value == "":
        return None
    return _require_int(value, field_name)


@dataclass
class Exercise:
    id: str
    name: str
    unit: str = "kg"
    muscle_group: str | None = None
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Exercise:
        return cls(
            id=row["id"],
            name=row["name"],
            unit=row["unit"],
            muscle_group=row["muscle_group"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "unit": self.unit,
            "muscle_group": self.muscle_group,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class WorkoutSession:
    id: str
    performed_on: str
    kind: str
    notes: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> WorkoutSession:
        return cls(
            id=row["id"],
            performed_on=row["performed_on"],
            kind=row["kind"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "performed_on": self.performed_on,
            "kind": self.kind,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class WorkoutSet:
    id: str
    session_id: str
    exercise_id: str
    set_index: int
    reps: int
    weight_kg: float | None = None
    rpe: float | None = None
    is_warmup: bool = False
    notes: str | None = None
    created_at: str = ""
    performed_on: str = ""
    exercise_name: str = ""
    muscle_group: str | None = None
    unit: str = "kg"

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> WorkoutSet:
        return cls(
            id=row["id"],
            session_id=row["session_id"],
            exercise_id=row["exercise_id"],
            set_index=row["set_index"],
            reps=row["reps"],
            weight_kg=row["weight_kg"],
            rpe=row["rpe"],
            is_warmup=bool(row["is_warmup"]),
            notes=row["notes"],
            created_at=row["created_at"],
            performed_on=row["performed_on"],
            exercise_name=row["exercise_name"],
            muscle_group=row["muscle_group"],
            unit=row["unit"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "performed_on": self.performed_on,
            "exercise_id": self.exercise_id,
            "exercise": self.exercise_name,
            "muscle_group": self.muscle_group,
            "set_index": self.set_index,
            "weight_kg": self.weight_kg,
            "reps": self.reps,
            "rpe": self.rpe,
            "is_warmup": self.is_warmup,
            "notes": self.notes,
            "created_at": self.created_at,
        }


@dataclass
class BodyMetric:
    id: str
    measured_on: str
    weight_kg: float | None = None
    body_fat_pct: float | None = None
    notes: str | None = None
    created_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> BodyMetric:
        return cls(
            id=row["id"],
            measured_on=row["measured_on"],
            weight_kg=row["weight_kg"],
            body_fat_pct=row["body_fat_pct"],
            notes=row["notes"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "measured_on": self.measured_on,
            "weight_kg": self.weight_kg,
            "body_fat_pct": self.body_fat_pct,
            "notes": self.notes,
            "created_at": self.created_at,
        }


@dataclass
class WellnessLog:
    id: str
    logged_on: str
    sleep_hours: float | None = None
    fatigue: int | None = None
    notes: str | None = None
    created_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> WellnessLog:
        return cls(
            id=row["id"],
            logged_on=row["logged_on"],
            sleep_hours=row["sleep_hours"],
            fatigue=row["fatigue"],
            notes=row["notes"],
            created_at=row["created_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "logged_on": self.logged_on,
            "sleep_hours": self.sleep_hours,
            "fatigue": self.fatigue,
            "notes": self.notes,
            "created_at": self.created_at,
        }


class FitnessStore:
    def __init__(self, database: str | Path, *, readonly: bool = False):
        self.database = Path(database).expanduser()
        self.readonly = readonly
        if readonly:
            if not self.database.exists():
                raise FitnessError("Fitness DB が見つかりません")
            return
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            self._migrate(conn)

    def _connect(self) -> sqlite3.Connection:
        if self.readonly:
            uri = f"file:{quote(str(self.database))}?mode=ro"
            conn = sqlite3.connect(uri, timeout=10, uri=True)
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
            raise FitnessError(
                f"フィットネスDBのスキーマが新しすぎます (db={current}, app={SCHEMA_VERSION})"
            )
        if current < 1:
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    # -- 種目 -------------------------------------------------------------

    def add_exercise(
        self,
        *,
        name: str,
        muscle_group: str | None = None,
        unit: str = "kg",
        notes: str | None = None,
    ) -> Exercise:
        name_value = _clean_text(name)
        if not name_value:
            raise FitnessError("name は必須です")
        unit_value = _clean_text(unit) or "kg"
        if unit_value not in EXERCISE_UNITS:
            raise FitnessError(
                f"unit は {', '.join(EXERCISE_UNITS)} のいずれかです: {unit_value}"
            )
        exercise_id = uuid.uuid4().hex
        now = _now()
        try:
            with self._connection() as conn:
                conn.execute(
                    """
                    INSERT INTO exercises
                        (id, name, muscle_group, unit, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        exercise_id,
                        name_value,
                        _clean_text(muscle_group),
                        unit_value,
                        _clean_text(notes),
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as e:
            raise FitnessError(f"同じ種目が既にあります: {name_value}") from e
        exercise = self.get_exercise(exercise_id)
        assert exercise is not None
        return exercise

    def get_exercise(self, exercise_id: str) -> Exercise | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM exercises WHERE id = ?", (exercise_id,)
            ).fetchone()
        return Exercise.from_row(row) if row else None

    def find_exercise(self, name_or_id: str) -> Exercise | None:
        value = _clean_text(name_or_id)
        if not value:
            return None
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM exercises WHERE id = ? OR name = ? COLLATE NOCASE",
                (value, value),
            ).fetchone()
        return Exercise.from_row(row) if row else None

    def resolve_exercise(self, name_or_id: str) -> Exercise:
        exercise = self.find_exercise(name_or_id)
        if exercise is None:
            raise FitnessError(
                f"種目が見つかりません: {name_or_id}（先に exercise add で登録してください）"
            )
        return exercise

    def list_exercises(self, *, muscle_group: str | None = None) -> list[Exercise]:
        query = "SELECT * FROM exercises"
        params: list = []
        if muscle_group:
            query += " WHERE muscle_group = ?"
            params.append(muscle_group)
        query += " ORDER BY muscle_group, name"
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [Exercise.from_row(row) for row in rows]

    # -- ワークアウト -----------------------------------------------------

    def _session_for(self, conn: sqlite3.Connection, performed_on: str, kind: str) -> str:
        row = conn.execute(
            "SELECT id FROM workout_sessions WHERE performed_on = ? AND kind = ?",
            (performed_on, kind),
        ).fetchone()
        if row:
            return row["id"]
        session_id = uuid.uuid4().hex
        now = _now()
        conn.execute(
            """
            INSERT INTO workout_sessions
                (id, performed_on, kind, notes, created_at, updated_at)
            VALUES (?, ?, ?, NULL, ?, ?)
            """,
            (session_id, performed_on, kind, now, now),
        )
        return session_id

    def log_set(
        self,
        *,
        exercise: str,
        performed_on: str | date | None = None,
        reps: int | str,
        weight_kg: float | str | None = None,
        rpe: float | str | None = None,
        kind: str | None = None,
        is_warmup: bool = False,
        notes: str | None = None,
    ) -> WorkoutSet:
        exercise_row = self.resolve_exercise(exercise)
        performed_value = _parse_date(performed_on or _today(), "performed_on", required=True)
        assert performed_value is not None
        reps_value = _require_int(reps, "reps")
        weight_value = _optional_float(weight_kg, "weight_kg")
        if weight_value is not None and weight_value <= 0:
            raise FitnessError("weight_kg は 0 より大きい値で指定してください")
        rpe_value = _optional_float(rpe, "rpe")
        if rpe_value is not None and not (1 <= rpe_value <= 10):
            raise FitnessError("rpe は 1〜10 で指定してください")

        kind_value = _clean_text(kind) or "other"
        if kind_value not in SESSION_KINDS:
            raise FitnessError(
                f"kind は {', '.join(SESSION_KINDS)} のいずれかです: {kind_value}"
            )

        set_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            if _clean_text(kind) is None:
                existing = conn.execute(
                    """
                    SELECT kind FROM workout_sessions
                    WHERE performed_on = ?
                    ORDER BY created_at DESC, rowid DESC LIMIT 1
                    """,
                    (performed_value,),
                ).fetchone()
                if existing:
                    kind_value = existing["kind"]
            session_id = self._session_for(conn, performed_value, kind_value)
            row = conn.execute(
                """
                SELECT COALESCE(MAX(set_index), 0) AS last
                FROM workout_sets WHERE session_id = ? AND exercise_id = ?
                """,
                (session_id, exercise_row.id),
            ).fetchone()
            set_index = int(row["last"]) + 1
            conn.execute(
                """
                INSERT INTO workout_sets
                    (id, session_id, exercise_id, set_index, weight_kg, reps,
                     rpe, is_warmup, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    set_id,
                    session_id,
                    exercise_row.id,
                    set_index,
                    weight_value,
                    reps_value,
                    rpe_value,
                    int(bool(is_warmup)),
                    _clean_text(notes),
                    now,
                ),
            )
            conn.execute(
                "UPDATE workout_sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )

        result = self.get_set(set_id)
        assert result is not None
        return result

    def get_set(self, set_id: str) -> WorkoutSet | None:
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT ws.*, w.performed_on, e.name AS exercise_name,
                       e.muscle_group, e.unit
                FROM workout_sets ws
                JOIN workout_sessions w ON w.id = ws.session_id
                JOIN exercises e ON e.id = ws.exercise_id
                WHERE ws.id = ?
                """,
                (set_id,),
            ).fetchone()
        return WorkoutSet.from_row(row) if row else None

    def list_sets(
        self,
        *,
        exercise: str | None = None,
        since: str | date | None = None,
        limit: int = 50,
    ) -> list[WorkoutSet]:
        if limit < 1:
            raise FitnessError("limit は 1 以上で指定してください")
        query = """
            SELECT ws.*, w.performed_on, e.name AS exercise_name,
                   e.muscle_group, e.unit
            FROM workout_sets ws
            JOIN workout_sessions w ON w.id = ws.session_id
            JOIN exercises e ON e.id = ws.exercise_id
        """
        clauses: list[str] = []
        params: list = []
        if exercise:
            clauses.append("ws.exercise_id = ?")
            params.append(self.resolve_exercise(exercise).id)
        if since is not None:
            since_value = _parse_date(since, "since", required=True)
            clauses.append("w.performed_on >= ?")
            params.append(since_value)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY w.performed_on DESC, ws.created_at DESC, ws.rowid DESC LIMIT ?"
        params.append(limit)
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [WorkoutSet.from_row(row) for row in rows]

    def list_sessions(self, *, limit: int = 50) -> list[WorkoutSession]:
        if limit < 1:
            raise FitnessError("limit は 1 以上で指定してください")
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM workout_sessions ORDER BY performed_on DESC, created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [WorkoutSession.from_row(row) for row in rows]

    # -- 体重・体脂肪 -----------------------------------------------------

    def log_body(
        self,
        *,
        measured_on: str | date | None = None,
        weight_kg: float | str | None = None,
        body_fat_pct: float | str | None = None,
        notes: str | None = None,
    ) -> BodyMetric:
        measured_value = _parse_date(measured_on or _today(), "measured_on", required=True)
        assert measured_value is not None
        weight_value = _optional_float(weight_kg, "weight_kg")
        fat_value = _optional_float(body_fat_pct, "body_fat_pct")
        if weight_value is None and fat_value is None:
            raise FitnessError("weight_kg か body_fat_pct のどちらかを指定してください")
        if weight_value is not None and weight_value <= 0:
            raise FitnessError("weight_kg は 0 より大きい値で指定してください")
        if fat_value is not None and not (0 < fat_value < 100):
            raise FitnessError("body_fat_pct は 0〜100 の範囲で指定してください")

        metric_id = uuid.uuid4().hex
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO body_metrics
                    (id, measured_on, weight_kg, body_fat_pct, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    metric_id,
                    measured_value,
                    weight_value,
                    fat_value,
                    _clean_text(notes),
                    _now(),
                ),
            )
        metric = self.get_body_metric(metric_id)
        assert metric is not None
        return metric

    def get_body_metric(self, metric_id: str) -> BodyMetric | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM body_metrics WHERE id = ?", (metric_id,)
            ).fetchone()
        return BodyMetric.from_row(row) if row else None

    def list_body_metrics(self, *, limit: int = 50) -> list[BodyMetric]:
        if limit < 1:
            raise FitnessError("limit は 1 以上で指定してください")
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM body_metrics
                ORDER BY measured_on DESC, created_at DESC, rowid DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [BodyMetric.from_row(row) for row in rows]

    # -- 体調 -------------------------------------------------------------

    def log_wellness(
        self,
        *,
        logged_on: str | date | None = None,
        sleep_hours: float | str | None = None,
        fatigue: int | str | None = None,
        notes: str | None = None,
    ) -> WellnessLog:
        logged_value = _parse_date(logged_on or _today(), "logged_on", required=True)
        assert logged_value is not None
        sleep_value = _optional_float(sleep_hours, "sleep_hours")
        if sleep_value is not None and not (0 <= sleep_value <= 24):
            raise FitnessError("sleep_hours は 0〜24 で指定してください")
        fatigue_value = _optional_int(fatigue, "fatigue")
        if fatigue_value is not None and not (1 <= fatigue_value <= 10):
            raise FitnessError("fatigue は 1〜10 で指定してください")
        if sleep_value is None and fatigue_value is None:
            raise FitnessError("sleep_hours か fatigue のどちらかを指定してください")

        log_id = uuid.uuid4().hex
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO wellness_logs
                    (id, logged_on, sleep_hours, fatigue, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    log_id,
                    logged_value,
                    sleep_value,
                    fatigue_value,
                    _clean_text(notes),
                    _now(),
                ),
            )
        log = self.get_wellness_log(log_id)
        assert log is not None
        return log

    def get_wellness_log(self, log_id: str) -> WellnessLog | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM wellness_logs WHERE id = ?", (log_id,)
            ).fetchone()
        return WellnessLog.from_row(row) if row else None

    def latest_wellness(self) -> WellnessLog | None:
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM wellness_logs
                ORDER BY logged_on DESC, created_at DESC, rowid DESC LIMIT 1
                """
            ).fetchone()
        return WellnessLog.from_row(row) if row else None

    # -- 集計 -------------------------------------------------------------

    def _body_summary(self, days: int, today: date) -> dict:
        since = (today - timedelta(days=days - 1)).isoformat()
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM body_metrics
                WHERE measured_on >= ? AND measured_on <= ?
                ORDER BY measured_on, created_at, rowid
                """,
                (since, today.isoformat()),
            ).fetchall()
        metrics = [BodyMetric.from_row(row) for row in rows]
        weights = [m.weight_kg for m in metrics if m.weight_kg is not None]
        fats = [m.body_fat_pct for m in metrics if m.body_fat_pct is not None]
        latest = metrics[-1] if metrics else None
        return {
            "entries": len(metrics),
            "latest": latest.to_dict() if latest else None,
            "weight_kg": latest.weight_kg if latest else None,
            "weight_change_kg": (
                round(weights[-1] - weights[0], 2) if len(weights) >= 2 else None
            ),
            "body_fat_pct": latest.body_fat_pct if latest else None,
            "body_fat_change_pct": (
                round(fats[-1] - fats[0], 2) if len(fats) >= 2 else None
            ),
        }

    def summary(self, *, days: int = 7, today: str | date | None = None) -> dict:
        if days < 1 or days > 365:
            raise FitnessError("days は 1〜365 で指定してください")
        today_value = _parse_date(today or _today(), "today", required=True)
        assert today_value is not None
        today_date = date.fromisoformat(today_value)
        since = (today_date - timedelta(days=days - 1)).isoformat()

        with self._connection() as conn:
            totals = conn.execute(
                """
                SELECT COUNT(*) AS sets,
                       COALESCE(SUM(ws.reps), 0) AS reps,
                       COALESCE(SUM(COALESCE(ws.weight_kg, 0) * ws.reps), 0) AS volume
                FROM workout_sets ws
                JOIN workout_sessions s ON s.id = ws.session_id
                WHERE ws.is_warmup = 0 AND s.performed_on >= ? AND s.performed_on <= ?
                """,
                (since, today_value),
            ).fetchone()
            sessions = conn.execute(
                """
                SELECT COUNT(*) AS count FROM workout_sessions
                WHERE performed_on >= ? AND performed_on <= ?
                """,
                (since, today_value),
            ).fetchone()
            by_kind = conn.execute(
                """
                SELECT s.kind,
                       COUNT(DISTINCT s.id) AS sessions,
                       COUNT(ws.id) AS sets
                FROM workout_sessions s
                LEFT JOIN workout_sets ws
                    ON ws.session_id = s.id AND ws.is_warmup = 0
                WHERE s.performed_on >= ? AND s.performed_on <= ?
                GROUP BY s.kind
                ORDER BY sets DESC, s.kind
                """,
                (since, today_value),
            ).fetchall()
            by_muscle = conn.execute(
                """
                SELECT COALESCE(e.muscle_group, '未設定') AS muscle_group,
                       COUNT(ws.id) AS sets,
                       COALESCE(SUM(ws.reps), 0) AS reps,
                       COALESCE(SUM(COALESCE(ws.weight_kg, 0) * ws.reps), 0) AS volume
                FROM workout_sets ws
                JOIN workout_sessions s ON s.id = ws.session_id
                JOIN exercises e ON e.id = ws.exercise_id
                WHERE ws.is_warmup = 0 AND s.performed_on >= ? AND s.performed_on <= ?
                GROUP BY muscle_group
                ORDER BY volume DESC, sets DESC, muscle_group
                """,
                (since, today_value),
            ).fetchall()
            date_rows = conn.execute(
                """
                SELECT DISTINCT performed_on FROM workout_sessions
                WHERE performed_on <= ? ORDER BY performed_on DESC LIMIT 365
                """,
                (today_value,),
            ).fetchall()
            high_rpe = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM workout_sets ws
                JOIN workout_sessions s ON s.id = ws.session_id
                WHERE ws.is_warmup = 0 AND ws.rpe >= ?
                  AND s.performed_on >= ? AND s.performed_on <= ?
                """,
                (HIGH_RPE, since, today_value),
            ).fetchone()

        dates = [date.fromisoformat(row["performed_on"]) for row in date_rows]
        since_date = date.fromisoformat(since)
        training_days = sum(1 for current in dates if current >= since_date)
        streak = 0
        previous: date | None = None
        for current in dates:
            if previous is None or previous - current == timedelta(days=1):
                streak += 1
                previous = current
            else:
                break
        last_session = dates[0].isoformat() if dates else None

        wellness = self.latest_wellness()
        warnings: list[str] = []
        if int(totals["sets"]) == 0:
            warnings.append("この期間のトレーニング記録がありません")
        if streak >= 6:
            warnings.append(
                f"連続トレーニングが {streak} 日あります。休養日を検討してください"
            )
        if wellness and wellness.fatigue is not None and wellness.fatigue >= 8:
            warnings.append("疲労度が高い記録があります。強度を落とすか休養を優先してください")
        if int(high_rpe["count"]) > 0:
            warnings.append("RPE 9 以上のセットがあります。回復と休養を優先してください")

        return {
            "period": {"days": days, "start": since, "end": today_value},
            "sessions": int(sessions["count"]),
            "working_sets": int(totals["sets"]),
            "reps": int(totals["reps"]),
            "volume_kg": round(float(totals["volume"]), 1),
            "training_days": training_days,
            "consecutive_days": streak,
            "last_session": last_session,
            "by_kind": [
                {
                    "kind": row["kind"],
                    "sessions": int(row["sessions"]),
                    "sets": int(row["sets"]),
                }
                for row in by_kind
            ],
            "by_muscle": [
                {
                    "muscle_group": row["muscle_group"],
                    "sets": int(row["sets"]),
                    "reps": int(row["reps"]),
                    "volume_kg": round(float(row["volume"]), 1),
                }
                for row in by_muscle
            ],
            "body": self._body_summary(days, today_date),
            "wellness": wellness.to_dict() if wellness else None,
            "warnings": warnings,
        }

    def analytics(self, *, days: int = 28, today: str | date | None = None) -> dict:
        if days < 1 or days > 365:
            raise FitnessError("days は 1〜365 で指定してください")
        today_value = _parse_date(today or _today(), "today", required=True)
        assert today_value is not None
        today_date = date.fromisoformat(today_value)
        since_date = today_date - timedelta(days=days - 1)
        since = since_date.isoformat()
        previous_end = since_date - timedelta(days=1)
        previous_start = previous_end - timedelta(days=days - 1)

        with self._connection() as conn:
            set_rows = conn.execute(
                """
                SELECT ws.*, s.performed_on, e.name AS exercise_name,
                       e.muscle_group, e.unit
                FROM workout_sets ws
                JOIN workout_sessions s ON s.id = ws.session_id
                JOIN exercises e ON e.id = ws.exercise_id
                WHERE ws.is_warmup = 0 AND s.performed_on >= ? AND s.performed_on <= ?
                ORDER BY s.performed_on, ws.created_at, ws.rowid
                """,
                (previous_start.isoformat(), today_value),
            ).fetchall()
            session_rows = conn.execute(
                """
                SELECT * FROM workout_sessions
                WHERE performed_on >= ? AND performed_on <= ?
                ORDER BY performed_on, created_at, rowid
                """,
                (previous_start.isoformat(), today_value),
            ).fetchall()
            all_pr_rows = conn.execute(
                """
                SELECT ws.*, s.performed_on, e.name AS exercise_name,
                       e.muscle_group, e.unit
                FROM workout_sets ws
                JOIN workout_sessions s ON s.id = ws.session_id
                JOIN exercises e ON e.id = ws.exercise_id
                WHERE ws.is_warmup = 0 AND ws.weight_kg IS NOT NULL
                ORDER BY s.performed_on, ws.created_at, ws.rowid
                """
            ).fetchall()
            body_rows = conn.execute(
                """
                SELECT * FROM body_metrics
                WHERE measured_on >= ? AND measured_on <= ?
                ORDER BY measured_on, created_at, rowid
                """,
                (since, today_value),
            ).fetchall()
            wellness_rows = conn.execute(
                """
                SELECT * FROM wellness_logs
                WHERE logged_on >= ? AND logged_on <= ?
                ORDER BY logged_on, created_at, rowid
                """,
                (since, today_value),
            ).fetchall()

        sets = [WorkoutSet.from_row(row) for row in set_rows]
        sessions = [WorkoutSession.from_row(row) for row in session_rows]
        current_sets = [item for item in sets if item.performed_on >= since]
        previous_sets = [item for item in sets if item.performed_on < since]
        current_sessions = [item for item in sessions if item.performed_on >= since]
        previous_sessions = [item for item in sessions if item.performed_on < since]

        def total_summary(items: list[WorkoutSet]) -> dict:
            return {
                "working_sets": len(items),
                "reps": sum(item.reps for item in items),
                "volume_kg": round(
                    sum((item.weight_kg or 0.0) * item.reps for item in items), 1
                ),
            }

        current_totals = total_summary(current_sets)
        previous_totals = total_summary(previous_sets)

        def percent_change(current: float, previous: float) -> float | None:
            if previous <= 0:
                return None
            return round((current - previous) / previous * 100.0, 1)

        training_dates = sorted({item.performed_on for item in current_sessions})
        training_days = len(training_dates)
        week_count = max(1, (days + 6) // 7)
        buckets: list[dict] = []
        for index in range(week_count):
            bucket_start = since_date + timedelta(days=index * 7)
            bucket_end = min(today_date, bucket_start + timedelta(days=6))
            bucket_sets = [
                item
                for item in current_sets
                if bucket_start.isoformat() <= item.performed_on <= bucket_end.isoformat()
            ]
            bucket_sessions = [
                item
                for item in current_sessions
                if bucket_start.isoformat() <= item.performed_on <= bucket_end.isoformat()
            ]
            buckets.append(
                {
                    "week_start": bucket_start.isoformat(),
                    "week_end": bucket_end.isoformat(),
                    "sessions": len({item.id for item in bucket_sessions}),
                    "working_sets": len(bucket_sets),
                    "volume_kg": round(
                        sum((item.weight_kg or 0.0) * item.reps for item in bucket_sets), 1
                    ),
                }
            )

        by_muscle_map: dict[str, dict] = {}
        by_exercise_map: dict[str, dict] = {}
        for item in current_sets:
            muscle = item.muscle_group or "未設定"
            muscle_entry = by_muscle_map.setdefault(
                muscle, {"muscle_group": muscle, "sets": 0, "reps": 0, "volume_kg": 0.0}
            )
            muscle_entry["sets"] += 1
            muscle_entry["reps"] += item.reps
            muscle_entry["volume_kg"] += (item.weight_kg or 0.0) * item.reps
            exercise_entry = by_exercise_map.setdefault(
                item.exercise_name,
                {
                    "exercise": item.exercise_name,
                    "muscle_group": item.muscle_group,
                    "sets": 0,
                    "reps": 0,
                    "volume_kg": 0.0,
                    "best_weight_kg": None,
                    "estimated_1rm_kg": None,
                },
            )
            exercise_entry["sets"] += 1
            exercise_entry["reps"] += item.reps
            exercise_entry["volume_kg"] += (item.weight_kg or 0.0) * item.reps
            if item.weight_kg is not None:
                estimated = item.weight_kg * (1 + item.reps / 30.0)
                if (
                    exercise_entry["best_weight_kg"] is None
                    or item.weight_kg > exercise_entry["best_weight_kg"]
                ):
                    exercise_entry["best_weight_kg"] = item.weight_kg
                if (
                    exercise_entry["estimated_1rm_kg"] is None
                    or estimated > exercise_entry["estimated_1rm_kg"]
                ):
                    exercise_entry["estimated_1rm_kg"] = round(estimated, 1)
        by_muscle = sorted(
            by_muscle_map.values(),
            key=lambda item: (-item["volume_kg"], -item["sets"], item["muscle_group"]),
        )
        for item in by_muscle:
            item["volume_kg"] = round(item["volume_kg"], 1)
        by_exercise = sorted(
            by_exercise_map.values(),
            key=lambda item: (-item["volume_kg"], -item["sets"], item["exercise"]),
        )[:10]
        for item in by_exercise:
            item["volume_kg"] = round(item["volume_kg"], 1)

        pr_map: dict[str, dict] = {}
        for row in all_pr_rows:
            item = WorkoutSet.from_row(row)
            if item.weight_kg is None:
                continue
            estimated = round(item.weight_kg * (1 + item.reps / 30.0), 1)
            current = pr_map.get(item.exercise_name)
            candidate = {
                "exercise": item.exercise_name,
                "muscle_group": item.muscle_group,
                "weight_kg": item.weight_kg,
                "reps": item.reps,
                "estimated_1rm_kg": estimated,
                "performed_on": item.performed_on,
            }
            if current is None or (estimated, item.weight_kg, item.reps) > (
                current["estimated_1rm_kg"],
                current["weight_kg"],
                current["reps"],
            ):
                pr_map[item.exercise_name] = candidate
        personal_records = sorted(
            pr_map.values(), key=lambda item: (-item["estimated_1rm_kg"], item["exercise"])
        )

        weights = [row["weight_kg"] for row in body_rows if row["weight_kg"] is not None]
        fats = [row["body_fat_pct"] for row in body_rows if row["body_fat_pct"] is not None]
        body = {
            "entries": len(body_rows),
            "weight_start_kg": weights[0] if weights else None,
            "weight_latest_kg": weights[-1] if weights else None,
            "weight_change_kg": (
                round(weights[-1] - weights[0], 2) if len(weights) >= 2 else None
            ),
            "body_fat_start_pct": fats[0] if fats else None,
            "body_fat_latest_pct": fats[-1] if fats else None,
            "body_fat_change_pct": (
                round(fats[-1] - fats[0], 2) if len(fats) >= 2 else None
            ),
        }

        sleeps = [row["sleep_hours"] for row in wellness_rows if row["sleep_hours"] is not None]
        fatigues = [row["fatigue"] for row in wellness_rows if row["fatigue"] is not None]
        wellness = {
            "entries": len(wellness_rows),
            "avg_sleep_hours": round(sum(sleeps) / len(sleeps), 1) if sleeps else None,
            "avg_fatigue": round(sum(fatigues) / len(fatigues), 1) if fatigues else None,
            "latest_fatigue": fatigues[-1] if fatigues else None,
            "high_fatigue_days": sum(1 for value in fatigues if value >= 8),
        }

        high_rpe_sets = sum(1 for item in current_sets if item.rpe is not None and item.rpe >= HIGH_RPE)
        warnings: list[str] = []
        if not current_sessions:
            warnings.append("この期間のトレーニング記録がありません")
        if body["entries"] == 0:
            warnings.append("この期間の体重・体脂肪の記録がありません")
        elif body["weight_change_kg"] is None:
            warnings.append("体重の推移を比較するには2件以上の記録が必要です")
        if wellness["high_fatigue_days"] > 0:
            warnings.append("疲労度8以上の記録があります。強度を落とすか休養を優先してください")
        if high_rpe_sets > 0:
            warnings.append("RPE 9 以上のセットがあります。回復と休養を優先してください")
        if training_days >= min(days, 6):
            warnings.append("トレーニング日数が多めです。休養日を検討してください")

        highlights: list[str] = []
        volume_change = percent_change(current_totals["volume_kg"], previous_totals["volume_kg"])
        if volume_change is not None:
            direction = "増加" if volume_change >= 0 else "減少"
            highlights.append(f"総ボリュームは前期間比 {volume_change:+.1f}% {direction}")
        sessions_change = percent_change(
            float(len(current_sessions)), float(len(previous_sessions))
        )
        if sessions_change is not None:
            highlights.append(f"セッション数は前期間比 {sessions_change:+.1f}%")
        if personal_records:
            best = personal_records[0]
            highlights.append(
                f"推定1RMの最高記録: {best['exercise']} {best['weight_kg']:g}kg × "
                f"{best['reps']}回（推定 {best['estimated_1rm_kg']:g}kg）"
            )
        if body["weight_change_kg"] is not None:
            highlights.append(f"体重は期間内で {body['weight_change_kg']:+.2f}kg")
        if body["body_fat_change_pct"] is not None:
            highlights.append(f"体脂肪率は期間内で {body['body_fat_change_pct']:+.2f}%")
        if wellness["avg_sleep_hours"] is not None:
            highlights.append(f"平均睡眠時間: {wellness['avg_sleep_hours']:g}時間")
        if wellness["avg_fatigue"] is not None:
            highlights.append(f"平均疲労度: {wellness['avg_fatigue']:g}/10")

        return {
            "available": True,
            "period": {
                "days": days,
                "start": since,
                "end": today_value,
                "previous_start": previous_start.isoformat(),
                "previous_end": previous_end.isoformat(),
            },
            "totals": {
                **current_totals,
                "sessions": len(current_sessions),
                "training_days": training_days,
                "training_days_per_week": round(training_days / (days / 7.0), 1),
                "volume_change_pct": volume_change,
                "sessions_change_pct": sessions_change,
                "previous_volume_kg": previous_totals["volume_kg"],
                "previous_sessions": len(previous_sessions),
            },
            "weekly": buckets,
            "by_muscle": by_muscle,
            "by_exercise": by_exercise,
            "personal_records": personal_records,
            "body": body,
            "wellness": wellness,
            "highlights": highlights,
            "warnings": warnings,
        }

    # -- 漸進的負荷 -------------------------------------------------------

    def suggest(self, *, exercise: str) -> dict:
        exercise_row = self.resolve_exercise(exercise)
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT ws.*, w.performed_on, e.name AS exercise_name,
                       e.muscle_group, e.unit
                FROM workout_sets ws
                JOIN workout_sessions w ON w.id = ws.session_id
                JOIN exercises e ON e.id = ws.exercise_id
                WHERE ws.exercise_id = ? AND ws.is_warmup = 0
                ORDER BY w.performed_on DESC, ws.created_at DESC, ws.rowid DESC
                """,
                (exercise_row.id,),
            ).fetchall()
        sets = [WorkoutSet.from_row(row) for row in rows]

        warnings = ["提案は目安です。痛みや不調があれば中止し、休養を優先してください"]
        if not sets:
            return {
                "exercise": exercise_row.to_dict(),
                "basis": None,
                "suggestion": {
                    "action": "start",
                    "weight_kg": None,
                    "reps": TARGET_REPS,
                    "reason": "初回は無理のない重量で 8 回を目安にしてください",
                },
                "history": [],
                "warnings": warnings,
            }

        latest_date = sets[0].performed_on
        latest_sets = [s for s in sets if s.performed_on == latest_date]
        top = max(
            latest_sets,
            key=lambda s: (s.weight_kg if s.weight_kg is not None else 0, s.reps),
        )

        if top.rpe is not None and top.rpe >= HIGH_RPE:
            suggestion = {
                "action": "hold",
                "weight_kg": top.weight_kg,
                "reps": top.reps,
                "reason": "前回の RPE が高いため据え置き。休養とフォームを優先してください",
            }
        elif top.weight_kg is None:
            reps = min(top.reps + 1, MAX_SUGGESTION_REPS)
            suggestion = {
                "action": "reps",
                "weight_kg": None,
                "reps": reps,
                "reason": "自重種目は回数を +1 して進めてください",
            }
        elif top.reps >= TARGET_REPS:
            increment = (
                LEG_INCREMENT_KG
                if (top.muscle_group or "").lower() in LEG_MUSCLE_GROUPS
                else DEFAULT_INCREMENT_KG
            )
            suggestion = {
                "action": "weight",
                "weight_kg": round(top.weight_kg + increment, 2),
                "reps": TARGET_REPS,
                "reason": f"前回 8 回以上 → 重量を +{increment:g}kg（{TARGET_REPS} 回目標）",
            }
        else:
            suggestion = {
                "action": "reps",
                "weight_kg": top.weight_kg,
                "reps": min(top.reps + 1, MAX_SUGGESTION_REPS),
                "reason": "8 回未満 → 同じ重量で回数を +1",
            }

        history: list[dict] = []
        for day in sorted({s.performed_on for s in sets}, reverse=True)[:5]:
            day_sets = [s for s in sets if s.performed_on == day]
            day_sets.sort(key=lambda s: s.set_index)
            history.append(
                {
                    "performed_on": day,
                    "sets": [
                        {
                            "set_index": s.set_index,
                            "weight_kg": s.weight_kg,
                            "reps": s.reps,
                            "rpe": s.rpe,
                        }
                        for s in day_sets
                    ],
                }
            )

        return {
            "exercise": exercise_row.to_dict(),
            "basis": {
                "performed_on": latest_date,
                "weight_kg": top.weight_kg,
                "reps": top.reps,
                "rpe": top.rpe,
            },
            "suggestion": suggestion,
            "history": history,
            "warnings": warnings,
        }


def fitness_analytics(
    database: str | Path,
    *,
    days: int = 28,
    today: str | date | None = None,
) -> dict:
    if days < 1 or days > 365:
        raise FitnessError("days は 1〜365 で指定してください")
    today_value = _parse_date(today or _today(), "today", required=True)
    assert today_value is not None
    today_date = date.fromisoformat(today_value)
    start_date = today_date - timedelta(days=days - 1)
    path = Path(database).expanduser()
    if not path.exists():
        return {
            "available": False,
            "period": {"days": days, "start": start_date.isoformat(), "end": today_value},
            "totals": {
                "working_sets": 0,
                "reps": 0,
                "volume_kg": 0.0,
                "sessions": 0,
                "training_days": 0,
                "training_days_per_week": 0.0,
                "volume_change_pct": None,
                "sessions_change_pct": None,
                "previous_volume_kg": 0.0,
                "previous_sessions": 0,
            },
            "weekly": [],
            "by_muscle": [],
            "by_exercise": [],
            "personal_records": [],
            "body": {
                "entries": 0,
                "weight_start_kg": None,
                "weight_latest_kg": None,
                "weight_change_kg": None,
                "body_fat_start_pct": None,
                "body_fat_latest_pct": None,
                "body_fat_change_pct": None,
            },
            "wellness": {
                "entries": 0,
                "avg_sleep_hours": None,
                "avg_fatigue": None,
                "latest_fatigue": None,
                "high_fatigue_days": 0,
            },
            "highlights": [],
            "warnings": ["フィットネス記録がありません"],
        }
    return FitnessStore(path, readonly=True).analytics(days=days, today=today_value)

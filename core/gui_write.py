"""GUI 書き込み基盤（Phase 1: 書き込み無効）。

操作レコード、状態機械、セッション/CSRF、監査チェーンを提供する。
このフェーズでは HTTP ルートを登録せず、ドメインDBへ書き込まない。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import Settings
from core.fitness import EXERCISE_UNITS
from core.focus import EXPERIMENT_METRICS
from core.knowledge import KINDS

OPERATION_DB = "gui_operations.db"
AUTH_TOKEN_FILE = "gui_auth_token"
SESSION_COOKIE = "ryotaos_sid"
SESSION_COOKIE_ATTRS = "HttpOnly; SameSite=Strict; Path=/"
SESSION_MAX_AGE_DAYS = 30
SESSION_IDLE_MINUTES = SESSION_MAX_AGE_DAYS * 24 * 60
SESSION_ABSOLUTE_HOURS = SESSION_MAX_AGE_DAYS * 24
SESSION_COOKIE_MAX_AGE_SECONDS = SESSION_MAX_AGE_DAYS * 24 * 60 * 60
PREVIEW_TTL_MINUTES = 30
APPROVAL_TTL_MINUTES = 10
EXECUTION_STALE_MINUTES = 15
AUDIT_RETENTION_DAYS = 90
MAX_BODY_BYTES = 64 * 1024
ALLOWED_CONTENT_TYPES = ("application/x-www-form-urlencoded",)
PREVIEW_VERSION = 1
GENESIS_HASH = "0" * 64
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

WRITES_ENABLED = False

STATUSES = (
    "DRAFT",
    "PREVIEWED",
    "PREVIEW_STALE",
    "APPROVED",
    "EXECUTING",
    "EXECUTION_UNKNOWN",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    "EXPIRED",
)
TERMINAL_STATUSES = ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED", "EXECUTION_UNKNOWN")
ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "DRAFT": ("PREVIEWED", "CANCELLED", "EXPIRED"),
    "PREVIEWED": ("APPROVED", "PREVIEW_STALE", "CANCELLED", "EXPIRED"),
    "PREVIEW_STALE": ("PREVIEWED", "CANCELLED", "EXPIRED"),
    "APPROVED": ("EXECUTING", "CANCELLED", "EXPIRED"),
    "EXECUTING": ("SUCCEEDED", "FAILED", "EXECUTION_UNKNOWN"),
    "EXECUTION_UNKNOWN": ("CANCELLED",),
    "SUCCEEDED": (),
    "FAILED": (),
    "CANCELLED": (),
    "EXPIRED": (),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS gui_operations (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    risk TEXT NOT NULL CHECK (risk IN ('low', 'medium', 'high')),
    status TEXT NOT NULL CHECK (status IN (
        'DRAFT', 'PREVIEWED', 'PREVIEW_STALE', 'APPROVED', 'EXECUTING',
        'EXECUTION_UNKNOWN', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED'
    )),
    session_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    preview_json TEXT,
    preview_target_hash TEXT,
    previewed_at TEXT,
    preview_expires_at TEXT,
    preview_version INTEGER NOT NULL DEFAULT 0,
    target_store TEXT,
    target_record_ids TEXT NOT NULL DEFAULT '[]',
    result_json TEXT,
    error TEXT,
    confirm_phrase_hash TEXT,
    approval_token_hash TEXT,
    approval_expires_at TEXT,
    approval_used_at TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    approved_at TEXT,
    executed_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_gui_operations_session ON gui_operations(session_hash);
CREATE INDEX IF NOT EXISTS idx_gui_operations_status ON gui_operations(status);

CREATE TABLE IF NOT EXISTS gui_operation_events (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL REFERENCES gui_operations(id),
    event TEXT NOT NULL,
    request_id TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    prev_hash TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gui_events_operation ON gui_operation_events(operation_id);

CREATE TABLE IF NOT EXISTS gui_audit_anchor (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    prev_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gui_idempotency (
    session_hash TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_hash, idempotency_key)
);

CREATE TABLE IF NOT EXISTS gui_sessions (
    id_hash TEXT PRIMARY KEY,
    csrf_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL
);
"""

STORE_TABLES: dict[str, tuple[str, ...]] = {
    "study": ("study_sessions", "tasks", "study_plans"),
    "fitness": ("exercises", "workout_sessions", "workout_sets", "body_metrics", "wellness_logs"),
    "career": ("career_tasks",),
    "knowledge": ("knowledge_sources", "knowledge_tags"),
    "focus": (
        "focus_goals",
        "focus_sessions",
        "focus_interruptions",
        "focus_breaks",
        "focus_app_switches",
        "focus_settings",
        "focus_experiments",
        "focus_experiment_runs",
    ),
    "improvement": (
        "improvement_proposals",
        "improvement_experiments",
        "plan_adjustments",
    ),
}


class WriteError(Exception):
    """書き込み基盤の共通例外。"""


class UnknownOperationError(WriteError):
    """未登録の操作。"""


class WriteValidationError(WriteError):
    """入力・リクエストの検証失敗。"""


class InvalidStateError(WriteError):
    """操作の状態遷移が不正。"""


class AuthenticationError(WriteError):
    """セッション・トークンの検証失敗。"""


class AuditError(WriteError):
    """監査ログの不整合。"""


@dataclass(frozen=True)
class FieldSpec:
    type: str
    required: bool = False
    max_length: int | None = None
    enum: tuple[str, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class OperationSpec:
    kind: str
    risk: str
    fields: dict[str, FieldSpec]
    store: str
    core_method: str
    max_items: int = 1
    requires_reauth: bool = False


PRIORITY_ENUM = ("low", "normal", "high")

WRITE_OPERATIONS: dict[str, OperationSpec] = {
    "study.session.add": OperationSpec(
        kind="study.session.add",
        risk="low",
        fields={
            "course": FieldSpec("str", required=True, max_length=100),
            "minutes": FieldSpec("int", required=True, minimum=1, maximum=1440),
            "studied_on": FieldSpec("str", max_length=10),
            "material": FieldSpec("str", max_length=200),
            "start_page": FieldSpec("int", minimum=0, maximum=100000),
            "end_page": FieldSpec("int", minimum=0, maximum=100000),
            "notes": FieldSpec("str", max_length=2000),
        },
        store="study",
        core_method="StudyStore.add_session",
    ),
    "study.task.add": OperationSpec(
        kind="study.task.add",
        risk="low",
        fields={
            "course": FieldSpec("str", required=True, max_length=100),
            "title": FieldSpec("str", required=True, max_length=200),
            "due_on": FieldSpec("str", max_length=10),
            "priority": FieldSpec("str", enum=PRIORITY_ENUM),
            "estimated_minutes": FieldSpec("int", minimum=1, maximum=1440),
            "notes": FieldSpec("str", max_length=2000),
        },
        store="study",
        core_method="StudyStore.add_task",
    ),
    "study.plan.create": OperationSpec(
        kind="study.plan.create",
        risk="low",
        fields={
            "course": FieldSpec("str", required=True, max_length=100),
            "material": FieldSpec("str", max_length=200),
            "start_page": FieldSpec("int", required=True, minimum=0, maximum=100000),
            "end_page": FieldSpec("int", required=True, minimum=0, maximum=100000),
            "exam_on": FieldSpec("str", required=True, max_length=10),
            "from_date": FieldSpec("str", max_length=10),
            "daily_minutes": FieldSpec("int", minimum=1, maximum=1440),
            "difficulty": FieldSpec("str", enum=("easy", "normal", "hard")),
            "rest_days": FieldSpec("str", max_length=100),
            "current_page": FieldSpec("int", minimum=0, maximum=100000),
            "include_review": FieldSpec("bool"),
            "today": FieldSpec("str", max_length=10),
        },
        store="study",
        core_method="skills.university.study_planner.create_plan",
    ),
    "fitness.exercise.add": OperationSpec(
        kind="fitness.exercise.add",
        risk="low",
        fields={
            "name": FieldSpec("str", required=True, max_length=100),
            "muscle_group": FieldSpec("str", max_length=100),
            "unit": FieldSpec("str", enum=EXERCISE_UNITS),
            "notes": FieldSpec("str", max_length=2000),
        },
        store="fitness",
        core_method="FitnessStore.add_exercise",
    ),
    "fitness.log_set": OperationSpec(
        kind="fitness.log_set",
        risk="low",
        fields={
            "exercise": FieldSpec("str", required=True, max_length=100),
            "reps": FieldSpec("int", required=True, minimum=1, maximum=1000),
            "performed_on": FieldSpec("str", max_length=10),
            "weight_kg": FieldSpec("float", minimum=0, maximum=1000),
            "rpe": FieldSpec("float", minimum=1, maximum=10),
            "kind": FieldSpec("str", max_length=50),
            "notes": FieldSpec("str", max_length=2000),
        },
        store="fitness",
        core_method="FitnessStore.log_set",
    ),
    "career.task.add": OperationSpec(
        kind="career.task.add",
        risk="low",
        fields={
            "title": FieldSpec("str", required=True, max_length=200),
            "application": FieldSpec("str", max_length=200),
            "due_on": FieldSpec("str", max_length=10),
            "priority": FieldSpec("str", enum=PRIORITY_ENUM),
            "estimated_minutes": FieldSpec("int", minimum=1, maximum=1440),
            "notes": FieldSpec("str", max_length=2000),
        },
        store="career",
        core_method="CareerStore.add_task",
    ),
    "knowledge.add_source": OperationSpec(
        kind="knowledge.add_source",
        risk="low",
        fields={
            "title": FieldSpec("str", required=True, max_length=200),
            "content": FieldSpec("str", required=True, max_length=20000),
            "kind": FieldSpec("str", enum=KINDS),
            "summary": FieldSpec("str", max_length=2000),
            "source_url": FieldSpec("str", max_length=500),
            "tags": FieldSpec("str", max_length=500),
        },
        store="knowledge",
        core_method="KnowledgeStore.add_source",
    ),
    "focus.goal.set": OperationSpec(
        kind="focus.goal.set",
        risk="low",
        fields={
            "daily_minutes": FieldSpec("int", required=True, minimum=1, maximum=1440),
            "weekly_minutes": FieldSpec("int", minimum=1, maximum=10080),
            "description": FieldSpec("str", max_length=2000),
            "subject": FieldSpec("str", max_length=100),
            "default_session_minutes": FieldSpec("int", minimum=1, maximum=600),
        },
        store="focus",
        core_method="FocusStore.set_goal",
    ),
    "focus.session.start": OperationSpec(
        kind="focus.session.start",
        risk="low",
        fields={
            "topic": FieldSpec("str", required=True, max_length=100),
            "planned_minutes": FieldSpec("int", required=True, minimum=1, maximum=600),
            "started_on": FieldSpec("str", max_length=10),
        },
        store="focus",
        core_method="FocusStore.start_session",
    ),
    "focus.session.pause": OperationSpec(
        kind="focus.session.pause",
        risk="low",
        fields={"session_id": FieldSpec("str", max_length=64)},
        store="focus",
        core_method="FocusStore.pause_session",
    ),
    "focus.session.resume": OperationSpec(
        kind="focus.session.resume",
        risk="low",
        fields={"session_id": FieldSpec("str", max_length=64)},
        store="focus",
        core_method="FocusStore.resume_session",
    ),
    "focus.session.end": OperationSpec(
        kind="focus.session.end",
        risk="low",
        fields={
            "session_id": FieldSpec("str", max_length=64),
            "actual_minutes": FieldSpec("int", minimum=0, maximum=1440),
            "abandon": FieldSpec("bool"),
        },
        store="focus",
        core_method="FocusStore.end_session",
    ),
    "focus.adaptive.apply": OperationSpec(
        kind="focus.adaptive.apply",
        risk="low",
        fields={
            "suggestion_id": FieldSpec("str", required=True, max_length=64),
            "days": FieldSpec("int", minimum=1, maximum=366),
            "today": FieldSpec("str", max_length=10),
        },
        store="focus",
        core_method="FocusStore.apply_adaptive_suggestion",
    ),
    "focus.experiment.create": OperationSpec(
        kind="focus.experiment.create",
        risk="low",
        fields={
            "name": FieldSpec("str", required=True, max_length=100),
            "hypothesis": FieldSpec("str", max_length=1000),
            "variant_a": FieldSpec("str", max_length=40),
            "variant_b": FieldSpec("str", max_length=40),
            "metric": FieldSpec("str", enum=EXPERIMENT_METRICS),
        },
        store="focus",
        core_method="FocusStore.create_experiment",
    ),
    "focus.experiment.record": OperationSpec(
        kind="focus.experiment.record",
        risk="low",
        fields={
            "experiment_id": FieldSpec("str", required=True, max_length=64),
            "variant": FieldSpec("str", required=True, enum=("a", "b")),
            "session_id": FieldSpec("str", max_length=64),
            "minutes": FieldSpec("int", minimum=0, maximum=1440),
            "interruptions": FieldSpec("int", minimum=0, maximum=1000),
            "progress_pct": FieldSpec("int", minimum=0, maximum=100),
            "focus_rating": FieldSpec("int", minimum=1, maximum=5),
            "fatigue": FieldSpec("int", minimum=1, maximum=5),
            "note": FieldSpec("str", max_length=2000),
            "occurred_on": FieldSpec("str", max_length=10),
        },
        store="focus",
        core_method="FocusStore.record_experiment_run",
    ),
    "improvement.proposal.accept": OperationSpec(
        kind="improvement.proposal.accept",
        risk="low",
        fields={
            "proposal_id": FieldSpec("str", required=True, max_length=64),
            "note": FieldSpec("str", max_length=2000),
        },
        store="improvement",
        core_method="ImprovementStore.accept",
    ),
    "improvement.proposal.reject": OperationSpec(
        kind="improvement.proposal.reject",
        risk="low",
        fields={
            "proposal_id": FieldSpec("str", required=True, max_length=64),
            "note": FieldSpec("str", max_length=2000),
        },
        store="improvement",
        core_method="ImprovementStore.reject",
    ),
    "improvement.proposal.update": OperationSpec(
        kind="improvement.proposal.update",
        risk="low",
        fields={
            "proposal_id": FieldSpec("str", required=True, max_length=64),
            "title": FieldSpec("str", max_length=200),
            "description": FieldSpec("str", max_length=2000),
            "target_metric": FieldSpec("str", max_length=100),
            "baseline": FieldSpec("float"),
            "proposed_change": FieldSpec("str", max_length=1000),
            "expected_direction": FieldSpec(
                "str", enum=("increase", "decrease", "maintain")
            ),
            "note": FieldSpec("str", max_length=2000),
        },
        store="improvement",
        core_method="ImprovementStore.update",
    ),
    "improvement.experiment.start": OperationSpec(
        kind="improvement.experiment.start",
        risk="low",
        fields={
            "proposal_id": FieldSpec("str", required=True, max_length=64),
            "duration_days": FieldSpec("int", minimum=1, maximum=90),
            "started_on": FieldSpec("str", max_length=10),
            "variant_a": FieldSpec("str", max_length=300),
            "variant_b": FieldSpec("str", max_length=300),
            "confounders_note": FieldSpec("str", max_length=1000),
        },
        store="improvement",
        core_method="ImprovementStore.start_experiment",
    ),
    "improvement.experiment.finish": OperationSpec(
        kind="improvement.experiment.finish",
        risk="low",
        fields={
            "experiment_id": FieldSpec("str", required=True, max_length=64),
            "ended_on": FieldSpec("str", max_length=10),
            "confounders_note": FieldSpec("str", max_length=1000),
        },
        store="improvement",
        core_method="ImprovementStore.finish_experiment",
    ),
    "improvement.experiment.evaluate": OperationSpec(
        kind="improvement.experiment.evaluate",
        risk="low",
        fields={
            "experiment_id": FieldSpec("str", required=True, max_length=64),
        },
        store="improvement",
        core_method="ImprovementStore.evaluate_experiment",
    ),
    "improvement.plan.apply": OperationSpec(
        kind="improvement.plan.apply",
        risk="low",
        fields={
            "adjustment_id": FieldSpec("str", required=True, max_length=64),
            "today": FieldSpec("str", max_length=10),
        },
        store="improvement",
        core_method="adaptive_planning.apply_plan_adjustment",
    ),
    "improvement.plan.reject": OperationSpec(
        kind="improvement.plan.reject",
        risk="low",
        fields={
            "adjustment_id": FieldSpec("str", required=True, max_length=64),
            "note": FieldSpec("str", max_length=2000),
        },
        store="improvement",
        core_method="adaptive_planning.reject_plan_adjustment",
    ),
    "self_improve.accept": OperationSpec(
        kind="self_improve.accept",
        risk="low",
        fields={
            "run_id": FieldSpec("str", required=True, max_length=120),
            "proposal_id": FieldSpec("str", required=True, max_length=120),
            "proposal_hash": FieldSpec("str", required=True, max_length=64),
        },
        store="self_improvement",
        core_method="self_improvement.apply_self_improvement_operation",
    ),
    "self_improve.reject": OperationSpec(
        kind="self_improve.reject",
        risk="low",
        fields={
            "run_id": FieldSpec("str", required=True, max_length=120),
            "proposal_id": FieldSpec("str", required=True, max_length=120),
            "proposal_hash": FieldSpec("str", required=True, max_length=64),
        },
        store="self_improvement",
        core_method="self_improvement.apply_self_improvement_operation",
    ),
}


HIGH_RISK_OPERATIONS: dict[str, OperationSpec] = {
    "dev.autonomous.deliver": OperationSpec(
        kind="dev.autonomous.deliver",
        risk="high",
        fields={
            "report_id": FieldSpec("str", required=True, max_length=120),
            "repo": FieldSpec("str", required=True, max_length=500),
            "worktree": FieldSpec("str", required=True, max_length=500),
            "branch": FieldSpec("str", required=True, max_length=200),
            "base": FieldSpec("str", required=True, max_length=100),
            "title": FieldSpec("str", required=True, max_length=200),
            "pr_body": FieldSpec("str", max_length=20000),
            "files": FieldSpec("str", max_length=8000),
            "merge_allowed": FieldSpec("bool"),
            "tests_passed": FieldSpec("int", minimum=0, maximum=100000),
            "tests_failed": FieldSpec("int", minimum=0, maximum=100000),
            "review_decision": FieldSpec("str", max_length=40),
            "model": FieldSpec("str", max_length=100),
        },
        store="dev",
        core_method="autonomous_development.deliver",
        requires_reauth=True,
    ),
    "self_improve.additional_approve": OperationSpec(
        kind="self_improve.additional_approve",
        risk="high",
        fields={
            "run_id": FieldSpec("str", required=True, max_length=120),
            "proposal_id": FieldSpec("str", required=True, max_length=120),
            "proposal_hash": FieldSpec("str", required=True, max_length=64),
        },
        store="self_improvement",
        core_method="self_improvement.apply_self_improvement_operation",
        requires_reauth=True,
    ),
    "self_improve.fix_execute": OperationSpec(
        kind="self_improve.fix_execute",
        risk="high",
        fields={
            "run_id": FieldSpec("str", required=True, max_length=120),
            "proposal_id": FieldSpec("str", required=True, max_length=120),
            "proposal_hash": FieldSpec("str", required=True, max_length=64),
        },
        store="self_improvement",
        core_method="self_improvement_fix.execute_approved_fix",
        requires_reauth=True,
    ),
    "university.move": OperationSpec(
        kind="university.move",
        risk="high",
        fields={
            "plan_hash": FieldSpec("str", required=True, max_length=64),
        },
        store="university",
        core_method="services.university_move.execute_moves",
        requires_reauth=True,
    ),
}
STORE_TABLES["dev"] = ()
STORE_TABLES["self_improvement"] = ()
STORE_TABLES["university"] = ()


def available_operations() -> dict[str, OperationSpec]:
    return dict(WRITE_OPERATIONS) if WRITES_ENABLED else {}


def get_operation(kind: str) -> OperationSpec:
    spec = WRITE_OPERATIONS.get(kind) or HIGH_RISK_OPERATIONS.get(kind)
    if spec is None:
        raise UnknownOperationError(f"未登録の操作です: {kind}")
    return spec


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_payload(payload: dict) -> str:
    return _sha256(_canonical(payload))


def hash_token(token: str) -> str:
    return _sha256(token)


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def confirm_phrase() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def _coerce(name: str, value: Any, spec: FieldSpec) -> Any:
    if spec.type == "str":
        if not isinstance(value, str):
            raise WriteValidationError(f"{name} は文字列で指定してください")
        result = value.strip()
        if spec.required and not result:
            raise WriteValidationError(f"{name} は必須です")
        if spec.max_length is not None and len(result) > spec.max_length:
            raise WriteValidationError(f"{name} が長すぎます")
        if name.endswith("_on") or name.endswith("_at") or name.endswith("_date"):
            try:
                date.fromisoformat(result)
            except ValueError as exc:
                raise WriteValidationError(f"{name} の日付形式が不正です") from exc
        if spec.enum is not None and result not in spec.enum:
            raise WriteValidationError(f"{name} の値が不正です")
        return result
    if spec.type == "int":
        if isinstance(value, bool):
            raise WriteValidationError(f"{name} は整数で指定してください")
        try:
            result = int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise WriteValidationError(f"{name} は整数で指定してください") from exc
    elif spec.type == "float":
        if isinstance(value, bool):
            raise WriteValidationError(f"{name} は数値で指定してください")
        try:
            result = float(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise WriteValidationError(f"{name} は数値で指定してください") from exc
    elif spec.type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("1", "true", "on", "yes"):
            return True
        if isinstance(value, str) and value.strip().lower() in ("0", "false", "off", "no"):
            return False
        raise WriteValidationError(f"{name} は真偽値で指定してください")
    else:
        raise WriteValidationError(f"{name} の型定義が不正です")
    if spec.minimum is not None and result < spec.minimum:
        raise WriteValidationError(f"{name} が小さすぎます")
    if spec.maximum is not None and result > spec.maximum:
        raise WriteValidationError(f"{name} が大きすぎます")
    return result


def normalize_payload(kind: str, raw: dict) -> dict:
    spec = get_operation(kind)
    if not isinstance(raw, dict):
        raise WriteValidationError("payload は辞書で指定してください")
    if "items" in raw:
        raise WriteValidationError("一括操作は未対応です")
    unknown = set(raw) - set(spec.fields)
    if unknown:
        raise WriteValidationError(f"許可されていない項目です: {', '.join(sorted(unknown))}")
    normalized: dict[str, Any] = {}
    for name, field_spec in spec.fields.items():
        if name not in raw:
            if field_spec.required:
                raise WriteValidationError(f"{name} は必須です")
            continue
        normalized[name] = _coerce(name, raw[name], field_spec)
    return normalized


def target_snapshot(settings: Settings, store: str) -> str:
    tables = STORE_TABLES.get(store)
    if tables is None:
        raise UnknownOperationError(f"未登録の対象ストアです: {store}")
    path = settings.data_root / f"{store}.db"
    snapshot: dict[str, Any] = {"store": store, "tables": {}}
    if not path.exists():
        snapshot["missing"] = True
        return hash_payload(snapshot)
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        for table in tables:
            rows = connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            snapshot["tables"][table] = [dict(row) for row in rows]
    finally:
        connection.close()
    return hash_payload(snapshot)


def ensure_auth_token(path: str | Path) -> str:
    token_path = Path(path).expanduser()
    token_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not token_path.exists():
        token = new_token()
        handle = token_path.open("x", encoding="utf-8")
        try:
            token_path.chmod(0o600)
            handle.write(token + "\n")
        finally:
            handle.close()
        return token
    token_path.chmod(0o600)
    return token_path.read_text(encoding="utf-8").strip()


def verify_auth_token(path: str | Path, provided: str) -> bool:
    try:
        expected = Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(expected) and _same(expected, provided)


def session_cookie_header(
    session_id: str,
    *,
    secure: bool = False,
    max_age: int = SESSION_COOKIE_MAX_AGE_SECONDS,
) -> str:
    parts = [
        f"{SESSION_COOKIE}={session_id}",
        SESSION_COOKIE_ATTRS,
        f"Max-Age={max_age}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def allowed_origins(host: str, port: int) -> tuple[str, ...]:
    if host not in LOOPBACK_HOSTS:
        return ()
    authority = f"[{host}]" if ":" in host else host
    return (f"http://{authority}:{port}",)


def check_write_request(
    headers: dict[str, str],
    *,
    host: str,
    port: int,
    csrf_hash: str,
    csrf_token: str,
    body_bytes: int,
) -> str | None:
    header_host = headers.get("Host", "")
    authority = f"[{host}]" if ":" in host else host
    if header_host not in (authority, f"{authority}:{port}"):
        return "invalid_host"
    origin = headers.get("Origin")
    if origin not in allowed_origins(host, port):
        return "invalid_origin"
    fetch_site = headers.get("Sec-Fetch-Site")
    if fetch_site is not None and fetch_site != "same-origin":
        return "invalid_fetch_site"
    if headers.get("Content-Type", "").split(";")[0].strip() not in ALLOWED_CONTENT_TYPES:
        return "invalid_content_type"
    if body_bytes > MAX_BODY_BYTES:
        return "body_too_large"
    if not _same(csrf_hash, hash_token(csrf_token)):
        return "invalid_csrf"
    return None


@dataclass
class Operation:
    id: str
    kind: str
    risk: str
    status: str
    session_hash: str
    payload: dict
    payload_hash: str
    preview: dict | None
    preview_target_hash: str | None
    previewed_at: str | None
    preview_expires_at: str | None
    preview_version: int
    target_store: str | None
    target_record_ids: list[str]
    result: dict | None
    error: str | None
    created_at: str
    expires_at: str
    approved_at: str | None
    executed_at: str | None
    finished_at: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Operation:
        return cls(
            id=row["id"],
            kind=row["kind"],
            risk=row["risk"],
            status=row["status"],
            session_hash=row["session_hash"],
            payload=json.loads(row["payload_json"]),
            payload_hash=row["payload_hash"],
            preview=json.loads(row["preview_json"]) if row["preview_json"] else None,
            preview_target_hash=row["preview_target_hash"],
            previewed_at=row["previewed_at"],
            preview_expires_at=row["preview_expires_at"],
            preview_version=row["preview_version"],
            target_store=row["target_store"],
            target_record_ids=json.loads(row["target_record_ids"] or "[]"),
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            error=row["error"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            approved_at=row["approved_at"],
            executed_at=row["executed_at"],
            finished_at=row["finished_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "risk": self.risk,
            "status": self.status,
            "payload": self.payload,
            "payload_hash": self.payload_hash,
            "preview": self.preview,
            "preview_target_hash": self.preview_target_hash,
            "previewed_at": self.previewed_at,
            "preview_expires_at": self.preview_expires_at,
            "preview_version": self.preview_version,
            "target_store": self.target_store,
            "target_record_ids": self.target_record_ids,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "approved_at": self.approved_at,
            "executed_at": self.executed_at,
            "finished_at": self.finished_at,
        }


class GuiWriteStore:
    def __init__(self, database: str | Path, *, retention_days: int = AUDIT_RETENTION_DAYS):
        self.database = Path(database).expanduser()
        self.retention_days = retention_days
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database.parent.chmod(0o700)
        with self._connection() as connection:
            connection.executescript(SCHEMA)
        self._harden()
        self.recover_executing()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.database), timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        self._harden()
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _harden(self) -> None:
        for path in (self.database, Path(f"{self.database}-wal"), Path(f"{self.database}-shm")):
            if path.exists():
                path.chmod(0o600)

    def _append_event(
        self,
        connection: sqlite3.Connection,
        operation_id: str,
        event: str,
        detail: dict | None = None,
        request_id: str | None = None,
    ) -> str:
        last = connection.execute(
            "SELECT event_hash FROM gui_operation_events ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        previous = last["event_hash"] if last else GENESIS_HASH
        anchor = connection.execute("SELECT prev_hash FROM gui_audit_anchor WHERE id = 1").fetchone()
        if anchor is not None and previous == GENESIS_HASH:
            previous = anchor["prev_hash"]
        created_at = _iso(_utcnow())
        detail_json = _canonical(detail or {})
        digest = _sha256(_canonical([previous, operation_id, event, request_id or "", detail_json, created_at]))
        connection.execute(
            """
            INSERT INTO gui_operation_events
                (id, operation_id, event, request_id, detail_json, prev_hash, event_hash, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uuid.uuid4().hex,
                operation_id,
                event,
                request_id,
                detail_json,
                previous,
                digest,
                created_at,
            ),
        )
        return digest

    def _get_row(
        self, connection: sqlite3.Connection, operation_id: str, session_hash: str | None = None
    ) -> sqlite3.Row | None:
        if session_hash is None:
            return connection.execute(
                "SELECT * FROM gui_operations WHERE id = ?", (operation_id,)
            ).fetchone()
        return connection.execute(
            "SELECT * FROM gui_operations WHERE id = ? AND session_hash = ?",
            (operation_id, session_hash),
        ).fetchone()

    def create_idempotent(
        self,
        kind: str,
        raw_payload: dict,
        session_hash: str,
        idempotency_key: str,
        *,
        request_id: str | None = None,
    ) -> tuple[Operation, bool]:
        if not idempotency_key or len(idempotency_key) > 200:
            raise WriteValidationError("idempotency_key が不正です")
        spec = get_operation(kind)
        payload = normalize_payload(kind, raw_payload)
        digest = hash_payload(payload)
        now = _iso(_utcnow())
        with self._connection() as connection:
            existing = connection.execute(
                "SELECT operation_id FROM gui_idempotency "
                "WHERE session_hash = ? AND idempotency_key = ?",
                (session_hash, idempotency_key),
            ).fetchone()
            if existing:
                row = self._get_row(connection, existing["operation_id"], session_hash)
                if row is None:
                    raise InvalidStateError("操作が見つかりません")
                return Operation.from_row(row), False
            operation_id = uuid.uuid4().hex
            connection.execute(
                """
                INSERT INTO gui_operations
                    (id, kind, risk, status, session_hash, payload_json, payload_hash,
                     target_store, created_at, expires_at, preview_version)
                VALUES (?, ?, ?, 'DRAFT', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    operation_id,
                    kind,
                    spec.risk,
                    session_hash,
                    _canonical(payload),
                    digest,
                    spec.store,
                    now,
                    _iso(_utcnow() + timedelta(minutes=PREVIEW_TTL_MINUTES)),
                    PREVIEW_VERSION,
                ),
            )
            reserved = connection.execute(
                "INSERT OR IGNORE INTO gui_idempotency "
                "(session_hash, idempotency_key, operation_id, created_at) VALUES (?, ?, ?, ?)",
                (session_hash, idempotency_key, operation_id, now),
            )
            if reserved.rowcount == 0:
                connection.execute("DELETE FROM gui_operations WHERE id = ?", (operation_id,))
                winner = connection.execute(
                    "SELECT operation_id FROM gui_idempotency "
                    "WHERE session_hash = ? AND idempotency_key = ?",
                    (session_hash, idempotency_key),
                ).fetchone()
                row = self._get_row(connection, winner["operation_id"], session_hash)
                if row is None:
                    raise InvalidStateError("操作が見つかりません")
                return Operation.from_row(row), False
            self._append_event(
                connection,
                operation_id,
                "operation.created",
                {"kind": kind, "risk": spec.risk, "store": spec.store, "idempotency": True},
                request_id,
            )
        operation = self.get(operation_id, session_hash)
        assert operation is not None
        return operation, True

    def get(self, operation_id: str, session_hash: str | None = None) -> Operation | None:
        with self._connection() as connection:
            row = self._get_row(connection, operation_id, session_hash)
        return Operation.from_row(row) if row else None

    def list_operations(self, session_hash: str, limit: int = 50) -> list[Operation]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM gui_operations WHERE session_hash = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (session_hash, limit),
            ).fetchall()
        return [Operation.from_row(row) for row in rows]

    def list_all(self, limit: int = 100) -> list[Operation]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM gui_operations ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [Operation.from_row(row) for row in rows]

    def create_operation(
        self,
        kind: str,
        raw_payload: dict,
        session_hash: str,
        *,
        request_id: str | None = None,
    ) -> Operation:
        spec = get_operation(kind)
        payload = normalize_payload(kind, raw_payload)
        digest = hash_payload(payload)
        now = _utcnow()
        operation_id = uuid.uuid4().hex
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO gui_operations
                    (id, kind, risk, status, session_hash, payload_json, payload_hash,
                     target_store, created_at, expires_at, preview_version)
                VALUES (?, ?, ?, 'DRAFT', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    operation_id,
                    kind,
                    spec.risk,
                    session_hash,
                    _canonical(payload),
                    digest,
                    spec.store,
                    _iso(now),
                    _iso(now + timedelta(minutes=PREVIEW_TTL_MINUTES)),
                    PREVIEW_VERSION,
                ),
            )
            self._append_event(
                connection,
                operation_id,
                "operation.created",
                {"kind": kind, "risk": spec.risk, "store": spec.store},
                request_id,
            )
        operation = self.get(operation_id, session_hash)
        assert operation is not None
        return operation

    def save_preview(
        self,
        operation_id: str,
        session_hash: str,
        payload_hash: str,
        preview: dict,
        preview_target_hash: str,
        *,
        request_id: str | None = None,
    ) -> Operation:
        now = _utcnow()
        with self._connection() as connection:
            row = self._get_row(connection, operation_id, session_hash)
            if row is None:
                raise InvalidStateError("操作が見つかりません")
            if row["status"] not in ("DRAFT", "PREVIEW_STALE"):
                raise InvalidStateError(f"{row['status']} からプレビューへ遷移できません")
            if not _same(row["payload_hash"], payload_hash):
                raise InvalidStateError("payload が変更されています")
            if _parse(row["expires_at"]) <= now:
                raise InvalidStateError("操作の有効期限が切れています")
            cursor = connection.execute(
                """
                UPDATE gui_operations
                SET status = 'PREVIEWED', preview_json = ?, preview_target_hash = ?,
                    previewed_at = ?, preview_expires_at = ?, preview_version = ?,
                    target_record_ids = ?
                WHERE id = ? AND session_hash = ?
                """,
                (
                    _canonical(preview),
                    preview_target_hash,
                    _iso(now),
                    _iso(now + timedelta(minutes=PREVIEW_TTL_MINUTES)),
                    PREVIEW_VERSION,
                    _canonical(preview.get("target_record_ids", [])),
                    operation_id,
                    session_hash,
                ),
            )
            if cursor.rowcount != 1:
                raise InvalidStateError("プレビューが競合しました")
            self._append_event(
                connection,
                operation_id,
                "preview.saved",
                {"target_hash": preview_target_hash, "version": PREVIEW_VERSION},
                request_id,
            )
        operation = self.get(operation_id, session_hash)
        assert operation is not None
        return operation

    def mark_stale(
        self, operation_id: str, session_hash: str, *, request_id: str | None = None
    ) -> Operation:
        with self._connection() as connection:
            row = self._get_row(connection, operation_id, session_hash)
            if row is None:
                raise InvalidStateError("操作が見つかりません")
            if row["status"] != "PREVIEWED":
                raise InvalidStateError(f"{row['status']} から PREVIEW_STALE へ遷移できません")
            connection.execute(
                "UPDATE gui_operations SET status = 'PREVIEW_STALE' WHERE id = ? AND session_hash = ?",
                (operation_id, session_hash),
            )
            self._append_event(connection, operation_id, "preview.stale", {}, request_id)
        operation = self.get(operation_id, session_hash)
        assert operation is not None
        return operation

    def check_target(self, operation_id: str, session_hash: str, current_target_hash: str) -> bool:
        operation = self.get(operation_id, session_hash)
        if operation is None:
            raise InvalidStateError("操作が見つかりません")
        if operation.preview_target_hash is None:
            raise InvalidStateError("プレビューが保存されていません")
        return _same(operation.preview_target_hash, current_target_hash)

    def set_confirm_phrase(self, operation_id: str, session_hash: str) -> str:
        phrase = confirm_phrase()
        with self._connection() as connection:
            row = self._get_row(connection, operation_id, session_hash)
            if row is None:
                raise InvalidStateError("操作が見つかりません")
            if get_operation(row["kind"]).risk != "high":
                raise InvalidStateError("Highリスク操作のみ確認フレーズを設定できます")
            connection.execute(
                "UPDATE gui_operations SET confirm_phrase_hash = ? WHERE id = ? AND session_hash = ?",
                (_sha256(phrase), operation_id, session_hash),
            )
        return phrase

    def approve(
        self,
        operation_id: str,
        session_hash: str,
        payload_hash: str,
        *,
        approval_token: str | None = None,
        confirm_phrase_value: str | None = None,
        reauthenticated: bool = False,
        request_id: str | None = None,
    ) -> tuple[Operation, str]:
        now = _utcnow()
        with self._connection() as connection:
            row = self._get_row(connection, operation_id, session_hash)
            if row is None:
                raise InvalidStateError("操作が見つかりません")
            if row["status"] != "PREVIEWED":
                raise InvalidStateError(f"{row['status']} は承認できません")
            if not _same(row["payload_hash"], payload_hash):
                raise InvalidStateError("payload が変更されています")
            if not _same(row["payload_hash"], hash_payload(json.loads(row["payload_json"]))):
                raise InvalidStateError("payload が改ざんされています")
            if row["preview_expires_at"] is None or _parse(row["preview_expires_at"]) <= now:
                raise InvalidStateError("プレビューの有効期限が切れています")
            spec = get_operation(row["kind"])
            if spec.risk == "high":
                if not reauthenticated or row["confirm_phrase_hash"] is None:
                    raise AuthenticationError("Highリスク操作は再認証が必要です")
                if not _same(row["confirm_phrase_hash"], _sha256(confirm_phrase_value or "")):
                    raise AuthenticationError("確認フレーズが一致しません")
            if spec.requires_reauth and not reauthenticated:
                raise AuthenticationError("再認証が必要です")
            token = approval_token or new_token()
            token_hash = hash_token(token)
            expires_at = _iso(now + timedelta(minutes=APPROVAL_TTL_MINUTES))
            cursor = connection.execute(
                """
                UPDATE gui_operations
                SET status = 'APPROVED', approved_at = ?, approval_token_hash = ?,
                    approval_expires_at = ?, expires_at = ?
                WHERE id = ? AND session_hash = ? AND status = 'PREVIEWED'
                """,
                (_iso(now), token_hash, expires_at, expires_at, operation_id, session_hash),
            )
            if cursor.rowcount != 1:
                raise InvalidStateError("承認が競合しました。操作を確認してください")
            self._append_event(connection, operation_id, "operation.approved", {"risk": row["risk"]}, request_id)
        operation = self.get(operation_id, session_hash)
        assert operation is not None
        return operation, token

    def claim_execution(
        self,
        operation_id: str,
        session_hash: str,
        payload_hash: str,
        approval_token: str,
    ) -> bool:
        now = _iso(_utcnow())
        token_hash = hash_token(approval_token)
        with self._connection() as connection:
            row = self._get_row(connection, operation_id, session_hash)
            if row is None or not _same(row["payload_hash"], hash_payload(json.loads(row["payload_json"]))):
                return False
            cursor = connection.execute(
                """
                UPDATE gui_operations
                SET status = 'EXECUTING', executed_at = ?, approval_used_at = ?
                WHERE id = ?
                  AND status = 'APPROVED'
                  AND approval_used_at IS NULL
                  AND approval_token_hash = ?
                  AND expires_at > ?
                  AND session_hash = ?
                  AND payload_hash = ?
                """,
                (now, now, operation_id, token_hash, now, session_hash, payload_hash),
            )
            if cursor.rowcount != 1:
                return False
            self._append_event(connection, operation_id, "execution.claimed", {})
        return True

    def finish_execution(
        self,
        operation_id: str,
        session_hash: str,
        *,
        success: bool,
        result: dict | None = None,
        error: str | None = None,
    ) -> Operation:
        with self._connection() as connection:
            row = self._get_row(connection, operation_id, session_hash)
            if row is None:
                raise InvalidStateError("操作が見つかりません")
            if row["status"] != "EXECUTING":
                raise InvalidStateError(f"{row['status']} は完了記録できません")
            status = "SUCCEEDED" if success else "FAILED"
            cursor = connection.execute(
                """
                UPDATE gui_operations
                SET status = ?, result_json = ?, error = ?, finished_at = ?
                WHERE id = ? AND session_hash = ? AND status = 'EXECUTING'
                """,
                (
                    status,
                    _canonical(result or {}),
                    None if success else (error or "実行に失敗しました"),
                    _iso(_utcnow()),
                    operation_id,
                    session_hash,
                ),
            )
            if cursor.rowcount != 1:
                raise InvalidStateError("完了記録が競合しました")
            self._append_event(
                connection,
                operation_id,
                "execution.succeeded" if success else "execution.failed",
                {"error": None if success else "execution_error"},
            )
        operation = self.get(operation_id, session_hash)
        assert operation is not None
        return operation

    def cancel(self, operation_id: str, session_hash: str, *, request_id: str | None = None) -> Operation:
        with self._connection() as connection:
            row = self._get_row(connection, operation_id, session_hash)
            if row is None:
                raise InvalidStateError("操作が見つかりません")
            if row["status"] in TERMINAL_STATUSES:
                raise InvalidStateError(f"{row['status']} はキャンセルできません")
            connection.execute(
                "UPDATE gui_operations SET status = 'CANCELLED' WHERE id = ? AND session_hash = ?",
                (operation_id, session_hash),
            )
            self._append_event(connection, operation_id, "operation.cancelled", {}, request_id)
        operation = self.get(operation_id, session_hash)
        assert operation is not None
        return operation

    def expire_due(self, *, now: datetime | None = None) -> int:
        moment = _iso(now or _utcnow())
        placeholders = ", ".join("?" for _ in TERMINAL_STATUSES)
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT id FROM gui_operations WHERE expires_at <= ? AND status NOT IN ({placeholders})",
                (moment, *TERMINAL_STATUSES),
            ).fetchall()
            for row in rows:
                connection.execute(
                    "UPDATE gui_operations SET status = 'EXPIRED' WHERE id = ?", (row["id"],)
                )
                self._append_event(connection, row["id"], "operation.expired", {})
        return len(rows)

    def recover_executing(self, *, now: datetime | None = None) -> int:
        cutoff = _iso((now or _utcnow()) - timedelta(minutes=EXECUTION_STALE_MINUTES))
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT id FROM gui_operations WHERE status = 'EXECUTING' AND executed_at < ?",
                (cutoff,),
            ).fetchall()
            for row in rows:
                connection.execute(
                    "UPDATE gui_operations SET status = 'EXECUTION_UNKNOWN' WHERE id = ?", (row["id"],)
                )
                self._append_event(connection, row["id"], "execution.unknown", {})
        return len(rows)

    def events(self, operation_id: str) -> list[dict]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM gui_operation_events WHERE operation_id = ? ORDER BY rowid",
                (operation_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def verify_audit_chain(self) -> bool:
        with self._connection() as connection:
            anchor = connection.execute("SELECT prev_hash FROM gui_audit_anchor WHERE id = 1").fetchone()
            previous = anchor["prev_hash"] if anchor else GENESIS_HASH
            rows = connection.execute("SELECT * FROM gui_operation_events ORDER BY rowid").fetchall()
            for row in rows:
                digest = _sha256(
                    _canonical(
                        [
                            previous,
                            row["operation_id"],
                            row["event"],
                            row["request_id"] or "",
                            row["detail_json"],
                            row["created_at"],
                        ]
                    )
                )
                if not _same(digest, row["event_hash"]) or not _same(previous, row["prev_hash"]):
                    return False
                previous = row["event_hash"]
        return True

    def prune_events(self, *, now: datetime | None = None) -> int:
        cutoff = _iso((now or _utcnow()) - timedelta(days=self.retention_days))
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT id, event_hash FROM gui_operation_events WHERE created_at < ? ORDER BY rowid DESC",
                (cutoff,),
            ).fetchall()
            if not rows:
                return 0
            connection.execute(
                "INSERT INTO gui_audit_anchor (id, prev_hash) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET prev_hash = excluded.prev_hash",
                (rows[0]["event_hash"],),
            )
            connection.executemany(
                "DELETE FROM gui_operation_events WHERE id = ?", [(row["id"],) for row in rows]
            )
        return len(rows)

    def create_session(self, *, now: datetime | None = None) -> tuple[str, str]:
        moment = now or _utcnow()
        session_id = new_token()
        csrf_token = new_token()
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO gui_sessions
                    (id_hash, csrf_hash, created_at, last_seen_at, expires_at, absolute_expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    hash_token(session_id),
                    hash_token(csrf_token),
                    _iso(moment),
                    _iso(moment),
                    _iso(moment + timedelta(minutes=SESSION_IDLE_MINUTES)),
                    _iso(moment + timedelta(hours=SESSION_ABSOLUTE_HOURS)),
                ),
            )
        return session_id, csrf_token

    def validate_session(self, session_id: str, *, now: datetime | None = None) -> sqlite3.Row | None:
        now_value = now or _utcnow()
        moment = _iso(now_value)
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM gui_sessions WHERE id_hash = ? AND expires_at > ? AND absolute_expires_at > ?",
                (hash_token(session_id), moment, moment),
            ).fetchone()
            if row is None:
                return None
            absolute = _parse(row["absolute_expires_at"])
            extended = min(
                now_value + timedelta(minutes=SESSION_IDLE_MINUTES),
                absolute,
            )
            connection.execute(
                "UPDATE gui_sessions SET last_seen_at = ?, expires_at = ? WHERE id_hash = ?",
                (
                    moment,
                    _iso(extended),
                    hash_token(session_id),
                ),
            )
        return row

    def rotate_csrf(self, session_id: str) -> str | None:
        token = new_token()
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE gui_sessions SET csrf_hash = ? WHERE id_hash = ?",
                (hash_token(token), hash_token(session_id)),
            )
        return token if cursor.rowcount == 1 else None

    def delete_session(self, session_id: str) -> None:
        with self._connection() as connection:
            connection.execute("DELETE FROM gui_sessions WHERE id_hash = ?", (hash_token(session_id),))

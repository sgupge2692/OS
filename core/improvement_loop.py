"""Personal Improvement Loop の改善提案管理。

行動分析の実測値から決定論的に改善提案を生成し、SQLite に保存する。
提案の採用・拒否・変更は Approval-first Write 経由でのみ行い、このモジュールには
直接の採用コマンドを置かない。外部送信・LLM は使わない。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from core.behavior_analysis import BehaviorAnalysisError, analyze_behavior
from core.focus import FocusError, FocusStore
from core.study import StudyError, StudyStore

LOCAL_TIMEZONE = ZoneInfo("Asia/Tokyo")
PROPOSAL_STATUSES = (
    "PROPOSED",
    "ACCEPTED",
    "REJECTED",
    "ACTIVE",
    "COMPLETED",
    "EVALUATED",
)
EXPECTED_DIRECTIONS = ("increase", "decrease", "maintain")
CONFIDENCE_LEVELS = ("low", "medium", "high")

SCHEMA = """
CREATE TABLE IF NOT EXISTS improvement_proposals (
    proposal_id TEXT PRIMARY KEY,
    source_key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    target_metric TEXT NOT NULL,
    baseline REAL,
    proposed_change TEXT NOT NULL,
    expected_direction TEXT NOT NULL
        CHECK (expected_direction IN ('increase', 'decrease', 'maintain')),
    evidence_json TEXT NOT NULL,
    confidence TEXT NOT NULL CHECK (confidence IN ('low', 'medium', 'high')),
    status TEXT NOT NULL CHECK (status IN (
        'PROPOSED', 'ACCEPTED', 'REJECTED', 'ACTIVE', 'COMPLETED', 'EVALUATED'
    )),
    decision_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    accepted_at TEXT,
    rejected_at TEXT,
    activated_at TEXT,
    completed_at TEXT,
    evaluated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_improvement_proposals_status
    ON improvement_proposals(status);

CREATE TABLE IF NOT EXISTS improvement_experiments (
    experiment_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL REFERENCES improvement_proposals(proposal_id),
    title TEXT NOT NULL,
    variant_a TEXT NOT NULL,
    variant_b TEXT NOT NULL,
    duration_days INTEGER NOT NULL CHECK (duration_days BETWEEN 1 AND 90),
    started_on TEXT NOT NULL,
    ends_on TEXT NOT NULL,
    ended_on TEXT,
    status TEXT NOT NULL CHECK (status IN ('RUNNING', 'COMPLETED', 'EVALUATED')),
    baseline_json TEXT NOT NULL,
    confounders_json TEXT NOT NULL,
    result_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_improvement_experiments_proposal
    ON improvement_experiments(proposal_id);
CREATE INDEX IF NOT EXISTS idx_improvement_experiments_status
    ON improvement_experiments(status);

CREATE TABLE IF NOT EXISTS plan_adjustments (
    adjustment_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES improvement_experiments(experiment_id),
    proposal_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    adjustment_type TEXT NOT NULL CHECK (adjustment_type IN ('daily_minutes')),
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PROPOSED', 'APPLIED', 'REJECTED')),
    decision_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    applied_at TEXT,
    rejected_at TEXT,
    UNIQUE(experiment_id, plan_id, adjustment_type)
);
CREATE INDEX IF NOT EXISTS idx_plan_adjustments_status
    ON plan_adjustments(status);
"""

EXPERIMENT_STATUSES = ("RUNNING", "COMPLETED", "EVALUATED")
MIN_EXPERIMENT_SAMPLES = 3
COMPARISON_METRICS = (
    "focus_minutes",
    "interruptions_per_session",
    "study_pages",
    "plan_achievement_pct",
    "plan_vs_actual_ratio",
    "focus_completion_rate",
    "subjective_focus",
    "fatigue",
)


class ImprovementError(Exception):
    """改善提案の検証・保存の失敗。"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _clean(value: str | None) -> str:
    return str(value or "").strip()


def _required(value: str | None, name: str, max_length: int = 1000) -> str:
    text = _clean(value)
    if not text:
        raise ImprovementError(f"{name} は必須です")
    if len(text) > max_length:
        raise ImprovementError(f"{name} は {max_length} 文字以内にしてください")
    return text


def _today(value: str | date | None) -> date:
    if value is None:
        return datetime.now(LOCAL_TIMEZONE).date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ImprovementError("today は YYYY-MM-DD で指定してください") from exc


def _json_dict(value: str | None) -> dict:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _safe_mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _window_metrics(data_root: Path, start: date, end: date) -> dict:
    """指定期間（両端含む）の実測値と交絡要因を読み取り専用で集計する。"""
    start_s = start.isoformat()
    end_s = end.isoformat()
    metrics: dict[str, float | None] = {
        "focus_minutes": None,
        "interruptions_per_session": None,
        "study_pages": None,
        "plan_achievement_pct": None,
        "plan_vs_actual_ratio": None,
        "focus_completion_rate": None,
        "subjective_focus": None,
        "fatigue": None,
    }
    sample = {"focus_sessions": 0, "study_sessions": 0}
    confounders: dict = {
        "courses": [],
        "avg_sleep_hours": None,
        "avg_fatigue": None,
        "high_fatigue_days": 0,
        "focus_weekdays": [],
        "study_weekdays": [],
    }
    warnings: list[str] = []

    try:
        focus = FocusStore(data_root / "focus.db", readonly=True)
        sessions = [
            item
            for item in focus.list_sessions(since=start, limit=100000)
            if start_s <= item.started_on <= end_s
        ]
    except (FocusError, sqlite3.Error, OSError):
        sessions = []
    ended = [item for item in sessions if item.status in ("completed", "abandoned")]
    completed = [item for item in sessions if item.status == "completed"]
    sample["focus_sessions"] = len(ended)
    if ended:
        interruptions = sum(int(item.interruption_count or 0) for item in ended)
        metrics["interruptions_per_session"] = round(interruptions / len(ended), 2)
        metrics["focus_completion_rate"] = round(len(completed) / len(ended), 2)
    if completed:
        metrics["focus_minutes"] = sum(int(item.actual_minutes or 0) for item in completed)
    ratings = [float(item.rating) for item in completed if item.rating is not None]
    if ratings:
        metrics["subjective_focus"] = _safe_mean(ratings)
    confounders["focus_weekdays"] = sorted(
        {date.fromisoformat(item.started_on).isoweekday() for item in ended}
    )
    if len(ended) < MIN_EXPERIMENT_SAMPLES:
        warnings.append("集中セッション数が少なく、傾向を判断できません")

    try:
        study = StudyStore(data_root / "study.db", readonly=True)
        study_sessions = [
            item
            for item in study.list_sessions(since=start, limit=100000)
            if start_s <= item.studied_on <= end_s
        ]
        tasks = [
            item
            for item in study.list_tasks(limit=100000)
            if start_s <= (item.plan_date or item.due_on or "") <= end_s
        ]
    except (StudyError, sqlite3.Error, OSError):
        study_sessions = []
        tasks = []
    sample["study_sessions"] = len(study_sessions)
    if study_sessions:
        metrics["study_pages"] = sum(
            max(0, int(item.end_page or 0) - int(item.start_page or 0))
            for item in study_sessions
            if item.start_page is not None and item.end_page is not None
        )
        confounders["courses"] = sorted({item.course for item in study_sessions})
        confounders["study_weekdays"] = sorted(
            {date.fromisoformat(item.studied_on).isoweekday() for item in study_sessions}
        )
    if tasks:
        active_tasks = [item for item in tasks if item.status != "cancelled"]
        if active_tasks:
            done = sum(1 for item in active_tasks if item.status == "done")
            metrics["plan_achievement_pct"] = round(done / len(active_tasks) * 100, 1)
            estimated = sum(int(item.estimated_minutes or 0) for item in active_tasks)
            if estimated > 0:
                actual = sum(int(item.minutes) for item in study_sessions)
                if actual > 0:
                    metrics["plan_vs_actual_ratio"] = round(actual / estimated, 2)
    if len(study_sessions) < MIN_EXPERIMENT_SAMPLES:
        warnings.append("学習セッション数が少なく、傾向を判断できません")

    fitness_db = data_root / "fitness.db"
    if fitness_db.exists():
        try:
            conn = sqlite3.connect(f"file:{fitness_db}?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT sleep_hours, fatigue FROM wellness_logs "
                    "WHERE logged_on >= ? AND logged_on <= ?",
                    (start_s, end_s),
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            rows = []
        sleeps = [float(row["sleep_hours"]) for row in rows if row["sleep_hours"] is not None]
        fatigues = [float(row["fatigue"]) for row in rows if row["fatigue"] is not None]
        if sleeps:
            confounders["avg_sleep_hours"] = _safe_mean(sleeps)
        if fatigues:
            metrics["fatigue"] = _safe_mean(fatigues)
            confounders["avg_fatigue"] = metrics["fatigue"]
        confounders["high_fatigue_days"] = sum(1 for value in fatigues if value >= 7)

    return {
        "period": {"start": start_s, "end": end_s},
        "metrics": metrics,
        "sample": sample,
        "confounders": confounders,
        "warnings": warnings,
    }


def _compare_windows(
    baseline: dict,
    current: dict,
    *,
    target_metric: str,
    expected_direction: str,
    note: str | None = None,
) -> dict:
    base_metrics = baseline.get("metrics") or {}
    cur_metrics = current.get("metrics") or {}
    comparison: dict[str, dict] = {}
    for metric in COMPARISON_METRICS:
        base_value = base_metrics.get(metric)
        cur_value = cur_metrics.get(metric)
        if base_value is None or cur_value is None:
            comparison[metric] = {
                "baseline": base_value,
                "current": cur_value,
                "delta": None,
                "status": "insufficient",
            }
            continue
        delta = round(float(cur_value) - float(base_value), 2)
        comparison[metric] = {
            "baseline": base_value,
            "current": cur_value,
            "delta": delta,
            "status": "ok",
        }

    base_sample = baseline.get("sample") or {}
    cur_sample = current.get("sample") or {}
    enough = all(
        int(sample.get("focus_sessions") or 0) >= MIN_EXPERIMENT_SAMPLES
        or int(sample.get("study_sessions") or 0) >= MIN_EXPERIMENT_SAMPLES
        for sample in (base_sample, cur_sample)
    )
    effect = "unknown"
    reason = "開始前または実施期間中のデータが不足しているため効果を判断できません"
    if enough and target_metric in comparison and comparison[target_metric]["status"] == "ok":
        delta = float(comparison[target_metric]["delta"])
        base_value = float(comparison[target_metric]["baseline"])
        if abs(delta) < 1e-9:
            effect = "no_clear_change"
            reason = "対象指標に明確な変化は見られませんでした"
        elif expected_direction == "maintain":
            tolerance = max(abs(base_value) * 0.1, 1e-9)
            effect = "consistent_with_expectation" if abs(delta) <= tolerance else "not_consistent"
            reason = "変化が基準値の±10%以内かどうかで判定しました"
        elif expected_direction == "increase":
            effect = "consistent_with_expectation" if delta > 0 else "not_consistent"
            reason = "対象指標の増減が期待方向と一致するかで判定しました"
        elif expected_direction == "decrease":
            effect = "consistent_with_expectation" if delta < 0 else "not_consistent"
            reason = "対象指標の増減が期待方向と一致するかで判定しました"
    elif enough:
        reason = "対象指標のデータが不足しているため効果を判断できません"

    total_sessions = min(
        int(base_sample.get("focus_sessions") or 0)
        + int(base_sample.get("study_sessions") or 0),
        int(cur_sample.get("focus_sessions") or 0) + int(cur_sample.get("study_sessions") or 0),
    )
    confidence = "low" if total_sessions < 7 else "medium"
    return {
        "target_metric": target_metric,
        "expected_direction": expected_direction,
        "effect": effect,
        "effect_unknown": effect == "unknown",
        "reason": reason,
        "causality_claimed": False,
        "confidence": confidence,
        "sample": {"baseline": base_sample, "current": cur_sample},
        "comparison": comparison,
        "confounders": {
            "baseline": baseline.get("confounders") or {},
            "current": current.get("confounders") or {},
            "user_note": note,
            "automatic_factors": ["科目", "睡眠時間", "疲労度", "曜日", "ログ記録の有無"],
        },
        "limitations": [
            "短期間の自然な記録の比較であり、因果関係を証明しません",
            "睡眠・疲労・科目・生活イベントなど未記録の交絡要因があります",
            "自己申告の主観的集中度を含みます",
        ],
        "warnings": list(baseline.get("warnings") or []) + list(current.get("warnings") or []),
    }


class ImprovementStore:
    def __init__(self, database: str | Path, *, readonly: bool = False):
        self.database = Path(database).expanduser()
        self.readonly = readonly
        if readonly:
            if not self.database.exists():
                raise ImprovementError("改善DBがありません（improvement.db）")
            return
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        if self.readonly:
            conn = sqlite3.connect(
                f"file:{self.database}?mode=ro", uri=True, timeout=5
            )
        else:
            conn = sqlite3.connect(self.database, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if self.readonly:
            conn.execute("PRAGMA query_only = ON")
        return conn

    @contextmanager
    def _connection(self):
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _ensure_writable(self) -> None:
        if self.readonly:
            raise ImprovementError("読み取り専用モードでは変更できません")

    def create_proposal(
        self,
        *,
        title: str,
        description: str,
        target_metric: str,
        baseline: float | int | None,
        proposed_change: str,
        expected_direction: str,
        evidence: list[str],
        confidence: str = "low",
        source_key: str | None = None,
    ) -> tuple[dict, bool]:
        self._ensure_writable()
        title_value = _required(title, "title", 200)
        description_value = _clean(description)
        metric_value = _required(target_metric, "target_metric", 100)
        change_value = _required(proposed_change, "proposed_change", 1000)
        if expected_direction not in EXPECTED_DIRECTIONS:
            raise ImprovementError(
                f"expected_direction は {', '.join(EXPECTED_DIRECTIONS)} のいずれかです"
            )
        if confidence not in CONFIDENCE_LEVELS:
            raise ImprovementError(
                f"confidence は {', '.join(CONFIDENCE_LEVELS)} のいずれかです"
            )
        evidence_items = [str(item).strip() for item in evidence if str(item).strip()]
        if not evidence_items:
            raise ImprovementError("提案には実測根拠（evidence）が必須です")
        key = source_key or hashlib.sha256(
            f"{metric_value}|{title_value}|{change_value}".encode()
        ).hexdigest()[:16]
        with self._connection() as conn:
            existing = conn.execute(
                "SELECT * FROM improvement_proposals WHERE source_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                return self._row_dict(existing), False
            proposal_id = f"imp-{uuid.uuid4().hex[:12]}"
            now = _now()
            conn.execute(
                """
                INSERT INTO improvement_proposals (
                    proposal_id, source_key, title, description, target_metric, baseline,
                    proposed_change, expected_direction, evidence_json, confidence,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PROPOSED', ?, ?)
                """,
                (
                    proposal_id,
                    key,
                    title_value,
                    description_value,
                    metric_value,
                    baseline,
                    change_value,
                    expected_direction,
                    json.dumps(evidence_items, ensure_ascii=False),
                    confidence,
                    now,
                    now,
                ),
            )
        proposal = self.get(proposal_id)
        assert proposal is not None
        return proposal, True

    def _row_dict(self, row: sqlite3.Row) -> dict:
        data = dict(row)
        data["evidence"] = json.loads(data.pop("evidence_json") or "[]")
        return data

    def get(self, proposal_id: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM improvement_proposals WHERE proposal_id = ?",
                (proposal_id,),
            ).fetchone()
        return self._row_dict(row) if row is not None else None

    def list_proposals(self, *, status: str | None = None) -> list[dict]:
        query = "SELECT * FROM improvement_proposals"
        params: list[object] = []
        if status is not None:
            if status not in PROPOSAL_STATUSES:
                raise ImprovementError(
                    f"status は {', '.join(PROPOSAL_STATUSES)} のいずれかです"
                )
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC, proposal_id"
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_dict(row) for row in rows]

    def _transition(
        self,
        proposal_id: str,
        allowed_from: tuple[str, ...],
        to_status: str,
        *,
        timestamp_field: str | None = None,
        note: str | None = None,
    ) -> dict:
        self._ensure_writable()
        proposal = self.get(proposal_id)
        if proposal is None:
            raise ImprovementError(f"提案が見つかりません: {proposal_id}")
        if proposal["status"] not in allowed_from:
            raise ImprovementError(
                f"{proposal_id} は {proposal['status']} のため {to_status} に変更できません"
            )
        now = _now()
        updates = ["status = ?", "updated_at = ?"]
        params: list[object] = [to_status, now]
        if timestamp_field:
            updates.append(f"{timestamp_field} = ?")
            params.append(now)
        if note is not None:
            updates.append("decision_note = ?")
            params.append(_clean(note))
        params.append(proposal_id)
        with self._connection() as conn:
            conn.execute(
                f"UPDATE improvement_proposals SET {', '.join(updates)} WHERE proposal_id = ?",
                params,
            )
        updated = self.get(proposal_id)
        assert updated is not None
        return updated

    def accept(self, proposal_id: str, *, note: str | None = None) -> dict:
        return self._transition(
            proposal_id, ("PROPOSED",), "ACCEPTED", timestamp_field="accepted_at", note=note
        )

    def reject(self, proposal_id: str, *, note: str | None = None) -> dict:
        return self._transition(
            proposal_id, ("PROPOSED",), "REJECTED", timestamp_field="rejected_at", note=note
        )

    def update(
        self,
        proposal_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        target_metric: str | None = None,
        baseline: float | int | None = None,
        proposed_change: str | None = None,
        expected_direction: str | None = None,
        note: str | None = None,
    ) -> dict:
        self._ensure_writable()
        proposal = self.get(proposal_id)
        if proposal is None:
            raise ImprovementError(f"提案が見つかりません: {proposal_id}")
        if proposal["status"] not in ("PROPOSED", "ACCEPTED"):
            raise ImprovementError(
                f"{proposal_id} は {proposal['status']} のため変更できません"
            )
        updates: list[str] = []
        params: list[object] = []
        if title is not None:
            updates.append("title = ?")
            params.append(_required(title, "title", 200))
        if description is not None:
            if len(_clean(description)) > 2000:
                raise ImprovementError("description は 2000 文字以内にしてください")
            updates.append("description = ?")
            params.append(_clean(description))
        if target_metric is not None:
            updates.append("target_metric = ?")
            params.append(_required(target_metric, "target_metric", 100))
        if baseline is not None:
            updates.append("baseline = ?")
            params.append(baseline)
        if proposed_change is not None:
            updates.append("proposed_change = ?")
            params.append(_required(proposed_change, "proposed_change", 1000))
        if expected_direction is not None:
            if expected_direction not in EXPECTED_DIRECTIONS:
                raise ImprovementError(
                    f"expected_direction は {', '.join(EXPECTED_DIRECTIONS)} のいずれかです"
                )
            updates.append("expected_direction = ?")
            params.append(expected_direction)
        if note is not None:
            updates.append("decision_note = ?")
            params.append(_clean(note))
        if not updates:
            raise ImprovementError("変更する項目を1つ以上指定してください")
        updates.append("updated_at = ?")
        params.append(_now())
        params.append(proposal_id)
        with self._connection() as conn:
            conn.execute(
                f"UPDATE improvement_proposals SET {', '.join(updates)} WHERE proposal_id = ?",
                params,
            )
        updated = self.get(proposal_id)
        assert updated is not None
        return updated

    def activate(self, proposal_id: str) -> dict:
        return self._transition(
            proposal_id, ("ACCEPTED",), "ACTIVE", timestamp_field="activated_at"
        )

    def complete(self, proposal_id: str) -> dict:
        return self._transition(
            proposal_id, ("ACTIVE",), "COMPLETED", timestamp_field="completed_at"
        )

    def evaluate(self, proposal_id: str) -> dict:
        return self._transition(
            proposal_id, ("COMPLETED",), "EVALUATED", timestamp_field="evaluated_at"
        )

    def _experiment_from_row(self, row: sqlite3.Row) -> dict:
        item = dict(row)
        item["baseline"] = _json_dict(item.pop("baseline_json", None))
        item["confounders"] = _json_dict(item.pop("confounders_json", None))
        item["result"] = _json_dict(item.pop("result_json", None)) or None
        return item

    def start_experiment(
        self,
        proposal_id: str,
        *,
        duration_days: int | str = 14,
        started_on: str | date | None = None,
        variant_a: str | None = None,
        variant_b: str | None = None,
        confounders_note: str | None = None,
    ) -> dict:
        self._ensure_writable()
        proposal_id = _required(proposal_id, "proposal_id", 100)
        try:
            duration = int(duration_days)
        except (TypeError, ValueError) as exc:
            raise ImprovementError("duration_days は整数で指定してください") from exc
        if duration < 1 or duration > 90:
            raise ImprovementError("duration_days は 1〜90 で指定してください")
        proposal = self.get(proposal_id)
        if proposal is None:
            raise ImprovementError(f"提案が見つかりません: {proposal_id}")
        if proposal["status"] != "ACCEPTED":
            raise ImprovementError("採用済み（ACCEPTED）の提案のみ実験を開始できます")
        start_date = _today(started_on)
        ends_date = start_date + timedelta(days=duration - 1)
        variant_a_value = _clean(variant_a) or "通常の進め方"
        variant_b_value = _clean(variant_b) or _clean(proposal["proposed_change"])
        if len(variant_a_value) > 300 or len(variant_b_value) > 300:
            raise ImprovementError("比較条件は 300 文字以内にしてください")
        note = _clean(confounders_note)
        if len(note) > 1000:
            raise ImprovementError("交絡要因メモは 1000 文字以内にしてください")
        baseline_start = start_date - timedelta(days=duration)
        baseline_end = start_date - timedelta(days=1)
        baseline = _window_metrics(self.database.parent, baseline_start, baseline_end)
        confounders = {
            "user_note": note or None,
            "automatic_factors": baseline.get("confounders") or {},
        }
        experiment_id = uuid.uuid4().hex[:12]
        now = _now()
        with self._connection() as conn:
            row = conn.execute(
                "SELECT status FROM improvement_proposals WHERE proposal_id = ?",
                (proposal_id,),
            ).fetchone()
            if row is None:
                raise ImprovementError(f"提案が見つかりません: {proposal_id}")
            if row["status"] != "ACCEPTED":
                raise ImprovementError("採用済み（ACCEPTED）の提案のみ実験を開始できます")
            running = conn.execute(
                "SELECT experiment_id FROM improvement_experiments "
                "WHERE proposal_id = ? AND status = 'RUNNING'",
                (proposal_id,),
            ).fetchone()
            if running is not None:
                raise ImprovementError("この提案には実行中の実験があります")
            conn.execute(
                """
                INSERT INTO improvement_experiments (
                    experiment_id, proposal_id, title, variant_a, variant_b,
                    duration_days, started_on, ends_on, status, baseline_json,
                    confounders_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'RUNNING', ?, ?, ?, ?)
                """,
                (
                    experiment_id,
                    proposal_id,
                    proposal["title"],
                    variant_a_value,
                    variant_b_value,
                    duration,
                    start_date.isoformat(),
                    ends_date.isoformat(),
                    json.dumps(baseline, ensure_ascii=False),
                    json.dumps(confounders, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            conn.execute(
                "UPDATE improvement_proposals SET status = 'ACTIVE', "
                "activated_at = ?, updated_at = ? WHERE proposal_id = ?",
                (now, now, proposal_id),
            )
        created = self.get_experiment(experiment_id)
        assert created is not None
        return created

    def get_experiment(self, experiment_id: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM improvement_experiments WHERE experiment_id = ?",
                (experiment_id,),
            ).fetchone()
        return self._experiment_from_row(row) if row else None

    def list_experiments(
        self,
        *,
        status: str | None = None,
        proposal_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[object] = []
        if status is not None:
            if status not in EXPERIMENT_STATUSES:
                raise ImprovementError(
                    f"status は {', '.join(EXPERIMENT_STATUSES)} のいずれかです"
                )
            clauses.append("status = ?")
            params.append(status)
        if proposal_id:
            clauses.append("proposal_id = ?")
            params.append(proposal_id)
        query = "SELECT * FROM improvement_experiments"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(int(limit))
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._experiment_from_row(row) for row in rows]

    def finish_experiment(
        self,
        experiment_id: str,
        *,
        ended_on: str | date | None = None,
        confounders_note: str | None = None,
    ) -> dict:
        self._ensure_writable()
        experiment_id = _required(experiment_id, "experiment_id", 100)
        experiment = self.get_experiment(experiment_id)
        if experiment is None:
            raise ImprovementError(f"実験が見つかりません: {experiment_id}")
        if experiment["status"] != "RUNNING":
            raise ImprovementError("実行中の実験のみ終了できます")
        end_date = _today(ended_on)
        start_date = date.fromisoformat(experiment["started_on"])
        planned_end = date.fromisoformat(experiment["ends_on"])
        if end_date < start_date:
            raise ImprovementError("ended_on は開始日以降にしてください")
        if end_date < planned_end:
            raise ImprovementError(
                f"実験期間が終了していません（終了予定日: {planned_end.isoformat()}）"
            )
        proposal = self.get(experiment["proposal_id"])
        if proposal is None:
            raise ImprovementError("対象の提案が見つかりません")
        current = _window_metrics(self.database.parent, start_date, end_date)
        note = _clean(confounders_note)
        if len(note) > 1000:
            raise ImprovementError("交絡要因メモは 1000 文字以内にしてください")
        start_note = (experiment.get("confounders") or {}).get("user_note")
        combined_note = note or start_note
        result = _compare_windows(
            experiment["baseline"],
            current,
            target_metric=proposal["target_metric"],
            expected_direction=proposal["expected_direction"],
            note=combined_note,
        )
        result["confounders"]["start_note"] = start_note
        result["confounders"]["finish_note"] = note or None
        result["period"] = {
            "started_on": experiment["started_on"],
            "planned_end_on": experiment["ends_on"],
            "ended_on": end_date.isoformat(),
            "duration_days": experiment["duration_days"],
        }
        now = _now()
        with self._connection() as conn:
            conn.execute(
                "UPDATE improvement_experiments SET status = 'COMPLETED', "
                "ended_on = ?, result_json = ?, updated_at = ? "
                "WHERE experiment_id = ? AND status = 'RUNNING'",
                (
                    end_date.isoformat(),
                    json.dumps(result, ensure_ascii=False),
                    now,
                    experiment_id,
                ),
            )
            conn.execute(
                "UPDATE improvement_proposals SET status = 'COMPLETED', "
                "completed_at = ?, updated_at = ? "
                "WHERE proposal_id = ? AND status = 'ACTIVE'",
                (now, now, proposal["proposal_id"]),
            )
        finished = self.get_experiment(experiment_id)
        assert finished is not None
        return finished

    def evaluate_experiment(self, experiment_id: str) -> dict:
        self._ensure_writable()
        experiment_id = _required(experiment_id, "experiment_id", 100)
        experiment = self.get_experiment(experiment_id)
        if experiment is None:
            raise ImprovementError(f"実験が見つかりません: {experiment_id}")
        if experiment["status"] != "COMPLETED":
            raise ImprovementError("終了済み（COMPLETED）の実験のみ評価できます")
        now = _now()
        with self._connection() as conn:
            conn.execute(
                "UPDATE improvement_experiments SET status = 'EVALUATED', "
                "updated_at = ? WHERE experiment_id = ? AND status = 'COMPLETED'",
                (now, experiment_id),
            )
            conn.execute(
                "UPDATE improvement_proposals SET status = 'EVALUATED', "
                "evaluated_at = ?, updated_at = ? "
                "WHERE proposal_id = ? AND status = 'COMPLETED'",
                (now, now, experiment["proposal_id"]),
            )
        evaluated = self.get_experiment(experiment_id)
        assert evaluated is not None
        return evaluated


def _candidates(report: dict) -> list[dict]:
    candidates: list[dict] = []
    time_of_day = report.get("time_of_day") or {}
    if time_of_day.get("status") == "ok" and time_of_day.get("best_window"):
        best = time_of_day["best_window"]
        sessions = int(time_of_day.get("sessions") or 0)
        candidates.append(
            {
                "title": f"重要な学習を{best['label']}の時間帯に配置する",
                "description": "実測で集中時間が最も長い時間帯に重要タスクを置く案。",
                "target_metric": "focus_minutes",
                "baseline": best["focus_minutes"],
                "proposed_change": f"重要タスクを{best['label']}枠に1件配置する",
                "expected_direction": "increase",
                "evidence": [
                    f"{best['label']}: 完了{best['sessions']}件 / {best['focus_minutes']}分",
                    f"期間内の集中セッション {sessions}件",
                ],
                "confidence": "medium" if sessions >= 10 else "low",
            }
        )
    interruptions = report.get("interruptions") or {}
    if (
        interruptions.get("status") == "ok"
        and float(interruptions.get("per_session") or 0) >= 1.0
    ):
        candidates.append(
            {
                "title": "45分集中＋10分休憩を試す",
                "description": "中断回数を減らすためのセッション分割案。",
                "target_metric": "interruptions_per_session",
                "baseline": interruptions["per_session"],
                "proposed_change": "45分の集中と10分の休憩を1サイクルとして記録する",
                "expected_direction": "decrease",
                "evidence": [
                    f"1セッションあたり中断 {interruptions['per_session']}回",
                    f"中断合計 {interruptions['total']}回 / 平均 {interruptions['per_session']}回",
                ],
                "confidence": "medium"
                if int(report.get("sample", {}).get("focus_ended_sessions", 0)) >= 10
                else "low",
            }
        )
    achievement = report.get("plan_achievement") or {}
    if (
        achievement.get("status") == "ok"
        and achievement.get("planned_tasks", 0) >= 3
        and float(achievement.get("rate_pct") or 100) < 70
    ):
        candidates.append(
            {
                "title": "タスクの見積時間を30分単位で見直す",
                "description": "計画達成率が低いため、見積時間の精度を上げる案。",
                "target_metric": "plan_achievement_pct",
                "baseline": achievement["rate_pct"],
                "proposed_change": "次回の計画で各タスクの見積を30分単位に丸め、実績と比較する",
                "expected_direction": "increase",
                "evidence": [
                    f"計画達成率 {achievement['rate_pct']}%",
                    f"完了 {achievement['completed_tasks']}件 / 予定 {achievement['planned_tasks']}件",
                ],
                "confidence": "medium" if achievement["planned_tasks"] >= 5 else "low",
            }
        )
    study_actual = (report.get("plan_vs_actual") or {}).get("study") or {}
    if study_actual.get("status") == "ok":
        ratio = float(study_actual.get("ratio") or 0)
        if ratio >= 1.5 or ratio <= 0.5:
            candidates.append(
                {
                    "title": "学習予定の工数を見積と実績の差に合わせる",
                    "description": "予定と実績の差が大きいため、見積時間の調整を試す案。",
                    "target_metric": "plan_vs_actual_ratio",
                    "baseline": ratio,
                    "proposed_change": "次回の計画で見積時間を実績に合わせて調整する",
                    "expected_direction": "maintain",
                    "evidence": [
                        f"予定 {study_actual['planned_minutes']}分 / 実績 {study_actual['actual_minutes']}分",
                        f"実績/予定比 {ratio}",
                    ],
                    "confidence": "low",
                }
            )
    return candidates


def generate_proposals(
    data_root: str | Path,
    *,
    days: int = 14,
    today: str | date | None = None,
) -> dict:
    try:
        report = analyze_behavior(data_root, days=days, today=today)
    except BehaviorAnalysisError as exc:
        raise ImprovementError(str(exc)) from exc
    store = ImprovementStore(Path(data_root).expanduser() / "improvement.db")
    created: list[dict] = []
    existing: list[dict] = []
    for candidate in _candidates(report):
        proposal, was_created = store.create_proposal(**candidate)
        (created if was_created else existing).append(proposal)
    return {
        "readonly": False,
        "period": report["period"],
        "created": created,
        "existing": existing,
        "total_proposals": len(store.list_proposals()),
        "insufficient_data": not created and not existing,
        "data_gaps": report.get("data_gaps") or [],
        "limitations": [
            "提案は行動分析の実測値から決定論的に生成しています。因果関係を証明するものではありません。",
            "採用・拒否・変更は Approval-first Write 経由でのみ行われます。",
            *("記録がない項目は提案の根拠にしていません。",),
        ],
    }


def list_proposals(
    data_root: str | Path,
    *,
    status: str | None = None,
) -> list[dict]:
    path = Path(data_root).expanduser() / "improvement.db"
    if not path.exists():
        return []
    return ImprovementStore(path, readonly=True).list_proposals(status=status)


def list_experiments(
    data_root: str | Path,
    *,
    status: str | None = None,
    proposal_id: str | None = None,
) -> list[dict]:
    database = Path(data_root).expanduser() / "improvement.db"
    if not database.exists():
        return []
    return ImprovementStore(database, readonly=True).list_experiments(
        status=status, proposal_id=proposal_id
    )


def get_experiment(data_root: str | Path, experiment_id: str) -> dict | None:
    database = Path(data_root).expanduser() / "improvement.db"
    if not database.exists():
        return None
    return ImprovementStore(database, readonly=True).get_experiment(experiment_id)

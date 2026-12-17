"""実験結果を翌週以降の学習計画へ反映する適応計画。

評価済みで期待方向と一致した実験だけを根拠に、小さな計画調整案を保存する。
計画そのものは変更せず、ユーザーが承認フローで適用したときだけ既存の replan を使う。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from core.improvement_loop import ImprovementStore
from core.study import StudyError, StudyStore

PLAN_ADJUSTMENT_STATUSES = ("PROPOSED", "APPLIED", "REJECTED")
ADJUSTABLE_METRICS = ("focus_minutes", "focus_completion_rate", "subjective_focus")
MAX_DAILY_MINUTES = 180
MAX_STEP_MINUTES = 10
PLAN_ADJUSTMENT_SCHEMA = """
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


class AdaptivePlanningError(Exception):
    """適応計画の検証・適用の失敗。"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _json_dict(value: str | None) -> dict:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


class AdaptivePlanStore:
    def __init__(self, database: str | Path, *, readonly: bool = False):
        self.database = Path(database).expanduser()
        self.readonly = readonly
        if readonly:
            if not self.database.exists():
                raise AdaptivePlanningError("改善DBがありません（improvement.db）")
            return
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(PLAN_ADJUSTMENT_SCHEMA)

    @contextmanager
    def _connection(self):
        if self.readonly:
            conn = sqlite3.connect(f"file:{self.database}?mode=ro", uri=True, timeout=5)
            conn.execute("PRAGMA query_only = ON")
        else:
            conn = sqlite3.connect(self.database, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _from_row(self, row: sqlite3.Row) -> dict:
        item = dict(row)
        item["before"] = _json_dict(item.pop("before_json", None))
        item["after"] = _json_dict(item.pop("after_json", None))
        return item

    def get(self, adjustment_id: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM plan_adjustments WHERE adjustment_id = ?",
                (adjustment_id,),
            ).fetchone()
        return self._from_row(row) if row else None

    def list(self, *, status: str | None = None, limit: int = 100) -> list[dict]:
        clauses: list[str] = []
        params: list[object] = []
        if status is not None:
            if status not in PLAN_ADJUSTMENT_STATUSES:
                raise AdaptivePlanningError(
                    f"status は {', '.join(PLAN_ADJUSTMENT_STATUSES)} のいずれかです"
                )
            clauses.append("status = ?")
            params.append(status)
        query = "SELECT * FROM plan_adjustments"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(int(limit))
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._from_row(row) for row in rows]

    def find_existing(self, experiment_id: str, plan_id: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM plan_adjustments "
                "WHERE experiment_id = ? AND plan_id = ? AND adjustment_type = 'daily_minutes'",
                (experiment_id, plan_id),
            ).fetchone()
        return self._from_row(row) if row else None

    def create(
        self,
        *,
        experiment_id: str,
        proposal_id: str,
        plan_id: str,
        adjustment_type: str,
        before: dict,
        after: dict,
        reason: str,
    ) -> dict:
        adjustment_id = f"adj-{uuid.uuid4().hex[:12]}"
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO plan_adjustments (
                    adjustment_id, experiment_id, proposal_id, plan_id,
                    adjustment_type, before_json, after_json, reason, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PROPOSED', ?, ?)
                """,
                (
                    adjustment_id,
                    experiment_id,
                    proposal_id,
                    plan_id,
                    adjustment_type,
                    json.dumps(before, ensure_ascii=False),
                    json.dumps(after, ensure_ascii=False),
                    reason,
                    now,
                    now,
                ),
            )
        created = self.get(adjustment_id)
        assert created is not None
        return created

    def mark_applied(self, adjustment_id: str, after: dict) -> dict:
        now = _now()
        with self._connection() as conn:
            conn.execute(
                "UPDATE plan_adjustments SET status = 'APPLIED', after_json = ?, "
                "updated_at = ?, applied_at = ? WHERE adjustment_id = ? AND status = 'PROPOSED'",
                (
                    json.dumps(after, ensure_ascii=False),
                    now,
                    now,
                    adjustment_id,
                ),
            )
        updated = self.get(adjustment_id)
        assert updated is not None
        return updated

    def mark_rejected(
        self, adjustment_id: str, note: str | None = None
    ) -> dict:
        now = _now()
        with self._connection() as conn:
            conn.execute(
                "UPDATE plan_adjustments SET status = 'REJECTED', decision_note = ?, "
                "updated_at = ?, rejected_at = ? "
                "WHERE adjustment_id = ? AND status = 'PROPOSED'",
                (note, now, now, adjustment_id),
            )
        updated = self.get(adjustment_id)
        assert updated is not None
        return updated


def _small_step(current: int) -> int:
    step = min(MAX_STEP_MINUTES, max(1, int(current * 0.1)))
    return min(step, MAX_DAILY_MINUTES - current)


def generate_plan_adjustments(
    data_root: str | Path,
    *,
    plan_id: str | None = None,
    today: str | date | None = None,
) -> dict:
    """評価済みの実験結果から計画調整案を生成する。計画そのものは変更しない。"""
    root = Path(data_root).expanduser()
    database = root / "improvement.db"
    improvement = ImprovementStore(database)
    adjustments = AdaptivePlanStore(database)
    experiments = improvement.list_experiments(status="EVALUATED")
    created: list[dict] = []
    existing: list[dict] = []
    skipped: list[dict] = []

    study_db = root / "study.db"
    plans: list = []
    if study_db.exists():
        try:
            study = StudyStore(study_db, readonly=True)
            if plan_id:
                target = study.get_plan(plan_id)
                plans = [target] if target and target.status == "active" else []
            else:
                plans = study.list_plans(active_only=True, limit=1)
        except (StudyError, sqlite3.Error, OSError):
            plans = []
    if not plans:
        skipped.append({"reason": "対象にできる有効な学習計画がありません"})
        return {
            "created": created,
            "existing": existing,
            "skipped": skipped,
            "today": (today.isoformat() if isinstance(today, date) else (today or date.today().isoformat())),
        }
    plan = plans[0]

    for experiment in experiments:
        proposal = improvement.get(experiment["proposal_id"])
        result = experiment.get("result") or {}
        if proposal is None:
            skipped.append(
                {"experiment_id": experiment["experiment_id"], "reason": "対象提案がありません"}
            )
            continue
        if result.get("effect") != "consistent_with_expectation":
            skipped.append(
                {
                    "experiment_id": experiment["experiment_id"],
                    "reason": "実験結果が期待方向と一致していないか効果不明です",
                }
            )
            continue
        if proposal["target_metric"] not in ADJUSTABLE_METRICS:
            skipped.append(
                {
                    "experiment_id": experiment["experiment_id"],
                    "reason": "学習計画へ直接反映できる指標ではありません",
                }
            )
            continue
        if proposal["expected_direction"] != "increase":
            skipped.append(
                {
                    "experiment_id": experiment["experiment_id"],
                    "reason": "増加を期待する実験ではないため自動調整案を作りません",
                }
            )
            continue
        existing_adjustment = adjustments.find_existing(
            experiment["experiment_id"], plan.id
        )
        if existing_adjustment is not None:
            existing.append(existing_adjustment)
            continue
        current = int(plan.daily_minutes)
        step = _small_step(current)
        if step < 1:
            skipped.append(
                {
                    "experiment_id": experiment["experiment_id"],
                    "reason": f"1日の学習時間が上限（{MAX_DAILY_MINUTES}分）のため変更しません",
                }
            )
            continue
        proposed = current + step
        reason = (
            f"実験 {experiment['experiment_id']} で {proposal['target_metric']} が"
            f"期待方向に変化したため、1日の学習時間を {current}分から {proposed}分へ"
            f"小幅に調整する案です（因果関係の証明ではありません）。"
        )
        before = plan.to_dict()
        after = {"daily_minutes": proposed, "step_minutes": step}
        adjustment = adjustments.create(
            experiment_id=experiment["experiment_id"],
            proposal_id=proposal["proposal_id"],
            plan_id=plan.id,
            adjustment_type="daily_minutes",
            before=before,
            after=after,
            reason=reason,
        )
        created.append(adjustment)
    return {
        "created": created,
        "existing": existing,
        "skipped": skipped,
        "today": (today.isoformat() if isinstance(today, date) else (today or date.today().isoformat())),
    }


def apply_plan_adjustment(
    data_root: str | Path,
    adjustment_id: str,
    *,
    today: str | date | None = None,
) -> dict:
    root = Path(data_root).expanduser()
    database = root / "improvement.db"
    adjustments = AdaptivePlanStore(database)
    adjustment = adjustments.get(adjustment_id)
    if adjustment is None:
        raise AdaptivePlanningError(f"計画調整案が見つかりません: {adjustment_id}")
    if adjustment["status"] != "PROPOSED":
        raise AdaptivePlanningError("未承認（PROPOSED）の計画調整案のみ適用できます")
    after = adjustment["after"]
    new_minutes = int(after.get("daily_minutes") or 0)
    before = adjustment["before"]
    old_minutes = int(before.get("daily_minutes") or 0)
    if new_minutes < 1 or new_minutes > MAX_DAILY_MINUTES:
        raise AdaptivePlanningError("変更後の学習時間が範囲外です")
    if old_minutes < 1 or new_minutes - old_minutes > MAX_STEP_MINUTES:
        raise AdaptivePlanningError("大幅な変更は適用できません")
    if new_minutes <= old_minutes:
        raise AdaptivePlanningError("学習時間を増やす調整案ではありません")

    study = StudyStore(root / "study.db")
    current = study.get_plan(adjustment["plan_id"])
    if current is None:
        raise AdaptivePlanningError(f"対象の学習計画が見つかりません: {adjustment['plan_id']}")
    current_dict = current.to_dict()
    if (
        int(current_dict.get("daily_minutes") or 0) != old_minutes
        or int(current_dict.get("revision") or 0) != int(before.get("revision") or 0)
        or current_dict.get("updated_at") != before.get("updated_at")
        or current_dict.get("status") != before.get("status")
    ):
        raise AdaptivePlanningError(
            "計画が変更されたため再プレビューが必要です"
        )
    if current.status != "active":
        raise AdaptivePlanningError("対象の学習計画が有効ではありません")

    from skills.university.study_planner import replan

    result = replan(
        study,
        plan_id=current.id,
        daily_minutes=new_minutes,
        today=today,
    )
    applied_after = dict(after)
    applied_after.update(
        {
            "plan": result["plan"],
            "previous_plan_id": result.get("previous_plan_id"),
            "cancelled_tasks": result.get("cancelled_tasks", 0),
        }
    )
    updated = adjustments.mark_applied(adjustment_id, applied_after)
    return {"adjustment": updated, "plan": result["plan"], "warnings": result.get("warnings", [])}


def reject_plan_adjustment(
    data_root: str | Path, adjustment_id: str, *, note: str | None = None
) -> dict:
    root = Path(data_root).expanduser()
    adjustments = AdaptivePlanStore(root / "improvement.db")
    adjustment = adjustments.get(adjustment_id)
    if adjustment is None:
        raise AdaptivePlanningError(f"計画調整案が見つかりません: {adjustment_id}")
    if adjustment["status"] != "PROPOSED":
        raise AdaptivePlanningError("未承認（PROPOSED）の計画調整案のみ拒否できます")
    return {"adjustment": adjustments.mark_rejected(adjustment_id, note)}


def list_plan_adjustments(
    data_root: str | Path, *, status: str | None = None
) -> list[dict]:
    database = Path(data_root).expanduser() / "improvement.db"
    if not database.exists():
        return []
    try:
        return AdaptivePlanStore(database, readonly=True).list(status=status)
    except sqlite3.Error:
        return []

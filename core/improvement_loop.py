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
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from core.behavior_analysis import BehaviorAnalysisError, analyze_behavior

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
"""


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

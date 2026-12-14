"""学習分析・週次レビューの Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import load_settings  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402
from core.study import StudyStore  # noqa: E402
from core.study_analytics import analyze  # noqa: E402


def _store(context: SkillContext) -> StudyStore:
    settings = context.settings or load_settings()
    return StudyStore(settings.data_root / "study.db")


@skill(
    "university.analytics",
    "0.1.0",
    "学習記録・タスク・試験・計画から期間別の学習分析を行う",
    capabilities=("university", "study", "analytics", "review", "progress"),
    risk_level="low",
    input_schema={
        "days": "集計日数（任意、既定 7）",
        "course": "科目で絞り込む（任意）",
        "today": "基準日 YYYY-MM-DD（任意）",
    },
    output_schema={
        "totals": "期間合計",
        "by_course": "科目別",
        "tasks": "タスク状況",
        "exams": "試験と計画不足",
        "recommendations": "推奨アクション",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    store = _store(context)
    result = analyze(
        store,
        days=int(payload.get("days", 7)),
        course=payload.get("course"),
        today=payload.get("today"),
    )
    return SkillResult(outputs=result, warnings=list(result["warnings"]))


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

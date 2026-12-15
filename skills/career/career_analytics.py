"""就活活動の期限・集計・分析の Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.career import CareerError, CareerStore  # noqa: E402
from core.config import load_settings  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402

ACTIONS = ("deadlines", "summary")


def _store(context: SkillContext) -> CareerStore:
    settings = context.settings or load_settings()
    return CareerStore(settings.data_root / "career.db")


@skill(
    "career.analytics",
    "0.1.0",
    "就活の期限・活動量・選考状況を集計する",
    capabilities=("career", "analytics", "deadlines", "status"),
    risk_level="low",
    input_schema={
        "action": "deadlines/summary",
        "days": "先の日数（deadlines 既定 14 / summary 既定 30）",
        "today": "基準日 YYYY-MM-DD",
        "company": "企業で絞り込む（deadlines）",
    },
    output_schema={
        "deadlines": "ES期限・面接・TODOの一覧",
        "summary": "期間別の応募・面接・期限・TODO集計",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action")
    if action not in ACTIONS:
        raise CareerError(f"不正な action です: {action}")
    store = _store(context)

    if action == "deadlines":
        return SkillResult(
            outputs={
                "deadlines": store.deadlines(
                    days=int(payload.get("days", 14)),
                    today=payload.get("today"),
                    company=payload.get("company"),
                )
            }
        )

    summary = store.summary(
        days=int(payload.get("days", 30)),
        today=payload.get("today"),
    )
    return SkillResult(
        outputs=summary,
        warnings=list(summary["warnings"]),
    )


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

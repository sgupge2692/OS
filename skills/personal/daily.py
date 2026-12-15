"""今日の情報を横断集約する Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agents.daily_assistant import DailyAssistant, daily_explanation  # noqa: E402
from core.config import load_settings  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402


@skill(
    "daily.summary",
    "0.1.0",
    "学習・復習・試験・課題・就活などを横断して今日の優先事項をまとめる",
    capabilities=("daily", "planning", "study", "fitness", "career", "priority"),
    risk_level="low",
    input_schema={
        "action": "summary",
        "today": "基準日 YYYY-MM-DD（任意）",
    },
    output_schema={
        "summary": "横断サマリ",
        "briefing": "日本語の要約",
        "priority": "優先項目",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    settings = context.settings or load_settings()
    data = DailyAssistant(settings).build(today=payload.get("today"))
    return SkillResult(
        outputs={
            "summary": data,
            "briefing": daily_explanation(data),
            "priority": data["priority"],
        },
        warnings=list(data.get("warnings") or []),
    )


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

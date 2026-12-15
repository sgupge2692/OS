"""ノート・過去問から試験問題を生成する Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import load_settings  # noqa: E402
from core.exam_generator import (  # noqa: E402
    discover_sources,
    generate_exam,
    read_source,
    weakness_analysis,
)
from core.skill import SkillContext, SkillResult, skill  # noqa: E402


@skill(
    "university.exam",
    "0.1.0",
    "ノートと過去問から解答・解説・出典付きの試験問題を生成する",
    capabilities=("university", "exam", "questions", "review", "study"),
    risk_level="low",
    input_schema={
        "action": "generate",
        "course": "科目名または slug",
        "limit": "最大問題数（任意、既定 20）",
        "days": "弱点候補の集計日数（任意、既定 14）",
    },
    output_schema={
        "exam": "問題・解答・解説・出典",
        "weakness": "学習記録ベースの弱点候補",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    settings = context.settings or load_settings()
    course = str(payload.get("course", "")).strip()
    if not course:
        return SkillResult(status="error", errors=["course を指定してください"])
    try:
        limit = int(payload.get("limit", 20))
        days = int(payload.get("days", 14))
        sources = discover_sources(settings, course)
        if not sources["notes"] and not sources["past_exams"]:
            return SkillResult(
                status="error",
                errors=[f"ノートまたは過去問が見つかりません: {sources['course']}"],
            )
        notes = [(path.name, read_source(path)) for path in sources["notes"]]
        past = [(path.name, read_source(path)) for path in sources["past_exams"]]
        exam = generate_exam(
            course=sources["course"],
            notes=notes,
            past_exams=past,
            limit=limit,
        )
        weakness = weakness_analysis(
            settings,
            course=sources["course"],
            exam=exam,
            days=days,
        )
        warnings = list(exam.get("warnings") or []) + list(weakness.get("warnings") or [])
        return SkillResult(outputs={"exam": exam, "weakness": weakness}, warnings=warnings)
    except Exception as e:
        return SkillResult(status="error", errors=[str(e)])


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

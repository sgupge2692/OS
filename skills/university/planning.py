"""日次・週次の計画、レビュー、繰越の Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import load_settings  # noqa: E402
from core.planning import (  # noqa: E402
    build_agenda,
    carryover_tasks,
    daily_review,
    list_reviews,
    today_tokyo,
    weekly_review,
)
from core.skill import SkillContext, SkillResult, skill  # noqa: E402
from core.study import StudyError, StudyStore  # noqa: E402
from core.study_analytics import analyze  # noqa: E402

ACTIONS = (
    "today",
    "week",
    "add_task",
    "capacity_set",
    "capacity_list",
    "carry",
    "review_daily",
    "review_weekly",
    "reviews",
    "replan",
    "analytics",
)


def _store(context: SkillContext) -> StudyStore:
    settings = context.settings or load_settings()
    return StudyStore(settings.data_root / "study.db")


def _planner():
    from skills.university import study_planner

    return study_planner


@skill(
    "university.planning",
    "0.1.0",
    "今日・今後7日の計画、優先順位、繰越、日次/週次レビューを行う",
    capabilities=("university", "planning", "study", "review", "tasks", "analytics"),
    risk_level="low",
    input_schema={
        "action": "today/week/add_task/capacity_set/capacity_list/carry/"
        "review_daily/review_weekly/reviews/replan/analytics",
        "today": "基準日 YYYY-MM-DD（任意）",
        "days": "日数（任意）",
        "default_minutes": "既定の学習可能時間（分）",
        "course": "科目（任意）",
        "title": "タスク内容（add_task）",
        "due_on": "期限（add_task、既定: 今日）",
        "priority": "high/normal/low",
        "estimated_minutes": "見積時間（分）",
        "date": "capacity_set の対象日",
        "available_minutes": "capacity_set の学習可能時間（分）",
        "week_start": "週次レビューの週開始日（任意）",
        "save": "レビュー履歴を保存する（既定: true）",
    },
    output_schema={
        "agenda": "日別の予定",
        "review": "レビュー結果",
        "moved": "繰越結果",
        "recommendations": "推奨アクション",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action", "today")
    if action not in ACTIONS:
        raise StudyError(f"不正な action です: {action}")
    store = _store(context)

    if action == "today":
        result = build_agenda(
            store,
            today=payload.get("today"),
            days=1,
            default_minutes=int(payload.get("default_minutes", 120)),
        )
        return SkillResult(outputs=result, warnings=list(result["warnings"]))

    if action == "week":
        result = build_agenda(
            store,
            today=payload.get("today"),
            start=payload.get("start"),
            days=int(payload.get("days", 7)),
            default_minutes=int(payload.get("default_minutes", 120)),
        )
        return SkillResult(outputs=result, warnings=list(result["warnings"]))

    if action == "add_task":
        course = payload.get("course")
        title = payload.get("title")
        if not course or not title:
            raise StudyError("course と title は必須です")
        due_on = payload.get("due_on") or today_tokyo().isoformat()
        task = store.add_task(
            course=course,
            title=title,
            due_on=due_on,
            notes=payload.get("notes"),
            priority=payload.get("priority", "normal"),
            estimated_minutes=payload.get("estimated_minutes"),
        )
        return SkillResult(outputs={"task": task.to_dict()})

    if action == "capacity_set":
        date = payload.get("date") or today_tokyo().isoformat()
        if payload.get("available_minutes") is None:
            raise StudyError("available_minutes は必須です")
        capacity = store.set_capacity(
            date=date,
            available_minutes=payload["available_minutes"],
            note=payload.get("note"),
        )
        return SkillResult(outputs={"capacity": capacity.to_dict()})

    if action == "capacity_list":
        items = store.list_capacity(
            start=payload.get("start"),
            end=payload.get("end"),
        )
        return SkillResult(outputs={"capacity": [item.to_dict() for item in items]})

    if action == "carry":
        result = carryover_tasks(
            store,
            today=payload.get("today"),
            days=int(payload.get("days", 7)),
            default_minutes=int(payload.get("default_minutes", 120)),
            max_per_day=int(payload.get("max_per_day", 3)),
            max_total=int(payload.get("max_total", 10)),
        )
        return SkillResult(outputs=result, warnings=list(result["warnings"]))

    if action == "review_daily":
        result = daily_review(
            store,
            today=payload.get("today"),
            default_minutes=int(payload.get("default_minutes", 120)),
            save=bool(payload.get("save", True)),
        )
        return SkillResult(outputs=result)

    if action == "review_weekly":
        result = weekly_review(
            store,
            week_start=payload.get("week_start"),
            today=payload.get("today"),
            default_minutes=int(payload.get("default_minutes", 120)),
            save=bool(payload.get("save", True)),
        )
        return SkillResult(outputs=result)

    if action == "reviews":
        return SkillResult(
            outputs=list_reviews(
                store,
                kind=payload.get("kind"),
                limit=int(payload.get("limit", 20)),
            )
        )

    if action == "replan":
        return SkillResult(
            outputs=_planner().replan(
                store,
                plan_id=payload.get("plan_id"),
                course=payload.get("course"),
                material=payload.get("material"),
                from_date=payload.get("from_date"),
                daily_minutes=payload.get("daily_minutes"),
                difficulty=payload.get("difficulty"),
                rest_days=payload.get("rest_days"),
                current_page=payload.get("current_page"),
                today=payload.get("today"),
            )
        )

    result = analyze(
        store,
        days=int(payload.get("days", 7)),
        course=payload.get("course"),
        today=payload.get("today"),
    )
    return SkillResult(outputs=result, warnings=list(result["warnings"]))


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

"""試験日から逆算する学習計画の Skill。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import load_settings  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402
from core.study import StudyError, StudyPlan, StudyStore, StudyTask  # noqa: E402
from core.study_plan import StudyPlanResult, build_plan  # noqa: E402

ACTIONS = ("create", "replan", "today", "show", "list")


def _store(context: SkillContext) -> StudyStore:
    settings = context.settings or load_settings()
    return StudyStore(settings.data_root / "study.db")


def _today(value: str | date | None) -> str:
    if value is None:
        return date.today().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _day_title(plan: StudyPlan, day: dict) -> str:
    label = plan.material or plan.course
    if day["kind"] == "review":
        return f"[計画] {label} 復習 ({len(day.get('review_of') or [])}日分)"
    return f"[計画] {label} p{day['start_page']}-p{day['end_page']}"


def _register_today(
    store: StudyStore, plan: StudyPlan, today: str | date | None = None
) -> StudyTask | None:
    target = _today(today)
    day = next((day for day in plan.plan.get("days", []) if day["date"] == target), None)
    if day is None:
        return None
    existing = store.get_plan_task(plan.id, target)
    if existing is not None:
        return existing
    try:
        return store.add_task(
            course=plan.course,
            title=_day_title(plan, day),
            due_on=target,
            notes=f"plan_id={plan.id} revision={plan.revision}",
            plan_id=plan.id,
            plan_date=target,
        )
    except StudyError:
        return store.get_plan_task(plan.id, target)


def _warnings(result: StudyPlanResult) -> list[str]:
    warnings: list[str] = []
    if result.shortfall_pages > 0:
        warnings.append(
            f"試験日までに {result.shortfall_pages} ページ不足しています。"
            "1日の時間・休日・開始日を見直してください。"
        )
    return warnings


def create_plan(
    store: StudyStore,
    *,
    course: str,
    start_page: int | str,
    end_page: int | str,
    exam_on: str | date,
    material: str | None = None,
    from_date: str | date | None = None,
    daily_minutes: int = 60,
    difficulty: str = "normal",
    rest_days: str | int | list[int] | tuple[int, ...] | None = None,
    current_page: int | str | None = None,
    include_review: bool = True,
    today: str | date | None = None,
) -> dict:
    existing = store.find_active_plan(course=course, material=material)
    if existing is not None:
        raise StudyError(
            "同じ科目・教材の有効な計画があります。変更する場合は replan を使用してください: "
            f"{existing.id}"
        )
    result = build_plan(
        course=course,
        material=material,
        start_page=start_page,
        end_page=end_page,
        exam_on=exam_on,
        from_date=from_date,
        daily_minutes=daily_minutes,
        difficulty=difficulty,
        rest_weekdays=rest_days,
        current_page=current_page,
        include_review=include_review,
    )
    plan = store.add_plan(
        course=result.course,
        material=result.material,
        start_page=result.start_page,
        end_page=result.end_page,
        exam_on=result.exam_on,
        daily_minutes=result.daily_minutes,
        difficulty=result.difficulty,
        rest_weekdays=result.rest_weekdays,
        plan=result.to_dict(),
    )
    task = _register_today(store, plan, today)
    return {
        "plan": plan.to_dict(),
        "task": task.to_dict() if task else None,
        "warnings": _warnings(result),
    }


def replan(
    store: StudyStore,
    *,
    plan_id: str | None = None,
    course: str | None = None,
    material: str | None = None,
    from_date: str | date | None = None,
    daily_minutes: int | None = None,
    difficulty: str | None = None,
    rest_days: str | int | list[int] | tuple[int, ...] | None = None,
    current_page: int | str | None = None,
    today: str | date | None = None,
) -> dict:
    if plan_id:
        old = store.get_plan(plan_id)
        if old is None:
            raise StudyError(f"計画が見つかりません: {plan_id}")
        if old.status != "active":
            raise StudyError(f"有効な計画ではありません: {plan_id} ({old.status})")
    else:
        if not course:
            raise StudyError("plan_id または course を指定してください")
        old = store.find_active_plan(course=course, material=material)
        if old is None:
            raise StudyError(f"有効な計画が見つかりません: {course}")

    if current_page in (None, ""):
        progress = store.latest_page(old.course, old.material)
        if progress is None:
            progress = old.plan.get("current_page")
        if progress is None:
            progress = old.start_page - 1
        current_page = progress

    result = build_plan(
        course=old.course,
        material=old.material,
        start_page=old.start_page,
        end_page=old.end_page,
        exam_on=old.exam_on,
        from_date=from_date,
        daily_minutes=daily_minutes if daily_minutes is not None else old.daily_minutes,
        difficulty=difficulty if difficulty is not None else old.difficulty,
        rest_weekdays=rest_days if rest_days is not None else old.rest_weekdays,
        current_page=current_page,
    )
    store.set_plan_status(old.id, "superseded")
    cancelled = store.cancel_open_tasks_for_plan(old.id)
    plan = store.add_plan(
        course=result.course,
        material=result.material,
        start_page=result.start_page,
        end_page=result.end_page,
        exam_on=result.exam_on,
        daily_minutes=result.daily_minutes,
        difficulty=result.difficulty,
        rest_weekdays=result.rest_weekdays,
        plan=result.to_dict(),
        revision=old.revision + 1,
        parent_id=old.id,
    )
    task = _register_today(store, plan, today)
    return {
        "plan": plan.to_dict(),
        "task": task.to_dict() if task else None,
        "previous_plan_id": old.id,
        "cancelled_tasks": cancelled,
        "warnings": _warnings(result),
    }


def plan_today(
    store: StudyStore,
    *,
    plan_id: str | None = None,
    course: str | None = None,
    material: str | None = None,
    today: str | date | None = None,
) -> dict:
    if plan_id:
        plan = store.get_plan(plan_id)
        if plan is None:
            raise StudyError(f"計画が見つかりません: {plan_id}")
        if plan.status != "active":
            raise StudyError(f"有効な計画ではありません: {plan_id} ({plan.status})")
    else:
        if not course:
            raise StudyError("plan_id または course を指定してください")
        plan = store.find_active_plan(course=course, material=material)
        if plan is None:
            raise StudyError(f"有効な計画が見つかりません: {course}")

    target = _today(today)
    day = next((day for day in plan.plan.get("days", []) if day["date"] == target), None)
    task = _register_today(store, plan, target)
    warnings: list[str] = []
    if day is None:
        warnings.append(f"{target} は計画上の学習日ではありません。")
    return {
        "plan": plan.to_dict(),
        "date": target,
        "day": day,
        "task": task.to_dict() if task else None,
        "warnings": warnings,
    }


def show_plan(
    store: StudyStore,
    *,
    plan_id: str | None = None,
    course: str | None = None,
    material: str | None = None,
) -> dict:
    if plan_id:
        plan = store.get_plan(plan_id)
    else:
        if not course:
            raise StudyError("plan_id または course を指定してください")
        plan = store.find_active_plan(course=course, material=material)
    if plan is None:
        raise StudyError("計画が見つかりません")
    return {"plan": plan.to_dict()}


def list_plans(
    store: StudyStore,
    *,
    course: str | None = None,
    active_only: bool = False,
    limit: int = 100,
) -> dict:
    plans = store.list_plans(course=course, active_only=active_only, limit=limit)
    return {
        "plans": [
            {
                "id": plan.id,
                "course": plan.course,
                "material": plan.material,
                "exam_on": plan.exam_on,
                "status": plan.status,
                "revision": plan.revision,
                "parent_id": plan.parent_id,
                "study_days": plan.plan.get("study_days", 0),
                "review_days": plan.plan.get("review_days", 0),
                "shortfall_pages": plan.plan.get("shortfall_pages", 0),
                "created_at": plan.created_at,
            }
            for plan in plans
        ]
    }


@skill(
    "university.plan",
    "0.1.0",
    "試験日から逆算して日別の学習計画と復習日を作る",
    capabilities=("university", "study", "planning", "review", "tasks"),
    risk_level="low",
    input_schema={
        "action": "create/replan/today/show/list",
        "course": "科目（必須の action あり）",
        "start_page": "開始ページ（create）",
        "end_page": "終了ページ（create）",
        "exam_on": "試験日 YYYY-MM-DD（create）",
        "daily_minutes": "1日の学習時間（create/replan）",
        "difficulty": "easy/normal/hard",
        "rest_days": "休日の曜日番号 1-7（例: 6,7）",
        "current_page": "進捗ページ（replan）",
    },
    output_schema={"plan": "日別計画", "task": "今日のタスク", "warnings": "警告"},
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action")
    if action not in ACTIONS:
        raise StudyError(f"不正な action です: {action}")
    store = _store(context)

    if action == "create":
        for field in ("course", "start_page", "end_page", "exam_on"):
            if payload.get(field) in (None, ""):
                raise StudyError(f"{field} は必須です")
        return SkillResult(
            outputs=create_plan(
                store,
                course=payload.get("course", ""),
                material=payload.get("material"),
                start_page=payload.get("start_page", 0),
                end_page=payload.get("end_page", 0),
                exam_on=payload.get("exam_on", ""),
                from_date=payload.get("from_date"),
                daily_minutes=int(payload.get("daily_minutes", 60)),
                difficulty=payload.get("difficulty", "normal"),
                rest_days=payload.get("rest_days"),
                current_page=payload.get("current_page"),
                include_review=bool(payload.get("include_review", True)),
                today=payload.get("today"),
            )
        )

    if action == "replan":
        return SkillResult(
            outputs=replan(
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

    if action == "today":
        return SkillResult(
            outputs=plan_today(
                store,
                plan_id=payload.get("plan_id"),
                course=payload.get("course"),
                material=payload.get("material"),
                today=payload.get("today"),
            )
        )

    if action == "show":
        return SkillResult(
            outputs=show_plan(
                store,
                plan_id=payload.get("plan_id"),
                course=payload.get("course"),
                material=payload.get("material"),
            )
        )

    return SkillResult(
        outputs=list_plans(
            store,
            course=payload.get("course"),
            active_only=bool(payload.get("active_only", False)),
            limit=int(payload.get("limit", 100)),
        )
    )


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

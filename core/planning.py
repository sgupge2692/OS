"""日次・週次の計画生成とレビュー。

既存の `StudyStore`（タスク・計画・試験）と `study_analytics` を再利用する。
計画は決定論的に生成し、日付は Asia/Tokyo を基準にする。保存時刻は既存どおり UTC。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from core.study import (
    TASK_PRIORITIES,
    StudyError,
    StudyPlan,
    StudyStore,
    StudyTask,
)
from core.study_analytics import analyze

TOKYO = ZoneInfo("Asia/Tokyo")
DEFAULT_DAILY_MINUTES = 120
DEFAULT_TASK_MINUTES = 30
MAX_ITEMS_PER_DAY = 8
MAX_CARRY_PER_DAY = 3
MAX_CARRY_TOTAL = 10
MAX_RANGE_DAYS = 31
PRIORITY_RANK = {name: index for index, name in enumerate(TASK_PRIORITIES)}


@dataclass(frozen=True)
class AgendaItem:
    id: str
    source: str
    course: str
    title: str
    date: str
    kind: str
    priority: str
    estimated_minutes: int
    status: str
    due_on: str | None = None
    task_id: str | None = None
    plan_id: str | None = None
    overdue: bool = False
    pinned: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "course": self.course,
            "title": self.title,
            "date": self.date,
            "kind": self.kind,
            "priority": self.priority,
            "estimated_minutes": self.estimated_minutes,
            "status": self.status,
            "due_on": self.due_on,
            "task_id": self.task_id,
            "plan_id": self.plan_id,
            "overdue": self.overdue,
            "pinned": self.pinned,
        }


@dataclass
class DayPlan:
    date: str
    weekday: int
    available_minutes: int
    planned_minutes: int = 0
    completed_minutes: int = 0
    items: list[AgendaItem] = field(default_factory=list)

    @property
    def remaining_minutes(self) -> int:
        return self.available_minutes - self.planned_minutes

    @property
    def overbooked(self) -> bool:
        return self.planned_minutes > self.available_minutes

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "weekday": self.weekday,
            "available_minutes": self.available_minutes,
            "planned_minutes": self.planned_minutes,
            "completed_minutes": self.completed_minutes,
            "remaining_minutes": self.remaining_minutes,
            "overbooked": self.overbooked,
            "items": [item.to_dict() for item in self.items],
        }


def today_tokyo() -> date:
    return datetime.now(TOKYO).date()


def parse_day(value: str | date | None, field_name: str, *, default: date | None = None) -> date:
    if value is None:
        if default is None:
            raise StudyError(f"{field_name} は必須です")
        return default
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as e:
        raise StudyError(f"{field_name} は YYYY-MM-DD で指定してください: {value}") from e


def completed_on_tokyo(value: str | None) -> date | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(TOKYO).date()


def week_start_for(value: date) -> date:
    return value - timedelta(days=value.weekday())


def _priority_rank(value: str) -> int:
    return PRIORITY_RANK.get(value, PRIORITY_RANK["normal"])


def _plan_day_title(plan: StudyPlan, day: dict) -> str:
    label = plan.material or plan.course
    if day.get("kind") == "review":
        return f"[計画] {label} 復習"
    return f"[計画] {label} p{day.get('start_page')}-p{day.get('end_page')}"


def _task_sort_key(task: StudyTask, today: date) -> tuple:
    due = date.fromisoformat(task.due_on) if task.due_on else None
    if due is not None and due < today:
        bucket = 0
    elif due is not None and due == today:
        bucket = 1
    elif due is not None:
        bucket = 2
    else:
        bucket = 3
    return (
        bucket,
        _priority_rank(task.priority),
        task.due_on or "9999-12-31",
        task.course,
        task.created_at,
        task.id,
    )


def _item_sort_key(item: AgendaItem) -> tuple:
    return (
        _priority_rank(item.priority),
        item.due_on or "9999-12-31",
        0 if item.pinned else 1,
        item.course,
        item.id,
    )


def _validate_minutes(value: int, field_name: str) -> int:
    try:
        minutes = int(value)
    except (TypeError, ValueError) as e:
        raise StudyError(f"{field_name} は整数で指定してください") from e
    if minutes < 0:
        raise StudyError(f"{field_name} は 0 以上で指定してください")
    return minutes


def _capacity_map(
    store: StudyStore,
    start: date,
    end: date,
    default_minutes: int,
) -> dict[date, int]:
    overrides = {
        date.fromisoformat(item.date): item.available_minutes
        for item in store.list_capacity(start=start, end=end)
    }
    result: dict[date, int] = {}
    cursor = start
    while cursor <= end:
        result[cursor] = overrides.get(cursor, default_minutes)
        cursor += timedelta(days=1)
    return result


def _exams(store: StudyStore, today: date, plans: list[StudyPlan]) -> list[dict]:
    shortfalls: dict[str, int] = {}
    has_plan: dict[str, bool] = {}
    for plan in plans:
        shortfalls[plan.course] = shortfalls.get(plan.course, 0) + int(
            plan.plan.get("shortfall_pages", 0) or 0
        )
        has_plan[plan.course] = True
    result = []
    for exam in store.list_exams(upcoming_only=True, today=today):
        exam_day = date.fromisoformat(exam.exam_on)
        result.append(
            {
                "id": exam.id,
                "course": exam.course,
                "title": exam.title,
                "exam_on": exam.exam_on,
                "days_left": (exam_day - today).days,
                "has_plan": has_plan.get(exam.course, False),
                "shortfall_pages": shortfalls.get(exam.course, 0),
            }
        )
    return result


def build_agenda(
    store: StudyStore,
    *,
    today: str | date | None = None,
    start: str | date | None = None,
    days: int = 7,
    default_minutes: int = DEFAULT_DAILY_MINUTES,
    max_items_per_day: int = MAX_ITEMS_PER_DAY,
    exclude_task_ids: set[str] | None = None,
) -> dict:
    today_date = parse_day(today, "today", default=today_tokyo())
    start_date = parse_day(start, "start", default=today_date)
    try:
        days_value = int(days)
    except (TypeError, ValueError) as e:
        raise StudyError("days は整数で指定してください") from e
    if not 1 <= days_value <= MAX_RANGE_DAYS:
        raise StudyError(f"days は 1-{MAX_RANGE_DAYS} で指定してください")
    default_value = _validate_minutes(default_minutes, "default_minutes")
    if max_items_per_day < 1:
        raise StudyError("max_items_per_day は 1 以上で指定してください")
    end_date = start_date + timedelta(days=days_value - 1)
    excluded = exclude_task_ids or set()

    capacity = _capacity_map(store, start_date, end_date, default_value)
    day_plans = {
        day: DayPlan(
            date=day.isoformat(),
            weekday=day.isoweekday(),
            available_minutes=capacity[day],
        )
        for day in sorted(capacity)
    }

    all_tasks = store.list_tasks(limit=10000)
    task_by_plan_day = {
        (task.plan_id, task.plan_date): task
        for task in all_tasks
        if task.plan_id and task.plan_date
    }
    plans = store.list_plans(active_only=True, limit=1000)
    fixed_task_ids: set[str] = set()
    warnings: list[str] = []

    for plan in plans:
        for entry in plan.plan.get("days", []):
            try:
                entry_day = date.fromisoformat(entry["date"])
            except (KeyError, TypeError, ValueError):
                warnings.append(f"計画 {plan.id} の日付が不正です。")
                continue
            if not start_date <= entry_day <= end_date:
                continue
            task = task_by_plan_day.get((plan.id, entry["date"]))
            if task is not None:
                fixed_task_ids.add(task.id)
                if task.status == "cancelled":
                    continue
                status = task.status
                task_id = task.id
                priority = task.priority
            else:
                status = "planned"
                task_id = None
                priority = "normal"
            minutes = max(0, int(entry.get("estimated_minutes", 0) or 0))
            item = AgendaItem(
                id=f"plan:{plan.id}:{entry['date']}",
                source="plan",
                course=plan.course,
                title=_plan_day_title(plan, entry),
                date=entry["date"],
                kind=str(entry.get("kind", "study")),
                priority=priority,
                estimated_minutes=minutes,
                status=status,
                due_on=entry["date"],
                task_id=task_id,
                plan_id=plan.id,
                pinned=True,
            )
            day_plan = day_plans[entry_day]
            day_plan.items.append(item)
            if status == "done":
                day_plan.completed_minutes += minutes
            else:
                day_plan.planned_minutes += minutes

    open_tasks = [
        task
        for task in all_tasks
        if task.status == "open"
        and task.plan_id is None
        and task.id not in fixed_task_ids
        and task.id not in excluded
    ]
    unscheduled: list[dict] = []
    for task in sorted(open_tasks, key=lambda item: _task_sort_key(item, today_date)):
        estimated = task.estimated_minutes or DEFAULT_TASK_MINUTES
        if estimated <= 0:
            estimated = DEFAULT_TASK_MINUTES
        due = date.fromisoformat(task.due_on) if task.due_on else None
        if due is not None and due > end_date:
            continue
        if due is None or due <= today_date:
            search_start = max(start_date, today_date)
        else:
            search_start = max(start_date, due)
        if search_start > end_date:
            continue
        search_end = end_date
        selected: date | None = None
        cursor = search_start
        while cursor <= search_end:
            day_plan = day_plans[cursor]
            if (
                day_plan.planned_minutes + estimated <= day_plan.available_minutes
                and len(day_plan.items) < max_items_per_day
            ):
                selected = cursor
                break
            cursor += timedelta(days=1)
        if selected is None:
            unscheduled.append(
                {
                    "task_id": task.id,
                    "course": task.course,
                    "title": task.title,
                    "due_on": task.due_on,
                    "estimated_minutes": estimated,
                    "priority": task.priority,
                    "reason": "空き時間または1日の上限に収まりません",
                }
            )
            continue
        item = AgendaItem(
            id=f"task:{task.id}",
            source="task",
            course=task.course,
            title=task.title,
            date=selected.isoformat(),
            kind="task",
            priority=task.priority,
            estimated_minutes=estimated,
            status=task.status,
            due_on=task.due_on,
            task_id=task.id,
            overdue=bool(due and due < today_date),
        )
        day_plans[selected].items.append(item)
        day_plans[selected].planned_minutes += estimated

    for day_plan in day_plans.values():
        day_plan.items.sort(key=_item_sort_key)

    days_output = [day_plans[day].to_dict() for day in sorted(day_plans)]
    today_items = day_plans[today_date].to_dict()["items"] if today_date in day_plans else []
    for day_plan in day_plans.values():
        if day_plan.overbooked:
            warnings.append(
                f"{day_plan.date} は {day_plan.planned_minutes} 分の予定で、"
                f"学習可能時間 {day_plan.available_minutes} 分を超えています。"
            )
    if unscheduled:
        warnings.append(
            f"{len(unscheduled)} 件のタスクが空き時間に収まらず未配置です。"
            "学習可能時間を増やすか、期限を見直してください。"
        )

    return {
        "timezone": "Asia/Tokyo",
        "today": today_date.isoformat(),
        "range": {
            "from": start_date.isoformat(),
            "to": end_date.isoformat(),
            "days": days_value,
        },
        "default_minutes": default_value,
        "days": days_output,
        "today_items": today_items,
        "unscheduled": unscheduled,
        "exams": _exams(store, today_date, plans),
        "warnings": warnings,
    }


def carryover_tasks(
    store: StudyStore,
    *,
    today: str | date | None = None,
    days: int = 7,
    default_minutes: int = DEFAULT_DAILY_MINUTES,
    max_per_day: int = MAX_CARRY_PER_DAY,
    max_total: int = MAX_CARRY_TOTAL,
) -> dict:
    today_date = parse_day(today, "today", default=today_tokyo())
    try:
        days_value = int(days)
        per_day_value = int(max_per_day)
        total_value = int(max_total)
    except (TypeError, ValueError) as e:
        raise StudyError("days / max_per_day / max_total は整数で指定してください") from e
    if not 1 <= days_value <= MAX_RANGE_DAYS:
        raise StudyError(f"days は 1-{MAX_RANGE_DAYS} で指定してください")
    if per_day_value < 1:
        raise StudyError("max_per_day は 1 以上で指定してください")
    if total_value < 1:
        raise StudyError("max_total は 1 以上で指定してください")
    start_date = today_date + timedelta(days=1)
    end_date = start_date + timedelta(days=days_value - 1)

    open_tasks = store.list_tasks(status="open", limit=10000)
    all_candidates = [
        task
        for task in open_tasks
        if not task.plan_id
        and task.due_on
        and date.fromisoformat(task.due_on) < today_date
    ]
    all_candidates.sort(key=lambda task: _task_sort_key(task, today_date))
    candidates = all_candidates[:total_value]
    remaining = len(all_candidates) - len(candidates)
    overdue_ids = {task.id for task in all_candidates}

    base = build_agenda(
        store,
        today=today_date,
        start=start_date,
        days=days_value,
        default_minutes=default_minutes,
        exclude_task_ids=overdue_ids,
    )
    day_plans = {
        date.fromisoformat(day["date"]): {
            "available_minutes": day["available_minutes"],
            "planned_minutes": day["planned_minutes"],
            "item_count": len(day["items"]),
            "carried_count": 0,
        }
        for day in base["days"]
    }

    moved: list[dict] = []
    skipped: list[dict] = []
    for task in candidates:
        estimated = task.estimated_minutes or DEFAULT_TASK_MINUTES
        selected: date | None = None
        cursor = start_date
        while cursor <= end_date:
            slot = day_plans[cursor]
            if (
                slot["carried_count"] < per_day_value
                and slot["planned_minutes"] + estimated <= slot["available_minutes"]
            ):
                selected = cursor
                break
            cursor += timedelta(days=1)
        if selected is None:
            skipped.append(
                {
                    "task_id": task.id,
                    "course": task.course,
                    "title": task.title,
                    "due_on": task.due_on,
                    "reason": "翌日以降の空き時間に収まりません",
                }
            )
            continue
        updated = store.move_task_due(
            task.id,
            to_due=selected,
            reason=f"planning carryover from {today_date.isoformat()}",
        )
        slot = day_plans[selected]
        slot["planned_minutes"] += estimated
        slot["item_count"] += 1
        slot["carried_count"] += 1
        moved.append(
            {
                "task_id": updated.id,
                "course": updated.course,
                "title": updated.title,
                "from_due": task.due_on,
                "to_due": updated.due_on,
                "estimated_minutes": estimated,
            }
        )

    warnings: list[str] = []
    if remaining:
        warnings.append(
            f"上限 {total_value} 件を超える期限切れタスクが {remaining} 件残っています。"
        )
    if any(
        task.plan_id
        and task.plan_date
        and date.fromisoformat(task.plan_date) <= today_date
        for task in open_tasks
    ):
        warnings.append("計画タスクは study plan replan で調整してください。")

    return {
        "timezone": "Asia/Tokyo",
        "today": today_date.isoformat(),
        "range": {"from": start_date.isoformat(), "to": end_date.isoformat()},
        "moved": moved,
        "skipped": skipped,
        "remaining_overdue": remaining,
        "warnings": warnings,
    }


def daily_review(
    store: StudyStore,
    *,
    today: str | date | None = None,
    default_minutes: int = DEFAULT_DAILY_MINUTES,
    save: bool = True,
) -> dict:
    today_date = parse_day(today, "today", default=today_tokyo())
    agenda = build_agenda(
        store,
        today=today_date,
        days=1,
        default_minutes=default_minutes,
    )
    analytics = analyze(store, days=1, today=today_date)
    tomorrow = build_agenda(
        store,
        today=today_date,
        start=today_date + timedelta(days=1),
        days=1,
        default_minutes=default_minutes,
    )
    all_tasks = store.list_tasks(limit=10000)
    completed = [
        task.to_dict()
        for task in all_tasks
        if task.status == "done" and completed_on_tokyo(task.completed_at) == today_date
    ]
    open_items = [
        item for item in agenda["today_items"] if item["status"] in ("open", "planned")
    ]
    manual_overdue = [
        task
        for task in all_tasks
        if task.status == "open"
        and task.plan_id is None
        and task.due_on
        and date.fromisoformat(task.due_on) < today_date
    ]
    plan_tasks = [
        task
        for task in all_tasks
        if task.status == "open"
        and task.plan_id is not None
        and task.plan_date
        and date.fromisoformat(task.plan_date) <= today_date
    ]
    day_plan = agenda["days"][0]
    recommendations: list[str] = []
    if analytics["totals"]["sessions"] == 0:
        recommendations.append("今日の学習セッションが未記録です。振り返り前に記録してください。")
    if completed:
        recommendations.append(f"完了タスクは {len(completed)} 件です。")
    if open_items:
        recommendations.append(f"未完了の予定が {len(open_items)} 件あります。")
    if manual_overdue:
        recommendations.append(
            f"期限切れの手動タスクが {len(manual_overdue)} 件あります。planning carry を検討してください。"
        )
    if plan_tasks:
        recommendations.append(
            f"計画タスクが {len(plan_tasks)} 件残っています。必要なら study plan replan で再計算してください。"
        )
    if day_plan["overbooked"]:
        recommendations.append("今日の予定が学習可能時間を超えています。優先度の低いタスクを翌日へ回してください。")
    if agenda["unscheduled"]:
        recommendations.append(
            f"今日の空き時間に収まらないタスクが {len(agenda['unscheduled'])} 件あります。"
        )
    if not recommendations:
        recommendations.append("今日の計画は大きな遅れなく進んでいます。")

    summary = {
        "timezone": "Asia/Tokyo",
        "date": today_date.isoformat(),
        "available_minutes": day_plan["available_minutes"],
        "planned_minutes": day_plan["planned_minutes"],
        "actual_minutes": analytics["totals"]["minutes"],
        "actual_pages": analytics["totals"]["pages"],
        "sessions": analytics["totals"]["sessions"],
        "completed": completed,
        "open_items": open_items,
        "overdue_tasks": [task.to_dict() for task in manual_overdue],
        "plan_tasks": [task.to_dict() for task in plan_tasks],
        "unscheduled": agenda["unscheduled"],
        "tomorrow": tomorrow["days"][0]["items"][:5],
        "analytics": analytics,
        "recommendations": recommendations,
    }
    if save:
        review = store.add_review(
            kind="daily",
            review_date=today_date,
            period_start=today_date,
            period_end=today_date,
            summary=summary,
        )
        summary = {**summary, "review_id": review.id}
    return summary


def weekly_review(
    store: StudyStore,
    *,
    week_start: str | date | None = None,
    today: str | date | None = None,
    default_minutes: int = DEFAULT_DAILY_MINUTES,
    save: bool = True,
) -> dict:
    today_date = parse_day(today, "today", default=today_tokyo())
    start_date = parse_day(week_start, "week_start", default=week_start_for(today_date))
    if start_date > today_date:
        raise StudyError("未来の週はレビューできません")
    end_date = start_date + timedelta(days=6)
    analytics = analyze(store, days=7, today=end_date)
    default_value = _validate_minutes(default_minutes, "default_minutes")
    capacity = _capacity_map(store, start_date, end_date, default_value)

    all_tasks = store.list_tasks(limit=10000)
    week_tasks = [
        task
        for task in all_tasks
        if task.due_on and start_date.isoformat() <= task.due_on <= end_date.isoformat()
    ]
    completed = [
        task.to_dict()
        for task in all_tasks
        if task.status == "done"
        and completed_on_tokyo(task.completed_at) is not None
        and start_date <= completed_on_tokyo(task.completed_at) <= end_date
    ]
    open_week = [task.to_dict() for task in week_tasks if task.status == "open"]
    overdue = [
        task.to_dict()
        for task in all_tasks
        if task.status == "open"
        and task.plan_id is None
        and task.due_on
        and date.fromisoformat(task.due_on) < today_date
    ]
    plans = store.list_plans(active_only=True, limit=1000)
    plan_items = []
    for plan in plans:
        for entry in plan.plan.get("days", []):
            if start_date.isoformat() <= entry.get("date", "") <= end_date.isoformat():
                plan_items.append(
                    {
                        "plan_id": plan.id,
                        "course": plan.course,
                        "date": entry.get("date"),
                        "kind": entry.get("kind"),
                        "pages": entry.get("pages", 0),
                        "estimated_minutes": entry.get("estimated_minutes", 0),
                    }
                )
    planned_count = len(completed) + len(open_week)
    adherence = round(len(completed) / planned_count * 100, 1) if planned_count else 0.0
    recommendations: list[str] = []
    if analytics["totals"]["sessions"] == 0:
        recommendations.append("今週の学習セッションが未記録です。")
    if overdue:
        recommendations.append(
            f"未完了の期限切れタスクが {len(overdue)} 件あります。翌週に繰り越してください。"
        )
    if plan_items and not completed:
        recommendations.append("計画はありますが、完了タスクがありません。計画の負荷を見直してください。")
    if open_week:
        recommendations.append("未完了タスクが残っています。翌週の計画に反映してください。")
    if not recommendations:
        recommendations.append("今週の計画と実績に大きな差はありません。")

    summary = {
        "timezone": "Asia/Tokyo",
        "week_start": start_date.isoformat(),
        "week_end": end_date.isoformat(),
        "default_minutes": default_value,
        "available_minutes": sum(capacity.values()),
        "sessions": analytics["totals"]["sessions"],
        "minutes": analytics["totals"]["minutes"],
        "pages": analytics["totals"]["pages"],
        "study_days": analytics["totals"]["study_days"],
        "completed": completed,
        "open_week": open_week,
        "overdue": overdue,
        "plan_items": plan_items,
        "planned_count": planned_count,
        "completed_count": len(completed),
        "adherence": adherence,
        "analytics": analytics,
        "recommendations": recommendations,
    }
    if save:
        review = store.add_review(
            kind="weekly",
            review_date=end_date,
            period_start=start_date,
            period_end=end_date,
            summary=summary,
        )
        summary = {**summary, "review_id": review.id}
    return summary


def list_reviews(store: StudyStore, *, kind: str | None = None, limit: int = 50) -> dict:
    reviews = store.list_reviews(kind=kind, limit=limit)
    return {"reviews": [review.to_dict() for review in reviews]}

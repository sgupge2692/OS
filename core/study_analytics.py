"""学習記録の決定論的分析。

`study.db` を読み取り、期間内の学習量、タスク、試験、計画不足を集計する。
DB の変更は行わない。分析結果は断定ではなく、次の行動を決める材料として扱う。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from core.study import StudyError, StudyStore

MAX_SESSIONS = 10000
MAX_TASKS = 10000
MAX_RECOMMENDATIONS = 6


def _parse_date(value: str | date | None, field_name: str) -> date:
    if value is None:
        return date.today()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as e:
        raise StudyError(f"{field_name} は YYYY-MM-DD で指定してください: {value}") from e


def _pages(session) -> int:
    if session.start_page is None or session.end_page is None:
        return 0
    return max(0, int(session.end_page) - int(session.start_page) + 1)


def _task_dict(task) -> dict:
    return {
        "id": task.id,
        "course": task.course,
        "title": task.title,
        "due_on": task.due_on,
        "status": task.status,
    }


def _completed_on(task) -> str | None:
    if not task.completed_at:
        return None
    return str(task.completed_at)[:10]


def _streak(dates: set[str], today: date) -> int:
    cursor = today
    if cursor.isoformat() not in dates:
        cursor -= timedelta(days=1)
    count = 0
    while cursor.isoformat() in dates:
        count += 1
        cursor -= timedelta(days=1)
    return count


def analyze(
    store: StudyStore,
    *,
    days: int = 7,
    course: str | None = None,
    today: str | date | None = None,
) -> dict:
    try:
        days_value = int(days)
    except (TypeError, ValueError) as e:
        raise StudyError("days は整数で指定してください") from e
    if not 1 <= days_value <= 3650:
        raise StudyError("days は 1-3650 で指定してください")

    today_date = _parse_date(today, "today")
    start_date = today_date - timedelta(days=days_value - 1)
    course_value = str(course).strip() if course else None

    sessions = store.list_sessions(
        course=course_value,
        since=start_date,
        limit=MAX_SESSIONS,
    )
    sessions = [
        session
        for session in sessions
        if start_date <= date.fromisoformat(session.studied_on) <= today_date
    ]

    daily: dict[str, dict] = {}
    cursor = start_date
    while cursor <= today_date:
        daily[cursor.isoformat()] = {
            "date": cursor.isoformat(),
            "sessions": 0,
            "minutes": 0,
            "pages": 0,
        }
        cursor += timedelta(days=1)

    by_course: dict[str, dict] = defaultdict(
        lambda: {"sessions": 0, "minutes": 0, "pages": 0}
    )
    for session in sessions:
        day = daily.setdefault(
            session.studied_on,
            {"date": session.studied_on, "sessions": 0, "minutes": 0, "pages": 0},
        )
        pages = _pages(session)
        day["sessions"] += 1
        day["minutes"] += int(session.minutes)
        day["pages"] += pages
        item = by_course[session.course]
        item["sessions"] += 1
        item["minutes"] += int(session.minutes)
        item["pages"] += pages

    total_minutes = sum(item["minutes"] for item in by_course.values())
    total_pages = sum(item["pages"] for item in by_course.values())
    study_days = len({session.studied_on for session in sessions})
    course_items = [
        {
            "course": name,
            **item,
            "share": round(item["minutes"] / total_minutes * 100, 1) if total_minutes else 0.0,
        }
        for name, item in sorted(
            by_course.items(), key=lambda pair: (-pair[1]["minutes"], pair[0])
        )
    ]

    streak_sessions = store.list_sessions(
        course=course_value,
        since=today_date - timedelta(days=365),
        limit=MAX_SESSIONS,
    )
    streak_dates = {
        session.studied_on
        for session in streak_sessions
        if date.fromisoformat(session.studied_on) <= today_date
    }
    streak_days = _streak(streak_dates, today_date)

    tasks = store.list_tasks(course=course_value, limit=MAX_TASKS)
    open_tasks = [task for task in tasks if task.status == "open"]
    overdue = [
        task for task in open_tasks if task.due_on and task.due_on < today_date.isoformat()
    ]
    due_today = [task for task in open_tasks if task.due_on == today_date.isoformat()]
    upcoming = [
        task
        for task in open_tasks
        if task.due_on
        and today_date.isoformat() < task.due_on
        <= (today_date + timedelta(days=7)).isoformat()
    ]
    no_due = [task for task in open_tasks if not task.due_on]
    completed_in_period = [
        task
        for task in tasks
        if task.status == "done"
        and _completed_on(task) is not None
        and start_date.isoformat() <= _completed_on(task) <= today_date.isoformat()
    ]

    exams = store.list_exams(
        course=course_value,
        upcoming_only=True,
        today=today_date,
    )
    plans = store.list_plans(course=course_value, active_only=True, limit=100)
    plans_by_course: dict[str, list] = defaultdict(list)
    for plan in plans:
        plans_by_course[plan.course].append(plan)

    exam_items = []
    for exam in exams:
        matching = plans_by_course.get(exam.course, [])
        shortfall = sum(
            int(plan.plan.get("shortfall_pages", 0) or 0) for plan in matching
        )
        exam_items.append(
            {
                "id": exam.id,
                "course": exam.course,
                "exam_on": exam.exam_on,
                "title": exam.title,
                "days_left": (date.fromisoformat(exam.exam_on) - today_date).days,
                "has_plan": bool(matching),
                "shortfall_pages": shortfall,
            }
        )

    plan_items = [
        {
            "id": plan.id,
            "course": plan.course,
            "material": plan.material,
            "exam_on": plan.exam_on,
            "revision": plan.revision,
            "study_days": int(plan.plan.get("study_days", 0) or 0),
            "review_days": int(plan.plan.get("review_days", 0) or 0),
            "shortfall_pages": int(plan.plan.get("shortfall_pages", 0) or 0),
        }
        for plan in plans
    ]

    recommendations: list[str] = []
    if not sessions:
        recommendations.append(
            "期間内に学習記録がありません。まず1セッション記録してください。"
        )
    if overdue:
        recommendations.append(
            f"期限切れタスクが {len(overdue)} 件あります。完了するか繰り越してください。"
        )
    for exam in exam_items[:3]:
        if exam["days_left"] > 30:
            continue
        if not exam["has_plan"]:
            recommendations.append(
                f"{exam['course']} の試験まで {exam['days_left']} 日。"
                "学習計画がありません。study plan create を検討してください。"
            )
        elif exam["shortfall_pages"] > 0:
            recommendations.append(
                f"{exam['course']} の試験まで {exam['days_left']} 日。"
                f"{exam['shortfall_pages']} ページ不足しています。"
            )
    if days_value >= 3:
        target_days = min(days_value, 5)
        if study_days < target_days and sessions:
            recommendations.append(
                f"期間内の学習日数は {study_days} 日です。まず週 {target_days} 日を目標にしてください。"
            )
    active_courses = {item["course"] for item in course_items}
    attention_courses = {
        task.course for task in open_tasks
    } | {exam["course"] for exam in exam_items}
    for name in sorted(attention_courses - active_courses):
        recommendations.append(
            f"{name} は未完了タスクまたは試験がありますが、期間内の学習記録がありません。"
        )
    if not recommendations:
        recommendations.append(
            "大きな遅れはありません。次の計画と復習日を確認してください。"
        )

    warnings: list[str] = []
    if len(sessions) >= MAX_SESSIONS:
        warnings.append("セッションが多いため一部のみ集計しています。")
    if no_due:
        warnings.append(
            f"期限なしの未完了タスクが {len(no_due)} 件あります。期限切れ判定の対象外です。"
        )

    return {
        "period": {
            "from": start_date.isoformat(),
            "to": today_date.isoformat(),
            "days": days_value,
        },
        "course": course_value,
        "totals": {
            "sessions": len(sessions),
            "minutes": total_minutes,
            "pages": total_pages,
            "study_days": study_days,
            "streak_days": streak_days,
            "avg_minutes_per_study_day": (
                round(total_minutes / study_days, 1) if study_days else 0.0
            ),
        },
        "by_course": course_items,
        "daily": [daily[key] for key in sorted(daily)],
        "tasks": {
            "open": len(open_tasks),
            "completed_in_period": len(completed_in_period),
            "overdue": [_task_dict(task) for task in overdue],
            "due_today": [_task_dict(task) for task in due_today],
            "upcoming": [_task_dict(task) for task in upcoming],
            "no_due": len(no_due),
        },
        "exams": exam_items,
        "plans": plan_items,
        "recommendations": recommendations[:MAX_RECOMMENDATIONS],
        "warnings": warnings,
    }

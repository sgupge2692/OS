"""今日の情報を横断集約する読み取り専用アシスタント。"""

from __future__ import annotations

import sqlite3
from datetime import date

from core.config import Settings
from core.gui_data import career_page, fitness_page
from core.personal_insights import PersonalInsightsError, generate_personal_insights
from core.planning import build_agenda, today_tokyo
from core.study import StudyError, StudyStore
from core.study_analytics import analyze

PRIORITY_RANK = {"high": 30, "normal": 10, "low": 0}
KIND_RANK = {
    "interview": 80,
    "exam": 70,
    "career_deadline": 60,
    "assignment": 50,
    "review": 40,
    "task": 35,
    "plan": 30,
}
SECTION_LABELS = {
    "today": "今日の学習",
    "reviews": "復習予定",
    "exams": "試験",
    "assignments": "課題締切",
    "career": "就活",
    "fitness": "筋トレ",
    "development": "開発Issue",
    "goals": "目標",
}


def _days_left(value: str | None, today: date) -> int | None:
    if not value:
        return None
    try:
        return (date.fromisoformat(value[:10]) - today).days
    except ValueError:
        return None


def _score(item: dict) -> int:
    days = item.get("days_left")
    score = 0
    if item.get("overdue"):
        score += 1000
    elif days is not None:
        if days <= 0:
            score += 800
        elif days == 1:
            score += 500
        elif days <= 3:
            score += 300
        elif days <= 7:
            score += 150
        else:
            score += 50
    score += PRIORITY_RANK.get(item.get("priority", "normal"), 10)
    score += KIND_RANK.get(item.get("kind", ""), 0)
    estimated = item.get("estimated_minutes") or 0
    score += min(20, int(estimated) // 10)
    return score


def _study_item(item: dict, today: date) -> dict:
    due = item.get("due_on")
    return {
        "id": item.get("id"),
        "kind": item.get("kind", "task"),
        "title": item.get("title", ""),
        "course": item.get("course"),
        "date": item.get("date"),
        "due_on": due,
        "days_left": _days_left(due, today),
        "priority": item.get("priority", "normal"),
        "estimated_minutes": item.get("estimated_minutes", 0),
        "status": item.get("status"),
        "overdue": bool(item.get("overdue")),
        "source": "study",
    }


def _assignment_item(task, today: date) -> dict:
    return {
        "id": f"task:{task.id}",
        "kind": "assignment",
        "title": task.title,
        "course": task.course,
        "date": task.due_on,
        "due_on": task.due_on,
        "days_left": _days_left(task.due_on, today),
        "priority": task.priority,
        "estimated_minutes": task.estimated_minutes or 0,
        "status": task.status,
        "overdue": bool(task.due_on and task.due_on < today.isoformat()),
        "source": "study",
    }


def _exam_item(exam: dict) -> dict:
    return {
        "id": f"exam:{exam.get('id')}",
        "kind": "exam",
        "title": exam.get("title") or f"{exam.get('course')} の試験",
        "course": exam.get("course"),
        "date": exam.get("exam_on"),
        "due_on": exam.get("exam_on"),
        "days_left": exam.get("days_left"),
        "priority": "high",
        "estimated_minutes": 0,
        "status": "upcoming",
        "overdue": False,
        "source": "study",
    }


def _career_items(data: dict, today: date) -> list[dict]:
    items: list[dict] = []
    terminal = {"OFFER", "REJECTED", "WITHDRAWN"}
    for row in data.get("applications") or []:
        due = row.get("es_deadline")
        if not due or row.get("status") in terminal:
            continue
        items.append(
            {
                "id": f"career:{row.get('id')}:{due}",
                "kind": "career_deadline",
                "title": f"ES提出: {row.get('company')} / {row.get('role')}",
                "company": row.get("company"),
                "role": row.get("role"),
                "date": due,
                "due_on": due,
                "days_left": _days_left(due, today),
                "priority": "high",
                "estimated_minutes": 0,
                "status": row.get("status"),
                "overdue": bool(due and due < today.isoformat()),
                "source": "career",
            }
        )
    for row in data.get("interviews") or []:
        scheduled = row.get("scheduled_at") or ""
        due = scheduled[:10] or None
        items.append(
            {
                "id": f"interview:{scheduled}:{row.get('company')}",
                "kind": "interview",
                "title": f"面接: {row.get('company')} / {row.get('role')}",
                "company": row.get("company"),
                "role": row.get("role"),
                "date": due,
                "due_on": due,
                "time": scheduled[11:16],
                "days_left": _days_left(due, today),
                "priority": "high",
                "estimated_minutes": 0,
                "status": row.get("status"),
                "overdue": False,
                "source": "career",
            }
        )
    for row in data.get("tasks") or []:
        if row.get("status") != "open":
            continue
        due = row.get("due_on")
        days = _days_left(due, today)
        if days is not None and days > 14:
            continue
        items.append(
            {
                "id": f"career-task:{row.get('title')}:{due}",
                "kind": "task",
                "title": row.get("title", ""),
                "date": due,
                "due_on": due,
                "days_left": days,
                "priority": row.get("priority", "normal"),
                "estimated_minutes": row.get("estimated_minutes") or 0,
                "status": row.get("status"),
                "overdue": bool(due and due < today.isoformat()),
                "source": "career",
            }
        )
    return items


def _unique_items(items: list[dict]) -> list[dict]:
    seen: set[str] = set()
    unique: list[dict] = []
    for item in items:
        key = str(item.get("id") or f"{item.get('kind')}:{item.get('title')}:{item.get('date')}")
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _sort_priority(items: list[dict]) -> list[dict]:
    unique = _unique_items(items)
    for item in unique:
        item["score"] = _score(item)
    return sorted(
        unique,
        key=lambda item: (
            -int(item["score"]),
            item.get("date") or "9999-12-31",
            item.get("title") or "",
        ),
    )


class DailyAssistant:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build(self, *, today: str | date | None = None) -> dict:
        if isinstance(today, date):
            day = today
        elif today:
            day = date.fromisoformat(today)
        else:
            day = today_tokyo()
        day_text = day.isoformat()
        result: dict = {
            "date": day_text,
            "timezone": "Asia/Tokyo",
            "sections": [],
            "priority": [],
            "metrics": {
                "planned_minutes": 0,
                "available_minutes": 0,
                "today_items": 0,
                "open_assignments": 0,
                "upcoming_exams": 0,
                "upcoming_interviews": 0,
                "career_tasks": 0,
            },
            "recommendations": [],
            "warnings": [],
            "improvement": {
                "available": False,
                "recommended_focus_minutes": None,
                "focus_evidence": [],
                "suggestions": [],
                "data_gaps": [],
                "limitations": [],
            },
        }
        all_items: list[dict] = []

        study_path = self.settings.data_root / "study.db"
        today_items: list[dict] = []
        reviews: list[dict] = []
        exams: list[dict] = []
        assignments: list[dict] = []
        if study_path.exists():
            try:
                store = StudyStore(study_path, readonly=True)
                agenda = build_agenda(store, today=day_text, days=7, default_minutes=120)
                analytics = analyze(store, days=7, today=day_text)
                result["warnings"].extend(agenda.get("warnings") or [])
                result["warnings"].extend(analytics.get("warnings") or [])
                result["recommendations"] = list(analytics.get("recommendations") or [])
                result["metrics"]["planned_minutes"] = (
                    sum(
                        item.get("estimated_minutes", 0)
                        for item in agenda["today_items"]
                        if item.get("status") != "done"
                    )
                    if agenda["today_items"]
                    else 0
                )
                result["metrics"]["available_minutes"] = int(
                    (agenda.get("days") or [{}])[0].get("available_minutes", 0)
                )
                for raw in agenda.get("today_items") or []:
                    item = _study_item(raw, day)
                    if item["kind"] == "review":
                        reviews.append(item)
                    else:
                        today_items.append(item)
                for raw in agenda.get("exams") or []:
                    if raw.get("days_left") is not None and raw["days_left"] <= 30:
                        exams.append(_exam_item(raw))
                for task in store.list_tasks(status="open", limit=1000):
                    days = _days_left(task.due_on, day)
                    if days is not None and days <= 7:
                        assignments.append(_assignment_item(task, day))
            except (StudyError, sqlite3.Error) as exc:
                result["warnings"].append(f"学習データを読み取れませんでした: {exc}")
            study_available = True
        else:
            study_available = False

        career = career_page(self.settings, today=day_text)
        fitness = fitness_page(self.settings, today=day_text)
        career_items = _career_items(career, day) if career.get("available") else []
        if career.get("error"):
            result["warnings"].append(f"就活データを読み取れませんでした: {career['error']}")
        if fitness.get("error"):
            result["warnings"].append(f"フィットネスデータを読み取れませんでした: {fitness['error']}")

        result["metrics"]["today_items"] = len(today_items)
        result["metrics"]["open_assignments"] = len(assignments)
        result["metrics"]["upcoming_exams"] = len(exams)
        result["metrics"]["upcoming_interviews"] = sum(
            1 for item in career_items if item["kind"] == "interview"
        )
        result["metrics"]["career_tasks"] = sum(
            1 for item in career_items if item["kind"] == "task"
        )

        all_items.extend(today_items)
        all_items.extend(reviews)
        all_items.extend(exams)
        all_items.extend(assignments)
        all_items.extend(career_items)
        unique_items = _unique_items(all_items)
        result["priority"] = _sort_priority(unique_items)[:8]

        result["sections"] = [
            {
                "key": "today",
                "label": SECTION_LABELS["today"],
                "available": study_available,
                "reason": None if study_available else "study.db はまだありません。",
                "items": today_items,
            },
            {
                "key": "reviews",
                "label": SECTION_LABELS["reviews"],
                "available": study_available,
                "reason": None if study_available else "study.db はまだありません。",
                "items": reviews,
            },
            {
                "key": "exams",
                "label": SECTION_LABELS["exams"],
                "available": study_available,
                "reason": None if study_available else "study.db はまだありません。",
                "items": exams,
            },
            {
                "key": "assignments",
                "label": SECTION_LABELS["assignments"],
                "available": study_available,
                "reason": None if study_available else "study.db はまだありません。",
                "items": assignments,
            },
            {
                "key": "career",
                "label": SECTION_LABELS["career"],
                "available": bool(career.get("available")),
                "reason": None if career.get("available") else "career.db はまだありません。",
                "items": career_items,
            },
            {
                "key": "fitness",
                "label": SECTION_LABELS["fitness"],
                "available": False,
                "reason": "筋トレ予定のデータは未登録です。記録はフィットネス画面で確認できます。",
                "items": [],
            },
            {
                "key": "development",
                "label": SECTION_LABELS["development"],
                "available": False,
                "reason": "開発Issueのローカルデータは未登録です。",
                "items": [],
            },
            {
                "key": "goals",
                "label": SECTION_LABELS["goals"],
                "available": False,
                "reason": "目標データは未登録です。",
                "items": [],
            },
        ]
        result["metrics"]["total_priority_candidates"] = len(unique_items)
        result["metrics"]["overdue"] = sum(1 for item in unique_items if item.get("overdue"))
        result["improvement"] = self._improvement(day_text, result["warnings"])
        if result["improvement"]["available"]:
            result["recommendations"].extend(
                suggestion["title"] for suggestion in result["improvement"]["suggestions"]
            )
        result["recommendations"] = list(dict.fromkeys(result["recommendations"]))
        result["warnings"] = list(dict.fromkeys(result["warnings"]))
        return result

    def _improvement(self, today: str, warnings: list[str]) -> dict:
        empty = {
            "available": False,
            "recommended_focus_minutes": None,
            "focus_evidence": [],
            "suggestions": [],
            "data_gaps": [],
            "limitations": [],
        }
        try:
            insights = generate_personal_insights(
                self.settings.data_root, days=14, today=today
            )
        except (PersonalInsightsError, sqlite3.Error, ValueError) as exc:
            warnings.append(f"改善分析を読み取れませんでした: {exc}")
            return empty
        domains = insights.get("domains") or {}
        focus = domains.get("focus") or {}
        focus_minutes = None
        focus_evidence: list[str] = []
        if focus.get("status") == "ok":
            avg_minutes = (focus.get("metrics") or {}).get("avg_session_minutes")
            if avg_minutes is not None and float(avg_minutes) > 0:
                focus_minutes = int(round(float(avg_minutes)))
            focus_evidence = list(focus.get("evidence") or [])
        return {
            "available": any(item.get("status") == "ok" for item in domains.values()),
            "recommended_focus_minutes": focus_minutes,
            "focus_evidence": focus_evidence,
            "suggestions": list(insights.get("suggestions") or []),
            "data_gaps": list(insights.get("data_gaps") or []),
            "limitations": list(insights.get("limitations") or []),
        }


def format_daily(data: dict) -> str:
    metrics = data.get("metrics") or {}
    lines = [
        f"今日のブリーフィング {data.get('date')}",
        f"今日の学習: {metrics.get('today_items', 0)} 件 / "
        f"予定 {metrics.get('planned_minutes', 0)} 分 / "
        f"可能 {metrics.get('available_minutes', 0)} 分",
    ]
    priority = data.get("priority") or []
    lines.append("優先して確認すること:")
    if not priority:
        lines.append("  - 期限の近い項目はありません。")
    for item in priority:
        due = item.get("due_on") or "期限なし"
        suffix = "（期限切れ）" if item.get("overdue") else ""
        lines.append(
            f"  - [{item.get('kind')}] {item.get('title')} / {due}{suffix}"
        )
    for section in data.get("sections") or []:
        lines.append(f"{section.get('label')}:")
        if not section.get("available"):
            lines.append(f"  - 未登録（{section.get('reason')}）")
            continue
        items = section.get("items") or []
        if not items:
            lines.append("  - 予定はありません。")
            continue
        for item in items[:10]:
            lines.append(
                f"  - {item.get('title')} ({item.get('due_on') or item.get('date') or '期限なし'})"
            )
    improvement = data.get("improvement") or {}
    if improvement.get("available"):
        minutes = improvement.get("recommended_focus_minutes")
        if minutes:
            lines.append(f"推奨集中時間: {minutes} 分（集中記録の平均）")
        for suggestion in improvement.get("suggestions") or []:
            evidence = " / ".join(str(line) for line in suggestion.get("evidence") or [])
            lines.append(
                f"改善提案: {suggestion.get('title')}（根拠: {evidence}）"
            )
    for gap in improvement.get("data_gaps") or []:
        lines.append(f"データ不足: {gap.get('domain')}（{gap.get('reason')}）")
    for recommendation in data.get("recommendations") or []:
        lines.append(f"提案: {recommendation}")
    for warning in data.get("warnings") or []:
        lines.append(f"注意: {warning}")
    return "\n".join(lines)


def daily_explanation(data: dict) -> str:
    metrics = data.get("metrics") or {}
    lines = [
        f"{data.get('date')} の優先項目は {len(data.get('priority') or [])} 件です。",
        f"今日の学習 {metrics.get('today_items', 0)} 件、課題 {metrics.get('open_assignments', 0)} 件、"
        f"試験 {metrics.get('upcoming_exams', 0)} 件、面接 {metrics.get('upcoming_interviews', 0)} 件。",
    ]
    for item in (data.get("priority") or [])[:5]:
        suffix = "（期限切れ）" if item.get("overdue") else ""
        lines.append(f"- {item.get('title')} / {item.get('due_on') or item.get('date')}{suffix}")
    improvement = data.get("improvement") or {}
    if improvement.get("recommended_focus_minutes"):
        lines.append(
            f"推奨集中時間は {improvement['recommended_focus_minutes']} 分（直近の集中記録の平均）です。"
        )
    for suggestion in (improvement.get("suggestions") or [])[:3]:
        lines.append(f"改善案: {suggestion.get('title')} / {suggestion.get('action')}")
    unavailable = [
        section.get("label")
        for section in data.get("sections") or []
        if not section.get("available")
    ]
    if unavailable:
        lines.append("未登録: " + "、".join(str(label) for label in unavailable))
    return "\n".join(lines)

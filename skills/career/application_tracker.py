"""企業・応募・選考・TODOの Skill。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.career import UNSET, CareerError, CareerStore  # noqa: E402
from core.config import load_settings  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402

ACTIONS = (
    "company_add",
    "company_list",
    "company_show",
    "company_edit",
    "application_add",
    "application_list",
    "application_show",
    "application_status",
    "application_history",
    "application_edit",
    "task_add",
    "task_list",
    "task_done",
)


def _store(context: SkillContext) -> CareerStore:
    settings = context.settings or load_settings()
    return CareerStore(settings.data_root / "career.db")


@skill(
    "career.applications",
    "0.1.0",
    "企業・応募・選考ステータス・就活TODOを管理する",
    capabilities=("career", "company", "applications", "status", "tasks"),
    risk_level="low",
    input_schema={
        "action": "company_add/company_list/company_show/company_edit/"
        "application_add/application_list/application_show/"
        "application_status/application_history/application_edit/"
        "task_add/task_list/task_done",
        "company": "企業名 / 企業ID",
        "role": "職種（application_add・application_edit）",
        "status": "選考ステータス",
        "applied_on": "応募日 YYYY-MM-DD",
        "es_deadline": "ES期限 YYYY-MM-DD",
        "application": "応募ID",
        "title": "TODO内容",
        "due_on": "TODO期限 YYYY-MM-DD",
        "priority": "high/normal/low",
        "estimated_minutes": "見積時間(分)",
    },
    output_schema={
        "company": "企業",
        "companies": "企業一覧",
        "application": "応募",
        "applications": "応募一覧",
        "status_event": "選考イベント",
        "status_events": "選考履歴",
        "task": "TODO",
        "tasks": "TODO一覧",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action")
    if action not in ACTIONS:
        raise CareerError(f"不正な action です: {action}")
    store = _store(context)

    if action == "company_add":
        company = store.add_company(
            name=payload.get("name", ""),
            industry=payload.get("industry"),
            location=payload.get("location"),
            website=payload.get("website"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=company.to_dict())

    if action == "company_list":
        companies = store.list_companies(
            query=payload.get("query"),
            industry=payload.get("industry"),
        )
        return SkillResult(outputs={"companies": [company.to_dict() for company in companies]})

    if action == "company_show":
        company = store.resolve_company(payload.get("company", ""))
        applications = store.list_applications(company=company.id)
        deadlines = store.deadlines(days=int(payload.get("days", 30)), company=company.id)
        return SkillResult(
            outputs={
                "company": company.to_dict(),
                "applications": [application.to_dict() for application in applications],
                "deadlines": deadlines,
            }
        )

    if action == "company_edit":
        company = store.update_company(
            payload.get("company", ""),
            name=payload["name"] if "name" in payload else UNSET,
            industry=payload["industry"] if "industry" in payload else UNSET,
            location=payload["location"] if "location" in payload else UNSET,
            website=payload["website"] if "website" in payload else UNSET,
            notes=payload["notes"] if "notes" in payload else UNSET,
        )
        return SkillResult(outputs=company.to_dict())

    if action == "application_add":
        application = store.add_application(
            company=payload.get("company", ""),
            role=payload.get("role", ""),
            status=payload.get("status", "INTERESTED"),
            source=payload.get("source"),
            applied_on=payload.get("applied_on"),
            es_deadline=payload.get("es_deadline"),
            notes=payload.get("notes"),
            occurred_on=payload.get("occurred_on"),
        )
        return SkillResult(outputs=application.to_dict())

    if action == "application_list":
        applications = store.list_applications(
            company=payload.get("company"),
            status=payload.get("status"),
        )
        return SkillResult(
            outputs={"applications": [application.to_dict() for application in applications]}
        )

    if action == "application_show":
        application = store.resolve_application(payload.get("application", ""))
        events = store.list_status_events(application.id)
        interviews = store.list_interviews(application=application.id)
        questions = store.list_questions(application=application.id)
        tasks = store.list_tasks(application=application.id)
        return SkillResult(
            outputs={
                "application": application.to_dict(),
                "status_events": [event.to_dict() for event in events],
                "interviews": [interview.to_dict() for interview in interviews],
                "questions": [question.to_dict() for question in questions],
                "tasks": [task.to_dict() for task in tasks],
            }
        )

    if action == "application_status":
        application, event = store.change_status(
            payload.get("application", ""),
            payload.get("status", ""),
            occurred_on=payload.get("occurred_on", date.today()),
            note=payload.get("note"),
        )
        return SkillResult(
            outputs={"application": application.to_dict(), "status_event": event.to_dict()}
        )

    if action == "application_history":
        events = store.list_status_events(payload.get("application", ""))
        return SkillResult(
            outputs={"status_events": [event.to_dict() for event in events]}
        )

    if action == "application_edit":
        application = store.update_application(
            payload.get("application", ""),
            role=payload["role"] if "role" in payload else UNSET,
            source=payload["source"] if "source" in payload else UNSET,
            applied_on=payload["applied_on"] if "applied_on" in payload else UNSET,
            es_deadline=payload["es_deadline"] if "es_deadline" in payload else UNSET,
            notes=payload["notes"] if "notes" in payload else UNSET,
        )
        return SkillResult(outputs=application.to_dict())

    if action == "task_add":
        task = store.add_task(
            title=payload.get("title", ""),
            application=payload.get("application"),
            due_on=payload.get("due_on"),
            priority=payload.get("priority", "normal"),
            estimated_minutes=payload.get("estimated_minutes"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=task.to_dict())

    if action == "task_list":
        tasks = store.list_tasks(
            application=payload.get("application"),
            status=payload.get("status"),
            due_within=payload.get("due_within"),
            today=payload.get("today"),
        )
        return SkillResult(outputs={"tasks": [task.to_dict() for task in tasks]})

    return SkillResult(outputs=store.complete_task(payload.get("task", "")).to_dict())


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

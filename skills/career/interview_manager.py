"""面接日程・質問・逆質問の Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.career import UNSET, CareerError, CareerStore  # noqa: E402
from core.config import load_settings  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402

ACTIONS = (
    "interview_add",
    "interview_list",
    "interview_show",
    "interview_complete",
    "interview_cancel",
    "question_add",
    "question_list",
    "question_answer",
)


def _store(context: SkillContext) -> CareerStore:
    settings = context.settings or load_settings()
    return CareerStore(settings.data_root / "career.db")


@skill(
    "career.interviews",
    "0.1.0",
    "面接日程・質問・逆質問を管理する",
    capabilities=("career", "interview", "questions", "reverse_questions"),
    risk_level="low",
    input_schema={
        "action": "interview_add/interview_list/interview_show/"
        "interview_complete/interview_cancel/"
        "question_add/question_list/question_answer",
        "application": "応募ID",
        "scheduled_at": "面接日時（Asia/Tokyo）",
        "round": "回次",
        "format": "形式",
        "interview": "面接ID",
        "question": "質問内容",
        "kind": "asked/reverse",
        "answer": "回答",
        "status": "open/asked/answered",
    },
    output_schema={
        "interview": "面接",
        "interviews": "面接一覧",
        "question": "質問",
        "questions": "質問一覧",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action")
    if action not in ACTIONS:
        raise CareerError(f"不正な action です: {action}")
    store = _store(context)

    if action == "interview_add":
        interview = store.add_interview(
            application=payload.get("application", ""),
            scheduled_at=payload.get("scheduled_at", ""),
            round=payload.get("round"),
            format=payload.get("format"),
            location=payload.get("location"),
            interviewer=payload.get("interviewer"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=interview.to_dict())

    if action == "interview_list":
        interviews = store.list_interviews(
            application=payload.get("application"),
            upcoming=bool(payload.get("upcoming", False)),
            today=payload.get("today"),
            limit=int(payload.get("limit", 50)),
        )
        return SkillResult(
            outputs={"interviews": [interview.to_dict() for interview in interviews]}
        )

    if action == "interview_show":
        interview = store.resolve_interview(payload.get("interview", ""))
        questions = store.list_questions(application=interview.application_id)
        return SkillResult(
            outputs={
                "interview": interview.to_dict(),
                "questions": [
                    question.to_dict()
                    for question in questions
                    if question.interview_id == interview.id
                ],
            }
        )

    if action == "interview_complete":
        interview = store.set_interview_status(
            payload.get("interview", ""), "done", notes=payload.get("notes")
        )
        return SkillResult(outputs=interview.to_dict())

    if action == "interview_cancel":
        interview = store.set_interview_status(
            payload.get("interview", ""), "cancelled", notes=payload.get("notes")
        )
        return SkillResult(outputs=interview.to_dict())

    if action == "question_add":
        question = store.add_question(
            application=payload.get("application", ""),
            question=payload.get("question", ""),
            kind=payload.get("kind", "asked"),
            answer=payload.get("answer"),
            status=payload.get("status"),
            interview=payload.get("interview"),
        )
        return SkillResult(outputs=question.to_dict())

    if action == "question_list":
        questions = store.list_questions(
            application=payload.get("application"),
            kind=payload.get("kind"),
            status=payload.get("status"),
        )
        return SkillResult(outputs={"questions": [question.to_dict() for question in questions]})

    question = store.update_question(
        payload.get("question", ""),
        answer=payload["answer"] if "answer" in payload else UNSET,
        status=payload.get("status", "answered"),
    )
    return SkillResult(outputs=question.to_dict())


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

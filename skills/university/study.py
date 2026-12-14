"""学習記録・タスク・試験日の Skill。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import load_settings  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402
from core.study import StudyError, StudyStore  # noqa: E402

ACTIONS = (
    "log",
    "status",
    "task_add",
    "task_list",
    "task_done",
    "task_carry",
    "exam_add",
    "exam_list",
)


def _store(context: SkillContext) -> StudyStore:
    settings = context.settings or load_settings()
    return StudyStore(settings.data_root / "study.db")


@skill(
    "university.study",
    "0.1.0",
    "学習記録・タスク・試験日を管理する",
    capabilities=("university", "study", "progress", "tasks", "exams"),
    risk_level="low",
    input_schema={
        "action": "log/status/task_add/task_list/task_done/task_carry/exam_add/exam_list",
        "course": "科目（必須の action あり）",
        "minutes": "学習時間（log）",
        "studied_on": "学習日 YYYY-MM-DD（log）",
        "task_id": "タスクID（task_done）",
        "exam_on": "試験日 YYYY-MM-DD（exam_add）",
    },
    output_schema={"sessions": "学習記録", "tasks": "タスク", "exams": "試験"},
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action")
    if action not in ACTIONS:
        raise StudyError(f"不正な action です: {action}")
    store = _store(context)

    if action == "log":
        session = store.add_session(
            studied_on=payload.get("studied_on", date.today()),
            course=payload.get("course", ""),
            minutes=payload.get("minutes", 0),
            material=payload.get("material"),
            start_page=payload.get("start_page"),
            end_page=payload.get("end_page"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=session.to_dict())

    if action == "status":
        return SkillResult(
            outputs=store.summary(
                course=payload.get("course"),
                since=payload.get("since"),
            )
        )

    if action == "task_add":
        task = store.add_task(
            course=payload.get("course", ""),
            title=payload.get("title", ""),
            due_on=payload.get("due_on"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=task.to_dict())

    if action == "task_list":
        tasks = store.list_tasks(
            status=payload.get("status"),
            course=payload.get("course"),
            limit=int(payload.get("limit", 100)),
        )
        return SkillResult(outputs={"tasks": [task.to_dict() for task in tasks]})

    if action == "task_done":
        task_id = payload.get("task_id")
        if not task_id:
            raise StudyError("task_id は必須です")
        return SkillResult(outputs=store.complete_task(str(task_id)).to_dict())

    if action == "task_carry":
        carried = store.carryover_tasks(
            today=payload.get("today"),
            course=payload.get("course"),
        )
        return SkillResult(outputs={"carried": carried})

    if action == "exam_add":
        exam = store.add_exam(
            course=payload.get("course", ""),
            exam_on=payload.get("exam_on", ""),
            title=payload.get("title"),
            exam_range=payload.get("exam_range"),
            location=payload.get("location"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=exam.to_dict())

    exams = store.list_exams(
        course=payload.get("course"),
        upcoming_only=bool(payload.get("upcoming_only", False)),
        today=payload.get("today"),
    )
    return SkillResult(outputs={"exams": [exam.to_dict() for exam in exams]})


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]

"""Focus セッションと学習タスクの連携。

FocusStore と StudyStore を再利用し、学習タスクに紐付いた集中セッションの
開始・確認・学習履歴更新・未完了分の繰越を扱う。学習進捗は時間経過だけで
自動確定せず、終了後にユーザーが完了/未完了を明示確認する。
"""

from __future__ import annotations

from datetime import date

from core.focus import FocusError, FocusSession, FocusStore
from core.study import StudyError, StudyStore, StudyTask

DEFAULT_SESSION_MINUTES = 25
STUDY_OUTCOMES = ("completed", "not_completed", "carried_over")


class FocusStudyError(Exception):
    """Focus × Study 連携の入力・状態エラー。"""


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_carryover_date(value: str | date | None) -> str | None:
    if value is None or value == "":
        return None
    try:
        parsed = (
            value if isinstance(value, date) else date.fromisoformat(str(value))
        )
    except ValueError as e:
        raise FocusStudyError(f"carryover_date は YYYY-MM-DD で指定してください: {value}") from e
    return parsed.isoformat()


def _suggested_minutes(task: StudyTask, focus: FocusStore | None) -> int:
    if task.estimated_minutes:
        return int(task.estimated_minutes)
    if focus is not None:
        goal = focus.get_goal()
        if goal is not None:
            return int(goal.default_session_minutes)
    return DEFAULT_SESSION_MINUTES


def candidate_tasks(
    study: StudyStore,
    focus: FocusStore | None = None,
    *,
    query: str | None = None,
    limit: int = 100,
) -> list[dict]:
    if limit < 1 or limit > 1000:
        raise FocusStudyError("limit は 1〜1000 で指定してください")
    query_value = _clean(query)
    tasks = study.list_tasks(status="open", limit=1000)
    if query_value:
        needle = query_value.casefold()
        tasks = [
            task
            for task in tasks
            if needle in task.title.casefold()
            or needle in task.course.casefold()
            or task.id.startswith(query_value)
        ]
    return [
        {
            **task.to_dict(),
            "suggested_minutes": _suggested_minutes(task, focus),
        }
        for task in tasks[:limit]
    ]


def resolve_task(study: StudyStore, identifier: str) -> StudyTask:
    value = _clean(identifier)
    if not value:
        raise FocusStudyError("task_id または query は必須です")
    exact = study.get_task(value)
    if exact is not None:
        return exact
    open_tasks = study.list_tasks(status="open", limit=1000)
    by_prefix = [task for task in open_tasks if task.id.startswith(value)]
    if len(by_prefix) == 1:
        return by_prefix[0]
    if len(by_prefix) > 1:
        raise FocusStudyError("タスクIDの前方一致が複数あります。完全なIDを指定してください")
    needle = value.casefold()
    matches = [
        task
        for task in open_tasks
        if needle in task.title.casefold() or needle in task.course.casefold()
    ]
    if not matches:
        raise FocusStudyError(f"対象の未完了タスクが見つかりません: {value}")
    if len(matches) > 1:
        raise FocusStudyError("タスク候補が複数あります。task_id を指定してください")
    return matches[0]


def start_study_focus(
    study: StudyStore,
    focus: FocusStore,
    *,
    task_id: str | None = None,
    query: str | None = None,
    planned_minutes: int | None = None,
    started_on: str | date | None = None,
    started_at: str | None = None,
) -> dict:
    if task_id and query:
        raise FocusStudyError("task_id と query は同時に指定できません")
    identifier = task_id or query
    if not identifier:
        raise FocusStudyError("task_id または query のどちらかを指定してください")
    task = resolve_task(study, identifier)
    if task.status != "open":
        raise FocusStudyError(f"{task.status} のタスクでは開始できません: {task.id}")
    minutes = (
        int(planned_minutes)
        if planned_minutes is not None
        else _suggested_minutes(task, focus)
    )
    if minutes <= 0:
        raise FocusStudyError("planned_minutes は 1 以上で指定してください")
    try:
        session = focus.start_session(
            f"{task.course}: {task.title}",
            minutes,
            started_on=started_on,
            started_at=started_at,
            study_task_id=task.id,
        )
    except FocusError as e:
        raise FocusStudyError(str(e)) from e
    return {
        "session": session.to_dict(),
        "task": task.to_dict(),
        "suggested_minutes": _suggested_minutes(task, focus),
        "auto_completed": False,
    }


def _review_target(
    focus: FocusStore, session_id: str | None
) -> FocusSession:
    if session_id:
        session = focus.get_session(session_id)
    else:
        session = None
        for item in focus.list_sessions(limit=100):
            if item.study_task_id and item.status != "active":
                session = item
                break
        if session is None:
            raise FocusStudyError("学習タスクに紐付いた終了済みセッションがありません")
    if session.status == "active":
        raise FocusStudyError("進行中のセッションは先に終了してください")
    if not session.study_task_id:
        raise FocusStudyError("このセッションは学習タスクに紐付いていません")
    return session


def review_session(
    study: StudyStore,
    focus: FocusStore,
    *,
    session_id: str | None = None,
) -> dict:
    session = _review_target(focus, session_id)
    task = study.get_task(session.study_task_id or "")
    if task is None:
        raise FocusStudyError(f"リンクされた学習タスクが見つかりません: {session.study_task_id}")
    actual_minutes = int(session.actual_minutes or 0)
    baseline = int(task.estimated_minutes or session.planned_minutes)
    remaining_minutes = max(0, baseline - actual_minutes)
    study_session = (
        study.get_session(session.study_session_id)
        if session.study_session_id
        else None
    )
    interruptions = [
        item.to_dict()
        for item in focus.list_interruptions(session_id=session.id)
    ]
    history = [
        item.to_dict()
        for item in study.list_sessions(course=task.course, limit=5)
    ]
    return {
        "session": session.to_dict(),
        "task": task.to_dict(),
        "interruptions": interruptions,
        "study_session": study_session.to_dict() if study_session else None,
        "study_history": history,
        "actual_minutes": actual_minutes,
        "estimated_minutes": baseline,
        "remaining_minutes": remaining_minutes,
        "requires_user_confirmation": True,
        "auto_completed": False,
        "recorded": session.study_outcome is not None,
        "outcome": session.study_outcome,
    }


def finish_study_focus(
    study: StudyStore,
    focus: FocusStore,
    *,
    session_id: str | None = None,
    completed: bool | None,
    confirmed: bool = False,
    material: str | None = None,
    start_page: int | str | None = None,
    end_page: int | str | None = None,
    notes: str | None = None,
    carryover_date: str | date | None = None,
) -> dict:
    if not confirmed:
        raise FocusStudyError("学習履歴の更新には明示的な確認 (--confirm) が必要です")
    if completed is None:
        raise FocusStudyError("完了確認 (--completed / --not-completed) が必要です")
    review = review_session(study, focus, session_id=session_id)
    if review["recorded"]:
        raise FocusStudyError("このセッションの学習結果は既に確定しています")
    session_id_value = review["session"]["id"]
    task = study.get_task(review["task"]["id"])
    if task is None:
        raise FocusStudyError("リンクされた学習タスクが見つかりません")
    if task.status != "open":
        raise FocusStudyError(f"{task.status} のタスクは結果確定できません: {task.id}")

    carryover_value = _parse_carryover_date(carryover_date)
    if completed and carryover_value:
        raise FocusStudyError("完了確認と繰越先は同時に指定できません")
    if start_page is not None:
        try:
            start_value = int(start_page)
        except (TypeError, ValueError) as e:
            raise FocusStudyError("start_page は整数で指定してください") from e
        if start_value < 0:
            raise FocusStudyError("start_page は 0 以上で指定してください")
    if end_page is not None:
        try:
            end_value = int(end_page)
        except (TypeError, ValueError) as e:
            raise FocusStudyError("end_page は整数で指定してください") from e
        if end_value < 0:
            raise FocusStudyError("end_page は 0 以上で指定してください")
    if start_page is not None and end_page is not None and int(end_page) < int(start_page):
        raise FocusStudyError("end_page は start_page 以上で指定してください")

    actual_minutes = int(review["actual_minutes"])
    study_session = None
    if actual_minutes > 0:
        try:
            study_session = study.add_session(
                studied_on=review["session"]["started_on"],
                course=task.course,
                minutes=actual_minutes,
                material=material,
                start_page=start_page,
                end_page=end_page,
                notes=notes or f"Focus {session_id_value[:8]}: {task.title}",
            )
        except StudyError as e:
            raise FocusStudyError(str(e)) from e

    remaining_minutes = max(1, int(review["estimated_minutes"]) - actual_minutes)
    carryover = None
    if completed:
        try:
            updated_task = study.complete_task(task.id)
        except StudyError as e:
            raise FocusStudyError(str(e)) from e
        outcome = "completed"
    elif carryover_value:
        try:
            updated_task = study.carryover_task(
                task.id,
                to_due=carryover_value,
                remaining_minutes=remaining_minutes,
                reason=f"focus session {session_id_value}",
            )
        except StudyError as e:
            raise FocusStudyError(str(e)) from e
        carryover = {
            "task_id": updated_task.id,
            "to_due": updated_task.due_on,
            "remaining_minutes": remaining_minutes,
        }
        outcome = "carried_over"
    else:
        updated_task = task
        outcome = "not_completed"

    try:
        updated_focus = focus.record_study_result(
            session_id_value,
            study_session_id=study_session.id if study_session else None,
            outcome=outcome,
            carryover_task_id=updated_task.id if outcome == "carried_over" else None,
        )
    except FocusError as e:
        raise FocusStudyError(str(e)) from e
    return {
        "session": updated_focus.to_dict(),
        "task": updated_task.to_dict(),
        "study_session": study_session.to_dict() if study_session else None,
        "outcome": outcome,
        "confirmed": True,
        "auto_completed": False,
        "remaining_minutes": remaining_minutes,
        "carryover": carryover,
    }

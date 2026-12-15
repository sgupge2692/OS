"""就職活動の企業・応募・選考・面接・TODOの CLI。"""

from __future__ import annotations

import argparse
import json

from core.career import (
    PRIORITIES,
    QUESTION_KINDS,
    QUESTION_STATUSES,
    STATUSES,
    TASK_STATUSES,
    UNSET,
    CareerStore,
)
from core.config import Settings


def add_career_parser(sub: argparse._SubParsersAction) -> None:
    career = sub.add_parser("career", help="就職活動の企業・応募・選考・面接")
    career_sub = career.add_subparsers(dest="career_command", required=True)

    company = career_sub.add_parser("company", help="企業情報")
    company_sub = company.add_subparsers(dest="company_command", required=True)

    company_add = company_sub.add_parser("add", help="企業を登録する")
    company_add.add_argument("name", help="企業名")
    company_add.add_argument("--industry", help="業界")
    company_add.add_argument("--location", help="所在地")
    company_add.add_argument("--website", help="URL")
    company_add.add_argument("--notes", help="企業研究メモ")
    company_add.add_argument("--json", action="store_true", help="JSON で出力する")

    company_list = company_sub.add_parser("list", help="企業一覧・検索")
    company_list.add_argument("--query", help="企業名・業界・所在地の検索語")
    company_list.add_argument("--industry", help="業界で絞り込む")
    company_list.add_argument("--json", action="store_true", help="JSON で出力する")

    company_show = company_sub.add_parser("show", help="企業の詳細")
    company_show.add_argument("company", help="企業名 / 企業ID")
    company_show.add_argument("--json", action="store_true", help="JSON で出力する")

    company_edit = company_sub.add_parser("edit", help="企業情報を更新する")
    company_edit.add_argument("company", help="企業名 / 企業ID")
    company_edit.add_argument("--name", help="企業名")
    company_edit.add_argument("--industry", help="業界")
    company_edit.add_argument("--location", help="所在地")
    company_edit.add_argument("--website", help="URL")
    company_edit.add_argument("--notes", help="企業研究メモ")
    company_edit.add_argument("--json", action="store_true", help="JSON で出力する")

    applications = career_sub.add_parser("applications", help="応募・選考")
    applications_sub = applications.add_subparsers(
        dest="applications_command", required=True
    )

    application_add = applications_sub.add_parser("add", help="応募を登録する")
    application_add.add_argument("company", help="企業名 / 企業ID")
    application_add.add_argument("role", help="職種")
    application_add.add_argument(
        "--status", choices=STATUSES, default="INTERESTED", help="選考ステータス"
    )
    application_add.add_argument("--source", help="応募経路")
    application_add.add_argument("--applied-on", dest="applied_on", help="応募日 YYYY-MM-DD")
    application_add.add_argument("--es-deadline", dest="es_deadline", help="ES期限 YYYY-MM-DD")
    application_add.add_argument("--notes", help="メモ")
    application_add.add_argument("--date", help="初回ステータスの日付 (既定: 今日)")
    application_add.add_argument("--json", action="store_true", help="JSON で出力する")

    application_list = applications_sub.add_parser("list", help="応募一覧")
    application_list.add_argument("--company", help="企業で絞り込む")
    application_list.add_argument("--status", choices=STATUSES, help="ステータスで絞り込む")
    application_list.add_argument("--json", action="store_true", help="JSON で出力する")

    application_show = applications_sub.add_parser("show", help="応募の詳細")
    application_show.add_argument("application", help="応募ID")
    application_show.add_argument("--json", action="store_true", help="JSON で出力する")

    application_edit = applications_sub.add_parser("edit", help="応募情報を更新する")
    application_edit.add_argument("application", help="応募ID")
    application_edit.add_argument("--role", help="職種")
    application_edit.add_argument("--source", help="応募経路")
    application_edit.add_argument("--applied-on", dest="applied_on", help="応募日 YYYY-MM-DD")
    application_edit.add_argument("--es-deadline", dest="es_deadline", help="ES期限 YYYY-MM-DD")
    application_edit.add_argument("--notes", help="メモ")
    application_edit.add_argument("--json", action="store_true", help="JSON で出力する")

    application_status = applications_sub.add_parser("status", help="選考ステータスを変更する")
    application_status.add_argument("application", help="応募ID")
    application_status.add_argument("status", choices=STATUSES, help="新しいステータス")
    application_status.add_argument("--date", help="変更日 YYYY-MM-DD (既定: 今日)")
    application_status.add_argument("--note", help="メモ")
    application_status.add_argument("--json", action="store_true", help="JSON で出力する")

    application_history = applications_sub.add_parser("history", help="選考履歴")
    application_history.add_argument("application", help="応募ID")
    application_history.add_argument("--json", action="store_true", help="JSON で出力する")

    interview = career_sub.add_parser("interview", help="面接日程")
    interview_sub = interview.add_subparsers(dest="interview_command", required=True)

    interview_add = interview_sub.add_parser("add", help="面接を登録する")
    interview_add.add_argument("application", help="応募ID")
    interview_add.add_argument(
        "--scheduled", required=True, help="日時 (例: 2026-12-20 14:00 / ISO 8601)"
    )
    interview_add.add_argument("--round", help="回次 (例: 1次)")
    interview_add.add_argument("--format", help="形式 (対面/オンライン/電話)")
    interview_add.add_argument("--location", help="会場・URL")
    interview_add.add_argument("--interviewer", help="面接官")
    interview_add.add_argument("--notes", help="メモ")
    interview_add.add_argument("--json", action="store_true", help="JSON で出力する")

    interview_list = interview_sub.add_parser("list", help="面接一覧")
    interview_list.add_argument("--application", help="応募で絞り込む")
    interview_list.add_argument("--upcoming", action="store_true", help="今日以降のみ")
    interview_list.add_argument("--today", help="基準日 (既定: 今日)")
    interview_list.add_argument("--limit", type=int, default=50, help="最大件数 (既定: 50)")
    interview_list.add_argument("--json", action="store_true", help="JSON で出力する")

    interview_show = interview_sub.add_parser("show", help="面接の詳細")
    interview_show.add_argument("interview", help="面接ID")
    interview_show.add_argument("--json", action="store_true", help="JSON で出力する")

    interview_complete = interview_sub.add_parser("complete", help="面接を完了にする")
    interview_complete.add_argument("interview", help="面接ID")
    interview_complete.add_argument("--notes", help="面接メモ")
    interview_complete.add_argument("--json", action="store_true", help="JSON で出力する")

    interview_cancel = interview_sub.add_parser("cancel", help="面接を中止にする")
    interview_cancel.add_argument("interview", help="面接ID")
    interview_cancel.add_argument("--notes", help="理由・メモ")
    interview_cancel.add_argument("--json", action="store_true", help="JSON で出力する")

    question = career_sub.add_parser("question", help="質問・逆質問")
    question_sub = question.add_subparsers(dest="question_command", required=True)

    question_add = question_sub.add_parser("add", help="質問・逆質問を登録する")
    question_add.add_argument("application", help="応募ID")
    question_add.add_argument("question", help="質問内容")
    question_add.add_argument(
        "--kind", choices=QUESTION_KINDS, default="asked", help="asked / reverse"
    )
    question_add.add_argument("--answer", help="回答・メモ")
    question_add.add_argument("--status", choices=QUESTION_STATUSES, help="状態")
    question_add.add_argument("--interview", help="面接ID")
    question_add.add_argument("--json", action="store_true", help="JSON で出力する")

    question_list = question_sub.add_parser("list", help="質問一覧")
    question_list.add_argument("--application", help="応募で絞り込む")
    question_list.add_argument("--kind", choices=QUESTION_KINDS, help="asked / reverse")
    question_list.add_argument("--status", choices=QUESTION_STATUSES, help="状態")
    question_list.add_argument("--json", action="store_true", help="JSON で出力する")

    question_answer = question_sub.add_parser("answer", help="回答・状態を更新する")
    question_answer.add_argument("question", help="質問ID")
    question_answer.add_argument("--answer", help="回答・メモ")
    question_answer.add_argument(
        "--status", choices=QUESTION_STATUSES, default="answered", help="状態 (既定: answered)"
    )
    question_answer.add_argument("--json", action="store_true", help="JSON で出力する")

    task = career_sub.add_parser("task", help="就活TODO")
    task_sub = task.add_subparsers(dest="task_command", required=True)

    task_add = task_sub.add_parser("add", help="TODOを追加する")
    task_add.add_argument("title", help="TODO内容")
    task_add.add_argument("--application", help="応募ID")
    task_add.add_argument("--due", dest="due_on", help="期限 YYYY-MM-DD")
    task_add.add_argument(
        "--priority", choices=PRIORITIES, default="normal", help="優先度"
    )
    task_add.add_argument("--minutes", type=int, dest="estimated_minutes", help="見積時間(分)")
    task_add.add_argument("--notes", help="メモ")
    task_add.add_argument("--json", action="store_true", help="JSON で出力する")

    task_list = task_sub.add_parser("list", help="TODO一覧")
    task_list.add_argument("--application", help="応募で絞り込む")
    task_list.add_argument("--status", choices=TASK_STATUSES, help="状態")
    task_list.add_argument("--due-within", type=int, dest="due_within", help="何日以内の期限")
    task_list.add_argument("--today", help="基準日 (既定: 今日)")
    task_list.add_argument("--json", action="store_true", help="JSON で出力する")

    task_done = task_sub.add_parser("done", help="TODOを完了する")
    task_done.add_argument("task", help="TODO ID")
    task_done.add_argument("--json", action="store_true", help="JSON で出力する")

    deadlines = career_sub.add_parser("deadlines", help="ES期限・面接・TODOの期限")
    deadlines.add_argument("--days", type=int, default=14, help="先の日数 (既定: 14)")
    deadlines.add_argument("--today", help="基準日 (既定: 今日)")
    deadlines.add_argument("--company", help="企業で絞り込む")
    deadlines.add_argument("--json", action="store_true", help="JSON で出力する")

    summary = career_sub.add_parser("summary", help="就活活動の集計・分析")
    summary.add_argument("--days", type=int, default=30, help="集計日数 (既定: 30)")
    summary.add_argument("--today", help="基準日 (既定: 今日)")
    summary.add_argument("--json", action="store_true", help="JSON で出力する")


def _store(settings: Settings) -> CareerStore:
    return CareerStore(settings.data_root / "career.db")


def _fmt_dt(value: str) -> str:
    return value.replace("T", " ")


def _fmt_deadline(item: dict) -> str:
    when = item["date"] + (f" {item['time']}" if item["time"] else "")
    if item["overdue"]:
        mark = f"期限切れ {-item['days_left']}日"
    else:
        mark = f"あと{item['days_left']}日"
    return f"{when:17} {mark:10} {item['title']}"


def run_career(args, settings: Settings) -> int:
    store = _store(settings)

    if args.career_command == "company":
        return _run_company(args, store)
    if args.career_command == "applications":
        return _run_applications(args, store)
    if args.career_command == "interview":
        return _run_interview(args, store)
    if args.career_command == "question":
        return _run_question(args, store)
    if args.career_command == "task":
        return _run_task(args, store)
    if args.career_command == "deadlines":
        return _run_deadlines(args, store)
    if args.career_command == "summary":
        return _run_summary(args, store)

    raise ValueError(f"不明な career コマンドです: {args.career_command}")


def _run_company(args, store: CareerStore) -> int:
    if args.company_command == "add":
        company = store.add_company(
            name=args.name,
            industry=args.industry,
            location=args.location,
            website=args.website,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(company.to_dict(), ensure_ascii=False))
        else:
            print(f"企業登録: [{company.id[:8]}] {company.name}")
        return 0

    if args.company_command == "list":
        companies = store.list_companies(query=args.query, industry=args.industry)
        if args.json:
            print(json.dumps([company.to_dict() for company in companies], ensure_ascii=False))
            return 0
        if not companies:
            print("企業は登録されていません")
            return 0
        print(f"{'ID':8} {'INDUSTRY':16} {'LOCATION':16} NAME")
        for company in companies:
            print(
                f"{company.id[:8]:8} {(company.industry or '-'):16} "
                f"{(company.location or '-'):16} {company.name}"
            )
        return 0

    if args.company_command == "show":
        company = store.resolve_company(args.company)
        applications = store.list_applications(company=company.id)
        deadlines = store.deadlines(days=30, company=company.id)
        if args.json:
            print(
                json.dumps(
                    {
                        "company": company.to_dict(),
                        "applications": [app.to_dict() for app in applications],
                        "deadlines": deadlines,
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        print(f"企業: {company.name} [{company.id[:8]}]")
        if company.industry:
            print(f"  業界: {company.industry}")
        if company.location:
            print(f"  所在地: {company.location}")
        if company.website:
            print(f"  URL: {company.website}")
        if company.notes:
            print(f"  研究メモ: {company.notes}")
        if not applications:
            print("  応募: なし")
            return 0
        print("  応募:")
        for application in applications:
            print(
                f"    [{application.id[:8]}] {application.status:18} "
                f"{application.role} (ES期限 {application.es_deadline or '-'})"
            )
        if deadlines:
            print("  期限:")
            for item in deadlines:
                print(f"    {_fmt_deadline(item)}")
        return 0

    if args.company_command == "edit":
        company = store.update_company(
            args.company,
            name=args.name if args.name is not None else UNSET,
            industry=args.industry if args.industry is not None else UNSET,
            location=args.location if args.location is not None else UNSET,
            website=args.website if args.website is not None else UNSET,
            notes=args.notes if args.notes is not None else UNSET,
        )
        if args.json:
            print(json.dumps(company.to_dict(), ensure_ascii=False))
        else:
            print(f"企業更新: [{company.id[:8]}] {company.name}")
        return 0

    raise ValueError(f"不明な company コマンドです: {args.company_command}")



def _run_applications(args, store: CareerStore) -> int:
    if args.applications_command == "add":
        application = store.add_application(
            company=args.company,
            role=args.role,
            status=args.status,
            source=args.source,
            applied_on=args.applied_on,
            es_deadline=args.es_deadline,
            notes=args.notes,
            occurred_on=args.date,
        )
        if args.json:
            print(json.dumps(application.to_dict(), ensure_ascii=False))
        else:
            print(
                f"応募登録: [{application.id[:8]}] {application.company_name} / "
                f"{application.role} ({application.status})"
            )
        return 0

    if args.applications_command == "list":
        applications = store.list_applications(company=args.company, status=args.status)
        if args.json:
            print(
                json.dumps(
                    [application.to_dict() for application in applications],
                    ensure_ascii=False,
                )
            )
            return 0
        if not applications:
            print("応募はありません")
            return 0
        print(f"{'ID':8} {'COMPANY':18} {'STATUS':18} {'ES':10} ROLE")
        for application in applications:
            print(
                f"{application.id[:8]:8} {application.company_name:18} "
                f"{application.status:18} {application.es_deadline or '-':10} "
                f"{application.role}"
            )
        return 0

    if args.applications_command == "show":
        application = store.resolve_application(args.application)
        events = store.list_status_events(application.id)
        interviews = store.list_interviews(application=application.id)
        questions = store.list_questions(application=application.id)
        tasks = store.list_tasks(application=application.id)
        if args.json:
            print(
                json.dumps(
                    {
                        "application": application.to_dict(),
                        "status_events": [event.to_dict() for event in events],
                        "interviews": [interview.to_dict() for interview in interviews],
                        "questions": [question.to_dict() for question in questions],
                        "tasks": [task.to_dict() for task in tasks],
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        print(
            f"応募: [{application.id[:8]}] {application.company_name} / "
            f"{application.role} ({application.status})"
        )
        print(f"  応募日: {application.applied_on or '-'}")
        print(f"  ES期限: {application.es_deadline or '-'}")
        if application.source:
            print(f"  経路: {application.source}")
        if application.notes:
            print(f"  メモ: {application.notes}")
        if events:
            print("  選考履歴:")
            for event in events:
                note = f" - {event.note}" if event.note else ""
                print(f"    {event.occurred_on} {event.status}{note}")
        if interviews:
            print("  面接:")
            for interview in interviews:
                print(
                    f"    [{interview.id[:8]}] {_fmt_dt(interview.scheduled_at)} "
                    f"{interview.round or ''} {interview.status}"
                )
        if questions:
            print("  質問:")
            for question in questions:
                print(
                    f"    [{question.id[:8]}] {question.kind:7} "
                    f"{question.status:8} {question.question}"
                )
        if tasks:
            print("  TODO:")
            for task in tasks:
                print(
                    f"    [{task.id[:8]}] {task.status:6} "
                    f"{task.due_on or '-':10} {task.title}"
                )
        return 0

    if args.applications_command == "edit":
        application = store.update_application(
            args.application,
            role=args.role if args.role is not None else UNSET,
            source=args.source if args.source is not None else UNSET,
            applied_on=args.applied_on if args.applied_on is not None else UNSET,
            es_deadline=args.es_deadline if args.es_deadline is not None else UNSET,
            notes=args.notes if args.notes is not None else UNSET,
        )
        if args.json:
            print(json.dumps(application.to_dict(), ensure_ascii=False))
        else:
            print(f"応募更新: [{application.id[:8]}] {application.role}")
        return 0

    if args.applications_command == "status":
        application, event = store.change_status(
            args.application,
            args.status,
            occurred_on=args.date,
            note=args.note,
        )
        if args.json:
            print(
                json.dumps(
                    {"application": application.to_dict(), "event": event.to_dict()},
                    ensure_ascii=False,
                )
            )
        else:
            print(
                f"ステータス変更: [{application.id[:8]}] "
                f"{application.company_name} / {application.role} -> {application.status}"
            )
        return 0

    if args.applications_command == "history":
        events = store.list_status_events(args.application)
        if args.json:
            print(json.dumps([event.to_dict() for event in events], ensure_ascii=False))
            return 0
        if not events:
            print("選考履歴はありません")
            return 0
        for event in events:
            note = f" - {event.note}" if event.note else ""
            print(f"{event.occurred_on} {event.status}{note}")
        return 0

    raise ValueError(f"不明な applications コマンドです: {args.applications_command}")


def _run_interview(args, store: CareerStore) -> int:
    if args.interview_command == "add":
        interview = store.add_interview(
            application=args.application,
            scheduled_at=args.scheduled,
            round=args.round,
            format=args.format,
            location=args.location,
            interviewer=args.interviewer,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(interview.to_dict(), ensure_ascii=False))
        else:
            print(
                f"面接登録: [{interview.id[:8]}] {_fmt_dt(interview.scheduled_at)} "
                f"{interview.company_name} / {interview.role}"
            )
        return 0

    if args.interview_command == "list":
        interviews = store.list_interviews(
            application=args.application,
            upcoming=args.upcoming,
            today=args.today,
            limit=args.limit,
        )
        if args.json:
            print(
                json.dumps(
                    [interview.to_dict() for interview in interviews], ensure_ascii=False
                )
            )
            return 0
        if not interviews:
            print("面接はありません")
            return 0
        print(f"{'ID':8} {'SCHEDULED':17} {'STATUS':10} {'COMPANY':16} ROLE")
        for interview in interviews:
            print(
                f"{interview.id[:8]:8} {_fmt_dt(interview.scheduled_at):17} "
                f"{interview.status:10} {interview.company_name:16} {interview.role}"
            )
        return 0

    if args.interview_command == "show":
        interview = store.resolve_interview(args.interview)
        questions = store.list_questions(application=interview.application_id)
        if args.json:
            print(
                json.dumps(
                    {
                        "interview": interview.to_dict(),
                        "questions": [
                            question.to_dict()
                            for question in questions
                            if question.interview_id == interview.id
                        ],
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        print(
            f"面接: [{interview.id[:8]}] {_fmt_dt(interview.scheduled_at)} "
            f"{interview.company_name} / {interview.role} ({interview.status})"
        )
        if interview.round:
            print(f"  回次: {interview.round}")
        if interview.format:
            print(f"  形式: {interview.format}")
        if interview.location:
            print(f"  会場: {interview.location}")
        if interview.interviewer:
            print(f"  面接官: {interview.interviewer}")
        if interview.notes:
            print(f"  メモ: {interview.notes}")
        for question in questions:
            if question.interview_id == interview.id:
                print(f"  質問: [{question.kind}] {question.question}")
        return 0

    if args.interview_command == "complete":
        interview = store.set_interview_status(
            args.interview, "done", notes=args.notes
        )
        if args.json:
            print(json.dumps(interview.to_dict(), ensure_ascii=False))
        else:
            print(f"面接完了: [{interview.id[:8]}] {_fmt_dt(interview.scheduled_at)}")
        return 0

    if args.interview_command == "cancel":
        interview = store.set_interview_status(
            args.interview, "cancelled", notes=args.notes
        )
        if args.json:
            print(json.dumps(interview.to_dict(), ensure_ascii=False))
        else:
            print(f"面接中止: [{interview.id[:8]}] {_fmt_dt(interview.scheduled_at)}")
        return 0

    raise ValueError(f"不明な interview コマンドです: {args.interview_command}")


def _run_question(args, store: CareerStore) -> int:
    if args.question_command == "add":
        question = store.add_question(
            application=args.application,
            question=args.question,
            kind=args.kind,
            answer=args.answer,
            status=args.status,
            interview=args.interview,
        )
        if args.json:
            print(json.dumps(question.to_dict(), ensure_ascii=False))
        else:
            print(f"質問登録: [{question.id[:8]}] [{question.kind}] {question.question}")
        return 0

    if args.question_command == "list":
        questions = store.list_questions(
            application=args.application,
            kind=args.kind,
            status=args.status,
        )
        if args.json:
            print(
                json.dumps(
                    [question.to_dict() for question in questions], ensure_ascii=False
                )
            )
            return 0
        if not questions:
            print("質問はありません")
            return 0
        print(f"{'ID':8} {'KIND':8} {'STATUS':9} QUESTION")
        for question in questions:
            print(
                f"{question.id[:8]:8} {question.kind:8} "
                f"{question.status:9} {question.question}"
            )
        return 0

    if args.question_command == "answer":
        question = store.update_question(
            args.question,
            answer=args.answer if args.answer is not None else UNSET,
            status=args.status,
        )
        if args.json:
            print(json.dumps(question.to_dict(), ensure_ascii=False))
        else:
            print(f"質問更新: [{question.id[:8]}] {question.status}")
        return 0

    raise ValueError(f"不明な question コマンドです: {args.question_command}")


def _run_task(args, store: CareerStore) -> int:
    if args.task_command == "add":
        task = store.add_task(
            title=args.title,
            application=args.application,
            due_on=args.due_on,
            priority=args.priority,
            estimated_minutes=args.estimated_minutes,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(task.to_dict(), ensure_ascii=False))
        else:
            due = f" (期限 {task.due_on})" if task.due_on else ""
            print(f"TODO追加: [{task.id[:8]}] {task.title}{due}")
        return 0

    if args.task_command == "list":
        tasks = store.list_tasks(
            application=args.application,
            status=args.status,
            due_within=args.due_within,
            today=args.today,
        )
        if args.json:
            print(json.dumps([task.to_dict() for task in tasks], ensure_ascii=False))
            return 0
        if not tasks:
            print("TODOはありません")
            return 0
        print(f"{'ID':8} {'STATUS':9} {'DUE':10} {'PRIORITY':8} TITLE")
        for task in tasks:
            print(
                f"{task.id[:8]:8} {task.status:9} {task.due_on or '-':10} "
                f"{task.priority:8} {task.title}"
            )
        return 0

    if args.task_command == "done":
        task = store.complete_task(args.task)
        if args.json:
            print(json.dumps(task.to_dict(), ensure_ascii=False))
        else:
            print(f"TODO完了: [{task.id[:8]}] {task.title}")
        return 0

    raise ValueError(f"不明な task コマンドです: {args.task_command}")


def _run_deadlines(args, store: CareerStore) -> int:
    items = store.deadlines(days=args.days, today=args.today, company=args.company)
    if args.json:
        print(json.dumps(items, ensure_ascii=False))
        return 0
    if not items:
        print("期限はありません")
        return 0
    for item in items:
        print(_fmt_deadline(item))
    return 0


def _run_summary(args, store: CareerStore) -> int:
    summary = store.summary(days=args.days, today=args.today)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    period = summary["period"]
    applications = summary["applications"]
    print(f"期間: {period['start']} 〜 {period['end']} ({period['days']}日)")
    print(
        f"企業: {summary['companies']} / 応募: {applications['total']} "
        f"(進行中 {applications['active']})"
    )
    for status, count in applications["by_status"].items():
        if count:
            print(f"  {status}: {count}")
    for item in summary["by_company"]:
        print(f"  {item['company']}: {item['applications']} 応募 / 進行中 {item['active']}")
    print(
        f"面接: 7日以内 {summary['interviews']['upcoming_7d']} / "
        f"期間内完了 {summary['interviews']['done_in_period']}"
    )
    print(
        f"TODO: 未完了 {summary['tasks']['open']} / 期限切れ {summary['tasks']['overdue']} / "
        f"今日 {summary['tasks']['due_today']} / 今後7日 {summary['tasks']['next_7d']}"
    )
    print(f"選考イベント: {summary['status_events_in_period']}")
    if summary["deadlines"]["upcoming"]:
        print("直近の期限:")
        for item in summary["deadlines"]["upcoming"][:5]:
            print(f"  {_fmt_deadline(item)}")
    if summary["deadlines"]["overdue"]:
        print("期限切れ:")
        for item in summary["deadlines"]["overdue"][:5]:
            print(f"  {_fmt_deadline(item)}")
    for warning in summary["warnings"]:
        print(f"警告: {warning}")
    for recommendation in summary["recommendations"]:
        print(f"推奨: {recommendation}")
    return 0

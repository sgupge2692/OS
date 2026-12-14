"""学習記録・タスク・試験日の CLI。"""

from __future__ import annotations

import argparse
import json
from datetime import date

from core.config import Settings
from core.study import StudyStore


def add_study_parser(sub: argparse._SubParsersAction) -> None:
    study = sub.add_parser("study", help="学習記録・タスク・試験日")
    study_sub = study.add_subparsers(dest="study_command", required=True)

    log = study_sub.add_parser("log", help="学習セッションを記録する")
    log.add_argument("course", help="科目 slug / 科目名")
    log.add_argument("--date", help="学習日 (既定: 今日)")
    log.add_argument("--minutes", type=int, required=True, help="学習時間(分)")
    log.add_argument("--material", help="教材名")
    log.add_argument("--start-page", type=int, dest="start_page", help="開始ページ")
    log.add_argument("--end-page", type=int, dest="end_page", help="終了ページ")
    log.add_argument("--notes", help="メモ")
    log.add_argument("--json", action="store_true", help="JSON で出力する")

    status = study_sub.add_parser("status", help="学習量を集計する")
    status.add_argument("--course", help="科目で絞り込む")
    status.add_argument("--since", help="この日以降 (YYYY-MM-DD)")
    status.add_argument("--json", action="store_true", help="JSON で出力する")

    task = study_sub.add_parser("task", help="学習タスク")
    task_sub = task.add_subparsers(dest="task_command", required=True)

    task_add = task_sub.add_parser("add", help="タスクを追加する")
    task_add.add_argument("course", help="科目 slug / 科目名")
    task_add.add_argument("title", help="タスク内容")
    task_add.add_argument("--due", help="期限 (YYYY-MM-DD)")
    task_add.add_argument("--notes", help="メモ")
    task_add.add_argument("--json", action="store_true", help="JSON で出力する")

    task_list = task_sub.add_parser("list", help="タスク一覧")
    task_list.add_argument("--status", choices=("open", "done", "cancelled"))
    task_list.add_argument("--course", help="科目で絞り込む")
    task_list.add_argument("--limit", type=int, default=100, help="最大件数 (既定: 100)")
    task_list.add_argument("--json", action="store_true", help="JSON で出力する")

    task_done = task_sub.add_parser("done", help="タスクを完了する")
    task_done.add_argument("task_id", help="タスクID")
    task_done.add_argument("--json", action="store_true", help="JSON で出力する")

    task_carry = task_sub.add_parser("carry", help="期限切れタスクを今日へ繰り越す")
    task_carry.add_argument("--date", help="繰越先 (既定: 今日)")
    task_carry.add_argument("--course", help="科目で絞り込む")
    task_carry.add_argument("--json", action="store_true", help="JSON で出力する")

    exam = study_sub.add_parser("exam", help="試験日")
    exam_sub = exam.add_subparsers(dest="exam_command", required=True)

    exam_add = exam_sub.add_parser("add", help="試験を登録する")
    exam_add.add_argument("course", help="科目 slug / 科目名")
    exam_add.add_argument("--date", required=True, help="試験日 (YYYY-MM-DD)")
    exam_add.add_argument("--title", help="試験名")
    exam_add.add_argument("--range", dest="exam_range", help="試験範囲")
    exam_add.add_argument("--location", help="会場")
    exam_add.add_argument("--notes", help="メモ")
    exam_add.add_argument("--json", action="store_true", help="JSON で出力する")

    exam_list = exam_sub.add_parser("list", help="試験一覧")
    exam_list.add_argument("--course", help="科目で絞り込む")
    exam_list.add_argument("--upcoming", action="store_true", help="今日以降のみ")
    exam_list.add_argument("--json", action="store_true", help="JSON で出力する")

    plan = study_sub.add_parser("plan", help="試験日から逆算する学習計画")
    plan_sub = plan.add_subparsers(dest="plan_command", required=True)

    plan_create = plan_sub.add_parser("create", help="計画を作成する")
    plan_create.add_argument("course", help="科目 slug / 科目名")
    plan_create.add_argument("--start-page", type=int, required=True, help="開始ページ")
    plan_create.add_argument("--end-page", type=int, required=True, help="終了ページ")
    plan_create.add_argument("--exam", required=True, help="試験日 (YYYY-MM-DD)")
    plan_create.add_argument("--material", help="教材名")
    plan_create.add_argument("--from", dest="from_date", help="開始日 (既定: 今日)")
    plan_create.add_argument("--daily-minutes", type=int, default=60, help="1日の時間(分)")
    plan_create.add_argument(
        "--difficulty", choices=("easy", "normal", "hard"), default="normal"
    )
    plan_create.add_argument("--rest-days", help="休日の曜日番号 (例: 6,7)")
    plan_create.add_argument("--current-page", type=int, help="現在の進捗ページ")
    plan_create.add_argument("--no-review", action="store_true", help="復習日を入れない")
    plan_create.add_argument("--today", help="今日として扱う日 (既定: 今日)")
    plan_create.add_argument("--json", action="store_true", help="JSON で出力する")

    plan_replan = plan_sub.add_parser("replan", help="未達分を再計算して計画を更新する")
    plan_replan.add_argument("--plan-id", help="計画ID")
    plan_replan.add_argument("--course", help="科目 slug / 科目名")
    plan_replan.add_argument("--material", help="教材名")
    plan_replan.add_argument("--from", dest="from_date", help="再計算の開始日 (既定: 今日)")
    plan_replan.add_argument("--daily-minutes", type=int, help="1日の時間(分)")
    plan_replan.add_argument(
        "--difficulty", choices=("easy", "normal", "hard")
    )
    plan_replan.add_argument("--rest-days", help="休日の曜日番号 (例: 6,7)")
    plan_replan.add_argument("--current-page", type=int, help="現在の進捗ページ")
    plan_replan.add_argument("--today", help="今日として扱う日 (既定: 今日)")
    plan_replan.add_argument("--json", action="store_true", help="JSON で出力する")

    plan_show = plan_sub.add_parser("show", help="計画を表示する")
    plan_show.add_argument("--plan-id", help="計画ID")
    plan_show.add_argument("--course", help="科目 slug / 科目名")
    plan_show.add_argument("--material", help="教材名")
    plan_show.add_argument("--json", action="store_true", help="JSON で出力する")

    plan_today = plan_sub.add_parser("today", help="今日の計画をタスク登録する")
    plan_today.add_argument("--plan-id", help="計画ID")
    plan_today.add_argument("--course", help="科目 slug / 科目名")
    plan_today.add_argument("--material", help="教材名")
    plan_today.add_argument("--date", dest="today", help="対象日 (既定: 今日)")
    plan_today.add_argument("--json", action="store_true", help="JSON で出力する")

    plan_list = plan_sub.add_parser("list", help="計画の履歴一覧")
    plan_list.add_argument("--course", help="科目で絞り込む")
    plan_list.add_argument("--active-only", action="store_true", help="有効な計画のみ")
    plan_list.add_argument("--limit", type=int, default=100, help="最大件数 (既定: 100)")
    plan_list.add_argument("--json", action="store_true", help="JSON で出力する")

    analytics = study_sub.add_parser("analytics", help="学習分析・週次レビュー")
    analytics.add_argument("--days", type=int, default=7, help="集計日数 (既定: 7)")
    analytics.add_argument("--course", help="科目で絞り込む")
    analytics.add_argument("--today", help="基準日 (既定: 今日)")
    analytics.add_argument("--json", action="store_true", help="JSON で出力する")


def _store(settings: Settings) -> StudyStore:
    return StudyStore(settings.data_root / "study.db")


def _fmt_duration(minutes: int) -> str:
    hours, remainder = divmod(int(minutes), 60)
    if hours:
        return f"{hours}時間{remainder}分"
    return f"{remainder}分"


def _fmt_pages(start_page: int | None, end_page: int | None) -> str:
    if start_page is None and end_page is None:
        return "-"
    if start_page is None:
        return f"-p{end_page}"
    if end_page is None:
        return f"p{start_page}-"
    if start_page == end_page:
        return f"p{start_page}"
    return f"p{start_page}-p{end_page}"


def run_study(args, settings: Settings) -> int:
    store = _store(settings)

    if args.study_command == "log":
        session = store.add_session(
            studied_on=args.date or date.today(),
            course=args.course,
            minutes=args.minutes,
            material=args.material,
            start_page=args.start_page,
            end_page=args.end_page,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(session.to_dict(), ensure_ascii=False))
        else:
            print(
                f"学習を記録しました: {session.studied_on} {session.course} "
                f"{_fmt_duration(session.minutes)} {_fmt_pages(session.start_page, session.end_page)}"
            )
        return 0

    if args.study_command == "status":
        summary = store.summary(course=args.course, since=args.since)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False))
            return 0
        print(
            f"学習: {summary['sessions']} セッション / "
            f"{_fmt_duration(summary['minutes'])} / {summary['pages']} ページ"
        )
        for item in summary["by_course"]:
            print(
                f"  {item['course']}: {item['sessions']} 回 / "
                f"{_fmt_duration(item['minutes'])} / {item['pages']} ページ"
            )
        return 0

    if args.study_command == "task":
        return _run_task(args, store)
    if args.study_command == "exam":
        return _run_exam(args, store)
    if args.study_command == "plan":
        return _run_plan(args, store)
    if args.study_command == "analytics":
        return _run_analytics(args, store)

    raise ValueError(f"不明な study コマンドです: {args.study_command}")


def _run_task(args, store: StudyStore) -> int:
    if args.task_command == "add":
        task = store.add_task(
            course=args.course,
            title=args.title,
            due_on=args.due,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(task.to_dict(), ensure_ascii=False))
        else:
            due = f" (期限 {task.due_on})" if task.due_on else ""
            print(f"タスク追加: [{task.id[:8]}] {task.course} {task.title}{due}")
        return 0

    if args.task_command == "list":
        tasks = store.list_tasks(
            status=args.status,
            course=args.course,
            limit=args.limit,
        )
        if args.json:
            print(json.dumps([task.to_dict() for task in tasks], ensure_ascii=False))
            return 0
        if not tasks:
            print("タスクはありません")
            return 0
        print(f"{'ID':8} {'STATUS':9} {'DUE':10} {'COURSE':20} TITLE")
        for task in tasks:
            print(
                f"{task.id[:8]:8} {task.status:9} {task.due_on or '-':10} "
                f"{task.course:20} {task.title}"
            )
        return 0

    if args.task_command == "done":
        task = store.complete_task(args.task_id)
        if args.json:
            print(json.dumps(task.to_dict(), ensure_ascii=False))
        else:
            print(f"タスク完了: [{task.id[:8]}] {task.title}")
        return 0

    if args.task_command == "carry":
        carried = store.carryover_tasks(today=args.date, course=args.course)
        if args.json:
            print(json.dumps({"carried": carried}, ensure_ascii=False))
        else:
            print(f"繰越: {carried} 件")
        return 0

    raise ValueError(f"不明な task コマンドです: {args.task_command}")


def _run_exam(args, store: StudyStore) -> int:
    if args.exam_command == "add":
        exam = store.add_exam(
            course=args.course,
            exam_on=args.date,
            title=args.title,
            exam_range=args.exam_range,
            location=args.location,
            notes=args.notes,
        )
        if args.json:
            print(json.dumps(exam.to_dict(), ensure_ascii=False))
        else:
            title = f" {exam.title}" if exam.title else ""
            print(f"試験登録: {exam.exam_on} {exam.course}{title}")
        return 0

    if args.exam_command == "list":
        exams = store.list_exams(course=args.course, upcoming_only=args.upcoming)
        if args.json:
            print(json.dumps([exam.to_dict() for exam in exams], ensure_ascii=False))
            return 0
        if not exams:
            print("試験は登録されていません")
            return 0
        print(f"{'DATE':12} {'COURSE':20} {'RANGE':20} TITLE")
        for exam in exams:
            print(
                f"{exam.exam_on:12} {exam.course:20} "
                f"{(exam.exam_range or '-'):20} {exam.title or '-'}"
            )
        return 0

    raise ValueError(f"不明な exam コマンドです: {args.exam_command}")

def _planner():
    from skills.university import study_planner

    return study_planner


def _fmt_day(day: dict) -> str:
    minutes = _fmt_duration(day["estimated_minutes"])
    if day["kind"] == "review":
        return f"{day['date']} review {len(day.get('review_of') or [])}日分 {minutes}"
    return (
        f"{day['date']} study p{day['start_page']}-p{day['end_page']} "
        f"{day['pages']}p {minutes}"
    )


def _print_plan(plan: dict, warnings: list[str] | None = None) -> None:
    label = plan.get("material") or plan.get("course")
    print(
        f"計画: {label} / 試験 {plan['exam_on']} / rev {plan['revision']} "
        f"/ {plan['status']}"
    )
    for day in plan.get("days", []):
        print(f"  {_fmt_day(day)}")
    print(
        f"合計: {plan['scheduled_pages']}/{plan['remaining_pages']} ページ "
        f"（不足 {plan['shortfall_pages']}）"
        f" / 学習 {plan['study_days']} 日 / 復習 {plan['review_days']} 日"
    )
    for warning in warnings or []:
        print(f"警告: {warning}")


def _print_task(task: dict | None) -> None:
    if task is None:
        return
    print(f"タスク: [{task['id'][:8]}] {task['title']} ({task['due_on'] or '-'})")


def _run_plan(args, store: StudyStore) -> int:
    planner = _planner()

    if args.plan_command == "create":
        result = planner.create_plan(
            store,
            course=args.course,
            material=args.material,
            start_page=args.start_page,
            end_page=args.end_page,
            exam_on=args.exam,
            from_date=args.from_date,
            daily_minutes=args.daily_minutes,
            difficulty=args.difficulty,
            rest_days=args.rest_days,
            current_page=args.current_page,
            include_review=not args.no_review,
            today=args.today,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        _print_plan(result["plan"], result["warnings"])
        _print_task(result["task"])
        return 0

    if args.plan_command == "replan":
        result = planner.replan(
            store,
            plan_id=args.plan_id,
            course=args.course,
            material=args.material,
            from_date=args.from_date,
            daily_minutes=args.daily_minutes,
            difficulty=args.difficulty,
            rest_days=args.rest_days,
            current_page=args.current_page,
            today=args.today,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        print(
            f"再計画: rev {result['plan']['revision']} "
            f"(旧 {result['previous_plan_id'][:8]}, 取消 {result['cancelled_tasks']} 件)"
        )
        _print_plan(result["plan"], result["warnings"])
        _print_task(result["task"])
        return 0

    if args.plan_command == "show":
        result = planner.show_plan(
            store,
            plan_id=args.plan_id,
            course=args.course,
            material=args.material,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        _print_plan(result["plan"])
        return 0

    if args.plan_command == "today":
        result = planner.plan_today(
            store,
            plan_id=args.plan_id,
            course=args.course,
            material=args.material,
            today=args.today,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if result["day"] is None:
            print(f"{result['date']}: 計画上の学習日ではありません")
        else:
            print(_fmt_day(result["day"]))
        _print_task(result["task"])
        for warning in result["warnings"]:
            print(f"警告: {warning}")
        return 0

    if args.plan_command == "list":
        result = planner.list_plans(
            store,
            course=args.course,
            active_only=args.active_only,
            limit=args.limit,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        plans = result["plans"]
        if not plans:
            print("計画はありません")
            return 0
        print(f"{'ID':8} {'REV':4} {'STATUS':10} {'EXAM':10} {'COURSE':20} MATERIAL")
        for plan in plans:
            print(
                f"{plan['id'][:8]:8} {plan['revision']:<4} {plan['status']:10} "
                f"{plan['exam_on']:10} {plan['course']:20} {plan['material'] or '-'}"
            )
        return 0

    raise ValueError(f"不明な plan コマンドです: {args.plan_command}")

def _run_analytics(args, store: StudyStore) -> int:
    from core.study_analytics import analyze

    result = analyze(
        store,
        days=args.days,
        course=args.course,
        today=args.today,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return 0

    period = result["period"]
    totals = result["totals"]
    print(f"学習分析 {period['from']} 〜 {period['to']} ({period['days']}日)")
    print(
        f"合計: {totals['sessions']} セッション / "
        f"{_fmt_duration(totals['minutes'])} / {totals['pages']} ページ / "
        f"学習 {totals['study_days']} 日 / 連続 {totals['streak_days']} 日"
    )
    if result["by_course"]:
        print("科目:")
        for item in result["by_course"]:
            print(
                f"  {item['course']}: {item['sessions']} 回 / "
                f"{_fmt_duration(item['minutes'])} / {item['pages']} ページ "
                f"({item['share']:.1f}%)"
            )
    tasks = result["tasks"]
    print(
        f"タスク: 未完了 {tasks['open']} / 期限切れ {len(tasks['overdue'])} / "
        f"今日 {len(tasks['due_today'])} / 今後7日 {len(tasks['upcoming'])} / "
        f"期間内完了 {tasks['completed_in_period']}"
    )
    if result["exams"]:
        print("試験:")
        for exam in result["exams"]:
            plan = "計画あり" if exam["has_plan"] else "計画なし"
            title = f" {exam['title']}" if exam["title"] else ""
            print(
                f"  {exam['exam_on']} {exam['course']}{title} "
                f"({exam['days_left']}日後) {plan} "
                f"不足 {exam['shortfall_pages']} ページ"
            )
    if result["plans"]:
        print("計画:")
        for plan in result["plans"]:
            material = f" {plan['material']}" if plan["material"] else ""
            print(
                f"  {plan['course']} rev {plan['revision']}{material} "
                f"不足 {plan['shortfall_pages']} ページ"
            )
    print("推奨:")
    for recommendation in result["recommendations"]:
        print(f"  - {recommendation}")
    for warning in result["warnings"]:
        print(f"警告: {warning}")
    return 0

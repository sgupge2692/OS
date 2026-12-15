"""日次・週次の計画、レビュー、繰越の CLI。"""

from __future__ import annotations

import argparse
import json

from core.config import Settings
from core.planning import (
    build_agenda,
    carryover_tasks,
    daily_review,
    list_reviews,
    weekly_review,
)
from core.study import StudyStore
from ryotaos.study_cli import _fmt_duration


def add_planning_parser(sub: argparse._SubParsersAction) -> None:
    planning = sub.add_parser("planning", help="日次・週次の計画とレビュー")
    planning_sub = planning.add_subparsers(dest="planning_command", required=True)

    today = planning_sub.add_parser("today", help="今日の TODO を表示する")
    today.add_argument("--date", help="基準日 (既定: Asia/Tokyo の今日)")
    today.add_argument("--minutes", type=int, default=120, help="既定の学習可能時間(分)")
    today.add_argument("--json", action="store_true", help="JSON で出力する")

    week = planning_sub.add_parser("week", help="今後7日間の予定を表示する")
    week.add_argument("--start", help="開始日 (既定: 今日)")
    week.add_argument("--today", help="基準日 (既定: Asia/Tokyo の今日)")
    week.add_argument("--days", type=int, default=7, help="日数 (既定: 7、最大 31)")
    week.add_argument("--minutes", type=int, default=120, help="既定の学習可能時間(分)")
    week.add_argument("--json", action="store_true", help="JSON で出力する")

    capacity = planning_sub.add_parser("capacity", help="日ごとの学習可能時間")
    capacity_sub = capacity.add_subparsers(dest="capacity_command", required=True)
    capacity_set = capacity_sub.add_parser("set", help="学習可能時間を設定する")
    capacity_set.add_argument("date", help="対象日 YYYY-MM-DD")
    capacity_set.add_argument("--minutes", type=int, required=True, help="学習可能時間(分)")
    capacity_set.add_argument("--note", help="メモ")
    capacity_set.add_argument("--json", action="store_true", help="JSON で出力する")
    capacity_list = capacity_sub.add_parser("list", help="学習可能時間の一覧")
    capacity_list.add_argument("--from", dest="from_date", help="開始日")
    capacity_list.add_argument("--to", dest="to_date", help="終了日")
    capacity_list.add_argument("--json", action="store_true", help="JSON で出力する")

    carry = planning_sub.add_parser("carry", help="期限切れタスクを翌日以降へ繰り越す")
    carry.add_argument("--date", help="基準日 (既定: 今日)")
    carry.add_argument("--days", type=int, default=7, help="繰越先の日数 (既定: 7)")
    carry.add_argument("--minutes", type=int, default=120, help="既定の学習可能時間(分)")
    carry.add_argument("--max-per-day", type=int, default=3, help="1日の繰越上限")
    carry.add_argument("--max-total", type=int, default=10, help="繰越の総数上限")
    carry.add_argument("--json", action="store_true", help="JSON で出力する")

    review = planning_sub.add_parser("review", help="日次・週次レビュー")
    review_sub = review.add_subparsers(dest="review_command", required=True)
    daily = review_sub.add_parser("daily", help="今日の振り返り")
    daily.add_argument("--date", help="対象日 (既定: 今日)")
    daily.add_argument("--minutes", type=int, default=120, help="既定の学習可能時間(分)")
    daily.add_argument("--no-save", action="store_true", help="レビュー履歴を保存しない")
    daily.add_argument("--json", action="store_true", help="JSON で出力する")
    weekly = review_sub.add_parser("weekly", help="今週の振り返り")
    weekly.add_argument("--week-start", help="週の開始日 (既定: 月曜日)")
    weekly.add_argument("--date", help="基準日 (既定: 今日)")
    weekly.add_argument("--minutes", type=int, default=120, help="既定の学習可能時間(分)")
    weekly.add_argument("--no-save", action="store_true", help="レビュー履歴を保存しない")
    weekly.add_argument("--json", action="store_true", help="JSON で出力する")
    review_list = review_sub.add_parser("list", help="レビュー履歴")
    review_list.add_argument("--kind", choices=("daily", "weekly"))
    review_list.add_argument("--limit", type=int, default=20, help="最大件数 (既定: 20)")
    review_list.add_argument("--json", action="store_true", help="JSON で出力する")

    task = planning_sub.add_parser("task", help="計画用タスク")
    task_sub = task.add_subparsers(dest="task_command", required=True)
    task_add = task_sub.add_parser("add", help="今日のタスクを追加する")
    task_add.add_argument("course", help="科目 slug / 科目名")
    task_add.add_argument("title", help="タスク内容")
    task_add.add_argument("--due", help="期限 (既定: 今日)")
    task_add.add_argument("--minutes", type=int, dest="estimated_minutes", help="見積時間(分)")
    task_add.add_argument("--priority", choices=("high", "normal", "low"), default="normal")
    task_add.add_argument("--notes", help="メモ")
    task_add.add_argument("--json", action="store_true", help="JSON で出力する")


def _store(settings: Settings) -> StudyStore:
    return StudyStore(settings.data_root / "study.db")


def _print_item(item: dict) -> None:
    mark = "[x]" if item["status"] == "done" else "[ ]"
    due = ""
    if (
        item.get("due_on")
        and item["source"] == "task"
        and item["due_on"] != item["date"]
    ):
        due = f" 期限 {item['due_on']}"
    print(
        f"  {mark} {item['course']} {item['title']} "
        f"{_fmt_duration(item['estimated_minutes'])} "
        f"({item['priority']}){due}"
    )


def _print_day(day: dict) -> None:
    print(
        f"{day['date']} ({'月火水木金土日'[day['weekday'] - 1]}) "
        f"{_fmt_duration(day['planned_minutes'])} / "
        f"{_fmt_duration(day['available_minutes'])}"
    )
    for item in day["items"]:
        _print_item(item)


def _print_agenda(result: dict, *, title: str) -> None:
    print(f"{title} ({result['timezone']})")
    for day in result["days"]:
        _print_day(day)
    if result["unscheduled"]:
        print("未配置:")
        for item in result["unscheduled"]:
            print(
                f"  - {item['course']} {item['title']} "
                f"{_fmt_duration(item['estimated_minutes'])}: {item['reason']}"
            )
    for exam in result["exams"]:
        print(
            f"試験: {exam['exam_on']} {exam['course']} "
            f"({exam['days_left']}日後) 不足 {exam['shortfall_pages']} ページ"
        )
    for warning in result["warnings"]:
        print(f"警告: {warning}")


def run_planning(args, settings: Settings) -> int:
    store = _store(settings)

    if args.planning_command == "today":
        result = build_agenda(
            store,
            today=args.date,
            days=1,
            default_minutes=args.minutes,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        print(f"今日の TODO: {result['today']}")
        for item in result["today_items"]:
            _print_item(item)
        if result["unscheduled"]:
            print("今日の空き時間に収まらないタスク:")
            for item in result["unscheduled"]:
                print(f"  - {item['course']} {item['title']} ({item['reason']})")
        for exam in result["exams"]:
            print(
                f"試験: {exam['exam_on']} {exam['course']} "
                f"({exam['days_left']}日後) 不足 {exam['shortfall_pages']} ページ"
            )
        for warning in result["warnings"]:
            print(f"警告: {warning}")
        return 0

    if args.planning_command == "week":
        result = build_agenda(
            store,
            today=args.today,
            start=args.start,
            days=args.days,
            default_minutes=args.minutes,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        _print_agenda(
            result,
            title=f"予定 {result['range']['from']} 〜 {result['range']['to']}",
        )
        return 0

    if args.planning_command == "capacity":
        if args.capacity_command == "set":
            capacity = store.set_capacity(
                date=args.date,
                available_minutes=args.minutes,
                note=args.note,
            )
            if args.json:
                print(json.dumps(capacity.to_dict(), ensure_ascii=False))
            else:
                print(
                    f"学習可能時間: {capacity.date} "
                    f"{_fmt_duration(capacity.available_minutes)}"
                )
            return 0
        if args.capacity_command == "list":
            items = store.list_capacity(start=args.from_date, end=args.to_date)
            payload = [item.to_dict() for item in items]
            if args.json:
                print(json.dumps(payload, ensure_ascii=False))
            else:
                for item in items:
                    print(f"{item.date} {_fmt_duration(item.available_minutes)} {item.note or ''}")
            return 0

    if args.planning_command == "carry":
        result = carryover_tasks(
            store,
            today=args.date,
            days=args.days,
            default_minutes=args.minutes,
            max_per_day=args.max_per_day,
            max_total=args.max_total,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        print(f"繰越: {len(result['moved'])} 件")
        for item in result["moved"]:
            print(f"  {item['task_id'][:8]} {item['title']}: {item['from_due']} -> {item['to_due']}")
        for item in result["skipped"]:
            print(f"  未処理: {item['title']}: {item['reason']}")
        for warning in result["warnings"]:
            print(f"警告: {warning}")
        return 0

    if args.planning_command == "review":
        if args.review_command == "daily":
            result = daily_review(
                store,
                today=args.date,
                default_minutes=args.minutes,
                save=not args.no_save,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
                return 0
            print(f"日次レビュー: {result['date']}")
            print(
                f"予定 {_fmt_duration(result['planned_minutes'])} / "
                f"実績 {_fmt_duration(result['actual_minutes'])} / "
                f"{result['sessions']} セッション"
            )
            print(f"完了: {len(result['completed'])} 件 / 未完了: {len(result['open_items'])} 件")
            if result["tomorrow"]:
                print("明日の候補:")
                for item in result["tomorrow"]:
                    _print_item(item)
            for recommendation in result["recommendations"]:
                print(f"  - {recommendation}")
            return 0
        if args.review_command == "weekly":
            result = weekly_review(
                store,
                week_start=args.week_start,
                today=args.date,
                default_minutes=args.minutes,
                save=not args.no_save,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
                return 0
            print(f"週次レビュー: {result['week_start']} 〜 {result['week_end']}")
            print(
                f"学習 {_fmt_duration(result['minutes'])} / "
                f"{result['sessions']} セッション / "
                f"学習日 {result['study_days']} 日"
            )
            print(
                f"タスク完了 {result['completed_count']} / "
                f"未完了 {len(result['open_week'])} / 達成率 {result['adherence']}%"
            )
            for recommendation in result["recommendations"]:
                print(f"  - {recommendation}")
            return 0
        if args.review_command == "list":
            result = list_reviews(store, kind=args.kind, limit=args.limit)
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
                return 0
            for review in result["reviews"]:
                print(
                    f"{review['created_at']} {review['kind']:6} "
                    f"{review['review_date']} {review['id'][:8]}"
                )
            return 0

    if args.planning_command == "task":
        if args.task_command == "add":
            from core.planning import today_tokyo

            due = args.due or today_tokyo().isoformat()
            task = store.add_task(
                course=args.course,
                title=args.title,
                due_on=due,
                notes=args.notes,
                priority=args.priority,
                estimated_minutes=args.estimated_minutes,
            )
            if args.json:
                print(json.dumps(task.to_dict(), ensure_ascii=False))
            else:
                print(
                    f"タスク追加: [{task.id[:8]}] {task.course} {task.title} "
                    f"期限 {task.due_on} "
                    f"{_fmt_duration(task.estimated_minutes or 0)} ({task.priority})"
                )
            return 0

    raise ValueError(f"不明な planning コマンドです: {args.planning_command}")

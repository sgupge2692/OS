"""Focus & Behavior Optimization System の CLI。"""

from __future__ import annotations

import argparse
import json

from core.config import Settings
from core.focus import (
    APP_CATEGORIES,
    EXPERIMENT_METRICS,
    INTERRUPTION_CATEGORIES,
    FocusStore,
)
from core.focus_study import (
    FocusStudyError,
    candidate_tasks,
    finish_study_focus,
    review_session,
    start_study_focus,
)
from core.study import StudyStore


def add_focus_parser(sub: argparse._SubParsersAction) -> None:
    focus = sub.add_parser("focus", help="集中セッション・学習目標・アプリ使用ログ")
    focus_sub = focus.add_subparsers(dest="focus_command", required=True)

    goal = focus_sub.add_parser("goal", help="学習目標")
    goal_sub = goal.add_subparsers(dest="goal_command", required=True)
    goal_set = goal_sub.add_parser("set", help="日次/週次の学習目標を設定する")
    goal_set.add_argument("--daily-minutes", type=int, required=True, help="1日の目標(分)")
    goal_set.add_argument("--weekly-minutes", type=int, help="1週間の目標(分)")
    goal_set.add_argument("--description", help="目標の説明")
    goal_set.add_argument("--subject", help="既定の科目")
    goal_set.add_argument(
        "--default-session-minutes", type=int, help="既定の集中時間(分)"
    )
    goal_set.add_argument("--json", action="store_true", help="JSON で出力する")
    goal_show = goal_sub.add_parser("show", help="現在の学習目標を表示する")
    goal_show.add_argument("--json", action="store_true", help="JSON で出力する")

    consent = focus_sub.add_parser("consent", help="アプリ使用ログの同意管理")
    consent_sub = consent.add_subparsers(dest="consent_command", required=True)
    consent_status = consent_sub.add_parser("status", help="同意状態を表示する")
    consent_status.add_argument("--json", action="store_true", help="JSON で出力する")
    consent_enable = consent_sub.add_parser("enable", help="明示的な同意でログ収集を有効にする")
    consent_enable.add_argument(
        "--confirm", action="store_true", help="同意を明示的に確認する（必須）"
    )
    consent_enable.add_argument("--json", action="store_true", help="JSON で出力する")
    consent_disable = consent_sub.add_parser("disable", help="同意を撤回してログ収集を止める")
    consent_disable.add_argument("--json", action="store_true", help="JSON で出力する")

    app = focus_sub.add_parser("app", help="アプリ使用ログ（同意後のみ）")
    app_sub = app.add_subparsers(dest="app_command", required=True)
    app_log = app_sub.add_parser("log", help="アプリ使用を記録する")
    app_log.add_argument("app_name", help="アプリ名")
    app_log.add_argument("--minutes", type=int, required=True, help="使用時間(分)")
    app_log.add_argument("--date", help="使用日 (既定: 今日)")
    app_log.add_argument("--category", choices=APP_CATEGORIES, default="other")
    app_log.add_argument("--note", help="メモ")
    app_log.add_argument("--json", action="store_true", help="JSON で出力する")
    app_list = app_sub.add_parser("list", help="アプリ使用ログ一覧")
    app_list.add_argument("--days", type=int, default=7, help="直近日数 (既定: 7)")
    app_list.add_argument("--limit", type=int, default=100, help="最大件数 (既定: 100)")
    app_list.add_argument("--json", action="store_true", help="JSON で出力する")
    app_switch = app_sub.add_parser("switch", help="アプリ切り替えを記録する（同意後のみ）")
    app_switch.add_argument("--from-app", required=True, help="切り替え前のアプリ")
    app_switch.add_argument("--to-app", required=True, help="切り替え後のアプリ")
    app_switch.add_argument("--session-id", help="関連する集中セッションID")
    app_switch.add_argument("--occurred-at", help="発生時刻 ISO (既定: 現在 UTC)")
    app_switch.add_argument("--json", action="store_true", help="JSON で出力する")

    session = focus_sub.add_parser("session", help="集中セッション")
    session_sub = session.add_subparsers(dest="session_command", required=True)
    session_start = session_sub.add_parser("start", help="集中セッションを開始する")
    session_start.add_argument("--topic", required=True, help="学習内容・トピック")
    session_start.add_argument("--goal-minutes", type=int, required=True, help="予定時間(分)")
    session_start.add_argument("--date", help="開始日 (既定: 今日)")
    session_start.add_argument("--started-at", help="開始時刻 ISO (既定: 現在 UTC)")
    session_start.add_argument("--json", action="store_true", help="JSON で出力する")
    session_pause = session_sub.add_parser("pause", help="集中セッションを一時停止する")
    session_pause.add_argument("--session-id", help="セッションID (既定: 進行中)")
    session_pause.add_argument("--paused-at", help="一時停止時刻 ISO (既定: 現在 UTC)")
    session_pause.add_argument("--json", action="store_true", help="JSON で出力する")
    session_resume = session_sub.add_parser("resume", help="一時停止中のセッションを再開する")
    session_resume.add_argument("--session-id", help="セッションID (既定: 進行中)")
    session_resume.add_argument("--resumed-at", help="再開時刻 ISO (既定: 現在 UTC)")
    session_resume.add_argument("--json", action="store_true", help="JSON で出力する")
    session_end = session_sub.add_parser("end", help="進行中の集中セッションを終了する")
    session_end.add_argument("--session-id", help="セッションID (既定: 進行中)")
    session_end.add_argument("--minutes", type=int, help="実時間(分)。省略時は経過時間")
    session_end.add_argument("--abandon", action="store_true", help="中断・放棄として終了する")
    session_end.add_argument("--ended-at", help="終了時刻 ISO (既定: 現在 UTC)")
    session_end.add_argument("--json", action="store_true", help="JSON で出力する")
    session_interrupt = session_sub.add_parser("interrupt", help="中断を記録する")
    session_interrupt.add_argument("--session-id", help="セッションID (既定: 進行中)")
    session_interrupt.add_argument("--reason", required=True, help="中断の理由")
    session_interrupt.add_argument(
        "--category", choices=INTERRUPTION_CATEGORIES, default="other"
    )
    session_interrupt.add_argument("--occurred-at", help="発生時刻 ISO (既定: 現在 UTC)")
    session_interrupt.add_argument("--json", action="store_true", help="JSON で出力する")
    session_reflect = session_sub.add_parser("reflect", help="セッションを振り返る")
    session_reflect.add_argument("--session-id", help="セッションID (既定: 最新の完了)")
    session_reflect.add_argument("--note", required=True, help="振り返りメモ")
    session_reflect.add_argument("--rating", type=int, help="評価 1〜5")
    session_reflect.add_argument("--json", action="store_true", help="JSON で出力する")
    session_list = session_sub.add_parser("list", help="セッション一覧")
    session_list.add_argument("--limit", type=int, default=100, help="最大件数 (既定: 100)")
    session_list.add_argument("--status", choices=("active", "completed", "abandoned"))
    session_list.add_argument("--json", action="store_true", help="JSON で出力する")

    status = focus_sub.add_parser("status", help="今日の集中状況を表示する")
    status.add_argument("--day", help="対象日 YYYY-MM-DD (既定: 今日)")
    status.add_argument("--json", action="store_true", help="JSON で出力する")

    analyze = focus_sub.add_parser("analyze", help="集中時間・中断・アプリ使用を分析する")
    analyze.add_argument("--days", type=int, default=7, help="集計日数 (既定: 7)")
    analyze.add_argument("--today", help="基準日 YYYY-MM-DD (既定: 今日)")
    analyze.add_argument("--json", action="store_true", help="JSON で出力する")

    suggest = focus_sub.add_parser("suggest", help="Soft Focus の改善提案を表示する")
    suggest.add_argument("--days", type=int, default=7, help="集計日数 (既定: 7)")
    suggest.add_argument("--today", help="基準日 YYYY-MM-DD (既定: 今日)")
    suggest.add_argument("--json", action="store_true", help="JSON で出力する")

    adaptive = focus_sub.add_parser("adaptive", help="Adaptive Focus の分析と提案")
    adaptive_sub = adaptive.add_subparsers(dest="adaptive_command", required=True)
    adaptive_show = adaptive_sub.add_parser("show", help="時間帯・切り替え・復帰時間を分析して提案する")
    adaptive_show.add_argument("--days", type=int, default=7, help="集計日数 (既定: 7)")
    adaptive_show.add_argument("--today", help="基準日 YYYY-MM-DD (既定: 今日)")
    adaptive_show.add_argument("--json", action="store_true", help="JSON で出力する")
    adaptive_apply = adaptive_sub.add_parser(
        "apply", help="確認済みの提案だけをローカル設定へ適用する"
    )
    adaptive_apply.add_argument("--suggestion-id", required=True, help="適用する提案ID")
    adaptive_apply.add_argument("--days", type=int, default=7, help="集計日数 (既定: 7)")
    adaptive_apply.add_argument("--today", help="基準日 YYYY-MM-DD (既定: 今日)")
    adaptive_apply.add_argument(
        "--confirm", action="store_true", help="設定変更を明示的に確認する（必須）"
    )
    adaptive_apply.add_argument("--json", action="store_true", help="JSON で出力する")

    experiment = focus_sub.add_parser("experiment", help="Focus Experiment（自己比較）")
    experiment_sub = experiment.add_subparsers(dest="experiment_command", required=True)
    experiment_create = experiment_sub.add_parser("create", help="比較実験を作成する")
    experiment_create.add_argument("--name", required=True, help="実験名")
    experiment_create.add_argument("--hypothesis", help="仮説")
    experiment_create.add_argument("--variant-a", default="A", help="条件Aの名前")
    experiment_create.add_argument("--variant-b", default="B", help="条件Bの名前")
    experiment_create.add_argument(
        "--metric", choices=EXPERIMENT_METRICS, default="focus_minutes"
    )
    experiment_create.add_argument("--json", action="store_true", help="JSON で出力する")
    experiment_list = experiment_sub.add_parser("list", help="実験一覧")
    experiment_list.add_argument("--limit", type=int, default=100)
    experiment_list.add_argument("--json", action="store_true", help="JSON で出力する")
    experiment_record = experiment_sub.add_parser("record", help="実験の記録を追加する")
    experiment_record.add_argument("--experiment-id", required=True, help="実験ID")
    experiment_record.add_argument("--variant", choices=("a", "b"), required=True)
    experiment_record.add_argument("--session-id", help="関連する終了済みセッションID")
    experiment_record.add_argument("--minutes", type=int, help="集中時間(分)")
    experiment_record.add_argument("--interruptions", type=int, help="中断回数")
    experiment_record.add_argument("--progress-pct", type=int, help="進捗率 0〜100")
    experiment_record.add_argument("--focus-rating", type=int, help="主観的集中度 1〜5")
    experiment_record.add_argument("--fatigue", type=int, help="疲労度 1〜5")
    experiment_record.add_argument("--note", help="メモ")
    experiment_record.add_argument("--date", help="実施日 YYYY-MM-DD")
    experiment_record.add_argument("--json", action="store_true", help="JSON で出力する")
    experiment_compare = experiment_sub.add_parser("compare", help="条件A/Bを比較する")
    experiment_compare.add_argument("experiment_id", help="実験ID")
    experiment_compare.add_argument("--json", action="store_true", help="JSON で出力する")

    study_group = focus_sub.add_parser("study", help="学習タスクと Focus セッションの連携")
    study_sub = study_group.add_subparsers(dest="focus_study_command", required=True)
    study_tasks = study_sub.add_parser("tasks", help="集中対象にできる未完了タスク一覧")
    study_tasks.add_argument("--query", help="タイトル・科目・ID で絞り込む")
    study_tasks.add_argument("--limit", type=int, default=100, help="最大件数 (既定: 100)")
    study_tasks.add_argument("--json", action="store_true", help="JSON で出力する")
    study_start = study_sub.add_parser("start", help="学習タスクを選んで集中セッションを開始する")
    study_start_target = study_start.add_mutually_exclusive_group(required=True)
    study_start_target.add_argument("--task-id", help="学習タスクID")
    study_start_target.add_argument("--query", help="タイトル・科目名・ID 前方一致")
    study_start.add_argument("--minutes", type=int, help="予定時間(分)。省略時はタスクまたは目標の既定値")
    study_start.add_argument("--date", help="開始日 (既定: 今日)")
    study_start.add_argument("--started-at", help="開始時刻 ISO (既定: 現在 UTC)")
    study_start.add_argument("--json", action="store_true", help="JSON で出力する")
    study_review = study_sub.add_parser("review", help="終了後の実績と完了確認待ちを表示する")
    study_review.add_argument("--session-id", help="集中セッションID (既定: 最新の連携セッション)")
    study_review.add_argument("--json", action="store_true", help="JSON で出力する")
    study_finish = study_sub.add_parser("finish", help="完了確認後に学習履歴を更新し未完了を繰り越す")
    study_finish.add_argument("--session-id", help="集中セッションID (既定: 最新の連携セッション)")
    study_finish_result = study_finish.add_mutually_exclusive_group(required=True)
    study_finish_result.add_argument("--completed", action="store_true", help="ユーザーが完了を確認した")
    study_finish_result.add_argument("--not-completed", action="store_true", help="未完了として記録する")
    study_finish.add_argument(
        "--carryover-date", help="未完了分の繰越先 YYYY-MM-DD (未完了時のみ)"
    )
    study_finish.add_argument("--material", help="学習履歴の教材名")
    study_finish.add_argument("--start-page", type=int, help="学習した開始ページ")
    study_finish.add_argument("--end-page", type=int, help="学習した終了ページ")
    study_finish.add_argument("--notes", help="学習履歴のメモ")
    study_finish.add_argument(
        "--confirm", action="store_true", help="履歴更新を明示的に確認する（必須）"
    )
    study_finish.add_argument("--json", action="store_true", help="JSON で出力する")


def _store(settings: Settings) -> FocusStore:
    return FocusStore(settings.data_root / "focus.db")


def _fmt_duration(minutes: int) -> str:
    hours, remainder = divmod(int(minutes), 60)
    if hours:
        return f"{hours}時間{remainder}分"
    return f"{remainder}分"


def _print_json(value: dict | list) -> None:
    print(json.dumps(value, ensure_ascii=False))


def run_focus(args: argparse.Namespace, settings: Settings) -> int:
    store = _store(settings)

    if args.focus_command == "goal":
        return _run_goal(args, store)
    if args.focus_command == "consent":
        return _run_consent(args, store)
    if args.focus_command == "app":
        return _run_app(args, store)
    if args.focus_command == "session":
        return _run_session(args, store)
    if args.focus_command == "status":
        status = store.status(day=args.day)
        if args.json:
            _print_json(status)
            return 0
        print(
            f"{status['date']}: {status['sessions']} セッション / "
            f"{_fmt_duration(status['focus_minutes'])} / 中断 {status['interruptions']} 回"
        )
        if status["goal"]:
            print(
                f"目標: {status['goal']['daily_minutes']} 分/日 / "
                f"達成率 {status['daily_progress']:.0%}"
            )
        else:
            print("目標: 未設定")
        if status["active_session"]:
            state = "一時停止中" if status["active_session"]["paused"] else "集中中"
            print(
                f"{state}: {status['active_session']['topic']} "
                f"(実集中 {status.get('active_focus_minutes', 0)} 分)"
            )
        return 0
    if args.focus_command == "analyze":
        analysis = store.analyze(days=args.days, today=args.today)
        if args.json:
            _print_json(analysis)
            return 0
        _print_analysis(analysis)
        return 0
    if args.focus_command == "suggest":
        result = store.suggest(days=args.days, today=args.today)
        if args.json:
            _print_json(result)
            return 0
        print("Soft Focus の改善提案:")
        for item in result["suggestions"]:
            print(f"  - {item}")
        print(f"推奨セッション: {result['soft_focus']['recommended_session_minutes']} 分")
        print(f"強制アプリ制限: {'有効' if result['soft_focus']['enforce_app_blocking'] else '無効'}")
        return 0
    if args.focus_command == "adaptive":
        return _run_adaptive(args, store)
    if args.focus_command == "experiment":
        return _run_experiment(args, store)
    if args.focus_command == "study":
        return _run_focus_study(args, settings, store)
    raise ValueError(f"不明な focus コマンドです: {args.focus_command}")


def _run_goal(args: argparse.Namespace, store: FocusStore) -> int:
    if args.goal_command == "set":
        goal = store.set_goal(
            daily_minutes=args.daily_minutes,
            weekly_minutes=args.weekly_minutes,
            description=args.description,
            subject=args.subject,
            default_session_minutes=args.default_session_minutes,
        )
        if args.json:
            _print_json(goal.to_dict())
        else:
            weekly = f" / 週 {goal.weekly_minutes} 分" if goal.weekly_minutes else ""
            print(
                f"学習目標を設定しました: {goal.daily_minutes} 分/日{weekly} "
                f"/ 既定 {goal.default_session_minutes} 分"
            )
        return 0
    if args.goal_command == "show":
        goal = store.get_goal()
        if args.json:
            _print_json(goal.to_dict() if goal else {})
            return 0
        if goal is None:
            print("学習目標は未設定です")
            return 0
        weekly = f" / 週 {goal.weekly_minutes} 分" if goal.weekly_minutes else ""
        print(
            f"学習目標: {goal.daily_minutes} 分/日{weekly} / 既定 {goal.default_session_minutes} 分"
        )
        if goal.subject:
            print(f"  科目: {goal.subject}")
        if goal.description:
            print(f"  {goal.description}")
        return 0
    raise ValueError(f"不明な goal コマンドです: {args.goal_command}")


def _run_consent(args: argparse.Namespace, store: FocusStore) -> int:
    if args.consent_command == "enable":
        consent = store.set_consent(True, confirmed=args.confirm)
    elif args.consent_command == "disable":
        consent = store.set_consent(False)
    else:
        consent = store.consent_status()
    if args.json:
        _print_json(consent.to_dict())
    elif consent.enabled:
        print("アプリ使用ログの収集: 同意済み（ローカルのみ）")
    else:
        print("アプリ使用ログの収集: 未同意")
    return 0


def _run_app(args: argparse.Namespace, store: FocusStore) -> int:
    if args.app_command == "log":
        usage = store.record_app_usage(
            args.app_name,
            args.minutes,
            used_on=args.date,
            category=args.category,
            note=args.note,
        )
        if args.json:
            _print_json(usage.to_dict())
        else:
            print(f"アプリ使用を記録しました: {usage.used_on} {usage.app_name} {usage.minutes} 分")
        return 0
    if args.app_command == "switch":
        switch = store.record_app_switch(
            args.from_app,
            args.to_app,
            session_id=args.session_id,
            occurred_at=args.occurred_at,
        )
        if args.json:
            _print_json(switch.to_dict())
        else:
            print(f"アプリ切り替えを記録しました: {switch.from_app} → {switch.to_app}")
        return 0
    if args.app_command == "list":
        from datetime import date, timedelta

        since = (date.today() - timedelta(days=max(args.days, 1) - 1)).isoformat()
        items = store.list_app_usage(since=since, limit=args.limit)
        if args.json:
            _print_json([item.to_dict() for item in items])
            return 0
        if not items:
            print("アプリ使用ログはありません")
            return 0
        for item in items:
            print(f"{item.used_on} {item.app_name} {item.minutes} 分 ({item.category})")
        return 0
    raise ValueError(f"不明な app コマンドです: {args.app_command}")


def _run_session(args: argparse.Namespace, store: FocusStore) -> int:
    if args.session_command == "start":
        session = store.start_session(
            args.topic,
            args.goal_minutes,
            started_on=args.date,
            started_at=args.started_at,
        )
        if args.json:
            _print_json(session.to_dict())
        else:
            print(f"集中セッション開始: [{session.id[:8]}] {session.topic} {session.planned_minutes} 分")
        return 0
    if args.session_command == "pause":
        session = store.pause_session(args.session_id, paused_at=args.paused_at)
        if args.json:
            _print_json(session.to_dict())
        else:
            print(f"一時停止: [{session.id[:8]}] {session.topic}")
        return 0
    if args.session_command == "resume":
        session = store.resume_session(args.session_id, resumed_at=args.resumed_at)
        if args.json:
            _print_json(session.to_dict())
        else:
            print(f"再開: [{session.id[:8]}] {session.topic}")
        return 0
    if args.session_command == "end":
        session = store.end_session(
            args.session_id,
            actual_minutes=args.minutes,
            abandon=args.abandon,
            ended_at=args.ended_at,
        )
        if args.json:
            _print_json(session.to_dict())
        else:
            print(
                f"集中セッション終了: [{session.id[:8]}] {session.topic} "
                f"{_fmt_duration(session.actual_minutes or 0)} ({session.status})"
            )
        return 0
    if args.session_command == "interrupt":
        interruption = store.add_interruption(
            args.reason,
            session_id=args.session_id,
            category=args.category,
            occurred_at=args.occurred_at,
        )
        if args.json:
            _print_json(interruption.to_dict())
        else:
            print(f"中断を記録しました: {interruption.reason} ({interruption.category})")
        return 0
    if args.session_command == "reflect":
        session = store.reflect_session(
            args.note, rating=args.rating, session_id=args.session_id
        )
        if args.json:
            _print_json(session.to_dict())
        else:
            rating = f" / 評価 {session.rating}" if session.rating else ""
            print(f"振り返りを記録しました: [{session.id[:8]}]{rating}")
        return 0
    if args.session_command == "list":
        sessions = store.list_sessions(limit=args.limit, status=args.status)
        if args.json:
            _print_json([item.to_dict() for item in sessions])
            return 0
        if not sessions:
            print("集中セッションはありません")
            return 0
        for item in sessions:
            minutes = item.actual_minutes if item.actual_minutes is not None else item.planned_minutes
            print(
                f"{item.started_on} [{item.id[:8]}] {item.status:9} "
                f"{_fmt_duration(minutes)} 中断{item.interruption_count} {item.topic}"
            )
        return 0
    raise ValueError(f"不明な session コマンドです: {args.session_command}")


def _run_adaptive(args: argparse.Namespace, store: FocusStore) -> int:
    if args.adaptive_command == "apply":
        result = store.apply_adaptive_suggestion(
            args.suggestion_id,
            days=args.days,
            today=args.today,
            confirmed=args.confirm,
        )
        if args.json:
            _print_json(result)
            return 0
        settings = result["settings"]
        print(f"提案を適用しました: {result['title']}")
        print(
            f"設定: {settings['session_minutes']} 分集中 / {settings['break_minutes']} 分休憩 / "
            f"開始時刻 {settings['preferred_start_hour']} / "
            f"娯楽アプリ警告 {'有効' if settings['app_warning_enabled'] else '無効'}"
        )
        print("強制アプリ制限: 無効（警告のみ）")
        return 0
    result = store.adaptive_suggest(days=args.days, today=args.today)
    if args.json:
        _print_json(result)
        return 0
    observations = result["observations"]
    print(f"Adaptive Focus ({result['period']['start']} 〜 {result['period']['end']})")
    print("時間帯別:")
    for item in observations["time_of_day"]:
        print(
            f"  {item['label']}: {item['sessions']} セッション / "
            f"{item['focus_minutes']} 分 / 平均 {item['avg_session_minutes']} 分"
        )
    switches = observations["app_switches"]
    print(f"アプリ切り替え: {switches['count']} 回")
    for item in switches["by_pair"][:5]:
        print(f"  {item['from_app']} → {item['to_app']}: {item['count']} 回")
    returns = observations["break_return"]
    print(
        f"休憩からの復帰: {returns['count']} 回 / 平均 {returns['avg_minutes']} 分 "
        f"/ 中央値 {returns['median_minutes']} 分"
    )
    print("改善提案（すべてユーザー承認が必要。自動変更なし）:")
    for item in result["suggestions"]:
        print(f"  [{item['id']}] {item['title']}")
        print(f"    理由: {item['reason']}")
        print("    適用: focus adaptive apply --suggestion-id " + item["id"] + " --confirm")
    print(f"強制アプリ制限: {'有効' if result['enforce_app_blocking'] else '無効'}")
    return 0


def _run_experiment(args: argparse.Namespace, store: FocusStore) -> int:
    if args.experiment_command == "create":
        experiment = store.create_experiment(
            args.name,
            hypothesis=args.hypothesis,
            variant_a=args.variant_a,
            variant_b=args.variant_b,
            metric=args.metric,
        )
        if args.json:
            _print_json(experiment.to_dict())
        else:
            print(
                f"実験を作成しました: [{experiment.id[:8]}] {experiment.name} "
                f"({experiment.variant_a} vs {experiment.variant_b} / {experiment.metric})"
            )
        return 0
    if args.experiment_command == "list":
        experiments = store.list_experiments(limit=args.limit)
        if args.json:
            _print_json([item.to_dict() for item in experiments])
            return 0
        if not experiments:
            print("実験はありません")
            return 0
        for item in experiments:
            print(
                f"[{item.id[:8]}] {item.name} "
                f"({item.variant_a} vs {item.variant_b} / {item.metric})"
            )
        return 0
    if args.experiment_command == "record":
        run = store.record_experiment_run(
            args.experiment_id,
            args.variant,
            session_id=args.session_id,
            focus_minutes=args.minutes,
            interruptions=args.interruptions,
            progress_pct=args.progress_pct,
            focus_rating=args.focus_rating,
            fatigue=args.fatigue,
            note=args.note,
            occurred_on=args.date,
        )
        if args.json:
            _print_json(run.to_dict())
        else:
            print(
                f"実験記録を追加しました: [{run.experiment_id[:8]}] "
                f"{run.variant} {run.focus_minutes} 分 中断{run.interruptions}"
            )
        return 0
    if args.experiment_command == "compare":
        result = store.compare_experiment(args.experiment_id)
        if args.json:
            _print_json(result)
            return 0
        experiment = result["experiment"]
        counts = result["counts"]
        print(
            f"実験: {experiment['name']} ({experiment['variant_a']} vs {experiment['variant_b']})"
        )
        print(f"記録数: A {counts['a']} / B {counts['b']}")
        for key in ("a", "b"):
            item = result["by_variant"][key]
            print(
                f"  {item['label']}: 集中 {item['focus_minutes']} 分 / "
                f"中断 {item['interruptions']} / 進捗 {item['progress_pct']}% / "
                f"集中度 {item['focus_rating']} / 疲労 {item['fatigue']}"
            )
        primary = result["primary_metric"]
        print(f"主要指標 {primary} の差 (B-A): {result['primary_delta']}")
        print(result["interpretation"])
        print(f"結論を断定: {'はい' if result['conclusive'] else 'いいえ'}")
        print(result["disclaimer"])
        return 0
    raise ValueError(f"不明な experiment コマンドです: {args.experiment_command}")


def _print_analysis(analysis: dict) -> None:
    period = analysis["period"]
    print(f"期間: {period['start']} 〜 {period['end']} ({period['days']}日)")
    print(
        f"集中: {analysis['sessions']} セッション / "
        f"{_fmt_duration(analysis['focus_minutes'])} / 平均 {analysis['avg_session_minutes']} 分"
    )
    print(
        f"中断: {analysis['interruptions']} 回 / "
        f"1セッション平均 {analysis['interruptions_per_session']} 回"
    )
    print(f"完了率: {analysis['completion_rate']:.0%}")
    if analysis["by_topic"]:
        print("トピック別:")
        for item in analysis["by_topic"]:
            print(f"  {item['topic']}: {_fmt_duration(item['focus_minutes'])}")
    if analysis["interruptions_by_reason"]:
        print("中断理由:")
        for item in analysis["interruptions_by_reason"]:
            print(f"  {item['reason']}: {item['count']} 回")
    usage = analysis["app_usage"]
    print(f"アプリ使用: {_fmt_duration(usage['total_minutes'])}")
    for item in usage["by_app"]:
        print(f"  {item['app_name']}: {item['minutes']} 分")
    progress = analysis["goal_progress"]
    if progress["daily_target"]:
        print(
            f"今日の目標: {progress['today_focus_minutes']}/{progress['daily_target']} 分 "
            f"({progress['achievement']:.0%}) / 達成 {progress['days_met']} 日"
        )
    switches = analysis["app_switches"]
    print(f"アプリ切り替え: {switches['count']} 回")
    returns = analysis["break_return"]
    if returns["count"]:
        print(
            f"休憩からの復帰: {returns['count']} 回 / 平均 {returns['avg_minutes']} 分"
        )


def _run_focus_study(args: argparse.Namespace, settings: Settings, focus: FocusStore) -> int:
    study = StudyStore(settings.data_root / "study.db")
    try:
        if args.focus_study_command == "tasks":
            tasks = candidate_tasks(study, focus, query=args.query, limit=args.limit)
            if args.json:
                _print_json(tasks)
                return 0
            if not tasks:
                print("対象の未完了タスクはありません")
                return 0
            for task in tasks:
                due = task.get("due_on") or "-"
                print(
                    f"{task['id'][:8]} {due:10} {task['course']:20} "
                    f"{task['title']} (推定 {task['suggested_minutes']} 分)"
                )
            return 0
        if args.focus_study_command == "start":
            result = start_study_focus(
                study,
                focus,
                task_id=args.task_id,
                query=args.query,
                planned_minutes=args.minutes,
                started_on=args.date,
                started_at=args.started_at,
            )
            if args.json:
                _print_json(result)
                return 0
            session = result["session"]
            print(
                f"学習タスクで集中開始: [{session['id'][:8]}] {session['topic']} "
                f"{session['planned_minutes']} 分"
            )
            print("中断: focus session interrupt / 一時停止: focus session pause / 終了: focus session end")
            return 0
        if args.focus_study_command == "review":
            result = review_session(study, focus, session_id=args.session_id)
            if args.json:
                _print_json(result)
                return 0
            print(
                f"セッション [{result['session']['id'][:8]}]: "
                f"実集中 {result['actual_minutes']} 分 / 中断 {len(result['interruptions'])} 回"
            )
            print(f"タスク: {result['task']['course']} {result['task']['title']}")
            print(
                f"推定 {result['estimated_minutes']} 分 / 残り目安 {result['remaining_minutes']} 分"
            )
            if result["recorded"]:
                print(f"学習結果: 確定済み ({result['outcome']})")
            else:
                print(
                    "学習履歴は未更新です。完了確認後に "
                    "focus study finish --completed または --not-completed --confirm を実行してください"
                )
            return 0
        if args.focus_study_command == "finish":
            result = finish_study_focus(
                study,
                focus,
                session_id=args.session_id,
                completed=True if args.completed else False,
                confirmed=args.confirm,
                material=args.material,
                start_page=args.start_page,
                end_page=args.end_page,
                notes=args.notes,
                carryover_date=args.carryover_date,
            )
            if args.json:
                _print_json(result)
                return 0
            minutes = result["study_session"]["minutes"] if result["study_session"] else 0
            print(
                f"学習結果を確定: {result['outcome']} / 履歴 {_fmt_duration(minutes)}"
            )
            if result["carryover"]:
                carry = result["carryover"]
                print(
                    f"未完了分を {carry['to_due']} に繰越 "
                    f"(残り目安 {carry['remaining_minutes']} 分)"
                )
            return 0
    except FocusStudyError as exc:
        if args.json:
            _print_json({"error": str(exc)})
        else:
            print(f"エラー: {exc}", file=__import__("sys").stderr)
        return 1
    raise ValueError(f"不明な focus study コマンドです: {args.focus_study_command}")

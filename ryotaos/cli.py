"""RyotaOS command line interface.

使い方:
    python -m ryotaos lecture process "/path/video.mp4" --course operating_system
    python -m ryotaos lecture batch ~/Downloads --pattern 'Tp9*.mp4'
    python -m ryotaos jobs list
    python -m ryotaos jobs retry JOB_ID
    python -m ryotaos skills list
    python -m ryotaos skills specs --json
    python -m ryotaos study log operating_system --minutes 45 --start-page 98 --end-page 100
    python -m ryotaos study plan create operating_system --start-page 98 --end-page 260 --exam 2026-01-20
    python -m ryotaos study analytics --days 7
    python -m ryotaos planning today
    python -m ryotaos planning review daily
    python -m ryotaos fitness status --days 7
    python -m ryotaos fitness suggest ベンチプレス
    python -m ryotaos career applications list
    python -m ryotaos career deadlines
    python -m ryotaos daily
    python -m ryotaos exam generate operating_system
    python -m ryotaos notify
    python -m ryotaos agent ask "今日のTODO"
    python -m ryotaos agent ask "「数学」を45分勉強した" --execute
    python -m ryotaos knowledge add --title "メモ" --content "本文" --tag memo
    python -m ryotaos knowledge search 機械学習
    python -m ryotaos knowledge export --out ~/vault/inbox
    python -m ryotaos code plan --task "バグ修正" --patch fix.diff
    python -m ryotaos code apply --task "バグ修正" --patch fix.diff
    python -m ryotaos gui --port 8765
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from agents.coding_agent import CodingError
from core.backup import BackupError
from core.career import CareerError
from core.config import ConfigError, Settings, load_settings
from core.exam_generator import ExamError
from core.fitness import FitnessError
from core.focus import FocusError
from core.knowledge import KnowledgeError
from core.llm import LLMError
from core.logging import setup_logging
from core.notifications import NotificationError
from core.state import JobStore
from core.study import StudyError
from core.version import __version__
from ryotaos.agent_cli import add_agent_parser, run_agent
from ryotaos.backup_cli import add_backup_parser, run_backup
from ryotaos.behavior_cli import add_behavior_parser, run_behavior
from ryotaos.career_cli import add_career_parser, run_career
from ryotaos.coding_cli import add_coding_parser, run_coding
from ryotaos.daily_cli import add_daily_parser, run_daily
from ryotaos.exam_cli import add_exam_parser, run_exam
from ryotaos.fitness_cli import add_fitness_parser, run_fitness
from ryotaos.focus_cli import add_focus_parser, run_focus
from ryotaos.gui_cli import GuiError, add_gui_parser, run_gui
from ryotaos.improvement_cli import add_improvement_parser, run_improvement
from ryotaos.insights_cli import add_insights_parser, run_insights
from ryotaos.knowledge_cli import add_knowledge_parser, run_knowledge
from ryotaos.llm_cli import add_llm_parser, run_llm
from ryotaos.notify_cli import add_notify_parser, run_notify
from ryotaos.planning_cli import add_planning_parser, run_planning
from ryotaos.review_cli import add_review_parser, run_review
from ryotaos.study_cli import add_study_parser, run_study
from ryotaos.university_cli import add_university_parser, run_university
from services.lecture_pipeline import (
    PipelineError,
    PipelineResult,
    process_batch,
    process_lecture,
)

SUCCESS_STATUSES = ("DONE", "READY")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ryotaos", description="RyotaOS CLI")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--settings", type=Path, help="設定ファイル (既定: config/settings.json)")
    sub = parser.add_subparsers(dest="command", required=True)

    lecture = sub.add_parser("lecture", help="講義動画の処理")
    lecture_sub = lecture.add_subparsers(dest="lecture_command", required=True)

    def add_process_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--course", help="科目 slug / 科目名 (省略時はファイル名から判定)")
        p.add_argument("--force", action="store_true", help="既存出力を上書きする")
        p.add_argument("--no-move", action="store_true", help="原本を lectures/ へ移動しない")
        p.add_argument("--dry-run", action="store_true", help="判定と予定パスだけ表示する")
        p.add_argument("--json", action="store_true", help="結果を JSON で出力する")

    process = lecture_sub.add_parser("process", help="講義動画を1本処理する")
    process.add_argument("path", type=Path, help="動画ファイル")
    add_process_args(process)

    batch = lecture_sub.add_parser("batch", help="ディレクトリ内の動画を一括処理する")
    batch.add_argument("directory", type=Path, help="動画があるディレクトリ")
    batch.add_argument("--pattern", default="*.mp4", help="ファイルパターン (既定: *.mp4)")
    add_process_args(batch)

    jobs = sub.add_parser("jobs", help="ジョブ一覧・再実行")
    jobs_sub = jobs.add_subparsers(dest="jobs_command", required=True)

    jobs_list = jobs_sub.add_parser("list", help="ジョブ一覧")
    jobs_list.add_argument("--status", help="ステータスで絞り込む")
    jobs_list.add_argument("--limit", type=int, default=50, help="最大件数 (既定: 50)")
    jobs_list.add_argument("--json", action="store_true", help="JSON で出力する")

    jobs_retry = jobs_sub.add_parser("retry", help="失敗・保留ジョブを再実行する")
    jobs_retry.add_argument("job_id", help="ジョブID")
    jobs_retry.add_argument("--force", action="store_true", help="既存出力を上書きする")
    jobs_retry.add_argument("--json", action="store_true", help="JSON で出力する")

    watcher = sub.add_parser("watcher", help="Downloads の自動監視")
    watcher_sub = watcher.add_subparsers(dest="watcher_command", required=True)
    watcher_run = watcher_sub.add_parser("run", help="監視を前景で実行する")
    watcher_run.add_argument("--once", action="store_true", help="1回だけスキャンして終了する")
    watcher_run.add_argument("--dry-run", action="store_true", help="判定だけ行い、変換・移動しない")
    watcher_run.add_argument("--quiet", action="store_true", help="標準出力を抑制する")
    watcher_run.add_argument("--poll-interval", type=float, help="スキャン間隔(秒)")
    watcher_run.add_argument("--stable-checks", type=int, help="安定とみなす連続観測回数")
    watcher_run.add_argument("--quiet-secs", type=float, help="更新なしとみなす秒数")
    watcher_sub.add_parser("start", help="launchd に登録して起動する")
    watcher_sub.add_parser("stop", help="launchd から解除する")
    watcher_sub.add_parser("status", help="launchd の状態を表示する")
    watcher_sub.add_parser("logs", help="監視ログを追う")

    add_agent_parser(sub)
    add_daily_parser(sub)
    add_behavior_parser(sub)
    add_insights_parser(sub)
    add_backup_parser(sub)
    add_improvement_parser(sub)
    add_exam_parser(sub)
    add_notify_parser(sub)
    add_knowledge_parser(sub)
    add_coding_parser(sub)
    add_review_parser(sub)
    add_llm_parser(sub)
    add_gui_parser(sub)

    skills = sub.add_parser("skills", help="Skill 一覧")
    skills_sub = skills.add_subparsers(dest="skills_command", required=True)
    skills_list = skills_sub.add_parser("list", help="登録されている Skill ファイル一覧")
    skills_list.add_argument("--json", action="store_true", help="JSON で出力する")

    skills_specs = skills_sub.add_parser("specs", help="登録されている Skill の仕様一覧")
    skills_specs.add_argument("--json", action="store_true", help="JSON で出力する")

    add_study_parser(sub)
    add_focus_parser(sub)
    add_planning_parser(sub)
    add_fitness_parser(sub)
    add_university_parser(sub)
    add_career_parser(sub)

    return parser


def _print_result(result: PipelineResult, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
        return

    if result.dry_run:
        print(f"[dry-run] {result.status}: {result.source}")
        print(f"  course: {result.course_id}")
        print(f"  audio: {result.audio}")
        print(f"  transcript: {result.transcript}")
        print(f"  lecture: {result.lecture}")
    elif result.status == "DONE":
        label = "スキップ(完了済み)" if result.skipped else "完了"
        print(f"{label}: {result.source} -> {result.course_id}")
        if result.audio:
            print(f"  audio: {result.audio}")
        if result.transcript:
            print(f"  transcript: {result.transcript}")
        if result.lecture:
            print(f"  lecture: {result.lecture}")
    elif result.status == "NEEDS_REVIEW":
        print(f"保留: {result.source}: {result.error}", file=sys.stderr)
    else:
        print(f"{result.status}: {result.source}: {result.error}", file=sys.stderr)

    for warning in result.warnings:
        print(f"警告: {warning}", file=sys.stderr)


def _exit_code(result: PipelineResult) -> int:
    return 0 if result.status in SUCCESS_STATUSES else 1


def _cmd_lecture_process(args, settings: Settings) -> int:
    result = process_lecture(
        args.path,
        settings=settings,
        course_id=args.course,
        force=args.force,
        move=not args.no_move,
        dry_run=args.dry_run,
    )
    _print_result(result, args.json)
    return _exit_code(result)


def _cmd_lecture_batch(args, settings: Settings) -> int:
    results = process_batch(
        args.directory,
        pattern=args.pattern,
        settings=settings,
        course_id=args.course,
        force=args.force,
        move=not args.no_move,
        dry_run=args.dry_run,
    )

    if args.json:
        print(json.dumps([r.to_dict() for r in results], ensure_ascii=False))
    else:
        for result in results:
            _print_result(result, False)
        done = sum(1 for r in results if r.status in SUCCESS_STATUSES)
        failed = len(results) - done
        print(f"合計 {len(results)} 件: 成功 {done} / 失敗・保留 {failed}")

    return 0 if all(r.status in SUCCESS_STATUSES for r in results) else 1


def _cmd_jobs_list(args, settings: Settings) -> int:
    store = JobStore(settings.database)
    jobs = store.list_jobs(status=args.status, limit=args.limit)

    if args.json:
        print(json.dumps([job.to_dict() for job in jobs], ensure_ascii=False))
        return 0

    if not jobs:
        print("ジョブはありません")
        return 0

    print(f"{'ID':8} {'STATUS':14} {'COURSE':24} {'ATT':>3}  SOURCE / ERROR")
    for job in jobs:
        course = job.course_id or "-"
        detail = Path(job.source_path).name
        if job.error:
            detail += f"  ({job.error})"
        print(f"{job.id[:8]:8} {job.status:14} {course:24} {job.attempts:>3}  {detail}")
    return 0


def _cmd_jobs_retry(args, settings: Settings) -> int:
    store = JobStore(settings.database)
    job = store.get(args.job_id)
    if job is None:
        print(f"エラー: ジョブが見つかりません: {args.job_id}", file=sys.stderr)
        return 1
    if job.status == "DONE":
        print("エラー: 完了済みのジョブです。再処理するには lecture process --force を使ってください", file=sys.stderr)
        return 1
    if job.status not in ("FAILED", "NEEDS_REVIEW"):
        print(f"エラー: {job.status} のジョブは retry できません", file=sys.stderr)
        return 1

    result = process_lecture(None, settings=settings, job_id=job.id, force=args.force)
    _print_result(result, args.json)
    return _exit_code(result)


def _service_command(action: str, settings: Settings) -> int:
    script = settings.repo_root / "services" / "downloads_watcher" / "service.sh"
    if not script.exists():
        print(f"エラー: サービススクリプトが見つかりません: {script}", file=sys.stderr)
        return 2
    return subprocess.run(["bash", str(script), action], check=False).returncode


def _cmd_watcher(args, settings: Settings) -> int:
    if args.watcher_command == "run":
        from services.downloads_watcher import DownloadsWatcher

        watcher = DownloadsWatcher(
            settings,
            dry_run=args.dry_run,
            quiet=args.quiet,
            poll_interval=args.poll_interval,
            stable_checks=args.stable_checks,
            quiet_sec=args.quiet_secs,
        )
        if args.once:
            results = watcher.scan()
            return 0 if all(r.status in SUCCESS_STATUSES for r in results) else 1
        watcher.run()
        return 0

    action = {
        "start": "install",
        "stop": "uninstall",
        "status": "status",
        "logs": "logs",
    }[args.watcher_command]
    return _service_command(action, settings)


def _cmd_skills_list(args, settings: Settings) -> int:
    root = settings.repo_root / "skills"
    files = sorted(
        path.relative_to(settings.repo_root).as_posix()
        for path in root.rglob("*.py")
        if "__pycache__" not in path.parts
    )
    if args.json:
        print(json.dumps(files, ensure_ascii=False))
    else:
        for name in files:
            print(name)
    return 0


def _cmd_skills_specs(args, settings: Settings) -> int:
    from skills.registry import build_registry

    specs = build_registry().specs()
    if args.json:
        print(json.dumps([spec.to_dict() for spec in specs], ensure_ascii=False))
        return 0

    if not specs:
        print("Skill は登録されていません")
        return 0

    print(f"{'NAME':24} {'VERSION':10} {'RISK':8} CAPABILITIES  DESCRIPTION")
    for spec in specs:
        capabilities = ",".join(spec.capabilities) or "-"
        print(
            f"{spec.name:24} {spec.version:10} {spec.risk_level:8} "
            f"{capabilities:12} {spec.description}"
        )
    return 0


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        settings = settings or load_settings(args.settings)
        setup_logging(settings.log_file)

        if args.command == "lecture" and args.lecture_command == "process":
            return _cmd_lecture_process(args, settings)
        if args.command == "lecture" and args.lecture_command == "batch":
            return _cmd_lecture_batch(args, settings)
        if args.command == "jobs" and args.jobs_command == "list":
            return _cmd_jobs_list(args, settings)
        if args.command == "jobs" and args.jobs_command == "retry":
            return _cmd_jobs_retry(args, settings)
        if args.command == "watcher":
            return _cmd_watcher(args, settings)
        if args.command == "university":
            return run_university(args, settings)
        if args.command == "skills" and args.skills_command == "list":
            return _cmd_skills_list(args, settings)
        if args.command == "skills" and args.skills_command == "specs":
            return _cmd_skills_specs(args, settings)
        if args.command == "study":
            return run_study(args, settings)
        if args.command == "focus":
            return run_focus(args, settings)
        if args.command == "planning":
            return run_planning(args, settings)
        if args.command == "fitness":
            return run_fitness(args, settings)
        if args.command == "career":
            return run_career(args, settings)
        if args.command == "agent":
            return run_agent(args, settings)
        if args.command == "daily":
            return run_daily(args, settings)
        if args.command == "behavior":
            return run_behavior(args, settings)
        if args.command == "insights":
            return run_insights(args, settings)
        if args.command == "backup":
            return run_backup(args, settings)
        if args.command == "improvement":
            return run_improvement(args, settings)
        if args.command == "exam":
            return run_exam(args, settings)
        if args.command == "notify":
            return run_notify(args, settings)
        if args.command == "knowledge":
            return run_knowledge(args, settings)
        if args.command == "code":
            return run_coding(args, settings)
        if args.command == "review":
            return run_review(args, settings)
        if args.command == "llm":
            return run_llm(args, settings)
        if args.command == "gui":
            return run_gui(args, settings)
    except (
        ConfigError,
        BackupError,
        PipelineError,
        StudyError,
        FocusError,
        FitnessError,
        CareerError,
        KnowledgeError,
        CodingError,
        ExamError,
        NotificationError,
        GuiError,
        LLMError,
    ) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2

    parser.error("不明なコマンドです")
    return 2


if __name__ == "__main__":
    sys.exit(main())

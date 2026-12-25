"""大学データの読み取り専用整理計画 CLI。"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from core.config import Settings
from core.gui_write import WriteError
from services.approval_flow import ApprovalError
from services.university_move import (
    DEFAULT_MOVE_SESSION,
    UniversityMoveError,
    approve_and_execute_moves,
    approve_move_request,
    build_move_preview,
    create_move_request,
)
from services.university_naming import REVIEW_FIELD_LABELS
from services.university_organization import (
    UniversityOrganizationError,
    build_university_report,
    scan_and_write_university_reports,
)

ACTION_LABELS = {
    "move": "移動",
    "review": "要確認",
    "skip_duplicate": "重複スキップ",
}


def add_university_parser(sub: argparse._SubParsersAction) -> None:
    university = sub.add_parser(
        "university", help="大学データの読み取り専用スキャン・整理計画"
    )
    university_sub = university.add_subparsers(dest="university_command", required=True)

    scan = university_sub.add_parser(
        "scan", help="manifest・重複レポート・計画を読み取り専用で作成する"
    )
    scan.add_argument("--out-dir", type=Path, help="JSON レポートの出力先")
    scan.add_argument("--university-root", type=Path, help="大学データのルートを上書き")
    scan.add_argument("--downloads", type=Path, help="Downloads を上書き")
    scan.add_argument("--json", action="store_true", help="結果全体を JSON で出力する")

    plan = university_sub.add_parser(
        "plan", help="ファイルを変更せず移動計画だけを表示する"
    )
    plan.add_argument("--university-root", type=Path, help="大学データのルートを上書き")
    plan.add_argument("--downloads", type=Path, help="Downloads を上書き")
    plan.add_argument("--json", action="store_true", help="計画を JSON で出力する")

    move = university_sub.add_parser(
        "move", help="承認付き移動のプレビューだけを表示する（読み取り専用）"
    )
    move.add_argument("--university-root", type=Path, help="大学データのルートを上書き")
    move.add_argument("--downloads", type=Path, help="Downloads を上書き")
    move.add_argument("--json", action="store_true", help="プレビューを JSON で出力する")

    move_request = university_sub.add_parser(
        "move-request", help="大学ファイル移動の高リスク承認依頼を作成する"
    )
    move_request.add_argument(
        "--session", default=DEFAULT_MOVE_SESSION, help="承認セッション名"
    )
    move_request.add_argument("--json", action="store_true", help="依頼を JSON で出力する")

    move_approve = university_sub.add_parser(
        "move-approve", help="大学ファイル移動の承認依頼を承認・実行する"
    )
    move_approve.add_argument("operation_id", help="承認対象の操作 ID")
    move_approve.add_argument("--confirm-phrase", required=True, help="確認フレーズ")
    move_approve.add_argument(
        "--reauth", action="store_true", help="再認証済みとして承認する"
    )
    move_approve.add_argument(
        "--confirm", action="store_true", help="承認を確定する"
    )
    move_approve.add_argument(
        "--approve-only", action="store_true", help="承認だけを行い実行しない"
    )
    move_approve.add_argument(
        "--session", default=DEFAULT_MOVE_SESSION, help="承認セッション名"
    )
    move_approve.add_argument("--json", action="store_true", help="結果を JSON で出力する")


def _settings_for_args(settings: Settings, args) -> Settings:
    changes = {}
    if getattr(args, "university_root", None) is not None:
        changes["university_root"] = args.university_root.expanduser().resolve()
    if getattr(args, "downloads", None) is not None:
        changes["downloads_dir"] = args.downloads.expanduser().resolve()
    return replace(settings, **changes) if changes else settings


def _mb_text(value: int | float) -> str:
    return f"{value / (1024 * 1024):.1f} MB"


def _print_summary(report: dict) -> None:
    manifest = report["manifest"]
    duplicates = report["duplicates"]
    plan = report["plan"]
    files = manifest["summary"]
    dup_summary = duplicates["summary"]
    counts = plan["counts"]
    print("大学データ整理（読み取り専用・ドライラン）")
    print(f"  大学ルート: {manifest['university_root']}")
    print(f"  Downloads: {manifest['downloads_dir']}")
    if manifest.get("legacy_root"):
        print(f"  旧保存: {manifest['legacy_root']}")
    by_root = files["by_root"]
    print(
        f"  ファイル: {files['files']} 件 ({_mb_text(files['bytes'])}) "
        f"/ 大学 {by_root.get('university', 0)}・旧保存 {by_root.get('legacy', 0)}・"
        f"Downloads {by_root.get('downloads', 0)}"
    )
    print(
        f"  計画: 移動 {counts['move']} / 要確認 {counts['review']} / "
        f"重複スキップ {counts['skip_duplicate']}"
    )
    print(
        f"  重複: {dup_summary['groups']} グループ / {dup_summary['files']} 件 / "
        f"潜在的削減 {_mb_text(dup_summary['potential_reclaim_bytes'])}"
    )
    skipped = files["skipped_git_repos"]
    if skipped:
        print(f"  除外したネスト Git: {', '.join(skipped)}")
    if files["skipped_symlinks"]:
        print(f"  除外したシンボリックリンク: {files['skipped_symlinks']} 件")


def _print_plan(plan: dict) -> None:
    actions = plan["actions"]
    if not actions:
        print("\n移動計画: 対象はありません")
        return
    print("\n計画一覧:")
    print(
        "操作\t科目\t変更元\t元ファイル名\t提案ファイル名\t年度\t講義回\tPart\t"
        "資料種類\t保存先\t要確認\t理由"
    )
    for action in actions:
        label = ACTION_LABELS.get(action["action"], action["action"])
        source = f"{action['source_root']}:{action['relative_source']}"
        destination = action.get("destination") or "-"
        course = action.get("course_name") or action.get("course") or "-"
        review_fields = action.get("review_fields") or []
        review_text = (
            ", ".join(REVIEW_FIELD_LABELS.get(str(field), str(field)) for field in review_fields)
            if action.get("review_required")
            else "-"
        )
        print(
            f"{label}\t{course}\t{source}\t{action.get('original_filename') or '-'}\t"
            f"{action.get('proposed_filename') or '-'}\t"
            f"{action.get('academic_year') if action.get('academic_year') is not None else '-'}\t"
            f"{action.get('lecture_number') if action.get('lecture_number') is not None else '-'}\t"
            f"{action.get('part_number') if action.get('part_number') is not None else '-'}\t"
            f"{action.get('artifact_type') or '-'}\t{destination}\t{review_text}\t"
            f"{action.get('reason') or '-'}"
        )


def _print_move_preview(preview: dict) -> None:
    print("大学ファイル移動プレビュー（読み取り専用・未実行）")
    print(f"  大学ルート: {preview.get('university_root') or '-'}")
    print(
        f"  移動: {preview['move_count']} 件 / 要確認: {preview['review_count']} 件 / "
        f"重複スキップ: {preview['skip_duplicate_count']} 件"
    )
    print(f"  計画指紋: {preview['plan_hash']}")
    for move in preview["moves"]:
        print(
            f"  - {move.get('relative_source')} → {move.get('proposed_filename')} "
            f"({move.get('destination')})"
        )
    print("安全性:")
    for warning in preview.get("warnings") or []:
        print(f"  - {warning}")
    print("\n※ 実ファイルは変更していません。実行には高リスク承認が必要です。")


def run_university(args, settings: Settings) -> int:
    effective = _settings_for_args(settings, args)
    try:
        if args.university_command == "move":
            preview = build_move_preview(effective)
            if args.json:
                print(json.dumps(preview, ensure_ascii=False))
                return 0
            _print_move_preview(preview)
            return 0

        if args.university_command == "move-request":
            detail = create_move_request(settings, session_hash=args.session)
            if args.json:
                print(json.dumps(detail, ensure_ascii=False))
                return 0
            print(f"大学ファイル移動の承認依頼: {detail['operation_id']}")
            print(f"移動件数: {detail.get('move_count')}")
            print(f"確認フレーズ: {detail.get('confirm_phrase')}")
            print(f"承認画面: {detail.get('approval_center')}")
            print(
                "承認・実行コマンド: python3 -m ryotaos university move-approve "
                f"{detail['operation_id']} --confirm-phrase <phrase> --reauth --confirm"
            )
            print("※ 依頼作成時点では実ファイルは変更されていません。")
            return 0

        if args.university_command == "move-approve":
            if not args.confirm:
                raise UniversityMoveError("高リスク操作の承認には --confirm が必要です")
            if not args.reauth:
                raise UniversityMoveError("高リスク操作の承認には --reauth が必要です")
            if args.approve_only:
                approved = approve_move_request(
                    settings,
                    args.operation_id,
                    args.confirm_phrase,
                    reauthenticated=args.reauth,
                    session_hash=args.session,
                )
                payload = {
                    "operation_id": args.operation_id,
                    "approved": True,
                    "executed": False,
                    "operation": approved["operation"],
                }
                status = None
            else:
                payload = approve_and_execute_moves(
                    settings,
                    args.operation_id,
                    args.confirm_phrase,
                    reauthenticated=args.reauth,
                    session_hash=args.session,
                )
                status = payload.get("operation_status")
            if args.json:
                print(json.dumps(payload, ensure_ascii=False))
                return 0 if status in (None, "SUCCEEDED") else 2
            print(f"承認しました: {args.operation_id}")
            if args.approve_only:
                print("※ 実行は行っていません。")
                return 0
            print(f"操作結果: {status}")
            execution = payload.get("execution") or {}
            written = execution.get("result") if isinstance(execution.get("result"), dict) else None
            written = written.get("written") if isinstance(written, dict) else None
            if isinstance(written, dict):
                print(f"移動件数: {written.get('moved_count')}")
                print(f"ジャーナル: {written.get('journal')}")
                print(f"レポート再生成: {'はい' if written.get('reports_refreshed') else 'いいえ'}")
            if execution.get("error"):
                print(f"エラー: {execution['error']}")
            return 0 if status == "SUCCEEDED" else 2

        if args.university_command == "scan":
            report, written = scan_and_write_university_reports(
                effective, out_dir=args.out_dir
            )
            if args.json:
                print(json.dumps(report, ensure_ascii=False))
                return 0
            _print_summary(report)
            _print_plan(report["plan"])
            print("\n保存先:")
            for key in ("manifest", "duplicates", "plan"):
                print(f"  {key}: {written[key]}")
            print("\n※ 実ファイルの移動・削除・リネームは実行していません。")
            return 0

        report = build_university_report(effective)
        if args.json:
            print(json.dumps(report["plan"], ensure_ascii=False))
            return 0
        _print_summary(report)
        _print_plan(report["plan"])
        print("\n※ 実ファイルの移動・削除・リネームは実行していません。")
        return 0
    except (UniversityOrganizationError, UniversityMoveError, ApprovalError, WriteError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2

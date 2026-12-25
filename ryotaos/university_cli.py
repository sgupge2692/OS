"""大学データの読み取り専用整理計画 CLI。"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from core.config import Settings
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


def run_university(args, settings: Settings) -> int:
    effective = _settings_for_args(settings, args)
    try:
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
    except UniversityOrganizationError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2

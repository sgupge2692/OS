"""バックアップ・検証・復元・保持管理のCLI。"""

from __future__ import annotations

import argparse
import json
import sys

from core.backup import (
    DEFAULT_KEEP_DAYS,
    DEFAULT_KEEP_LAST,
    BackupError,
    create_backup,
    list_backups,
    list_history,
    prune_backups,
    restore_backup,
    restore_files,
    restore_test,
    verify_backup,
)
from core.config import Settings


def _size(value: int | None) -> str:
    amount = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1024
    return f"{amount:.1f} TB"


def add_backup_parser(sub: argparse._SubParsersAction) -> None:
    backup = sub.add_parser("backup", help="SQLiteバックアップ・検証・復元")
    backup_sub = backup.add_subparsers(dest="backup_command", required=True)

    create = backup_sub.add_parser("create", help="DBと任意ファイルのバックアップを作成する")
    create.add_argument("--label", default="", help="バックアップの説明ラベル")
    create.add_argument(
        "--include-files",
        action="append",
        default=[],
        metavar="PATH",
        help="ファイルまたはディレクトリもバックアップする（複数指定可）",
    )
    create.add_argument("--json", action="store_true", help="JSON で出力する")

    list_cmd = backup_sub.add_parser("list", help="成功したバックアップ一覧")
    list_cmd.add_argument("--limit", type=int, default=50, help="最大件数 (既定: 50)")
    list_cmd.add_argument("--json", action="store_true", help="JSON で出力する")

    history = backup_sub.add_parser("history", help="バックアップ操作履歴")
    history.add_argument("--limit", type=int, default=50, help="最大件数 (既定: 50)")
    history.add_argument("--json", action="store_true", help="JSON で出力する")

    verify = backup_sub.add_parser("verify", help="manifest・SHA-256・integrityを検証する")
    verify.add_argument("backup_id", help="バックアップID")
    verify.add_argument("--json", action="store_true", help="JSON で出力する")

    restore_check = backup_sub.add_parser(
        "restore-test", help="隔離ディレクトリへ復元して検証する"
    )
    restore_check.add_argument("backup_id", help="バックアップID")
    restore_check.add_argument("--json", action="store_true", help="JSON で出力する")

    restore = backup_sub.add_parser("restore", help="DBを復元する（既定はdry-run）")
    restore.add_argument("backup_id", help="バックアップID")
    restore.add_argument(
        "--db",
        action="append",
        dest="databases",
        help="復元するDB名（複数指定可。省略時は全DB）",
    )
    restore.add_argument("--replace", action="store_true", help="既存DBの上書きを許可する")
    restore_mode = restore.add_mutually_exclusive_group()
    restore_mode.add_argument("--confirm", action="store_true", help="実際に復元する")
    restore_mode.add_argument("--dry-run", action="store_true", help="計画だけ表示する")
    restore.add_argument("--json", action="store_true", help="JSON で出力する")

    restore_file_cmd = backup_sub.add_parser(
        "restore-files", help="バックアップしたファイルを指定ディレクトリへ復元する"
    )
    restore_file_cmd.add_argument("backup_id", help="バックアップID")
    restore_file_cmd.add_argument("--source", type=int, required=True, help="ファイルセット番号")
    restore_file_cmd.add_argument("--target", required=True, help="復元先ディレクトリ")
    restore_file_cmd.add_argument("--replace", action="store_true", help="既存ファイルの上書きを許可する")
    restore_file_mode = restore_file_cmd.add_mutually_exclusive_group()
    restore_file_mode.add_argument("--confirm", action="store_true", help="実際に復元する")
    restore_file_mode.add_argument("--dry-run", action="store_true", help="計画だけ表示する")
    restore_file_cmd.add_argument("--json", action="store_true", help="JSON で出力する")

    prune = backup_sub.add_parser("prune", help="保持期間・件数に従って古いバックアップを削除する")
    prune.add_argument("--keep-last", type=int, default=DEFAULT_KEEP_LAST, help="最低保持件数")
    prune.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS, help="保持日数")
    prune.add_argument("--apply", action="store_true", help="実際に削除する（既定はdry-run）")
    prune.add_argument("--json", action="store_true", help="JSON で出力する")


def _run_create(args, settings: Settings) -> int:
    result = create_backup(
        settings,
        label=args.label,
        include_files=args.include_files,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return 0
    totals = result["totals"]
    print(
        f"バックアップを作成しました: {result['backup_id']} "
        f"(DB {totals['databases']}件 / ファイル {totals['files']}件 / "
        f"{_size(totals['database_bytes'] + totals['file_bytes'])})"
    )
    print(f"保存先: {result['path']}")
    if totals["databases"] == 0 and totals["files"] == 0:
        print("警告: バックアップ対象がありませんでした", file=sys.stderr)
    return 0


def _run_list(args, settings: Settings) -> int:
    items = list_backups(settings, limit=args.limit)
    if args.json:
        print(json.dumps(items, ensure_ascii=False))
        return 0
    if not items:
        print("バックアップはありません")
        return 0
    for item in items:
        label = f" [{item['label']}]" if item.get("label") else ""
        print(
            f"{item['backup_id']}{label}  {item.get('created_at') or '-'}  "
            f"DB {item['databases']}件 / ファイル {item['files']}件 / {_size(item['total_bytes'])}"
        )
    return 0


def _run_history(args, settings: Settings) -> int:
    items = list_history(settings, limit=args.limit)
    if args.json:
        print(json.dumps(items, ensure_ascii=False))
        return 0
    if not items:
        print("バックアップ履歴はありません")
        return 0
    for item in items:
        summary = item.get("backup_id") or ""
        if item.get("action") == "prune":
            summary = f"deleted={len(item.get('deleted') or [])} kept={len(item.get('kept') or [])}"
        elif item.get("action") == "restore-files":
            summary = str(item.get("backup_id") or "")
        elif item.get("action") == "restore":
            summary = str(item.get("backup_id") or "")
        error = f"  error={item.get('error')}" if item.get("error") else ""
        print(
            f"{item.get('timestamp') or '-'}  {item.get('action') or '-'}  "
            f"{item.get('status') or '-'}  {summary}{error}"
        )
    return 0


def _run_verify(args, settings: Settings) -> int:
    result = verify_backup(settings, args.backup_id)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif result["ok"]:
        print(
            f"検証成功: {result['backup_id']} "
            f"(DB {result['databases']}件 / ファイル {result['files']}件)"
        )
    else:
        print(f"検証失敗: {result['backup_id']}", file=sys.stderr)
        for error in result["errors"]:
            print(f"  - {error}", file=sys.stderr)
    return 0 if result["ok"] else 1


def _run_restore_test(args, settings: Settings) -> int:
    result = restore_test(settings, args.backup_id)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(
            f"復元テスト成功: {result['backup_id']} "
            f"(DB {result['database_count']}件 / ファイル {result['file_count']}件)"
        )
    return 0


def _print_restore_plan(result: dict) -> None:
    if not result["applied"]:
        print(f"[dry-run] 復元計画: {result['backup_id']} -> {result['target_root']}")
        for item in result["databases"]:
            marker = "上書き" if item["exists"] else "新規"
            print(f"  DB {item['name']}: {marker} ({item['target']})")
        if result.get("requires_replace"):
            print("  注意: 既存DBを上書きするには --replace が必要です")
        elif result.get("would_overwrite"):
            print("  注意: 既存DBを上書きします")
        return
    print(f"復元しました: {result['backup_id']} -> {result['target_root']}")
    for item in result["databases"]:
        print(f"  DB {item['name']}: {item['target']}")
    if result.get("pre_restore_backup_id"):
        print(f"  復元前バックアップ: {result['pre_restore_backup_id']}")


def _run_restore(args, settings: Settings) -> int:
    result = restore_backup(
        settings,
        args.backup_id,
        databases=args.databases,
        replace=args.replace,
        confirm=bool(args.confirm and not args.dry_run),
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        _print_restore_plan(result)
    return 0


def _run_restore_files(args, settings: Settings) -> int:
    result = restore_files(
        settings,
        args.backup_id,
        source_index=args.source,
        target_root=args.target,
        replace=args.replace,
        confirm=bool(args.confirm and not args.dry_run),
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if not result["applied"]:
        print(
            f"[dry-run] ファイル復元計画: {result['backup_id']} "
            f"set {result['source_index']} -> {result['target_root']}"
        )
        for item in result["files"]:
            marker = "上書き" if item["exists"] else "新規"
            print(f"  {item['path']}: {marker}")
        if result.get("requires_replace"):
            print("  注意: 既存ファイルを上書きするには --replace が必要です")
        return 0
    print(
        f"ファイルを復元しました: {result['backup_id']} set {result['source_index']} "
        f"-> {result['target_root']} ({len(result['files'])}件)"
    )
    return 0


def _run_prune(args, settings: Settings) -> int:
    result = prune_backups(
        settings,
        keep_last=args.keep_last,
        keep_days=args.keep_days,
        apply=args.apply,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        mode = "削除" if result["applied"] else "dry-run"
        print(
            f"[{mode}] 保持: 最新{result['keep_last']}件 / {result['keep_days']}日  "
            f"削除対象 {len(result['deleted'])}件 / 保持 {len(result['kept'])}件"
        )
        for item in result["deleted"]:
            print(f"  - {item['backup_id']}")
        for error in result.get("errors") or []:
            print(f"  エラー: {error}", file=sys.stderr)
    return 0 if result.get("ok", True) else 1


def run_backup(args, settings: Settings) -> int:
    handlers = {
        "create": _run_create,
        "list": _run_list,
        "history": _run_history,
        "verify": _run_verify,
        "restore-test": _run_restore_test,
        "restore": _run_restore,
        "restore-files": _run_restore_files,
        "prune": _run_prune,
    }
    handler = handlers.get(args.backup_command)
    if handler is None:
        raise BackupError(f"不明な backup コマンドです: {args.backup_command}")
    return handler(args, settings)

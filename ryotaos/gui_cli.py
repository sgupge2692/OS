"""読み取り専用ローカル GUI の CLI。"""

from __future__ import annotations

import argparse
import errno
import json
import sys

from core.config import Settings
from core.gui_data import snapshot
from core.ios_readiness import check_iphone_readiness
from services.approval_flow import ApprovalFlow
from services.gui_server import CONTAINER_BIND_HOSTS, LOOPBACK_HOSTS, create_server


class GuiError(Exception):
    """GUI 起動の検証失敗。"""


def add_gui_parser(sub: argparse._SubParsersAction) -> None:
    gui = sub.add_parser("gui", help="ローカル専用の読み取り専用 GUI を起動する")
    gui.add_argument("--host", default="127.0.0.1", help="loopback ホスト（既定: 127.0.0.1）")
    gui.add_argument("--port", type=int, default=8765, help="ポート（既定: 8765 / 0 で自動）")
    gui.add_argument(
        "--check",
        action="store_true",
        help="サーバーを起動せず、データ読み取りと設定だけ検証する",
    )
    gui.add_argument(
        "--allow-container-bind",
        action="store_true",
        help="Docker 用に 0.0.0.0 / :: へ bind する（Host 制限は維持）",
    )
    gui.add_argument(
        "--enable-dry-run",
        action="store_true",
        help="承認フロー（Dry-run）を有効化する。ドメインDBへの書き込みは行わない",
    )
    gui.add_argument(
        "--enable-focus-write",
        action="store_true",
        help="Approval-first Write 経由の Focus 操作だけを実際に focus.db へ反映する",
    )
    gui.add_argument(
        "--enable-domain-write",
        action="store_true",
        help="Approval-first Write 経由で学習・筋トレ・就活・知識・Focus の操作を反映する",
    )
    gui.add_argument(
        "--enable-improvement-write",
        action="store_true",
        help="Approval-first Write 経由の改善提案操作だけを improvement.db へ反映する",
    )
    gui.add_argument(
        "--enable-self-improvement-write",
        action="store_true",
        help="Approval-first Write 経由の自己改善 run 承認（採用・拒否）だけを反映する",
    )
    gui.add_argument(
        "--enable-university-write",
        action="store_true",
        help="Approval-first Write 経由の大学ファイル移動（高リスク承認後）だけを実行する",
    )
    gui.add_argument(
        "--readiness",
        action="store_true",
        help="サーバーを起動せず、iPhone 接続に必要な PWA / 安全設定を確認する",
    )
    gui.add_argument("--json", action="store_true", help="--readiness の結果を JSON で出力する")


def run_gui(args: argparse.Namespace, settings: Settings) -> int:
    host = args.host.strip()
    container_bind = args.allow_container_bind and host in CONTAINER_BIND_HOSTS
    if host not in LOOPBACK_HOSTS and not container_bind:
        raise GuiError(
            "GUI は loopback ホストでのみ起動できます "
            f"（指定: {host} / 許可: {', '.join(sorted(LOOPBACK_HOSTS))}）"
        )
    if container_bind:
        print(
            "警告: コンテナ用に非 loopback へ bind します。"
            "公開ポートは 127.0.0.1 に限定し、Host 制限を維持してください。",
            file=sys.stderr,
        )
    if not 0 <= args.port <= 65535:
        raise GuiError(f"ポートが不正です: {args.port}")
    focus_write = getattr(args, "enable_focus_write", False)
    domain_write = getattr(args, "enable_domain_write", False)
    improvement_write = getattr(args, "enable_improvement_write", False)
    self_improvement_write = getattr(args, "enable_self_improvement_write", False)
    university_write = getattr(args, "enable_university_write", False)
    write_modes = [
        args.enable_dry_run,
        focus_write,
        domain_write,
        improvement_write,
        self_improvement_write,
        university_write,
    ]
    if any(write_modes) and container_bind:
        raise GuiError("承認フローは loopback 以外では有効化できません")
    if any(write_modes) and host not in LOOPBACK_HOSTS:
        raise GuiError("承認フローは loopback ホストでのみ有効化できます")
    if sum(1 for enabled in write_modes if enabled) > 1:
        raise GuiError(
            "--enable-dry-run / --enable-focus-write / --enable-domain-write / "
            "--enable-improvement-write / --enable-self-improvement-write / "
            "--enable-university-write は同時に指定できません"
        )

    if getattr(args, "readiness", False):
        report = check_iphone_readiness(settings.repo_root)
        if getattr(args, "json", False):
            print(json.dumps(report, ensure_ascii=False))
        else:
            print(f"iPhone 接続準備: {'OK' if report['ready'] else '要確認'}")
            for item in report["checks"]:
                mark = "OK" if item["ok"] else "NG"
                print(f"  [{mark}] {item['name']}: {item['detail']}")
            print("安全方針:")
            for note in report["notes"]:
                print(f"  - {note}")
        return 0 if report["ready"] else 2

    if args.check:
        result = snapshot(settings)
        errors = list(result["dashboard"].get("errors", []))
        for name in ("study", "fitness", "career", "knowledge", "planning"):
            if result[name].get("error"):
                errors.append(f"{name}: {result[name]['error']}")
        if errors:
            raise GuiError("データ読み取りに失敗しました: " + " / ".join(errors))
        databases = ", ".join(
            f"{name}={'あり' if info['available'] else '未作成'}"
            for name, info in result["dashboard"]["databases"].items()
        )
        print(f"GUI OK: http://{host}:{args.port} / {databases}")
        return 0

    try:
        if args.enable_dry_run:
            flow = ApprovalFlow(settings)
        elif focus_write:
            flow = ApprovalFlow(settings, dry_run=False, focus_write=True)
        elif domain_write:
            flow = ApprovalFlow(settings, dry_run=False, domain_write=True)
        elif improvement_write:
            flow = ApprovalFlow(settings, dry_run=False, improvement_write=True)
        elif self_improvement_write:
            flow = ApprovalFlow(
                settings, dry_run=False, self_improvement_write=True
            )
        elif university_write:
            flow = ApprovalFlow(
                settings, dry_run=False, university_write=True
            )
        else:
            flow = None
        server = create_server(
            settings,
            host,
            args.port,
            allow_container_bind=args.allow_container_bind,
            approval_flow=flow,
        )
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise GuiError(
                f"ポート {args.port} は既に使用されています（{host}）。"
                "既存の RyotaOS GUI または別プロセスを確認してから起動してください"
            ) from exc
        raise GuiError(f"GUI を起動できません: {exc}") from exc
    actual_host, actual_port = server.server_address[:2]
    if args.enable_dry_run:
        mode = "Dry-run 承認フロー"
    elif focus_write:
        mode = "Focus 書き込み（Approval-first）"
    elif domain_write:
        mode = "学習・生活データ書き込み（Approval-first）"
    elif improvement_write:
        mode = "改善提案書き込み（Approval-first）"
    elif self_improvement_write:
        mode = "自己改善承認（Approval-first）"
    elif university_write:
        mode = "大学ファイル移動（Approval-first）"
    else:
        mode = "読み取り専用"
    print(f"RyotaOS GUI（{mode}）: http://{actual_host}:{actual_port}", flush=True)
    print("終了するには Ctrl+C を押してください。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0

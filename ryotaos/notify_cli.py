"""通知候補 CLI。"""

from __future__ import annotations

import argparse
import json

from core.config import Settings
from core.notifications import NotificationEngine, format_notifications


def add_notify_parser(sub: argparse._SubParsersAction) -> None:
    notify = sub.add_parser("notify", help="期限・面接・試験の通知候補を表示する（読み取り専用）")
    notify.add_argument("--today", help="基準日 YYYY-MM-DD (既定: Asia/Tokyo の今日)")
    notify.add_argument("--days", type=int, default=14, help="先読み日数 (既定: 14)")
    notify.add_argument("--limit", type=int, default=50, help="最大件数 (既定: 50)")
    notify.add_argument("--json", action="store_true", help="JSON で出力する")


def run_notify(args: argparse.Namespace, settings: Settings) -> int:
    data = NotificationEngine(settings).build(
        today=args.today,
        days=args.days,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        print(format_notifications(data))
    return 0

"""今日の横断サマリ CLI。"""

from __future__ import annotations

import argparse
import json

from agents.daily_assistant import DailyAssistant, format_daily
from core.config import Settings


def add_daily_parser(sub: argparse._SubParsersAction) -> None:
    daily = sub.add_parser("daily", help="今日の情報を横断表示する（読み取り専用）")
    daily.add_argument("--today", help="基準日 YYYY-MM-DD (既定: Asia/Tokyo の今日)")
    daily.add_argument("--json", action="store_true", help="JSON で出力する")


def run_daily(args: argparse.Namespace, settings: Settings) -> int:
    data = DailyAssistant(settings).build(today=args.today)
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        print(format_daily(data))
    return 0

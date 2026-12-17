"""Personal Insights の CLI。"""

from __future__ import annotations

import argparse
import json
import sys

from core.config import Settings
from core.personal_insights import PersonalInsightsError, generate_personal_insights


def add_insights_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("insights", help="学習・集中・筋トレ・就活を横断分析する")
    parser.add_argument("--days", type=int, default=14, help="集計期間日数（既定: 14）")
    parser.add_argument("--today", help="基準日 YYYY-MM-DD")
    parser.add_argument("--json", action="store_true", help="JSON で出力する")


def run_insights(args: argparse.Namespace, settings: Settings) -> int:
    try:
        report = generate_personal_insights(
            settings.data_root, days=args.days, today=args.today
        )
    except PersonalInsightsError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return 0
    period = report["period"]
    print(f"Personal Insights（{period['start']} 〜 {period['end']} / {period['days']}日）")
    print("ドメイン:")
    for name, item in report["domains"].items():
        print(f"  {name}: {item['status']} ({item['source']})")
        for line in item["evidence"]:
            print(f"    - {line}")
        for warning in item["warnings"]:
            print(f"    ! {warning}")
    print("提案:")
    if not report["suggestions"]:
        print("  なし")
    for suggestion in report["suggestions"]:
        print(
            f"  [{suggestion['priority']}] {suggestion['title']} "
            f"({', '.join(suggestion['domains'])})"
        )
        for line in suggestion["evidence"]:
            print(f"    根拠: {line}")
        print(f"    行動: {suggestion['action']}")
    print("制約:")
    for line in report["limitations"]:
        print(f"  - {line}")
    return 0

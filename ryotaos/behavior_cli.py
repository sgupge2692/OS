"""行動分析の CLI。"""

from __future__ import annotations

import argparse
import json
import sys

from core.behavior_analysis import BehaviorAnalysisError, analyze_behavior
from core.config import Settings


def add_behavior_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("behavior", help="学習・集中行動を読み取り専用で詳細分析する")
    parser.add_argument("--days", type=int, default=14, help="集計期間日数（既定: 14）")
    parser.add_argument("--today", help="基準日 YYYY-MM-DD")
    parser.add_argument("--json", action="store_true", help="JSON で出力する")


def _status_line(label: str, section: dict) -> str:
    status = section.get("status")
    reason = section.get("reason")
    if status == "ok":
        return f"  {label}: 分析可能"
    if status == "disabled":
        return f"  {label}: 停止中（{reason}）"
    if status == "unavailable":
        return f"  {label}: 利用不可（{reason}）"
    return f"  {label}: データ不足（{reason}）"


def run_behavior(args: argparse.Namespace, settings: Settings) -> int:
    try:
        report = analyze_behavior(settings.data_root, days=args.days, today=args.today)
    except BehaviorAnalysisError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return 0
    period = report["period"]
    print(f"行動分析 {period['start']} 〜 {period['end']}（{period['days']}日 / {period['timezone']}）")
    print("分析結果:")
    for key, label in (
        ("time_of_day", "時間帯別集中"),
        ("app_usage", "アプリ利用"),
        ("app_switches", "アプリ切り替え"),
        ("interruptions", "中断"),
        ("interruption_recovery", "中断後の復帰（代理指標）"),
        ("plan_achievement", "計画達成率"),
        ("duration_progress", "セッション時間と進捗"),
        ("breaks", "休憩頻度"),
        ("weekday", "曜日別傾向"),
    ):
        section = report[key]
        print(_status_line(label, section))
        if key == "time_of_day" and section.get("best_window"):
            best = section["best_window"]
            print(f"    集中時間が最も長い時間帯: {best['label']} ({best['focus_minutes']}分)")
        if key == "app_usage":
            for item in section.get("by_app") or []:
                print(f"    {item['app_name']}: {item['minutes']}分")
        if key == "interruptions" and section.get("status") == "ok":
            print(f"    合計 {section.get('total')}回 / 平均 {section.get('per_session')}回/セッション")
        if key == "plan_achievement" and section.get("status") == "ok":
            print(
                f"    達成率 {section.get('rate_pct')}%"
                f"（{section.get('completed_tasks')}/{section.get('planned_tasks')}）"
            )
    pva = report["plan_vs_actual"]
    for label, key in (("学習", "study"), ("集中", "focus")):
        print(f"  予定と実績（{label}）:")
        print(_status_line("  状態", pva[key]))
        if pva[key].get("status") == "ok":
            print(
                f"    予定 {pva[key].get('planned_minutes')}分 / 実績 {pva[key].get('actual_minutes')}分 / "
                f"差 {pva[key].get('difference_minutes')}分"
            )
    if report.get("findings"):
        print("根拠のある所見:")
        for finding in report["findings"]:
            print(f"  - {finding['title']}")
            for line in finding.get("evidence") or []:
                print(f"    根拠: {line}")
    if report.get("questions"):
        print("確認したいこと:")
        for question in report["questions"]:
            print(f"  - {question}")
    print("制約:")
    for line in report.get("limitations") or []:
        print(f"  - {line}")
    return 0

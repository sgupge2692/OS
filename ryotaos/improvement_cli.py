"""Personal Improvement Loop の CLI（提案生成・一覧）。"""

from __future__ import annotations

import argparse
import json
import sys

from core.adaptive_planning import (
    AdaptivePlanningError,
    generate_plan_adjustments,
    list_plan_adjustments,
)
from core.config import Settings
from core.improvement_loop import (
    ImprovementError,
    generate_proposals,
    list_experiments,
    list_proposals,
)


def add_improvement_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser(
        "improvement", help="改善提案の生成・一覧（採用・拒否・変更は承認フロー経由）"
    )
    commands = parser.add_subparsers(dest="improvement_command", required=True)

    generate = commands.add_parser("generate", help="行動分析から改善提案を生成する")
    generate.add_argument("--days", type=int, default=14)
    generate.add_argument("--today")
    generate.add_argument("--json", action="store_true")

    listing = commands.add_parser("list", help="保存済みの改善提案を表示する")
    listing.add_argument("--status", help="PROPOSED / ACCEPTED / REJECTED / ACTIVE / COMPLETED / EVALUATED")
    listing.add_argument("--json", action="store_true")

    show = commands.add_parser("show", help="提案IDを指定して詳細を表示する")
    show.add_argument("proposal_id")
    show.add_argument("--json", action="store_true")

    experiments = commands.add_parser("experiments", help="改善実験の一覧を表示する")
    experiments.add_argument("--status", help="RUNNING / COMPLETED / EVALUATED")
    experiments.add_argument("--proposal-id")
    experiments.add_argument("--json", action="store_true")

    experiment_show = commands.add_parser(
        "experiment-show", help="実験IDを指定して結果を表示する"
    )
    experiment_show.add_argument("experiment_id")
    experiment_show.add_argument("--json", action="store_true")

    plan_adjust = commands.add_parser(
        "plan-adjust", help="評価済み実験から次週計画の調整案を生成する（計画は変更しない）"
    )
    plan_adjust.add_argument("--plan-id")
    plan_adjust.add_argument("--today")
    plan_adjust.add_argument("--json", action="store_true")

    plan_adjustments = commands.add_parser(
        "plan-adjustments", help="計画調整案の一覧を表示する"
    )
    plan_adjustments.add_argument("--status", help="PROPOSED / APPLIED / REJECTED")
    plan_adjustments.add_argument("--json", action="store_true")

    plan_adjustment_show = commands.add_parser(
        "plan-adjustment-show", help="計画調整案を表示する"
    )
    plan_adjustment_show.add_argument("adjustment_id")
    plan_adjustment_show.add_argument("--json", action="store_true")


def _print_proposal(proposal: dict) -> None:
    print(f"{proposal['proposal_id']} [{proposal['status']}] {proposal['title']}")
    print(f"  対象指標: {proposal['target_metric']} / 基準値: {proposal['baseline']}")
    print(f"  提案: {proposal['proposed_change']} / 期待方向: {proposal['expected_direction']}")
    print(f"  確信度: {proposal['confidence']}")
    for line in proposal.get("evidence") or []:
        print(f"  根拠: {line}")


def _print_experiment(experiment: dict) -> None:
    print(
        f"{experiment['experiment_id']} [{experiment['status']}] {experiment['title']}"
    )
    print(
        f"  期間: {experiment['started_on']} 〜 {experiment['ends_on']}"
        f" ({experiment['duration_days']}日)"
    )
    print(f"  A: {experiment['variant_a']}")
    print(f"  B: {experiment['variant_b']}")
    result = experiment.get("result")
    if result:
        print(f"  判定: {result.get('effect')} / 効果不明: {result.get('effect_unknown')}")
        print(f"  理由: {result.get('reason')}")
        print("  比較:")
        for metric, values in (result.get("comparison") or {}).items():
            if values.get("status") != "ok":
                continue
            print(
                f"    {metric}: {values['baseline']} → {values['current']}"
                f" (差分 {values['delta']})"
            )
        print("  制約: 短期間の自然な記録の比較であり因果関係を証明しません")


def _print_adjustment(adjustment: dict) -> None:
    print(
        f"{adjustment['adjustment_id']} [{adjustment['status']}]"
        f" plan={adjustment['plan_id']} type={adjustment['adjustment_type']}"
    )
    print(f"  変更前後: {adjustment['before'].get('daily_minutes')} → {adjustment['after'].get('daily_minutes')}分")
    print(f"  理由: {adjustment['reason']}")
    print("  適用・拒否は承認フロー経由で実行します。")


def run_improvement(args: argparse.Namespace, settings: Settings) -> int:
    try:
        if args.improvement_command == "generate":
            result = generate_proposals(
                settings.data_root, days=args.days, today=args.today
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
                return 0
            period = result["period"]
            print(f"改善提案を生成: {period['start']} 〜 {period['end']}")
            print(f"新規 {len(result['created'])}件 / 既存 {len(result['existing'])}件")
            for proposal in result["created"]:
                _print_proposal(proposal)
            if result["insufficient_data"]:
                print("データ不足のため提案を生成できませんでした。")
            return 0
        if args.improvement_command == "list":
            proposals = list_proposals(settings.data_root, status=args.status)
            if args.json:
                print(json.dumps(proposals, ensure_ascii=False))
                return 0
            if not proposals:
                print("改善提案はありません。")
                return 0
            for proposal in proposals:
                _print_proposal(proposal)
            return 0
        if args.improvement_command == "show":
            proposals = list_proposals(settings.data_root)
            proposal = next(
                (item for item in proposals if item["proposal_id"] == args.proposal_id),
                None,
            )
            if proposal is None:
                print(f"提案が見つかりません: {args.proposal_id}", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(proposal, ensure_ascii=False))
            else:
                _print_proposal(proposal)
            return 0
        if args.improvement_command == "experiments":
            experiments = list_experiments(
                settings.data_root,
                status=args.status,
                proposal_id=args.proposal_id,
            )
            if args.json:
                print(json.dumps(experiments, ensure_ascii=False))
                return 0
            if not experiments:
                print("改善実験はありません。")
                return 0
            for experiment in experiments:
                _print_experiment(experiment)
            return 0
        if args.improvement_command == "experiment-show":
            experiments = list_experiments(settings.data_root)
            experiment = next(
                (item for item in experiments if item["experiment_id"] == args.experiment_id),
                None,
            )
            if experiment is None:
                print(
                    f"実験が見つかりません: {args.experiment_id}", file=sys.stderr
                )
                return 1
            if args.json:
                print(json.dumps(experiment, ensure_ascii=False))
            else:
                _print_experiment(experiment)
            return 0
        if args.improvement_command == "plan-adjust":
            result = generate_plan_adjustments(
                settings.data_root, plan_id=args.plan_id, today=args.today
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
                return 0
            print(
                f"計画調整案を生成: 新規 {len(result['created'])}件 / 既存 {len(result['existing'])}件"
            )
            for adjustment in result["created"]:
                _print_adjustment(adjustment)
            for item in result["skipped"]:
                print(
                    f"スキップ: {item.get('experiment_id', '-')} {item.get('reason', '')}"
                )
            return 0
        if args.improvement_command == "plan-adjustments":
            items = list_plan_adjustments(settings.data_root, status=args.status)
            if args.json:
                print(json.dumps(items, ensure_ascii=False))
                return 0
            if not items:
                print("計画調整案はありません。")
                return 0
            for adjustment in items:
                _print_adjustment(adjustment)
            return 0
        if args.improvement_command == "plan-adjustment-show":
            items = list_plan_adjustments(settings.data_root)
            adjustment = next(
                (item for item in items if item["adjustment_id"] == args.adjustment_id),
                None,
            )
            if adjustment is None:
                print(
                    f"計画調整案が見つかりません: {args.adjustment_id}", file=sys.stderr
                )
                return 1
            if args.json:
                print(json.dumps(adjustment, ensure_ascii=False))
            else:
                _print_adjustment(adjustment)
            return 0
    except (ImprovementError, AdaptivePlanningError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    return 2

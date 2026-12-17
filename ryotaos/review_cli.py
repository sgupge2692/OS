"""Multi-Agent Review の CLI。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agents.multi_agent_review import (
    DECISION_LABELS,
    ReviewError,
    ReviewResult,
    review_change,
)
from core.config import Settings


def add_review_parser(sub: argparse._SubParsersAction) -> None:
    review = sub.add_parser("review", help="差分とテスト結果を Multi-Agent でレビューする")
    review.add_argument("--diff", required=True, help="unified diff ファイル（- で標準入力）")
    review.add_argument("--test-log", help="test 実行ログのファイル")
    review.add_argument("--tests-passed", type=int, help="passed 件数（ログより優先）")
    review.add_argument("--tests-failed", type=int, help="failed 件数（ログより優先）")
    review.add_argument("--tests-errors", type=int, help="errors 件数（ログより優先）")
    review.add_argument(
        "--important",
        action="store_true",
        help="Security / DevOps を必須参加にする（危険パターンは自動検出）",
    )
    review.add_argument("--json", action="store_true", help="JSON で出力する")


def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    target = Path(path)
    if not target.is_file():
        raise ReviewError(f"ファイルが見つかりません: {target}")
    return target.read_text(encoding="utf-8")


def _print_result(result: ReviewResult) -> None:
    print(f"判定: {DECISION_LABELS[result.decision]} ({result.decision})")
    print(
        f"差分: {len(result.changed_files)} ファイル "
        f"(+{result.additions}/-{result.deletions})"
    )
    tests = result.tests
    print(
        f"テスト: {tests.passed} passed / {tests.failed} failed / "
        f"{tests.errors} errors"
        + ("" if tests.has_evidence else "（未提供）")
    )
    print(f"重要変更: {'はい' if result.important else 'いいえ'}")
    print(f"サマリ: {result.summary}")
    for review in result.reviews:
        print(f"\n[{review.role_name}] {review.evaluation} ({review.recommendation})")
        print(f"  根拠: {review.rationale}")
        if review.concerns:
            print("  懸念:")
            for concern in review.concerns:
                print(f"    - {concern}")
        if review.alternatives:
            print("  代替案:")
            for alternative in review.alternatives:
                print(f"    - {alternative}")
        print(
            f"  リスク: {review.risk} / 確信度: {review.confidence} / "
            f"ユーザー承認: {'必要' if review.requires_user_approval else '不要'}"
        )


def run_review(args: argparse.Namespace, settings: Settings) -> int:
    del settings
    try:
        diff = _read(args.diff)
        test_log = _read(args.test_log) if args.test_log else ""
        result = review_change(
            diff,
            test_log,
            important=args.important,
            tests_passed=args.tests_passed,
            tests_failed=args.tests_failed,
            tests_errors=args.tests_errors,
        )
    except ReviewError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
    else:
        _print_result(result)
    return 0

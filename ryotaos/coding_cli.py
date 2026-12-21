"""Coding Agent の CLI（dry-run 既定）。"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

from agents.agent_company import DesignError, build_design_review
from agents.coding_agent import (
    DEFAULT_BASE,
    CodingPlan,
    agent_status,
    apply_plan,
    build_plan,
)
from agents.llm_role_review import (
    DEFAULT_MAX_ROLES,
    DEFAULT_MAX_TOTAL_SEC,
    DEFAULT_TIMEOUT_SEC,
    LLMReviewError,
    run_llm_role_review,
)
from agents.local_coding_agent import (
    CodingAgentRunError,
    LocalCodingAgent,
    resolve_workspace,
    slugify,
)
from agents.meeting import (
    DEFAULT_MAX_CALLS,
    DEFAULT_MAX_DURATION_SEC,
    MeetingError,
    build_meeting,
)
from agents.meeting import DEFAULT_MAX_ROLES as MEETING_DEFAULT_MAX_ROLES
from core.coding_evaluation import (
    comparison_payload,
    summarize_model_result,
)
from core.coding_requirements import RequirementError, analyze_requirements
from core.coding_review import (
    CodingReviewError,
    build_pr_proposal,
    latest_log_entry,
    review_coding_result,
)
from core.config import Settings
from core.llm import LLMError, provider_from_settings
from services.agent_ab_evaluation import AgentEvaluationError, run_ab_evaluation
from services.agent_benchmark import (
    BenchmarkError,
    list_benchmark_cases,
    run_agent_benchmark,
)
from services.agent_unseen_benchmark import (
    list_unseen_benchmark_cases,
    run_unseen_benchmark,
)
from services.autonomous_development import (
    ApprovalRequiredError,
    AutonomousDevelopmentError,
    approve_delivery_request,
    execute_high_risk_delivery,
    run_autonomous_development,
)
from services.coding_e2e import DEFAULT_TASK as E2E_DEFAULT_TASK
from services.coding_e2e import DEFAULT_WORKSPACE as E2E_DEFAULT_WORKSPACE
from services.coding_e2e import (
    FITNESS_DEFAULT_WORKSPACE,
    CodingE2EError,
    run_fitness_webapp_e2e,
    run_todo_webapp_e2e,
)
from services.failure_learning import (
    FailureLearningError,
    build_failure_guidance,
    load_failure_records,
    summarize_failures,
)
from services.team_selection import TeamSelectionError, select_team
from services.web_app_generator import (
    WebAppError,
    detect_web_app_kind,
    generate_web_app,
)


def _add_plan_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", default=".", help="Git リポジトリのパス")
    task = parser.add_mutually_exclusive_group()
    task.add_argument("--task", help="タスク内容")
    task.add_argument("--task-file", help="タスク内容のファイル")
    parser.add_argument("--issue", type=int, help="GitHub Issue 番号（gh で読み取り）")
    parser.add_argument("--base", default=DEFAULT_BASE, help="base ブランチ")
    parser.add_argument("--patch", help="適用する unified diff")
    parser.add_argument("--test", help="テストコマンド（未指定なら推定）")
    parser.add_argument("--branch", help="ブランチ名（未指定なら自動生成）")
    parser.add_argument(
        "--design", action="store_true", help="8 役職の設計レビューを計画に含める"
    )
    parser.add_argument("--json", action="store_true", help="JSON で出力する")


def add_coding_parser(sub: argparse._SubParsersAction) -> None:
    code = sub.add_parser("code", help="Coding Agent（dry-run / パッチ適用）")
    code_sub = code.add_subparsers(dest="code_command", required=True)

    plan = code_sub.add_parser("plan", help="読み取り専用の実行計画を表示する")
    _add_plan_options(plan)

    design = code_sub.add_parser(
        "design", help="8 役職の設計意見・リスク・代替案と設計コンテキストを表示する"
    )
    design_task = design.add_mutually_exclusive_group(required=True)
    design_task.add_argument("--task", help="タスク内容")
    design_task.add_argument("--task-file", help="タスク内容のファイル")
    design.add_argument(
        "--llm", action="store_true", help="ローカル Ollama で役職別レビューも実行する"
    )
    design.add_argument(
        "--team",
        action="store_true",
        help="動的チーム選択の役職だけを --llm レビュー対象にする",
    )
    design.add_argument("--model", help="Ollama モデル（既定: 設定値）")
    design.add_argument(
        "--max-roles",
        type=int,
        default=DEFAULT_MAX_ROLES,
        help=f"LLM レビューの最大役職数（既定: {DEFAULT_MAX_ROLES}）",
    )
    design.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SEC,
        help=f"1 役職あたりの LLM タイムアウト秒（既定: {DEFAULT_TIMEOUT_SEC}）",
    )
    design.add_argument(
        "--max-total-time",
        type=float,
        default=DEFAULT_MAX_TOTAL_SEC,
        help=f"LLM レビュー全体の時間上限秒（既定: {DEFAULT_MAX_TOTAL_SEC}）",
    )
    design.add_argument("--json", action="store_true", help="JSON で出力する")

    meeting = code_sub.add_parser(
        "meeting", help="必要役職だけを選び、会議結果・不一致・最終決定・実行計画案を表示する"
    )
    meeting_task = meeting.add_mutually_exclusive_group(required=True)
    meeting_task.add_argument("--task", help="タスク内容")
    meeting_task.add_argument("--task-file", help="タスク内容のファイル")
    meeting.add_argument(
        "--max-roles",
        type=int,
        default=MEETING_DEFAULT_MAX_ROLES,
        help=f"参加役職数の上限（既定: {MEETING_DEFAULT_MAX_ROLES}）",
    )
    meeting.add_argument(
        "--max-calls",
        type=int,
        default=DEFAULT_MAX_CALLS,
        help=f"役職呼び出し回数の上限（既定: {DEFAULT_MAX_CALLS}）",
    )
    meeting.add_argument(
        "--max-time",
        type=float,
        default=DEFAULT_MAX_DURATION_SEC,
        help=f"会議全体の時間上限秒（既定: {DEFAULT_MAX_DURATION_SEC}）",
    )
    meeting.add_argument("--json", action="store_true", help="JSON で出力する")

    apply = code_sub.add_parser("apply", help="ブランチ作成・パッチ適用・テストを実行する")
    _add_plan_options(apply)

    status = code_sub.add_parser("status", help="リポジトリの状態を表示する")
    status.add_argument("--repo", default=".", help="Git リポジトリのパス")
    status.add_argument("--base", default=DEFAULT_BASE, help="base ブランチ")
    status.add_argument("--json", action="store_true", help="JSON で出力する")

    agent = code_sub.add_parser("agent", help="ローカル LLM でコードを生成・テスト・修正する")
    task = agent.add_mutually_exclusive_group(required=True)
    task.add_argument("--task", help="タスク内容")
    task.add_argument("--task-file", help="タスク内容のファイル")
    agent.add_argument("--workspace", help="data/workspace 配下のワークスペース名")
    agent.add_argument("--model", help="Ollama モデル（既定: 設定値）")
    agent.add_argument("--max-steps", type=int, default=16, help="最大ステップ数")
    agent.add_argument("--max-fixes", type=int, default=3, help="テスト失敗の最大修正回数")
    agent.add_argument("--timeout", type=float, default=300.0, help="LLM 応答のタイムアウト秒")
    agent.add_argument(
        "--review", action="store_true", help="完了後に Multi-Agent Review を実行する"
    )
    agent.add_argument(
        "--design", action="store_true", help="8 役職の設計レビューを生成してレビューへ渡す"
    )
    agent.add_argument("--json", action="store_true", help="JSON で出力する")

    req = code_sub.add_parser("requirements", help="自然言語タスクから構造化要件を生成する")
    req_task = req.add_mutually_exclusive_group(required=True)
    req_task.add_argument("--task", help="タスク内容")
    req_task.add_argument("--task-file", help="タスク内容のファイル")
    req.add_argument("--workspace", help="REQUIREMENTS.md を書き出すワークスペース名")
    req.add_argument("--write", action="store_true", help="ワークスペースへ REQUIREMENTS.md を書き出す")
    req.add_argument("--force", action="store_true", help="既存の REQUIREMENTS.md を上書きする")
    req.add_argument("--json", action="store_true", help="JSON で出力する")

    pr_plan = code_sub.add_parser("pr-plan", help="最新の Coding Agent 結果から PR 提案を表示する")
    pr_plan.add_argument("--workspace", required=True, help="data/workspace 配下のワークスペース名")
    pr_plan.add_argument("--base", default="main", help="PR の base ブランチ")
    pr_plan.add_argument("--branch", help="作成するブランチ名")
    pr_plan.add_argument("--title", help="PR タイトル")
    pr_plan.add_argument("--review", action="store_true", help="PR 提案前に Multi-Agent Review を実行する")
    pr_plan.add_argument(
        "--design", action="store_true", help="8 役職の設計レビューを PR 提案に含める"
    )
    pr_plan.add_argument("--json", action="store_true", help="JSON で出力する")

    evaluate = code_sub.add_parser("evaluate", help="複数 Ollama モデルで同じタスクを実行して比較する")
    eval_task = evaluate.add_mutually_exclusive_group(required=True)
    eval_task.add_argument("--task", help="タスク内容")
    eval_task.add_argument("--task-file", help="タスク内容のファイル")
    evaluate.add_argument("--model", action="append", required=True, help="比較する Ollama モデル（複数指定可）")
    evaluate.add_argument("--workspace", help="評価ワークスペース名の接頭辞")
    evaluate.add_argument("--max-steps", type=int, default=8, help="最大ステップ数")
    evaluate.add_argument("--max-fixes", type=int, default=3, help="テスト失敗の最大修正回数")
    evaluate.add_argument("--timeout", type=float, default=180.0, help="LLM 応答のタイムアウト秒")
    evaluate.add_argument("--json", action="store_true", help="JSON で出力する")

    ab_eval = code_sub.add_parser(
        "ab-eval", help="Coding Agent単独と Coding Agent + Multi-Agent Review を A/B 評価する"
    )
    ab_task = ab_eval.add_mutually_exclusive_group(required=True)
    ab_task.add_argument("--task", help="評価する同一タスク")
    ab_task.add_argument("--task-file", help="タスク内容のファイル")
    ab_eval.add_argument("--model", help="評価に使う Ollama モデル（既定: 設定値）")
    ab_eval.add_argument("--workspace", help="A/B 評価ワークスペースの接頭辞")
    ab_eval.add_argument("--max-steps", type=int, default=8, help="最大ステップ数")
    ab_eval.add_argument("--max-fixes", type=int, default=3, help="テスト失敗の最大修正回数")
    ab_eval.add_argument("--timeout", type=float, default=180.0, help="LLM 応答のタイムアウト秒")
    ab_eval.add_argument("--skip-install", action="store_true", help="Web アプリの依存インストールを省略")
    ab_eval.add_argument("--verify-command", help="共通の検証コマンド（未指定なら pytest -q）")
    ab_eval.add_argument("--json", action="store_true", help="JSON で出力する")

    benchmark = code_sub.add_parser(
        "benchmark", help="8課題の自律開発ベンチマークを独立ワークスペースで実行する"
    )
    benchmark.add_argument("--model", help="評価に使う Ollama モデル（既定: 設定値）")
    benchmark.add_argument("--workspace", help="ベンチマークワークスペースの接頭辞")
    benchmark.add_argument(
        "--cases", help="実行する課題 ID のカンマ区切り（未指定なら全課題）"
    )
    benchmark.add_argument(
        "--suite",
        choices=("core", "unseen"),
        default="core",
        help="評価スイート（core: 既存8課題、unseen: 未見 holdout 課題）",
    )
    benchmark.add_argument("--max-steps", type=int, default=8, help="最大ステップ数")
    benchmark.add_argument("--max-fixes", type=int, default=3, help="テスト失敗の最大修正回数")
    benchmark.add_argument("--timeout", type=float, default=180.0, help="LLM 応答のタイムアウト秒")
    benchmark.add_argument(
        "--tool-prompt-profile",
        choices=("standard", "explicit_schema"),
        default="standard",
        help="Tool プロンプト方式（standard または explicit_schema）",
    )
    benchmark.add_argument("--list", action="store_true", help="評価課題の一覧を表示する")
    benchmark.add_argument("--json", action="store_true", help="JSON で出力する")

    team = code_sub.add_parser(
        "team", help="タスク種別・難易度・リスクから実行する役職と理由を表示する"
    )
    team_task = team.add_mutually_exclusive_group(required=True)
    team_task.add_argument("--task", help="タスク内容")
    team_task.add_argument("--task-file", help="タスク内容のファイル")
    team.add_argument("--files", help="対象ファイルのカンマ区切り（難易度・リスク判定用）")
    team.add_argument("--tests-failed", action="store_true", help="テスト失敗ありとして判定する")
    team.add_argument("--json", action="store_true", help="JSON で出力する")

    failures = code_sub.add_parser(
        "failures", help="失敗学習の分類集計と次回適用する安全な対策を表示する"
    )
    failures.add_argument("--task", help="このタスクで次回適用される対策をプレビューする")
    failures.add_argument("--limit", type=int, default=20, help="表示する最近の失敗件数")
    failures.add_argument("--json", action="store_true", help="JSON で出力する")

    e2e = code_sub.add_parser(
        "e2e", help="自然言語から Web アプリ生成・テスト・起動まで検証する"
    )
    e2e_task = e2e.add_mutually_exclusive_group()
    e2e_task.add_argument("--task", help=f"タスク内容（既定: {E2E_DEFAULT_TASK}）")
    e2e_task.add_argument("--task-file", help="タスク内容のファイル")
    e2e.add_argument("--workspace", default=E2E_DEFAULT_WORKSPACE, help="新規ワークスペース名")
    e2e.add_argument("--model", help="Ollama モデル（既定: 設定値）")
    e2e.add_argument("--skip-install", action="store_true", help="venv / npm install を省略する")
    e2e.add_argument("--skip-frontend", action="store_true", help="frontend テストを省略する")
    e2e.add_argument("--skip-agent", action="store_true", help="Local Coding Agent を省略する")
    e2e.add_argument("--skip-local", action="store_true", help="ローカル起動 smoke test を省略する")
    e2e.add_argument(
        "--skip-docker", action="store_true", help="Docker Compose 検証を省略する"
    )
    e2e.add_argument("--timeout", type=float, default=120.0, help="LLM 応答のタイムアウト秒")
    e2e.add_argument("--json", action="store_true", help="JSON で出力する")

    auto = code_sub.add_parser(
        "auto", help="Issue→Branch→Design→Implement→Test→Review→PR提案を自律実行し、高リスク操作は承認待ちにする"
    )
    auto_task = auto.add_mutually_exclusive_group()
    auto_task.add_argument("--task", help="タスク内容")
    auto_task.add_argument("--task-file", help="タスク内容のファイル")
    auto_task.add_argument("--issue", type=int, help="GitHub Issue 番号（読み取りのみ）")
    auto.add_argument("--repo", default=".", help="対象 Git リポジトリ")
    auto.add_argument("--base", default="main", help="base ブランチ")
    auto.add_argument("--branch", help="作業ブランチ名（未指定なら自動生成）")
    auto.add_argument("--workspace", help="worktree 名の接頭辞")
    auto.add_argument("--model", help="Ollama モデル（既定: 設定値）")
    auto.add_argument("--max-steps", type=int, default=8, help="最大ステップ数")
    auto.add_argument("--max-fixes", type=int, default=3, help="テスト失敗の最大修正回数")
    auto.add_argument("--timeout", type=float, default=180.0, help="LLM 応答のタイムアウト秒")
    auto.add_argument("--test", help="テストコマンド（未指定なら検出）")
    auto.add_argument("--json", action="store_true", help="JSON で出力する")

    auto_approve = code_sub.add_parser(
        "auto-approve", help="high リスクの承認依頼を確認フレーズと再認証で承認し、必要なら配信を実行する"
    )
    auto_approve.add_argument("--operation-id", required=True, help="承認依頼の操作 ID")
    auto_approve.add_argument("--confirm-phrase", required=True, help="承認依頼に表示された確認フレーズ")
    auto_approve.add_argument("--session", default="autonomous-development", help="承認セッション")
    auto_approve.add_argument("--reauth", action="store_true", help="再認証済みとして承認する")
    auto_approve.add_argument("--approve-only", action="store_true", help="承認のみ行い配信を実行しない")
    auto_approve.add_argument("--json", action="store_true", help="JSON で出力する")

    webapp = code_sub.add_parser(
        "webapp", help="自然言語の仕様から TODO / 筋トレ管理 Web アプリを生成する"
    )
    webapp.add_argument("--spec", required=True, help="自然言語の仕様")
    webapp.add_argument("--workspace", help="data/workspace 配下のワークスペース名")
    webapp.add_argument("--title", help="画面に表示するタイトル")
    webapp.add_argument("--force", action="store_true", help="既存ファイルを上書きする")
    webapp.add_argument("--json", action="store_true", help="JSON で出力する")


def _print_design(design: dict) -> None:
    print(f"設計レビュー: {design.get('decision_label') or design.get('decision')}")
    print(f"  承認要不要: {'必要' if design.get('requires_user_approval') else '不要'}")
    verification = design.get("verification") or {}
    independent = "はい" if verification.get("independent_verification") else "いいえ"
    print(f"  独立検証: {independent}")
    if verification.get("note"):
        print(f"  注意: {verification['note']}")
    team = design.get("team_selection") or {}
    if team:
        print(f"  動的チーム: {team.get('summary')}")
        print(
            "  選択役職: "
            + ", ".join(item.get("key", "") for item in team.get("selected_roles") or [])
        )
    for disagreement in design.get("disagreements") or []:
        print(f"  意見の相違 [{disagreement.get('topic')}]: {disagreement.get('summary')}")
    for opinion in design.get("opinions") or []:
        print(f"\n  [{opinion.get('role_name')}] {opinion.get('evaluation')} ({opinion.get('recommendation')})")
        print(f"    根拠: {opinion.get('rationale')}")
        if opinion.get("concerns"):
            print("    懸念:")
            for concern in opinion["concerns"]:
                print(f"      - {concern}")
        if opinion.get("alternatives"):
            print("    代替案:")
            for alternative in opinion["alternatives"]:
                print(f"      - {alternative}")
        print(
            f"    リスク: {opinion.get('risk')} / 確信度: {opinion.get('confidence')} / "
            f"ユーザー承認: {'必要' if opinion.get('requires_user_approval') else '不要'}"
        )


def _print_llm_role_review(review: dict) -> None:
    quality = review.get("quality_gate") or {}
    print(
        f"LLM 役職レビュー: モデル={review.get('model') or '-'} / "
        f"成功={review.get('llm_success_count', 0)} / "
        f"フォールバック={review.get('fallback_count', 0)} / "
        f"実行={review.get('llm_attempt_count', 0)}"
    )
    print(
        f"  総合判定: {review.get('decision_label') or review.get('decision')}"
        f"（品質ゲート: 決定論的={quality.get('deterministic_decision')}, "
        f"LLM使用={'はい' if quality.get('llm_used') else 'いいえ'}）"
    )
    print(f"  承認要不要: {'必要' if review.get('requires_user_approval') else '不要'}")
    if review.get("llm_escalated"):
        print("  LLM による承認エスカレーション: あり")
    if review.get("summary"):
        print(f"  サマリ: {review['summary']}")
    for item in review.get("reviews") or []:
        status = "成功" if item.get("status") == "ok" else "フォールバック"
        print(
            f"\n  [{item.get('role_name')}] {status} ({item.get('source')}) / "
            f"モデル: {item.get('model') or '-'} / 時間: {item.get('duration_ms', 0)}ms"
        )
        opinion = item.get("opinion") or {}
        print(f"    意見: {opinion.get('opinion')}")
        print(f"    根拠: {opinion.get('rationale')}")
        if opinion.get("concerns"):
            print("    懸念:")
            for concern in opinion["concerns"]:
                print(f"      - {concern}")
        if opinion.get("alternatives"):
            print("    代替案:")
            for alternative in opinion["alternatives"]:
                print(f"      - {alternative}")
        print(
            f"    リスク: {opinion.get('risk')} / 確信度: {opinion.get('confidence')} / "
            f"ユーザー承認: {'必要' if opinion.get('requires_user_approval') else '不要'}"
        )
        if item.get("approval_overridden_by_deterministic"):
            print("    安全ルール: 決定論的判定により承認必須を維持")
        if item.get("error"):
            print(
                f"    フォールバック理由: {item.get('error')} ({item.get('error_type')})"
            )
    verification = review.get("verification") or {}
    if verification.get("note"):
        print(f"\n  注意: {verification['note']}")


def _print_plan(plan: CodingPlan) -> None:
    first_line = plan.task.splitlines()[0] if plan.task else ""
    print(f"タスク: {first_line[:120]}")
    print(f"Source: {plan.source}")
    print(f"Repo: {plan.state.repo}")
    print(f"現在: {plan.state.branch or '-'} ({plan.state.head or '-'})")
    print(f"状態: {'clean' if plan.state.clean else 'dirty'}")
    print(f"Base: {plan.state.base} ({'あり' if plan.state.base_exists else 'なし'})")
    print(f"ブランチ: {plan.branch}")
    if plan.patch is None:
        print("パッチ: なし")
    else:
        print(
            f"パッチ: {plan.patch.path} "
            f"({'valid' if plan.patch.valid else 'invalid'}, "
            f"files={len(plan.patch.files)}, +{plan.patch.additions} -{plan.patch.deletions})"
        )
        for file_name in plan.patch.files:
            print(f"  {file_name}")
    print(f"テスト: {' '.join(plan.test_command) if plan.test_command else '-'}")
    print(f"Ready: {'yes' if plan.ready else 'no'}")
    if plan.design:
        _print_design(plan.design)
    if plan.warnings:
        print("警告:")
        for warning in plan.warnings:
            print(f"  - {warning}")
    print("手順:")
    for index, step in enumerate(plan.steps, 1):
        kind = "auto" if step.automatic else "manual"
        command = " ".join(step.command) if step.command else "-"
        print(f"  {index}. [{kind}] {step.title}: {command}")
    print("次のコマンド:")
    for command in plan.next_commands:
        print(f"  {command}")


def _read_task(args) -> str:
    if getattr(args, "task", None):
        return args.task
    task_file = getattr(args, "task_file", None)
    if not task_file:
        raise CodingAgentRunError("タスク内容を指定してください")
    try:
        return Path(task_file).read_text(encoding="utf-8")
    except OSError as exc:
        raise CodingAgentRunError(f"タスクファイルを読み取れません: {exc}") from exc


def _print_review(review: dict) -> None:
    print(f"レビュー: {review.get('decision_label') or review.get('decision')}")
    print(f"  承認要不要: {'必要' if review.get('requires_user_approval') else '不要'}")
    tests = review.get("tests") or {}
    if tests:
        print(
            f"  テスト根拠: {tests.get('passed', 0)} passed / "
            f"{tests.get('failed', 0)} failed / {tests.get('errors', 0)} errors"
        )
    if review.get("summary"):
        print(f"  サマリ: {review['summary']}")


def _print_agent_result(result) -> None:
    print(f"状態: {result.status}")
    print(f"ワークスペース: {result.workspace}")
    print(f"モデル: {result.model}")
    print(f"ステップ: {result.steps} / 修正: {result.fixes} / 重複: {result.duplicate_calls}")
    print(f"概要: {result.summary}")
    if result.files_changed:
        print("変更:")
        for path in result.files_changed:
            print(f"  {path}")
    if result.tests:
        print("テスト:")
        for test in result.tests:
            command = " ".join(test.get("command") or []) or "-"
            print(f"  {test.get('outcome')}: {command} -> {test.get('returncode')}")
    if getattr(result, "failure_category", None):
        print(f"失敗分類: {result.failure_category}")
    if getattr(result, "failure_learning_applied", False):
        print("失敗学習: 過去の安全な対策を適用")
    for error in result.errors:
        print(f"エラー: {error}")


def _run_code_agent(args: argparse.Namespace, settings: Settings) -> int:
    try:
        task = _read_task(args)
        workspace = resolve_workspace(
            settings.data_root / "workspace", args.workspace, task
        )
        provider = provider_from_settings(settings)
        agent = LocalCodingAgent(
            provider,
            model=args.model or settings.ollama_model,
            workspace=workspace,
            log_file=settings.data_root / "logs" / "coding_agent.jsonl",
            max_steps=args.max_steps,
            max_fixes=args.max_fixes,
            timeout_sec=args.timeout,
            failure_learning_file=settings.data_root / "logs" / "failure_learning.jsonl",
        )
        result = agent.run(task)
        design = build_design_review(task).to_dict() if getattr(args, "design", False) else None
        review = None
        if getattr(args, "review", False):
            try:
                review = review_coding_result(workspace, result.to_dict(), design=design)
            except CodingReviewError as exc:
                print(f"エラー: レビュー失敗: {exc}", file=sys.stderr)
                return 2
    except (CodingAgentRunError, DesignError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    payload = result.to_dict()
    if design is not None:
        payload["design"] = design
    if review is not None:
        payload["review"] = review
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        _print_agent_result(result)
        if design is not None:
            _print_design(design)
        if review is not None:
            _print_review(review)
    return 0 if result.status == "completed" else 2


def _run_requirements(args, settings: Settings) -> int:
    try:
        task = _read_task(args)
        requirements = analyze_requirements(task)
        written: Path | None = None
        if args.write:
            workspace = resolve_workspace(
                settings.data_root / "workspace", args.workspace, task
            )
            target = workspace / "REQUIREMENTS.md"
            if target.exists() and not args.force:
                raise RequirementError("REQUIREMENTS.md が存在します（上書きは --force）")
            target.write_text(requirements.to_markdown(), encoding="utf-8")
            written = target
    except (CodingAgentRunError, RequirementError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        payload = requirements.to_dict()
        if written is not None:
            payload["written"] = str(written)
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(requirements.to_markdown(), end="")
        if written is not None:
            print(f"\n書き出し: {written}")
    return 0


def _run_design(args, settings: Settings) -> int:
    try:
        task = _read_task(args)
        deterministic = build_design_review(task).to_dict()
        if getattr(args, "llm", False):
            provider = None
            unavailable_reason = None
            try:
                provider = provider_from_settings(settings)
            except LLMError as exc:
                unavailable_reason = str(exc)
            model = getattr(args, "model", None) or settings.ollama_model
            selected_roles = None
            if getattr(args, "team", False):
                selected_roles = deterministic["team_selection"]["selected_role_keys"]
            llm_review = run_llm_role_review(
                task,
                provider=provider,
                model=model,
                role_keys=selected_roles,
                max_roles=getattr(args, "max_roles", DEFAULT_MAX_ROLES),
                timeout_sec=getattr(args, "timeout", DEFAULT_TIMEOUT_SEC),
                max_total_sec=getattr(args, "max_total_time", DEFAULT_MAX_TOTAL_SEC),
                unavailable_reason=unavailable_reason,
            ).to_dict()
            if selected_roles is not None:
                llm_review["team_selection"] = deterministic["team_selection"]
        else:
            llm_review = None
    except (CodingAgentRunError, DesignError, LLMReviewError, TeamSelectionError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        payload = llm_review if llm_review is not None else deterministic
        print(json.dumps(payload, ensure_ascii=False))
    else:
        _print_design(deterministic)
        if llm_review is not None:
            print()
            _print_llm_role_review(llm_review)
    return 0


def _print_meeting(meeting: dict) -> None:
    print(f"会議: {meeting.get('status')} ({meeting.get('stop_reason') or '-'})")
    final = meeting.get("final_decision") or {}
    print(
        f"  最終決定: {final.get('decision_label') or final.get('decision')} / "
        f"承認要否: {'必要' if meeting.get('requires_user_approval') else '不要'}"
    )
    if final.get("rationale"):
        print(f"  根拠: {final['rationale']}")
    print(f"  参加役職: {', '.join(meeting.get('participants') or [])}")
    omitted = meeting.get("omitted_roles") or []
    if omitted:
        print("  省略役職:")
        for item in omitted:
            print(f"    - {item.get('key')}: {item.get('reason')}")
    for statement in meeting.get("statements") or []:
        print(
            f"\n  [{statement.get('stage_label')}] {statement.get('role_name')}: "
            f"{statement.get('evaluation')} ({statement.get('recommendation')})"
        )
        print(f"    根拠: {statement.get('rationale')}")
        for concern in statement.get("concerns") or []:
            print(f"    懸念: {concern}")
        for alternative in statement.get("alternatives") or []:
            print(f"    代替案: {alternative}")
    for disagreement in meeting.get("disagreements") or []:
        print(f"  意見の相違 [{disagreement.get('topic')}]: {disagreement.get('summary')}")
    plan = meeting.get("execution_plan")
    if plan:
        print("  実行計画（未承認・実行不可）:")
        for step in plan.get("steps") or []:
            print(f"    {step.get('order')}. [{step.get('stage_label')}] {step.get('action')}")
        for approval in plan.get("required_approvals") or []:
            print(f"    承認必要: {approval}")
    limits = meeting.get("limits") or {}
    print(
        f"  使用: 役職={limits.get('roles_used')}/{limits.get('max_roles')} "
        f"呼び出し={limits.get('calls')}/{limits.get('max_calls')} "
        f"時間={limits.get('elapsed_sec')}/{limits.get('max_duration_sec')}s"
    )


def _run_meeting(args, settings: Settings) -> int:
    try:
        task = _read_task(args)
        result = build_meeting(
            task,
            max_roles=args.max_roles,
            max_calls=args.max_calls,
            max_duration_sec=args.max_time,
        )
    except (CodingAgentRunError, MeetingError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    payload = result.to_dict()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        _print_meeting(payload)
    return 0


def _run_pr_plan(args, settings: Settings) -> int:
    try:
        workspace = resolve_workspace(
            settings.data_root / "workspace", args.workspace, args.workspace
        )
        log_file = settings.data_root / "logs" / "coding_agent.jsonl"
        result = latest_log_entry(log_file, workspace)
        if result is None:
            print("エラー: このワークスペースの実行履歴が見つかりません", file=sys.stderr)
            return 2
        design = None
        if getattr(args, "design", False):
            design = build_design_review(str(result.get("summary") or workspace.name)).to_dict()
        review = None
        if args.review:
            review = review_coding_result(workspace, result, design=design)
        proposal = build_pr_proposal(
            workspace,
            result,
            base=args.base,
            branch=args.branch,
            title=args.title,
            review=review,
            design=design,
        )
    except (CodingAgentRunError, CodingReviewError, DesignError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        payload = dict(proposal)
        if design is not None:
            payload["design"] = design
        if review is not None:
            payload["review"] = review
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print("PR 提案（未実行・ユーザー承認が必要）")
        print(f"ブランチ: {proposal['branch']} -> {proposal['base']}")
        print(f"タイトル: {proposal['title']}")
        print("--- body ---")
        print(proposal["body"])
        print("--- commands ---")
        for command in proposal["commands"]:
            print(f"  {command}")
        if design is not None:
            _print_design(design)
        if review is not None:
            _print_review(review)
    return 0


def _run_evaluate(args, settings: Settings) -> int:
    try:
        task = _read_task(args)
    except CodingAgentRunError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    prefix = args.workspace or slugify(task)
    results = []
    for model in args.model:
        name = f"{prefix}-{slugify(model)}"
        try:
            workspace = resolve_workspace(settings.data_root / "workspace", name, task)
            provider = provider_from_settings(settings)
            agent = LocalCodingAgent(
                provider,
                model=model,
                workspace=workspace,
                log_file=settings.data_root / "logs" / "coding_agent.jsonl",
                max_steps=args.max_steps,
                max_fixes=args.max_fixes,
                timeout_sec=args.timeout,
            )
            result = agent.run(task)
            payload = result.to_dict()
        except CodingAgentRunError as exc:
            payload = {
                "status": "error",
                "workspace": str(settings.data_root / "workspace" / name),
                "errors": [str(exc)],
            }
        results.append(summarize_model_result(model, payload))
    comparison = comparison_payload(results)
    if args.json:
        print(json.dumps(comparison, ensure_ascii=False))
    else:
        print("モデル比較（ローカル Ollama のみ）")
        print(f"基準: {comparison['criteria']}")
        for row in comparison["results"]:
            rate = round(row["tool_success_rate"] * 100, 1)
            print(
                f"#{row['rank']} {row['model']}: score={row['score']} "
                f"status={row['status']} tests={row['tests_passed']}pass/"
                f"{row['tests_failed']}fail fixes={row['fixes']} "
                f"steps={row['steps']} tools={rate}% duration={row['duration_ms']}ms"
            )
            if row["errors"]:
                print(f"  error: {row['errors'][0]}")
    return 0


def _run_ab_evaluation(args, settings: Settings) -> int:
    try:
        task = _read_task(args)
    except CodingAgentRunError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    try:
        verify_command = shlex.split(args.verify_command) if args.verify_command else None
        report = run_ab_evaluation(
            settings,
            task=task,
            model=args.model or settings.ollama_model,
            workspace_prefix=args.workspace,
            max_steps=args.max_steps,
            max_fixes=args.max_fixes,
            timeout_sec=args.timeout,
            verify_command=verify_command,
            install=not args.skip_install,
        )
    except (CodingAgentRunError, AgentEvaluationError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return 0
    print("A/B 評価（Coding Agent単独 vs Coding Agent + Multi-Agent Review）")
    print(f"タスク: {report['task']}")
    print(f"モデル: {report['model']}")
    print(f"レポート: {report['report_file']}")
    for arm in ("A", "B"):
        row = report["results"][arm]
        metrics = row["metrics"]
        rate = round(metrics["test_success_rate"] * 100, 1)
        print(
            f"[{arm}] {row['strategy']}: "
            f"tests={metrics['tests_passed']}pass/{metrics['tests_failed']}fail "
            f"rate={rate}% bugs={metrics['bugs_found']} "
            f"security={metrics['security_findings']} "
            f"impl={metrics['implementation_time_ms']}ms "
            f"inference={metrics['inference_time_ms']}ms "
            f"tokens={metrics['token_usage']['total']} "
            f"fixes={metrics['fixes']}"
        )
    deltas = report["deltas"]
    print(
        "差分 (B-A): "
        f"test_rate={deltas['test_success_rate']}, "
        f"bugs={deltas['bugs_found']}, "
        f"security={deltas['security_findings']}, "
        f"impl_ms={deltas['implementation_time_ms']}, "
        f"inference_ms={deltas['inference_time_ms']}, "
        f"tokens={deltas['token_usage_total']}, "
        f"fixes={deltas['fixes']}"
    )
    print("注意: 総合的な勝敗判定はせず、指標ごとに確認してください。")
    return 0


def _run_benchmark(args: argparse.Namespace, settings: Settings) -> int:
    suite = getattr(args, "suite", "core")
    if args.list:
        cases = (
            list_unseen_benchmark_cases()
            if suite == "unseen"
            else list_benchmark_cases()
        )
        if args.json:
            print(json.dumps({"cases": cases}, ensure_ascii=False))
        else:
            print("Agent Benchmark 課題一覧")
            for case in cases:
                print(
                    f"- {case['id']} [{case['category']}] {case['title']} "
                    f"(runner={case['runner']})"
                )
        return 0
    case_ids = (
        [item.strip() for item in args.cases.split(",") if item.strip()]
        if args.cases
        else None
    )
    try:
        runner = run_unseen_benchmark if suite == "unseen" else run_agent_benchmark
        report = runner(
            settings,
            model=args.model or settings.ollama_model,
            workspace_prefix=args.workspace,
            case_ids=case_ids,
            max_steps=args.max_steps,
            max_fixes=args.max_fixes,
            timeout_sec=args.timeout,
            tool_prompt_profile=getattr(args, "tool_prompt_profile", "standard"),
        )
    except (BenchmarkError, LLMError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return 0
    summary = report["summary"]
    print("Agent Benchmark（独立ワークスペース・ローカル Ollama のみ）")
    print(f"モデル: {report['model']}")
    print(f"ワークスペース: {report['workspace_root']}")
    print(f"レポート: {report['report_file']}")
    for case in report["cases"]:
        metrics = case["metrics"]
        mark = "OK" if case["task_success"] else "NG"
        print(
            f"  [{mark}] {case['id']}: "
            f"tests={metrics['tests_passed']}pass/{metrics['tests_failed']}fail "
            f"rate={round(metrics['test_success_rate'] * 100, 1)}% "
            f"fixes={metrics['fix_attempts']} "
            f"tool_rate={metrics.get('tool_calling_success_rate')} "
            f"time={metrics['execution_time_ms']}ms "
            f"inference={metrics['inference_time_ms']}ms "
            f"tokens={metrics['token_usage']['total']} "
            f"memory={metrics['memory_usage_mb']}MB "
            f"security={metrics['security_violations']}"
        )
    print(
        "Summary: "
        f"tasks={summary['tasks_succeeded']}/{summary['cases_total']} "
        f"({round(summary['task_success_rate'] * 100, 1)}%) "
        f"test_rate={round(summary['test_success_rate'] * 100, 1)}% "
        f"fixes={summary['total_fix_attempts']} "
        f"tool_rate={summary.get('tool_calling_success_rate')} "
        f"auto_fix={summary.get('auto_fix_cases_succeeded', 0)}"
        f"/{summary.get('auto_fix_cases_attempted', 0)} "
        f"time={summary['total_execution_time_ms']}ms "
        f"inference={summary['total_inference_time_ms']}ms "
        f"tokens={summary['total_tokens']} "
        f"memory_peak={summary['memory_peak_mb']}MB "
        f"model_memory_peak={summary.get('model_memory_peak_mb')}MB "
        f"security={summary['security_violations']}"
    )
    return 0


def _run_team(args: argparse.Namespace, settings: Settings) -> int:
    try:
        task = _read_task(args)
        files = (
            [item.strip() for item in args.files.split(",") if item.strip()]
            if getattr(args, "files", None)
            else None
        )
        selection = select_team(
            task,
            files=files,
            tests_failed=bool(getattr(args, "tests_failed", False)),
        )
    except (CodingAgentRunError, TeamSelectionError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(selection, ensure_ascii=False))
        return 0
    print("動的チーム選択（決定論的ルール・独立検証ではない）")
    print(f"概要: {selection['summary']}")
    print(
        f"タスク種別: {selection['task_type']} / "
        f"難易度: {selection['difficulty']['level']} "
        f"(score={selection['difficulty']['score']}) / "
        f"リスク: {selection['risk']['level']}"
    )
    if selection["risk"].get("requires_user_approval"):
        print("注意: 高リスクのためユーザー承認が必要です（安全ルールは緩和しません）")
    print("選択役職:")
    for item in selection["selected_roles"]:
        print(f"  - {item['key']} ({item['name']}): {item['reasons'][0]}")
    if selection["excluded_roles"]:
        print("除外役職:")
        for item in selection["excluded_roles"]:
            print(f"  - {item['key']}: {item['reason']}")
    return 0


def _run_failures(args: argparse.Namespace, settings: Settings) -> int:
    learning_file = settings.data_root / "logs" / "failure_learning.jsonl"
    try:
        records = load_failure_records(learning_file)
    except FailureLearningError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    summary = summarize_failures(records)
    recent = list(reversed(records))[: max(0, args.limit)]
    payload: dict = {
        "learning_file": str(learning_file),
        "summary": summary,
        "recent": recent,
    }
    if getattr(args, "task", None):
        payload["guidance"] = build_failure_guidance(learning_file, task=args.task)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    print("失敗学習（安全ルールは緩和しません）")
    print(f"ログ: {learning_file}")
    print(f"記録: {summary['total']} 件")
    if summary["by_category"]:
        print("分類:")
        for category, count in summary["by_category"].items():
            print(f"  {category}: {count}")
    if summary["by_task_type"]:
        print("タスク種別:")
        for task_type, count in summary["by_task_type"].items():
            print(f"  {task_type}: {count}")
    if recent:
        print("最近の失敗:")
        for record in recent:
            print(
                f"  {record['timestamp']} [{record['task_type']}/{record['category']}] "
                f"model={record['model']} status={record['status']} "
                f"fixes={record['fixes']}"
            )
    guidance = payload.get("guidance")
    if guidance is not None:
        if guidance["applied"]:
            print(f"次回適用する対策（task_type={guidance['task_type']}）:")
            print(guidance["prompt"])
        else:
            print("次回適用する対策: なし（同種の失敗履歴なし）")
    return 0


def _run_code_e2e(args, settings: Settings) -> int:
    try:
        if getattr(args, "task", None) or getattr(args, "task_file", None):
            task = _read_task(args)
        else:
            task = E2E_DEFAULT_TASK
        kind = detect_web_app_kind(task)
        workspace_name = args.workspace
        if kind == "fitness":
            if workspace_name == E2E_DEFAULT_WORKSPACE:
                workspace_name = FITNESS_DEFAULT_WORKSPACE
            report = run_fitness_webapp_e2e(
                settings,
                task=task,
                workspace_name=workspace_name,
                model=args.model,
                install=not args.skip_install,
                run_frontend=not args.skip_frontend,
                run_agent=not args.skip_agent,
                run_local=not args.skip_local,
                run_docker=not getattr(args, "skip_docker", False),
                timeout_sec=args.timeout,
            )
        else:
            report = run_todo_webapp_e2e(
                settings,
                task=task,
                workspace_name=workspace_name,
                model=args.model,
                install=not args.skip_install,
                run_frontend=not args.skip_frontend,
                run_agent=not args.skip_agent,
                run_local=not args.skip_local,
                timeout_sec=args.timeout,
            )
    except (CodingAgentRunError, CodingE2EError, WebAppError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"E2E: {report['status']}")
        print(f"ワークスペース: {report['workspace']}")
        print(f"要件: {report['requirements']['goal']}")
        for check in report["checks"]:
            mark = "OK" if check["ok"] else "NG"
            suffix = " (skipped)" if check.get("skipped") else ""
            print(f"  [{mark}] {check['name']}{suffix}")
        agent = report.get("agent")
        if agent:
            print(
                f"Agent: {agent.get('status')} / steps={agent.get('steps', 0)} "
                f"/ fixes={agent.get('fixes', 0)}"
            )
        local = report.get("local")
        if local and local.get("url"):
            print(f"ローカル起動: {local['url']} ({'OK' if local.get('ok') else 'NG'})")
        if report.get("review_file"):
            print(f"レビュー保存: {report['review_file']}")
        if report.get("error"):
            print(f"エラー: {report['error']}", file=sys.stderr)
    return 0 if report["status"] == "completed" else 2


def _run_autonomous_development(args: argparse.Namespace, settings: Settings) -> int:
    try:
        test_command = shlex.split(args.test) if args.test else None
        report = run_autonomous_development(
            settings,
            args.repo,
            task=args.task,
            task_file=args.task_file,
            issue_number=args.issue,
            base=args.base,
            branch=args.branch,
            workspace_prefix=args.workspace,
            model=args.model,
            max_steps=args.max_steps,
            max_fixes=args.max_fixes,
            timeout_sec=args.timeout,
            test_command=test_command,
        )
    except AutonomousDevelopmentError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"自律開発ループ: {report['status']} (stage={report.get('stage')})")
        print(f"タスク: {report['task'].splitlines()[0][:120]}")
        print(f"リポジトリ: {report['repo']}")
        print(f"ブランチ: {report['branch']} (base={report['base']})")
        print(f"worktree: {report['worktree']}")
        for stage in report.get("stages") or []:
            print(
                f"  [{stage['status']}] {stage['name']} "
                f"({stage.get('duration_ms', 0)}ms)"
            )
        design = report.get("design_review") or {}
        if design:
            print(
                f"設計レビュー: {design.get('decision_label') or design.get('decision')} "
                f"/ 承認要否={'必要' if design.get('requires_user_approval') else '不要'}"
            )
        tests = report.get("tests") or {}
        if tests:
            print(
                f"テスト: {'OK' if tests.get('ok') else 'NG'} "
                f"({tests.get('passed', 0)} passed / {tests.get('failed', 0)} failed / "
                f"{tests.get('errors', 0)} errors)"
            )
        review = report.get("review") or {}
        if review:
            print(
                f"コードレビュー: {review.get('decision_label') or review.get('decision')} "
                f"/ 承認要否={'必要' if review.get('requires_user_approval') else '不要'}"
            )
        decision = report.get("merge_decision") or {}
        print(f"merge 許可: {'はい' if decision.get('allowed') else 'いいえ'}")
        for reason in decision.get("reasons") or []:
            print(f"  - {reason}")
        approval = report.get("approval_request")
        if approval:
            print("高リスク承認待ち:")
            print(f"  operation_id: {approval['operation_id']}")
            print(f"  confirm_phrase: {approval['confirm_phrase']}")
            print(f"  承認画面: {approval.get('approval_center', '/write')} / Control Center")
            print(
                "  承認コマンド: python3 -m ryotaos code auto-approve "
                f"--operation-id {approval['operation_id']} "
                f"--confirm-phrase {approval['confirm_phrase']} --reauth"
            )
        print(f"レポート: {report.get('report_file')}")
    return 0 if report["status"] in ("completed", "awaiting_approval") else 2


def _run_auto_approve(args: argparse.Namespace, settings: Settings) -> int:
    try:
        approval = approve_delivery_request(
            settings,
            args.operation_id,
            confirm_phrase_value=args.confirm_phrase,
            session_hash=args.session,
            reauthenticated=args.reauth,
        )
        delivery = None
        if not args.approve_only:
            delivery = execute_high_risk_delivery(
                settings,
                args.operation_id,
                approval["approval_token"],
                session_hash=args.session,
            )
    except (ApprovalRequiredError, AutonomousDevelopmentError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    payload = {
        "approved": True,
        "operation": approval["operation"],
        "delivery": delivery,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"承認しました: {args.operation_id}")
        if delivery is not None:
            print(f"配信: {delivery.get('status')}")
            for step in delivery.get("steps") or []:
                detail = "skipped" if step.get("skipped") else ("OK" if step.get("ok") else "NG")
                print(f"  [{detail}] {step.get('step')}")
            if delivery.get("error"):
                print(f"エラー: {delivery['error']}")
    if delivery is None:
        return 0
    return 0 if delivery.get("status") in ("merged", "pr_ready") else 2


def _run_web_app(args: argparse.Namespace, settings: Settings) -> int:
    try:
        workspace = resolve_workspace(
            settings.data_root / "workspace", args.workspace, args.spec
        )
        result = generate_web_app(
            workspace, args.spec, title=args.title, force=args.force
        )
    except (CodingAgentRunError, WebAppError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
        return 0
    print(f"生成しました: {result.title} ({result.kind})")
    print(f"ワークスペース: {result.workspace}")
    print(f"ファイル: {len(result.files)}")
    for name in result.files:
        print(f"  {name}")
    print("次のコマンド:")
    print(f"  cd {result.workspace}")
    print("  docker compose up --build")
    print("  # または backend / frontend を個別に起動（README.md 参照）")
    return 0


def run_coding(args: argparse.Namespace, settings: Settings) -> int:
    if args.code_command == "agent":
        return _run_code_agent(args, settings)
    if args.code_command == "requirements":
        return _run_requirements(args, settings)
    if args.code_command == "design":
        return _run_design(args, settings)
    if args.code_command == "meeting":
        return _run_meeting(args, settings)
    if args.code_command == "pr-plan":
        return _run_pr_plan(args, settings)
    if args.code_command == "evaluate":
        return _run_evaluate(args, settings)
    if args.code_command == "ab-eval":
        return _run_ab_evaluation(args, settings)
    if args.code_command == "benchmark":
        return _run_benchmark(args, settings)
    if args.code_command == "team":
        return _run_team(args, settings)
    if args.code_command == "failures":
        return _run_failures(args, settings)
    if args.code_command == "e2e":
        return _run_code_e2e(args, settings)
    if args.code_command == "auto":
        return _run_autonomous_development(args, settings)
    if args.code_command == "auto-approve":
        return _run_auto_approve(args, settings)
    if args.code_command == "webapp":
        return _run_web_app(args, settings)
    if args.code_command == "status":
        state = agent_status(args.repo, base=args.base)
        if args.json:
            print(json.dumps(state, ensure_ascii=False))
        else:
            print(f"Repo: {state['repo']}")
            print(f"ブランチ: {state['branch'] or '-'} ({state['head'] or '-'})")
            print(f"状態: {'clean' if state['clean'] else 'dirty'}")
            print(f"Base: {state['base']} ({'あり' if state['base_exists'] else 'なし'})")
            for change in state["changes"]:
                print(f"  {change}")
        return 0

    plan = build_plan(
        args.repo,
        task=args.task,
        task_file=args.task_file,
        issue_number=args.issue,
        base=args.base,
        patch_path=args.patch,
        test_command=args.test,
        branch=args.branch,
        include_design=getattr(args, "design", False),
    )

    if args.code_command == "plan":
        if args.json:
            print(json.dumps(plan.to_dict(), ensure_ascii=False))
        else:
            _print_plan(plan)
        return 0

    result = apply_plan(plan)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(result["message"])
        print(f"ブランチ: {result['branch']}")
        print(f"テスト: {' '.join(result['tests']['command'])} -> {result['tests']['returncode']}")
        if result["diff_stat"]:
            print(result["diff_stat"])
        if result["changes"]:
            print("変更:")
            for change in result["changes"]:
                print(f"  {change}")
        print("次のコマンド:")
        for command in result["next_commands"]:
            print(f"  {command}")
    return 0 if result["status"] == "applied" else 2

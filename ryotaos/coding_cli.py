"""Coding Agent の CLI（dry-run 既定）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agents.coding_agent import (
    DEFAULT_BASE,
    CodingPlan,
    agent_status,
    apply_plan,
    build_plan,
)
from agents.local_coding_agent import (
    CodingAgentRunError,
    LocalCodingAgent,
    resolve_workspace,
)
from core.config import Settings
from core.llm import provider_from_settings
from services.web_app_generator import WebAppError, generate_web_app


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
    parser.add_argument("--json", action="store_true", help="JSON で出力する")


def add_coding_parser(sub: argparse._SubParsersAction) -> None:
    code = sub.add_parser("code", help="Coding Agent（dry-run / パッチ適用）")
    code_sub = code.add_subparsers(dest="code_command", required=True)

    plan = code_sub.add_parser("plan", help="読み取り専用の実行計画を表示する")
    _add_plan_options(plan)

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
    agent.add_argument("--json", action="store_true", help="JSON で出力する")

    webapp = code_sub.add_parser("webapp", help="自然言語の仕様から TODO Web アプリを生成する")
    webapp.add_argument("--spec", required=True, help="自然言語の仕様")
    webapp.add_argument("--workspace", help="data/workspace 配下のワークスペース名")
    webapp.add_argument("--title", help="画面に表示するタイトル")
    webapp.add_argument("--force", action="store_true", help="既存ファイルを上書きする")
    webapp.add_argument("--json", action="store_true", help="JSON で出力する")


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
    for error in result.errors:
        print(f"エラー: {error}")


def _run_code_agent(args: argparse.Namespace, settings: Settings) -> int:
    task = args.task
    if args.task_file:
        try:
            task = Path(args.task_file).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"エラー: タスクファイルを読み取れません: {exc}", file=sys.stderr)
            return 2
    try:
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
        )
        result = agent.run(task)
    except CodingAgentRunError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
    else:
        _print_agent_result(result)
    return 0 if result.status == "completed" else 2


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

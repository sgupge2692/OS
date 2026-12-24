"""Main Agent の CLI。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from agents.explain import explain_result
from agents.main_agent import EXAMPLES, RULES, AgentResult, MainAgent, RoutePlan
from core.agent_control import control_center
from core.config import Settings
from core.failure_patterns import detect_failure_patterns
from core.gui_write import WriteError
from core.improvement_issues import generate_improvement_issues
from core.improvement_verification import (
    IMPROVEMENT_RESULTS_LOG_NAME,
    verify_improvement,
)
from core.reliability_analytics import build_reliability_report
from services.approval_flow import ApprovalError
from services.self_improvement import (
    SelfImprovementError,
    build_improvement_approval_view,
    load_self_improvement_run,
    resume_self_improvement,
    run_self_improvement,
)
from services.self_improvement_approval import (
    additional_approve_run,
    create_additional_approval_request,
    create_fix_execution_request,
    decide_run,
    fix_approve_run,
)
from skills.registry import build_registry


def _add_common_options(parser: argparse.ArgumentParser, *, execute: bool) -> None:
    parser.add_argument("text", help="自然言語の指示")
    if execute:
        parser.add_argument("--execute", action="store_true", help="書き込み操作を実行する")
    parser.add_argument("--today", help="基準日 YYYY-MM-DD")
    parser.add_argument("--date", help="記録日・期限 YYYY-MM-DD")
    parser.add_argument("--course", help="科目名")
    parser.add_argument("--exercise", help="種目名")
    parser.add_argument("--title", help="タスク・TODO内容")
    parser.add_argument("--application", help="応募ID")
    parser.add_argument("--company", help="企業名")
    parser.add_argument("--minutes", type=int, help="学習時間（分）")
    parser.add_argument("--reps", type=int, help="回数")
    parser.add_argument("--weight", type=float, help="重量 kg")
    parser.add_argument("--json", action="store_true", help="JSON で出力する")


def add_agent_parser(sub: argparse._SubParsersAction) -> None:
    agent = sub.add_parser("agent", help="Main Agent（自然言語ルーティング）")
    agent_sub = agent.add_subparsers(dest="agent_command", required=True)

    ask = agent_sub.add_parser("ask", help="自然言語で問い合わせる")
    _add_common_options(ask, execute=True)

    route = agent_sub.add_parser("route", help="実行計画だけを表示する")
    _add_common_options(route, execute=False)

    intents = agent_sub.add_parser("intents", help="対応する意図の一覧")
    intents.add_argument("--json", action="store_true", help="JSON で出力する")

    control = agent_sub.add_parser("control", help="Agent Control Center の分析を表示する")
    control.add_argument("--json", action="store_true", help="JSON で出力する")

    reliability = agent_sub.add_parser(
        "reliability", help="Agent 信頼性指標を 7日/30日単位で表示する"
    )
    reliability.add_argument(
        "--days", type=int, choices=(7, 30), default=7, help="集計期間（日）"
    )
    reliability.add_argument("--json", action="store_true", help="JSON で出力する")

    patterns = agent_sub.add_parser(
        "patterns", help="繰り返し失敗パターンを検出して表示する"
    )
    patterns.add_argument("--days", type=int, default=None, help="集計期間（日）")
    patterns.add_argument("--json", action="store_true", help="JSON で出力する")

    improvements = agent_sub.add_parser(
        "improvements", help="失敗パターンから改善 Issue の下書きを生成する"
    )
    improvements.add_argument("--days", type=int, default=None, help="集計期間（日）")
    improvements.add_argument("--json", action="store_true", help="JSON で出力する")

    verify = agent_sub.add_parser(
        "verify", help="改善前後の Benchmark を条件一致時のみ比較する"
    )
    verify.add_argument("--pre", required=True, help="改善前 Benchmark レポート JSON")
    verify.add_argument("--post", required=True, help="改善後 Benchmark レポート JSON")
    verify.add_argument("--improvement-id", default="", help="改善 Issue / 候補 ID")
    verify.add_argument("--title", default="", help="改善タイトル")
    verify.add_argument(
        "--save", action="store_true", help="検証結果をローカルログへ追記する"
    )
    verify.add_argument("--json", action="store_true", help="JSON で出力する")

    self_improve = agent_sub.add_parser(
        "self-improve", help="Self-Improvement Loop の分析・提案・承認待ち run を作成する"
    )
    self_improve.add_argument("--days", type=int, default=30, help="分析期間（日）")
    self_improve.add_argument("--limit", type=int, default=10, help="最大 run 数")
    self_improve.add_argument("--resume", help="保存済み run_id を安全に再開する")
    self_improve.add_argument("--detail", help="run_id の改善案詳細を表示する")
    self_improve.add_argument(
        "--accept", help="run_id の改善案を採用する（--confirm で確定）"
    )
    self_improve.add_argument(
        "--reject", help="run_id の改善案を拒否する（--confirm で確定）"
    )
    self_improve.add_argument(
        "--additional-request",
        help="高リスク追加承認を依頼し、確認フレーズを表示する",
    )
    self_improve.add_argument(
        "--additional-approve",
        help="高リスク追加承認の operation_id を承認・実行する",
    )
    self_improve.add_argument(
        "--fix-request",
        help="承認済み改善案の隔離 worktree 実装を依頼し、確認フレーズを表示する",
    )
    self_improve.add_argument(
        "--fix-approve",
        help="承認済み改善案の実装操作 operation_id を承認・実行する",
    )
    self_improve.add_argument(
        "--confirm-phrase", default="", help="高リスク承認の確認フレーズ"
    )
    self_improve.add_argument(
        "--reauth", action="store_true", help="再認証済みとして承認する"
    )
    self_improve.add_argument(
        "--confirm", action="store_true", help="採用・拒否・追加承認を確定する"
    )
    self_improve.add_argument("--json", action="store_true", help="JSON で出力する")

    propose = agent_sub.add_parser("propose", help="自然言語から書き込み操作案を作る（DB変更なし）")
    _add_common_options(propose, execute=False)


def _overrides(args: argparse.Namespace) -> dict:
    values = {
        "date": args.date,
        "course": args.course,
        "exercise": args.exercise,
        "title": args.title,
        "application": args.application,
        "company": args.company,
        "minutes": args.minutes,
        "reps": args.reps,
        "weight": args.weight,
    }
    return {key: value for key, value in values.items() if value is not None}


def _print_plan(plan: RoutePlan) -> None:
    if plan.intent is None:
        print("意図: 不明")
        print("例: " + " / ".join(EXAMPLES[:6]))
        return
    kind = "読み取り" if plan.read_only else "書き込み"
    print(f"意図: {plan.intent}")
    print(f"Skill: {plan.skill} ({kind})")
    print(f"説明: {plan.description}")
    print(f"Payload: {json.dumps(plan.payload, ensure_ascii=False)}")
    for question in plan.questions:
        print(f"確認: {question}")


def _print_result(result: AgentResult) -> None:
    if result.status == "ok":
        if (result.plan.intent or "").startswith("improvement."):
            print(explain_result(result))
            return
        print(result.message)
        output = result.output or {}
        warnings = output.get("warnings") or []
        for warning in warnings:
            print(f"警告: {warning}")
        print(json.dumps(output.get("outputs", {}), ensure_ascii=False, indent=2))
        return
    print(result.message)
    for question in result.plan.questions:
        print(f"確認: {question}")
    if result.status == "needs_confirmation":
        print(f"対象: {result.plan.skill} / {json.dumps(result.plan.payload, ensure_ascii=False)}")


def _rate(value) -> str:
    return f"{value:.1%}" if isinstance(value, (int, float)) else "-"


def _print_reliability(data: dict) -> None:
    metrics = data.get("metrics") or {}
    sample = data.get("sample") or {}
    print(f"期間: 直近 {data.get('window_days')} 日（読み取り専用）")
    print(
        f"サンプル: 実行 {sample.get('ended_traces', 0)} 件 / "
        f"失敗記録 {sample.get('failure_records', 0)} 件"
    )
    print(f"タスク成功率: {_rate(metrics.get('task_success_rate'))}")
    print(
        f"Tool 成功率: {_rate(metrics.get('tool_success_rate'))} / "
        f"未登録 Tool 率: {_rate(metrics.get('unknown_tool_rate'))}"
    )
    print(f"max_steps 到達率: {_rate(metrics.get('max_steps_rate'))}")
    print(f"Auto-fix 成功率: {_rate(metrics.get('auto_fix_success_rate'))}")
    print(
        "完了検証失敗率: "
        f"{_rate(metrics.get('completion_verification_failure_rate'))}"
    )
    print(
        f"実行時間平均: {metrics.get('avg_execution_time_ms') or '-'} ms / "
        f"トークン平均: {metrics.get('avg_tokens') or '-'}"
    )
    categories = metrics.get("error_categories") or {}
    if categories:
        print("エラー分類:")
        for category, count in categories.items():
            print(f"  {category}: {count} 件")
    models = data.get("models") or []
    if models:
        print("モデル別:")
        for item in models:
            print(
                f"  {item.get('model')}: 実行 {item.get('ended_traces', 0)} / "
                f"成功率 {_rate(item.get('task_success_rate'))} / "
                f"失敗 {item.get('failures', 0)}"
            )
    trend = data.get("trends") or {}
    if trend.get("available"):
        changes = trend.get("changes") or {}
        print("前期間比:")
        for key, value in changes.items():
            if isinstance(value, (int, float)):
                print(f"  {key}: {value:+.1%}")
    else:
        print(f"傾向: {trend.get('reason') or '判定できません'}")


def _print_patterns(data: dict) -> None:
    print(
        f"失敗パターン: {data.get('total_patterns', 0)} 種 / "
        f"{data.get('total_occurrences', 0)} 件（読み取り専用）"
    )
    patterns = data.get("patterns") or []
    if not patterns:
        print("検出された失敗パターンはありません")
        return
    for item in patterns:
        print(
            f"  [{item.get('severity')}] {item.get('title')}: "
            f"{item.get('count')} 件 / trace_id {len(item.get('trace_ids') or [])} 件"
        )


def _print_improvements(data: dict) -> None:
    print(
        f"改善 Issue 下書き: {data.get('issue_count', 0)} 件 / "
        f"重複候補 {data.get('duplicate_count', 0)} 件"
    )
    print("GitHub 自動作成: 無効（下書きのみ）")
    for item in data.get("issues") or []:
        duplicate = (
            f" / 重複候補: {item.get('duplicate_of')}"
            if item.get("is_duplicate")
            else ""
        )
        print(
            f"  [{item.get('priority')}] {item.get('title')}: "
            f"{item.get('occurrence_count')} 件{duplicate}"
        )


def _print_verification(data: dict) -> None:
    print(
        f"改善検証: {data.get('effect')} / "
        f"条件一致: {'はい' if data.get('conditions_match') else 'いいえ'}"
    )
    print(f"概要: {data.get('summary')}")
    if data.get("mismatches"):
        for item in data["mismatches"]:
            print(f"  不一致: {item.get('field')}")
    delta = data.get("delta") or {}
    if delta:
        print(
            "テスト成功率差: {test} / Security差: {security} / "
            "トークン差: {tokens} / 実行時間差: {time}".format(
                test=delta.get("test_success_rate"),
                security=delta.get("security_violations"),
                tokens=delta.get("total_tokens"),
                time=delta.get("average_execution_time_ms"),
            )
        )
    if data.get("saved"):
        print("検証結果をローカルログへ保存しました")


def _print_self_improvement(data: dict) -> None:
    if data.get("run_id"):
        print(
            f"Self-Improvement run: {data.get('run_id')} / "
            f"状態: {data.get('status')} / stage: {data.get('stage')}"
        )
        proposal = data.get("proposal") or {}
        print(f"改善提案: {proposal.get('title')} / 優先度: {proposal.get('priority')}")
        return
    print(
        f"Self-Improvement: {data.get('run_count', 0)} run / "
        f"承認待ち {data.get('awaiting_approval', 0)} 件（読み取り専用分析）"
    )
    for item in data.get("runs") or []:
        proposal = item.get("proposal") or {}
        print(
            f"  {item.get('run_id')}: {item.get('status')} / "
            f"{proposal.get('title')} / 優先度 {proposal.get('priority')}"
        )
    print("GitHub Issue 自動作成: 無効 / 採用にはユーザー承認が必要")


def _print_regression_guard(guard: object) -> None:
    if not isinstance(guard, dict):
        return
    print(
        f"回帰ガード: {str(guard.get('status') or 'unknown').upper()} / "
        f"{guard.get('summary') or ''}"
    )
    for item in guard.get("checks") or []:
        if not isinstance(item, dict):
            continue
        print(
            f"  - {item.get('label') or item.get('name')}: "
            f"{str(item.get('status') or '').upper()} / {item.get('detail') or ''}"
        )
    merge_gate = guard.get("merge_gate") if isinstance(guard.get("merge_gate"), dict) else {}
    print(
        "  自動マージ: "
        f"{'許可' if merge_gate.get('eligible_for_auto_merge') else 'ブロック'} / "
        f"追加承認: {'必要' if merge_gate.get('requires_additional_approval') else '不要'} / "
        f"ユーザー承認: {'必要' if merge_gate.get('requires_user_approval') else '不要'}"
    )
    for reason in guard.get("failure_reasons") or []:
        print(f"  失敗: {reason}")
    for reason in guard.get("unknown_reasons") or []:
        print(f"  比較不能: {reason}")


def _print_self_improvement_view(view: dict) -> None:
    print(
        f"Self-Improvement run: {view.get('run_id')} / 状態: {view.get('status')} "
        f"/ 優先度: {view.get('priority')}"
    )
    print(f"問題概要: {view.get('overview')}")
    print(f"発生回数: {view.get('occurrence_count')}")
    trace_ids = ", ".join(view.get("trace_ids") or []) or "なし"
    print(f"関連 trace_id: {trace_ids}")
    print(f"推定原因: {view.get('suspected_cause')}")
    print(f"改善案: {view.get('proposed_improvement')}")
    risk = view.get("risk") or {}
    print(f"リスク: {risk.get('level')} / {' / '.join(risk.get('reasons') or [])}")
    print("受け入れ条件: " + " / ".join(view.get("acceptance_criteria") or []))
    print("想定変更範囲: " + " / ".join(view.get("expected_change_scope") or []))
    print("変更可能パス: " + " / ".join(view.get("expected_change_paths") or []))
    fix_execution = view.get("fix_execution")
    if isinstance(fix_execution, dict):
        print(
            "実装状態: "
            f"{fix_execution.get('implementation_status')} / "
            f"変更ファイル: {len(fix_execution.get('changed_files') or [])} / "
            f"失敗理由: {', '.join(fix_execution.get('failure_reasons') or []) or 'なし'}"
        )
    else:
        print("実装処理: 未開始（承認後にのみ ready_for_implementation へ遷移）")
    _print_regression_guard(view.get("regression_guard"))


def _run_self_improve_command(args: argparse.Namespace, settings: Settings) -> tuple[dict, str]:
    if args.detail:
        state = load_self_improvement_run(settings, args.detail)
        return build_improvement_approval_view(state), "view"
    if args.accept or args.reject:
        run_id = args.accept or args.reject
        if not args.confirm:
            view = build_improvement_approval_view(
                load_self_improvement_run(settings, run_id)
            )
            return (
                {
                    "run_id": run_id,
                    "decision": "accept" if args.accept else "reject",
                    "confirmed": False,
                    "requires_confirmation": True,
                    "approval_view": view,
                },
                "preview",
            )
        decision = "accept" if args.accept else "reject"
        data = decide_run(settings, run_id, decision)
        state = load_self_improvement_run(settings, run_id)
        data["run"] = state
        data["approval_view"] = build_improvement_approval_view(state)
        return data, "decision"
    if args.additional_request:
        data = create_additional_approval_request(
            settings, args.additional_request
        )
        data["run"] = load_self_improvement_run(settings, args.additional_request)
        return data, "additional_request"
    if args.additional_approve:
        if not args.confirm:
            raise SelfImprovementError("高リスク追加承認には --confirm が必要です")
        if not args.reauth:
            raise SelfImprovementError("高リスク追加承認には --reauth が必要です")
        data = additional_approve_run(
            settings,
            args.additional_approve,
            args.confirm_phrase,
            reauthenticated=args.reauth,
        )
        return data, "additional_approve"
    if args.fix_request:
        data = create_fix_execution_request(settings, args.fix_request)
        data["run"] = load_self_improvement_run(settings, args.fix_request)
        return data, "fix_request"
    if args.fix_approve:
        if not args.confirm:
            raise SelfImprovementError("承認済み改善の実装には --confirm が必要です")
        if not args.reauth:
            raise SelfImprovementError("承認済み改善の実装には --reauth が必要です")
        if not args.confirm_phrase:
            raise SelfImprovementError("確認フレーズを指定してください")
        data = fix_approve_run(
            settings,
            args.fix_approve,
            args.confirm_phrase,
            reauthenticated=args.reauth,
        )
        return data, "fix_approve"
    if args.resume:
        return resume_self_improvement(settings, args.resume), "resume"
    return (
        run_self_improvement(settings, window_days=args.days, limit=args.limit),
        "run",
    )


def _print_self_improve_result(data: dict, mode: str) -> None:
    if mode == "view":
        _print_self_improvement_view(data)
        return
    if mode == "preview":
        print("確認のみ（未確定）。確定するには --confirm を指定してください。")
        _print_self_improvement_view(data.get("approval_view") or {})
        return
    if mode == "additional_request":
        print(f"高リスク追加承認依頼: {data.get('operation_id')}")
        print(f"確認フレーズ: {data.get('confirm_phrase')}")
        print(f"承認画面: {data.get('approval_center')}")
        print(
            "承認・実行には --additional-approve <operation_id> "
            "--confirm-phrase <phrase> --reauth --confirm が必要です"
        )
        return
    if mode == "fix_request":
        print(f"承認済み改善の実装依頼: {data.get('operation_id')}")
        print(f"確認フレーズ: {data.get('confirm_phrase')}")
        print(f"承認画面: {data.get('approval_center')}")
        print(
            "承認・実行には --fix-approve <operation_id> "
            "--confirm-phrase <phrase> --reauth --confirm が必要です"
        )
        return
    if mode == "fix_approve":
        print(
            f"承認済み改善の実装: {data.get('operation_id')} / "
            f"操作結果: {data.get('operation_status')}"
        )
        run = data.get("run") or {}
        fix = run.get("fix_execution") or {}
        if run:
            print(f"run 状態: {run.get('status')}")
        if fix:
            print(
                f"実装状態: {fix.get('implementation_status')} / "
                f"変更ファイル: {', '.join(fix.get('changed_files') or []) or 'なし'}"
            )
            tests = fix.get("tests") or {}
            if tests:
                print(
                    f"テスト: passed={tests.get('passed')} failed={tests.get('failed')} "
                    f"errors={tests.get('errors')}"
                )
            review = fix.get("review") or {}
            if review:
                print(f"レビュー: {review.get('decision')} / {review.get('summary')}")
            print(
                "失敗理由: "
                + (" / ".join(fix.get("failure_reasons") or []) or "なし")
            )
        _print_regression_guard(run.get("regression_guard"))
        return
    if mode in {"decision", "additional_approve"}:
        print(
            f"承認操作: {data.get('operation_id')} / 結果: {data.get('operation_status')}"
        )
        run = data.get("run") or {}
        if run:
            print(
                f"run 状態: {run.get('status')} / 承認: "
                f"{(run.get('approval') or {}).get('status')}"
            )
            additional = run.get("additional_approval") or {}
            if additional.get("required") and additional.get("status") == "pending":
                print("高リスク操作のため追加承認が必要です（--additional-request で依頼）")
        return
    _print_self_improvement(data)


def run_agent(args: argparse.Namespace, settings: Settings) -> int:
    if args.agent_command == "self-improve":
        try:
            data, mode = _run_self_improve_command(args, settings)
        except (SelfImprovementError, ApprovalError, WriteError) as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            _print_self_improve_result(data, mode)
        return 0
    if args.agent_command == "verify":
        results_file = (
            settings.data_root / "logs" / IMPROVEMENT_RESULTS_LOG_NAME
            if args.save
            else None
        )
        data = verify_improvement(
            args.pre,
            args.post,
            improvement_id=args.improvement_id,
            title=args.title,
            results_file=results_file,
        )
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            _print_verification(data)
        return 0
    if args.agent_command == "improvements":
        data = generate_improvement_issues(settings, window_days=args.days)
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            _print_improvements(data)
        return 0
    if args.agent_command == "patterns":
        data = detect_failure_patterns(settings, window_days=args.days)
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            _print_patterns(data)
        return 0
    if args.agent_command == "reliability":
        data = build_reliability_report(settings, window_days=args.days)
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            _print_reliability(data)
        return 0
    if args.agent_command == "control":
        data = control_center(settings)
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
            return 0
        print(f"生成: {data['generated_at']}")
        print("Agent 実行分析:")
        for item in data.get("agent_analytics") or []:
            avg = f"{item['avg_ms']} ms" if item.get("avg_ms") is not None else "-"
            print(
                f"  {item['agent']}: 実行 {item['runs']} / 成功 {item['successes']} / "
                f"エラー {item['errors']} / 平均 {avg} / 最終 {item.get('last_run') or '-'}"
            )
        tools = data.get("tool_calling") or {}
        rate = tools.get("success_rate")
        print(
            f"Tool Calling: {tools.get('ok', 0)}/{tools.get('total', 0)} 成功"
            f" ({rate:.1%})" if rate is not None else "Tool Calling: 記録なし"
        )
        print(f"承認待ち: {len((data.get('approvals') or {}).get('pending') or [])} 件")
        for item in data.get("model_usage") or []:
            print(f"モデル {item['model']}: {item['runs']} 回 / エラー {item['errors']}")
        for item in data.get("error_categories") or []:
            print(f"エラー分類 {item['category']}: {item['count']} 件")
        traces = data.get("execution_traces") or []
        print(f"実行トレース: {len(traces)} 件")
        for item in traces:
            print(
                f"  {item.get('trace_id')}: {item.get('status')} / "
                f"{item.get('model') or '-'} / {item.get('duration_ms', 0)} ms / "
                f"Tool {item.get('tool_calls', 0)} (失敗 {item.get('tool_failures', 0)}) / "
                f"変更 {item.get('files_changed_count', 0)} / "
                f"テスト {item.get('tests_passed', 0)}pass "
                f"{item.get('tests_failed', 0)}fail / "
                f"修正 {item.get('fix_attempts', 0)} / "
                f"Security {item.get('security_violations', 0)} / "
                f"失敗 {item.get('failure_category') or '-'}"
            )
        return 0
    if args.agent_command == "intents":
        if args.json:
            print(
                json.dumps(
                    [
                        {
                            "intent": rule.intent,
                            "skill": rule.skill,
                            "read_only": rule.read_only,
                            "description": rule.description,
                        }
                        for rule in RULES
                    ],
                    ensure_ascii=False,
                )
            )
            return 0
        print(f"{'INTENT':24} {'SKILL':24} {'TYPE':6} DESCRIPTION")
        for rule in RULES:
            kind = "read" if rule.read_only else "write"
            print(f"{rule.intent:24} {rule.skill:24} {kind:6} {rule.description}")
        return 0

    today = date.fromisoformat(args.today) if args.today else None
    overrides = _overrides(args)
    agent = MainAgent(build_registry(), settings)

    if args.agent_command == "propose":
        proposal = agent.propose_write(args.text, today=today)
        print(json.dumps(proposal, ensure_ascii=False, indent=None if args.json else 2))
        return 0

    if args.agent_command == "route":
        plan = agent.route(args.text, today=today, overrides=overrides)
        if args.json:
            print(json.dumps(plan.to_dict(), ensure_ascii=False))
        else:
            _print_plan(plan)
        return 0

    result = agent.handle(
        args.text,
        execute=args.execute,
        today=today,
        overrides=overrides,
        log_execution=True,
    )
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
    else:
        _print_result(result)
    return 2 if result.status == "error" else 0

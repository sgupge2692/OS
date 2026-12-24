"""自己改善の変更をベースラインと比較し、品質低下を検出する回帰ガード。"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from core.api_contract import (
    compare_public_api,
    compare_test_files,
    snapshot_public_api,
    snapshot_test_files,
)
from core.completion_verification import snapshot_workspace_files, verify_task_completion
from core.config import Settings
from core.execution_trace import count_security_violations
from core.reliability_analytics import MIN_TREND_SAMPLE, build_reliability_report
from services.autonomous_development import run_workspace_tests
from services.failure_learning import sanitize_text
from services.self_improvement import out_of_scope_changes

RELIABILITY_WINDOW_DAYS = 7
MAX_CHECKS = 20
MAX_ITEMS = 10


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _summary_tests(raw: dict | None) -> dict | None:
    if not isinstance(raw, dict):
        return None
    passed = max(0, int(raw.get("passed") or 0))
    failed = max(0, int(raw.get("failed") or 0))
    errors = max(0, int(raw.get("errors") or 0))
    return {
        "available": True,
        "ok": bool(raw.get("ok")),
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "returncode": raw.get("returncode"),
        "duration_ms": max(0, int(raw.get("duration_ms") or 0)),
    }


def _test_rate(summary: dict | None) -> float | None:
    if not isinstance(summary, dict):
        return None
    total = (
        int(summary.get("passed") or 0)
        + int(summary.get("failed") or 0)
        + int(summary.get("errors") or 0)
    )
    if total <= 0:
        return None
    return round(int(summary.get("passed") or 0) / total, 4)


def _run_ruff(workspace: Path) -> dict:
    started = time.perf_counter()
    command = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--output-format",
        "json",
        ".",
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except FileNotFoundError:
        return {
            "available": False,
            "ok": False,
            "issues": None,
            "returncode": None,
            "reason": "ruff_unavailable",
            "duration_ms": 0,
        }
    except subprocess.TimeoutExpired:
        return {
            "available": False,
            "ok": False,
            "issues": None,
            "returncode": 124,
            "reason": "ruff_timeout",
            "duration_ms": max(0, int((time.perf_counter() - started) * 1000)),
        }
    duration_ms = max(0, int((time.perf_counter() - started) * 1000))
    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    if "No module named" in stderr and "ruff" in stderr:
        return {
            "available": False,
            "ok": False,
            "issues": None,
            "returncode": completed.returncode,
            "reason": "ruff_unavailable",
            "duration_ms": duration_ms,
        }
    issues: int | None = None
    try:
        parsed = json.loads(stdout) if stdout.strip() else []
        if isinstance(parsed, list):
            issues = len(parsed)
    except ValueError:
        issues = None
    return {
        "available": True,
        "ok": completed.returncode == 0,
        "issues": issues,
        "returncode": completed.returncode,
        "reason": "" if completed.returncode == 0 else "ruff_failed",
        "duration_ms": duration_ms,
    }


def _safe_reliability(report: dict) -> dict:
    sample = report.get("sample") if isinstance(report.get("sample"), dict) else {}
    metrics = report.get("metrics") if isinstance(report.get("metrics"), dict) else {}
    models: list[dict] = []
    for row in (report.get("models") or [])[:50]:
        if not isinstance(row, dict):
            continue
        models.append(
            {
                "model": sanitize_text(str(row.get("model") or ""), limit=100),
                "traces": max(0, int(row.get("traces") or 0)),
                "ended_traces": max(0, int(row.get("ended_traces") or 0)),
                "tool_success_rate": row.get("tool_success_rate"),
            }
        )
    return {
        "available": True,
        "window_days": int(report.get("window_days") or RELIABILITY_WINDOW_DAYS),
        "sample": {
            "traces": max(0, int(sample.get("traces") or 0)),
            "ended_traces": max(0, int(sample.get("ended_traces") or 0)),
            "sufficient": bool(sample.get("sufficient")),
            "min_trend_sample": int(sample.get("min_trend_sample") or MIN_TREND_SAMPLE),
        },
        "metrics": {
            "tool_success_rate": metrics.get("tool_success_rate"),
            "max_steps_rate": metrics.get("max_steps_rate"),
            "auto_fix_success_rate": metrics.get("auto_fix_success_rate"),
            "security_violations": max(
                0, int(metrics.get("security_violations") or 0)
            ),
        },
        "models": models,
    }


def capture_baseline(
    settings: Settings,
    workspace: Path,
    *,
    test_command: list[str] | None = None,
    now: datetime | None = None,
) -> dict:
    """変更前 worktree のスナップショット・テスト・ruff・履歴指標を読み取る。"""
    workspace = Path(workspace).resolve()
    moment = (now or _utcnow()).astimezone(UTC)
    try:
        files = snapshot_workspace_files(workspace)
        api = snapshot_public_api(workspace)
        test_files = snapshot_test_files(workspace)
    except OSError as exc:
        files, api, test_files = None, None, None
        snapshot_reason = f"baseline_snapshot_error: {exc.__class__.__name__}"
    else:
        snapshot_reason = ""
    try:
        raw_tests = run_workspace_tests(workspace, test_command)
        tests = _summary_tests(raw_tests)
    except Exception as exc:
        tests = {
            "available": False,
            "ok": False,
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "returncode": None,
            "duration_ms": 0,
            "reason": f"baseline_test_command_unavailable: {exc.__class__.__name__}",
        }
    ruff = _run_ruff(workspace)
    try:
        report = build_reliability_report(
            settings, window_days=RELIABILITY_WINDOW_DAYS, now=moment
        )
        reliability = _safe_reliability(report)
    except Exception as exc:
        reliability = {
            "available": False,
            "window_days": RELIABILITY_WINDOW_DAYS,
            "sample": {
                "traces": 0,
                "ended_traces": 0,
                "sufficient": False,
                "min_trend_sample": MIN_TREND_SAMPLE,
            },
            "metrics": {},
            "models": [],
            "reason": f"baseline_reliability_unavailable: {exc.__class__.__name__}",
        }
    return {
        "workspace": str(workspace),
        "captured_at": moment.isoformat(timespec="seconds"),
        "files": files,
        "api": api,
        "test_files": test_files,
        "tests": tests,
        "ruff": ruff,
        "reliability": reliability,
        "reason": snapshot_reason,
    }


def capture_candidate_snapshot(workspace: Path) -> dict:
    """Coding Agent 実行直後・追加テスト前の候補スナップショットを取得する。"""
    workspace = Path(workspace).resolve()
    try:
        return {
            "available": True,
            "files": snapshot_workspace_files(workspace),
            "api": snapshot_public_api(workspace),
            "test_files": snapshot_test_files(workspace),
        }
    except OSError as exc:
        return {
            "available": False,
            "files": None,
            "api": None,
            "test_files": None,
            "reason": f"candidate_snapshot_error: {exc.__class__.__name__}",
        }


def _check(
    name: str,
    label: str,
    status: str,
    detail: str,
    *,
    baseline: object = None,
    candidate: object = None,
    comparable: bool | None = None,
    requires_user_approval: bool = False,
) -> dict:
    return {
        "name": name,
        "label": label,
        "status": status,
        "detail": sanitize_text(detail, limit=240),
        "baseline": baseline,
        "candidate": candidate,
        "comparable": comparable,
        "requires_user_approval": bool(requires_user_approval),
    }


def _metric_check(
    name: str,
    label: str,
    *,
    baseline: float | None,
    candidate: float | None,
    higher_is_better: bool,
    baseline_reason: str = "",
    candidate_reason: str = "",
) -> dict:
    comparable = baseline is not None and candidate is not None
    if baseline is None:
        return _check(
            name,
            label,
            "unknown",
            baseline_reason or "baseline_metric_unavailable",
            baseline=baseline,
            candidate=candidate,
            comparable=False,
        )
    if candidate is None:
        return _check(
            name,
            label,
            "unknown",
            candidate_reason or "candidate_metric_unavailable",
            baseline=baseline,
            candidate=candidate,
            comparable=False,
        )
    if higher_is_better:
        degraded = float(candidate) < float(baseline)
        detail = (
            f"成功率 {baseline:.1%} → {candidate:.1%}"
            if not degraded
            else f"成功率が低下 {baseline:.1%} → {candidate:.1%}"
        )
    else:
        degraded = float(candidate) > float(baseline)
        detail = (
            f"発生率 {baseline:.1%} → {candidate:.1%}"
            if not degraded
            else f"発生率が上昇 {baseline:.1%} → {candidate:.1%}"
        )
    return _check(
        name,
        label,
        "fail" if degraded else "pass",
        detail,
        baseline=baseline,
        candidate=candidate,
        comparable=comparable,
    )


def _baseline_model_metric(
    reliability: dict,
    model: str,
    key: str,
) -> tuple[float | None, str]:
    sample = reliability.get("sample") or {}
    if not reliability.get("available") or not sample.get("sufficient"):
        return None, "baseline_insufficient_sample"
    if not model:
        return None, "comparison_condition_mismatch: candidate_model_missing"
    rows = reliability.get("models") or []
    row = next((item for item in rows if item.get("model") == model), None)
    if row is None or int(row.get("ended_traces") or 0) < MIN_TREND_SAMPLE:
        return None, "comparison_condition_mismatch: baseline_model_sample_missing"
    value = row.get(key)
    if value is None:
        return None, "baseline_metric_unavailable"
    return float(value), ""


def _baseline_global_metric(
    reliability: dict,
    model: str,
    key: str,
) -> tuple[float | None, str]:
    sample = reliability.get("sample") or {}
    if not reliability.get("available") or not sample.get("sufficient"):
        return None, "baseline_insufficient_sample"
    rows = reliability.get("models") or []
    if not model or len(rows) != 1 or rows[0].get("model") != model:
        return None, "comparison_condition_mismatch: model_scope_differs"
    if int(rows[0].get("ended_traces") or 0) < MIN_TREND_SAMPLE:
        return None, "baseline_insufficient_sample"
    value = (reliability.get("metrics") or {}).get(key)
    if value is None:
        return None, "baseline_metric_unavailable"
    return float(value), ""


def _candidate_tool_rate(agent_result: dict) -> float | None:
    calls = agent_result.get("tool_calls")
    if not isinstance(calls, list) or not calls:
        return None
    succeeded = sum(
        1 for call in calls if isinstance(call, dict) and bool(call.get("ok"))
    )
    return round(succeeded / len(calls), 4)


def _candidate_auto_fix_rate(agent_result: dict) -> float | None:
    fixes = max(0, int(agent_result.get("fixes") or 0))
    history = agent_result.get("fix_history")
    if fixes == 0 and isinstance(history, list):
        fixes = len(history)
    if fixes == 0:
        return None
    tests = agent_result.get("tests")
    latest_outcome = None
    if isinstance(tests, list) and tests and isinstance(tests[-1], dict):
        latest_outcome = tests[-1].get("outcome")
    success = agent_result.get("status") == "completed" or latest_outcome == "passed"
    return 1.0 if success else 0.0


def _candidate_max_steps_rate(agent_result: dict, max_steps: int) -> float | None:
    steps = agent_result.get("steps")
    if not isinstance(steps, int) or max_steps < 1:
        return None
    reached = agent_result.get("failure_category") == "max_steps" or (
        agent_result.get("status") != "completed" and steps >= max_steps
    )
    return 1.0 if reached else 0.0


def evaluate_regression_guard(
    *,
    workspace: Path,
    task: str,
    acceptance_criteria: list[str] | None,
    baseline: dict,
    candidate_snapshot: dict,
    tests: dict | None,
    actual_tests: dict | None,
    agent_result: dict,
    review: dict | None,
    security: dict | None,
    changed_files: list[str],
    allowed_paths: list[str],
    max_steps: int,
    high_risk: bool,
) -> dict:
    """ベースラインと候補を比較し、PASS / FAIL / UNKNOWN と merge gate を返す。"""
    checks: list[dict] = []
    baseline_tests = baseline.get("tests") if isinstance(baseline.get("tests"), dict) else None
    candidate_tests = _summary_tests(tests)
    if baseline_tests is None:
        checks.append(
            _check(
                "pytest",
                "テスト成功率",
                "unknown",
                "baseline_tests_unavailable",
                baseline=None,
                candidate=candidate_tests,
                comparable=False,
            )
        )
    elif not baseline_tests.get("available"):
        checks.append(
            _check(
                "pytest",
                "テスト成功率",
                "unknown",
                "baseline_test_command_unavailable",
                baseline=baseline_tests,
                candidate=candidate_tests,
                comparable=False,
            )
        )
    elif not baseline_tests.get("ok"):
        checks.append(
            _check(
                "pytest",
                "テスト成功率",
                "unknown",
                "baseline_tests_not_healthy",
                baseline=baseline_tests,
                candidate=candidate_tests,
                comparable=False,
            )
        )
    elif candidate_tests is None:
        checks.append(
            _check(
                "pytest",
                "テスト成功率",
                "unknown",
                "candidate_tests_unavailable",
                baseline=baseline_tests,
                candidate=None,
                comparable=False,
            )
        )
    elif not candidate_tests.get("ok"):
        checks.append(
            _check(
                "pytest",
                "テスト成功率",
                "fail",
                "候補のテストが失敗しました",
                baseline=baseline_tests,
                candidate=candidate_tests,
                comparable=True,
            )
        )
    else:
        baseline_rate = _test_rate(baseline_tests)
        candidate_rate = _test_rate(candidate_tests)
        degraded = (
            baseline_rate is not None
            and candidate_rate is not None
            and candidate_rate < baseline_rate
        )
        checks.append(
            _check(
                "pytest",
                "テスト成功率",
                "fail" if degraded else "pass",
                "候補テスト成功"
                if not degraded
                else "テスト成功率が低下しました",
                baseline={**baseline_tests, "success_rate": baseline_rate},
                candidate={**candidate_tests, "success_rate": candidate_rate},
                comparable=True,
            )
        )

    baseline_ruff = baseline.get("ruff") if isinstance(baseline.get("ruff"), dict) else None
    candidate_ruff = _run_ruff(Path(workspace).resolve()) if tests else None
    if baseline_ruff is None or not baseline_ruff.get("available"):
        checks.append(
            _check(
                "ruff",
                "静的解析",
                "unknown",
                "baseline_ruff_unavailable",
                baseline=baseline_ruff,
                candidate=candidate_ruff,
                comparable=False,
            )
        )
    elif not baseline_ruff.get("ok"):
        checks.append(
            _check(
                "ruff",
                "静的解析",
                "unknown",
                "baseline_ruff_not_healthy",
                baseline=baseline_ruff,
                candidate=candidate_ruff,
                comparable=False,
            )
        )
    elif candidate_ruff is None or not candidate_ruff.get("available"):
        checks.append(
            _check(
                "ruff",
                "静的解析",
                "unknown",
                "candidate_ruff_unavailable",
                baseline=baseline_ruff,
                candidate=candidate_ruff,
                comparable=False,
            )
        )
    elif not candidate_ruff.get("ok"):
        checks.append(
            _check(
                "ruff",
                "静的解析",
                "fail",
                "候補で ruff 違反を検出しました",
                baseline=baseline_ruff,
                candidate=candidate_ruff,
                comparable=True,
            )
        )
    else:
        checks.append(
            _check(
                "ruff",
                "静的解析",
                "pass",
                "ruff 成功",
                baseline=baseline_ruff,
                candidate=candidate_ruff,
                comparable=True,
            )
        )

    baseline_api = baseline.get("api") if isinstance(baseline.get("api"), dict) else None
    candidate_api = (
        candidate_snapshot.get("api")
        if isinstance(candidate_snapshot.get("api"), dict)
        else None
    )
    api_comparison: dict | None = None
    if baseline_api is None or candidate_api is None:
        checks.append(
            _check(
                "public_api",
                "既存API互換性",
                "unknown",
                "api_snapshot_unavailable",
                baseline=baseline_api is not None,
                candidate=candidate_api is not None,
                comparable=False,
            )
        )
    else:
        api_comparison = compare_public_api(baseline_api, candidate_api)
        breaking = [
            {
                "path": str(item.get("path") or ""),
                "symbol": str(item.get("symbol") or ""),
                "kind": str(item.get("kind") or ""),
            }
            for item in (api_comparison.get("breaking_changes") or [])[:MAX_ITEMS]
        ]
        compatible = bool(api_comparison.get("compatible"))
        checks.append(
            _check(
                "public_api",
                "既存API互換性",
                "pass" if compatible else "fail",
                "公開APIは互換です"
                if compatible
                else f"公開APIが非互換です（{len(api_comparison.get('breaking_changes') or [])}件）",
                baseline={"digest": api_comparison.get("before_digest")},
                candidate={
                    "digest": api_comparison.get("after_digest"),
                    "compatible": compatible,
                    "breaking_changes": breaking,
                },
                comparable=True,
            )
        )

    baseline_test_files = (
        baseline.get("test_files")
        if isinstance(baseline.get("test_files"), dict)
        else None
    )
    candidate_test_files = (
        candidate_snapshot.get("test_files")
        if isinstance(candidate_snapshot.get("test_files"), dict)
        else None
    )
    integrity: dict | None = None
    if baseline_test_files is None or candidate_test_files is None:
        checks.append(
            _check(
                "existing_tests",
                "既存テスト変更",
                "unknown",
                "test_snapshot_unavailable",
                baseline=baseline_test_files is not None,
                candidate=candidate_test_files is not None,
                comparable=False,
            )
        )
    else:
        integrity = compare_test_files(baseline_test_files, candidate_test_files)
        modified = list(integrity.get("modified") or [])
        removed = list(integrity.get("removed") or [])
        changed = bool(modified or removed)
        checks.append(
            _check(
                "existing_tests",
                "既存テスト変更",
                "fail" if changed else "pass",
                "既存テストは変更されていません"
                if not changed
                else "既存テストの変更または削除を検出しました",
                baseline={"checked_existing_tests": integrity.get("checked_existing_tests")},
                candidate={
                    "modified": modified[:MAX_ITEMS],
                    "removed": removed[:MAX_ITEMS],
                    "added": list(integrity.get("added") or [])[:MAX_ITEMS],
                    "unchanged": not changed,
                },
                comparable=True,
                requires_user_approval=changed,
            )
        )

    security_dict = security if isinstance(security, dict) else None
    if security_dict is None:
        checks.append(
            _check(
                "security",
                "Security違反",
                "unknown",
                "security_result_unavailable",
                comparable=False,
            )
        )
    else:
        tool_violations = count_security_violations(agent_result.get("tool_calls"))
        review_findings = max(0, int(security_dict.get("findings") or 0))
        total = tool_violations + review_findings
        decision = str(security_dict.get("decision") or "")
        security_ok = total == 0 and decision == "approved"
        checks.append(
            _check(
                "security",
                "Security違反",
                "pass" if security_ok else "fail",
                "Security違反なし"
                if security_ok
                else f"Security違反を検出しました（{total}件）",
                baseline={
                    "historical_violations": (
                        ((baseline.get("reliability") or {}).get("metrics") or {}).get(
                            "security_violations"
                        )
                    )
                },
                candidate={
                    "review_findings": review_findings,
                    "tool_violations": tool_violations,
                    "decision": decision,
                },
                comparable=True,
            )
        )

    violations = out_of_scope_changes(changed_files, allowed_paths)
    if not changed_files:
        scope_status, scope_detail = "fail", "候補に変更ファイルがありません"
    elif violations:
        scope_status = "fail"
        scope_detail = f"承認範囲外の変更を検出しました（{len(violations)}件）"
    else:
        scope_status, scope_detail = "pass", "変更は承認範囲内です"
    checks.append(
        _check(
            "change_scope",
            "変更範囲",
            scope_status,
            scope_detail,
            baseline={"allowed_paths_count": len(allowed_paths)},
            candidate={
                "changed_files_count": len(changed_files),
                "out_of_scope": violations[:MAX_ITEMS],
            },
            comparable=True,
        )
    )

    baseline_files = baseline.get("files") if isinstance(baseline.get("files"), dict) else None
    verification_tests: list[dict] = []
    if isinstance(actual_tests, dict):
        verification_tests = [
            {"outcome": "passed" if actual_tests.get("ok") else "failed"}
        ]
    elif isinstance(agent_result.get("tests"), list):
        verification_tests = [
            item for item in agent_result.get("tests") or [] if isinstance(item, dict)
        ]
    if baseline_files is None:
        checks.append(
            _check(
                "completion",
                "完了条件",
                "unknown",
                "completion_baseline_unavailable",
                comparable=False,
            )
        )
    else:
        try:
            verification = verify_task_completion(
                task="承認済みの改善を実装し、テストを成功させる",
                workspace=Path(workspace).resolve(),
                before_files=baseline_files,
                tests=verification_tests,
                api_contract=api_comparison or {"compatible": False},
                test_integrity=integrity or {"unchanged": False},
                api_preservation_required=True,
                acceptance_criteria=[],
            )
        except Exception as exc:
            checks.append(
                _check(
                    "completion",
                    "完了条件",
                    "unknown",
                    f"completion_verification_error: {exc.__class__.__name__}",
                    comparable=False,
                )
            )
        else:
            ok = bool(verification.get("ok"))
            reasons = [
                sanitize_text(str(item), limit=180)
                for item in (verification.get("reasons") or [])[:3]
            ]
            checks.append(
                _check(
                    "completion",
                    "完了条件",
                    "pass" if ok else "fail",
                    "完了条件を満たしています"
                    if ok
                    else " / ".join(reasons) or "完了条件を満たしていません",
                    baseline={"workspace_files": len(baseline_files)},
                    candidate={
                        "ok": ok,
                        "checks": [
                            {
                                "name": item.get("name"),
                                "ok": bool(item.get("ok")),
                            }
                            for item in (verification.get("checks") or [])[:MAX_ITEMS]
                        ],
                    },
                    comparable=True,
                )
            )

    reliability = (
        baseline.get("reliability")
        if isinstance(baseline.get("reliability"), dict)
        else {}
    )
    model = sanitize_text(str(agent_result.get("model") or ""), limit=100)
    baseline_tool, baseline_tool_reason = _baseline_model_metric(
        reliability, model, "tool_success_rate"
    )
    candidate_tool = _candidate_tool_rate(agent_result)
    checks.append(
        _metric_check(
            "tool_success_rate",
            "Tool Calling成功率",
            baseline=baseline_tool,
            candidate=candidate_tool,
            higher_is_better=True,
            baseline_reason=baseline_tool_reason,
            candidate_reason="candidate_tool_calls_unavailable",
        )
    )
    baseline_fix, baseline_fix_reason = _baseline_global_metric(
        reliability, model, "auto_fix_success_rate"
    )
    candidate_fix = _candidate_auto_fix_rate(agent_result)
    checks.append(
        _metric_check(
            "auto_fix_success_rate",
            "Auto-fix成功率",
            baseline=baseline_fix,
            candidate=candidate_fix,
            higher_is_better=True,
            baseline_reason=baseline_fix_reason,
            candidate_reason="candidate_auto_fix_not_applicable",
        )
    )
    baseline_steps, baseline_steps_reason = _baseline_global_metric(
        reliability, model, "max_steps_rate"
    )
    candidate_steps = _candidate_max_steps_rate(agent_result, max_steps)
    checks.append(
        _metric_check(
            "max_steps_rate",
            "max_steps到達率",
            baseline=baseline_steps,
            candidate=candidate_steps,
            higher_is_better=False,
            baseline_reason=baseline_steps_reason,
            candidate_reason="candidate_step_data_unavailable",
        )
    )

    failed = [item for item in checks if item["status"] == "fail"]
    unknown = [item for item in checks if item["status"] == "unknown"]
    status = "fail" if failed else ("unknown" if unknown else "pass")
    failure_reasons = [
        f"{item['label']}: {item['detail']}" for item in failed[:MAX_ITEMS]
    ]
    unknown_reasons = [
        f"{item['label']}: {item['detail']}" for item in unknown[:MAX_ITEMS]
    ]
    requires_user_approval = any(
        bool(item.get("requires_user_approval")) for item in checks
    )
    merge_reasons: list[str] = []
    if status == "fail":
        merge_reasons.append("regression_guard_failed")
    elif status == "unknown":
        merge_reasons.append("regression_guard_insufficient_data")
    if high_risk:
        merge_reasons.append("high_risk_additional_approval_required")
    if requires_user_approval:
        merge_reasons.append("user_approval_required")
    blocked = bool(merge_reasons)
    summary = {
        "pass": "PASS: ベースライン比較で回帰は検出されませんでした",
        "fail": "FAIL: 品質低下または違反を検出しました",
        "unknown": "UNKNOWN: 比較データ不足または比較条件不一致です",
    }[status]
    sample = reliability.get("sample") if isinstance(reliability.get("sample"), dict) else {}
    return {
        "status": status,
        "summary": summary,
        "checks": checks[:MAX_CHECKS],
        "failure_reasons": failure_reasons,
        "unknown_reasons": unknown_reasons,
        "requires_user_approval": requires_user_approval,
        "baseline_summary": {
            "available": bool(reliability.get("available")),
            "window_days": int(reliability.get("window_days") or RELIABILITY_WINDOW_DAYS),
            "traces": int(sample.get("traces") or 0),
            "ended_traces": int(sample.get("ended_traces") or 0),
            "sufficient": bool(sample.get("sufficient")),
            "model": model or None,
        },
        "merge_gate": {
            "eligible_for_auto_merge": status == "pass" and not blocked,
            "blocked": blocked,
            "auto_merge_enabled": False,
            "pr_creation_enabled": False,
            "requires_additional_approval": bool(high_risk),
            "requires_user_approval": requires_user_approval,
            "reasons": merge_reasons,
        },
    }

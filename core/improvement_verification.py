"""改善前後の Benchmark レポートを条件一致時のみ比較する読み取り専用モジュール。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

IMPROVEMENT_RESULTS_LOG_NAME = "improvement_verifications.jsonl"


class ImprovementVerificationError(ValueError):
    """Benchmark レポートを読み込めない場合のエラー。"""


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    return None


def _first_number(*values: Any) -> float | int | None:
    for value in values:
        number = _number(value)
        if number is not None:
            return number
    return None


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _load_report(value: dict | str | Path) -> dict:
    if isinstance(value, dict):
        return value
    path = Path(value)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ImprovementVerificationError(
            f"Benchmark レポートを読み込めません: {path.name}"
        ) from exc
    if not isinstance(raw, dict):
        raise ImprovementVerificationError("Benchmark レポートが JSON object ではありません")
    return raw


def _case_ids(report: dict) -> list[str]:
    cases = report.get("cases")
    if isinstance(cases, list):
        return sorted(
            str(item.get("id"))
            for item in cases
            if isinstance(item, dict) and item.get("id") is not None
        )
    conditions = _dict(report.get("conditions"))
    order = conditions.get("execution_order")
    if isinstance(order, list):
        return sorted(str(item) for item in order)
    return []


def extract_conditions(report: dict) -> dict:
    conditions = _dict(report.get("conditions"))
    summary = _dict(report.get("summary"))
    model_details = _dict(conditions.get("model_details"))
    context_length = _first_number(
        model_details.get("context_length"),
        conditions.get("context_length"),
        report.get("model_context_length"),
        report.get("context_length"),
        summary.get("model_context_length"),
    )
    execution_conditions = {
        "suite": report.get("suite") or conditions.get("suite"),
        "max_steps": conditions.get("max_steps", report.get("max_steps")),
        "max_fixes": conditions.get("max_fixes", report.get("max_fixes")),
        "timeout_sec": conditions.get("timeout_sec", report.get("timeout_sec")),
        "isolated_workspaces": conditions.get(
            "isolated_workspaces", report.get("isolated_workspaces")
        ),
        "verification": conditions.get("verification", report.get("verification")),
        "dependency_profile": conditions.get(
            "dependency_profile", report.get("dependency_profile")
        ),
        "case_ids": _case_ids(report),
    }
    return {
        "benchmark_version": report.get("benchmark_version")
        or conditions.get("benchmark_version"),
        "model": report.get("model") or conditions.get("model"),
        "tool_prompt_profile": report.get("tool_prompt_profile")
        or conditions.get("tool_prompt_profile")
        or summary.get("tool_prompt_profile"),
        "context_length": context_length,
        "execution_conditions": execution_conditions,
    }


def _case_metric_sum(cases: list[dict], *keys: str) -> float | int | None:
    total: float | int | None = None
    for case in cases:
        if not isinstance(case, dict):
            continue
        metrics = _dict(case.get("metrics"))
        value = _first_number(*(metrics.get(key) for key in keys), *(case.get(key) for key in keys))
        if value is not None:
            total = value if total is None else total + value
    return total


def extract_metrics(report: dict) -> dict:
    summary = _dict(report.get("summary"))
    cases = [item for item in report.get("cases") or [] if isinstance(item, dict)]
    token_usage = _dict(summary.get("token_usage"))
    test_success_rate = _first_number(summary.get("test_success_rate"))
    if test_success_rate is None and cases:
        passed = _case_metric_sum(cases, "tests_passed") or 0
        failed = _case_metric_sum(cases, "tests_failed") or 0
        errors = _case_metric_sum(cases, "tests_errors") or 0
        total = passed + failed + errors
        if total:
            test_success_rate = round(passed / total, 4)
    task_success_rate = _first_number(summary.get("task_success_rate"))
    if task_success_rate is None and cases:
        successes = sum(1 for case in cases if case.get("task_success") is True)
        task_success_rate = round(successes / len(cases), 4)
    total_tokens = _first_number(
        summary.get("total_tokens"),
        token_usage.get("total"),
        _case_metric_sum(cases, "tokens_total", "total_tokens"),
    )
    security_violations = _first_number(
        summary.get("security_violations"),
        _case_metric_sum(cases, "security_violations"),
    )
    average_execution_time_ms = _first_number(
        summary.get("average_execution_time_ms")
    )
    if average_execution_time_ms is None and cases:
        values = [
            _number(_dict(case.get("metrics")).get("execution_time_ms"))
            for case in cases
        ]
        values = [value for value in values if value is not None]
        if values:
            average_execution_time_ms = round(sum(values) / len(values), 2)
    total_execution_time_ms = _first_number(
        summary.get("total_execution_time_ms"),
        _case_metric_sum(cases, "execution_time_ms"),
    )
    return {
        "test_success_rate": test_success_rate,
        "task_success_rate": task_success_rate,
        "security_violations": security_violations,
        "total_tokens": total_tokens,
        "average_execution_time_ms": average_execution_time_ms,
        "total_execution_time_ms": total_execution_time_ms,
    }


def _compare_conditions(pre: dict, post: dict) -> tuple[dict, list[dict]]:
    result: dict[str, dict] = {}
    mismatches: list[dict] = []
    for field in (
        "benchmark_version",
        "model",
        "tool_prompt_profile",
        "context_length",
        "execution_conditions",
    ):
        left = pre.get(field)
        right = post.get(field)
        match = left == right
        result[field] = {"pre": left, "post": right, "match": match}
        if not match:
            mismatches.append({"field": field, "pre": left, "post": right})
    return result, mismatches


def _delta(pre: dict, post: dict, key: str) -> float | int | None:
    left = _number(pre.get(key))
    right = _number(post.get(key))
    if left is None or right is None:
        return None
    value = right - left
    if isinstance(value, float):
        return round(value, 4)
    return value


def _judge(pre: dict, post: dict) -> tuple[str, bool, str]:
    if pre.get("test_success_rate") is None or post.get("test_success_rate") is None:
        return "unknown", False, "テスト成功率の指標が不足しているため効果不明"
    test_delta = float(post["test_success_rate"]) - float(pre["test_success_rate"])
    test_delta = round(test_delta, 4)
    pre_security = _number(pre.get("security_violations"))
    post_security = _number(post.get("security_violations"))
    security_delta = None
    if pre_security is not None and post_security is not None:
        security_delta = post_security - pre_security
    if security_delta is not None and security_delta > 0:
        return "regressed", True, "Security違反が増加したため悪化と判定"
    if test_delta > 0:
        return "improved", True, "テスト成功率が改善した"
    if test_delta < 0:
        return "regressed", True, "テスト成功率が低下した"
    if security_delta is not None and security_delta < 0:
        return "improved", True, "Security違反が減少した"
    return "no_change", True, "テスト成功率・Securityに変化なし"


def compare_benchmark_reports(
    pre_report: dict,
    post_report: dict,
    *,
    improvement_id: str = "",
    title: str = "",
    generated_at: str | None = None,
) -> dict:
    """2 つの Benchmark レポートを比較し、条件不一致時は効果不明を返す。"""
    pre_conditions = extract_conditions(pre_report)
    post_conditions = extract_conditions(post_report)
    condition_table, mismatches = _compare_conditions(pre_conditions, post_conditions)
    pre_metrics = extract_metrics(pre_report)
    post_metrics = extract_metrics(post_report)
    conditions_match = not mismatches
    metric_keys = (
        "test_success_rate",
        "task_success_rate",
        "security_violations",
        "total_tokens",
        "average_execution_time_ms",
        "total_execution_time_ms",
    )
    if conditions_match:
        delta = {key: _delta(pre_metrics, post_metrics, key) for key in metric_keys}
        effect, confirmed, summary = _judge(pre_metrics, post_metrics)
    else:
        delta = {key: None for key in metric_keys}
        effect, confirmed = "unknown", False
        summary = "実行条件が一致しないため直接比較できない（効果不明）"
    return {
        "generated_at": generated_at
        or datetime.now(UTC).isoformat(timespec="seconds"),
        "improvement_id": improvement_id,
        "title": title,
        "read_only": True,
        "conditions_match": conditions_match,
        "conditions": condition_table,
        "mismatches": mismatches,
        "pre": pre_metrics,
        "post": post_metrics,
        "delta": delta,
        "effect": effect,
        "confirmed": confirmed,
        "summary": summary,
        "external_side_effects": False,
        "github_creation_enabled": False,
    }


def verify_improvement(
    pre_report: dict | str | Path,
    post_report: dict | str | Path,
    *,
    improvement_id: str = "",
    title: str = "",
    results_file: Path | None = None,
    now: datetime | None = None,
) -> dict:
    """レポートを比較し、必要時のみ結果をローカル JSONL へ追記する。"""
    pre = _load_report(pre_report)
    post = _load_report(post_report)
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    result = compare_benchmark_reports(
        pre,
        post,
        improvement_id=improvement_id,
        title=title,
        generated_at=moment.isoformat(timespec="seconds"),
    )
    result["saved"] = False
    if results_file is not None:
        record = {
            "generated_at": result["generated_at"],
            "improvement_id": result["improvement_id"],
            "title": result["title"],
            "effect": result["effect"],
            "conditions_match": result["conditions_match"],
            "benchmark_version": result["conditions"]["benchmark_version"]["post"],
            "summary": result["summary"],
            "pre": result["pre"],
            "post": result["post"],
            "delta": result["delta"],
            "mismatches": result["mismatches"],
        }
        try:
            results_file.parent.mkdir(parents=True, exist_ok=True)
            with results_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:
            raise ImprovementVerificationError(
                f"改善検証結果を保存できません: {results_file.name}"
            ) from exc
        result["saved"] = True
    return result

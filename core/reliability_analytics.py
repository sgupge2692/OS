"""Execution Trace と失敗学習ログから Agent 信頼性を集計する読み取り専用モジュール。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import Settings
from core.execution_trace import (
    AUTO_FIX_ATTEMPTED,
    COMPLETION_VERIFIED,
    FILE_CHANGED,
    STEP_LIMIT_REACHED,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_STARTED,
    TEST_COMPLETED,
    TOOL_CALLED,
    TOOL_COMPLETED,
    TRACE_LOG_NAME,
    classify_tool_error,
    normalize_event,
)
from services.failure_learning import (
    FAILURE_CATEGORIES,
    FailureLearningError,
    load_failure_records,
)

RELIABILITY_WINDOWS = (7, 30)
MIN_TREND_SAMPLE = 5
FAILURE_LOG_NAME = "failure_learning.jsonl"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _number(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def _trace_log_path(settings: Settings) -> Path:
    return settings.data_root / "logs" / TRACE_LOG_NAME


def _failure_log_path(settings: Settings) -> Path:
    return settings.data_root / "logs" / FAILURE_LOG_NAME


def load_trace_records(settings: Settings) -> list[dict]:
    """全実行トレースを trace_id 単位に集約して返す。存在しないファイルは作らない。"""
    path = _trace_log_path(settings)
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    grouped: dict[str, list[dict]] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        entry = normalize_event(raw)
        if entry is None:
            continue
        grouped.setdefault(entry["trace_id"], []).append(entry)
    return [
        _summarize_trace(trace_id, events)
        for trace_id, events in grouped.items()
    ]


def _summarize_trace(trace_id: str, events: list[dict]) -> dict:
    ordered = sorted(
        events,
        key=lambda item: (item.get("timestamp") or "", item.get("seq") or 0),
    )
    start = next((item for item in ordered if item["event"] == TASK_STARTED), None)
    end = next(
        (
            item
            for item in reversed(ordered)
            if item["event"] in (TASK_COMPLETED, TASK_FAILED)
        ),
        None,
    )
    start_data = (start or {}).get("data") or {}
    end_data = (end or {}).get("data") or {}
    tool_counts: dict[str, int] = {}
    tool_calls_total = 0
    tool_calls_succeeded = 0
    tool_calls_failed = 0
    unknown_tool_calls = 0
    security_violations = 0
    error_codes: list[str] = []
    tool_error_categories: dict[str, int] = {}
    files_changed: list[str] = []
    test_events: list[dict] = []
    fix_attempts = 0
    completion_checks = 0
    completion_failures = 0
    api_compatible_failures = 0
    test_integrity_failures = 0
    step_limit_reached = False
    tool_calls: list[dict] = []
    for item in ordered:
        event = item["event"]
        data = item.get("data") or {}
        if event == TOOL_CALLED:
            tool_calls_total += 1
            tool = str(data.get("tool") or "")
            tool_counts[tool] = tool_counts.get(tool, 0) + 1
            tool_calls.append(
                {
                    "tool": tool,
                    "step": _number(data.get("step")),
                    "auto": bool(data.get("auto")),
                }
            )
        elif event == TOOL_COMPLETED:
            ok = bool(data.get("ok"))
            error_code = str(data.get("error_code") or "")
            if ok:
                tool_calls_succeeded += 1
            else:
                tool_calls_failed += 1
                if error_code == "unknown_tool":
                    unknown_tool_calls += 1
                category = classify_tool_error(error_code)
                tool_error_categories[category] = (
                    tool_error_categories.get(category, 0) + 1
                )
            if error_code and error_code not in error_codes:
                error_codes.append(error_code)
            if data.get("security_violation"):
                security_violations += 1
            if tool_calls:
                tool_calls[-1].update(
                    {
                        "ok": ok,
                        "error_code": error_code,
                        "security_violation": bool(data.get("security_violation")),
                    }
                )
        elif event == FILE_CHANGED:
            changed = str(data.get("path") or "")
            if changed and changed not in files_changed:
                files_changed.append(changed)
        elif event == TEST_COMPLETED:
            test_events.append(
                {
                    "step": _number(data.get("step")),
                    "auto": bool(data.get("auto")),
                    "ok": bool(data.get("ok")),
                    "outcome": str(data.get("outcome") or ""),
                    "returncode": _number(data.get("returncode")),
                    "tests_passed": _number(data.get("tests_passed")),
                    "tests_failed": _number(data.get("tests_failed")),
                }
            )
        elif event == AUTO_FIX_ATTEMPTED:
            fix_attempts += 1
        elif event == STEP_LIMIT_REACHED:
            step_limit_reached = True
        elif event == COMPLETION_VERIFIED:
            completion_checks += 1
            if not data.get("ok"):
                completion_failures += 1
            if data.get("api_compatible") is False:
                api_compatible_failures += 1
            if data.get("tests_unchanged") is False:
                test_integrity_failures += 1
    for code in end_data.get("error_codes") or []:
        if code and code not in error_codes:
            error_codes.append(code)
    if end_data.get("security_violations"):
        security_violations = max(
            security_violations, _number(end_data.get("security_violations"))
        )
    status = (
        str(end_data.get("status") or "")
        if end is not None
        else "in_progress"
    ) or ("in_progress" if end is None else "unknown")
    if tool_calls_total == 0 and (tool_calls_succeeded or tool_calls_failed):
        tool_calls_total = tool_calls_succeeded + tool_calls_failed
    tokens_in = (
        _number(end_data.get("tokens_in"))
        if "tokens_in" in end_data
        else None
    )
    tokens_out = (
        _number(end_data.get("tokens_out"))
        if "tokens_out" in end_data
        else None
    )
    duration_ms = (
        _number(end_data.get("duration_ms"))
        if "duration_ms" in end_data
        else None
    )
    return {
        "trace_id": trace_id,
        "started_at": (start or ordered[0]).get("timestamp") if ordered else "",
        "finished_at": end.get("timestamp") if end is not None else None,
        "_started": _parse_time((start or ordered[0]).get("timestamp") if ordered else ""),
        "ended": end is not None,
        "status": status,
        "model": str(end_data.get("model") or start_data.get("model") or ""),
        "task_type": str(start_data.get("task_type") or ""),
        "duration_ms": duration_ms,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "steps": _number(end_data.get("steps") or start_data.get("max_steps")),
        "max_steps": _number(start_data.get("max_steps")),
        "tool_counts": tool_counts,
        "tool_calls": tool_calls,
        "tool_calls_total": tool_calls_total,
        "tool_calls_succeeded": tool_calls_succeeded,
        "tool_calls_failed": tool_calls_failed,
        "unknown_tool_calls": unknown_tool_calls,
        "security_violations": security_violations,
        "error_codes": error_codes,
        "tool_error_categories": tool_error_categories,
        "files_changed": files_changed,
        "files_changed_count": _number(end_data.get("files_changed_count"))
        or len(files_changed),
        "test_events": test_events,
        "fix_attempts": fix_attempts,
        "completion_checks": completion_checks,
        "completion_failures": completion_failures,
        "api_compatible_failures": api_compatible_failures,
        "test_integrity_failures": test_integrity_failures,
        "step_limit_reached": step_limit_reached,
        "failure_category": end_data.get("failure_category") or None,
        "ended_at": end.get("timestamp") if end is not None else None,
    }


def _load_failures(settings: Settings) -> list[dict]:
    path = _failure_log_path(settings)
    if not path.is_file():
        return []
    try:
        records = load_failure_records(path, limit=1_000_000)
    except FailureLearningError:
        return []
    result: list[dict] = []
    for record in records:
        parsed = dict(record)
        parsed["_moment"] = _parse_time(record.get("timestamp"))
        result.append(parsed)
    return result


def _ratio(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _rate_change(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    return round(current - previous, 4)


def _select_window(
    traces: list[dict], failures: list[dict], start: datetime, end: datetime
) -> tuple[list[dict], list[dict]]:
    selected = [
        trace
        for trace in traces
        if trace.get("_started") is not None and start <= trace["_started"] <= end
    ]
    selected_failures = [
        record
        for record in failures
        if record.get("_moment") is not None and start <= record["_moment"] <= end
    ]
    return selected, selected_failures


def _model_rows(traces: list[dict], failures: list[dict]) -> list[dict]:
    names = sorted(
        {str(trace.get("model") or "unknown") for trace in traces}
        | {str(record.get("model") or "unknown") for record in failures}
    )
    rows: list[dict] = []
    for name in names:
        group = [t for t in traces if str(t.get("model") or "unknown") == name]
        ended = [t for t in group if t.get("ended")]
        successes = sum(1 for t in ended if t.get("status") == "completed")
        tool_total = sum(t.get("tool_calls_total") or 0 for t in group)
        tool_ok = sum(t.get("tool_calls_succeeded") or 0 for t in group)
        durations = [t["duration_ms"] for t in ended if t.get("duration_ms") is not None]
        token_rows = [
            (t.get("tokens_in") or 0) + (t.get("tokens_out") or 0)
            for t in ended
            if t.get("tokens_in") is not None or t.get("tokens_out") is not None
        ]
        model_failures = [
            record for record in failures if str(record.get("model") or "unknown") == name
        ]
        categories: dict[str, int] = {}
        for record in model_failures:
            key = str(record.get("category") or "other")
            categories[key] = categories.get(key, 0) + 1
        rows.append(
            {
                "model": name,
                "traces": len(group),
                "ended_traces": len(ended),
                "successes": successes,
                "failures": max(0, len(ended) - successes),
                "task_success_rate": _ratio(successes, len(ended)),
                "tool_success_rate": _ratio(tool_ok, tool_total),
                "avg_duration_ms": round(sum(durations) / len(durations), 2)
                if durations
                else None,
                "avg_tokens": round(sum(token_rows) / len(token_rows), 2)
                if token_rows
                else None,
                "failure_categories": categories,
            }
        )
    rows.sort(
        key=lambda item: (
            -int(item["traces"]),
            -int(item["failures"]),
            str(item["model"]),
        )
    )
    return rows


def _metrics(traces: list[dict], failures: list[dict]) -> dict:
    ended = [t for t in traces if t.get("ended")]
    successes = sum(1 for t in ended if t.get("status") == "completed")
    tool_total = sum(int(t.get("tool_calls_total") or 0) for t in traces)
    tool_ok = sum(int(t.get("tool_calls_succeeded") or 0) for t in traces)
    unknown_tools = sum(int(t.get("unknown_tool_calls") or 0) for t in traces)
    fix_traces = [t for t in traces if int(t.get("fix_attempts") or 0) > 0]
    fix_successes = 0
    for trace in fix_traces:
        tests = trace.get("test_events") or []
        last_test_passed = bool(tests and tests[-1].get("ok"))
        if trace.get("status") == "completed" or last_test_passed:
            fix_successes += 1
    max_steps_count = sum(1 for t in traces if t.get("step_limit_reached"))
    verification_checks = sum(int(t.get("completion_checks") or 0) for t in traces)
    verification_failures = sum(
        int(t.get("completion_failures") or 0) for t in traces
    )
    durations = [t["duration_ms"] for t in ended if t.get("duration_ms") is not None]
    token_rows = [
        (t.get("tokens_in") or 0) + (t.get("tokens_out") or 0)
        for t in ended
        if t.get("tokens_in") is not None or t.get("tokens_out") is not None
    ]
    trace_denominator = len(ended) or len(traces)
    totals: dict[str, int] = {}
    failure_categories: dict[str, int] = {}
    for record in failures:
        category = str(record.get("category") or "other")
        failure_categories[category] = failure_categories.get(category, 0) + 1
        totals[category] = totals.get(category, 0) + 1
    failure_trace_categories = [t.get("failure_category") for t in ended if t.get("failure_category")]
    if not failure_categories:
        for category in failure_trace_categories:
            key = str(category)
            failure_categories[key] = failure_categories.get(key, 0) + 1
            totals[key] = totals.get(key, 0) + 1
    for trace in traces:
        for category, count in (trace.get("tool_error_categories") or {}).items():
            totals[category] = totals.get(category, 0) + int(count)
        for code in trace.get("error_codes") or []:
            if code == "unknown_tool":
                totals["unknown_tool"] = totals.get("unknown_tool", 0) + 1
    return {
        "task_success_rate": _ratio(successes, len(ended)),
        "task_failure_rate": _ratio(max(0, len(ended) - successes), len(ended)),
        "tasks_succeeded": successes,
        "tasks_failed": max(0, len(ended) - successes),
        "tool_calls_total": tool_total,
        "tool_calls_succeeded": tool_ok,
        "tool_calls_failed": max(0, tool_total - tool_ok),
        "tool_success_rate": _ratio(tool_ok, tool_total),
        "unknown_tool_calls": unknown_tools,
        "unknown_tool_rate": _ratio(unknown_tools, tool_total),
        "max_steps_reached": max_steps_count,
        "max_steps_rate": _ratio(max_steps_count, trace_denominator),
        "auto_fix_attempts": sum(int(t.get("fix_attempts") or 0) for t in traces),
        "auto_fix_traces": len(fix_traces),
        "auto_fix_successes": fix_successes,
        "auto_fix_success_rate": _ratio(fix_successes, len(fix_traces)),
        "completion_verifications": verification_checks,
        "completion_verification_failures": verification_failures,
        "completion_verification_failure_rate": _ratio(
            verification_failures, verification_checks
        ),
        "total_execution_time_ms": sum(durations),
        "avg_execution_time_ms": round(sum(durations) / len(durations), 2)
        if durations
        else None,
        "total_tokens": sum(token_rows),
        "avg_tokens": round(sum(token_rows) / len(token_rows), 2)
        if token_rows
        else None,
        "security_violations": sum(
            int(t.get("security_violations") or 0) for t in traces
        ),
        "error_categories": dict(
            sorted(totals.items(), key=lambda item: (-item[1], item[0]))
        ),
        "failure_categories": dict(
            sorted(failure_categories.items(), key=lambda item: (-item[1], item[0]))
        ),
    }


def _window_block(
    traces: list[dict], failures: list[dict]
) -> dict:
    return {
        "traces": len(traces),
        "ended_traces": sum(1 for t in traces if t.get("ended")),
        "failure_records": len(failures),
        "metrics": _metrics(traces, failures),
    }


def build_reliability_report(
    settings: Settings,
    *,
    window_days: int = 7,
    now: datetime | None = None,
) -> dict:
    """指定期間と直前の同期間を集計し、信頼性レポートを返す。"""
    days = int(window_days)
    if days < 1 or days > 365:
        raise ValueError("window_days は 1〜365 の範囲で指定してください")
    moment = (now or _utcnow()).astimezone(UTC)
    traces = load_trace_records(settings)
    failures = _load_failures(settings)
    current_start = moment - timedelta(days=days)
    previous_start = current_start - timedelta(days=days)
    previous_end = current_start
    current_traces, current_failures = _select_window(
        traces, failures, current_start, moment
    )
    previous_traces, previous_failures = _select_window(
        traces, failures, previous_start, previous_end
    )
    current = _window_block(current_traces, current_failures)
    previous = _window_block(previous_traces, previous_failures)
    current_metrics = current["metrics"]
    previous_metrics = previous["metrics"]
    sufficient = (
        current["ended_traces"] >= MIN_TREND_SAMPLE
        and previous["ended_traces"] >= MIN_TREND_SAMPLE
    )
    changes: dict[str, float | None] = {}
    if sufficient:
        for key in (
            "task_success_rate",
            "tool_success_rate",
            "unknown_tool_rate",
            "max_steps_rate",
            "auto_fix_success_rate",
            "completion_verification_failure_rate",
        ):
            changes[key] = _rate_change(
                current_metrics.get(key), previous_metrics.get(key)
            )
    trend = {
        "available": sufficient,
        "min_sample": MIN_TREND_SAMPLE,
        "reason": ""
        if sufficient
        else f"サンプル不足のため傾向は断定しません（必要: {MIN_TREND_SAMPLE}件以上）",
        "current": {
            key: current_metrics.get(key)
            for key in (
                "task_success_rate",
                "tool_success_rate",
                "unknown_tool_rate",
                "max_steps_rate",
                "auto_fix_success_rate",
                "completion_verification_failure_rate",
            )
        },
        "previous": {
            key: previous_metrics.get(key)
            for key in (
                "task_success_rate",
                "tool_success_rate",
                "unknown_tool_rate",
                "max_steps_rate",
                "auto_fix_success_rate",
                "completion_verification_failure_rate",
            )
        },
        "changes": changes,
    }
    return {
        "generated_at": moment.isoformat(),
        "window_days": days,
        "read_only": True,
        "sample": {
            "traces": current["traces"],
            "ended_traces": current["ended_traces"],
            "failure_records": current["failure_records"],
            "sufficient": current["ended_traces"] >= MIN_TREND_SAMPLE,
            "min_trend_sample": MIN_TREND_SAMPLE,
            "trend_available": sufficient,
        },
        "metrics": current_metrics,
        "traces": current["traces"],
        "ended_traces": current["ended_traces"],
        "failure_records": current["failure_records"],
        "models": _model_rows(current_traces, current_failures),
        "trends": trend,
        "previous": previous,
        "categories": list(FAILURE_CATEGORIES),
    }


def reliability_overview(
    settings: Settings,
    *,
    windows: tuple[int, ...] = RELIABILITY_WINDOWS,
    now: datetime | None = None,
) -> dict:
    moment = now or _utcnow()
    return {
        "generated_at": moment.astimezone(UTC).isoformat(),
        "read_only": True,
        "windows": {
            str(days): build_reliability_report(
                settings, window_days=days, now=moment
            )
            for days in windows
        },
        "categories": list(FAILURE_CATEGORIES),
    }

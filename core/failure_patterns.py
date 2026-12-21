"""Execution Trace と失敗学習ログから繰り返し失敗パターンを検出する読み取り専用処理。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from core.config import Settings
from core.execution_trace import TRACE_LOG_NAME
from core.reliability_analytics import load_trace_records
from services.failure_learning import (
    FailureLearningError,
    load_failure_records,
)

FAILURE_LOG_NAME = "failure_learning.jsonl"
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
MAX_TRACE_IDS = 100
MAX_EXAMPLES = 5

PATTERNS: dict[str, dict] = {
    "repeated_tool_call": {
        "title": "同一 Tool 呼び出しの反復",
        "description": "同じ Tool を繰り返し呼び出すか、重複呼び出しエラーが発生している。",
        "category": "repeated_operation",
        "severity": "medium",
    },
    "final_tool_misuse": {
        "title": "final の Tool 誤用",
        "description": "終了応答 final を Tool として呼び出している。",
        "category": "tool_error",
        "severity": "medium",
    },
    "api_compatibility_violation": {
        "title": "公開 API 互換性違反",
        "description": "完了検証で公開 API の互換性違反が検出されている。",
        "category": "invalid_code",
        "severity": "high",
    },
    "max_steps_reached": {
        "title": "max_steps 到達",
        "description": "ステップ上限に達してタスクが終了している。",
        "category": "max_steps",
        "severity": "high",
    },
    "completion_without_file_edit": {
        "title": "ファイル未編集のまま完了",
        "description": "ファイルを変更せずに完了状態になっている。",
        "category": "other",
        "severity": "high",
    },
    "test_failure_incomplete_fix": {
        "title": "テスト失敗後の修正未完了",
        "description": "テスト失敗後に修正が完了せず、最終テストも成功していない。",
        "category": "test_failure",
        "severity": "high",
    },
}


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


def _in_window(value: Any, cutoff: datetime | None, moment: datetime) -> bool:
    if cutoff is None:
        return True
    parsed = _parse_time(value)
    return parsed is not None and cutoff <= parsed <= moment


def _load_failures(settings: Settings) -> list[dict]:
    path = settings.data_root / "logs" / FAILURE_LOG_NAME
    if not path.is_file():
        return []
    try:
        return load_failure_records(path, limit=1_000_000)
    except FailureLearningError:
        return []


def _error_text(record: dict) -> str:
    parts = list(record.get("errors") or []) + list(record.get("tool_errors") or [])
    return " ".join(str(part) for part in parts).lower()


def _trace_has_api_violation(trace: dict) -> bool:
    if trace.get("api_compatible_failures"):
        return True
    if trace.get("failure_category") in {
        "api_contract_violation",
        "api_compatibility_violation",
    }:
        return True
    return any(
        "api_contract" in str(code) or "api_compat" in str(code)
        for code in trace.get("error_codes") or []
    )


def _trace_repeated_tool(trace: dict) -> bool:
    counts = [int(value or 0) for value in (trace.get("tool_counts") or {}).values()]
    if any(count >= 3 for count in counts):
        return True
    return bool(
        {"duplicate_call", "duplicate_invalid_call", "repeated_fix"}
        & set(trace.get("error_codes") or [])
    )


def _trace_final_misuse(trace: dict) -> bool:
    if any(
        str(call.get("tool") or "").lower() == "final"
        for call in trace.get("tool_calls") or []
        if isinstance(call, dict)
    ):
        return True
    return any(
        "final" in str(code).lower() for code in trace.get("error_codes") or []
    )


def _trace_incomplete_test_fix(trace: dict) -> bool:
    tests = trace.get("test_events") or []
    failed = any(
        item.get("outcome") == "failed" or item.get("ok") is False for item in tests
    )
    if not failed:
        return False
    last_passed = bool(tests and tests[-1].get("ok"))
    return trace.get("status") != "completed" or not last_passed


def detect_failure_patterns(
    settings: Settings,
    *,
    window_days: int | None = None,
    now: datetime | None = None,
) -> dict:
    """検出した失敗パターンを件数・関連 trace_id 付きで返す。"""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff: datetime | None = None
    if window_days is not None:
        days = int(window_days)
        if days < 1 or days > 365:
            raise ValueError("window_days は 1〜365 の範囲で指定してください")
        cutoff = moment - timedelta(days=days)
    def in_trace_window(trace: dict) -> bool:
        started = trace.get("_started")
        if started is None:
            return False
        return cutoff is None or cutoff <= started <= moment

    traces = [trace for trace in load_trace_records(settings) if in_trace_window(trace)]
    failures = [
        record
        for record in _load_failures(settings)
        if _in_window(record.get("timestamp"), cutoff, moment)
    ]
    hits: dict[str, dict] = {
        pattern_id: {
            "count": 0,
            "trace_ids": [],
            "examples": [],
            "_seen": set(),
        }
        for pattern_id in PATTERNS
    }

    def record_hit(
        pattern_id: str,
        *,
        trace_id: str = "",
        source: str,
        status: str = "",
        model: str = "",
        category: str = "",
    ) -> None:
        entry = hits[pattern_id]
        key = trace_id or f"{source}-{entry['count']}-{len(entry['_seen'])}"
        if key in entry["_seen"]:
            return
        entry["_seen"].add(key)
        entry["count"] += 1
        if trace_id and trace_id not in entry["trace_ids"]:
            entry["trace_ids"].append(trace_id)
        if len(entry["examples"]) < MAX_EXAMPLES:
            entry["examples"].append(
                {
                    "source": source,
                    "status": status,
                    "model": model,
                    "category": category,
                }
            )

    for trace in traces:
        trace_id = str(trace.get("trace_id") or "")
        status = str(trace.get("status") or "")
        model = str(trace.get("model") or "unknown")
        category = str(trace.get("failure_category") or "")
        if _trace_repeated_tool(trace):
            record_hit(
                "repeated_tool_call",
                trace_id=trace_id,
                source="execution_trace",
                status=status,
                model=model,
                category=category or "repeated_operation",
            )
        if _trace_final_misuse(trace):
            record_hit(
                "final_tool_misuse",
                trace_id=trace_id,
                source="execution_trace",
                status=status,
                model=model,
                category="tool_error",
            )
        if _trace_has_api_violation(trace):
            record_hit(
                "api_compatibility_violation",
                trace_id=trace_id,
                source="execution_trace",
                status=status,
                model=model,
                category="invalid_code",
            )
        if trace.get("step_limit_reached") or category == "max_steps":
            record_hit(
                "max_steps_reached",
                trace_id=trace_id,
                source="execution_trace",
                status=status,
                model=model,
                category="max_steps",
            )
        if status == "completed" and not trace.get("files_changed_count"):
            record_hit(
                "completion_without_file_edit",
                trace_id=trace_id,
                source="execution_trace",
                status=status,
                model=model,
                category="other",
            )
        if _trace_incomplete_test_fix(trace):
            record_hit(
                "test_failure_incomplete_fix",
                trace_id=trace_id,
                source="execution_trace",
                status=status,
                model=model,
                category="test_failure",
            )

    for record in failures:
        trace_id = str(record.get("trace_id") or "")
        text = _error_text(record)
        status = str(record.get("status") or "")
        model = str(record.get("model") or "unknown")
        category = str(record.get("category") or "other")
        if category == "repeated_operation" or int(record.get("duplicate_calls") or 0) > 0:
            record_hit(
                "repeated_tool_call",
                trace_id=trace_id,
                source="failure_learning",
                status=status,
                model=model,
                category=category,
            )
        if "final" in text and ("tool" in text or "ツール" in text):
            record_hit(
                "final_tool_misuse",
                trace_id=trace_id,
                source="failure_learning",
                status=status,
                model=model,
                category=category,
            )
        if any(
            marker in text
            for marker in (
                "api_contract_violation",
                "api compatibility",
                "api互換",
                "公開api",
                "互換性",
            )
        ):
            record_hit(
                "api_compatibility_violation",
                trace_id=trace_id,
                source="failure_learning",
                status=status,
                model=model,
                category=category,
            )
        if category == "max_steps":
            record_hit(
                "max_steps_reached",
                trace_id=trace_id,
                source="failure_learning",
                status=status,
                model=model,
                category=category,
            )
        if category in {"test_failure", "fix_limit"} and status != "completed":
            record_hit(
                "test_failure_incomplete_fix",
                trace_id=trace_id,
                source="failure_learning",
                status=status,
                model=model,
                category=category,
            )

    patterns: list[dict] = []
    for pattern_id, meta in PATTERNS.items():
        entry = hits[pattern_id]
        if not entry["count"]:
            continue
        patterns.append(
            {
                "id": pattern_id,
                "title": meta["title"],
                "description": meta["description"],
                "category": meta["category"],
                "severity": meta["severity"],
                "count": entry["count"],
                "trace_ids": entry["trace_ids"][:MAX_TRACE_IDS],
                "trace_ids_truncated": len(entry["trace_ids"]) > MAX_TRACE_IDS,
                "examples": entry["examples"],
            }
        )
    patterns.sort(
        key=lambda item: (
            SEVERITY_ORDER.get(item["severity"], 9),
            -int(item["count"]),
            item["id"],
        )
    )
    return {
        "generated_at": moment.isoformat(),
        "window_days": window_days,
        "read_only": True,
        "traces_scanned": len(traces),
        "failure_records_scanned": len(failures),
        "total_patterns": len(patterns),
        "total_occurrences": sum(int(item["count"]) for item in patterns),
        "patterns": patterns,
        "trace_log": TRACE_LOG_NAME,
    }

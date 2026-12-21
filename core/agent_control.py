"""Agent Control Center の読み取り専用データ集約。

Agent 実行ログ、講義ジョブ、承認操作、Watcher、Coding Agent の状態を
既存ストアから読み取るだけで、DB・ファイル・外部サービスを変更しない。
"""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agents.coding_agent import CodingError, agent_status
from core.config import Settings
from core.execution_trace import TRACE_LOG_NAME, normalize_event
from core.reliability_dashboard import build_reliability_dashboard
from core.state import ACTIVE_STATUSES
from core.state import STATUSES as JOB_STATUSES
from services.downloads_watcher import watcher_status

AGENT_LOG_NAME = "agent_executions.jsonl"
CODING_LOG_NAME = "coding_agent.jsonl"
AUTONOMOUS_LOG_NAME = "autonomous_development.jsonl"
OPERATIONS_DB_NAME = "gui_operations.db"
AUTONOMOUS_DELIVERY_KIND = "dev.autonomous.deliver"
PENDING_STATUSES = ("DRAFT", "PREVIEWED", "PREVIEW_STALE", "APPROVED", "EXECUTING")
ERROR_STATUSES = ("FAILED", "EXECUTION_UNKNOWN")
HISTORY_LIMIT = 20
ANALYTICS_LIMIT = 500
TRACE_EVENT_LIMIT = 5000
TRACE_TIMELINE_LIMIT = 200
RECENT_WINDOW_MINUTES = 5
SUCCESS_STATUSES = ("ok", "completed")
FAILURE_STATUSES = ("error", "failed", "incomplete")
ERROR_CATEGORIES = (
    ("timeout", ("timeout", "timed out", "タイムアウト")),
    ("connection", ("connection", "connect", "refused", "network", "dns", "接続")),
    ("permission", ("permission", "forbidden", "unauthorized", "auth", "denied", "権限", "認証")),
    ("not_found", ("not found", "no such", "見つかりません", "404")),
    ("validation", ("invalid", "validation", "必須", "不正", "unsupported", "指定してください")),
    ("test_failure", ("test failed", "tests failed", "pytest", "assert", "テスト失敗", "テストが失敗")),
    ("duplicate", ("duplicate", "重複")),
    ("sandbox", ("sandbox", "outside workspace", "ワークスペース外", "path traversal")),
    ("llm", ("ollama", "llm", "model")),
    ("approval", ("approval", "承認")),
)


@contextmanager
def _readonly(path: Path) -> Iterator[sqlite3.Connection | None]:
    if not path.exists():
        yield None
        return
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    try:
        yield connection
    finally:
        connection.close()


def _rows(connection: sqlite3.Connection | None, query: str, params: tuple = ()) -> list[dict]:
    if connection is None:
        return []
    return [dict(row) for row in connection.execute(query, params).fetchall()]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _short(value: object, limit: int = 160) -> str:
    text = " ".join(str(value if value is not None else "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _agent_log(settings: Settings, *, limit: int = HISTORY_LIMIT) -> dict:
    path = settings.log_file.parent / AGENT_LOG_NAME
    result: dict = {
        "available": path.exists(),
        "recent": [],
        "counts": {},
        "errors": [],
        "last": None,
    }
    if not path.exists():
        return result
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            lines = deque(handle, maxlen=limit)
    except OSError as exc:
        result["error"] = str(exc)
        return result

    entries: list[dict] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "unknown")
        errors = [str(item) for item in entry.get("errors") or []]
        item = {
            "timestamp": entry.get("timestamp"),
            "intent": entry.get("intent"),
            "skill": entry.get("skill"),
            "read_only": bool(entry.get("read_only")),
            "status": status,
            "message": _short(entry.get("message"), 200),
            "errors": [_short(error, 200) for error in errors],
            "trace_id": entry.get("trace_id") or "",
        }
        entries.append(item)
        result["counts"][status] = result["counts"].get(status, 0) + 1
        if errors or status == "error":
            result["errors"].append(
                {
                    "timestamp": item["timestamp"],
                    "skill": item["skill"],
                    "status": status,
                    "message": item["message"] or (item["errors"][0] if item["errors"] else ""),
                }
            )
    result["recent"] = list(reversed(entries))
    result["last"] = result["recent"][0] if result["recent"] else None
    return result


def _jobs(settings: Settings, *, limit: int = HISTORY_LIMIT) -> dict:
    result: dict = {
        "available": False,
        "counts": {status: 0 for status in JOB_STATUSES},
        "active": 0,
        "attention": 0,
        "active_jobs": [],
        "recent": [],
        "errors": [],
    }
    path = settings.database
    if not path.exists():
        return result
    result["available"] = True
    try:
        with _readonly(path) as connection:
            for row in _rows(
                connection,
                "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status",
            ):
                if row["status"] in result["counts"]:
                    result["counts"][row["status"]] = int(row["count"])
            result["active_jobs"] = [
                {
                    "id": row["id"],
                    "status": row["status"],
                    "course_id": row["course_id"],
                    "source_name": Path(row["source_path"]).name,
                    "updated_at": row["updated_at"],
                    "attempts": row["attempts"],
                }
                for row in _rows(
                    connection,
                    """
                    SELECT id, status, course_id, source_path, updated_at, attempts
                    FROM jobs WHERE status IN (?, ?, ?, ?, ?, ?)
                    ORDER BY updated_at DESC, rowid DESC LIMIT ?
                    """,
                    (*ACTIVE_STATUSES, limit),
                )
            ]
            result["recent"] = [
                {
                    "id": row["id"],
                    "status": row["status"],
                    "course_id": row["course_id"],
                    "source_name": Path(row["source_path"]).name,
                    "updated_at": row["updated_at"],
                    "attempts": row["attempts"],
                    "error": _short(row["error"], 200),
                }
                for row in _rows(
                    connection,
                    """
                    SELECT id, status, course_id, source_path, updated_at, attempts, error
                    FROM jobs ORDER BY updated_at DESC, created_at DESC, rowid DESC LIMIT ?
                    """,
                    (limit,),
                )
            ]
            result["errors"] = [
                {
                    "id": row["id"],
                    "status": row["status"],
                    "source_name": Path(row["source_path"]).name,
                    "updated_at": row["updated_at"],
                    "error": _short(row["error"], 200),
                }
                for row in _rows(
                    connection,
                    """
                    SELECT id, status, source_path, updated_at, error
                    FROM jobs WHERE status IN ('FAILED', 'NEEDS_REVIEW')
                    ORDER BY updated_at DESC, rowid DESC LIMIT ?
                    """,
                    (limit,),
                )
            ]
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    result["active"] = sum(result["counts"][status] for status in ACTIVE_STATUSES)
    result["attention"] = result["counts"]["FAILED"] + result["counts"]["NEEDS_REVIEW"]
    return result


def _approvals(settings: Settings, *, limit: int = HISTORY_LIMIT) -> dict:
    result: dict = {
        "available": False,
        "dry_run": True,
        "counts": {},
        "pending": [],
        "recent": [],
        "errors": [],
    }
    path = settings.data_root / OPERATIONS_DB_NAME
    if not path.exists():
        return result
    result["available"] = True
    try:
        with _readonly(path) as connection:
            for row in _rows(
                connection,
                "SELECT status, COUNT(*) AS count FROM gui_operations GROUP BY status",
            ):
                result["counts"][row["status"]] = int(row["count"])
            result["pending"] = [
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "risk": row["risk"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "expires_at": row["expires_at"],
                    "autonomous": row["kind"] == AUTONOMOUS_DELIVERY_KIND,
                }
                for row in _rows(
                    connection,
                    """
                    SELECT id, kind, risk, status, created_at, expires_at
                    FROM gui_operations WHERE status IN (?, ?, ?, ?, ?)
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (*PENDING_STATUSES, limit),
                )
            ]
            result["recent"] = [
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "risk": row["risk"],
                    "status": row["status"],
                    "finished_at": row["finished_at"],
                    "error": _short(row["error"], 200),
                    "autonomous": row["kind"] == AUTONOMOUS_DELIVERY_KIND,
                }
                for row in _rows(
                    connection,
                    """
                    SELECT id, kind, risk, status, finished_at, error
                    FROM gui_operations
                    WHERE status NOT IN (?, ?, ?, ?, ?)
                    ORDER BY COALESCE(finished_at, created_at) DESC LIMIT ?
                    """,
                    (*PENDING_STATUSES, limit),
                )
            ]
            result["errors"] = [
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "status": row["status"],
                    "finished_at": row["finished_at"],
                    "error": _short(row["error"], 200) or "実行結果が未確定です",
                }
                for row in _rows(
                    connection,
                    """
                    SELECT id, kind, status, finished_at, error
                    FROM gui_operations WHERE status IN ('FAILED', 'EXECUTION_UNKNOWN')
                    ORDER BY COALESCE(finished_at, created_at) DESC LIMIT ?
                    """,
                    (limit,),
                )
            ]
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    return result


def _coding(settings: Settings) -> dict:
    try:
        state = agent_status(settings.repo_root)
    except (CodingError, OSError) as exc:
        return {"available": False, "error": _short(exc, 200)}
    return {
        "available": True,
        "branch": state.get("branch"),
        "head": state.get("head"),
        "clean": state.get("clean"),
        "changes": len(state.get("changes") or []),
        "base": state.get("base"),
    }


def _normalize_entry(entry: dict, *, agent: str, default_skill: str | None = None) -> dict:
    status = str(entry.get("status") or "unknown")
    errors = [str(item) for item in entry.get("errors") or []]
    tool_calls = []
    for call in entry.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        tool_calls.append(
            {
                "tool": str(call.get("tool") or call.get("name") or "unknown"),
                "ok": bool(call.get("ok")),
                "duration_ms": call.get("duration_ms"),
                "error": _short(call.get("error"), 200),
            }
        )
    tests = []
    for test in entry.get("tests") or []:
        if not isinstance(test, dict):
            continue
        command = test.get("command")
        if isinstance(command, (list, tuple)):
            command = " ".join(str(part) for part in command)
        tests.append(
            {
                "command": _short(command, 200),
                "outcome": _short(test.get("outcome"), 40),
                "returncode": _optional_int(test.get("returncode")),
            }
        )
    return {
        "timestamp": entry.get("timestamp"),
        "agent": str(entry.get("agent") or agent),
        "intent": entry.get("intent"),
        "skill": entry.get("skill") or default_skill,
        "read_only": bool(entry.get("read_only")),
        "status": status,
        "message": _short(entry.get("message") or entry.get("summary"), 200),
        "errors": [_short(error, 200) for error in errors],
        "trace_id": entry.get("trace_id") or "",
        "duration_ms": _optional_int(entry.get("duration_ms")),
        "model": entry.get("model"),
        "fixes": _optional_int(entry.get("fixes")),
        "llm_calls": _optional_int(entry.get("llm_calls")),
        "tokens_in": _optional_int(entry.get("tokens_in")),
        "tokens_out": _optional_int(entry.get("tokens_out")),
        "inference_ms": _optional_int(entry.get("inference_ms")),
        "tool_calls": tool_calls,
        "tests": tests,
    }


def _optional_int(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _coding_log(settings: Settings, *, limit: int = ANALYTICS_LIMIT) -> dict:
    path = settings.data_root / "logs" / CODING_LOG_NAME
    result: dict = {"available": path.exists(), "recent": []}
    if not path.exists():
        return result
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            lines = deque(handle, maxlen=limit)
    except OSError as exc:
        result["error"] = str(exc)
        return result
    entries: list[dict] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(entry, dict):
            entries.append(
                _normalize_entry(
                    entry,
                    agent="Local Coding Agent",
                    default_skill="local_coding_agent",
                )
            )
    result["recent"] = list(reversed(entries))
    return result


def _trace_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _summarize_trace(trace_id: str, events: list[dict]) -> dict:
    ordered = sorted(
        events,
        key=lambda item: (str(item.get("timestamp") or ""), _trace_int(item.get("seq"))),
    )
    start = next(
        (item for item in ordered if item.get("event") == "TASK_STARTED"), None
    )
    end = next(
        (
            item
            for item in reversed(ordered)
            if item.get("event") in ("TASK_COMPLETED", "TASK_FAILED")
        ),
        None,
    )
    start_data = (start or {}).get("data") or {}
    end_data = (end or {}).get("data") or {}
    tool_counts: dict[str, int] = {}
    tool_failures = 0
    security_violations = 0
    error_codes: list[str] = []
    test_events: list[dict] = []
    files_changed: list[str] = []
    fix_attempts = 0
    last_test: dict | None = None
    completion: dict | None = None
    step_limit: dict | None = None
    for item in ordered:
        event = item.get("event")
        data = item.get("data") or {}
        if event == "TOOL_CALLED":
            tool = str(data.get("tool") or "")
            tool_counts[tool] = tool_counts.get(tool, 0) + 1
        elif event == "TOOL_COMPLETED":
            if not data.get("ok"):
                tool_failures += 1
                code = str(data.get("error_code") or "")
                if code and code not in error_codes:
                    error_codes.append(code)
            if data.get("security_violation"):
                security_violations += 1
        elif event == "FILE_CHANGED":
            path = str(data.get("path") or "")
            if path and path not in files_changed:
                files_changed.append(path)
        elif event == "TEST_COMPLETED":
            last_test = {
                "step": _trace_int(data.get("step")),
                "auto": bool(data.get("auto")),
                "ok": bool(data.get("ok")),
                "outcome": str(data.get("outcome") or ""),
                "returncode": data.get("returncode"),
                "tests_passed": _trace_int(data.get("tests_passed")),
                "tests_failed": _trace_int(data.get("tests_failed")),
            }
            test_events.append(last_test)
        elif event == "AUTO_FIX_ATTEMPTED":
            fix_attempts += 1
        elif event == "COMPLETION_VERIFIED":
            completion = {
                "step": _trace_int(data.get("step")),
                "ok": bool(data.get("ok")),
                "reasons": list(data.get("reasons") or []),
                "rejection_count": _trace_int(data.get("rejection_count")),
                "api_compatible": bool(data.get("api_compatible")),
                "tests_unchanged": bool(data.get("tests_unchanged")),
                "remaining_steps": _trace_int(data.get("remaining_steps")),
            }
        elif event == "STEP_LIMIT_REACHED":
            step_limit = {
                "step": _trace_int(data.get("step")),
                "max_steps": _trace_int(data.get("max_steps")),
                "used_steps": _trace_int(data.get("used_steps")),
                "remaining_steps": _trace_int(data.get("remaining_steps")),
                "reason": str(data.get("reason") or ""),
            }
    end_tests_passed = _trace_int(end_data.get("tests_passed"))
    end_tests_failed = _trace_int(end_data.get("tests_failed"))
    if end is None and last_test is not None:
        end_tests_passed = last_test["tests_passed"]
        end_tests_failed = last_test["tests_failed"]
    end_error_codes = list(end_data.get("error_codes") or [])
    for code in end_error_codes:
        if code not in error_codes:
            error_codes.append(code)
    status = str(end_data.get("status") or ("in_progress" if start else "unknown"))
    started_at = ordered[0].get("timestamp") if ordered else ""
    finished_at = ordered[-1].get("timestamp") if ordered else ""
    return {
        "trace_id": trace_id,
        "started_at": started_at,
        "finished_at": finished_at if end is not None else None,
        "status": status,
        "model": str(end_data.get("model") or start_data.get("model") or ""),
        "task_type": str(start_data.get("task_type") or ""),
        "workspace": str(start_data.get("workspace") or ""),
        "duration_ms": _trace_int(end_data.get("duration_ms")),
        "steps": _trace_int(end_data.get("steps") or start_data.get("max_steps")),
        "max_steps": _trace_int(start_data.get("max_steps")),
        "max_fixes": _trace_int(start_data.get("max_fixes")),
        "tool_calls": sum(tool_counts.values()),
        "tool_failures": tool_failures,
        "tool_counts": tool_counts,
        "files_changed": files_changed,
        "files_changed_count": _trace_int(end_data.get("files_changed_count"))
        or len(files_changed),
        "test_runs": len(test_events),
        "tests_passed": end_tests_passed,
        "tests_failed": end_tests_failed,
        "last_test": last_test,
        "fixes": _trace_int(end_data.get("fixes")) or fix_attempts,
        "fix_attempts": fix_attempts,
        "step_limit": step_limit,
        "completion": completion,
        "failure_category": str(end_data.get("failure_category") or ""),
        "error_codes": error_codes[:10],
        "security_violations": max(
            security_violations,
            _trace_int(end_data.get("security_violations")),
        ),
        "invalid_tool_calls": _trace_int(end_data.get("invalid_tool_calls")),
        "tokens_in": _trace_int(end_data.get("tokens_in")),
        "tokens_out": _trace_int(end_data.get("tokens_out")),
        "inference_ms": _trace_int(end_data.get("inference_ms")),
        "llm_calls": _trace_int(end_data.get("llm_calls")),
        "event_count": len(ordered),
        "events": ordered[-TRACE_TIMELINE_LIMIT:],
        "events_truncated": len(ordered) > TRACE_TIMELINE_LIMIT,
    }


def _execution_trace_models(traces: list[dict]) -> list[dict]:
    stats: dict[str, dict] = {}
    for trace in traces:
        model = str(trace.get("model") or "")
        if not model:
            continue
        item = stats.setdefault(
            model,
            {
                "model": model,
                "runs": 0,
                "failures": 0,
                "duration_ms": 0,
                "tokens_in": 0,
                "tokens_out": 0,
                "inference_ms": 0,
                "llm_calls": 0,
                "security_violations": 0,
            },
        )
        item["runs"] += 1
        if trace.get("status") != "completed":
            item["failures"] += 1
        item["duration_ms"] += _trace_int(trace.get("duration_ms"))
        item["tokens_in"] += _trace_int(trace.get("tokens_in"))
        item["tokens_out"] += _trace_int(trace.get("tokens_out"))
        item["inference_ms"] += _trace_int(trace.get("inference_ms"))
        item["llm_calls"] += _trace_int(trace.get("llm_calls"))
        item["security_violations"] += _trace_int(
            trace.get("security_violations")
        )
    models: list[dict] = []
    for item in stats.values():
        item["avg_duration_ms"] = round(item["duration_ms"] / item["runs"])
        models.append(item)
    models.sort(key=lambda item: (-item["runs"], item["model"]))
    return models


def _execution_traces(settings: Settings, *, limit: int = HISTORY_LIMIT) -> dict:
    path = settings.data_root / "logs" / TRACE_LOG_NAME
    result: dict = {
        "available": path.exists(),
        "traces": [],
        "models": [],
        "event_count": 0,
        "skipped": 0,
    }
    if not path.exists():
        return result
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            lines = deque(handle, maxlen=TRACE_EVENT_LIMIT)
    except OSError as exc:
        result["error"] = f"実行トレースを読み取れません: {type(exc).__name__}"
        return result
    grouped: dict[str, list[dict]] = {}
    skipped = 0
    for line in lines:
        try:
            raw = json.loads(line)
        except (TypeError, ValueError):
            skipped += 1
            continue
        entry = normalize_event(raw)
        if entry is None:
            skipped += 1
            continue
        grouped.setdefault(entry["trace_id"], []).append(entry)
    traces = [
        _summarize_trace(trace_id, events)
        for trace_id, events in grouped.items()
    ]
    traces.sort(
        key=lambda item: (str(item.get("started_at") or ""), item["trace_id"]),
        reverse=True,
    )
    result["traces"] = traces[:limit]
    result["models"] = _execution_trace_models(traces)
    result["event_count"] = sum(item["event_count"] for item in traces)
    result["skipped"] = skipped
    return result


def _analytics_entries(settings: Settings) -> list[dict]:
    path = settings.log_file.parent / AGENT_LOG_NAME
    entries: list[dict] = []
    if path.exists():
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                lines = deque(handle, maxlen=ANALYTICS_LIMIT)
        except OSError:
            lines = deque()
        for line in lines:
            try:
                entry = json.loads(line)
            except (TypeError, ValueError):
                continue
            if isinstance(entry, dict):
                entries.append(
                    _normalize_entry(
                        entry,
                        agent=str(entry.get("agent") or "Main Agent"),
                        default_skill=None,
                    )
                )
    entries.extend(_coding_log(settings)["recent"])
    return entries


def _is_error(entry: dict) -> bool:
    return bool(entry.get("errors")) or entry.get("status") in FAILURE_STATUSES


def _duration_stats(entries: list[dict]) -> dict:
    values = sorted(
        value
        for value in (_optional_int(entry.get("duration_ms")) for entry in entries)
        if value is not None
    )
    if not values:
        return {"count": 0, "avg_ms": None, "p95_ms": None, "max_ms": None}
    p95_index = max(0, min(len(values) - 1, int(round((len(values) - 1) * 0.95))))
    return {
        "count": len(values),
        "avg_ms": round(sum(values) / len(values)),
        "p95_ms": values[p95_index],
        "max_ms": values[-1],
    }


def _agent_analytics(entries: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for entry in entries:
        groups.setdefault(str(entry.get("agent") or "unknown"), []).append(entry)
    result = []
    for agent, items in groups.items():
        items = sorted(items, key=lambda item: str(item.get("timestamp") or ""), reverse=True)
        successes = sum(1 for item in items if item.get("status") in SUCCESS_STATUSES)
        errors = sum(1 for item in items if _is_error(item))
        result.append(
            {
                "agent": agent,
                "runs": len(items),
                "successes": successes,
                "errors": errors,
                "last_run": items[0].get("timestamp"),
                "last_status": items[0].get("status"),
                "last_skill": items[0].get("skill"),
                "last_model": items[0].get("model"),
                **_duration_stats(items),
            }
        )
    return sorted(result, key=lambda item: (-item["runs"], item["agent"]))


def _skill_history(entries: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for entry in entries:
        skill = entry.get("skill")
        if skill:
            groups.setdefault(str(skill), []).append(entry)
    result = []
    for skill, items in groups.items():
        items = sorted(items, key=lambda item: str(item.get("timestamp") or ""), reverse=True)
        result.append(
            {
                "skill": skill,
                "calls": len(items),
                "errors": sum(1 for item in items if _is_error(item)),
                "last_run": items[0].get("timestamp"),
                "last_status": items[0].get("status"),
                **_duration_stats(items),
            }
        )
    return sorted(result, key=lambda item: (-item["calls"], item["skill"]))[:20]


def _classify_error(entry: dict) -> list[str]:
    text = " ".join(
        [entry.get("message") or "", entry.get("status") or "", *(entry.get("errors") or [])]
    ).casefold()
    return [
        category
        for category, keywords in ERROR_CATEGORIES
        if any(keyword.casefold() in text for keyword in keywords)
    ]


def _error_categories(entries: list[dict]) -> list[dict]:
    buckets: dict[str, dict] = {}
    for entry in entries:
        if not _is_error(entry):
            continue
        categories = _classify_error(entry) or ["other"]
        for category in categories:
            bucket = buckets.setdefault(category, {"category": category, "count": 0, "examples": []})
            bucket["count"] += 1
            if len(bucket["examples"]) < 3:
                bucket["examples"].append(
                    {
                        "agent": entry.get("agent"),
                        "skill": entry.get("skill"),
                        "timestamp": entry.get("timestamp"),
                        "message": entry.get("errors", [None])[0]
                        or entry.get("message")
                        or entry.get("status"),
                    }
                )
    return sorted(buckets.values(), key=lambda item: (-item["count"], item["category"]))


def _tool_calling(entries: list[dict]) -> dict:
    calls: list[dict] = []
    for entry in entries:
        calls.extend(entry.get("tool_calls") or [])
    by_tool: dict[str, dict] = {}
    for call in calls:
        name = str(call.get("tool") or "unknown")
        bucket = by_tool.setdefault(
            name,
            {"tool": name, "calls": 0, "ok": 0, "failed": 0, "durations": []},
        )
        bucket["calls"] += 1
        if call.get("ok"):
            bucket["ok"] += 1
        else:
            bucket["failed"] += 1
        duration = _optional_int(call.get("duration_ms"))
        if duration is not None:
            bucket["durations"].append(duration)
    tools = []
    for bucket in by_tool.values():
        durations = bucket.pop("durations")
        bucket["avg_ms"] = round(sum(durations) / len(durations)) if durations else None
        bucket["success_rate"] = round(bucket["ok"] / bucket["calls"], 4) if bucket["calls"] else 0.0
        tools.append(bucket)
    total = len(calls)
    ok = sum(1 for call in calls if call.get("ok"))
    return {
        "total": total,
        "ok": ok,
        "failed": total - ok,
        "success_rate": round(ok / total, 4) if total else None,
        "by_tool": sorted(tools, key=lambda item: (-item["calls"], item["tool"])),
    }


def _model_usage(entries: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for entry in entries:
        model = entry.get("model")
        if model:
            groups.setdefault(str(model), []).append(entry)
    result = []
    for model, items in groups.items():
        items = sorted(items, key=lambda item: str(item.get("timestamp") or ""), reverse=True)
        tokens_in = sum(_optional_int(item.get("tokens_in")) or 0 for item in items)
        tokens_out = sum(_optional_int(item.get("tokens_out")) or 0 for item in items)
        inference_values = [
            value
            for value in (_optional_int(item.get("inference_ms")) for item in items)
            if value is not None
        ]
        result.append(
            {
                "model": model,
                "runs": len(items),
                "errors": sum(1 for item in items if _is_error(item)),
                "last_run": items[0].get("timestamp"),
                "last_status": items[0].get("status"),
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "tokens_total": tokens_in + tokens_out,
                "inference_ms": (
                    round(sum(inference_values) / len(inference_values))
                    if inference_values
                    else None
                ),
                **_duration_stats(items),
            }
        )
    return sorted(result, key=lambda item: (-item["runs"], item["model"]))


def _approval_state_map(settings: Settings) -> dict[str, dict]:
    path = settings.data_root / OPERATIONS_DB_NAME
    if not path.exists():
        return {}
    try:
        with _readonly(path) as connection:
            rows = _rows(
                connection,
                "SELECT id, kind, risk, status, error FROM gui_operations",
            )
    except sqlite3.Error:
        return {}
    return {
        str(row["id"]): {
            "kind": row["kind"],
            "risk": row["risk"],
            "status": row["status"],
            "error": _short(row["error"], 200),
        }
        for row in rows
    }


def _autonomous_tasks(settings: Settings, *, limit: int = HISTORY_LIMIT) -> dict:
    path = settings.data_root / "logs" / AUTONOMOUS_LOG_NAME
    result: dict = {
        "available": path.exists(),
        "tasks": [],
        "current": [],
        "reviews": [],
    }
    if not path.exists():
        return result
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            lines = deque(handle, maxlen=limit)
    except OSError as exc:
        result["error"] = str(exc)
        return result
    approval_states = _approval_state_map(settings)
    items: list[dict] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        approval_id = entry.get("approval_id")
        approval_state = approval_states.get(str(approval_id)) if approval_id else None
        status = str(entry.get("status") or "unknown")
        tests = entry.get("tests") if isinstance(entry.get("tests"), dict) else {}
        retries = entry.get("retries") if isinstance(entry.get("retries"), dict) else {}
        timings = entry.get("timings") if isinstance(entry.get("timings"), dict) else {}
        tokens = entry.get("tokens") if isinstance(entry.get("tokens"), dict) else {}
        items.append(
            {
                "timestamp": entry.get("timestamp"),
                "report_id": entry.get("report_id"),
                "task": _short(entry.get("task"), 200),
                "status": status,
                "stage": entry.get("stage"),
                "source": entry.get("source"),
                "branch": entry.get("branch"),
                "base": entry.get("base"),
                "worktree": entry.get("worktree"),
                "model": entry.get("model"),
                "tests": {
                    "ok": bool(tests.get("ok")),
                    "passed": _optional_int(tests.get("passed")) or 0,
                    "failed": _optional_int(tests.get("failed")) or 0,
                    "errors": _optional_int(tests.get("errors")) or 0,
                },
                "design_decision": entry.get("design_decision"),
                "design_requires_approval": bool(entry.get("design_requires_approval")),
                "design_disagreements": _optional_int(entry.get("design_disagreements")) or 0,
                "design_disagreement_items": [
                    {
                        "topic": _short(item.get("topic"), 80),
                        "summary": _short(item.get("summary"), 200),
                        "requires_user_approval": bool(item.get("requires_user_approval")),
                    }
                    for item in (entry.get("design_disagreement_items") or [])
                    if isinstance(item, dict)
                ],
                "review_decision": entry.get("review_decision"),
                "review_requires_approval": bool(entry.get("review_requires_approval")),
                "review_findings": _optional_int(entry.get("review_findings")) or 0,
                "review_finding_items": [
                    _short(item, 200) for item in (entry.get("review_finding_items") or [])
                ],
                "security_findings": _optional_int(entry.get("security_findings")) or 0,
                "merge_allowed": bool(entry.get("merge_allowed")),
                "merge_reasons": [_short(item, 200) for item in (entry.get("merge_reasons") or [])],
                "retries": {
                    "fixes": _optional_int(retries.get("fixes")) or 0,
                    "duplicate_calls": _optional_int(retries.get("duplicate_calls")) or 0,
                    "steps": _optional_int(retries.get("steps")) or 0,
                },
                "timings": {
                    "total_ms": _optional_int(timings.get("total_ms")) or 0,
                    "branch_ms": _optional_int(timings.get("branch_ms")) or 0,
                    "design_ms": _optional_int(timings.get("design_ms")) or 0,
                    "implement_ms": _optional_int(timings.get("implement_ms")) or 0,
                    "test_ms": _optional_int(timings.get("test_ms")) or 0,
                    "review_ms": _optional_int(timings.get("review_ms")) or 0,
                },
                "tokens": {
                    "input": _optional_int(tokens.get("input")) or 0,
                    "output": _optional_int(tokens.get("output")) or 0,
                    "total": _optional_int(tokens.get("total")) or 0,
                },
                "approval_id": approval_id,
                "approval_status": (
                    approval_state.get("status")
                    if approval_state
                    else entry.get("approval_status")
                ),
                "approval_risk": (
                    approval_state.get("risk")
                    if approval_state
                    else entry.get("approval_risk")
                ),
                "approval_error": approval_state.get("error") if approval_state else None,
                "report_file": entry.get("report_file"),
            }
        )
    tasks = list(reversed(items))
    result["tasks"] = tasks
    result["current"] = [
        item
        for item in tasks
        if item["status"] in ("running", "awaiting_approval", "needs_approval")
        or item["approval_status"] in ("PREVIEWED", "APPROVED", "EXECUTING")
    ]
    result["reviews"] = [
        {
            "report_id": item["report_id"],
            "task": item["task"],
            "design_decision": item["design_decision"],
            "design_requires_approval": item["design_requires_approval"],
            "design_disagreements": item["design_disagreements"],
            "design_disagreement_items": item["design_disagreement_items"],
            "review_decision": item["review_decision"],
            "review_requires_approval": item["review_requires_approval"],
            "review_findings": item["review_findings"],
            "review_finding_items": item["review_finding_items"],
            "security_findings": item["security_findings"],
            "merge_allowed": item["merge_allowed"],
            "merge_reasons": item["merge_reasons"],
            "approval_id": item["approval_id"],
            "approval_status": item["approval_status"],
        }
        for item in tasks
        if item["design_decision"] or item["review_decision"]
    ]
    return result




BENCHMARK_DIR_NAME = "benchmark"
AB_REPORT_SUFFIX = "-ab-report.json"
PERFORMANCE_REPORT_LIMIT = 10


def _read_json_dict(path: Path) -> tuple[dict | None, str | None]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, _short(exc, 200)
    if not isinstance(raw, dict):
        return None, "JSON objectではありません"
    return raw, None


def _recent_json_files(directory: Path, pattern: str) -> list[Path]:
    if not directory.exists():
        return []
    files = [path for path in directory.glob(pattern) if path.is_file()]
    files.sort(key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
    return files[:PERFORMANCE_REPORT_LIMIT]


def _number(value: object, default: float | int | None = None):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    return default


def _benchmark_reports(settings: Settings) -> dict:
    result: dict = {"available": False, "reports": [], "latest": None, "errors": []}
    directory = settings.data_root / BENCHMARK_DIR_NAME
    for path in _recent_json_files(directory, "*-report.json"):
        raw, error = _read_json_dict(path)
        if raw is None:
            result["errors"].append({"file": path.name, "error": error})
            continue
        summary = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
        conditions = raw.get("conditions") if isinstance(raw.get("conditions"), dict) else {}
        cases: list[dict] = []
        for item in raw.get("cases") or []:
            if not isinstance(item, dict):
                continue
            metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
            token_usage = (
                metrics.get("token_usage")
                if isinstance(metrics.get("token_usage"), dict)
                else {}
            )
            model_memory = (
                item.get("model_memory")
                if isinstance(item.get("model_memory"), dict)
                else {}
            )
            report_version = str(
                raw.get("benchmark_version")
                or conditions.get("benchmark_version")
                or "1"
            )
            tool_prompt_profile = str(
                item.get("tool_prompt_profile")
                or raw.get("tool_prompt_profile")
                or conditions.get("tool_prompt_profile")
                or "standard"
            )
            cases.append(
                {
                    "id": str(item.get("id") or ""),
                    "title": _short(item.get("title"), 120),
                    "category": str(item.get("category") or ""),
                    "model": str(item.get("model") or raw.get("model") or ""),
                    "benchmark_version": str(item.get("benchmark_version") or report_version),
                    "tool_prompt_profile": tool_prompt_profile,
                    "task_success": bool(item.get("task_success")),
                    "execution_time_ms": _number(metrics.get("execution_time_ms"), 0),
                    "inference_time_ms": _number(metrics.get("inference_time_ms"), 0),
                    "fix_attempts": int(_number(metrics.get("fix_attempts"), 0) or 0),
                    "memory_usage_mb": _number(metrics.get("memory_usage_mb"), 0.0),
                    "model_memory_usage_mb": _number(
                        metrics.get("model_memory_usage_mb"),
                        _number(model_memory.get("size_mb")),
                    ),
                    "model_memory_vram_mb": _number(
                        metrics.get("model_memory_vram_mb"),
                        _number(model_memory.get("size_vram_mb")),
                    ),
                    "failure_category": str(
                        item.get("failure_category") or metrics.get("failure_category") or "none"
                    ),
                    "tool_calling_success_rate": _number(
                        metrics.get("tool_calling_success_rate")
                    ),
                    "tests_passed": int(_number(metrics.get("tests_passed"), 0) or 0),
                    "tests_failed": int(_number(metrics.get("tests_failed"), 0) or 0),
                    "tests_errors": int(_number(metrics.get("tests_errors"), 0) or 0),
                    "auto_fix_attempted": bool(metrics.get("auto_fix_attempted")),
                    "auto_fix_succeeded": bool(metrics.get("auto_fix_succeeded")),
                    "auto_fix_failed": bool(metrics.get("auto_fix_failed")),
                    "tokens_total": int(_number(token_usage.get("total"), 0) or 0),
                    "security_violations": int(
                        _number(metrics.get("security_violations"), 0) or 0
                    ),
                    "tool_calls_total": int(
                        _number(metrics.get("tool_calls_total"), 0) or 0
                    ),
                    "tool_calls_succeeded": int(
                        _number(metrics.get("tool_calls_succeeded"), 0) or 0
                    ),
                    "tool_calls_failed": int(
                        _number(metrics.get("tool_calls_failed"), 0) or 0
                    ),
                    "invalid_tool_calls": int(
                        _number(metrics.get("invalid_tool_calls"), 0) or 0
                    ),
                    "unknown_tool_calls": int(
                        _number(metrics.get("unknown_tool_calls"), 0) or 0
                    ),
                    "repeated_fix_calls": int(
                        _number(metrics.get("repeated_fix_calls"), 0) or 0
                    ),
                    "api_compatible": bool(metrics.get("api_compatible", True)),
                    "test_integrity_ok": bool(metrics.get("test_integrity_ok", True)),
                }
            )
        failures = summary.get("failure_categories")
        failure_categories = (
            {str(key): int(_number(value, 0) or 0) for key, value in failures.items()}
            if isinstance(failures, dict)
            else {}
        )
        reports = result["reports"]
        summary_tokens = summary.get("token_usage")
        summary_tokens = summary_tokens if isinstance(summary_tokens, dict) else {}
        total_tokens = int(
            _number(summary.get("total_tokens"), 0)
            or _number(summary_tokens.get("total"), 0)
            or 0
        )
        report = {
            "prefix": path.name.removesuffix("-report.json"),
            "report_file": str(path),
            "generated_at": str(raw.get("finished_at") or raw.get("started_at") or ""),
            "model": str(raw.get("model") or conditions.get("model") or ""),
            "benchmark_version": str(
                raw.get("benchmark_version")
                or conditions.get("benchmark_version")
                or "1"
            ),
            "tool_prompt_profile": str(
                raw.get("tool_prompt_profile")
                or conditions.get("tool_prompt_profile")
                or "standard"
            ),
            "model_context_length": _number(
                (conditions.get("model_details") or {}).get("context_length")
                if isinstance(conditions.get("model_details"), dict)
                else None
            ),
            "total_tokens": total_tokens,
            "token_usage": {
                "input": int(_number(summary_tokens.get("input"), 0) or 0),
                "output": int(_number(summary_tokens.get("output"), 0) or 0),
                "total": total_tokens,
            },
            "cases_total": int(_number(summary.get("cases_total"), len(cases)) or len(cases)),
            "tasks_succeeded": int(_number(summary.get("tasks_succeeded"), 0) or 0),
            "task_success_rate": _number(summary.get("task_success_rate"), 0.0),
            "test_success_rate": _number(summary.get("test_success_rate"), 0.0),
            "average_execution_time_ms": _number(
                summary.get("average_execution_time_ms"), 0
            ),
            "average_inference_time_ms": _number(
                summary.get("average_inference_time_ms"), 0
            ),
            "total_fix_attempts": int(_number(summary.get("total_fix_attempts"), 0) or 0),
            "auto_fix_cases_attempted": int(
                _number(summary.get("auto_fix_cases_attempted"), 0) or 0
            ),
            "auto_fix_cases_succeeded": int(
                _number(summary.get("auto_fix_cases_succeeded"), 0) or 0
            ),
            "auto_fix_cases_failed": int(
                _number(summary.get("auto_fix_cases_failed"), 0) or 0
            ),
            "tool_calling_success_rate": _number(
                summary.get("tool_calling_success_rate")
            ),
            "tool_calls_total": int(_number(summary.get("tool_calls_total"), 0) or 0),
            "tool_calls_succeeded": int(
                _number(summary.get("tool_calls_succeeded"), 0) or 0
            ),
            "tool_calls_failed": int(_number(summary.get("tool_calls_failed"), 0) or 0),
            "invalid_tool_calls": int(
                _number(summary.get("invalid_tool_calls"), 0) or 0
            ),
            "unknown_tool_calls": int(
                _number(summary.get("unknown_tool_calls"), 0) or 0
            ),
            "repeated_fix_calls": int(
                _number(summary.get("repeated_fix_calls"), 0) or 0
            ),
            "memory_peak_mb": _number(summary.get("memory_peak_mb"), 0.0),
            "model_memory_peak_mb": _number(summary.get("model_memory_peak_mb")),
            "model_memory_vram_peak_mb": _number(
                summary.get("model_memory_vram_peak_mb")
            ),
            "failure_categories": failure_categories,
            "security_violations": int(
                _number(summary.get("security_violations"), 0) or 0
            ),
            "cases": cases,
        }
        reports.append(report)
        result["available"] = True
        result["latest"] = result["reports"][0]
    return result


def _review_comparisons(settings: Settings) -> dict:
    result: dict = {"available": False, "comparisons": [], "latest": None, "errors": []}
    directory = settings.data_root / "workspace"
    for path in _recent_json_files(directory, f"*{AB_REPORT_SUFFIX}"):
        raw, error = _read_json_dict(path)
        if raw is None:
            result["errors"].append({"file": path.name, "error": error})
            continue
        results = raw.get("results") if isinstance(raw.get("results"), dict) else {}
        arms: dict[str, dict] = {}
        for name in ("A", "B"):
            arm = results.get(name) if isinstance(results.get(name), dict) else {}
            metrics = arm.get("metrics") if isinstance(arm.get("metrics"), dict) else {}
            tokens = (
                metrics.get("token_usage")
                if isinstance(metrics.get("token_usage"), dict)
                else {}
            )
            default_strategy = (
                "coding_agent_only" if name == "A" else "coding_agent_multi_agent_review"
            )
            arms[name] = {
                "strategy": str(arm.get("strategy") or default_strategy),
                "test_success_rate": _number(metrics.get("test_success_rate"), 0.0),
                "tests_passed": int(_number(metrics.get("tests_passed"), 0) or 0),
                "tests_failed": int(_number(metrics.get("tests_failed"), 0) or 0),
                "tests_errors": int(_number(metrics.get("tests_errors"), 0) or 0),
                "bugs_found": int(_number(metrics.get("bugs_found"), 0) or 0),
                "review_findings": int(_number(metrics.get("review_findings"), 0) or 0),
                "security_findings": int(
                    _number(metrics.get("security_findings"), 0) or 0
                ),
                "implementation_time_ms": _number(
                    metrics.get("implementation_time_ms"), 0
                ),
                "inference_time_ms": _number(metrics.get("inference_time_ms"), 0),
                "token_total": int(_number(tokens.get("total"), 0) or 0),
                "fixes": int(_number(metrics.get("fixes"), 0) or 0),
                "statuses": " / ".join(
                    str(item) for item in metrics.get("agent_statuses") or []
                ),
            }
        deltas = raw.get("deltas") if isinstance(raw.get("deltas"), dict) else {}
        result["comparisons"].append(
            {
                "prefix": path.name.removesuffix(AB_REPORT_SUFFIX),
                "report_file": str(path),
                "generated_at": str(raw.get("generated_at") or ""),
                "model": str(raw.get("model") or ""),
                "task": _short(raw.get("task"), 160),
                "arms": arms,
                "deltas": deltas,
            }
        )
        result["available"] = True
        result["latest"] = result["comparisons"][0] if result["comparisons"] else None
    return result


def _agent_state(log: dict, *, now: datetime) -> str:
    last = log.get("last")
    if not last:
        return "未実行"
    if last.get("errors") or last.get("status") == "error":
        return "要確認"
    moment = _parse_time(last.get("timestamp"))
    if moment is not None and now - moment <= timedelta(minutes=RECENT_WINDOW_MINUTES):
        return "最近実行"
    return "待機中"


def control_center(settings: Settings, *, now: datetime | None = None) -> dict:
    moment = now or _utcnow()
    log = _agent_log(settings)
    jobs = _jobs(settings)
    approvals = _approvals(settings)
    watcher = watcher_status(settings)
    coding = _coding(settings)
    coding_log = _coding_log(settings)
    autonomous = _autonomous_tasks(settings)
    benchmark = _benchmark_reports(settings)
    review_comparisons = _review_comparisons(settings)
    execution_trace = _execution_traces(settings)
    reliability = build_reliability_dashboard(settings, now=moment)
    analytics_entries = _analytics_entries(settings)
    agent_analytics = _agent_analytics(analytics_entries)
    main_analytics = next(
        (item for item in agent_analytics if item["agent"] == "main_agent"),
        {},
    )
    coding_analytics = next(
        (item for item in agent_analytics if item["agent"] == "Local Coding Agent"),
        {},
    )
    agents = [
        {
            "name": "Main Agent",
            "role": "自然言語ルーター",
            "state": _agent_state(log, now=moment),
            "last_run": (log.get("last") or {}).get("timestamp"),
            "last_skill": (log.get("last") or {}).get("skill"),
            "read_only": (log.get("last") or {}).get("read_only"),
            "detail": (
                "読み取りは即時実行、書き込みは承認フロー経由"
                + (
                    f" / 平均 {main_analytics['avg_ms']} ms / 実行 {main_analytics['runs']} 回"
                    if main_analytics.get("avg_ms") is not None
                    else ""
                )
            ),
        },
        {
            "name": "Coding Agent",
            "role": "Issue / パッチ支援",
            "state": "待機中" if coding.get("available") else "利用不可",
            "last_run": coding_analytics.get("last_run"),
            "last_skill": coding_analytics.get("last_skill") or "local_coding_agent",
            "read_only": True,
            "detail": (
                f"branch {coding.get('branch') or '-'} / "
                f"{'クリーン' if coding.get('clean') else '未コミット変更あり'}"
                if coding.get("available")
                else coding.get("error") or "状態を取得できません"
            ),
        },
        {
            "name": "Local Coding Agent",
            "role": "Ollama コード生成・テスト修正",
            "state": (
                "要確認"
                if coding_analytics.get("errors")
                else ("最近実行" if coding_analytics.get("last_run") else "未実行")
            ),
            "last_run": coding_analytics.get("last_run"),
            "last_skill": coding_analytics.get("last_skill") or "local_coding_agent",
            "read_only": True,
            "detail": (
                f"実行 {coding_analytics.get('runs', 0)} 回 / "
                f"平均 {coding_analytics.get('avg_ms') or '-'} ms / "
                "ワークスペース内のみ"
            ),
        },
        {
            "name": "Downloads Watcher",
            "role": "講義動画の監視",
            "state": watcher.get("state") or "不明",
            "last_run": watcher.get("log_updated_at"),
            "last_skill": "lecture.pipeline",
            "read_only": True,
            "detail": f"PID {watcher.get('pid') or '-'} / 最終終了コード {watcher.get('last_exit')}",
        },
    ]
    errors: list[dict] = []
    errors.extend(
        {"source": "agent", **item} for item in log.get("errors", [])
    )
    errors.extend(
        {"source": "job", **item} for item in jobs.get("errors", [])
    )
    errors.extend(
        {"source": "approval", **item} for item in approvals.get("errors", [])
    )
    errors.extend(
        {"source": "coding", **item}
        for item in coding_log.get("recent", [])
        if item.get("errors") or item.get("status") in FAILURE_STATUSES
    )
    return {
        "generated_at": moment.isoformat(timespec="seconds"),
        "agents": agents,
        "jobs": jobs,
        "approvals": approvals,
        "watcher": watcher,
        "coding": coding,
        "history": log.get("recent", []),
        "coding_history": coding_log.get("recent", [])[:HISTORY_LIMIT],
        "agent_analytics": agent_analytics,
        "skill_history": _skill_history(analytics_entries),
        "error_categories": _error_categories(analytics_entries),
        "tool_calling": _tool_calling(analytics_entries),
        "model_usage": _model_usage(analytics_entries),
        "autonomous": autonomous,
        "autonomous_tasks": autonomous.get("tasks", []),
        "current_tasks": autonomous.get("current", []),
        "reviews": autonomous.get("reviews", []),
        "pending_approvals": approvals.get("pending", []),
        "errors": errors[:HISTORY_LIMIT],
        "running_jobs": jobs.get("active_jobs", []),
        "benchmark": benchmark,
        "benchmark_reports": benchmark.get("reports", []),
        "benchmark_latest": benchmark.get("latest"),
        "review_comparisons": review_comparisons.get("comparisons", []),
        "review_comparison_latest": review_comparisons.get("latest"),
        "execution_traces": execution_trace.get("traces", []),
        "execution_trace_models": execution_trace.get("models", []),
        "execution_trace_meta": {
            "available": execution_trace.get("available", False),
            "event_count": execution_trace.get("event_count", 0),
            "skipped": execution_trace.get("skipped", 0),
            "error": execution_trace.get("error"),
        },
        "reliability": reliability,
        "reliability_patterns": reliability.get("patterns", []),
        "improvement_candidates": reliability.get("improvement_candidates", []),
        "improvement_results": reliability.get("improvement_results", []),
    }

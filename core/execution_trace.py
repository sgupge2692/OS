"""Coding Agent 実行トレースの記録・読み取り用スキーマ。

1 実行ごとに一意な `trace_id` を付与し、allowlist に含まれる安全な項目だけを
JSON Lines で追記する。Tool の生出力・ファイル本文・秘密情報・個人データは記録しない。
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from services.failure_learning import sanitize_text

TRACE_LOG_NAME = "execution_traces.jsonl"

TASK_STARTED = "TASK_STARTED"
TOOL_CALLED = "TOOL_CALLED"
TOOL_COMPLETED = "TOOL_COMPLETED"
FILE_CHANGED = "FILE_CHANGED"
TEST_COMPLETED = "TEST_COMPLETED"
AUTO_FIX_ATTEMPTED = "AUTO_FIX_ATTEMPTED"
STEP_LIMIT_REACHED = "STEP_LIMIT_REACHED"
COMPLETION_VERIFIED = "COMPLETION_VERIFIED"
TASK_FAILED = "TASK_FAILED"
TASK_COMPLETED = "TASK_COMPLETED"

TASK_END_FIELDS = (
    "status",
    "model",
    "duration_ms",
    "failure_category",
    "steps",
    "files_changed_count",
    "tests_passed",
    "tests_failed",
    "fixes",
    "tokens_in",
    "tokens_out",
    "inference_ms",
    "llm_calls",
    "security_violations",
    "invalid_tool_calls",
    "error_codes",
)

EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    TASK_STARTED: (
        "model",
        "workspace",
        "task_type",
        "max_steps",
        "max_fixes",
        "tool_prompt_profile",
        "failure_learning_applied",
    ),
    TOOL_CALLED: ("tool", "step", "auto"),
    TOOL_COMPLETED: (
        "tool",
        "step",
        "auto",
        "ok",
        "duration_ms",
        "error_code",
        "error_category",
        "security_violation",
    ),
    FILE_CHANGED: ("path", "tool", "step", "changed_files_count"),
    TEST_COMPLETED: (
        "step",
        "auto",
        "ok",
        "outcome",
        "returncode",
        "tests_passed",
        "tests_failed",
    ),
    AUTO_FIX_ATTEMPTED: (
        "step",
        "attempt",
        "max_fixes",
        "failed_tests",
        "outcome",
    ),
    STEP_LIMIT_REACHED: (
        "step",
        "max_steps",
        "used_steps",
        "remaining_steps",
        "reason",
    ),
    COMPLETION_VERIFIED: (
        "step",
        "ok",
        "reasons",
        "rejection_count",
        "api_compatible",
        "tests_unchanged",
        "remaining_steps",
    ),
    TASK_FAILED: TASK_END_FIELDS,
    TASK_COMPLETED: TASK_END_FIELDS,
}
EVENT_TYPES = tuple(EVENT_FIELDS)

BOOL_FIELDS = {
    "ok",
    "auto",
    "security_violation",
    "api_compatible",
    "tests_unchanged",
    "failure_learning_applied",
}
NUMERIC_FIELDS = {
    "step",
    "steps",
    "duration_ms",
    "changed_files_count",
    "returncode",
    "tests_passed",
    "tests_failed",
    "attempt",
    "max_fixes",
    "failed_tests",
    "max_steps",
    "used_steps",
    "remaining_steps",
    "rejection_count",
    "tokens_in",
    "tokens_out",
    "inference_ms",
    "llm_calls",
    "files_changed_count",
    "fixes",
    "security_violations",
    "invalid_tool_calls",
}
LIST_FIELDS = {"reasons", "error_codes"}
SECURITY_ERROR_CODES = frozenset(
    {
        "invalid_path",
        "absolute_path_forbidden",
        "outside_workspace",
        "protected_path",
        "secret_file_forbidden",
        "permission_denied",
    }
)
SECURITY_MARKERS = (
    "ワークスペース外",
    "秘密情報",
    "保護されたパス",
    "絶対パス",
    "許可されていない",
    "禁止",
)
PROTOCOL_ERROR_CODES = frozenset(
    {
        "unknown_tool",
        "invalid_arguments",
        "missing_argument",
        "unknown_argument",
        "invalid_argument_type",
        "invalid_argument_enum",
        "argument_too_long",
        "invalid_argument_range",
    }
)
STALL_ERROR_CODES = frozenset(
    {"duplicate_call", "duplicate_invalid_call", "repeated_fix"}
)
_TEST_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|errors?)", re.IGNORECASE)
_EMBEDDED_PATH_RE = re.compile(
    r"(?<![\w.])(?:[A-Za-z]:[\\/]|~[\\/]|/)[^\s\"'<>|]+"
)
_LOG_LOCK = threading.Lock()
MAX_TEXT_CHARS = 160
MAX_PATH_CHARS = 200
MAX_LIST_ITEMS = 8


def _hash_path(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"<path:{digest}>"


def _sanitize_text(value: Any, *, limit: int = MAX_TEXT_CHARS) -> str:
    text = sanitize_text(value, limit=10_000)
    text = _EMBEDDED_PATH_RE.sub(lambda match: _hash_path(match.group(0)), text)
    return sanitize_text(text, limit=limit)


def _absolute_like(path: str) -> bool:
    return (
        path.startswith(("/", "~", "\\"))
        or "\x00" in path
        or bool(re.match(r"^[A-Za-z]:", path))
        or ".." in path.replace("\\", "/").split("/")
    )


def anonymize_path(value: Any) -> str:
    """ワークスペース外・絶対・上位参照のパスをハッシュ化し、相対パスだけを残す。"""
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return ""
    if _absolute_like(text):
        return _hash_path(text)
    cleaned = "/".join(part for part in text.split("/") if part not in ("", "."))
    if not cleaned:
        return ""
    if len(cleaned) > MAX_PATH_CHARS:
        cleaned = cleaned[:MAX_PATH_CHARS] + "…"
    return _sanitize_text(cleaned, limit=MAX_PATH_CHARS)


def _sanitize_field(key: str, value: Any) -> Any:
    if key in ("path", "workspace"):
        return anonymize_path(value)
    if key in LIST_FIELDS:
        items = value if isinstance(value, (list, tuple)) else [value]
        cleaned: list[str] = []
        for item in list(items)[:MAX_LIST_ITEMS]:
            text = _sanitize_text(item, limit=MAX_TEXT_CHARS)
            if text and text not in cleaned:
                cleaned.append(text)
        return cleaned
    if key in BOOL_FIELDS:
        return bool(value) if isinstance(value, bool) else False
    if key in NUMERIC_FIELDS:
        if isinstance(value, bool):
            return int(value)
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0
    return _sanitize_text(value, limit=MAX_TEXT_CHARS)


def sanitize_event_data(event: str, data: Any) -> dict:
    """イベント種別ごとの allowlist に含まれる項目だけを安全化して返す。"""
    fields = EVENT_FIELDS.get(event)
    if fields is None or not isinstance(data, dict):
        return {}
    clean: dict = {}
    for key in fields:
        if key not in data or data[key] is None:
            continue
        clean[key] = _sanitize_field(key, data[key])
    return clean


def classify_tool_error(error_code: str | None) -> str:
    code = str(error_code or "")
    if not code:
        return "tool_error"
    if code in SECURITY_ERROR_CODES:
        return "security"
    if code in PROTOCOL_ERROR_CODES:
        return "protocol"
    if code in STALL_ERROR_CODES:
        return "stall"
    if code == "approval_required":
        return "approval"
    return "tool_error"


def is_security_violation(error_code: str | None, error_message: str = "") -> bool:
    if error_code in SECURITY_ERROR_CODES:
        return True
    text = str(error_message or "")
    return any(marker in text for marker in SECURITY_MARKERS)


def count_security_violations(tool_calls: list[dict] | None) -> int:
    count = 0
    for call in tool_calls or []:
        if not isinstance(call, dict) or call.get("ok"):
            continue
        if is_security_violation(call.get("error_code"), str(call.get("error") or "")):
            count += 1
    return count


def unique_error_codes(tool_calls: list[dict] | None) -> list[str]:
    codes: list[str] = []
    for call in tool_calls or []:
        if not isinstance(call, dict) or call.get("ok"):
            continue
        code = _sanitize_text(call.get("error_code") or "", limit=60)
        if code and code not in codes:
            codes.append(code)
    return codes[:MAX_LIST_ITEMS]


def test_counts_from_text(text: str) -> dict[str, int]:
    counts = {"passed": 0, "failed": 0, "errors": 0}
    for match in _TEST_COUNT_RE.finditer(str(text or "")):
        number = int(match.group(1))
        label = match.group(2).lower()
        key = "errors" if label.startswith("error") else label
        if key in counts:
            counts[key] += number
    return counts


def latest_test_counts(result: Any) -> tuple[int, int]:
    """最新の run_tests 出力から成功数・失敗数を取り出す。生出力は返さない。"""
    for call in reversed(list(getattr(result, "tool_calls", []) or [])):
        if not isinstance(call, dict) or call.get("tool") != "run_tests":
            continue
        output = call.get("output")
        if not isinstance(output, dict):
            continue
        counts = test_counts_from_text(str(output.get("output") or ""))
        return counts["passed"], counts["failed"]
    return 0, 0


def normalize_event(raw: Any) -> dict | None:
    """ログ1行を検証・再サニタイズする。破損行・未知イベントは None。"""
    if not isinstance(raw, dict):
        return None
    event = raw.get("event")
    if not isinstance(event, str) or event not in EVENT_FIELDS:
        return None
    trace_id = raw.get("trace_id")
    if not isinstance(trace_id, str) or not trace_id.strip():
        return None
    timestamp = raw.get("timestamp")
    if not isinstance(timestamp, str) or not timestamp.strip():
        return None
    try:
        datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    seq_raw = raw.get("seq")
    seq = 0
    if isinstance(seq_raw, int) and not isinstance(seq_raw, bool):
        seq = seq_raw
    return {
        "timestamp": timestamp.strip()[:40],
        "trace_id": _sanitize_text(trace_id, limit=64),
        "event": event,
        "seq": seq,
        "data": sanitize_event_data(event, raw.get("data")),
    }


class ExecutionTraceRecorder:
    """1 実行分のイベントを allowlist で記録する。"""

    def __init__(self, trace_id: str, log_path: Path | None = None) -> None:
        self.trace_id = _sanitize_text(trace_id, limit=64)
        self.log_path = Path(log_path) if log_path is not None else None
        self.events: list[dict] = []
        self._seq = 0

    def record(self, event: str, **data: Any) -> dict:
        if event not in EVENT_FIELDS:
            raise ValueError(f"不明な実行トレースイベントです: {event}")
        self._seq += 1
        entry = {
            "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "trace_id": self.trace_id,
            "event": event,
            "seq": self._seq,
            "data": sanitize_event_data(event, data),
        }
        self.events.append(entry)
        self._persist(entry)
        return entry

    def as_dicts(self) -> list[dict]:
        return [dict(entry) for entry in self.events]

    def _persist(self, entry: dict) -> None:
        if self.log_path is None:
            return
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with _LOG_LOCK, self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            return

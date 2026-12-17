"""Main Agent の実行ログ。

個人データを外部送信せず、ローカルに JSON Lines で追記する。
payload は記録せず、入力・意図・Skill・状態・時刻だけを残す。
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path

from core.config import Settings
from core.skill import SkillSpec

_LOCK = threading.Lock()


def log_path(settings: Settings) -> Path:
    return settings.log_file.parent / "agent_executions.jsonl"


def record_execution(
    settings: Settings,
    *,
    query: str,
    intent: str | None,
    skill: str | None,
    read_only: bool,
    status: str,
    message: str,
    errors: list[str] | None = None,
    trace_id: str = "",
    spec: SkillSpec | None = None,
    agent: str = "main_agent",
    duration_ms: int | None = None,
    model: str | None = None,
    tool_calls: list[dict] | None = None,
) -> Path:
    path = log_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": datetime.now(UTC).isoformat(),
        "query": query[:500],
        "intent": intent,
        "skill": skill,
        "skill_version": spec.version if spec else None,
        "read_only": read_only,
        "status": status,
        "message": message,
        "errors": list(errors or []),
        "trace_id": trace_id,
        "agent": agent,
        "duration_ms": duration_ms,
        "model": model,
        "tool_calls": list(tool_calls or []),
    }
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with _LOCK, path.open("a", encoding="utf-8") as handle:
        handle.write(line)
    return path

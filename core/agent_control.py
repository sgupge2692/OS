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
from core.state import ACTIVE_STATUSES
from core.state import STATUSES as JOB_STATUSES
from services.downloads_watcher import watcher_status

AGENT_LOG_NAME = "agent_executions.jsonl"
OPERATIONS_DB_NAME = "gui_operations.db"
PENDING_STATUSES = ("DRAFT", "PREVIEWED", "PREVIEW_STALE", "APPROVED", "EXECUTING")
ERROR_STATUSES = ("FAILED", "EXECUTION_UNKNOWN")
HISTORY_LIMIT = 20
RECENT_WINDOW_MINUTES = 5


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
    agents = [
        {
            "name": "Main Agent",
            "role": "自然言語ルーター",
            "state": _agent_state(log, now=moment),
            "last_run": (log.get("last") or {}).get("timestamp"),
            "last_skill": (log.get("last") or {}).get("skill"),
            "read_only": (log.get("last") or {}).get("read_only"),
            "detail": "読み取りは即時実行、書き込みは承認フロー経由",
        },
        {
            "name": "Coding Agent",
            "role": "Issue / パッチ支援",
            "state": "待機中" if coding.get("available") else "利用不可",
            "last_run": None,
            "last_skill": None,
            "read_only": True,
            "detail": (
                f"branch {coding.get('branch') or '-'} / "
                f"{'クリーン' if coding.get('clean') else '未コミット変更あり'}"
                if coding.get("available")
                else coding.get("error") or "状態を取得できません"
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
    return {
        "generated_at": moment.isoformat(timespec="seconds"),
        "agents": agents,
        "jobs": jobs,
        "approvals": approvals,
        "watcher": watcher,
        "coding": coding,
        "history": log.get("recent", []),
        "errors": errors[:HISTORY_LIMIT],
        "running_jobs": jobs.get("active_jobs", []),
    }

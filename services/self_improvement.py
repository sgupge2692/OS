"""Self-Improvement Development Loop の状態管理と段階実行。"""

from __future__ import annotations

import contextlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Unix platforms
    fcntl = None  # type: ignore[assignment]

from core.config import Settings
from core.failure_patterns import detect_failure_patterns
from core.improvement_issues import generate_improvement_issues
from core.reliability_analytics import build_reliability_report

STAGE_NAMES = (
    "execution_trace",
    "failure_patterns",
    "reliability_analytics",
    "improvement_proposal",
    "approval",
    "coding_agent",
    "tests",
    "review",
    "pr",
    "benchmark_comparison",
)
DEFAULT_WINDOW_DAYS = 30
DEFAULT_LIMIT = 10
STATE_DIR_NAME = "self_improvement"
RUNS_DIR_NAME = "runs"
STATE_VERSION = 1


class SelfImprovementError(Exception):
    """Self-Improvement run の前提・状態エラー。"""


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", str(value or "")).strip("-")
    return cleaned[:120] or "self-improvement"


def _runs_dir(settings: Settings) -> Path:
    return settings.data_root / STATE_DIR_NAME / RUNS_DIR_NAME


def _run_path(settings: Settings, run_id: str) -> Path:
    return _runs_dir(settings) / f"{_safe_id(run_id)}.json"


@contextlib.contextmanager
def _run_lock(settings: Settings, run_id: str):
    """同一 run への同時書き込みを排他し、状態の取り違えを防ぐ。"""
    path = _run_path(settings, run_id).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SelfImprovementError(
                    f"Self-Improvement run は既に実行中です: {run_id}"
                ) from exc
        yield
    finally:
        if fcntl is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _save_state(settings: Settings, state: dict) -> Path:
    path = _run_path(settings, state["run_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _utcnow()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)
    return path


def load_self_improvement_run(settings: Settings, run_id: str) -> dict:
    path = _run_path(settings, run_id)
    if not path.is_file():
        raise SelfImprovementError(f"Self-Improvement run が見つかりません: {run_id}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SelfImprovementError(
            f"Self-Improvement run を読み込めません: {run_id}"
        ) from exc
    if not isinstance(raw, dict) or raw.get("run_id") != _safe_id(run_id):
        raise SelfImprovementError(f"Self-Improvement run の形式が不正です: {run_id}")
    return raw


def list_self_improvement_runs(
    settings: Settings, *, limit: int = DEFAULT_LIMIT
) -> list[dict]:
    if limit < 1:
        return []
    directory = _runs_dir(settings)
    if not directory.is_dir():
        return []
    runs: list[dict] = []
    for path in directory.glob("*.json"):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict) and raw.get("run_id"):
            runs.append(raw)
    runs.sort(
        key=lambda item: (str(item.get("updated_at") or ""), str(item.get("run_id"))),
        reverse=True,
    )
    return runs[:limit]


def _stage(
    name: str,
    status: str,
    *,
    started_at: str | None = None,
    detail: dict | None = None,
) -> dict:
    return {
        "name": name,
        "status": status,
        "started_at": started_at,
        "finished_at": _utcnow() if status in {"ok", "failed", "blocked", "skipped"} else None,
        "detail": detail or {},
    }


def _new_state(
    *,
    run_id: str,
    proposal: dict,
    window_days: int,
    now: datetime,
    pattern: dict | None,
    report: dict,
    traces_scanned: int,
    failures_scanned: int,
) -> dict:
    created_at = now.isoformat(timespec="seconds")
    return {
        "version": STATE_VERSION,
        "run_id": run_id,
        "proposal_id": proposal.get("id"),
        "status": "awaiting_approval",
        "stage": "approval",
        "window_days": window_days,
        "created_at": created_at,
        "updated_at": created_at,
        "proposal": proposal,
        "pattern": {
            "id": (pattern or {}).get("id"),
            "title": (pattern or {}).get("title"),
            "severity": (pattern or {}).get("severity"),
            "count": (pattern or {}).get("count", 0),
            "trace_ids": list((pattern or {}).get("trace_ids") or []),
        },
        "reliability": {
            "window_days": report.get("window_days"),
            "metrics": report.get("metrics") or {},
            "sample": report.get("sample") or {},
            "trends": report.get("trends") or {},
        },
        "stages": [
            _stage(
                "execution_trace",
                "ok",
                started_at=created_at,
                detail={
                    "traces_scanned": traces_scanned,
                    "failure_records_scanned": failures_scanned,
                    "read_only": True,
                },
            ),
            _stage(
                "failure_patterns",
                "ok",
                started_at=created_at,
                detail={
                    "pattern_id": (pattern or {}).get("id"),
                    "count": (pattern or {}).get("count", 0),
                },
            ),
            _stage(
                "reliability_analytics",
                "ok",
                started_at=created_at,
                detail={
                    "task_success_rate": (report.get("metrics") or {}).get(
                        "task_success_rate"
                    ),
                    "trend_available": (report.get("trends") or {}).get("available"),
                },
            ),
            _stage(
                "improvement_proposal",
                "ok",
                started_at=created_at,
                detail={
                    "title": proposal.get("title"),
                    "priority": proposal.get("priority"),
                    "draft_only": True,
                },
            ),
            _stage(
                "approval",
                "awaiting",
                started_at=created_at,
                detail={
                    "operation_id": None,
                    "decision": None,
                    "requires_user_approval": True,
                    "github_issue_created": False,
                },
            ),
            *[
                _stage(name, "pending", detail={"reason": "approval_pending"})
                for name in STAGE_NAMES[5:]
            ],
        ],
        "approval": {
            "operation_id": None,
            "status": "pending",
            "decision": None,
        },
        "coding": None,
        "tests": None,
        "review": None,
        "pr": None,
        "benchmark_comparison": None,
        "regression_guard": None,
        "history": None,
        "safety": {
            "read_only_analysis": True,
            "requires_user_approval": True,
            "github_issue_created": False,
            "external_publish": False,
            "production_deploy": False,
            "paid_api": False,
        },
    }


def run_self_improvement(
    settings: Settings,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    now: datetime | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """分析から改善提案・承認待ちまでを実行し、run 状態を保存する。"""
    days = int(window_days)
    if days < 1 or days > 365:
        raise SelfImprovementError("window_days は 1〜365 の範囲で指定してください")
    if limit < 1:
        raise SelfImprovementError("limit は 1 以上を指定してください")
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    report = build_reliability_report(settings, window_days=days, now=moment)
    patterns = detect_failure_patterns(settings, window_days=days, now=moment)
    proposals = generate_improvement_issues(
        settings, window_days=days, now=moment
    )
    pattern_by_id = {
        str(item.get("id")): item for item in patterns.get("patterns") or []
    }
    runs: list[dict] = []
    for proposal in proposals.get("issues") or []:
        if proposal.get("is_duplicate"):
            continue
        proposal_id = _safe_id(str(proposal.get("id") or "improvement"))
        run_id = f"{proposal_id}-{moment.strftime('%Y%m%d-%H%M')}"
        with _run_lock(settings, run_id):
            path = _run_path(settings, run_id)
            state = None
            if path.is_file():
                try:
                    state = load_self_improvement_run(settings, run_id)
                except SelfImprovementError:
                    state = None
            if state is None:
                state = _new_state(
                    run_id=run_id,
                    proposal=proposal,
                    window_days=days,
                    now=moment,
                    pattern=pattern_by_id.get(str(proposal.get("pattern_id"))),
                    report=report,
                    traces_scanned=int(patterns.get("traces_scanned") or 0),
                    failures_scanned=int(patterns.get("failure_records_scanned") or 0),
                )
                _save_state(settings, state)
            runs.append(state)
        if len(runs) >= limit:
            break
    return {
        "generated_at": moment.isoformat(),
        "read_only_analysis": True,
        "window_days": days,
        "run_count": len(runs),
        "awaiting_approval": sum(
            1 for item in runs if item.get("status") == "awaiting_approval"
        ),
        "runs": runs,
        "github_creation_enabled": False,
        "state_dir": str(_runs_dir(settings)),
    }


def resume_self_improvement(
    settings: Settings,
    run_id: str,
    *,
    now: datetime | None = None,
) -> dict:
    """保存済み run を検証し、未実行の分析段階だけ安全に補完する。"""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    if not _run_path(settings, run_id).is_file():
        raise SelfImprovementError(f"Self-Improvement run が見つかりません: {run_id}")
    with _run_lock(settings, run_id):
        state = load_self_improvement_run(settings, run_id)
        if state.get("status") in {"rejected", "cancelled", "completed"}:
            return state
        proposal = state.get("proposal") or {}
        if not proposal.get("id"):
            state["status"] = "blocked"
            state["stage"] = "improvement_proposal"
            _save_state(settings, state)
            raise SelfImprovementError("保存済み run に改善提案がありません")
        existing = {item.get("name"): item for item in state.get("stages") or []}
        for name in STAGE_NAMES[:4]:
            item = existing.get(name)
            if item is None:
                state.setdefault("stages", []).append(
                    _stage(name, "skipped", detail={"reason": "resume_missing_stage"})
                )
            elif item.get("status") == "failed":
                item["status"] = "skipped"
                item["finished_at"] = _utcnow()
                item["detail"] = {
                    "reason": "resume_skipped_failed_analysis",
                    "previous_detail": item.get("detail") or {},
                }
        state["resumed_at"] = moment.isoformat()
        _save_state(settings, state)
        return state

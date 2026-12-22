"""Self-Improvement Development Loop の状態管理と段階実行。"""

from __future__ import annotations

import contextlib
import hashlib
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
ACCEPT_KIND = "self_improve.accept"
REJECT_KIND = "self_improve.reject"
ADDITIONAL_APPROVAL_KIND = "self_improve.additional_approve"
SELF_IMPROVEMENT_KINDS = (ACCEPT_KIND, REJECT_KIND, ADDITIONAL_APPROVAL_KIND)
APPROVED_STATUS = "approved"
READY_STATUS = "ready_for_implementation"
REJECTED_STATUS = "rejected"
HIGH_RISK_KEYWORDS = (
    "deploy",
    "production",
    "release",
    "force push",
    "delete",
    "本番",
    "公開",
    "削除",
    "権限",
    "認証",
    "セキュリティ",
    "有料",
)
CHANGE_SCOPES: dict[str, list[str]] = {
    "repeated_tool_call": [
        "重複 Tool 呼び出しガード（Tool 実行前チェック）",
        "エージェントの Tool 実行ループとプロンプト",
        "回帰テスト",
    ],
    "final_tool_misuse": [
        "終了応答 final の正規化と Tool 検証",
        "Tool Registry / 完了検証",
        "回帰テスト",
    ],
    "api_compatibility_violation": [
        "公開 API 契約チェック",
        "完了検証の互換性判定",
        "回帰テスト",
    ],
    "max_steps_reached": [
        "Step Budget のチェックポイント・再計画",
        "エージェント実行ループ",
        "回帰テスト",
    ],
    "completion_without_file_edit": [
        "完了検証の必須ファイル変更判定",
        "エージェント実行ループ",
        "回帰テスト",
    ],
    "test_failure_incomplete_fix": [
        "テスト失敗分析と再テスト判定",
        "完了検証",
        "回帰テスト",
    ],
}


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
            "decided_at": None,
        },
        "additional_approval": None,
        "transitions": [],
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


def proposal_fingerprint(proposal: dict) -> str:
    """改善提案の同一性を検証するための指紋（秘密情報は含めない）。"""
    canonical = json.dumps(
        proposal or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def approval_payload_for_run(state: dict) -> dict:
    """承認操作の payload。run・提案 ID・提案内容の指紋で対象を固定する。"""
    proposal = state.get("proposal") or {}
    return {
        "run_id": str(state.get("run_id") or ""),
        "proposal_id": str(proposal.get("id") or ""),
        "proposal_hash": proposal_fingerprint(proposal),
    }


def assess_self_improvement_risk(state: dict) -> dict:
    proposal = state.get("proposal") or {}
    pattern = state.get("pattern") or {}
    source = proposal.get("source") or {}
    priority = str(proposal.get("priority") or "medium")
    severity = str(pattern.get("severity") or source.get("severity") or "medium")
    text = " ".join(
        str(proposal.get(key) or "")
        for key in ("title", "overview", "suspected_cause", "proposed_improvement")
    ).lower()
    matched = [keyword for keyword in HIGH_RISK_KEYWORDS if keyword in text]
    reasons: list[str] = []
    level = "low"
    if priority == "high" or severity == "high":
        level = "high"
        reasons.append(f"priority={priority} / severity={severity}")
    elif priority == "medium" or severity == "medium":
        level = "medium"
        reasons.append(f"priority={priority} / severity={severity}")
    else:
        reasons.append(f"priority={priority} / severity={severity}")
    if matched:
        level = "high"
        reasons.append(f"高リスクキーワード: {', '.join(matched)}")
    return {
        "level": level,
        "requires_additional_approval": level == "high",
        "reasons": reasons,
        "high_risk_keywords": matched,
    }


def expected_change_scope(state: dict) -> list[str]:
    proposal = state.get("proposal") or {}
    pattern_id = str(
        proposal.get("pattern_id") or (state.get("pattern") or {}).get("id") or ""
    )
    scope = CHANGE_SCOPES.get(pattern_id)
    if scope:
        return list(scope)
    category = str((proposal.get("source") or {}).get("category") or "other")
    return [
        f"{category} の失敗パターンに対応する実行ロジック・検証",
        "関連するプロンプトまたは設定",
        "回帰テスト",
    ]


def build_improvement_approval_view(state: dict) -> dict:
    """Approval Center で確認する改善案の表示項目を返す。"""
    proposal = state.get("proposal") or {}
    pattern = state.get("pattern") or {}
    risk = assess_self_improvement_risk(state)
    return {
        "run_id": state.get("run_id"),
        "status": state.get("status"),
        "stage": state.get("stage"),
        "proposal_id": proposal.get("id"),
        "proposal_hash": proposal_fingerprint(proposal),
        "pattern_id": proposal.get("pattern_id") or pattern.get("id"),
        "title": proposal.get("title"),
        "priority": proposal.get("priority"),
        "priority_reason": proposal.get("priority_reason"),
        "overview": proposal.get("overview"),
        "problem_summary": proposal.get("overview"),
        "occurrence_count": proposal.get("occurrence_count", pattern.get("count", 0)),
        "trace_ids": list(proposal.get("trace_ids") or []),
        "trace_ids_truncated": bool(proposal.get("trace_ids_truncated")),
        "reproduction_conditions": list(proposal.get("reproduction_conditions") or []),
        "suspected_cause": proposal.get("suspected_cause"),
        "proposed_improvement": proposal.get("proposed_improvement"),
        "risk": risk,
        "acceptance_criteria": list(proposal.get("acceptance_criteria") or []),
        "expected_change_scope": expected_change_scope(state),
        "approval": dict(state.get("approval") or {}),
        "additional_approval": state.get("additional_approval"),
        "safety": dict(state.get("safety") or {}),
    }


def _stage_entry(state: dict, name: str) -> dict | None:
    for item in state.get("stages") or []:
        if isinstance(item, dict) and item.get("name") == name:
            return item
    return None


def _append_transition(
    state: dict,
    before: str,
    after: str,
    *,
    decision: str,
    operation_id: str | None,
    at: str,
) -> None:
    transitions = state.get("transitions")
    if not isinstance(transitions, list):
        transitions = []
        state["transitions"] = transitions
    transitions.append(
        {
            "from": before,
            "to": after,
            "decision": decision,
            "operation_id": operation_id,
            "at": at,
        }
    )


def validate_self_improvement_target(state: dict, payload: dict, kind: str) -> None:
    if kind not in SELF_IMPROVEMENT_KINDS:
        raise SelfImprovementError(f"未対応の自己改善操作です: {kind}")
    if str(payload.get("run_id") or "") != str(state.get("run_id") or ""):
        raise SelfImprovementError("承認対象の run_id が一致しません")
    proposal = state.get("proposal") or {}
    proposal_id = str(proposal.get("id") or "")
    if not proposal_id or str(payload.get("proposal_id") or "") != proposal_id:
        raise SelfImprovementError("承認対象の改善提案が一致しません")
    if str(payload.get("proposal_hash") or "") != proposal_fingerprint(proposal):
        raise SelfImprovementError("承認対象の改善提案が変更されています")
    status = str(state.get("status") or "")
    if kind in (ACCEPT_KIND, REJECT_KIND):
        if status != "awaiting_approval":
            raise SelfImprovementError(f"承認待ちではありません: {status}")
        return
    additional = state.get("additional_approval") or {}
    if status != APPROVED_STATUS:
        raise SelfImprovementError(f"追加承認の対象ではありません: {status}")
    if not additional.get("required") or additional.get("status") != "pending":
        raise SelfImprovementError("追加承認は不要または承認済みです")


def apply_self_improvement_operation(
    settings: Settings,
    kind: str,
    payload: dict,
    *,
    operation_id: str | None = None,
    now: datetime | None = None,
) -> dict:
    """採用・拒否・高リスク追加承認を run 状態へ安全に反映する。"""
    if kind not in SELF_IMPROVEMENT_KINDS:
        raise SelfImprovementError(f"未対応の自己改善操作です: {kind}")
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        raise SelfImprovementError("run_id が指定されていません")
    if not _run_path(settings, run_id).is_file():
        raise SelfImprovementError(f"Self-Improvement run が見つかりません: {run_id}")
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    stamp = moment.isoformat(timespec="seconds")
    with _run_lock(settings, run_id):
        state = load_self_improvement_run(settings, run_id)
        validate_self_improvement_target(state, payload, kind)
        approval = state.get("approval")
        if not isinstance(approval, dict):
            approval = {}
            state["approval"] = approval
        if kind == ACCEPT_KIND:
            risk = assess_self_improvement_risk(state)
            state["status"] = APPROVED_STATUS
            approval.update(
                {
                    "operation_id": operation_id,
                    "status": "approved",
                    "decision": "accepted",
                    "decided_at": stamp,
                }
            )
            stage = _stage_entry(state, "approval")
            if stage is not None:
                stage["status"] = "ok"
                stage["finished_at"] = stamp
                stage["detail"] = {
                    "operation_id": operation_id,
                    "decision": "accepted",
                    "requires_user_approval": True,
                    "github_issue_created": False,
                    "risk_level": risk["level"],
                    "requires_additional_approval": risk["requires_additional_approval"],
                }
            _append_transition(
                state,
                "awaiting_approval",
                APPROVED_STATUS,
                decision="accepted",
                operation_id=operation_id,
                at=stamp,
            )
            state["additional_approval"] = {
                "required": risk["requires_additional_approval"],
                "status": "pending"
                if risk["requires_additional_approval"]
                else "not_required",
                "risk": risk["level"],
                "reasons": risk["reasons"],
                "operation_id": None,
                "decided_at": None,
            }
            if not risk["requires_additional_approval"]:
                state["status"] = READY_STATUS
                _append_transition(
                    state,
                    APPROVED_STATUS,
                    READY_STATUS,
                    decision="accepted",
                    operation_id=operation_id,
                    at=stamp,
                )
        elif kind == REJECT_KIND:
            state["status"] = REJECTED_STATUS
            approval.update(
                {
                    "operation_id": operation_id,
                    "status": "rejected",
                    "decision": "rejected",
                    "decided_at": stamp,
                }
            )
            stage = _stage_entry(state, "approval")
            if stage is not None:
                stage["status"] = "rejected"
                stage["finished_at"] = stamp
                stage["detail"] = {
                    "operation_id": operation_id,
                    "decision": "rejected",
                    "requires_user_approval": True,
                    "github_issue_created": False,
                }
            for item in state.get("stages") or []:
                if isinstance(item, dict) and item.get("name") in STAGE_NAMES[5:]:
                    item["status"] = "blocked"
                    item["finished_at"] = stamp
                    item["detail"] = {
                        "reason": "proposal_rejected",
                        "operation_id": operation_id,
                    }
            _append_transition(
                state,
                "awaiting_approval",
                REJECTED_STATUS,
                decision="rejected",
                operation_id=operation_id,
                at=stamp,
            )
        else:
            additional = state.get("additional_approval")
            if not isinstance(additional, dict):
                additional = {}
                state["additional_approval"] = additional
            additional.update(
                {
                    "required": True,
                    "status": "approved",
                    "operation_id": operation_id,
                    "decided_at": stamp,
                }
            )
            state["status"] = READY_STATUS
            stage = _stage_entry(state, "approval")
            if stage is not None:
                detail = dict(stage.get("detail") or {})
                detail["additional_approval_granted"] = True
                detail["additional_approval_operation_id"] = operation_id
                stage["detail"] = detail
            _append_transition(
                state,
                APPROVED_STATUS,
                READY_STATUS,
                decision="additional_approved",
                operation_id=operation_id,
                at=stamp,
            )
        _save_state(settings, state)
        return state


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

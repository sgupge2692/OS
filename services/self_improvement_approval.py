"""Self-Improvement Approval Integration の操作ヘルパー。

既存の Approval-first Write（プレビュー・承認トークン・監査）を再利用し、
自己改善 run の採用・拒否・高リスク追加承認を実行する。
"""

from __future__ import annotations

import uuid

from core.config import Settings
from core.gui_write import GuiWriteStore
from services.approval_flow import ApprovalError, ApprovalFlow
from services.self_improvement import (
    ACCEPT_KIND,
    ADDITIONAL_APPROVAL_KIND,
    FIX_EXECUTE_KIND,
    REJECT_KIND,
    SelfImprovementError,
    approval_payload_for_run,
    load_self_improvement_run,
)

DEFAULT_APPROVAL_SESSION = "self-improvement"
DECISION_KINDS = {
    "accept": ACCEPT_KIND,
    "accepted": ACCEPT_KIND,
    "reject": REJECT_KIND,
    "rejected": REJECT_KIND,
}


def _store(settings: Settings) -> GuiWriteStore:
    return GuiWriteStore(settings.data_root / "gui_operations.db")


def _flow(
    settings: Settings,
    store: GuiWriteStore,
    flow: ApprovalFlow | None,
) -> ApprovalFlow:
    return flow or ApprovalFlow(settings, store=store, dry_run=True)


def _written_run(result: dict) -> dict | None:
    execution_result = result.get("result")
    if not isinstance(execution_result, dict):
        return None
    written = execution_result.get("written")
    if not isinstance(written, dict):
        return None
    run = written.get("run")
    return run if isinstance(run, dict) else None


def create_decision_request(
    settings: Settings,
    run_id: str,
    decision: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    request_id: str | None = None,
    store: GuiWriteStore | None = None,
    flow: ApprovalFlow | None = None,
) -> dict:
    kind = DECISION_KINDS.get(str(decision).lower())
    if kind is None:
        raise SelfImprovementError("decision は accept または reject を指定してください")
    store = store or (flow.store if flow is not None else _store(settings))
    active = _flow(settings, store, flow)
    state = load_self_improvement_run(settings, run_id)
    payload = approval_payload_for_run(state)
    detail = active.create(
        kind,
        payload,
        session_hash,
        request_id=request_id or uuid.uuid4().hex,
    )
    detail["approval_center"] = f"/write/self-improve/{payload['run_id']}"
    return detail


def create_additional_approval_request(
    settings: Settings,
    run_id: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    request_id: str | None = None,
    store: GuiWriteStore | None = None,
    flow: ApprovalFlow | None = None,
) -> dict:
    store = store or (flow.store if flow is not None else _store(settings))
    active = _flow(settings, store, flow)
    state = load_self_improvement_run(settings, run_id)
    payload = approval_payload_for_run(state)
    detail = active.create(
        ADDITIONAL_APPROVAL_KIND,
        payload,
        session_hash,
        request_id=request_id or uuid.uuid4().hex,
    )
    operation_id = detail["operation"]["id"]
    phrase = store.set_confirm_phrase(operation_id, session_hash)
    detail["operation_id"] = operation_id
    detail["confirm_phrase"] = phrase
    detail["requires_reauth"] = True
    detail["approval_center"] = f"/write/operations/{operation_id}"
    return detail


def create_fix_execution_request(
    settings: Settings,
    run_id: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    request_id: str | None = None,
    store: GuiWriteStore | None = None,
    flow: ApprovalFlow | None = None,
) -> dict:
    store = store or (flow.store if flow is not None else _store(settings))
    active = _flow(settings, store, flow)
    state = load_self_improvement_run(settings, run_id)
    payload = approval_payload_for_run(state)
    detail = active.create(
        FIX_EXECUTE_KIND,
        payload,
        session_hash,
        request_id=request_id or uuid.uuid4().hex,
    )
    operation_id = detail["operation"]["id"]
    phrase = store.set_confirm_phrase(operation_id, session_hash)
    detail["operation_id"] = operation_id
    detail["confirm_phrase"] = phrase
    detail["requires_reauth"] = True
    detail["approval_center"] = f"/write/operations/{operation_id}"
    return detail


def approve_fix_execution_request(
    settings: Settings,
    operation_id: str,
    confirm_phrase_value: str,
    *,
    reauthenticated: bool = False,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    store: GuiWriteStore | None = None,
) -> dict:
    if not reauthenticated:
        raise ApprovalError("高リスク操作は再認証が必要です")
    store = store or _store(settings)
    operation = store.get(operation_id, session_hash)
    if operation is None:
        raise ApprovalError("操作が見つかりません")
    if operation.kind != FIX_EXECUTE_KIND:
        raise ApprovalError("承認済み改善の実装操作ではありません")
    return approve_operation(
        settings,
        operation_id,
        session_hash=session_hash,
        confirm_phrase_value=confirm_phrase_value,
        reauthenticated=True,
        store=store,
    )


def execute_fix_execution_request(
    settings: Settings,
    operation_id: str,
    approval_token: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    store: GuiWriteStore | None = None,
) -> dict:
    store = store or _store(settings)
    operation = store.get(operation_id, session_hash)
    if operation is None:
        raise ApprovalError("操作が見つかりません")
    if operation.kind != FIX_EXECUTE_KIND:
        raise ApprovalError("承認済み改善の実装操作ではありません")
    return execute_operation(
        settings,
        operation_id,
        approval_token,
        session_hash=session_hash,
        store=store,
    )


def fix_approve_run(
    settings: Settings,
    operation_id: str,
    confirm_phrase_value: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    reauthenticated: bool = True,
) -> dict:
    if not reauthenticated:
        raise ApprovalError("高リスク操作は再認証が必要です")
    store = _store(settings)
    operation = store.get(operation_id, session_hash)
    if operation is None:
        raise ApprovalError("操作が見つかりません")
    if operation.kind != FIX_EXECUTE_KIND:
        raise ApprovalError("承認済み改善の実装操作ではありません")
    approved = approve_fix_execution_request(
        settings,
        operation_id,
        confirm_phrase_value,
        reauthenticated=True,
        session_hash=session_hash,
        store=store,
    )
    result = execute_fix_execution_request(
        settings,
        operation_id,
        approved["approval_token"],
        session_hash=session_hash,
        store=store,
    )
    run_id = str((operation.payload or {}).get("run_id") or "")
    run = _written_run(result)
    if run is None and run_id:
        try:
            run = load_self_improvement_run(settings, run_id)
        except SelfImprovementError:
            run = None
    return {
        "operation_id": operation_id,
        "kind": operation.kind,
        "approved": True,
        "approval_token_consumed": True,
        "operation_status": result.get("status"),
        "execution": result,
        "run": run,
    }


def approve_operation(
    settings: Settings,
    operation_id: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    confirm_phrase_value: str | None = None,
    reauthenticated: bool = False,
    store: GuiWriteStore | None = None,
) -> dict:
    store = store or _store(settings)
    active = ApprovalFlow(settings, store=store, dry_run=True)
    operation = store.get(operation_id, session_hash)
    if operation is None:
        raise ApprovalError("操作が見つかりません")
    approved, token = active.approve(
        operation_id,
        session_hash,
        operation.payload_hash,
        confirm_phrase_value=confirm_phrase_value,
        reauthenticated=reauthenticated,
        request_id=f"approve-{operation_id}",
    )
    return {"operation": approved, "approval_token": token}


def execute_operation(
    settings: Settings,
    operation_id: str,
    approval_token: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    store: GuiWriteStore | None = None,
) -> dict:
    store = store or _store(settings)
    operation = store.get(operation_id, session_hash)
    if operation is None:
        raise ApprovalError("操作が見つかりません")
    active = ApprovalFlow(
        settings, store=store, dry_run=False, self_improvement_write=True
    )
    return active.execute(
        operation_id, session_hash, operation.payload_hash, approval_token
    )


def decide_run(
    settings: Settings,
    run_id: str,
    decision: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
) -> dict:
    """CLI からの明示的操作: 承認依頼作成→承認→実行を 1 回だけ通す。"""
    store = _store(settings)
    detail = create_decision_request(
        settings,
        run_id,
        decision,
        session_hash=session_hash,
        store=store,
    )
    operation = detail["operation"]
    approved = approve_operation(
        settings, operation["id"], session_hash=session_hash, store=store
    )
    result = execute_operation(
        settings,
        operation["id"],
        approved["approval_token"],
        session_hash=session_hash,
        store=store,
    )
    return {
        "operation_id": operation["id"],
        "kind": operation["kind"],
        "approved": True,
        "approval_token_consumed": True,
        "operation_status": result.get("status"),
        "execution": result,
        "request": detail,
        "run": _written_run(result),
    }


def additional_approve_run(
    settings: Settings,
    operation_id: str,
    confirm_phrase_value: str,
    *,
    session_hash: str = DEFAULT_APPROVAL_SESSION,
    reauthenticated: bool = True,
) -> dict:
    if not reauthenticated:
        raise ApprovalError("Highリスク操作は再認証が必要です")
    store = _store(settings)
    operation = store.get(operation_id, session_hash)
    if operation is None:
        raise ApprovalError("操作が見つかりません")
    if operation.kind != ADDITIONAL_APPROVAL_KIND:
        raise ApprovalError("高リスク追加承認の操作ではありません")
    approved = approve_operation(
        settings,
        operation_id,
        session_hash=session_hash,
        confirm_phrase_value=confirm_phrase_value,
        reauthenticated=True,
        store=store,
    )
    result = execute_operation(
        settings,
        operation_id,
        approved["approval_token"],
        session_hash=session_hash,
        store=store,
    )
    return {
        "operation_id": operation_id,
        "kind": operation.kind,
        "approved": True,
        "approval_token_consumed": True,
        "operation_status": result.get("status"),
        "execution": result,
        "run": _written_run(result),
    }

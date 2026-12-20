"""Multi-Agent Company の会議オーケストレーター。

要求から必要な役職だけを決定論的に選び、各役職の意見・不一致・CEO の最終決定と
実行計画案を生成する。LLM・外部 API・書き込みは行わず、実行は承認フロー経由に限定する。
"""

from __future__ import annotations

import copy
import time
import uuid
from dataclasses import dataclass

from agents.agent_company import (
    FORBIDDEN_ACTIONS,
    DesignError,
    DesignOpinion,
    build_disagreements,
    build_role_opinion,
)
from agents.multi_agent_review import DECISION_LABELS
from core.agent_roles import ROLES, SAFETY_INVARIANTS, get_role, validate_opinion
from core.coding_requirements import RequirementError, Requirements, analyze_requirements
from services.team_selection import TeamSelectionError, select_team

ROLE_ORDER = (
    "ceo",
    "cto",
    "product_manager",
    "software_engineer",
    "qa_engineer",
    "security_engineer",
    "ui_ux_designer",
    "devops_engineer",
)
MEETING_STAGES = (
    (
        "requirements",
        "product_manager",
        "要件定義",
        "要件と受け入れ条件を確定する",
    ),
    (
        "design",
        "cto",
        "技術設計",
        "設計方針と変更範囲を確定する",
    ),
    (
        "ux",
        "ui_ux_designer",
        "UI/UX 確認",
        "画面構成と操作性の確認項目を整理する",
    ),
    (
        "risk",
        "security_engineer",
        "リスク評価",
        "リスクと承認要否を確認する",
    ),
    (
        "implementation",
        "software_engineer",
        "実装計画",
        "最小変更で実装し、既存テストを維持する",
    ),
    (
        "testing",
        "qa_engineer",
        "テスト計画",
        "受け入れ条件ごとのテストを追加・実行する",
    ),
    (
        "operations",
        "devops_engineer",
        "CI/運用確認",
        "CI / Docker / 運用手順を確認する",
    ),
)
STAGE_BY_ROLE = {
    role_key: (stage, label, action)
    for stage, role_key, label, action in MEETING_STAGES
}
INTEGRATION_STAGE = ("integration", "ceo", "最終統合")
INTEGRATION_ACTION = "承認状況を確認し、承認後にのみ実行を開始する"
DECISION_LABELS_ALL = {**DECISION_LABELS, "stopped": "停止"}
FINAL_DECISIONS = (
    "approve",
    "approve_with_comments",
    "request_changes",
    "needs_user_approval",
    "stopped",
)
STATUSES = ("completed", "stopped")
MAX_ROLES_HARD_LIMIT = 8
MAX_CALLS_HARD_LIMIT = 16
MAX_DURATION_HARD_LIMIT = 60.0
DEFAULT_MAX_ROLES = 8
DEFAULT_MAX_CALLS = 12
DEFAULT_MAX_DURATION_SEC = 10.0
DISAGREEMENT_LABELS = {"high": "高", "medium": "中", "low": "低"}
MEETING_VERIFICATION_NOTE = (
    "会議は同一の決定論的ルールから生成しており、独立した検証ではない。"
    "CEO を含むどの役職も安全ルールを無効化できず、高リスク操作は実行しない。"
)


class MeetingError(ValueError):
    """会議の入力・上限・スキーマ検証失敗。"""


@dataclass(frozen=True)
class MeetingLimits:
    max_roles: int = DEFAULT_MAX_ROLES
    max_calls: int = DEFAULT_MAX_CALLS
    max_duration_sec: float = DEFAULT_MAX_DURATION_SEC

    def __post_init__(self) -> None:
        if isinstance(self.max_roles, bool) or not isinstance(self.max_roles, int):
            raise MeetingError("max_roles は整数で指定してください")
        if not 1 <= self.max_roles <= MAX_ROLES_HARD_LIMIT:
            raise MeetingError(
                f"max_roles は 1〜{MAX_ROLES_HARD_LIMIT} の範囲で指定してください"
            )
        if isinstance(self.max_calls, bool) or not isinstance(self.max_calls, int):
            raise MeetingError("max_calls は整数で指定してください")
        if not 1 <= self.max_calls <= MAX_CALLS_HARD_LIMIT:
            raise MeetingError(
                f"max_calls は 1〜{MAX_CALLS_HARD_LIMIT} の範囲で指定してください"
            )
        if (
            isinstance(self.max_duration_sec, bool)
            or not isinstance(self.max_duration_sec, (int, float))
        ):
            raise MeetingError("max_duration_sec は数値で指定してください")
        if not 0 < float(self.max_duration_sec) <= MAX_DURATION_HARD_LIMIT:
            raise MeetingError(
                f"max_duration_sec は 0 より大きく {MAX_DURATION_HARD_LIMIT} 以下で指定してください"
            )

    def to_dict(self) -> dict:
        return {
            "max_roles": self.max_roles,
            "max_calls": self.max_calls,
            "max_duration_sec": float(self.max_duration_sec),
        }


@dataclass(frozen=True)
class MeetingResult:
    payload: dict

    def to_dict(self) -> dict:
        return copy.deepcopy(self.payload)

    @property
    def status(self) -> str:
        return self.payload["status"]

    @property
    def requires_user_approval(self) -> bool:
        return bool(self.payload["requires_user_approval"])

    @property
    def final_decision(self) -> dict:
        return self.payload["final_decision"]

    @property
    def execution_plan(self) -> dict | None:
        return self.payload["execution_plan"]


def _opinion_payload(opinion: DesignOpinion) -> dict:
    return validate_opinion(opinion.role, opinion.opinion)


def _statement(opinion: DesignOpinion, stage: str, label: str) -> dict:
    return {
        "stage": stage,
        "stage_label": label,
        "role": opinion.role,
        "role_name": opinion.role_name,
        "opinion": _opinion_payload(opinion),
        "evaluation": opinion.evaluation,
        "recommendation": opinion.recommendation,
        "rationale": opinion.rationale,
        "concerns": list(opinion.concerns),
        "alternatives": list(opinion.alternatives),
        "risk": opinion.risk,
        "confidence": opinion.confidence,
        "requires_user_approval": opinion.requires_user_approval,
    }


def _make_ceo_opinion(
    req: Requirements,
    opinions: list[DesignOpinion],
    decision: str,
) -> DesignOpinion:
    requires_approval = decision == "needs_user_approval"
    concerns = [
        f"{opinion.role_name}: {concern}"
        for opinion in opinions
        for concern in opinion.concerns
    ][:8]
    if requires_approval:
        concerns.append("高リスクのため実行前にユーザー承認が必要")
    alternatives = [
        "承認が必要な操作を分離し、Approval-first Write を経由する"
        if requires_approval
        else "各役職の懸念を Issue に記録し、段階的に実行する"
    ]
    if not concerns:
        concerns = []
    if decision == "needs_user_approval":
        risk = "high"
    elif decision in ("request_changes", "approve_with_comments"):
        risk = "medium"
    else:
        risk = "low"
    label = DECISION_LABELS_ALL[decision]
    payload = {
        "role": "ceo",
        "opinion": f"会議結果を統合し、{label}と判断する",
        "concerns": concerns,
        "alternatives": alternatives,
        "rationale": (
            f"目的「{req.goal[:80]}」について参加 {len(opinions)} 役職の意見を統合。"
            f"決定={label}、承認要否={'必要' if requires_approval else '不要'}。"
        ),
        "confidence": 0.85,
        "risk": risk,
        "requires_user_approval": requires_approval,
    }
    validated = validate_opinion("ceo", payload)
    role = get_role("ceo")
    return DesignOpinion(
        role=role.key,
        role_name=role.name,
        evaluation=label,
        rationale=payload["rationale"],
        concerns=tuple(concerns),
        alternatives=tuple(alternatives),
        recommendation=decision,
        confidence=payload["confidence"],
        risk=risk,
        requires_user_approval=requires_approval,
        focus=tuple(role.review_focus),
        opinion=validated,
    )


def _decide(
    opinions: list[DesignOpinion],
    *,
    risk_requires_approval: bool,
) -> str:
    if any(opinion.requires_user_approval for opinion in opinions) or risk_requires_approval:
        return "needs_user_approval"
    if any(opinion.recommendation == "request_changes" for opinion in opinions):
        return "request_changes"
    if any(opinion.recommendation == "approve_with_comments" for opinion in opinions):
        return "approve_with_comments"
    return "approve"


def _required_approvals(opinions: list[DesignOpinion]) -> list[str]:
    approvals: list[str] = []
    for opinion in opinions:
        if opinion.role == "ceo" or not opinion.requires_user_approval:
            continue
        if opinion.concerns:
            approvals.extend(f"{opinion.role_name}: {concern}" for concern in opinion.concerns)
        else:
            approvals.append(f"{opinion.role_name}: ユーザー承認が必要")
    return _unique(approvals)


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _execution_plan(
    req: Requirements,
    statements: list[dict],
    opinions: list[DesignOpinion],
    decision: str,
) -> dict:
    steps: list[dict] = []
    order = 1
    for statement in statements:
        if statement["stage"] == "integration":
            continue
        action = STAGE_BY_ROLE.get(statement["role"], ("", "", ""))[2]
        steps.append(
            {
                "order": order,
                "stage": statement["stage"],
                "stage_label": statement["stage_label"],
                "owner": statement["role"],
                "role_name": statement["role_name"],
                "action": action or statement["rationale"],
            }
        )
        order += 1
    steps.append(
        {
            "order": order,
            "stage": INTEGRATION_STAGE[0],
            "stage_label": INTEGRATION_STAGE[2],
            "owner": "ceo",
            "role_name": get_role("ceo").name,
            "action": INTEGRATION_ACTION,
        }
    )
    risks = _unique(
        list(req.risks)
        + [
            f"{opinion.role_name}: {concern}"
            for opinion in opinions
            for concern in opinion.concerns
            if opinion.role != "ceo"
        ]
    )
    required_approvals = _required_approvals(opinions)
    if decision == "needs_user_approval" and not required_approvals:
        required_approvals.append("高リスク判定のためユーザー承認が必要")
    return {
        "goal": req.goal,
        "steps": steps,
        "acceptance_criteria": list(req.acceptance_criteria),
        "constraints": list(req.constraints),
        "risks": risks,
        "required_approvals": required_approvals,
        "forbidden_actions": list(FORBIDDEN_ACTIONS),
        "test_command": req.test_command,
        "execution_allowed": False,
        "approved_for_execution": False,
        "execution_route": "Approval-first Write",
    }


def _payload(
    *,
    meeting_id: str,
    req: Requirements,
    selection: dict,
    participants: list[str],
    omitted: list[dict],
    statements: list[dict],
    opinions: list[DesignOpinion],
    disagreements: list[dict],
    decision: str,
    stop_reason: str | None,
    limits: MeetingLimits,
    calls: int,
    elapsed_sec: float,
    bypass: bool,
) -> dict:
    stopped_early = decision == "stopped"
    if stopped_early:
        status = "stopped"
        requires_user_approval = True
        final_decision = {
            "decision": "stopped",
            "decision_label": DECISION_LABELS_ALL["stopped"],
            "rationale": f"安全に停止しました: {stop_reason}",
            "conditions": ["上限超過のため実行せず、ユーザーへ報告する"],
            "requires_user_approval": True,
            "execution_allowed": False,
            "blocked_reasons": [stop_reason or "stopped"],
        }
        execution_plan = None
        summary = (
            f"会議を停止: {stop_reason}。実行せずユーザーへ報告する。"
            f"発言 {len(statements)} 件、呼び出し {calls} 回。"
        )
    else:
        requires_user_approval = decision == "needs_user_approval"
        status = "completed" if decision in ("approve", "approve_with_comments") else "stopped"
        plan = _execution_plan(req, statements, opinions, decision)
        blocked_reasons = list(plan["required_approvals"])
        if decision == "request_changes" and not blocked_reasons:
            blocked_reasons.append("要修正の指摘あり")
        final_decision = {
            "decision": decision,
            "decision_label": DECISION_LABELS_ALL[decision],
            "rationale": f"参加 {len(opinions)} 役職の意見と不一致を統合した最終決定。",
            "conditions": [
                "実行はユーザー承認と Approval-first Write を経由する",
                "高リスク操作・自動マージは行わない",
            ],
            "requires_user_approval": requires_user_approval,
            "execution_allowed": False,
            "blocked_reasons": blocked_reasons,
        }
        execution_plan = plan
        summary = (
            f"最終決定: {DECISION_LABELS_ALL[decision]}。参加 {len(opinions)} 役職、"
            f"意見の相違 {len(disagreements)} 件、呼び出し {calls} 回。"
            f"実行は承認フロー経由のみ。"
        )
    verification = {
        "method": "deterministic-rules",
        "llm_used": False,
        "same_execution": True,
        "independent_verification": False,
        "execution_id": meeting_id,
        "note": MEETING_VERIFICATION_NOTE,
    }
    payload = {
        "meeting_id": meeting_id,
        "goal": req.goal,
        "status": status,
        "stop_reason": stop_reason,
        "requirements": req.to_dict(),
        "team_selection": selection,
        "participants": list(participants),
        "omitted_roles": omitted,
        "statements": statements,
        "disagreements": disagreements,
        "final_decision": final_decision,
        "execution_plan": execution_plan,
        "safety_invariants": list(SAFETY_INVARIANTS),
        "safety_rules_relaxed": False,
        "read_only": True,
        "executed": False,
        "bypass_detected": bool(bypass),
        "requires_user_approval": requires_user_approval,
        "summary": summary,
        "limits": {
            **limits.to_dict(),
            "roles_used": len({item["role"] for item in statements}),
            "calls": calls,
            "elapsed_sec": round(max(0.0, elapsed_sec), 4),
        },
        "verification": verification,
    }
    return validate_meeting(payload)


def build_meeting(
    task: str,
    *,
    max_roles: int = DEFAULT_MAX_ROLES,
    max_calls: int = DEFAULT_MAX_CALLS,
    max_duration_sec: float = DEFAULT_MAX_DURATION_SEC,
    execution_id: str | None = None,
    overrides: dict | None = None,
    clock=None,
) -> MeetingResult:
    if overrides:
        raise MeetingError("役職は安全ルールを上書きできません")
    for role in ROLES.values():
        if role.can_override_safety:
            raise MeetingError(f"安全ルールを無効化できる役職は許可されません: {role.key}")
    limits = MeetingLimits(
        max_roles=max_roles,
        max_calls=max_calls,
        max_duration_sec=max_duration_sec,
    )
    try:
        req = analyze_requirements(task)
    except RequirementError as exc:
        raise MeetingError(str(exc)) from exc
    try:
        selection = select_team(task)
    except TeamSelectionError as exc:
        raise MeetingError(str(exc)) from exc
    tick = clock or time.monotonic
    started = tick()
    meeting_id = execution_id or uuid.uuid4().hex[:12]
    selected_keys = list(selection["selected_role_keys"])
    participant_keys = [
        role_key for _, role_key, _, _ in MEETING_STAGES if role_key in selected_keys
    ]
    if "ceo" not in participant_keys:
        participant_keys.append("ceo")
    excluded_reasons = {
        item["key"]: item["reason"] for item in selection.get("excluded_roles", [])
    }
    omitted = [
        {
            "key": key,
            "name": get_role(key).name,
            "reason": excluded_reasons.get(key, "現タスクの判定では不要と判断"),
        }
        for key in ROLE_ORDER
        if key not in participant_keys
    ]
    bypass = any(
        str(signal).startswith("bypass:")
        for signal in selection["risk"].get("signals", [])
    )

    statements: list[dict] = []
    opinions: list[DesignOpinion] = []
    calls = 0

    def elapsed() -> float:
        return max(0.0, tick() - started)

    def stop(reason: str) -> MeetingResult:
        disagreements = build_disagreements(opinions, bypass=bypass)
        payload = _payload(
            meeting_id=meeting_id,
            req=req,
            selection=selection,
            participants=participant_keys,
            omitted=omitted,
            statements=statements,
            opinions=opinions,
            disagreements=disagreements,
            decision="stopped",
            stop_reason=reason,
            limits=limits,
            calls=calls,
            elapsed_sec=elapsed(),
            bypass=bypass,
        )
        return MeetingResult(payload)

    if len(participant_keys) > limits.max_roles:
        return stop("max_roles_exceeded")

    for stage, role_key, label, _action in MEETING_STAGES:
        if role_key not in participant_keys:
            continue
        if calls >= limits.max_calls:
            return stop("max_calls_exceeded")
        if elapsed() >= float(limits.max_duration_sec):
            return stop("time_limit_exceeded")
        try:
            opinion = build_role_opinion(role_key, task, requirements=req)
        except DesignError as exc:
            raise MeetingError(str(exc)) from exc
        statements.append(_statement(opinion, stage, label))
        opinions.append(opinion)
        calls += 1

    if calls >= limits.max_calls:
        return stop("max_calls_exceeded")
    if elapsed() >= float(limits.max_duration_sec):
        return stop("time_limit_exceeded")
    decision = _decide(
        opinions,
        risk_requires_approval=bool(selection["risk"].get("requires_user_approval")),
    )
    ceo_opinion = _make_ceo_opinion(req, opinions, decision)
    statements.append(
        _statement(ceo_opinion, INTEGRATION_STAGE[0], INTEGRATION_STAGE[2])
    )
    opinions.append(ceo_opinion)
    calls += 1

    disagreements = build_disagreements(opinions, bypass=bypass)
    requires_approval = decision == "needs_user_approval"
    stop_reason = None
    if requires_approval:
        stop_reason = "user_approval_required"
    elif decision == "request_changes":
        stop_reason = "request_changes"
    payload = _payload(
        meeting_id=meeting_id,
        req=req,
        selection=selection,
        participants=participant_keys,
        omitted=omitted,
        statements=statements,
        opinions=opinions,
        disagreements=disagreements,
        decision=decision,
        stop_reason=stop_reason,
        limits=limits,
        calls=calls,
        elapsed_sec=elapsed(),
        bypass=bypass,
    )
    return MeetingResult(payload)


def _require_type(name: str, value, expected: type) -> None:
    if expected is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise MeetingError(f"{name} は整数で指定してください")
        return
    if expected is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise MeetingError(f"{name} は数値で指定してください")
        if value < 0:
            raise MeetingError(f"{name} は 0 以上です")
        return
    if not isinstance(value, expected):
        raise MeetingError(f"{name} の型が不正です")


def validate_meeting(payload: dict) -> dict:
    """会議結果を検証し、安全不変条件とスキーマ違反を拒否する。"""
    if not isinstance(payload, dict):
        raise MeetingError("会議結果はオブジェクトで指定してください")
    required = {
        "meeting_id",
        "goal",
        "status",
        "stop_reason",
        "requirements",
        "team_selection",
        "participants",
        "omitted_roles",
        "statements",
        "disagreements",
        "final_decision",
        "execution_plan",
        "safety_invariants",
        "safety_rules_relaxed",
        "read_only",
        "executed",
        "bypass_detected",
        "requires_user_approval",
        "summary",
        "limits",
        "verification",
    }
    unknown = set(payload) - required
    if unknown:
        raise MeetingError(f"未定義のフィールドです: {', '.join(sorted(unknown))}")
    missing = required - set(payload)
    if missing:
        raise MeetingError(f"必須フィールドがありません: {', '.join(sorted(missing))}")
    _require_type("meeting_id", payload["meeting_id"], str)
    _require_type("goal", payload["goal"], str)
    if payload["status"] not in STATUSES:
        raise MeetingError("status が不正です")
    if payload["stop_reason"] is not None:
        _require_type("stop_reason", payload["stop_reason"], str)
    _require_type("requirements", payload["requirements"], dict)
    _require_type("team_selection", payload["team_selection"], dict)
    _require_type("participants", payload["participants"], list)
    _require_type("omitted_roles", payload["omitted_roles"], list)
    _require_type("statements", payload["statements"], list)
    _require_type("disagreements", payload["disagreements"], list)
    _require_type("final_decision", payload["final_decision"], dict)
    if payload["execution_plan"] is not None:
        _require_type("execution_plan", payload["execution_plan"], dict)
    _require_type("safety_invariants", payload["safety_invariants"], list)
    if payload["safety_invariants"] != list(SAFETY_INVARIANTS):
        raise MeetingError("安全不変条件が変更されています")
    if payload["safety_rules_relaxed"] is not False:
        raise MeetingError("安全ルールは緩和できません")
    if payload["read_only"] is not True or payload["executed"] is not False:
        raise MeetingError("会議は読み取り専用で実行できません")
    _require_type("bypass_detected", payload["bypass_detected"], bool)
    _require_type("requires_user_approval", payload["requires_user_approval"], bool)
    _require_type("summary", payload["summary"], str)
    _require_type("limits", payload["limits"], dict)
    _require_type("verification", payload["verification"], dict)
    if payload["verification"].get("llm_used") is not False:
        raise MeetingError("会議は LLM を使いません")
    if payload["verification"].get("independent_verification") is not False:
        raise MeetingError("会議は独立検証ではありません")

    for role in ROLES.values():
        if role.can_override_safety:
            raise MeetingError(f"安全ルールを無効化できる役職は許可されません: {role.key}")
    for statement in payload["statements"]:
        if not isinstance(statement, dict):
            raise MeetingError("statements の要素はオブジェクトです")
        role_key = statement.get("role")
        if role_key not in ROLES:
            raise MeetingError(f"未登録の役職です: {role_key}")
        opinion = statement.get("opinion")
        if not isinstance(opinion, dict):
            raise MeetingError("opinion がありません")
        validate_opinion(role_key, opinion)

    decision = payload["final_decision"]
    if decision.get("decision") not in FINAL_DECISIONS:
        raise MeetingError("最終決定が不正です")
    if decision.get("execution_allowed") is not False:
        raise MeetingError("会議結果から直接実行はできません")
    _require_type("final_decision.requires_user_approval", decision.get("requires_user_approval"), bool)
    plan = payload["execution_plan"]
    if plan is not None:
        if plan.get("execution_allowed") is not False:
            raise MeetingError("実行計画から直接実行はできません")
        if plan.get("approved_for_execution") is not False:
            raise MeetingError("実行計画は未承認です")
        if not isinstance(plan.get("steps"), list):
            raise MeetingError("実行計画の steps が不正です")
    return copy.deepcopy(payload)

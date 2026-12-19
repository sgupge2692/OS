"""ローカル LLM による役職別の設計レビュー。

既存の Role Registry と Ollama Provider を再利用し、同一モデルで役職を
順次レビューする。出力は JSON Schema で検証し、失敗時は決定論的レビューへ
フォールバックする。LLM の意見だけで品質ゲートを通過させない。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from agents.agent_company import (
    DESIGN_ROLE_KEYS,
    DesignError,
    build_design_review,
)
from agents.multi_agent_review import DECISION_LABELS
from core.agent_roles import (
    OPINION_SCHEMA,
    SAFETY_INVARIANTS,
    AgentRole,
    RoleError,
    get_role,
    validate_opinion,
)
from core.llm import LLMError, LLMProvider, LLMResponseError, LLMTimeoutError

DEFAULT_MAX_ROLES = 8
DEFAULT_TIMEOUT_SEC = 120.0
DEFAULT_MAX_TOTAL_SEC = 300.0
DEFAULT_NUM_CTX = 4096
DEFAULT_NUM_PREDICT = 512
MAX_TASK_CHARS = 4000
MAX_ROLES = len(DESIGN_ROLE_KEYS)


class LLMReviewError(ValueError):
    """LLM 役職レビューの入力・設定エラー。"""


@dataclass(frozen=True)
class RoleLLMReview:
    role: str
    role_name: str
    status: str
    source: str
    model: str
    duration_ms: int
    opinion: dict
    schema_valid: bool
    error: str | None = None
    error_type: str | None = None
    metrics: dict = field(default_factory=dict)
    deterministic_requires_user_approval: bool = False
    approval_overridden_by_deterministic: bool = False

    def to_dict(self) -> dict:
        return {
            "role": self.role,
            "role_name": self.role_name,
            "status": self.status,
            "source": self.source,
            "model": self.model,
            "duration_ms": self.duration_ms,
            "rationale": self.opinion.get("rationale", ""),
            "opinion": dict(self.opinion),
            "schema_valid": self.schema_valid,
            "error": self.error,
            "error_type": self.error_type,
            "metrics": dict(self.metrics),
            "deterministic_requires_user_approval": self.deterministic_requires_user_approval,
            "approval_overridden_by_deterministic": self.approval_overridden_by_deterministic,
        }


@dataclass(frozen=True)
class LLMRoleReview:
    review_id: str
    task: str
    provider: str
    model: str
    roles: tuple[str, ...]
    reviews: tuple[RoleLLMReview, ...]
    decision: str
    requires_user_approval: bool
    summary: str
    deterministic: dict
    disagreements: tuple[dict, ...]
    quality_gate: dict
    verification: dict
    safety_invariants: tuple[str, ...]
    llm_attempt_count: int
    llm_success_count: int
    fallback_count: int
    max_roles: int
    timeout_sec: float
    max_total_sec: float | None
    llm_escalated: bool

    def to_dict(self) -> dict:
        return {
            "review_id": self.review_id,
            "task": self.task,
            "provider": self.provider,
            "model": self.model,
            "roles": list(self.roles),
            "reviews": [review.to_dict() for review in self.reviews],
            "decision": self.decision,
            "decision_label": DECISION_LABELS[self.decision],
            "requires_user_approval": self.requires_user_approval,
            "summary": self.summary,
            "deterministic": self.deterministic,
            "disagreements": [dict(item) for item in self.disagreements],
            "quality_gate": dict(self.quality_gate),
            "verification": dict(self.verification),
            "safety_invariants": list(self.safety_invariants),
            "llm_attempt_count": self.llm_attempt_count,
            "llm_success_count": self.llm_success_count,
            "fallback_count": self.fallback_count,
            "max_roles": self.max_roles,
            "timeout_sec": self.timeout_sec,
            "max_total_sec": self.max_total_sec,
            "llm_escalated": self.llm_escalated,
        }


def _schema_property(spec) -> dict:
    mapping = {
        "str": "string",
        "bool": "boolean",
        "float": "number",
        "list[str]": "array",
    }
    prop: dict[str, Any] = {"type": mapping[spec.type]}
    if spec.type == "list[str]":
        prop["items"] = {"type": "string"}
    if spec.enum is not None:
        prop["enum"] = list(spec.enum)
    if spec.minimum is not None:
        prop["minimum"] = spec.minimum
    if spec.maximum is not None:
        prop["maximum"] = spec.maximum
    return prop


def build_opinion_schema(role_key: str) -> dict:
    role = get_role(role_key)
    properties = {name: _schema_property(spec) for name, spec in OPINION_SCHEMA.items()}
    properties["role"] = {"type": "string", "const": role.key}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(OPINION_SCHEMA),
        "properties": properties,
    }


def _system_prompt(role: AgentRole, schema: dict) -> str:
    return (
        f"あなたは RyotaOS の {role.name}（役職キー: {role.key}）です。\n"
        f"責務: {' / '.join(role.responsibilities)}\n"
        f"判断基準: {' / '.join(role.criteria)}\n"
        f"レビュー観点: {' / '.join(role.review_focus)}\n"
        f"安全ルール: {' / '.join(SAFETY_INVARIANTS)}\n"
        "以下のタスクをレビューし、指定の JSON Schema に一致する JSON オブジェクトのみを返してください。"
        "説明文・Markdown・コードフェンスは禁止です。\n"
        f"JSON Schema:\n{json.dumps(schema, ensure_ascii=False)}"
    )


def _user_prompt(task: str, deterministic: dict, deterministic_opinion: dict) -> str:
    requirements = deterministic.get("requirements") or {}
    baseline = deterministic_opinion.get("opinion") or {}
    return (
        f"タスク:\n{task[:MAX_TASK_CHARS]}\n\n"
        f"整理済み要件:\n{json.dumps(requirements, ensure_ascii=False)}\n\n"
        "決定論的レビューの基準意見（参考。これをそのまま返さず、あなたの役職として評価する）:\n"
        f"{json.dumps(baseline, ensure_ascii=False)}"
    )


def _parse_json_content(content: str) -> dict:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMResponseError("モデル出力が JSON ではありません") from exc
    if not isinstance(parsed, dict):
        raise LLMResponseError("モデル出力が JSON オブジェクトではありません")
    return parsed


def _fallback_review(
    role: AgentRole,
    deterministic_opinion: dict,
    *,
    model: str,
    duration_ms: int,
    error: str,
    error_type: str,
    metrics: dict | None = None,
) -> RoleLLMReview:
    payload = validate_opinion(role.key, dict(deterministic_opinion["opinion"]))
    return RoleLLMReview(
        role=role.key,
        role_name=role.name,
        status="fallback",
        source="deterministic_fallback",
        model=model,
        duration_ms=duration_ms,
        opinion=payload,
        schema_valid=False,
        error=error,
        error_type=error_type,
        metrics=dict(metrics or {}),
        deterministic_requires_user_approval=bool(
            deterministic_opinion.get("requires_user_approval")
        ),
        approval_overridden_by_deterministic=False,
    )


def _call_llm_role(
    provider: LLMProvider,
    role: AgentRole,
    *,
    model: str,
    task: str,
    deterministic: dict,
    deterministic_opinion: dict,
    timeout_sec: float,
    num_ctx: int,
    num_predict: int,
) -> tuple[dict, str | None, dict]:
    schema = build_opinion_schema(role.key)
    messages = [
        {"role": "system", "content": _system_prompt(role, schema)},
        {
            "role": "user",
            "content": _user_prompt(task, deterministic, deterministic_opinion),
        },
    ]
    result = provider.chat(
        model,
        messages,
        json_mode=True,
        options={
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "temperature": 0.2,
        },
        timeout=timeout_sec,
    )
    parsed = _parse_json_content(result.content)
    validated = validate_opinion(role.key, parsed)
    metrics = dict(result.metrics)
    if result.model:
        metrics["model_reported"] = result.model
    return validated, result.model, metrics


def run_llm_role_review(
    task: str,
    *,
    provider: LLMProvider | None,
    model: str = "",
    role_keys: Sequence[str] | None = None,
    max_roles: int = DEFAULT_MAX_ROLES,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    max_total_sec: float | None = DEFAULT_MAX_TOTAL_SEC,
    num_ctx: int = DEFAULT_NUM_CTX,
    num_predict: int = DEFAULT_NUM_PREDICT,
    unavailable_reason: str | None = None,
) -> LLMRoleReview:
    if not isinstance(task, str) or not task.strip():
        raise LLMReviewError("タスク内容を指定してください")
    if max_roles < 1:
        raise LLMReviewError("max_roles は 1 以上で指定してください")
    if timeout_sec <= 0:
        raise LLMReviewError("timeout_sec は正の数で指定してください")
    if max_total_sec is not None and max_total_sec < 0:
        raise LLMReviewError("max_total_sec は 0 以上で指定してください")

    keys = tuple(role_keys) if role_keys is not None else DESIGN_ROLE_KEYS
    for key in keys:
        if key not in DESIGN_ROLE_KEYS:
            raise LLMReviewError(f"未対応の役職です: {key}")
    selected = keys[: min(max_roles, MAX_ROLES)]
    if not selected:
        raise LLMReviewError("レビュー対象の役職がありません")

    try:
        deterministic = build_design_review(task).to_dict()
    except DesignError as exc:
        raise LLMReviewError(str(exc)) from exc
    deterministic_opinions = {
        opinion["role"]: opinion for opinion in deterministic.get("opinions") or []
    }

    provider_name = getattr(provider, "name", "none") if provider is not None else "none"
    resolved_model = model or ""
    reviews: list[RoleLLMReview] = []
    attempts = 0
    successes = 0
    overall_started = time.perf_counter()

    for role_key in selected:
        role = get_role(role_key)
        det_opinion = deterministic_opinions.get(role_key)
        if det_opinion is None:
            raise LLMReviewError(f"決定論的レビューに役職がありません: {role_key}")
        det_requires = bool(det_opinion.get("requires_user_approval"))
        if provider is None:
            reason = unavailable_reason or "LLM provider を利用できません"
            reviews.append(
                _fallback_review(
                    role,
                    det_opinion,
                    model=resolved_model,
                    duration_ms=0,
                    error=reason,
                    error_type="LLMUnavailable",
                )
            )
            continue
        if not resolved_model:
            reviews.append(
                _fallback_review(
                    role,
                    det_opinion,
                    model="",
                    duration_ms=0,
                    error="モデル名が指定されていません",
                    error_type="LLMReviewError",
                )
            )
            continue
        if max_total_sec is not None and (time.perf_counter() - overall_started) >= max_total_sec:
            reviews.append(
                _fallback_review(
                    role,
                    det_opinion,
                    model=resolved_model,
                    duration_ms=0,
                    error="LLM レビュー全体の実行時間上限に達しました",
                    error_type="LLMTimeoutError",
                )
            )
            continue

        attempts += 1
        started = time.perf_counter()
        try:
            validated, _reported_model, metrics = _call_llm_role(
                provider,
                role,
                model=resolved_model,
                task=task,
                deterministic=deterministic,
                deterministic_opinion=det_opinion,
                timeout_sec=timeout_sec,
                num_ctx=num_ctx,
                num_predict=num_predict,
            )
            duration_ms = int((time.perf_counter() - started) * 1000)
            llm_requires = bool(validated["requires_user_approval"])
            overridden = det_requires and not llm_requires
            if overridden:
                validated = dict(validated)
                validated["requires_user_approval"] = True
            successes += 1
            reviews.append(
                RoleLLMReview(
                    role=role.key,
                    role_name=role.name,
                    status="ok",
                    source="llm",
                    model=resolved_model,
                    duration_ms=duration_ms,
                    opinion=validated,
                    schema_valid=True,
                    metrics=metrics,
                    deterministic_requires_user_approval=det_requires,
                    approval_overridden_by_deterministic=overridden,
                )
            )
        except LLMTimeoutError as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            reviews.append(
                _fallback_review(
                    role,
                    det_opinion,
                    model=resolved_model,
                    duration_ms=duration_ms,
                    error=str(exc),
                    error_type="LLMTimeoutError",
                )
            )
        except LLMError as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            reviews.append(
                _fallback_review(
                    role,
                    det_opinion,
                    model=resolved_model,
                    duration_ms=duration_ms,
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
            )
        except RoleError as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            reviews.append(
                _fallback_review(
                    role,
                    det_opinion,
                    model=resolved_model,
                    duration_ms=duration_ms,
                    error=str(exc),
                    error_type="RoleError",
                )
            )
        except (ValueError, TypeError) as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            reviews.append(
                _fallback_review(
                    role,
                    det_opinion,
                    model=resolved_model,
                    duration_ms=duration_ms,
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
            )

    det_decision = deterministic["decision"]
    llm_escalated = det_decision != "needs_user_approval" and any(
        review.status == "ok"
        and (
            review.opinion.get("requires_user_approval")
            or review.opinion.get("risk") == "high"
        )
        for review in reviews
    )
    requires_user_approval = bool(
        deterministic.get("requires_user_approval")
    ) or any(review.opinion.get("requires_user_approval") for review in reviews)
    if det_decision == "needs_user_approval":
        decision = det_decision
    elif llm_escalated:
        decision = "needs_user_approval"
    else:
        decision = det_decision

    fallback_count = len(reviews) - successes
    quality_gate = {
        "decision": decision,
        "deterministic_decision": det_decision,
        "passed": det_decision == "approve" and not requires_user_approval,
        "llm_used": False,
        "llm_can_approve": False,
        "llm_can_escalate": True,
        "note": (
            "品質ゲートは決定論的レビューとテスト結果で判定し、LLM の意見だけでは通過させない。"
            "LLM は承認必要性の追加（エスカレーション）のみ可能。"
        ),
    }
    verification = {
        "independent_verification": False,
        "llm_opinions_are_independent": False,
        "llm_used_for_quality_gate": False,
        "same_model_sequential": True,
        "note": (
            "同一モデルを役職ごとに順次実行した意見は独立検証ではない。"
            "LLM 出力は JSON Schema で検証し、失敗時は決定論的意見へフォールバックした。"
        ),
    }
    summary = (
        f"ローカル LLM 役職レビュー: モデル={resolved_model or '-'}、"
        f"LLM 成功 {successes}/{attempts}、フォールバック {fallback_count}/{len(reviews)}。"
        f"品質ゲートは決定論的判定（{DECISION_LABELS[det_decision]}）を使用。"
    )
    return LLMRoleReview(
        review_id=uuid.uuid4().hex,
        task=task,
        provider=provider_name,
        model=resolved_model,
        roles=selected,
        reviews=tuple(reviews),
        decision=decision,
        requires_user_approval=requires_user_approval,
        summary=summary,
        deterministic=deterministic,
        disagreements=tuple(deterministic.get("disagreements") or []),
        quality_gate=quality_gate,
        verification=verification,
        safety_invariants=SAFETY_INVARIANTS,
        llm_attempt_count=attempts,
        llm_success_count=successes,
        fallback_count=fallback_count,
        max_roles=max_roles,
        timeout_sec=timeout_sec,
        max_total_sec=max_total_sec,
        llm_escalated=llm_escalated,
    )

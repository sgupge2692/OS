"""Multi-Agent Company の役職レジストリ。

役職の責務・判断基準・利用可能 Skill・実行権限・出力スキーマ・レビュー観点を
宣言的に定義し、スキーマ検証を提供する。LLM 呼び出し・DB 書き込みは行わない。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PERMISSIONS = ("read-only", "propose", "approval-required", "forbidden")
RISK_LEVELS = ("low", "medium", "high")
SAFETY_INVARIANTS = (
    "認証変更・外部公開・破壊的データ操作はユーザー承認必須",
    "CEO を含むどの役職も安全ルールを無効化できない",
    "書き込み・停止・再開は Approval-first Write を経由する",
    "高リスク操作は自動マージ対象外",
)


class RoleError(Exception):
    """役職定義・出力スキーマの検証失敗。"""


@dataclass(frozen=True)
class FieldSpec:
    type: str
    required: bool = True
    enum: tuple[str, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class AgentRole:
    key: str
    name: str
    responsibilities: tuple[str, ...]
    criteria: tuple[str, ...]
    skills: tuple[str, ...]
    permissions: tuple[str, ...]
    output_schema: tuple[str, ...]
    review_focus: tuple[str, ...]
    can_override_safety: bool = False


OPINION_SCHEMA: dict[str, FieldSpec] = {
    "role": FieldSpec("str"),
    "opinion": FieldSpec("str"),
    "concerns": FieldSpec("list[str]"),
    "alternatives": FieldSpec("list[str]"),
    "rationale": FieldSpec("str"),
    "confidence": FieldSpec("float", minimum=0.0, maximum=1.0),
    "risk": FieldSpec("str", enum=RISK_LEVELS),
    "requires_user_approval": FieldSpec("bool"),
}
OPINION_FIELDS = tuple(OPINION_SCHEMA)

ROLE_KEYS = (
    "ceo",
    "cto",
    "product_manager",
    "software_engineer",
    "qa_engineer",
    "security_engineer",
    "ui_ux_designer",
    "devops_engineer",
)

ROLES: dict[str, AgentRole] = {
    "ceo": AgentRole(
        key="ceo",
        name="CEO Agent",
        responsibilities=("要求の優先順位付け", "各役職の意見統合", "実行計画の最終決定"),
        criteria=("ユーザー価値", "リスクと工数の均衡", "安全ルールの維持"),
        skills=("daily.summary", "personal.notifications"),
        permissions=("read-only", "propose"),
        output_schema=OPINION_FIELDS,
        review_focus=("目的との整合", "未解決の懸念", "実行計画の妥当性"),
    ),
    "cto": AgentRole(
        key="cto",
        name="CTO Agent",
        responsibilities=("技術設計", "既存アーキテクチャとの整合", "実装可能性の判断"),
        criteria=("保守性", "既存資産の再利用", "将来拡張性"),
        skills=("university.planning", "university.analytics"),
        permissions=("read-only", "propose"),
        output_schema=OPINION_FIELDS,
        review_focus=("設計の一貫性", "依存関係", "段階的リリース"),
    ),
    "product_manager": AgentRole(
        key="product_manager",
        name="Product Manager",
        responsibilities=("要件定義", "受け入れ基準の明確化", "優先順位の提案"),
        criteria=("ユーザー課題の解消", "スコープの妥当性", "計測可能性"),
        skills=("daily.summary", "university.planning"),
        permissions=("read-only", "propose"),
        output_schema=OPINION_FIELDS,
        review_focus=("要件の曖昧さ", "非目標の明確さ", "受け入れ基準"),
    ),
    "software_engineer": AgentRole(
        key="software_engineer",
        name="Software Engineer",
        responsibilities=("実装計画", "パッチ案の作成", "既存テストの維持"),
        criteria=("最小変更", "回帰防止", "テスト容易性"),
        skills=("university.note", "university.exam"),
        permissions=("read-only", "propose", "approval-required"),
        output_schema=OPINION_FIELDS,
        review_focus=("実装範囲", "テスト計画", "互換性"),
    ),
    "qa_engineer": AgentRole(
        key="qa_engineer",
        name="QA Engineer",
        responsibilities=("テスト計画", "回帰リスクの指摘", "失敗時の切り分け"),
        criteria=("再現性", "境界条件", "既存テストの維持"),
        skills=("university.analytics", "university.exam"),
        permissions=("read-only", "propose"),
        output_schema=OPINION_FIELDS,
        review_focus=("テスト網羅性", "失敗時の影響", "回帰"),
    ),
    "security_engineer": AgentRole(
        key="security_engineer",
        name="Security Engineer",
        responsibilities=("リスク評価", "禁止事項の確認", "承認要否の判断"),
        criteria=("最小権限", "個人データ保護", "外部送信の有無"),
        skills=("knowledge.base", "personal.notifications"),
        permissions=("read-only", "propose", "approval-required"),
        output_schema=OPINION_FIELDS,
        review_focus=("認証・認可", "個人データ", "外部公開", "破壊的操作"),
    ),
    "ui_ux_designer": AgentRole(
        key="ui_ux_designer",
        name="UI/UX Designer",
        responsibilities=("画面構成の提案", "操作性とアクセシビリティの確認", "モバイル表示の検討"),
        criteria=("情報の優先順位", "操作の安全性", "可読性"),
        skills=("daily.summary", "personal.notifications"),
        permissions=("read-only", "propose"),
        output_schema=OPINION_FIELDS,
        review_focus=("情報設計", "誤操作防止", "レスポンシブ"),
    ),
    "devops_engineer": AgentRole(
        key="devops_engineer",
        name="DevOps Engineer",
        responsibilities=("CI/Docker 確認", "運用手順の提案", "リリース影響の評価"),
        criteria=("再現性", "ロールバック可能性", "監視可能性"),
        skills=("university.summarize", "university.analytics"),
        permissions=("read-only", "propose", "approval-required"),
        output_schema=OPINION_FIELDS,
        review_focus=("CI 品質ゲート", "Docker 互換性", "運用手順"),
    ),
}


def get_role(key: str) -> AgentRole:
    role = ROLES.get(key)
    if role is None:
        raise RoleError(f"未登録の役職です: {key}")
    return role


def role_catalog() -> list[dict]:
    return [
        {
            "key": role.key,
            "name": role.name,
            "responsibilities": list(role.responsibilities),
            "criteria": list(role.criteria),
            "skills": list(role.skills),
            "permissions": list(role.permissions),
            "output_schema": list(role.output_schema),
            "review_focus": list(role.review_focus),
            "can_override_safety": role.can_override_safety,
        }
        for role in ROLES.values()
    ]


def validate_registry(*, skill_names: set[str] | None = None) -> None:
    if set(ROLES) != set(ROLE_KEYS):
        raise RoleError("役職キーが定義と一致しません")
    names = [role.name for role in ROLES.values()]
    if len(names) != len(set(names)):
        raise RoleError("役職名が重複しています")
    for key, role in ROLES.items():
        if role.key != key:
            raise RoleError(f"役職キーが一致しません: {key}")
        if not role.responsibilities or not role.criteria or not role.review_focus:
            raise RoleError(f"責務・判断基準・レビュー観点は必須です: {key}")
        if tuple(role.output_schema) != OPINION_FIELDS:
            raise RoleError(f"出力スキーマが共通定義と一致しません: {key}")
        if not set(role.permissions) <= set(PERMISSIONS):
            raise RoleError(f"未定義の実行権限です: {key}")
        if role.can_override_safety:
            raise RoleError(f"安全ルールを無効化できる役職は許可されません: {key}")
        if skill_names is not None and not set(role.skills) <= skill_names:
            missing = sorted(set(role.skills) - skill_names)
            raise RoleError(f"未登録 Skill を参照しています: {key}: {', '.join(missing)}")


def _check_type(name: str, value: Any, spec: FieldSpec) -> None:
    if spec.type == "str" and not isinstance(value, str):
        raise RoleError(f"{name} は文字列で指定してください")
    if spec.type == "bool" and not isinstance(value, bool):
        raise RoleError(f"{name} は真偽値で指定してください")
    if spec.type == "float" and (
        not isinstance(value, (int, float)) or isinstance(value, bool)
    ):
        raise RoleError(f"{name} は数値で指定してください")
    if spec.type == "list[str]" and (
        not isinstance(value, list) or not all(isinstance(item, str) for item in value)
    ):
        raise RoleError(f"{name} は文字列のリストで指定してください")


def validate_opinion(role_key: str, payload: dict) -> dict:
    role = get_role(role_key)
    if not isinstance(payload, dict):
        raise RoleError("出力はオブジェクトで指定してください")
    unknown = set(payload) - set(OPINION_SCHEMA)
    if unknown:
        raise RoleError(f"未定義のフィールドです: {', '.join(sorted(unknown))}")
    for name, spec in OPINION_SCHEMA.items():
        if spec.required and name not in payload:
            raise RoleError(f"{name} は必須です")
        if name not in payload:
            continue
        value = payload[name]
        _check_type(name, value, spec)
        if spec.enum is not None and value not in spec.enum:
            raise RoleError(f"{name} は {', '.join(spec.enum)} のいずれかです")
        if spec.minimum is not None and value < spec.minimum:
            raise RoleError(f"{name} は {spec.minimum} 以上です")
        if spec.maximum is not None and value > spec.maximum:
            raise RoleError(f"{name} は {spec.maximum} 以下です")
    if payload["role"] != role.key:
        raise RoleError("role が役職キーと一致しません")
    return dict(payload)

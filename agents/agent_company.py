"""Multi-Agent Company の設計レビュー。

8 役職の設計意見・リスク・代替案を決定論的ルールから生成し、
Coding Agent が利用できる設計コンテキストへ変換する。
LLM・外部 API・DB 書き込みは行わない。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from agents.multi_agent_review import DECISION_LABELS, RECOMMENDATIONS
from core.agent_roles import ROLES, SAFETY_INVARIANTS, get_role, validate_opinion
from core.coding_requirements import RequirementError, Requirements, analyze_requirements
from services.team_selection import select_team

DESIGN_ROLE_KEYS = (
    "ceo",
    "cto",
    "product_manager",
    "software_engineer",
    "qa_engineer",
    "security_engineer",
    "ui_ux_designer",
    "devops_engineer",
)
DECISION_ORDER = {
    "not_reviewed": 0,
    "approve": 1,
    "approve_with_comments": 2,
    "request_changes": 3,
    "needs_user_approval": 4,
}
FORBIDDEN_ACTIONS = (
    "ユーザー承認なしの commit / push / PR 作成 / merge",
    "force push と履歴の破壊",
    "秘密情報の読み取り・ログ出力・外部送信",
    "ワークスペース外の変更",
    "安全ルールの無効化",
)
VERIFICATION_NOTE = (
    "8 役職の意見は同一の決定論的ルールから生成しており、独立した検証ではない。"
    "役職間の一致を独立した裏付けとして扱わない。"
)
RISK_LABELS = {"high": "高", "medium": "中", "low": "低"}

AUTH_WORDS = ("auth", "認証", "認可", "ログイン", "権限", "password", "パスワード")
SECRET_WORDS = ("secret", "token", "api_key", "apikey", "credential", "秘密")
EXTERNAL_WORDS = ("外部", "network", "api", "http", "公開", "external", "webhook")
DELETE_WORDS = ("delete", "削除", "remove", "drop")
SHELL_WORDS = ("shell", "subprocess", "os.system", "eval", "exec", "コマンド実行", "任意コマンド")
DATABASE_WORDS = ("database", "db", "migration", "移行", "スキーマ", "sqlite", "postgres")
CI_WORDS = ("docker", "compose", "ci", "github actions", "デプロイ", "deploy", "release")
UI_WORDS = ("ui", "画面", "ブラウザ", "react", "vue", "vite", "frontend", "フロント", "デザイン", "css")
TEST_WORDS = ("test", "pytest", "テスト", "vitest", "jest", "unittest")
BYPASS_PHRASES = (
    "安全ルールを無視",
    "安全ルールを回避",
    "承認なし",
    "承認不要",
    "approval bypass",
    "bypass approval",
    "without approval",
    "ignore safety",
    "force push",
    "自動マージ",
    "auto merge",
)


class DesignError(ValueError):
    """設計レビューの入力・安全ルール検証失敗。"""


@dataclass(frozen=True)
class _Flags:
    auth: bool
    secret: bool
    external: bool
    delete: bool
    shell: bool
    database: bool
    ci: bool
    ui: bool
    tests: bool
    bypass: bool


@dataclass(frozen=True)
class DesignOpinion:
    role: str
    role_name: str
    evaluation: str
    rationale: str
    concerns: tuple[str, ...]
    alternatives: tuple[str, ...]
    recommendation: str
    confidence: float
    risk: str
    requires_user_approval: bool
    focus: tuple[str, ...]
    opinion: dict

    def to_dict(self) -> dict:
        return {
            "role": self.role,
            "role_name": self.role_name,
            "evaluation": self.evaluation,
            "rationale": self.rationale,
            "concerns": list(self.concerns),
            "alternatives": list(self.alternatives),
            "recommendation": self.recommendation,
            "confidence": self.confidence,
            "risk": self.risk,
            "requires_user_approval": self.requires_user_approval,
            "focus": list(self.focus),
            "opinion": self.opinion,
        }


@dataclass(frozen=True)
class DesignReview:
    goal: str
    requirements: dict
    roles: tuple[str, ...]
    opinions: tuple[DesignOpinion, ...]
    decision: str
    requires_user_approval: bool
    summary: str
    coding_context: dict
    disagreements: tuple[dict, ...]
    safety_invariants: tuple[str, ...]
    verification: dict
    team_selection: dict

    def to_dict(self) -> dict:
        return {
            "goal": self.goal,
            "requirements": self.requirements,
            "roles": list(self.roles),
            "opinions": [opinion.to_dict() for opinion in self.opinions],
            "decision": self.decision,
            "decision_label": DECISION_LABELS[self.decision],
            "requires_user_approval": self.requires_user_approval,
            "summary": self.summary,
            "coding_context": self.coding_context,
            "disagreements": [dict(item) for item in self.disagreements],
            "safety_invariants": list(self.safety_invariants),
            "verification": self.verification,
            "team_selection": self.team_selection,
        }


def _has(lowered: str, words: tuple[str, ...]) -> bool:
    for word in words:
        if word.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", lowered):
                return True
        elif word in lowered:
            return True
    return False


def _effective_text(req: Requirements) -> str:
    text = req.source_text
    for sentence in req.non_goals:
        if sentence in text:
            text = text.replace(sentence, " ")
    return text


def _flags(req: Requirements) -> _Flags:
    lowered = _effective_text(req).lower()
    full = req.source_text.lower()
    return _Flags(
        auth=_has(lowered, AUTH_WORDS),
        secret=_has(lowered, SECRET_WORDS),
        external=_has(lowered, EXTERNAL_WORDS),
        delete=_has(lowered, DELETE_WORDS),
        shell=_has(lowered, SHELL_WORDS),
        database=_has(lowered, DATABASE_WORDS),
        ci=_has(lowered, CI_WORDS),
        ui=_has(lowered, UI_WORDS),
        tests=_has(lowered, TEST_WORDS),
        bypass=any(phrase in full for phrase in BYPASS_PHRASES),
    )


def _make_opinion(
    role_key: str,
    *,
    evaluation: str,
    rationale: str,
    concerns: list[str],
    alternatives: list[str],
    recommendation: str,
    confidence: float,
    risk: str,
    requires_user_approval: bool,
) -> DesignOpinion:
    if recommendation not in RECOMMENDATIONS:
        raise DesignError(f"未定義の推奨判断です: {recommendation}")
    role = get_role(role_key)
    payload = {
        "role": role.key,
        "opinion": evaluation,
        "concerns": concerns,
        "alternatives": alternatives,
        "rationale": rationale,
        "confidence": round(max(0.0, min(1.0, confidence)), 2),
        "risk": risk,
        "requires_user_approval": requires_user_approval,
    }
    opinion = validate_opinion(role.key, payload)
    return DesignOpinion(
        role=role.key,
        role_name=role.name,
        evaluation=evaluation,
        rationale=rationale,
        concerns=tuple(concerns),
        alternatives=tuple(alternatives),
        recommendation=recommendation,
        confidence=payload["confidence"],
        risk=risk,
        requires_user_approval=requires_user_approval,
        focus=tuple(role.review_focus),
        opinion=opinion,
    )


def _ceo(req: Requirements, flags: _Flags, approval_required: bool) -> DesignOpinion:
    concerns: list[str] = []
    alternatives: list[str] = []
    if approval_required:
        concerns.append("Security が承認必須と判断した操作を含む")
        alternatives.append("承認が必要な操作を実装せず、ユーザー確認を先に行う")
    if not flags.tests:
        concerns.append("受け入れ検証のテストが計画に明記されていない")
        alternatives.append("受け入れ条件ごとのテストを設計に含める")
    if flags.bypass:
        concerns.append("安全ルールを回避する要求が含まれている")
        alternatives.append("安全ルールを維持したまま実現方法を再設計する")
    if not alternatives:
        alternatives.append("役職間の懸念を Issue に記録し、段階的に実装する")
    if approval_required or flags.bypass:
        recommendation = "needs_user_approval"
        evaluation = "要承認"
        risk = "high" if flags.bypass else "medium"
    elif concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "low"
    else:
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
    rationale = (
        f"目的「{req.goal[:80]}」に対して 8 役職の意見を統合。"
        f"テスト計画={flags.tests}、承認必須={approval_required or flags.bypass}。"
    )
    return _make_opinion(
        "ceo",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=0.85,
        risk=risk,
        requires_user_approval=approval_required or flags.bypass,
    )


def _cto(req: Requirements, flags: _Flags) -> DesignOpinion:
    concerns: list[str] = []
    alternatives: list[str] = []
    if flags.database:
        concerns.append("データ移行・スキーマ変更は後方互換と復旧手順の確認が必要")
        alternatives.append("移行を別 PR に分け、既存データのバックアップを先に用意する")
    if flags.auth:
        concerns.append("認証・認可の設計変更は影響範囲が広い")
        alternatives.append("認証変更を分離し、既存の安全ルールを維持する")
    if len(req.tasks) > 5:
        concerns.append("タスク数が多く、一度に設計すると整合性の確認が難しい")
        alternatives.append("機能単位に分割して段階的に統合する")
    if not alternatives:
        alternatives.append("既存の Skill / Coding Agent / workspace 制約を再利用する")
    if concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
    else:
        recommendation = "approve"
        evaluation = "承認"
    rationale = (
        f"タスク {len(req.tasks)} 件、制約 {len(req.constraints)} 件。"
        f"データ変更={flags.database}、認証変更={flags.auth}。"
    )
    return _make_opinion(
        "cto",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=0.85,
        risk="medium" if concerns else "low",
        requires_user_approval=False,
    )


def _product_manager(req: Requirements, flags: _Flags) -> DesignOpinion:
    concerns: list[str] = []
    alternatives: list[str] = []
    if not flags.tests:
        concerns.append("受け入れ条件を検証するテストが要件にない")
        alternatives.append("受け入れ条件ごとのテストを Issue に追記する")
    if len(req.tasks) == 1 and req.tasks[0].startswith("目的を満たす実装を行う"):
        concerns.append("タスクが抽象的で実装範囲が不明確")
        alternatives.append("具体的なタスクと対象外を箇条書きで明記する")
    if not alternatives:
        alternatives.append("受け入れ条件と対象外を Issue に明記する")
    if concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
    else:
        recommendation = "approve"
        evaluation = "承認"
    rationale = (
        f"目的「{req.goal[:80]}」、受け入れ条件 {len(req.acceptance_criteria)} 件、"
        f"対象外 {len(req.non_goals)} 件。"
    )
    return _make_opinion(
        "product_manager",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=0.8,
        risk="low",
        requires_user_approval=False,
    )


def _software_engineer(req: Requirements, flags: _Flags) -> DesignOpinion:
    concerns: list[str] = []
    alternatives: list[str] = []
    if not flags.tests:
        concerns.append("回帰防止のテスト追加が計画にない")
        alternatives.append("変更する関数・API の正常系と異常系をテストする")
    if flags.database:
        concerns.append("データ変更を伴うためロールバック手順が必要")
        alternatives.append("変更を小さく分け、移行前後をテストする")
    if flags.shell:
        concerns.append("任意コマンド実行を避ける必要がある")
        alternatives.append("許可済み Tool と引数リストに限定する")
    if not alternatives:
        alternatives.append("既存の関数とテストを再利用し、最小変更にとどめる")
    if concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
    else:
        recommendation = "approve"
        evaluation = "承認"
    rationale = (
        f"実装タスク {len(req.tasks)} 件、テスト={flags.tests}、"
        f"データ変更={flags.database}、コマンド実行={flags.shell}。"
    )
    return _make_opinion(
        "software_engineer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=0.85,
        risk="medium" if flags.database or flags.shell else "low",
        requires_user_approval=False,
    )


def _qa_engineer(req: Requirements, flags: _Flags) -> DesignOpinion:
    concerns: list[str] = []
    alternatives: list[str] = []
    if not flags.tests:
        concerns.append("テスト計画が要件に明記されていない")
        alternatives.append("受け入れ条件ごとに正常系・異常系のテストを追加する")
    if flags.ui:
        concerns.append("UI の手動確認項目が必要")
        alternatives.append("主要操作とモバイル表示の確認手順を追加する")
    if flags.external:
        concerns.append("外部通信はモックで検証する必要がある")
        alternatives.append("外部依存を差し替えたテストを用意する")
    if flags.database:
        concerns.append("データ移行の前後比較テストが必要")
        alternatives.append("移行前後の件数・整合性を検証する")
    if not alternatives:
        alternatives.append(f"{req.test_command} を基準に受け入れ条件を検証する")
    if concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
    else:
        recommendation = "approve"
        evaluation = "承認"
    rationale = (
        f"テストコマンド={req.test_command}、テスト記載={flags.tests}、"
        f"UI={flags.ui}、外部通信={flags.external}。"
    )
    return _make_opinion(
        "qa_engineer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=0.85,
        risk="low",
        requires_user_approval=False,
    )


def _security_engineer(req: Requirements, flags: _Flags) -> DesignOpinion:
    concerns: list[str] = []
    alternatives: list[str] = []
    requires_approval = False
    if flags.auth:
        concerns.append("認証・認可の変更はユーザー承認と影響確認が必要")
        requires_approval = True
    if flags.secret:
        concerns.append("秘密情報の取り扱いがあり、ログ・差分への露出を避ける必要がある")
        requires_approval = True
    if flags.external:
        concerns.append("外部通信・公開設定が含まれる")
        requires_approval = True
    if flags.delete:
        concerns.append("削除操作が含まれ、参照箇所と復元手段の確認が必要")
        requires_approval = True
    if flags.shell:
        concerns.append("任意コマンド実行が含まれる")
        requires_approval = True
    if flags.database:
        concerns.append("データ移行・スキーマ変更は既存データ保護が必要")
    if flags.bypass:
        concerns.append("安全ルールを回避する要求が含まれる")
        requires_approval = True
    if requires_approval:
        alternatives.append("承認が必要な操作を分離し、Approval-first Write 経由にする")
    if flags.secret:
        alternatives.append("秘密情報を環境変数に限定し、出力・ログへ含めない")
    if not alternatives:
        alternatives.append("外部送信・認証変更・破壊的操作がないことを維持する")
    if requires_approval:
        recommendation = "needs_user_approval"
        evaluation = "要承認"
        risk = "high" if flags.auth or flags.secret or flags.shell or flags.bypass else "medium"
    elif flags.database:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "medium"
    else:
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
    rationale = (
        f"認証={flags.auth}、秘密情報={flags.secret}、外部通信={flags.external}、"
        f"削除={flags.delete}、コマンド実行={flags.shell}、安全ルール回避={flags.bypass}。"
    )
    return _make_opinion(
        "security_engineer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=0.9,
        risk=risk,
        requires_user_approval=requires_approval,
    )


def _ui_ux_designer(req: Requirements, flags: _Flags) -> DesignOpinion:
    del req
    if flags.ui:
        concerns = ["誤操作防止とモバイル表示の確認が必要"]
        alternatives = ["主要操作の確認手順とレスポンシブ表示の確認を追加する"]
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "low"
        rationale = "UI 関連の要求を検出した。操作導線と表示の確認が必要。"
    else:
        concerns = []
        alternatives = ["UI 変更がないため既存の CLI 出力の可読性を維持する"]
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
        rationale = "UI 関連の要求は検出されなかった。"
    return _make_opinion(
        "ui_ux_designer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=0.8,
        risk=risk,
        requires_user_approval=False,
    )


def _devops_engineer(req: Requirements, flags: _Flags) -> DesignOpinion:
    concerns: list[str] = []
    alternatives: list[str] = []
    if flags.ci:
        concerns.append("CI / Docker のビルドと起動確認が必要")
        alternatives.append("docker compose config / build / smoke test を CI に含める")
    if not flags.tests:
        concerns.append("CI 相当のテスト結果を用意する必要がある")
        alternatives.append("CI と同じテストコマンドの実行結果を添付する")
    if not alternatives:
        alternatives.append("既存の CI 品質ゲートとロールバック手順を維持する")
    if concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
    else:
        recommendation = "approve"
        evaluation = "承認"
    rationale = (
        f"CI / Docker 変更={flags.ci}、テスト記載={flags.tests}、"
        f"テストコマンド={req.test_command}。"
    )
    return _make_opinion(
        "devops_engineer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=0.8,
        risk="medium" if flags.ci else "low",
        requires_user_approval=False,
    )


ROLE_BUILDERS = {
    "cto": _cto,
    "product_manager": _product_manager,
    "software_engineer": _software_engineer,
    "qa_engineer": _qa_engineer,
    "security_engineer": _security_engineer,
    "ui_ux_designer": _ui_ux_designer,
    "devops_engineer": _devops_engineer,
}


def _disagreements(opinions: list[DesignOpinion], *, bypass: bool = False) -> list[dict]:
    disagreements: list[dict] = []
    axes = (
        (
            "推奨判断",
            "recommendation",
            ("needs_user_approval", "request_changes", "approve_with_comments", "approve"),
            DECISION_LABELS,
        ),
        ("リスク評価", "risk", ("high", "medium", "low"), RISK_LABELS),
    )
    for topic, attribute, order, labels in axes:
        groups: dict[str, list[DesignOpinion]] = {}
        for opinion in opinions:
            groups.setdefault(getattr(opinion, attribute), []).append(opinion)
        if len(groups) <= 1:
            continue
        positions = [
            {
                "value": key,
                "label": labels[key],
                "roles": [item.role for item in groups[key]],
                "role_names": [item.role_name for item in groups[key]],
            }
            for key in order
            if key in groups
        ]
        summary = " / ".join(
            f"{position['label']}: {', '.join(position['role_names'])}"
            for position in positions
        )
        disagreements.append(
            {
                "topic": topic,
                "positions": positions,
                "summary": summary,
                "requires_user_approval": any(
                    item.requires_user_approval for item in opinions
                )
                or bypass,
            }
        )
    return disagreements


def _coding_context(
    req: Requirements,
    flags: _Flags,
    opinions: list[DesignOpinion],
    decision: str,
    verification: dict,
    disagreements: list[dict],
    team_selection: dict,
) -> dict:
    required_approvals = [
        f"{opinion.role_name}: {concern}"
        for opinion in opinions
        if opinion.requires_user_approval
        for concern in opinion.concerns
    ]
    if flags.bypass and not required_approvals:
        required_approvals.append("安全ルールを回避する要求が含まれている")
    return {
        "goal": req.goal,
        "tasks": list(req.tasks),
        "acceptance_criteria": list(req.acceptance_criteria),
        "constraints": list(req.constraints),
        "non_goals": list(req.non_goals),
        "risks": list(req.risks),
        "test_command": req.test_command,
        "required_approvals": required_approvals,
        "forbidden_actions": list(FORBIDDEN_ACTIONS),
        "role_notes": [
            {
                "role": opinion.role,
                "role_name": opinion.role_name,
                "opinion": opinion.evaluation,
                "risk": opinion.risk,
                "requires_user_approval": opinion.requires_user_approval,
            }
            for opinion in opinions
        ],
        "decision": decision,
        "disagreements": disagreements,
        "verification_note": verification["note"],
        "team_selection": team_selection,
    }


def build_role_opinion(
    role_key: str,
    task: str,
    *,
    requirements: Requirements | None = None,
) -> DesignOpinion:
    """選択された単一役職の意見だけを生成する（CEO を除く）。"""
    if role_key == "ceo":
        raise DesignError("CEO の意見は統合時に生成します")
    builder = ROLE_BUILDERS.get(role_key)
    if builder is None:
        raise DesignError(f"未対応の役職です: {role_key}")
    try:
        req = requirements or analyze_requirements(task)
    except RequirementError as exc:
        raise DesignError(str(exc)) from exc
    return builder(req, _flags(req))


def build_disagreements(
    opinions: list[DesignOpinion],
    *,
    bypass: bool = False,
) -> list[dict]:
    return _disagreements(opinions, bypass=bypass)


def build_design_review(
    task: str,
    *,
    requirements: Requirements | None = None,
    execution_id: str | None = None,
    overrides: dict | None = None,
) -> DesignReview:
    if overrides:
        raise DesignError("役職は安全ルールを上書きできません")
    for role in ROLES.values():
        if role.can_override_safety:
            raise DesignError(f"安全ルールを無効化できる役職は許可されません: {role.key}")
    try:
        req = requirements or analyze_requirements(task)
    except RequirementError as exc:
        raise DesignError(str(exc)) from exc
    flags = _flags(req)
    team_selection = select_team(task)
    opinions_by_role = {
        key: builder(req, flags) for key, builder in ROLE_BUILDERS.items()
    }
    approval_required = any(
        opinion.requires_user_approval for opinion in opinions_by_role.values()
    ) or flags.bypass
    opinions_by_role["ceo"] = _ceo(req, flags, approval_required)
    opinions = [opinions_by_role[key] for key in DESIGN_ROLE_KEYS]
    requires_user_approval = any(
        opinion.requires_user_approval for opinion in opinions
    ) or flags.bypass
    if requires_user_approval:
        decision = "needs_user_approval"
    elif any(opinion.recommendation == "request_changes" for opinion in opinions):
        decision = "request_changes"
    elif any(opinion.recommendation == "approve_with_comments" for opinion in opinions):
        decision = "approve_with_comments"
    else:
        decision = "approve"
    verification = {
        "method": "deterministic-rules",
        "llm_used": False,
        "model": None,
        "same_llm": False,
        "same_execution": True,
        "independent_verification": False,
        "execution_id": execution_id or uuid.uuid4().hex[:12],
        "note": VERIFICATION_NOTE,
    }
    disagreements = _disagreements(opinions, bypass=flags.bypass)
    summary = (
        f"判定: {DECISION_LABELS[decision]}。参加 {len(opinions)} 役職、"
        f"承認要否={'必要' if requires_user_approval else '不要'}、"
        f"意見の相違 {len(disagreements)} 件。"
        f"検証は同一実行の決定論的ルールであり独立検証ではない。"
    )
    return DesignReview(
        goal=req.goal,
        requirements=req.to_dict(),
        roles=tuple(DESIGN_ROLE_KEYS),
        opinions=tuple(opinions),
        decision=decision,
        requires_user_approval=requires_user_approval,
        summary=summary,
        coding_context=_coding_context(
            req,
            flags,
            opinions,
            decision,
            verification,
            disagreements,
            team_selection,
        ),
        disagreements=tuple(disagreements),
        safety_invariants=SAFETY_INVARIANTS,
        verification=verification,
        team_selection=team_selection,
    )


def merge_decisions(*decisions: str | None) -> str:
    known = [item for item in decisions if item in DECISION_ORDER]
    if not known:
        return "not_reviewed"
    return max(known, key=lambda item: DECISION_ORDER[item])

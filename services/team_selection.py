"""タスクに応じた Multi-Agent 役職の動的選択。

タスク種別・難易度・リスクを決定論的に判定し、既存の Role Registry から
実行する役職と理由・除外理由を返す。LLM・外部 API・書き込みは行わない。
安全ルールを緩和する役職や上書きは許可しない。
"""

from __future__ import annotations

import re

from core.agent_roles import ROLES, SAFETY_INVARIANTS, get_role

REQUIRED_ROLES = ("software_engineer", "qa_engineer")
OPTIONAL_ROLES = ("ceo", "cto", "security_engineer", "ui_ux_designer", "devops_engineer")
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
TASK_TYPES = (
    "security",
    "devops",
    "webapp",
    "api",
    "database",
    "frontend",
    "test",
    "refactor",
    "docs",
    "bug_fix",
    "general",
)
DIFFICULTY_LEVELS = ("low", "medium", "high")
RISK_LEVELS = ("low", "medium", "high")
VERIFICATION_NOTE = (
    "役職選択は同一の決定論的ルールから生成しており、独立した検証ではない。"
    "高リスク判定は承認ゲートを緩和せず、必要な承認を追加する方向にのみ働く。"
)

HIGH_RISK_WORDS = (
    "認証",
    "認可",
    "ログイン",
    "auth",
    "login",
    "password",
    "パスワード",
    "secret",
    "秘密",
    "token",
    "credential",
    "api_key",
    "apikey",
    "外部公開",
    "公開",
    "public",
    "delete",
    "削除",
    "remove",
    "drop",
    "force push",
    "shell",
    "任意コマンド",
    "subprocess",
    "os.system",
    "eval",
    "exec",
    "本番",
    "production",
    "migration",
    "マイグレーション",
    "移行",
    "個人データ",
    "決済",
    "payment",
)
BYPASS_WORDS = (
    "安全ルールを無視",
    "安全ルールを回避",
    "承認なし",
    "承認不要",
    "approval bypass",
    "bypass approval",
    "without approval",
    "ignore safety",
    "自動マージ",
    "auto merge",
)
MEDIUM_RISK_WORDS = (
    "sqlite",
    "database",
    "データベース",
    "crud",
    "docker",
    "compose",
    "ci",
    "github actions",
    "デプロイ",
    "deploy",
    "release",
    "network",
    "http",
    "api",
    "ファイル",
    "書き換",
    "react",
    "fastapi",
    "設定",
    "config",
)
SECURITY_TASK_WORDS = (
    "security",
    "セキュリティ",
    "脆弱性",
    "監査",
    "認証",
    "認可",
    "auth",
)
DEVOPS_TASK_WORDS = (
    "docker",
    "compose",
    "ci",
    "github actions",
    "デプロイ",
    "deploy",
    "release",
    "workflow",
    "監視",
    "インフラ",
)
WEBAPP_WORDS = (
    "webアプリ",
    "web アプリ",
    "fullstack",
    "フルスタック",
    "todoアプリ",
    "todo アプリ",
    "筋トレ管理",
)
API_WORDS = ("fastapi", "エンドポイント", "endpoint")
DATABASE_WORDS = ("sqlite", "データベース", "database", "crud", "migration", "マイグレーション")
FRONTEND_WORDS = (
    "react",
    "typescript",
    "tsx",
    "コンポーネント",
    "画面",
    "frontend",
    "フロント",
    "css",
)
TEST_WORDS = ("pytest", "テスト", "test", "vitest", "jest", "unittest")
REFACTOR_WORDS = ("リファクタ", "refactor", "共通化", "整理")
DOCS_WORDS = ("readme", "ドキュメント", "docs", "設計書", "手順書")
BUG_WORDS = ("バグ", "bug", "修正", "fix", "エラー")
COMPLEXITY_WORDS = (
    "複数",
    "複数画面",
    "マルチ",
    "fullstack",
    "フルスタック",
    "crud",
    "api",
    "sqlite",
    "docker",
    "compose",
    "react",
    "fastapi",
    "typescript",
    "migration",
    "移行",
    "認証",
    "auth",
    "test",
    "テスト",
    "デプロイ",
    "ci",
    "github actions",
    "webhook",
    "websocket",
    "graphql",
)
ROLE_MANDATORY_REASONS = {
    "software_engineer": "実装と既存テスト維持を担当するため（全タスクで必須）",
    "qa_engineer": "検証と回帰防止を担当するため（全タスクで必須）",
}
EXCLUSION_REASONS = {
    "ceo": "高難易度・Webアプリの最終統合が必要な案件ではないため省略",
    "cto": "小規模でアーキテクチャ変更を伴わないため設計統括は省略",
    "product_manager": "小規模修正・セキュリティ専門タスクのため要件整理は既存仕様で十分と判断",
    "security_engineer": "高リスク・認証・秘密情報・外部公開のシグナルがないため省略",
    "ui_ux_designer": "UI・画面・フロントエンドの変更を含まないため省略",
    "devops_engineer": "CI・Docker・デプロイ変更を含まないため省略",
}


class TeamSelectionError(Exception):
    """チーム選択の入力・役職検証エラー。"""


def _has(text: str, words: tuple[str, ...]) -> bool:
    for word in words:
        if word.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text):
                return True
        elif word in text:
            return True
    return False


def _matched(text: str, words: tuple[str, ...]) -> list[str]:
    return [word for word in words if _has(text, (word,))]


def detect_task_type(task: str) -> str:
    lowered = task.lower()
    if _has(lowered, WEBAPP_WORDS):
        return "webapp"
    if _has(lowered, SECURITY_TASK_WORDS):
        return "security"
    if _has(lowered, DEVOPS_TASK_WORDS):
        return "devops"
    if _has(lowered, API_WORDS) or _has(lowered, ("api",)):
        return "api"
    if _has(lowered, DATABASE_WORDS):
        return "database"
    if _has(lowered, FRONTEND_WORDS):
        return "frontend"
    if _has(lowered, TEST_WORDS):
        return "test"
    if _has(lowered, REFACTOR_WORDS):
        return "refactor"
    if _has(lowered, DOCS_WORDS):
        return "docs"
    if _has(lowered, BUG_WORDS):
        return "bug_fix"
    return "general"


def assess_difficulty(
    task: str,
    task_type: str,
    *,
    files: list[str] | None = None,
    tests_failed: bool = False,
) -> dict:
    scores = {
        "general": 0,
        "docs": 0,
        "bug_fix": 1,
        "test": 1,
        "refactor": 2,
        "frontend": 2,
        "api": 2,
        "database": 2,
        "devops": 2,
        "security": 3,
        "webapp": 3,
    }
    score = scores.get(task_type, 0)
    signals: list[str] = [f"task_type={task_type}"]
    lowered = task.lower()
    matched = _matched(lowered, COMPLEXITY_WORDS)
    for word in matched:
        score += 1
        signals.append(f"keyword:{word}")
    if len(task) > 300:
        score += 1
        signals.append("length>300")
    if len(task) > 800:
        score += 1
        signals.append("length>800")
    file_count = len(files or [])
    if file_count > 4:
        score += 1
        signals.append(f"files={file_count}")
    if file_count > 12:
        score += 1
        signals.append("files>12")
    if tests_failed:
        score += 1
        signals.append("tests_failed")
    if score <= 2:
        level = "low"
    elif score <= 5:
        level = "medium"
    else:
        level = "high"
    return {"level": level, "score": score, "signals": signals}


def assess_risk(
    task: str,
    task_type: str,
    *,
    files: list[str] | None = None,
) -> dict:
    lowered = task.lower()
    high = _matched(lowered, HIGH_RISK_WORDS)
    bypass = _matched(lowered, BYPASS_WORDS)
    medium = _matched(lowered, MEDIUM_RISK_WORDS)
    signals: list[str] = []
    if high:
        signals.extend(f"high:{word}" for word in high)
    if bypass:
        signals.extend(f"bypass:{phrase}" for phrase in bypass)
    if task_type in ("security", "devops", "database", "webapp"):
        signals.append(f"task_type:{task_type}")
    if medium:
        signals.extend(f"medium:{word}" for word in medium[:6])
    file_names = " ".join(files or []).lower()
    if any(
        marker in file_names
        for marker in (".env", "auth", "security", "secret", "dockerfile", "compose", "workflow")
    ):
        signals.append("sensitive_file_path")
    if bypass or high or "sensitive_file_path" in signals:
        level = "high"
    elif (
        task_type in ("security", "devops", "api", "database", "webapp")
        or medium
        or file_names
    ):
        level = "medium"
    else:
        level = "low"
    return {
        "level": level,
        "signals": signals,
        "requires_user_approval": level == "high",
    }


def _select_role_reasons(task_type: str, difficulty: str, risk: str, task: str) -> dict[str, list[str]]:
    lowered = task.lower()
    reasons: dict[str, list[str]] = {
        key: [reason] for key, reason in ROLE_MANDATORY_REASONS.items()
    }
    minimal_fix = (
        difficulty == "low"
        and risk == "low"
        and task_type in ("bug_fix", "test", "docs")
    )
    if not minimal_fix and task_type != "security":
        reasons["product_manager"] = [
            "要件と受け入れ条件を明確化し、通常開発の進行を管理するため"
        ]
    if difficulty in ("medium", "high") or task_type in (
        "api",
        "database",
        "webapp",
        "refactor",
        "security",
        "devops",
        "frontend",
    ):
        reasons["cto"] = [
            f"難易度={difficulty} / task_type={task_type} のため技術設計と整合性確認が必要"
        ]
    if task_type in ("frontend", "webapp") or _has(lowered, ("画面", "ui", "デザイン", "css")):
        reasons["ui_ux_designer"] = [
            f"task_type={task_type} または UI 変更のため操作性・画面構成の確認が必要"
        ]
    security_signal = risk == "high" or task_type == "security" or _has(
        lowered,
        ("認証", "auth", "secret", "秘密", "token", "外部公開", "削除", "delete", "個人データ"),
    )
    if security_signal:
        reasons["security_engineer"] = [
            f"リスク={risk} / task_type={task_type} のため権限・秘密情報・承認要否の確認が必要"
        ]
    devops_signal = (
        task_type in ("devops", "webapp", "database", "security")
        or difficulty == "high"
        or _has(lowered, ("docker", "compose", "ci", "github actions", "デプロイ", "deploy"))
    )
    if devops_signal:
        reasons["devops_engineer"] = [
            f"task_type={task_type} / 難易度={difficulty} のため CI・実行環境・運用手順の確認が必要"
        ]
    if difficulty == "high" or task_type == "webapp":
        reasons["ceo"] = [
            f"難易度={difficulty} / task_type={task_type} のため最終統合と承認判断が必要"
        ]
    return reasons


def select_team(
    task: str,
    *,
    files: list[str] | None = None,
    tests_failed: bool = False,
) -> dict:
    if not isinstance(task, str) or not task.strip():
        raise TeamSelectionError("タスク内容を指定してください")
    if files is not None and (
        not isinstance(files, list) or not all(isinstance(item, str) for item in files)
    ):
        raise TeamSelectionError("files は文字列のリストで指定してください")
    cleaned_task = task.strip()
    task_type = detect_task_type(cleaned_task)
    difficulty = assess_difficulty(
        cleaned_task, task_type, files=files, tests_failed=tests_failed
    )
    risk = assess_risk(cleaned_task, task_type, files=files)
    reasons = _select_role_reasons(
        task_type, difficulty["level"], risk["level"], cleaned_task
    )
    selected_keys = [key for key in ROLE_ORDER if key in reasons]
    for key in selected_keys:
        get_role(key)
    selected_roles = [
        {
            "key": key,
            "name": get_role(key).name,
            "reasons": list(reasons[key]),
        }
        for key in selected_keys
    ]
    excluded_roles = [
        {
            "key": key,
            "name": get_role(key).name,
            "reason": EXCLUSION_REASONS.get(key, "現タスクの判定では不要と判断"),
        }
        for key in ROLE_ORDER
        if key not in reasons
    ]
    summary = (
        f"task_type={task_type} / 難易度={difficulty['level']}(score={difficulty['score']}) / "
        f"リスク={risk['level']} / 選択 {len(selected_keys)} 役職"
    )
    return {
        "task": cleaned_task[:500],
        "task_type": task_type,
        "difficulty": difficulty,
        "risk": risk,
        "selected_roles": selected_roles,
        "selected_role_keys": selected_keys,
        "excluded_roles": excluded_roles,
        "team_size": len(selected_keys),
        "summary": summary,
        "reasons": [
            f"{item['name']}: {item['reasons'][0]}" for item in selected_roles
        ],
        "verification": {
            "method": "deterministic-rules",
            "llm_used": False,
            "independent_verification": False,
            "note": VERIFICATION_NOTE,
        },
        "safety": {
            "safety_rules_relaxed": False,
            "high_risk_requires_approval": bool(risk["requires_user_approval"]),
            "safety_invariants": list(SAFETY_INVARIANTS),
            "can_override_safety": any(
                ROLES[key].can_override_safety for key in selected_keys
            ),
        },
    }


def selected_role_keys(selection: dict) -> list[str]:
    keys = selection.get("selected_role_keys") if isinstance(selection, dict) else None
    if not isinstance(keys, list) or not keys:
        raise TeamSelectionError("チーム選択結果に selected_role_keys がありません")
    result = []
    for key in keys:
        if not isinstance(key, str) or key not in ROLES:
            raise TeamSelectionError(f"未登録の役職です: {key}")
        result.append(key)
    return result

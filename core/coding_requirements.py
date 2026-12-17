"""自然言語タスクから構造化された要件を抽出する。

決定論的なキーワード・文分割のみで動作し、LLM や外部 API は使わない。
PR 作成やコード変更は行わない。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_TASK_CHARS = 20_000
ACTION_WORDS = (
    "作",
    "実装",
    "追加",
    "修正",
    "直",
    "生成",
    "作成",
    "変更",
    "対応",
    "create",
    "add",
    "implement",
    "fix",
    "build",
    "update",
    "write",
    "refactor",
)
NON_GOAL_WORDS = (
    "しない",
    "しないで",
    "不要",
    "対象外",
    "除く",
    "禁止",
    "do not",
    "don't",
    "no need",
    "out of scope",
)
RISK_KEYWORDS = (
    (("auth", "認証", "ログイン", "権限"), "認証・認可の変更は既存利用者への影響確認が必要"),
    (("migration", "移行", "スキーマ", "database", "db"), "データ移行・スキーマ変更は既存データ保護が必要"),
    (("delete", "削除", "remove"), "削除処理は参照箇所と復元手段の確認が必要"),
    (("外部", "network", "api", "http", "公開"), "外部通信・公開設定は承認と安全確認が必要"),
    (("secret", "token", "password", "秘密"), "秘密情報の扱いを最小化し、ログ・差分へ含めない"),
    (("shell", "subprocess", "コマンド"), "任意コマンド実行を避け、許可済み操作に限定する"),
)


class RequirementError(ValueError):
    """要件入力の検証失敗。"""


@dataclass(frozen=True)
class Requirements:
    goal: str
    tasks: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    constraints: tuple[str, ...]
    non_goals: tuple[str, ...]
    risks: tuple[str, ...]
    test_command: str
    source_text: str

    def to_dict(self) -> dict:
        return {
            "goal": self.goal,
            "tasks": list(self.tasks),
            "acceptance_criteria": list(self.acceptance_criteria),
            "constraints": list(self.constraints),
            "non_goals": list(self.non_goals),
            "risks": list(self.risks),
            "test_command": self.test_command,
        }

    def to_markdown(self) -> str:
        def bullets(items: tuple[str, ...]) -> str:
            return "\n".join(f"- {item}" for item in items)

        return (
            "# 要件定義\n\n"
            f"## 目的\n{self.goal}\n\n"
            f"## タスク\n{bullets(self.tasks)}\n\n"
            f"## 受け入れ条件\n{bullets(self.acceptance_criteria)}\n\n"
            f"## 制約\n{bullets(self.constraints)}\n\n"
            f"## 対象外\n{bullets(self.non_goals)}\n\n"
            f"## リスク\n{bullets(self.risks)}\n\n"
            f"## テストコマンド\n`{self.test_command}`\n"
        )


def _unique(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        cleaned = re.sub(r"\s+", " ", item).strip(" -・\t")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return tuple(result)


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?:\n+|。|(?<=[.!?])\s+)", text)
    return [part.strip(" -・*#\t") for part in parts if part.strip(" -・*#\t")]


def _infer_test_command(text: str) -> str:
    lowered = text.lower()
    if any(word in lowered for word in ("docker", "compose")):
        return "docker compose config"
    if any(
        word in lowered
        for word in ("npm", "node", "javascript", "typescript", "react", "vue", "vite")
    ):
        return "npm test"
    return "python -m pytest"


def analyze_requirements(text: str) -> Requirements:
    if not isinstance(text, str) or not text.strip():
        raise RequirementError("タスク内容が空です")
    if len(text) > MAX_TASK_CHARS:
        raise RequirementError(f"タスク内容は {MAX_TASK_CHARS} 文字以内です")
    source = text.strip()
    sentences = _sentences(source)
    if not sentences:
        raise RequirementError("タスク内容を解釈できません")
    goal = sentences[0][:240]
    lowered = source.lower()

    task_items: list[str] = [
        sentence
        for sentence in sentences
        if any(word in sentence.lower() for word in ACTION_WORDS)
        and not any(word in sentence.lower() for word in NON_GOAL_WORDS)
    ]
    for line in source.splitlines():
        stripped = line.strip()
        if re.match(r"^(?:[-*・]|\d+[.)])\s+", stripped):
            item = re.sub(r"^(?:[-*・]|\d+[.)])\s+", "", stripped)
            if any(word in item.lower() for word in ACTION_WORDS) and not any(
                word in item.lower() for word in NON_GOAL_WORDS
            ):
                task_items.append(item)
    if not task_items:
        task_items = [f"目的を満たす実装を行う: {goal}"]
    tasks = _unique(task_items)

    acceptance = ["実行可能なテストが全て成功する", "変更は対象ワークスペース内に限定される"]
    if any(word in lowered for word in ("cli", "コマンド", "オプション")):
        acceptance.append("CLI の出力と終了コードが要件どおりである")
    if any(word in lowered for word in ("api", "json", "エンドポイント")):
        acceptance.append("入出力の形式とエラー時の挙動が検証されている")
    if any(word in lowered for word in ("review", "レビュー", "pr", "pull request")):
        acceptance.append("変更内容がレビュー結果と承認要否を伴って確認できる")

    constraints = [
        "ローカル LLM（Ollama）のみを使用し、有料 API を使わない",
        "変更は対象ワークスペース内に限定する",
        "秘密情報を読み書き・ログ出力しない",
        "commit / push / PR 作成はユーザー承認後に行う",
    ]
    if any(word in lowered for word in ("既存", "データ", "database", "db", "移行")):
        constraints.append("既存データを破壊・損失させない")

    non_goals = [sentence for sentence in sentences if any(word in sentence.lower() for word in NON_GOAL_WORDS)]
    if not non_goals:
        non_goals = ["要件に明記されていない機能追加"]

    risks: list[str] = []
    for words, message in RISK_KEYWORDS:
        if any(word in lowered for word in words):
            risks.append(message)
    if not risks:
        risks.append("テスト不足による回帰")

    return Requirements(
        goal=goal,
        tasks=tasks,
        acceptance_criteria=_unique(acceptance),
        constraints=_unique(constraints),
        non_goals=_unique(non_goals),
        risks=_unique(risks),
        test_command=_infer_test_command(source),
        source_text=source,
    )

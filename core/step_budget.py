"""Agent のステップ予算・進捗チェックポイント・再計画・文脈要約を管理する。

上限ステップを超えないよう残りステップを明示し、探索の長期化を防ぐ。
秘密情報やファイル内容は保持せず、構造化された進捗だけを扱う。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class StepBudget:
    max_steps: int
    used: int = 0
    remaining: int = 0
    checkpoints: list[dict] = field(default_factory=list)
    replans: int = 0
    context_summaries: int = 0
    replan_events: list[dict] = field(default_factory=list)
    _triggers: set[int] = field(default_factory=set, repr=False)
    _emitted: set[int] = field(default_factory=set, repr=False)
    _checkpoint_steps: set[int] = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        if self.max_steps < 1:
            self.max_steps = 1
        candidates = {1, 2, max(1, self.max_steps // 2)}
        self._triggers = {value for value in candidates if value < self.max_steps}
        self.remaining = max(0, self.max_steps - self.used)

    def enter_step(self, step: int) -> int:
        self.used = max(0, min(step, self.max_steps))
        self.remaining = max(0, self.max_steps - self.used)
        return self.remaining

    def maybe_checkpoint(self, step: int, state: dict | None = None) -> dict | None:
        if step in self._checkpoint_steps:
            return None
        if self.remaining not in self._triggers or self.remaining in self._emitted:
            return None
        self._checkpoint_steps.add(step)
        self._emitted.add(self.remaining)
        state = state or {}
        kind = "finalize" if self.remaining <= 2 else "replan"
        files = [str(item) for item in (state.get("files_changed") or [])][-8:]
        latest_test = state.get("latest_test_outcome")
        fixes = int(state.get("fixes") or 0)
        record = {
            "step": step,
            "remaining_steps": self.remaining,
            "kind": kind,
            "files_changed": files,
            "latest_test_outcome": latest_test,
            "fixes": fixes,
        }
        self.checkpoints.append(record)
        if kind == "finalize":
            prompt = (
                f"残りステップは {self.remaining} です。新しい探索や読み直しを増やさず、"
                "完了検証で不足している条件だけを最小の Tool 呼び出しで修正し、"
                "条件を満たしたら final を返してください。"
            )
        else:
            prompt = (
                f"進捗チェックポイント（ステップ {step}/{self.max_steps}、残り {self.remaining}）。"
                f"変更ファイル={files}, 最新テスト={latest_test or 'なし'}, 修正回数={fixes}。"
                "不足している作業だけを次に行い、不要な Tool の繰り返しや探索を避けてください。"
            )
        return {"record": record, "prompt": prompt}

    def note_replan(
        self,
        *,
        step: int,
        category: str,
        message: str = "",
        error_code: str | None = None,
    ) -> None:
        self.replans += 1
        if len(self.replan_events) < 50:
            event = {
                "step": step,
                "category": category,
                "remaining_steps": self.remaining,
            }
            if error_code:
                event["error_code"] = error_code
            if message:
                event["message"] = message[:160]
            self.replan_events.append(event)

    def note_context_summary(self) -> None:
        self.context_summaries += 1

    def as_dict(self) -> dict:
        return {
            "max_steps": self.max_steps,
            "used_steps": self.used,
            "remaining_steps": self.remaining,
            "checkpoints": list(self.checkpoints),
            "replans": self.replans,
            "replan_events": list(self.replan_events),
            "context_summaries": self.context_summaries,
        }


def error_recovery_guidance(
    *,
    error_code: str | None,
    error_message: str,
    remaining_steps: int,
) -> dict:
    code = str(error_code or "")
    if code in {
        "unknown_tool",
        "invalid_arguments",
        "missing_argument",
        "unknown_argument",
        "invalid_argument_type",
        "invalid_argument_enum",
        "argument_too_long",
        "invalid_argument_range",
    }:
        category = "tool_protocol"
        guidance = (
            "利用可能な Tool 名と JSON Schema を確認し、Tool を1つだけ正しい引数で呼び出してください。"
            "同じ不正な呼び出しを繰り返さないでください。"
        )
    elif code in {
        "invalid_path",
        "absolute_path_forbidden",
        "outside_workspace",
        "protected_path",
        "secret_file_forbidden",
        "permission_denied",
    }:
        category = "path_security"
        guidance = (
            "ワークスペース内の相対パスだけを使用し、保護・秘密・外部パスは扱わないでください。"
            "list_files で存在するパスを確認してから操作してください。"
        )
    elif code in {"duplicate_call", "duplicate_invalid_call", "repeated_fix"}:
        category = "stall"
        guidance = (
            "同じ Tool・引数・修正を繰り返さないでください。直前の結果と失敗分析を読み、"
            "別の原因仮説または別の安全な一手へ切り替えてください。"
        )
    elif code == "approval_required":
        category = "approval"
        guidance = (
            "既存テストや公開APIの変更は承認が必要です。無断で変更せず、実装側を修正するか"
            "理由を明示してユーザー承認を要求してください。"
        )
    else:
        category = "tool_error"
        guidance = (
            "Tool のエラー内容を確認し、同じ呼び出しを繰り返さず入力を修正して再実行してください。"
        )
    remaining = (
        f"残りステップ: {remaining_steps}。"
        if remaining_steps > 0
        else "残りステップはありません。"
    )
    message = f"再計画（{category}）: {guidance}{remaining}"
    if error_message:
        message += f"\n直前のエラー: {error_message[:200]}"
    return {"category": category, "prompt": message}


def build_progress_summary(result: object, *, remaining_steps: int) -> str:
    files = list(getattr(result, "files_changed", []) or [])[-8:]
    tests = list(getattr(result, "tests", []) or [])
    latest_test = tests[-1].get("outcome") if tests and isinstance(tests[-1], dict) else None
    steps = int(getattr(result, "steps", 0) or 0)
    fixes = int(getattr(result, "fixes", 0) or 0)
    errors = len(getattr(result, "errors", []) or [])
    return (
        "進捗要約（古い履歴を省略）: "
        f"steps={steps}, remaining_steps={remaining_steps}, "
        f"files_changed={files}, latest_test={latest_test or 'なし'}, "
        f"fixes={fixes}, errors={errors}。"
        "直前の Tool 結果と未完了条件を確認し、同じ失敗を繰り返さず次の1手だけを実行してください。"
    )


def compact_messages(
    messages: list[dict], *, summary_text: str, max_messages: int = 24
) -> tuple[list[dict], bool]:
    if len(messages) <= max_messages:
        return messages, False
    prefix: list[dict] = []
    for message in messages:
        prefix.append(message)
        if message.get("role") == "user":
            break
    if not prefix:
        prefix = [messages[0]]
    summary = {"role": "system", "content": summary_text}
    remaining_slots = max_messages - len(prefix) - 1
    if remaining_slots < 1:
        return [*prefix, summary], True
    start = len(messages) - remaining_slots
    if start < len(prefix):
        start = len(prefix)
    tail = messages[start:]
    return [*prefix, summary, *tail], True

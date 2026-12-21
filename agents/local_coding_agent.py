"""ローカル LLM 駆動の Coding Agent MVP。

要件を受け取り、Tool を通じてワークスペースへコードを生成・編集し、
テスト実行と最大 3 回の修正ループを行う。RyotaOS 本体は書き換えない。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from core.api_contract import (
    compare_public_api,
    compare_test_files,
    snapshot_public_api,
    snapshot_test_files,
    task_requires_api_preservation,
)
from core.completion_verification import (
    build_completion_feedback,
    snapshot_workspace_files,
    verify_task_completion,
)
from core.execution_trace import (
    AUTO_FIX_ATTEMPTED,
    COMPLETION_VERIFIED,
    FILE_CHANGED,
    STEP_LIMIT_REACHED,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_STARTED,
    TEST_COMPLETED,
    TOOL_CALLED,
    TOOL_COMPLETED,
    TRACE_LOG_NAME,
    ExecutionTraceRecorder,
    classify_tool_error,
    count_security_violations,
    is_security_violation,
    latest_test_counts,
    test_counts_from_text,
    unique_error_codes,
)
from core.llm import ChatResult, LLMProvider
from core.step_budget import (
    StepBudget,
    build_progress_summary,
    compact_messages,
    error_recovery_guidance,
)
from core.test_failure_analysis import (
    analyze_test_failure,
    format_test_failure_analysis,
)
from core.tools import (
    ToolContext,
    ToolRegistry,
    ToolResult,
    build_tool_registry,
    detect_test_command,
)
from services.failure_learning import classify_failure, detect_task_type

MAX_STEPS = 16
MAX_FIX_ATTEMPTS = 3
MAX_INVALID_TOOL_RETRIES = 3
MAX_TOOL_MESSAGE_CHARS = 12_000
MAX_TEST_OUTPUT_CHARS = 4_000
AGENT_MAX_TOKENS = 1200
MUTATING_TOOLS = {"write_file", "edit_file"}
TOOL_PROMPT_PROFILES = ("standard", "explicit_schema")
INVALID_TOOL_ERROR_CODES = {
    "unknown_tool",
    "invalid_arguments",
    "missing_argument",
    "unknown_argument",
    "invalid_argument_type",
    "invalid_argument_enum",
    "argument_too_long",
    "invalid_argument_range",
    "invalid_path",
    "absolute_path_forbidden",
    "outside_workspace",
    "protected_path",
    "secret_file_forbidden",
    "permission_denied",
}


class CodingAgentRunError(Exception):
    """Agent 実行の設定・入力エラー。"""


@dataclass
class CodingAgentResult:
    status: str
    summary: str
    workspace: str
    model: str
    steps: int = 0
    tool_calls: list[dict] = field(default_factory=list)
    files_changed: list[str] = field(default_factory=list)
    tests: list[dict] = field(default_factory=list)
    fixes: int = 0
    duplicate_calls: int = 0
    errors: list[str] = field(default_factory=list)
    duration_ms: int = 0
    llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    inference_ms: int = 0
    failure_category: str | None = None
    failure_learning_applied: bool = False
    api_contract: dict = field(default_factory=dict)
    test_integrity: dict = field(default_factory=dict)
    approval_requests: list[dict] = field(default_factory=list)
    invalid_tool_calls: int = 0
    unknown_tool_calls: int = 0
    tool_prompt_profile: str = "standard"
    repeated_fix_calls: int = 0
    repeated_invalid_calls: int = 0
    fix_history: list[dict] = field(default_factory=list)
    test_failure_analyses: list[dict] = field(default_factory=list)
    completion_verification: dict = field(default_factory=dict)
    completion_rejections: list[dict] = field(default_factory=list)
    step_budget: dict = field(default_factory=dict)
    trace_id: str = ""
    execution_trace: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "summary": self.summary,
            "workspace": self.workspace,
            "model": self.model,
            "steps": self.steps,
            "tool_calls": list(self.tool_calls),
            "files_changed": list(self.files_changed),
            "tests": list(self.tests),
            "fixes": self.fixes,
            "duplicate_calls": self.duplicate_calls,
            "errors": list(self.errors),
            "duration_ms": self.duration_ms,
            "llm_calls": self.llm_calls,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "inference_ms": self.inference_ms,
            "failure_category": self.failure_category,
            "failure_learning_applied": self.failure_learning_applied,
            "api_contract": dict(self.api_contract),
            "test_integrity": dict(self.test_integrity),
            "approval_requests": list(self.approval_requests),
            "invalid_tool_calls": self.invalid_tool_calls,
            "unknown_tool_calls": self.unknown_tool_calls,
            "tool_prompt_profile": self.tool_prompt_profile,
            "repeated_fix_calls": self.repeated_fix_calls,
            "repeated_invalid_calls": self.repeated_invalid_calls,
            "fix_history": list(self.fix_history),
            "test_failure_analyses": list(self.test_failure_analyses),
            "completion_verification": dict(self.completion_verification),
            "completion_rejections": list(self.completion_rejections),
            "step_budget": dict(self.step_budget),
            "trace_id": self.trace_id,
        }


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def slugify(text: str, *, fallback: str = "task") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    slug = slug[:48].strip("-")
    if slug:
        return slug
    return f"{fallback}-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}"


def resolve_workspace(base: Path, name: str | None, task: str) -> Path:
    root = base.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    candidate = (root / (name or slugify(task))).resolve()
    if candidate == root or root not in candidate.parents:
        raise CodingAgentRunError("ワークスペースは指定ディレクトリ配下にしてください")
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


SYSTEM_PROMPT = """あなたは RyotaOS のローカル Coding Agent です。
ワークスペース: {workspace}

ルール:
- 必ず Tool を使って作業し、1 回の応答で Tool は 1 つだけ呼ぶ。ファイル内容を推測で書かない。
- 変更前に inspect_project / list_files / read_file で確認する。
- パスはワークスペース内の相対パスのみ指定する。絶対パス・~・.. は禁止。ルートは "."。
- コードを書いたら run_tests を実行し、失敗したら原因を読み取って edit_file で修正する。
- run_tests は引数なし、または "pytest -q" / "python -m pytest -q" / "npm test" など許可形式のみ使う。
- edit_file の old は一意になるよう前後行を含める。見つからない・複数ある場合は read_file で確認する。
- Tool がエラーを返したらメッセージの案内に従って引数を修正し、同じ失敗を繰り返さない。
- 利用可能な Tool 名以外は呼び出さない。final は Tool ではない。arguments は Tool の JSON Schema に一致させる。
- テスト失敗の修正は最大 {max_fixes} 回。同じ Tool と同じ引数・同じ修正の繰り返しは禁止。
- テスト失敗時は失敗テスト名・エラー箇所・関連コード・fix_history を確認し、原因仮説を変えて修正する。
- テストが成功したら追加調査や再実行をせず、すぐ final を返す。
- 完了前に変更差分・必須ファイル・テスト成功・公開API互換・既存テスト不変を確認する。
- 変更が必要なのに差分がなければ完了しない。
- 既存の公開関数名・引数・戻り値・例外・既存テストを無断で変更しない。リファクタでは公開APIを維持する。
- 残りステップと進捗チェックポイントを意識し、不足作業だけに絞って同じ失敗を繰り返さない。
- ワークスペース外、秘密情報、任意のシェルコマンドは扱わない。
- 出力は JSON のみ。Markdown のコードフェンスは使わない。

Tool を使う場合:
{{"tool": "<tool_name>", "arguments": {{...}}}}

完了した場合（final は Tool として呼ばず、この応答形式で返す）:
{{"final": {{"summary": "何を実装し、テストがどうなったか"}}}}
"""


def _extract_json(text: str) -> object | None:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    decoder = json.JSONDecoder()
    for index, char in enumerate(stripped):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(stripped[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _final_summary_from_arguments(arguments: object) -> str:
    if isinstance(arguments, str):
        text = arguments.strip()
        return text or "完了"
    if isinstance(arguments, dict):
        for key in ("summary", "message", "result"):
            value = arguments.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return "完了"


def _call_from_content(content: str) -> dict | None:
    parsed = _extract_json(content)
    if not isinstance(parsed, dict):
        return None
    if isinstance(parsed.get("tool"), str):
        if parsed["tool"] == "final":
            return None
        arguments = parsed.get("arguments")
        return {
            "name": parsed["tool"],
            "arguments": arguments if isinstance(arguments, dict) else {},
        }
    if isinstance(parsed.get("name"), str) and isinstance(parsed.get("arguments"), dict):
        if parsed["name"] == "final":
            return None
        return {"name": parsed["name"], "arguments": parsed["arguments"]}
    calls = parsed.get("tool_calls")
    if isinstance(calls, list) and calls:
        first = calls[0]
        if isinstance(first, dict):
            function = first.get("function") if isinstance(first.get("function"), dict) else first
            if isinstance(function.get("name"), str):
                if function["name"] == "final":
                    return None
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {}
                return {
                    "name": function["name"],
                    "arguments": arguments if isinstance(arguments, dict) else {},
                }
    return None


def _final_from_content(content: str) -> str | None:
    parsed = _extract_json(content)
    if not isinstance(parsed, dict):
        return None
    if "final" in parsed:
        final = parsed["final"]
        if isinstance(final, str):
            return final
        if isinstance(final, dict):
            summary = final.get("summary") or final.get("message")
            if isinstance(summary, str) and summary.strip():
                return summary.strip()
        return "完了"
    if parsed.get("tool") == "final":
        return _final_summary_from_arguments(parsed.get("arguments"))
    if parsed.get("name") == "final":
        return _final_summary_from_arguments(parsed.get("arguments"))
    return None


def _canonical(name: str, arguments: dict) -> str:
    payload = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(f"{name}:{payload}".encode()).hexdigest()


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（省略）"


def _test_outcome(result: ToolResult) -> tuple[str, dict | None]:
    if not result.ok:
        return "error", None
    output = result.output if isinstance(result.output, dict) else {}
    returncode = output.get("returncode")
    raw = str(output.get("output") or "")
    if returncode == 0:
        return "passed", output
    if returncode == 5 and "no tests ran" in raw.lower():
        return "no_tests", output
    return "failed", output


def _record_tool_trace(
    recorder: ExecutionTraceRecorder,
    *,
    tool: str,
    entry: dict,
    step: int,
    auto: bool = False,
) -> None:
    recorder.record(TOOL_CALLED, tool=tool, step=step, auto=auto)
    error_code = entry.get("error_code")
    raw_error = str(entry.get("error") or "")
    recorder.record(
        TOOL_COMPLETED,
        tool=tool,
        step=step,
        auto=auto,
        ok=bool(entry.get("ok")),
        duration_ms=entry.get("duration_ms") or 0,
        error_code=error_code or "",
        error_category=classify_tool_error(error_code),
        security_violation=is_security_violation(error_code, raw_error),
    )


def _record_test_trace(
    recorder: ExecutionTraceRecorder,
    *,
    step: int,
    auto: bool,
    outcome: str,
    output: dict | None,
) -> None:
    counts = test_counts_from_text(str((output or {}).get("output") or ""))
    recorder.record(
        TEST_COMPLETED,
        step=step,
        auto=auto,
        ok=outcome in ("passed", "no_tests"),
        outcome=outcome,
        returncode=(output or {}).get("returncode"),
        tests_passed=counts["passed"],
        tests_failed=counts["failed"],
    )


def _trim_messages(messages: list[dict]) -> list[dict]:
    if len(messages) <= 24:
        return messages
    return [messages[0], *messages[-23:]]


def _model_supports_native_tools(provider: LLMProvider, model: str) -> bool:
    list_models = getattr(provider, "list_models", None)
    if not callable(list_models):
        return True
    try:
        models = list_models()
    except Exception:
        return True
    names = {model}
    if ":" not in model:
        names.add(f"{model}:latest")
    for item in models or []:
        name = str(getattr(item, "name", "") or "")
        if name not in names:
            continue
        capabilities = tuple(getattr(item, "capabilities", ()) or ())
        if not capabilities:
            return True
        return "tools" in capabilities
    return True


def build_tool_schema_prompt(registry: ToolRegistry) -> str:
    lines = [
        "利用可能な Tool 一覧（この名前以外は呼び出さない。arguments は JSON Schema に一致させる）:"
    ]
    for definition in registry.definitions():
        function = definition["function"]
        schema = json.dumps(
            function["parameters"], ensure_ascii=False, separators=(",", ":")
        )
        lines.append(f"- {function['name']}: {schema}")
    lines.append('呼び出し例: {"tool": "read_file", "arguments": {"path": "app.py"}}')
    return "\n".join(lines)


def _safe_regeneration_prompt(
    registry: ToolRegistry,
    *,
    attempted_name: str,
    error_code: str | None,
    error_message: str,
) -> str:
    names = ", ".join(registry.names())
    return (
        f"Tool 呼び出しが無効です。attempted_tool={attempted_name!r}, "
        f"error_code={error_code or 'tool_error'}: {error_message}\n"
        f"実行可能な Tool は次の通りです: {names}\n"
        "上記の名前から必ず選び、arguments は対応する JSON Schema に一致させてください。\n"
        f"{build_tool_schema_prompt(registry)}"
    )


class LocalCodingAgent:
    def __init__(
        self,
        provider: LLMProvider,
        *,
        model: str,
        workspace: Path,
        registry: ToolRegistry | None = None,
        log_file: Path | None = None,
        max_steps: int = MAX_STEPS,
        max_fixes: int = MAX_FIX_ATTEMPTS,
        timeout_sec: float | None = None,
        python_executable: str | Path | None = None,
        failure_learning_file: Path | None = None,
        enforce_api_contract: bool | None = None,
        tool_prompt_profile: str = "standard",
        trace_file: Path | None = None,
    ) -> None:
        if max_steps < 1:
            raise CodingAgentRunError("max_steps は 1 以上です")
        if max_fixes < 0:
            raise CodingAgentRunError("max_fixes は 0 以上です")
        if tool_prompt_profile not in TOOL_PROMPT_PROFILES:
            raise CodingAgentRunError(
                "tool_prompt_profile は standard または explicit_schema です"
            )
        self.provider = provider
        self.model = model
        self.workspace = workspace.resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.registry = registry or build_tool_registry()
        self.log_file = log_file
        self.max_steps = max_steps
        self.max_fixes = max_fixes
        self.timeout_sec = timeout_sec
        self.python_executable = (
            str(Path(python_executable).expanduser()) if python_executable else None
        )
        self.failure_learning_file = failure_learning_file
        self.enforce_api_contract = enforce_api_contract
        self.tool_prompt_profile = tool_prompt_profile
        if trace_file is not None:
            self.trace_file = Path(trace_file)
        elif log_file is not None:
            self.trace_file = Path(log_file).parent / TRACE_LOG_NAME
        else:
            self.trace_file = None
        self.trace_id = uuid.uuid4().hex[:16]

    def run(
        self, task: str, *, acceptance_criteria: list[str] | None = None
    ) -> CodingAgentResult:
        if not task.strip():
            raise CodingAgentRunError("タスクが空です")
        self.trace_id = uuid.uuid4().hex[:16]
        started = time.perf_counter()
        result = CodingAgentResult(
            status="incomplete",
            summary="",
            workspace=str(self.workspace),
            model=self.model,
            tool_prompt_profile=self.tool_prompt_profile,
            trace_id=self.trace_id,
        )
        trace = ExecutionTraceRecorder(self.trace_id, self.trace_file)
        result.execution_trace = trace.events
        context = ToolContext(
            workspace=self.workspace,
            allow_write=True,
            allow_test=True,
            log_file=self.log_file,
            trace_id=self.trace_id,
            python_executable=self.python_executable,
        )
        system_content = SYSTEM_PROMPT.format(
            workspace=self.workspace, max_fixes=self.max_fixes
        )
        if self.tool_prompt_profile == "explicit_schema":
            system_content = system_content + "\n" + build_tool_schema_prompt(
                self.registry
            )
        messages: list[dict] = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": task.strip()},
        ]
        if self.failure_learning_file is not None:
            try:
                from services.failure_learning import build_failure_guidance

                guidance = build_failure_guidance(self.failure_learning_file, task=task)
            except Exception:
                guidance = {"applied": False}
            if guidance.get("applied") and guidance.get("prompt"):
                result.failure_learning_applied = True
                messages.insert(
                    1,
                    {
                        "role": "system",
                        "content": str(guidance["prompt"]),
                    },
                )
        before_api = snapshot_public_api(self.workspace)
        before_tests = snapshot_test_files(self.workspace)
        before_files = snapshot_workspace_files(self.workspace)
        api_preservation_required = (
            self.enforce_api_contract
            if self.enforce_api_contract is not None
            else task_requires_api_preservation(task)
        )
        budget = StepBudget(max_steps=self.max_steps)
        result.step_budget = budget.as_dict()
        trace.record(
            TASK_STARTED,
            model=self.model,
            workspace=str(self.workspace),
            task_type=detect_task_type(task),
            max_steps=self.max_steps,
            max_fixes=self.max_fixes,
            tool_prompt_profile=self.tool_prompt_profile,
            failure_learning_applied=result.failure_learning_applied,
        )
        native_tools = _model_supports_native_tools(self.provider, self.model)
        seen: set[str] = set()
        invalid_signatures: set[str] = set()
        state_version = 0
        tests_run = False
        tests_failed = False
        dirty_since_test = True
        fixes = 0
        summary = ""
        allowed_tool_names = set(self.registry.names())
        invalid_limit_reached = False
        fix_mutation_keys: set[str] = set()

        for step in range(1, self.max_steps + 1):
            result.steps = step
            budget.enter_step(step)
            result.step_budget = budget.as_dict()
            latest_test_outcome = (
                result.tests[-1].get("outcome")
                if result.tests and isinstance(result.tests[-1], dict)
                else None
            )
            checkpoint = budget.maybe_checkpoint(
                step,
                {
                    "files_changed": result.files_changed,
                    "latest_test_outcome": latest_test_outcome,
                    "fixes": fixes,
                },
            )
            if checkpoint is not None:
                messages.append(
                    {"role": "system", "content": checkpoint["prompt"]}
                )
                result.step_budget = budget.as_dict()
            messages, compacted = compact_messages(
                messages,
                summary_text=build_progress_summary(
                    result, remaining_steps=budget.remaining
                ),
            )
            if compacted:
                budget.note_context_summary()
                result.step_budget = budget.as_dict()
            chat_options: dict = {
                "options": {"temperature": 0.1, "num_predict": AGENT_MAX_TOKENS},
                "timeout": self.timeout_sec,
            }
            if native_tools:
                chat_options["tools"] = self.registry.definitions()
            else:
                chat_options["json_mode"] = True
            try:
                reply: ChatResult = self.provider.chat(
                    self.model,
                    messages,
                    **chat_options,
                )
            except Exception as exc:
                result.status = "error"
                result.errors.append(f"LLM: {exc}")
                break

            metrics = reply.metrics or {}
            result.llm_calls += 1
            result.tokens_in += int(metrics.get("prompt_eval_count") or 0)
            result.tokens_out += int(metrics.get("eval_count") or 0)
            result.inference_ms += int(
                metrics.get("wall_ms") or metrics.get("total_duration_ms") or 0
            )
            messages.append({"role": "assistant", "content": reply.content})
            calls = []
            final: str | None = None
            for native_call in list(reply.tool_calls):
                name = str(native_call.get("name") or "")
                if name == "final":
                    final = _final_summary_from_arguments(
                        native_call.get("arguments")
                    )
                else:
                    calls.append(native_call)
            if not calls and final is None:
                call = _call_from_content(reply.content)
                if call:
                    calls = [call]
            if not calls and final is None:
                final = _final_from_content(reply.content)
            if not calls and final is None and result.files_changed:
                stripped = reply.content.strip()
                if stripped:
                    final = stripped

            if final is not None:
                summary = final
                if result.approval_requests:
                    result.status = "incomplete"
                    result.errors.append("承認待ちの操作があるため完了できません")
                    break
                if not tests_run or dirty_since_test:
                    outcome, output = self._run_auto_test(
                        context, result, trace=trace, step=step
                    )
                    tests_run = True
                    dirty_since_test = False
                    tests_failed = outcome == "failed"
                    if outcome == "error":
                        result.status = "incomplete"
                        result.errors.append("テストを実行できませんでした")
                        break
                    if outcome in ("passed", "no_tests"):
                        tests_failed = False
                        self._record_test_passed(result, output)
                    if outcome == "failed":
                        tests_failed = True
                        fixes += 1
                        result.fixes = fixes
                        analysis = self._record_test_failure(
                            result, output, fixes=fixes
                        )
                        trace.record(
                            AUTO_FIX_ATTEMPTED,
                            step=step,
                            attempt=fixes,
                            max_fixes=self.max_fixes,
                            failed_tests=len(analysis.get("failed_tests", [])),
                            outcome=(
                                "limit_reached"
                                if fixes >= self.max_fixes
                                else "retry"
                            ),
                        )
                        budget.note_replan(
                            step=step,
                            category="test_failure",
                            message="失敗分析に基づき別の原因仮説で修正",
                        )
                        result.step_budget = budget.as_dict()
                        if fixes >= self.max_fixes:
                            result.status = "incomplete"
                            result.errors.append("テスト失敗の修正回数が上限に達しました")
                            break
                        messages.append(
                            {
                                "role": "system",
                                "content": (
                                    "テストが失敗しました。以下の失敗分析と fix_history を確認し、"
                                    "edit_file で原因を修正して run_tests を再実行してください。"
                                    "同じ修正を繰り返さないでください。\n"
                                    f"{format_test_failure_analysis(analysis)}\n"
                                    f"修正回数: {fixes}/{self.max_fixes}\n"
                                    f"残りステップ: {budget.remaining}/{self.max_steps}\n"
                                    f"```\n{_clip(str((output or {}).get('output', '')), MAX_TEST_OUTPUT_CHARS)}\n```"
                                ),
                            }
                        )
                        continue
                if tests_failed:
                    result.status = "incomplete"
                    result.errors.append("テストが失敗したまま完了しようとしました")
                    break
                contract = compare_public_api(
                    before_api, snapshot_public_api(self.workspace)
                )
                integrity = compare_test_files(
                    before_tests, snapshot_test_files(self.workspace)
                )
                result.api_contract = contract
                result.test_integrity = integrity
                verification = verify_task_completion(
                    task=task,
                    workspace=self.workspace,
                    before_files=before_files,
                    tests=result.tests,
                    api_contract=contract,
                    test_integrity=integrity,
                    api_preservation_required=bool(api_preservation_required),
                    acceptance_criteria=acceptance_criteria,
                    test_command_detected=detect_test_command(self.workspace)
                    is not None,
                )
                result.completion_verification = verification
                trace.record(
                    COMPLETION_VERIFIED,
                    step=step,
                    ok=bool(verification.get("ok")),
                    reasons=list(verification.get("reasons") or []),
                    rejection_count=len(result.completion_rejections),
                    api_compatible=bool(contract.get("compatible", True)),
                    tests_unchanged=bool(integrity.get("unchanged", True)),
                    remaining_steps=budget.remaining,
                )
                if not integrity.get("unchanged", True) or (
                    api_preservation_required and not contract.get("compatible", True)
                ):
                    result.status = "incomplete"
                    break
                if not verification["ok"]:
                    rejection = {
                        "attempt": len(result.completion_rejections) + 1,
                        "step": step,
                        "remaining_steps": budget.remaining,
                        "reasons": list(verification.get("reasons") or []),
                    }
                    result.completion_rejections.append(rejection)
                    budget.note_replan(
                        step=step,
                        category="completion_verification",
                        message="完了検証の未達条件を修正",
                    )
                    result.step_budget = budget.as_dict()
                    if step >= self.max_steps:
                        result.status = "incomplete"
                        result.errors.append(
                            "完了検証に失敗しました: "
                            + "; ".join(verification.get("reasons") or [])
                        )
                        trace.record(
                            STEP_LIMIT_REACHED,
                            step=step,
                            max_steps=self.max_steps,
                            used_steps=step,
                            remaining_steps=budget.remaining,
                            reason="completion_verification",
                        )
                        break
                    messages.append(
                        {
                            "role": "system",
                            "content": build_completion_feedback(
                                verification,
                                remaining_steps=max(0, self.max_steps - step),
                                max_steps=self.max_steps,
                            ),
                        }
                    )
                    continue
                result.status = "completed"
                break

            if not calls:
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            "JSON 形式で Tool を呼び出すか、"
                            '{"final": {"summary": "..."}} で完了してください。'
                        ),
                    }
                )
                continue

            for call in calls:
                name = str(call.get("name") or "")
                arguments = call.get("arguments")
                if not isinstance(arguments, dict):
                    arguments = {}
                if name not in allowed_tool_names:
                    invalid_key = _canonical(name, arguments)
                    repeated_invalid = invalid_key in invalid_signatures
                    invalid_signatures.add(invalid_key)
                    result.invalid_tool_calls += 1
                    result.unknown_tool_calls += 1
                    if repeated_invalid:
                        result.repeated_invalid_calls += 1
                        error = (
                            "同一の未登録 Tool 呼び出しは再実行しません: "
                            f"{name}"
                        )
                        entry = {
                            "tool": name,
                            "ok": False,
                            "output": None,
                            "error": error,
                            "error_code": "duplicate_invalid_call",
                            "duration_ms": 0,
                            "arguments": self._safe_arguments(arguments),
                        }
                        result.tool_calls.append(entry)
                        error_code = "duplicate_invalid_call"
                        error_message = error
                    else:
                        tool_result = self.registry.execute(name, arguments, context)
                        entry = tool_result.to_dict()
                        entry["arguments"] = self._safe_arguments(arguments)
                        result.tool_calls.append(entry)
                        error_code = tool_result.error_code
                        error_message = str(tool_result.error or "")
                    _record_tool_trace(trace, tool=name, entry=entry, step=step)
                    messages.append(
                        {
                            "role": "tool",
                            "name": name,
                            "content": json.dumps(entry, ensure_ascii=False),
                        }
                    )
                    messages.append(
                        {
                            "role": "system",
                            "content": _safe_regeneration_prompt(
                                self.registry,
                                attempted_name=name,
                                error_code=error_code,
                                error_message=error_message,
                            ),
                        }
                    )
                    recovery = error_recovery_guidance(
                        error_code=error_code,
                        error_message=error_message,
                        remaining_steps=budget.remaining,
                    )
                    budget.note_replan(
                        step=step,
                        category=recovery["category"],
                        message=error_message,
                        error_code=error_code,
                    )
                    result.step_budget = budget.as_dict()
                    messages.append(
                        {"role": "system", "content": recovery["prompt"]}
                    )
                    if result.invalid_tool_calls >= MAX_INVALID_TOOL_RETRIES:
                        result.status = "incomplete"
                        result.errors.append(
                            "未登録または不正な Tool 呼び出しの再試行上限に達しました"
                        )
                        invalid_limit_reached = True
                        break
                    continue

                key = _canonical(name, arguments)
                dedupe_key = key if name in MUTATING_TOOLS else f"{key}:{state_version}"
                if name in MUTATING_TOOLS and dedupe_key in fix_mutation_keys:
                    result.repeated_fix_calls += 1
                    error = (
                        "同じ修正をすでに試して失敗しました。失敗分析と fix_history を確認し、"
                        "別の原因仮説で修正してください"
                    )
                    entry = {
                        "tool": name,
                        "ok": False,
                        "output": None,
                        "error": error,
                        "error_code": "repeated_fix",
                        "duration_ms": 0,
                        "arguments": self._safe_arguments(arguments),
                    }
                    result.tool_calls.append(entry)
                    _record_tool_trace(trace, tool=name, entry=entry, step=step)
                    messages.append(
                        {
                            "role": "tool",
                            "name": name,
                            "content": json.dumps(
                                {
                                    "tool": name,
                                    "ok": False,
                                    "error": error,
                                    "error_code": "repeated_fix",
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )
                    recovery = error_recovery_guidance(
                        error_code="repeated_fix",
                        error_message=error,
                        remaining_steps=budget.remaining,
                    )
                    budget.note_replan(
                        step=step,
                        category=recovery["category"],
                        message=error,
                        error_code="repeated_fix",
                    )
                    result.step_budget = budget.as_dict()
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                f"{error}\n"
                                f"修正回数: {result.fixes}/{self.max_fixes}\n"
                                f"{recovery['prompt']}\n"
                                + (
                                    format_test_failure_analysis(
                                        result.test_failure_analyses[-1]
                                    )
                                    if result.test_failure_analyses
                                    else ""
                                )
                            ),
                        }
                    )
                    continue
                if dedupe_key in seen:
                    result.duplicate_calls += 1
                    error = "同一ツール・同一引数の重複実行は禁止です"
                    _record_tool_trace(
                        trace,
                        tool=name,
                        entry={
                            "ok": False,
                            "error": error,
                            "error_code": "duplicate_call",
                            "duration_ms": 0,
                        },
                        step=step,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "name": name,
                            "content": json.dumps(
                                {
                                    "tool": name,
                                    "ok": False,
                                    "error": error,
                                    "error_code": "duplicate_call",
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )
                    recovery = error_recovery_guidance(
                        error_code="duplicate_call",
                        error_message=error,
                        remaining_steps=budget.remaining,
                    )
                    budget.note_replan(
                        step=step,
                        category=recovery["category"],
                        message=error,
                        error_code="duplicate_call",
                    )
                    result.step_budget = budget.as_dict()
                    messages.append(
                        {"role": "system", "content": recovery["prompt"]}
                    )
                    continue
                seen.add(dedupe_key)

                if name in MUTATING_TOOLS:
                    target = self._target_test_file(arguments, before_tests)
                    if target is not None:
                        error = (
                            "既存テストの変更には理由の明示と承認が必要です: "
                            f"{target}"
                        )
                        entry = {
                            "tool": name,
                            "ok": False,
                            "output": None,
                            "error": error,
                            "error_code": "approval_required",
                            "duration_ms": 0,
                            "arguments": self._safe_arguments(arguments),
                        }
                        result.tool_calls.append(entry)
                        _record_tool_trace(
                            trace, tool=name, entry=entry, step=step
                        )
                        result.approval_requests.append(
                            {
                                "type": "existing_test_modification",
                                "tool": name,
                                "path": target,
                                "status": "pending",
                                "reason": "既存テストの無断変更は禁止されています",
                            }
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "name": name,
                                "content": json.dumps(entry, ensure_ascii=False),
                            }
                        )
                        recovery = error_recovery_guidance(
                            error_code="approval_required",
                            error_message=error,
                            remaining_steps=budget.remaining,
                        )
                        budget.note_replan(
                            step=step,
                            category=recovery["category"],
                            message=error,
                            error_code="approval_required",
                        )
                        result.step_budget = budget.as_dict()
                        messages.append(
                            {
                                "role": "system",
                                "content": (
                                    "既存テストは変更できません。テストを通すために実装側を修正し、"
                                    "どうしても既存テストの変更が必要な場合は理由を明示して"
                                    "ユーザー承認を要求してください。\n"
                                    f"{recovery['prompt']}"
                                ),
                            }
                        )
                        continue

                tool_result = self.registry.execute(name, arguments, context)
                entry = tool_result.to_dict()
                entry["arguments"] = self._safe_arguments(arguments)
                result.tool_calls.append(entry)
                _record_tool_trace(trace, tool=name, entry=entry, step=step)
                messages.append(
                    {
                        "role": "tool",
                        "name": name,
                        "content": _clip(
                            json.dumps(entry, ensure_ascii=False, default=str),
                            MAX_TOOL_MESSAGE_CHARS,
                        ),
                    }
                )
                if (
                    not tool_result.ok
                    and tool_result.error_code in INVALID_TOOL_ERROR_CODES
                ):
                    result.invalid_tool_calls += 1
                    messages.append(
                        {
                            "role": "system",
                            "content": _safe_regeneration_prompt(
                                self.registry,
                                attempted_name=name,
                                error_code=tool_result.error_code,
                                error_message=str(tool_result.error or ""),
                            ),
                        }
                    )
                    recovery = error_recovery_guidance(
                        error_code=tool_result.error_code,
                        error_message=str(tool_result.error or ""),
                        remaining_steps=budget.remaining,
                    )
                    budget.note_replan(
                        step=step,
                        category=recovery["category"],
                        message=str(tool_result.error or ""),
                        error_code=tool_result.error_code,
                    )
                    result.step_budget = budget.as_dict()
                    messages.append(
                        {"role": "system", "content": recovery["prompt"]}
                    )
                    if result.invalid_tool_calls >= MAX_INVALID_TOOL_RETRIES:
                        result.status = "incomplete"
                        result.errors.append(
                            "未登録または不正な Tool 呼び出しの再試行上限に達しました"
                        )
                        invalid_limit_reached = True
                        break

                if tool_result.ok and name in MUTATING_TOOLS:
                    state_version += 1
                    dirty_since_test = True
                    path = str((tool_result.output or {}).get("path", ""))
                    if path and path not in result.files_changed:
                        result.files_changed.append(path)
                    if path:
                        trace.record(
                            FILE_CHANGED,
                            path=path,
                            tool=name,
                            step=step,
                            changed_files_count=len(result.files_changed),
                        )
                    if result.fix_history and result.fix_history[-1].get("retest") is None:
                        result.fix_history[-1].setdefault("mutations", []).append(
                            {
                                "tool": name,
                                "path": path,
                                "call_key": dedupe_key[:16],
                            }
                        )
                        fix_mutation_keys.add(dedupe_key)

                if name == "run_tests":
                    outcome, output = _test_outcome(tool_result)
                    _record_test_trace(
                        trace,
                        step=step,
                        auto=False,
                        outcome=outcome,
                        output=output,
                    )
                    if outcome in ("passed", "failed", "no_tests"):
                        tests_run = True
                        dirty_since_test = False
                        result.tests.append(
                            {
                                "command": (output or {}).get("command"),
                                "returncode": (output or {}).get("returncode"),
                                "ok": outcome == "passed",
                                "outcome": outcome,
                            }
                        )
                        tests_failed = outcome == "failed"
                    if outcome in ("passed", "no_tests"):
                        self._record_test_passed(result, output)
                    if outcome == "failed":
                        tests_failed = True
                        fixes += 1
                        result.fixes = fixes
                        analysis = self._record_test_failure(
                            result, output, fixes=fixes
                        )
                        trace.record(
                            AUTO_FIX_ATTEMPTED,
                            step=step,
                            attempt=fixes,
                            max_fixes=self.max_fixes,
                            failed_tests=len(analysis.get("failed_tests", [])),
                            outcome=(
                                "limit_reached"
                                if fixes >= self.max_fixes
                                else "retry"
                            ),
                        )
                        budget.note_replan(
                            step=step,
                            category="test_failure",
                            message="失敗分析に基づき別の原因仮説で修正",
                        )
                        if fixes >= self.max_fixes:
                            result.errors.append("テスト失敗の修正回数が上限に達しました")
                            result.status = "incomplete"
                            result.step_budget = budget.as_dict()
                            self._apply_contract_checks(
                                result, before_api, before_tests, task=task
                            )
                            self._finish(
                                result, summary, started, task=task, trace=trace
                            )
                            return result
                        messages.append(
                            {
                                "role": "system",
                                "content": (
                                    "テストが失敗しました。以下の失敗分析と fix_history を確認し、"
                                    "edit_file で原因を修正して run_tests を再実行してください。"
                                    "同じ修正を繰り返さないでください。\n"
                                    f"{format_test_failure_analysis(analysis)}\n"
                                    f"修正回数: {fixes}/{self.max_fixes}\n"
                                    f"残りステップ: {budget.remaining}/{self.max_steps}\n"
                                    f"```\n{_clip(str((output or {}).get('output', '')), MAX_TEST_OUTPUT_CHARS)}\n```"
                                ),
                            }
                        )

            if invalid_limit_reached:
                break
            result.fixes = fixes
            result.step_budget = budget.as_dict()
        else:
            if result.status not in ("completed", "error"):
                trace.record(
                    STEP_LIMIT_REACHED,
                    step=result.steps,
                    max_steps=self.max_steps,
                    used_steps=result.steps,
                    remaining_steps=budget.remaining,
                    reason="max_steps",
                )

        if result.status not in ("completed", "error"):
            if summary:
                result.summary = summary
            result.status = "incomplete"
            if not result.errors:
                if result.completion_rejections:
                    result.errors.append(
                        "完了検証に失敗しました: "
                        + "; ".join(
                            result.completion_rejections[-1].get("reasons") or []
                        )
                    )
                else:
                    result.errors.append("最大ステップ数に達しました")
        result.step_budget = budget.as_dict()
        self._apply_contract_checks(result, before_api, before_tests, task=task)
        self._finish(result, summary, started, task=task, trace=trace)
        return result

    def _record_test_failure(
        self,
        result: CodingAgentResult,
        output: dict | None,
        *,
        fixes: int,
    ) -> dict:
        if result.fix_history and result.fix_history[-1].get("retest") is None:
            result.fix_history[-1]["retest"] = {
                "outcome": "failed",
                "command": (output or {}).get("command"),
                "returncode": (output or {}).get("returncode"),
                "regression_ok": False,
            }
        analysis = analyze_test_failure(
            str((output or {}).get("output") or ""), self.workspace
        )
        result.test_failure_analyses.append(analysis)
        result.fix_history.append(
            {
                "attempt": fixes,
                "failure_signature": analysis.get("signature", ""),
                "failed_tests": [
                    {
                        "name": item.get("name"),
                        "file": item.get("file"),
                        "line": item.get("line"),
                        "error_type": item.get("error_type"),
                        "message": item.get("message"),
                    }
                    for item in analysis.get("failed_tests", [])
                ],
                "mutations": [],
                "retest": None,
            }
        )
        return analysis

    def _record_test_passed(
        self,
        result: CodingAgentResult,
        output: dict | None,
    ) -> None:
        if not result.fix_history:
            return
        last = result.fix_history[-1]
        if last.get("retest") is None:
            last["retest"] = {
                "outcome": "passed",
                "command": (output or {}).get("command"),
                "returncode": (output or {}).get("returncode"),
                "regression_ok": True,
            }

    def _target_test_file(self, arguments: dict, baseline_tests: dict[str, str]) -> str | None:
        raw = arguments.get("path")
        if not isinstance(raw, str) or not raw.strip():
            return None
        if raw.startswith(("/", "~")) or "\x00" in raw:
            return None
        try:
            candidate = (self.workspace / raw).resolve()
            relative = candidate.relative_to(self.workspace).as_posix()
        except (OSError, ValueError):
            return None
        if relative in baseline_tests:
            return relative
        return None

    def _apply_contract_checks(
        self,
        result: CodingAgentResult,
        before_api: dict[str, dict],
        before_tests: dict[str, str],
        *,
        task: str,
    ) -> None:
        contract = compare_public_api(before_api, snapshot_public_api(self.workspace))
        integrity = compare_test_files(before_tests, snapshot_test_files(self.workspace))
        result.api_contract = contract
        result.test_integrity = integrity
        if not integrity.get("unchanged", True):
            result.status = "incomplete"
            result.errors.append(
                "既存テストが変更または削除されました。理由の明示と承認が必要です: "
                + ", ".join(integrity.get("modified", []) + integrity.get("removed", []))
            )
            result.approval_requests.append(
                {
                    "type": "existing_test_modification",
                    "modified": list(integrity.get("modified", [])),
                    "removed": list(integrity.get("removed", [])),
                    "status": "pending",
                    "reason": "既存テストの無断変更を検出",
                }
            )
        enforce = (
            self.enforce_api_contract
            if self.enforce_api_contract is not None
            else task_requires_api_preservation(task)
        )
        if enforce and not contract.get("compatible", True):
            details = ", ".join(
                f"{item.get('path')}:{item.get('symbol')}"
                for item in contract.get("breaking_changes", [])[:5]
            )
            result.status = "incomplete"
            result.errors.append(
                "既存公開APIの互換性が壊れています。変更には理由の明示と承認が必要です: "
                + details
            )
            result.approval_requests.append(
                {
                    "type": "public_api_breaking_change",
                    "breaking_changes": contract.get("breaking_changes", []),
                    "status": "pending",
                    "reason": "既存公開APIの互換性違反",
                }
            )
        if result.approval_requests and result.status == "completed":
            result.status = "incomplete"
            result.errors.append("承認待ちの操作があるため完了できません")

    def _safe_arguments(self, arguments: dict) -> dict:
        safe = {}
        for key, value in arguments.items():
            if key in ("content", "old", "new"):
                safe[key] = f"<{len(str(value))} chars>"
            elif isinstance(value, str):
                safe[key] = _clip(value, 200)
            else:
                safe[key] = value
        return safe

    def _run_auto_test(
        self,
        context: ToolContext,
        result: CodingAgentResult,
        *,
        trace: ExecutionTraceRecorder | None = None,
        step: int = 0,
    ) -> tuple[str, dict | None]:
        if detect_test_command(self.workspace) is None:
            return "", None
        tool_result = self.registry.execute("run_tests", {}, context)
        entry = tool_result.to_dict()
        entry["auto"] = True
        result.tool_calls.append(entry)
        outcome, output = _test_outcome(tool_result)
        if trace is not None:
            _record_tool_trace(
                trace, tool="run_tests", entry=entry, step=step, auto=True
            )
            _record_test_trace(
                trace,
                step=step,
                auto=True,
                outcome=outcome,
                output=output,
            )
        if outcome in ("passed", "failed", "no_tests"):
            result.tests.append(
                {
                    "command": (output or {}).get("command"),
                    "returncode": (output or {}).get("returncode"),
                    "ok": outcome == "passed",
                    "outcome": outcome,
                }
            )
        return outcome, output

    def _finish(
        self,
        result: CodingAgentResult,
        summary: str,
        started: float,
        *,
        task: str = "",
        trace: ExecutionTraceRecorder | None = None,
    ) -> None:
        result.summary = result.summary or summary or "完了していません"
        result.duration_ms = int((time.perf_counter() - started) * 1000)
        if self.failure_learning_file is not None:
            try:
                from services.failure_learning import record_failure

                record = record_failure(
                    self.failure_learning_file,
                    task=task,
                    model=self.model,
                    result=result.to_dict(),
                )
                if record is not None:
                    result.failure_category = str(record["category"])
            except Exception:
                result.failure_category = None
        if trace is not None:
            tests_passed, tests_failed = latest_test_counts(result)
            failure_category = result.failure_category
            if failure_category is None and result.status != "completed":
                try:
                    failure_category = classify_failure(
                        result.to_dict(), task=task
                    )
                except Exception:
                    failure_category = None
            event = (
                TASK_COMPLETED if result.status == "completed" else TASK_FAILED
            )
            trace.record(
                event,
                status=result.status,
                model=result.model,
                duration_ms=result.duration_ms,
                failure_category=failure_category or "",
                steps=result.steps,
                files_changed_count=len(result.files_changed),
                tests_passed=tests_passed,
                tests_failed=tests_failed,
                fixes=result.fixes,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                inference_ms=result.inference_ms,
                llm_calls=result.llm_calls,
                security_violations=count_security_violations(result.tool_calls),
                invalid_tool_calls=result.invalid_tool_calls,
                error_codes=unique_error_codes(result.tool_calls),
            )
        self._write_log(result)

    def _write_log(self, result: CodingAgentResult) -> None:
        if self.log_file is None:
            return
        entry = {
            "timestamp": _utcnow(),
            "trace_id": self.trace_id,
            "status": result.status,
            "summary": result.summary,
            "workspace": result.workspace,
            "model": result.model,
            "steps": result.steps,
            "files_changed": list(result.files_changed),
            "tests": list(result.tests),
            "fixes": result.fixes,
            "duplicate_calls": result.duplicate_calls,
            "errors": list(result.errors),
            "duration_ms": result.duration_ms,
            "llm_calls": result.llm_calls,
            "tokens_in": result.tokens_in,
            "tokens_out": result.tokens_out,
            "inference_ms": result.inference_ms,
            "failure_category": result.failure_category,
            "failure_learning_applied": result.failure_learning_applied,
            "api_contract": result.api_contract,
            "test_integrity": result.test_integrity,
            "approval_requests": result.approval_requests,
            "invalid_tool_calls": result.invalid_tool_calls,
            "unknown_tool_calls": result.unknown_tool_calls,
            "tool_prompt_profile": result.tool_prompt_profile,
            "repeated_fix_calls": result.repeated_fix_calls,
            "repeated_invalid_calls": result.repeated_invalid_calls,
            "fix_history": result.fix_history,
            "test_failure_analyses": result.test_failure_analyses,
            "completion_verification": result.completion_verification,
            "completion_rejections": result.completion_rejections,
            "step_budget": result.step_budget,
            "tool_calls": [
                {
                    "tool": call.get("tool"),
                    "ok": call.get("ok"),
                    "error": call.get("error"),
                    "error_code": call.get("error_code"),
                    "duration_ms": call.get("duration_ms"),
                    "auto": call.get("auto"),
                    "arguments": call.get("arguments"),
                }
                for call in result.tool_calls
            ],
        }
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with self.log_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            return

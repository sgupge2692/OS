from __future__ import annotations

import json

import pytest

from agents.local_coding_agent import (
    CodingAgentResult,
    CodingAgentRunError,
    LocalCodingAgent,
    resolve_workspace,
)
from core.llm import ChatResult


class ScriptedProvider:
    name = "scripted"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat(self, model, messages, **kwargs):
        self.calls.append(messages)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return ChatResult(
            model=model,
            content=item.get("content", ""),
            tool_calls=item.get("tool_calls", []),
        )


def _tool(name, **arguments):
    return {"content": json.dumps({"tool": name, "arguments": arguments})}


def _final(summary="done"):
    return {"content": json.dumps({"final": {"summary": summary}})}


class CapabilityProvider(ScriptedProvider):
    def __init__(self, responses, models):
        super().__init__(responses)
        self.models = models
        self.kwargs = []

    def list_models(self):
        return self.models

    def chat(self, model, messages, **kwargs):
        self.kwargs.append(kwargs)
        return super().chat(model, messages, **kwargs)


def _agent(tmp_path, responses, **kwargs):
    return LocalCodingAgent(
        ScriptedProvider(responses),
        model="test-model",
        workspace=tmp_path,
        **kwargs,
    )


def test_agent_writes_tests_fails_and_fixes(tmp_path):
    provider = ScriptedProvider(
        [
            _tool(
                "write_file",
                path="math_utils.py",
                content="def add(a, b):\n    return a - b\n",
            ),
            _tool(
                "write_file",
                path="test_math_utils.py",
                content=(
                    "from math_utils import add\n\n"
                    "def test_add():\n    assert add(1, 2) == 3\n"
                ),
            ),
            _tool("run_tests"),
            _tool(
                "edit_file",
                path="math_utils.py",
                old="return a - b",
                new="return a + b",
            ),
            _final("足し算を修正し、テストが通った"),
        ]
    )
    agent = LocalCodingAgent(provider, model="test-model", workspace=tmp_path)
    result = agent.run("足し算ユーティリティを作る")

    assert result.status == "completed"
    assert result.fixes == 1
    assert sorted(result.files_changed) == ["math_utils.py", "test_math_utils.py"]
    outcomes = [test["outcome"] for test in result.tests]
    assert outcomes == ["failed", "passed"]
    assert (tmp_path / "math_utils.py").read_text(encoding="utf-8").endswith("a + b\n")


def test_agent_blocks_duplicate_tool_calls(tmp_path):
    call = _tool("write_file", path="app.py", content="value = 1\n")
    provider = ScriptedProvider([call, call, _final("done")])
    agent = LocalCodingAgent(provider, model="test-model", workspace=tmp_path)
    result = agent.run("app.py を作る")

    assert result.status == "completed"
    assert result.duplicate_calls == 1
    assert result.files_changed == ["app.py"]
    assert len([call for call in result.tool_calls if call["tool"] == "write_file"]) == 1


def test_agent_accepts_native_tool_calls(tmp_path):
    provider = ScriptedProvider(
        [
            {
                "content": "",
                "tool_calls": [
                    {
                        "name": "write_file",
                        "arguments": {"path": "app.py", "content": "print('ok')\n"},
                    }
                ],
            },
            _final("native call"),
        ]
    )
    agent = LocalCodingAgent(provider, model="test-model", workspace=tmp_path)
    result = agent.run("app.py を作る")
    assert result.status == "completed"
    assert (tmp_path / "app.py").exists()


def test_agent_stops_at_max_steps(tmp_path):
    responses = [_tool("list_files") for _ in range(3)]
    agent = LocalCodingAgent(
        ScriptedProvider(responses), model="test-model", workspace=tmp_path, max_steps=3
    )
    result = agent.run("調査する")
    assert result.status == "incomplete"
    assert result.steps == 3
    assert "最大ステップ" in result.errors[0]


def test_agent_reports_llm_error(tmp_path):
    agent = LocalCodingAgent(
        ScriptedProvider([RuntimeError("boom")]), model="test-model", workspace=tmp_path
    )
    result = agent.run("作る")
    assert result.status == "error"
    assert "boom" in result.errors[0]


def test_agent_stops_after_max_fix_attempts(tmp_path):
    (tmp_path / "math_utils.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (tmp_path / "test_math_utils.py").write_text(
        "from math_utils import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    (tmp_path / "notes.txt").write_text("base\n", encoding="utf-8")
    responses = [
        _final("done"),
        _tool("edit_file", path="notes.txt", old="base", new="base1"),
        _final("done"),
        _tool("edit_file", path="notes.txt", old="base1", new="base12"),
        _final("done"),
    ]
    agent = LocalCodingAgent(
        ScriptedProvider(responses), model="test-model", workspace=tmp_path, max_fixes=3
    )
    result = agent.run("直す")
    assert result.status == "incomplete"
    assert result.fixes == 3
    assert "修正回数が上限" in result.errors[0]


def test_agent_accepts_plain_final_after_work(tmp_path):
    agent = LocalCodingAgent(
        ScriptedProvider(
            [_tool("write_file", path="a.txt", content="x"), {"content": "完了しました"}]
        ),
        model="test-model",
        workspace=tmp_path,
    )
    result = agent.run("a.txt を作る")
    assert result.status == "completed"
    assert result.summary == "完了しました"


def test_agent_rejects_empty_task(tmp_path):
    agent = _agent(tmp_path, [])
    with pytest.raises(CodingAgentRunError):
        agent.run("  ")


def test_resolve_workspace_stays_under_root(tmp_path):
    workspace = resolve_workspace(tmp_path, "demo", "task")
    assert workspace == tmp_path / "demo"
    assert workspace.exists()
    with pytest.raises(CodingAgentRunError):
        resolve_workspace(tmp_path, "../escape", "task")
    with pytest.raises(CodingAgentRunError):
        resolve_workspace(tmp_path, str(tmp_path), "task")


def test_code_agent_cli_wiring(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    from ryotaos import coding_cli

    captured = {}

    class FakeAgent:
        def __init__(self, provider, **kwargs):
            captured.update(kwargs)

        def run(self, task):
            return CodingAgentResult(
                status="completed",
                summary="ok",
                workspace=str(tmp_path / "ws"),
                model="test-model",
                steps=2,
            )

    monkeypatch.setattr(coding_cli, "provider_from_settings", lambda settings: object())
    monkeypatch.setattr(coding_cli, "LocalCodingAgent", FakeAgent)
    monkeypatch.setattr(
        coding_cli, "resolve_workspace", lambda base, name, task: tmp_path / "ws"
    )
    settings = SimpleNamespace(
        data_root=tmp_path, ollama_model="test-model", llm_timeout_sec=120
    )
    args = SimpleNamespace(
        code_command="agent",
        task="作る",
        task_file=None,
        workspace=None,
        model=None,
        max_steps=4,
        max_fixes=3,
        timeout=30.0,
        json=False,
    )
    assert coding_cli.run_coding(args, settings) == 0
    assert captured["model"] == "test-model"
    assert captured["max_steps"] == 4
    assert "状態: completed" in capsys.readouterr().out


def test_agent_prompt_and_tool_errors_guide_relative_paths_and_allowed_commands(tmp_path):
    provider = ScriptedProvider(
        [
            _tool("write_file", path="/tmp/app.py", content="value = 1\n"),
            _tool("run_tests", command="rm -rf /"),
            _final("failed safely"),
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=4, max_fixes=3
    )
    result = agent.run("app.py を作る")

    system_prompt = provider.calls[0][0]["content"]
    assert "絶対パス" in system_prompt
    assert "相対パス" in system_prompt
    assert "pytest -q" in system_prompt
    assert "すぐ final" in system_prompt
    assert result.tool_calls[0]["error"] == (
        "絶対パスは指定できません。相対パス（例: app.py、.）で指定してください"
    )
    assert "pytest -q" in result.tool_calls[1]["error"]


def test_agent_uses_json_tool_mode_for_models_without_tool_capability(tmp_path):
    from core.llm import ModelInfo

    provider = CapabilityProvider(
        [
            _tool("write_file", path="app.py", content="value = 1\n"),
            _final("done"),
        ],
        [
            ModelInfo(
                name="gemma2:2b",
                size_bytes=1,
                parameter_size="2B",
                quantization="Q4",
                family="gemma2",
                context_length=8192,
                capabilities=("completion",),
            )
        ],
    )
    agent = LocalCodingAgent(provider, model="gemma2:2b", workspace=tmp_path)
    result = agent.run("app.py を作る")

    assert result.status == "completed"
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    assert provider.kwargs[0].get("tools") is None
    assert provider.kwargs[0].get("json_mode") is True


def test_agent_keeps_native_tools_for_tool_capable_models(tmp_path):
    from core.llm import ModelInfo

    provider = CapabilityProvider(
        [
            _tool("write_file", path="app.py", content="value = 1\n"),
            _final("done"),
        ],
        [
            ModelInfo(
                name="qwen2.5-coder:14b",
                size_bytes=1,
                parameter_size="14B",
                quantization="Q4",
                family="qwen2",
                context_length=32768,
                capabilities=("completion", "tools"),
            )
        ],
    )
    agent = LocalCodingAgent(provider, model="qwen2.5-coder", workspace=tmp_path)
    result = agent.run("app.py を作る")

    assert result.status == "completed"
    assert provider.kwargs[0].get("tools")
    assert not provider.kwargs[0].get("json_mode")


def test_agent_defaults_to_native_tools_when_capabilities_unknown(tmp_path):
    provider = ScriptedProvider(
        [
            _tool("write_file", path="app.py", content="value = 1\n"),
            _final("done"),
        ]
    )
    agent = LocalCodingAgent(provider, model="unknown", workspace=tmp_path)
    result = agent.run("app.py を作る")
    assert result.status == "completed"


def test_agent_unknown_tool_generates_safe_retry_prompt_and_stops_at_limit(tmp_path):
    provider = ScriptedProvider(
        [
            {"content": '{"tool": "python", "arguments": {"code": "print(1)"}}'},
            {"content": '{"tool": "npx", "arguments": {"command": "vitest"}}'},
            {"content": '{"tool": "pytest", "arguments": {}}'},
        ]
    )
    tool_log = tmp_path / "tools.jsonl"
    agent = LocalCodingAgent(
        provider,
        model="gemma2:2b",
        workspace=tmp_path,
        log_file=tool_log,
        max_steps=5,
    )
    result = agent.run("app.py を修正して")

    assert result.status == "incomplete"
    assert result.invalid_tool_calls == 3
    assert result.unknown_tool_calls == 3
    assert [call["error_code"] for call in result.tool_calls] == ["unknown_tool"] * 3
    assert "再試行上限" in result.errors[-1]
    retry_prompts = [
        message["content"]
        for call in provider.calls
        for message in call
        if message.get("role") == "system" and "Tool 呼び出しが無効" in message["content"]
    ]
    assert retry_prompts
    assert "read_file" in retry_prompts[0]
    assert "write_file" in retry_prompts[0]
    assert "JSON Schema" in retry_prompts[0]
    logged = [
        json.loads(line)
        for line in tool_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    unknown_logs = [entry for entry in logged if entry.get("tool") == "python"]
    assert unknown_logs
    assert unknown_logs[0]["error_code"] == "unknown_tool"
    assert unknown_logs[0]["registered"] is False


def test_agent_invalid_arguments_use_error_code_and_retry(tmp_path):
    (tmp_path / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    provider = ScriptedProvider(
        [
            {"content": '{"tool": "read_file", "arguments": {"path": "app.py", "extra": 1}}'},
            {"content": '{"final": {"summary": "done"}}'},
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=4
    )
    result = agent.run("テストを通して")

    assert result.status == "completed"
    assert result.invalid_tool_calls == 1
    assert result.tool_calls[0]["error_code"] == "unknown_argument"
    retry_prompts = [
        message["content"]
        for call in provider.calls
        for message in call
        if message.get("role") == "system" and "Tool 呼び出しが無効" in message["content"]
    ]
    assert retry_prompts
    assert "unknown_argument" in retry_prompts[0]


def test_agent_explicit_schema_profile_lists_allowed_tools(tmp_path):
    standard_provider = ScriptedProvider(
        [{"content": '{"final": {"summary": "done"}}'}]
    )
    standard = LocalCodingAgent(
        standard_provider,
        model="test-model",
        workspace=tmp_path,
        tool_prompt_profile="standard",
    )
    standard.run("テストを通して")
    standard_system = standard_provider.calls[0][0]["content"]
    assert "利用可能な Tool 一覧" not in standard_system
    assert '"properties"' not in standard_system

    explicit_provider = ScriptedProvider(
        [{"content": '{"final": {"summary": "done"}}'}]
    )
    explicit = LocalCodingAgent(
        explicit_provider,
        model="gemma2:2b",
        workspace=tmp_path,
        tool_prompt_profile="explicit_schema",
    )
    result = explicit.run("テストを通して")
    explicit_system = explicit_provider.calls[0][0]["content"]
    assert result.tool_prompt_profile == "explicit_schema"
    assert "利用可能な Tool 一覧" in explicit_system
    assert "read_file" in explicit_system
    assert "write_file" in explicit_system
    assert '"properties"' in explicit_system
    assert "この名前以外は呼び出さない" in explicit_system


def test_agent_fix_history_failure_analysis_prevents_repeat_and_verifies_regression(tmp_path):
    (tmp_path / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (tmp_path / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    wrong_fix = "def add(a, b):\n    return a - b + 1\n"
    provider = ScriptedProvider(
        [
            _tool("run_tests"),
            _tool("write_file", path="calc.py", content=wrong_fix),
            _tool("run_tests"),
            _tool("write_file", path="calc.py", content=wrong_fix),
            _tool("write_file", path="calc.py", content="def add(a, b):\n    return a + b\n"),
            _tool("run_tests"),
            _final("修正してテストを通した"),
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=8, max_fixes=3
    )
    result = agent.run("calc.py のテスト失敗を修正して")

    assert result.status == "completed"
    assert result.fixes == 2
    assert result.repeated_fix_calls == 1
    assert len(result.test_failure_analyses) == 2
    first_analysis = result.test_failure_analyses[0]
    assert first_analysis["failed_tests"][0]["name"] == "test_calc.py::test_add"
    assert any(
        snippet["path"] == "calc.py"
        for snippet in first_analysis["failed_tests"][0]["related_snippets"]
    )
    assert len(result.fix_history) == 2
    first_attempt, second_attempt = result.fix_history
    assert first_attempt["attempt"] == 1
    assert first_attempt["mutations"][0]["path"] == "calc.py"
    assert first_attempt["retest"]["outcome"] == "failed"
    assert first_attempt["retest"]["regression_ok"] is False
    assert second_attempt["attempt"] == 2
    assert second_attempt["mutations"][0]["path"] == "calc.py"
    assert second_attempt["retest"]["outcome"] == "passed"
    assert second_attempt["retest"]["regression_ok"] is True
    repeated = [
        call for call in result.tool_calls if call.get("error_code") == "repeated_fix"
    ]
    assert len(repeated) == 1
    feedback = [
        message["content"]
        for call in provider.calls
        for message in call
        if message.get("role") == "system"
        and "失敗テスト分析" in message.get("content", "")
    ]
    assert feedback
    assert "test_calc.py::test_add" in feedback[0]
    assert "fix_history" in feedback[0]
    assert "同じ修正をすでに試して失敗" in "\n".join(
        message["content"]
        for call in provider.calls
        for message in call
        if message.get("role") == "system"
    )


def test_agent_normalizes_final_tool_call_as_terminal_response(tmp_path):
    provider = ScriptedProvider(
        [
            _tool("write_file", path="app.py", content="value = 1\n"),
            {
                "content": json.dumps(
                    {"tool": "final", "arguments": {"summary": "finished"}}
                )
            },
        ]
    )
    agent = LocalCodingAgent(provider, model="test-model", workspace=tmp_path)
    result = agent.run("app.py を作る")

    assert result.status == "completed"
    assert result.summary == "finished"
    assert result.unknown_tool_calls == 0
    assert result.invalid_tool_calls == 0
    assert all(call["tool"] != "final" for call in result.tool_calls)


def test_agent_prevents_repeated_unknown_tool_execution(tmp_path):
    unknown = _tool("python", code="print(1)")
    provider = ScriptedProvider(
        [
            unknown,
            unknown,
            _tool("write_file", path="app.py", content="value = 1\n"),
            _final("done"),
        ]
    )
    tool_log = tmp_path / "logs" / "tools.jsonl"
    agent = LocalCodingAgent(
        provider,
        model="test-model",
        workspace=tmp_path,
        log_file=tool_log,
        max_steps=6,
    )
    result = agent.run("app.py を作る")

    assert result.status == "completed"
    assert result.repeated_invalid_calls == 1
    assert [call["error_code"] for call in result.tool_calls if call["tool"] == "python"] == [
        "unknown_tool",
        "duplicate_invalid_call",
    ]
    entries = [
        json.loads(line)
        for line in tool_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    unknown_logs = [entry for entry in entries if entry.get("tool") == "python"]
    assert len(unknown_logs) == 1


def test_agent_rejects_completion_without_diff_then_accepts_fixed_work(tmp_path):
    provider = ScriptedProvider(
        [
            _final("done"),
            _tool("write_file", path="app.py", content="value = 1\n"),
            _final("done"),
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=5
    )
    result = agent.run("app.py を作る")

    assert result.status == "completed"
    assert len(result.completion_rejections) == 1
    assert result.completion_verification["ok"] is True
    feedback = [
        message["content"]
        for call in provider.calls
        for message in call
        if message.get("role") == "system"
        and "完了検証に失敗" in message.get("content", "")
    ]
    assert feedback
    assert "差分がありません" in feedback[0]


def test_agent_requires_tests_when_task_requests_pytest(tmp_path):
    (tmp_path / "app.py").write_text("def value():\n    return 1\n", encoding="utf-8")
    provider = ScriptedProvider(
        [
            _tool("write_file", path="app.py", content="def value():\n    return 2\n"),
            _final("done"),
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=2
    )
    result = agent.run("app.py を修正して pytest を成功させてください")

    assert result.status == "incomplete"
    assert result.completion_verification["ok"] is False
    assert any(
        "テスト" in reason for reason in result.completion_verification["reasons"]
    )


def test_agent_step_budget_records_checkpoints_and_replans(tmp_path):
    call = _tool("write_file", path="app.py", content="value = 1\n")
    provider = ScriptedProvider([call, call, _final("done")])
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=4
    )
    result = agent.run("app.py を作る")

    assert result.status == "completed"
    assert result.step_budget["max_steps"] == 4
    assert result.step_budget["used_steps"] == 3
    assert result.step_budget["remaining_steps"] == 1
    assert result.step_budget["replans"] >= 1
    assert any(
        event.get("error_code") == "duplicate_call"
        for event in result.step_budget["replan_events"]
    )
    assert result.step_budget["checkpoints"]

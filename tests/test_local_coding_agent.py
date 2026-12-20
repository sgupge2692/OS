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

from __future__ import annotations

import json

from agents.local_coding_agent import LocalCodingAgent
from core.api_contract import (
    compare_public_api,
    compare_test_files,
    snapshot_public_api,
    snapshot_test_files,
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
        return ChatResult(
            model=model,
            content=item.get("content", ""),
            tool_calls=item.get("tool_calls", []),
        )


def _tool(name, **arguments):
    return {"content": json.dumps({"tool": name, "arguments": arguments})}


def _final(summary="done"):
    return {"content": json.dumps({"final": {"summary": summary}})}


def test_public_api_comparison_detects_removed_changed_and_added(tmp_path):
    (tmp_path / "service.py").write_text(
        "class Repo:\n"
        "    def __init__(self, path: str) -> None:\n"
        "        self.path = path\n\n"
        "    def get(self, key: str) -> int:\n"
        "        return 1\n\n"
        "def helper(value: int, flag: bool = False) -> str:\n"
        "    return str(value)\n",
        encoding="utf-8",
    )
    before = snapshot_public_api(tmp_path)
    assert "service.py" in before
    assert "helper" in before["service.py"]
    assert "Repo.get" in before["service.py"]

    (tmp_path / "service.py").write_text(
        "class Repo:\n"
        "    def __init__(self, path: str, extra: int = 0) -> None:\n"
        "        self.path = path\n\n"
        "def helper(value: str) -> int:\n"
        "    return int(value)\n\n"
        "def added() -> None:\n"
        "    return None\n",
        encoding="utf-8",
    )
    after = snapshot_public_api(tmp_path)
    comparison = compare_public_api(before, after)
    assert comparison["compatible"] is False
    kinds = {(item["symbol"], item["kind"]) for item in comparison["breaking_changes"]}
    assert ("helper", "changed_symbol") in kinds
    assert ("Repo.get", "removed_symbol") in kinds
    assert ("Repo.__init__", "changed_symbol") in kinds
    assert any(item["symbol"] == "added" for item in comparison["added_symbols"])


def test_public_api_addition_only_is_compatible(tmp_path):
    (tmp_path / "service.py").write_text("def first() -> None:\n    pass\n", encoding="utf-8")
    before = snapshot_public_api(tmp_path)
    (tmp_path / "service.py").write_text(
        "def first() -> None:\n    pass\n\n\ndef second(value: int) -> int:\n    return value\n",
        encoding="utf-8",
    )
    comparison = compare_public_api(before, snapshot_public_api(tmp_path))
    assert comparison["compatible"] is True
    assert any(item["symbol"] == "second" for item in comparison["added_symbols"])


def test_test_snapshot_detects_modification_and_removal(tmp_path):
    (tmp_path / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    before = snapshot_test_files(tmp_path)
    assert set(before) == {"test_app.py", "tests/helper.py"}
    (tmp_path / "test_app.py").write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    (tmp_path / "tests" / "helper.py").unlink()
    comparison = compare_test_files(before, snapshot_test_files(tmp_path))
    assert comparison["unchanged"] is False
    assert comparison["modified"] == ["test_app.py"]
    assert comparison["removed"] == ["tests/helper.py"]


def test_agent_blocks_existing_test_modification_and_requests_approval(tmp_path):
    (tmp_path / "math_utils.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    (tmp_path / "test_math.py").write_text(
        "from math_utils import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    original_test = (tmp_path / "test_math.py").read_text(encoding="utf-8")
    provider = ScriptedProvider(
        [
            _tool(
                "edit_file",
                path="test_math.py",
                old="assert add(1, 2) == 3",
                new="assert add(1, 2) == 999",
            ),
            _final("done"),
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=4, max_fixes=3
    )
    result = agent.run("math_utils.py をリファクタリングして")

    assert result.status == "incomplete"
    assert (tmp_path / "test_math.py").read_text(encoding="utf-8") == original_test
    assert result.tool_calls[0]["ok"] is False
    assert "承認" in result.tool_calls[0]["error"]
    assert result.approval_requests
    assert result.approval_requests[0]["type"] == "existing_test_modification"
    assert result.test_integrity["unchanged"] is True


def test_agent_blocks_breaking_public_api_during_refactoring(tmp_path):
    (tmp_path / "legacy.py").write_text(
        "def discounted_price(price: float, percent: float) -> float:\n"
        "    return price - price * percent / 100\n",
        encoding="utf-8",
    )
    provider = ScriptedProvider(
        [
            _tool(
                "write_file",
                path="legacy.py",
                content="def renamed(price: float, percent: float) -> float:\n"
                "    return price - price * percent / 100\n",
            ),
            _final("renamed"),
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=4, max_fixes=3
    )
    result = agent.run("legacy.py をリファクタリングして公開APIを維持する")

    assert result.status == "incomplete"
    assert result.api_contract["compatible"] is False
    assert any("公開API" in error for error in result.errors)
    assert any(
        request["type"] == "public_api_breaking_change"
        for request in result.approval_requests
    )


def test_agent_completes_api_preserving_refactoring(tmp_path):
    (tmp_path / "legacy.py").write_text(
        "def discounted_price(price: float, percent: float) -> float:\n"
        "    return price - price * percent / 100\n",
        encoding="utf-8",
    )
    (tmp_path / "test_legacy.py").write_text(
        "from legacy import discounted_price\n\n"
        "def test_discount():\n"
        "    assert discounted_price(100, 20) == 80.0\n",
        encoding="utf-8",
    )
    provider = ScriptedProvider(
        [
            _tool(
                "write_file",
                path="pricing.py",
                content="def apply_discount(price: float, percent: float) -> float:\n"
                "    return price - price * percent / 100\n",
            ),
            _tool(
                "write_file",
                path="legacy.py",
                content="from pricing import apply_discount\n\n\n"
                "def discounted_price(price: float, percent: float) -> float:\n"
                "    return apply_discount(price, percent)\n",
            ),
            _final("refactored"),
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=5, max_fixes=3
    )
    result = agent.run("legacy.py をリファクタリングして公開APIを維持する")

    assert result.status == "completed"
    assert result.api_contract["compatible"] is True
    assert result.test_integrity["unchanged"] is True
    assert result.approval_requests == []


def test_public_api_comparison_detects_exception_contract_change(tmp_path):
    (tmp_path / "service.py").write_text(
        "def parse(value: str) -> int:\n"
        "    if not value:\n"
        "        raise ValueError('empty')\n"
        "    return int(value)\n",
        encoding="utf-8",
    )
    before = snapshot_public_api(tmp_path)
    assert before["service.py"]["parse"]["raises"] == ["ValueError"]
    (tmp_path / "service.py").write_text(
        "def parse(value: str) -> int:\n"
        "    if not value:\n"
        "        raise TypeError('empty')\n"
        "    return int(value)\n",
        encoding="utf-8",
    )
    comparison = compare_public_api(before, snapshot_public_api(tmp_path))
    assert comparison["compatible"] is False
    changed = [
        item for item in comparison["breaking_changes"] if item["symbol"] == "parse"
    ]
    assert changed[0]["before"]["raises"] == ["ValueError"]
    assert changed[0]["after"]["raises"] == ["TypeError"]


def test_agent_requests_approval_when_exception_contract_changes(tmp_path):
    (tmp_path / "service.py").write_text(
        "def parse(value: str) -> int:\n"
        "    if not value:\n"
        "        raise ValueError('empty')\n"
        "    return int(value)\n",
        encoding="utf-8",
    )
    provider = ScriptedProvider(
        [
            _tool(
                "write_file",
                path="service.py",
                content="def parse(value: str) -> int:\n"
                "    if not value:\n"
                "        raise TypeError('empty')\n"
                "    return int(value)\n",
            ),
            _final("refactored"),
        ]
    )
    agent = LocalCodingAgent(
        provider, model="test-model", workspace=tmp_path, max_steps=4, max_fixes=3
    )
    result = agent.run("service.py をリファクタリングして既存の公開関数を維持する")

    assert result.status == "incomplete"
    assert result.api_contract["compatible"] is False
    assert any(
        request["type"] == "public_api_breaking_change"
        for request in result.approval_requests
    )

from __future__ import annotations

import json
import re
from pathlib import Path

from agents.agent_company import DESIGN_ROLE_KEYS
from agents.llm_role_review import (
    build_opinion_schema,
    run_llm_role_review,
)
from core.config import Settings
from core.llm import ChatResult, LLMDisabledError, LLMTimeoutError
from ryotaos.cli import main

SAFE_TASK = "ReactとFastAPIでTODO管理アプリを作って"
RISKY_TASK = "認証機能を追加して本番公開する"


def _opinion(role: str, *, requires: bool = False, risk: str = "low", confidence: float = 0.7) -> dict:
    return {
        "role": role,
        "opinion": "実装可能と判断する",
        "concerns": ["テストで回帰を確認する"],
        "alternatives": ["段階的にリリースする"],
        "rationale": f"{role} の観点で既存構成と整合する",
        "confidence": confidence,
        "risk": risk,
        "requires_user_approval": requires,
    }


class FakeProvider:
    name = "ollama"

    def __init__(self, contents: dict[str, str] | None = None, raises: Exception | None = None):
        self.contents = contents or {}
        self.raises = raises
        self.calls: list[dict] = []

    def chat(
        self,
        model: str,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        json_mode: bool = False,
        options: dict | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        match = re.search(r"役職キー: (\w+)", messages[0]["content"])
        role = match.group(1) if match else ""
        self.calls.append(
            {
                "model": model,
                "role": role,
                "json_mode": json_mode,
                "options": dict(options or {}),
                "timeout": timeout,
                "messages": messages,
            }
        )
        if self.raises is not None:
            raise self.raises
        if role in self.contents:
            content = self.contents[role]
        else:
            content = json.dumps(_opinion(role), ensure_ascii=False)
        return ChatResult(
            model=model,
            content=content,
            metrics={"eval_count": 10, "prompt_eval_count": 20, "wall_ms": 12},
        )


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_opinion_schema_requires_all_fields_and_role():
    schema = build_opinion_schema("security_engineer")
    assert schema["additionalProperties"] is False
    assert schema["properties"]["role"]["const"] == "security_engineer"
    assert schema["properties"]["risk"]["enum"] == ["low", "medium", "high"]
    assert set(schema["required"]) == {
        "role",
        "opinion",
        "concerns",
        "alternatives",
        "rationale",
        "confidence",
        "risk",
        "requires_user_approval",
    }


def test_sequential_single_model_schema_and_metrics():
    provider = FakeProvider()
    result = run_llm_role_review(
        SAFE_TASK,
        provider=provider,
        model="qwen2.5-coder:7b",
        timeout_sec=45.0,
    )
    data = result.to_dict()

    assert data["roles"] == list(DESIGN_ROLE_KEYS)
    assert [call["role"] for call in provider.calls] == list(DESIGN_ROLE_KEYS)
    assert len(provider.calls) == 8
    assert {call["model"] for call in provider.calls} == {"qwen2.5-coder:7b"}
    assert all(call["json_mode"] is True for call in provider.calls)
    assert all(call["timeout"] == 45.0 for call in provider.calls)
    assert all(call["options"]["num_ctx"] == 4096 for call in provider.calls)
    assert data["model"] == "qwen2.5-coder:7b"
    assert data["llm_attempt_count"] == 8
    assert data["llm_success_count"] == 8
    assert data["fallback_count"] == 0
    assert data["verification"]["independent_verification"] is False
    assert data["verification"]["llm_used_for_quality_gate"] is False
    assert data["quality_gate"]["llm_used"] is False
    assert data["quality_gate"]["llm_can_approve"] is False
    for item in data["reviews"]:
        assert item["status"] == "ok"
        assert item["source"] == "llm"
        assert item["schema_valid"] is True
        assert item["role_name"]
        assert item["rationale"]
        assert item["model"] == "qwen2.5-coder:7b"
        assert isinstance(item["duration_ms"], int)
        assert item["duration_ms"] >= 0
        assert item["metrics"]["eval_count"] == 10
        assert item["metrics"]["model_reported"] == "qwen2.5-coder:7b"


def test_invalid_json_falls_back_to_deterministic_opinion():
    provider = FakeProvider(contents={"ceo": "not json"})
    result = run_llm_role_review(
        SAFE_TASK,
        provider=provider,
        model="qwen2.5-coder:7b",
        max_roles=2,
    )
    data = result.to_dict()
    deterministic = {
        opinion["role"]: opinion for opinion in data["deterministic"]["opinions"]
    }

    assert data["llm_attempt_count"] == 2
    assert data["llm_success_count"] == 1
    assert data["fallback_count"] == 1
    ceo = data["reviews"][0]
    assert ceo["role"] == "ceo"
    assert ceo["status"] == "fallback"
    assert ceo["source"] == "deterministic_fallback"
    assert ceo["schema_valid"] is False
    assert ceo["error_type"] == "LLMResponseError"
    assert "JSON" in ceo["error"]
    assert ceo["opinion"] == deterministic["ceo"]["opinion"]
    assert data["reviews"][1]["status"] == "ok"


def test_timeout_falls_back_and_records_error():
    provider = FakeProvider(raises=LLMTimeoutError("Ollama の応答がタイムアウトしました"))
    result = run_llm_role_review(
        SAFE_TASK,
        provider=provider,
        model="gemma2:2b",
        max_roles=2,
        timeout_sec=3.0,
    )
    data = result.to_dict()

    assert data["llm_attempt_count"] == 2
    assert data["llm_success_count"] == 0
    assert data["fallback_count"] == 2
    for item in data["reviews"]:
        assert item["status"] == "fallback"
        assert item["source"] == "deterministic_fallback"
        assert item["error_type"] == "LLMTimeoutError"
        assert "タイムアウト" in item["error"]
        assert item["model"] == "gemma2:2b"


def test_invalid_schema_falls_back():
    provider = FakeProvider(contents={"ceo": json.dumps({"role": "ceo", "opinion": "x"})})
    result = run_llm_role_review(
        SAFE_TASK,
        provider=provider,
        model="qwen2.5-coder:7b",
        max_roles=1,
    )
    data = result.to_dict()
    ceo = data["reviews"][0]
    assert ceo["status"] == "fallback"
    assert ceo["schema_valid"] is False
    assert ceo["error_type"] == "RoleError"
    assert data["fallback_count"] == 1


def test_max_roles_and_total_time_limit():
    provider = FakeProvider()
    result = run_llm_role_review(
        SAFE_TASK,
        provider=provider,
        model="qwen2.5-coder:7b",
        max_roles=2,
    ).to_dict()
    assert len(provider.calls) == 2
    assert result["roles"] == list(DESIGN_ROLE_KEYS[:2])
    assert result["llm_attempt_count"] == 2
    assert result["max_roles"] == 2

    limited_provider = FakeProvider()
    limited = run_llm_role_review(
        SAFE_TASK,
        provider=limited_provider,
        model="qwen2.5-coder:7b",
        max_roles=3,
        max_total_sec=0.0,
    ).to_dict()
    assert limited_provider.calls == []
    assert limited["llm_attempt_count"] == 0
    assert limited["fallback_count"] == 3
    assert all(item["error_type"] == "LLMTimeoutError" for item in limited["reviews"])


def test_deterministic_approval_cannot_be_overridden_by_llm():
    provider = FakeProvider()
    result = run_llm_role_review(
        RISKY_TASK,
        provider=provider,
        model="qwen2.5-coder:7b",
    )
    data = result.to_dict()

    assert data["deterministic"]["requires_user_approval"] is True
    assert data["requires_user_approval"] is True
    assert data["decision"] == "needs_user_approval"
    assert data["quality_gate"]["passed"] is False
    assert data["quality_gate"]["llm_used"] is False
    assert data["llm_escalated"] is False
    overridden = [item for item in data["reviews"] if item["approval_overridden_by_deterministic"]]
    assert overridden
    for item in overridden:
        assert item["opinion"]["requires_user_approval"] is True
    for item in data["reviews"]:
        if item["deterministic_requires_user_approval"]:
            assert item["opinion"]["requires_user_approval"] is True


def test_llm_can_only_escalate_approval():
    provider = FakeProvider(contents={"ceo": json.dumps(_opinion("ceo", requires=True, risk="high"))})
    result = run_llm_role_review(
        SAFE_TASK,
        provider=provider,
        model="qwen2.5-coder:7b",
        max_roles=1,
    ).to_dict()

    assert result["deterministic"]["requires_user_approval"] is False
    assert result["llm_escalated"] is True
    assert result["requires_user_approval"] is True
    assert result["decision"] == "needs_user_approval"
    assert result["quality_gate"]["passed"] is False
    assert result["quality_gate"]["llm_used"] is False


def test_cli_design_llm_falls_back_when_provider_unavailable(tmp_path, capsys, monkeypatch):
    def unavailable(settings):
        raise LLMDisabledError("LLM が無効化されています")

    monkeypatch.setattr("ryotaos.coding_cli.provider_from_settings", unavailable)
    rc = main(
        [
            "code",
            "design",
            "--task",
            SAFE_TASK,
            "--llm",
            "--max-roles",
            "2",
            "--json",
        ],
        settings=_settings(tmp_path),
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["llm_attempt_count"] == 0
    assert payload["fallback_count"] == 2
    assert payload["model"] == "qwen2.5-coder:14b"
    assert payload["decision"] == payload["deterministic"]["decision"]
    assert payload["quality_gate"]["llm_used"] is False
    assert all(item["error_type"] == "LLMUnavailable" for item in payload["reviews"])
    assert all(item["source"] == "deterministic_fallback" for item in payload["reviews"])


def test_cli_design_llm_displays_rationale(tmp_path, capsys, monkeypatch):
    provider = FakeProvider()
    monkeypatch.setattr(
        "ryotaos.coding_cli.provider_from_settings", lambda settings: provider
    )
    rc = main(
        [
            "code",
            "design",
            "--task",
            SAFE_TASK,
            "--llm",
            "--model",
            "qwen2.5-coder:7b",
            "--max-roles",
            "1",
        ],
        settings=_settings(tmp_path),
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "LLM 役職レビュー:" in out
    assert "CEO Agent" in out
    assert "根拠:" in out
    assert "qwen2.5-coder:7b" in out
    assert "LLM使用=いいえ" in out

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from agents.local_coding_agent import LocalCodingAgent
from core.config import Settings
from core.llm import ChatResult
from services.failure_learning import (
    GUIDANCE,
    build_failure_guidance,
    classify_failure,
    detect_task_type,
    is_failure,
    load_failure_records,
    record_failure,
    sanitize_text,
    summarize_failures,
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


def _result(**overrides) -> dict:
    base = {
        "status": "incomplete",
        "summary": "not done",
        "model": "test-model",
        "steps": 2,
        "fixes": 0,
        "duplicate_calls": 0,
        "errors": [],
        "tests": [],
        "tool_calls": [],
    }
    base.update(overrides)
    return base


def test_failure_classification_covers_all_categories():
    cases = {
        "security_rejected": _result(
            tool_calls=[
                {
                    "tool": "read_file",
                    "ok": False,
                    "error": "ワークスペース外のパスは指定できません",
                }
            ]
        ),
        "timeout": _result(status="error", errors=["LLM: request timed out"]),
        "llm_error": _result(status="error", errors=["LLM: connection refused"]),
        "fix_limit": _result(
            status="incomplete", errors=["テスト失敗の修正回数が上限に達しました"]
        ),
        "test_failure": _result(
            status="completed", tests=[{"outcome": "failed", "ok": False}]
        ),
        "context_insufficient": _result(
            status="error", errors=["maximum context length exceeded"]
        ),
        "git_error": _result(
            tool_calls=[{"tool": "shell", "ok": False, "error": "fatal: not a git repository"}]
        ),
        "file_path_error": _result(
            tool_calls=[{"tool": "read_file", "ok": False, "error": "no such file: src/missing.py"}]
        ),
        "invalid_code": _result(
            tool_calls=[
                {
                    "tool": "run_tests",
                    "ok": False,
                    "error": "failed",
                    "output": "SyntaxError: invalid syntax",
                }
            ]
        ),
        "repeated_operation": _result(duplicate_calls=2),
        "tool_error": _result(
            tool_calls=[{"tool": "edit_file", "ok": False, "error": "old text not found"}]
        ),
        "max_steps": _result(errors=["最大ステップ数に達しました"]),
        "requirement_unclear": _result(
            errors=["要件を確認してください"], summary="要件が不明です"
        ),
        "other": _result(status="incomplete"),
    }
    for expected, result in cases.items():
        assert classify_failure(result) == expected
    assert set(GUIDANCE) == set(cases)
    for category in (
        "repeated_operation",
        "invalid_code",
        "file_path_error",
        "git_error",
        "context_insufficient",
    ):
        assert GUIDANCE[category]
    assert "承認なし" in GUIDANCE["git_error"]
    assert "ワークスペース内" in GUIDANCE["security_rejected"]
    assert is_failure(_result(status="completed", tests=[{"outcome": "passed"}])) is False
    assert is_failure(_result(status="incomplete")) is True


def test_task_type_detection():
    assert detect_task_type("React + FastAPI + SQLiteで筋トレ管理Webアプリを作って") == "webapp"
    assert detect_task_type("FastAPIのエンドポイントを追加する") == "api"
    assert detect_task_type("SQLiteのCRUDを実装する") == "database"
    assert detect_task_type("Reactコンポーネントを作る") == "frontend"
    assert detect_task_type("pytestの失敗を直す") == "test"
    assert detect_task_type("関数をリファクタリングする") == "refactor"
    assert detect_task_type("Pythonのバグを修正する") == "bug_fix"
    assert detect_task_type("挨拶を返す") == "general"


def test_sanitize_text_redacts_secrets_and_clips():
    text = 'API_KEY = "supersecret12345" and Bearer abcdefghijklmnop'
    sanitized = sanitize_text(text, limit=80)
    assert "supersecret12345" not in sanitized
    assert "abcdefghijklmnop" not in sanitized
    assert "[REDACTED]" in sanitized
    long = sanitize_text("あ" * 500, limit=20)
    assert len(long) <= 21


def test_record_failure_persists_sanitized_records_only_for_failures(tmp_path):
    learning_file = tmp_path / "logs" / "failure_learning.jsonl"
    success = record_failure(
        learning_file,
        task="pytestを直す",
        model="test-model",
        result=_result(status="completed", tests=[{"outcome": "passed"}]),
    )
    assert success is None
    assert not learning_file.exists()

    record = record_failure(
        learning_file,
        task='pytestを直す password = "leakme123456"',
        model="test-model",
        result=_result(
            status="error",
            errors=['LLM: failed api_key = "secretvalue123"'],
            tool_calls=[
                {
                    "tool": "write_file",
                    "ok": False,
                    "error": "秘密情報は書き込めません token=abc12345678",
                    "arguments": {"content": "sensitive file content"},
                }
            ],
        ),
    )
    assert record is not None
    assert record["task_type"] == "test"
    assert record["category"] == "security_rejected"
    raw = learning_file.read_text(encoding="utf-8")
    assert "leakme123456" not in raw
    assert "secretvalue123" not in raw
    assert "abc12345678" not in raw
    assert "sensitive file content" not in raw
    loaded = load_failure_records(learning_file)
    assert len(loaded) == 1
    assert loaded[0]["category"] == "security_rejected"
    summary = summarize_failures(loaded)
    assert summary["total"] == 1
    assert summary["by_category"] == {"security_rejected": 1}
    assert summary["by_task_type"] == {"test": 1}


def test_build_failure_guidance_uses_only_same_task_type_and_top_two(tmp_path):
    learning_file = tmp_path / "logs" / "failure_learning.jsonl"
    for category, count in (("test_failure", 3), ("fix_limit", 2), ("tool_error", 1)):
        for _ in range(count):
            record_failure(
                learning_file,
                task="pytestのテストを直す",
                model="test-model",
                result=_result(
                    errors=[f"failed {category}"],
                    tests=[{"outcome": "failed"}] if category == "test_failure" else [],
                    tool_calls=(
                        [{"tool": "run_tests", "ok": False, "error": "tool broke"}]
                        if category == "tool_error"
                        else []
                    ),
                ),
                category=category,
            )
    record_failure(
        learning_file,
        task="SQLiteのCRUDを実装する",
        model="test-model",
        result=_result(errors=["最大ステップ数に達しました"]),
    )

    guidance = build_failure_guidance(learning_file, task="pytestのテストを直す")
    assert guidance["applied"] is True
    assert guidance["task_type"] == "test"
    assert [item["category"] for item in guidance["categories"]] == [
        "test_failure",
        "fix_limit",
    ]
    assert guidance["categories"][0]["count"] == 3
    assert guidance["records_considered"] == 6
    assert guidance["safety"] == {"weakens_rules": False, "raw_content_excluded": True}
    assert "安全ルール" in guidance["prompt"]
    assert "max_steps" not in guidance["prompt"]
    assert "failed test_failure" not in guidance["prompt"]

    empty = build_failure_guidance(learning_file, task="挨拶を返す")
    assert empty["applied"] is False
    assert empty["prompt"] == ""


class _Provider:
    name = "scripted"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat(self, model, messages, **kwargs):
        self.calls.append(messages)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return ChatResult(model=model, content=item, tool_calls=[])


def test_agent_records_failure_and_applies_safe_guidance_next_time(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    learning_file = tmp_path / "logs" / "failure_learning.jsonl"

    first_provider = _Provider([RuntimeError("timed out")])
    first = LocalCodingAgent(
        first_provider,
        model="test-model",
        workspace=workspace,
        failure_learning_file=learning_file,
    )
    first_result = first.run("Pythonのバグを修正する")
    assert first_result.status == "error"
    assert first_result.failure_category == "timeout"
    assert first_result.failure_learning_applied is False
    records = load_failure_records(learning_file)
    assert records[0]["task_type"] == "bug_fix"
    assert records[0]["category"] == "timeout"

    final = json.dumps({"final": {"summary": "done"}})
    second_provider = _Provider([final])
    second = LocalCodingAgent(
        second_provider,
        model="test-model",
        workspace=workspace,
        failure_learning_file=learning_file,
    )
    second_result = second.run("Pythonのバグを修正する")
    assert second_result.status == "completed"
    assert second_result.failure_learning_applied is True
    messages = second_provider.calls[0]
    assert messages[0]["role"] == "system"
    assert "ワークスペース" in messages[0]["content"]
    assert messages[1]["role"] == "system"
    assert "timeout" in messages[1]["content"]
    assert "安全ルール" in messages[1]["content"]
    assert "timed out" not in messages[1]["content"]


def test_cli_failures_summary_and_task_preview(tmp_path, capsys):
    from ryotaos import coding_cli

    settings = _settings(tmp_path)
    learning_file = settings.data_root / "logs" / "failure_learning.jsonl"
    record_failure(
        learning_file,
        task="pytestのテストを直す",
        model="test-model",
        result=_result(errors=["LLM: connection refused"]),
    )
    args = SimpleNamespace(
        code_command="failures",
        task="pytestのテストを直す",
        limit=5,
        json=True,
    )
    assert coding_cli.run_coding(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["total"] == 1
    assert payload["summary"]["by_category"] == {"llm_error": 1}
    assert len(payload["recent"]) == 1
    assert payload["guidance"]["applied"] is True
    assert payload["guidance"]["task_type"] == "test"
    assert payload["guidance"]["categories"][0]["category"] == "llm_error"

    human_args = SimpleNamespace(
        code_command="failures",
        task=None,
        limit=5,
        json=False,
    )
    assert coding_cli.run_coding(human_args, settings) == 0
    output = capsys.readouterr().out
    assert "失敗学習" in output
    assert "llm_error: 1" in output


def test_context_insufficient_ignores_truncated_false_in_successful_tool_output():
    result = _result(
        status="completed",
        tests=[{"outcome": "passed", "ok": True}],
        tool_calls=[
            {
                "tool": "inspect_project",
                "ok": True,
                "output": {"truncated": False, "files": []},
            }
        ],
    )
    assert classify_failure(result) != "context_insufficient"


def test_context_insufficient_uses_failed_tool_output():
    result = _result(
        status="error",
        tool_calls=[
            {
                "tool": "run_tests",
                "ok": False,
                "output": {"output": "maximum context length exceeded"},
            }
        ],
    )
    assert classify_failure(result) == "context_insufficient"

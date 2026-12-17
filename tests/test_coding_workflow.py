from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agents.local_coding_agent import CodingAgentResult
from core.coding_evaluation import (
    comparison_payload,
    rank_model_results,
    summarize_model_result,
)
from core.coding_requirements import RequirementError, analyze_requirements
from core.coding_review import (
    CodingReviewError,
    build_pr_proposal,
    review_coding_result,
    workspace_snapshot_diff,
)


def test_requirements_are_structured_and_local_only():
    req = analyze_requirements(
        "FizzBuzz の CLI を作り、pytest テストを追加する。\n"
        "- 認証は実装しない\n"
        "- ブラウザ UI は実装しない\n"
        "受け入れ条件として JSON 出力を確認する"
    )
    assert "FizzBuzz" in req.goal
    assert any("pytest" in task for task in req.tasks)
    assert any("ローカル LLM" in item for item in req.constraints)
    assert any("認証" in item for item in req.risks)
    assert any("認証" in item for item in req.non_goals)
    assert req.test_command == "python -m pytest"
    markdown = req.to_markdown()
    assert "## 受け入れ条件" in markdown
    assert "## リスク" in markdown


def test_requirements_infers_npm_and_rejects_empty():
    assert analyze_requirements("React の画面を作る").test_command == "npm test"
    assert analyze_requirements("Docker compose を設定する").test_command == "docker compose config"
    with pytest.raises(RequirementError):
        analyze_requirements("   ")


def test_workspace_diff_rejects_escape_and_secrets(tmp_path):
    with pytest.raises(CodingReviewError):
        workspace_snapshot_diff(tmp_path, ["../escape.py"])
    with pytest.raises(CodingReviewError):
        workspace_snapshot_diff(tmp_path, [".env"])
    (tmp_path / "app.py").write_text("print('ok')\n", encoding="utf-8")
    diff = workspace_snapshot_diff(tmp_path, ["app.py"])
    assert "diff --git a/app.py b/app.py" in diff
    assert "+print('ok')" in diff


def test_review_coding_result_uses_tests_and_snapshot(tmp_path):
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text(
        "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    result = {
        "files_changed": ["app.py", "test_app.py"],
        "tests": [{"outcome": "passed", "command": ["pytest"], "returncode": 0}],
    }
    review = review_coding_result(tmp_path, result)
    assert review["decision"] in {"approve", "approve_with_comments"}
    assert review["requires_user_approval"] is False
    assert review["tests"]["passed"] == 1
    assert review["diff_basis"] == "workspace_snapshot_as_additions"


def test_review_marks_risky_code_important(tmp_path):
    (tmp_path / "auth.py").write_text(
        "import subprocess\nsubprocess.run(cmd, shell=True)\n", encoding="utf-8"
    )
    result = {
        "files_changed": ["auth.py"],
        "tests": [{"outcome": "passed", "command": ["pytest"], "returncode": 0}],
    }
    review = review_coding_result(tmp_path, result)
    assert review["important"] is True
    assert review["requires_user_approval"] is True


def test_pr_proposal_is_not_executed(tmp_path):
    proposal = build_pr_proposal(
        tmp_path,
        {
            "files_changed": ["app.py"],
            "model": "qwen2.5-coder:14b",
            "summary": "add app",
            "tests": [{"outcome": "passed", "command": ["pytest"], "returncode": 0}],
        },
        base="main",
    )
    assert proposal["executed"] is False
    assert proposal["requires_user_approval"] is True
    assert proposal["commands"][0].startswith("cd ")
    assert any(command.startswith("gh pr create") for command in proposal["commands"])
    assert "add app" in proposal["body"]


def test_model_comparison_ranks_completed_tested_first():
    good = summarize_model_result(
        "model-a",
        {
            "status": "completed",
            "steps": 4,
            "fixes": 0,
            "files_changed": ["a.py"],
            "tests": [{"outcome": "passed"}],
            "tool_calls": [{"ok": True}, {"ok": True}],
            "duration_ms": 100,
        },
    )
    weak = summarize_model_result(
        "model-b",
        {
            "status": "incomplete",
            "steps": 8,
            "fixes": 2,
            "files_changed": ["b.py"],
            "tests": [{"outcome": "failed"}],
            "tool_calls": [{"ok": False}],
            "duration_ms": 50,
        },
    )
    payload = comparison_payload([weak, good])
    assert payload["results"][0]["model"] == "model-a"
    assert payload["results"][0]["score"] > payload["results"][1]["score"]
    assert payload["results"][0]["tool_success_rate"] == 1.0
    assert payload["results"][1]["rank"] == 2
    assert rank_model_results([weak])[0]["tests_failed"] == 1


def test_cli_requirements_write_and_json(tmp_path, capsys):
    from ryotaos import coding_cli

    settings = SimpleNamespace(data_root=tmp_path)
    args = SimpleNamespace(
        code_command="requirements",
        task="hello.py に greet を作り pytest でテストする",
        task_file=None,
        workspace="req-demo",
        write=True,
        force=False,
        json=True,
    )
    assert coding_cli.run_coding(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["goal"]
    target = tmp_path / "workspace" / "req-demo" / "REQUIREMENTS.md"
    assert target.is_file()
    assert "受け入れ条件" in target.read_text(encoding="utf-8")


def test_cli_agent_review_and_pr_plan(tmp_path, monkeypatch, capsys):
    from ryotaos import coding_cli

    workspace = tmp_path / "workspace" / "demo"
    workspace.mkdir(parents=True)
    log_file = tmp_path / "logs" / "coding_agent.jsonl"
    log_file.parent.mkdir(parents=True)
    log_file.write_text(
        json.dumps(
            {
                "workspace": str(workspace),
                "model": "test-model",
                "summary": "greet を追加",
                "files_changed": ["app.py"],
                "tests": [{"outcome": "passed", "command": ["pytest"], "returncode": 0}],
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    (workspace / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

    class FakeAgent:
        def __init__(self, provider, **kwargs):
            self.workspace = kwargs["workspace"]

        def run(self, task):
            (self.workspace / "app.py").write_text(
                "def greet():\n    return 'hi'\n", encoding="utf-8"
            )
            return CodingAgentResult(
                status="completed",
                summary="greet を追加",
                workspace=str(self.workspace),
                model="test-model",
                files_changed=["app.py"],
                tests=[{"outcome": "passed", "command": ["pytest"], "returncode": 0}],
            )

    monkeypatch.setattr(coding_cli, "provider_from_settings", lambda settings: object())
    monkeypatch.setattr(coding_cli, "LocalCodingAgent", FakeAgent)
    settings = SimpleNamespace(data_root=tmp_path, ollama_model="test-model")
    agent_args = SimpleNamespace(
        code_command="agent",
        task="greet を作る",
        task_file=None,
        workspace="demo",
        model=None,
        max_steps=4,
        max_fixes=2,
        timeout=30.0,
        review=True,
        json=True,
    )
    assert coding_cli.run_coding(agent_args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "completed"
    assert payload["review"]["decision"] in {"approve", "approve_with_comments"}

    plan_args = SimpleNamespace(
        code_command="pr-plan",
        workspace="demo",
        base="main",
        branch=None,
        title=None,
        review=True,
        json=True,
    )
    assert coding_cli.run_coding(plan_args, settings) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["executed"] is False
    assert plan["requires_user_approval"] is True
    assert plan["branch"].startswith("feature/")


def test_cli_evaluate_runs_models(tmp_path, monkeypatch, capsys):
    from ryotaos import coding_cli

    class FakeAgent:
        def __init__(self, provider, **kwargs):
            self.model = kwargs["model"]

        def run(self, task):
            offset = 0 if self.model == "model-a" else 1
            return CodingAgentResult(
                status="completed" if offset == 0 else "incomplete",
                summary="done",
                workspace=str(tmp_path / self.model),
                model=self.model,
                steps=3 + offset,
                files_changed=["a.py"],
                tests=[{"outcome": "passed" if offset == 0 else "failed"}],
                fixes=offset,
                duration_ms=100,
            )

    monkeypatch.setattr(coding_cli, "provider_from_settings", lambda settings: object())
    monkeypatch.setattr(coding_cli, "LocalCodingAgent", FakeAgent)
    settings = SimpleNamespace(data_root=tmp_path, ollama_model="qwen2.5-coder:14b")
    args = SimpleNamespace(
        code_command="evaluate",
        task="a.py を作る",
        task_file=None,
        model=["model-a", "model-b"],
        workspace="eval",
        max_steps=4,
        max_fixes=2,
        timeout=30.0,
        json=True,
    )
    assert coding_cli.run_coding(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["model"] for row in payload["results"]] == ["model-a", "model-b"]
    assert payload["results"][0]["rank"] == 1

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.agent_ab_evaluation import (
    AgentEvaluationError,
    _parse_test_counts,
    run_ab_evaluation,
)


def _settings(tmp_path):
    return SimpleNamespace(
        data_root=tmp_path / "data",
        ollama_model="test-model",
    )


def _agent_result(*, fixes=0, tokens_in=100, tokens_out=50, inference_ms=700, steps=2):
    return {
        "status": "completed",
        "summary": "done",
        "workspace": "",
        "model": "test-model",
        "steps": steps,
        "tool_calls": [{"tool": "run_tests", "ok": True}],
        "files_changed": ["app.py"],
        "tests": [{"outcome": "passed", "ok": True}],
        "fixes": fixes,
        "duplicate_calls": 0,
        "errors": [],
        "duration_ms": inference_ms + 100,
        "llm_calls": steps,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "inference_ms": inference_ms,
    }


def _review_payload(*, decision="approve_with_comments", requires_approval=False):
    design = {
        "decision": decision,
        "opinions": [
            {
                "role": "security_engineer",
                "role_name": "セキュリティエンジニア",
                "concerns": ["既存データ保護が必要"],
                "risk": "medium",
            }
        ],
    }
    review = {
        "decision": decision,
        "decision_label": "条件付き承認" if decision == "approve_with_comments" else decision,
        "requires_user_approval": requires_approval,
        "summary": "review summary",
        "reviews": [
            {
                "role": "qa_engineer",
                "role_name": "QAエンジニア",
                "concerns": ["境界値テストが不足している"],
            },
            {
                "role": "security_engineer",
                "role_name": "セキュリティエンジニア",
                "concerns": ["既存データ保護が必要"],
            },
        ],
        "design": design,
    }
    return {"design": design, "review": review, "error": None, "duration_ms": 120}


def test_parse_test_counts():
    counts = _parse_test_counts("3 passed, 1 failed, 2 errors in 1.20s")
    assert counts == {"passed": 3, "failed": 1, "errors": 2}
    assert _parse_test_counts("5 passed") == {"passed": 5, "failed": 0, "errors": 0}


def test_ab_evaluation_records_metrics_and_deltas(tmp_path, monkeypatch):
    import services.agent_ab_evaluation as mod

    settings = _settings(tmp_path)
    agent_calls = []
    verify_calls = []

    def fake_agent(settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs):
        agent_calls.append(
            {
                "workspace": workspace,
                "prompt": prompt,
                "model": model_arg,
                "kwargs": kwargs,
            }
        )
        return _agent_result()

    def fake_review(workspace, task, requirements, agent_result):
        return _review_payload()

    def fake_verify(workspace, seeded_kind, verify_command, install):
        verify_calls.append(
            {
                "workspace": workspace,
                "kind": seeded_kind,
                "verify_command": verify_command,
                "install": install,
            }
        )
        return {
            "ok": True,
            "kind": "command",
            "command": ["pytest"],
            "cwd": str(workspace),
            "returncode": 0,
            "output": "5 passed",
            "passed": 5,
            "failed": 0,
            "errors": 0,
            "duration_ms": 80,
        }

    monkeypatch.setattr(mod, "_run_agent_once", fake_agent)
    monkeypatch.setattr(mod, "_run_review_once", fake_review)
    monkeypatch.setattr(mod, "_verify_workspace", fake_verify)

    report = run_ab_evaluation(
        settings,
        task="FizzBuzz の関数と pytest テストを作る",
        model="test-model",
        workspace_prefix="ab-demo",
        provider=object(),
        verify_command=["pytest", "-q"],
        install=False,
    )
    assert report["conditions"] == {
        "same_model": True,
        "same_prompt": True,
        "same_tests": True,
        "same_baseline": True,
        "separate_workspaces": True,
        "execution_order": ["A", "B"],
        "review_type": "deterministic_multi_agent_review",
        "llm_review_tokens": 0,
    }
    assert agent_calls[0]["prompt"] == agent_calls[1]["prompt"]
    assert agent_calls[0]["workspace"] != agent_calls[1]["workspace"]
    assert all(call["model"] == "test-model" for call in agent_calls)
    assert len(verify_calls) == 2
    assert verify_calls[0]["verify_command"] == ["pytest", "-q"]
    assert verify_calls[0]["kind"] is None

    metrics_a = report["results"]["A"]["metrics"]
    metrics_b = report["results"]["B"]["metrics"]
    assert metrics_a["test_success_rate"] == 1.0
    assert metrics_a["bugs_found"] == 0
    assert metrics_a["security_findings"] == 0
    assert metrics_a["token_usage"] == {"input": 100, "output": 50, "total": 150}
    assert metrics_a["inference_time_ms"] == 700
    assert metrics_b["bugs_found"] == 1
    assert metrics_b["review_findings"] == 1
    assert metrics_b["security_findings"] == 1
    assert metrics_b["review_time_ms"] == 120
    assert metrics_b["token_usage"]["total"] == 150
    assert report["deltas"]["bugs_found"] == 1
    assert report["deltas"]["security_findings"] == 1
    assert report["deltas"]["token_usage_total"] == 0
    assert "総合的な勝敗判定は行わず" in report["notes"][1]
    saved = json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))
    assert saved["task"] == "FizzBuzz の関数と pytest テストを作る"
    assert saved["results"]["B"]["metrics"]["bugs_found"] == 1


def test_ab_evaluation_remediates_once_after_request_changes(tmp_path, monkeypatch):
    import services.agent_ab_evaluation as mod

    settings = _settings(tmp_path)
    agent_prompts = []
    review_calls = []

    def fake_agent(settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs):
        agent_prompts.append(prompt)
        if "Multi-Agent Review" in prompt:
            return _agent_result(fixes=1, tokens_in=20, tokens_out=10, inference_ms=100)
        return _agent_result()

    def fake_review(workspace, task, requirements, agent_result):
        review_calls.append(workspace)
        if len(review_calls) == 1:
            return _review_payload(decision="request_changes")
        payload = _review_payload(decision="approve")
        payload["review"]["reviews"] = []
        payload["review"]["design"]["opinions"] = []
        return payload

    def fake_verify(workspace, seeded_kind, verify_command, install):
        return {
            "ok": True,
            "kind": "command",
            "passed": 5,
            "failed": 0,
            "errors": 0,
            "duration_ms": 20,
            "output": "5 passed",
        }

    monkeypatch.setattr(mod, "_run_agent_once", fake_agent)
    monkeypatch.setattr(mod, "_run_review_once", fake_review)
    monkeypatch.setattr(mod, "_verify_workspace", fake_verify)

    report = run_ab_evaluation(
        settings,
        task="FizzBuzz の関数と pytest テストを作る",
        model="test-model",
        workspace_prefix="ab-remediate",
        provider=object(),
        install=False,
    )
    assert len(agent_prompts) == 3
    assert agent_prompts[0] == agent_prompts[1]
    assert "Multi-Agent Review" in agent_prompts[2]
    assert "境界値テストが不足している" in agent_prompts[2]
    assert len(review_calls) == 2
    b = report["results"]["B"]
    assert len(b["agent_runs"]) == 2
    assert len(b["review_runs"]) == 2
    assert b["metrics"]["fixes"] == 1
    assert b["metrics"]["token_usage"] == {"input": 120, "output": 60, "total": 180}
    assert b["metrics"]["review_time_ms"] == 240
    assert b["metrics"]["implementation_time_ms"] >= 0
    assert b["remediation_skipped_reason"] is None
    assert report["results"]["A"]["metrics"]["fixes"] == 0


def test_ab_evaluation_skips_remediation_when_approval_required(tmp_path, monkeypatch):
    import services.agent_ab_evaluation as mod

    settings = _settings(tmp_path)
    agent_calls = []

    def fake_agent(*args, **kwargs):
        agent_calls.append(args[3])
        return _agent_result()

    def fake_review(workspace, task, requirements, agent_result):
        return _review_payload(decision="needs_user_approval", requires_approval=True)

    def fake_verify(workspace, seeded_kind, verify_command, install):
        return {
            "ok": True,
            "kind": "command",
            "passed": 5,
            "failed": 0,
            "errors": 0,
            "duration_ms": 10,
            "output": "5 passed",
        }

    monkeypatch.setattr(mod, "_run_agent_once", fake_agent)
    monkeypatch.setattr(mod, "_run_review_once", fake_review)
    monkeypatch.setattr(mod, "_verify_workspace", fake_verify)

    report = run_ab_evaluation(
        settings,
        task="FizzBuzz の関数と pytest テストを作る",
        model="test-model",
        workspace_prefix="ab-approval",
        provider=object(),
        install=False,
    )
    assert len(agent_calls) == 2
    b = report["results"]["B"]
    assert b["remediation_skipped_reason"] == "user_approval_required"
    assert len(b["agent_runs"]) == 1
    assert b["metrics"]["fixes"] == 0


def test_ab_evaluation_rejects_existing_workspace(tmp_path):
    settings = _settings(tmp_path)
    existing = tmp_path / "data" / "workspace" / "ab-existing-a-single"
    existing.mkdir(parents=True)
    marker = existing / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    with pytest.raises(AgentEvaluationError):
        run_ab_evaluation(
            settings,
            task="FizzBuzz の関数と pytest テストを作る",
            model="test-model",
            workspace_prefix="ab-existing",
            provider=object(),
            install=False,
        )
    assert marker.read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / "data" / "workspace" / "ab-existing-b-review").exists()


def test_ab_evaluation_webapp_seeds_same_baseline(tmp_path, monkeypatch):
    import services.agent_ab_evaluation as mod

    settings = _settings(tmp_path)
    seen = []
    verify_seen = []

    def fake_agent(settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs):
        seen.append((workspace, prompt))
        return _agent_result()

    def fake_review(workspace, task, requirements, agent_result):
        return _review_payload(decision="approve")

    def fake_verify(workspace, seeded_kind, verify_command, install):
        verify_seen.append((workspace, seeded_kind))
        return {
            "ok": True,
            "kind": "backend_pytest",
            "passed": 3,
            "failed": 0,
            "errors": 0,
            "duration_ms": 10,
            "output": "3 passed",
        }

    monkeypatch.setattr(mod, "_run_agent_once", fake_agent)
    monkeypatch.setattr(mod, "_run_review_once", fake_review)
    monkeypatch.setattr(mod, "_verify_workspace", fake_verify)

    report = run_ab_evaluation(
        settings,
        task="React + FastAPI + SQLiteで筋トレ管理Webアプリを作って",
        model="test-model",
        workspace_prefix="ab-fitness",
        provider=object(),
        install=False,
    )
    a_root = Path(report["results"]["A"]["workspace"])
    b_root = Path(report["results"]["B"]["workspace"])
    assert (a_root / "backend" / "app" / "main.py").is_file()
    assert (b_root / "frontend" / "src" / "App.tsx").is_file()
    assert report["results"]["A"]["seeded"] == report["results"]["B"]["seeded"]
    assert report["results"]["A"]["seeded"]["kind"] == "fitness"
    assert seen[0][0] == a_root / "backend"
    assert seen[1][0] == b_root / "backend"
    assert seen[0][1] == seen[1][1]
    assert "生成済み 筋トレ管理 アプリ" in seen[0][1]
    assert verify_seen == [(a_root, "fitness"), (b_root, "fitness")]
    assert report["conditions"]["same_baseline"] is True


def test_verify_workspace_default_pytest_command(tmp_path, monkeypatch):
    import services.agent_ab_evaluation as mod

    captured = {}

    def fake_run(command, *, cwd, timeout):
        captured["command"] = command
        captured["cwd"] = cwd
        captured["timeout"] = timeout
        return {"command": command, "returncode": 0, "output": "2 passed"}

    monkeypatch.setattr(mod, "_run_command", fake_run)
    result = mod._verify_workspace(tmp_path, None, None, False)
    assert captured["command"] == [
        mod.sys.executable,
        "-m",
        "pytest",
        "-o",
        "addopts=",
        "-q",
    ]
    assert captured["cwd"] == tmp_path
    assert result["passed"] == 2
    assert result["ok"] is True


def test_cli_ab_eval_json(tmp_path, monkeypatch, capsys):
    from ryotaos import coding_cli

    metrics = {
        "test_success_rate": 1.0,
        "tests_passed": 5,
        "tests_failed": 0,
        "bugs_found": 0,
        "security_findings": 0,
        "implementation_time_ms": 100,
        "inference_time_ms": 80,
        "token_usage": {"total": 150},
        "fixes": 0,
    }
    fake_report = {
        "task": "FizzBuzz",
        "model": "test-model",
        "report_file": str(tmp_path / "report.json"),
        "results": {
            "A": {"strategy": "coding_agent_only", "metrics": metrics},
            "B": {"strategy": "coding_agent_multi_agent_review", "metrics": metrics},
        },
        "deltas": {
            "test_success_rate": 0,
            "bugs_found": 0,
            "security_findings": 0,
            "implementation_time_ms": 0,
            "inference_time_ms": 0,
            "token_usage_total": 0,
            "fixes": 0,
        },
        "notes": [],
    }
    captured = {}
    monkeypatch.setattr(
        coding_cli,
        "run_ab_evaluation",
        lambda settings, **kwargs: captured.update(kwargs) or fake_report,
    )
    settings = SimpleNamespace(data_root=tmp_path, ollama_model="test-model")
    args = SimpleNamespace(
        code_command="ab-eval",
        task="FizzBuzz",
        task_file=None,
        model=None,
        workspace="ab-cli",
        max_steps=4,
        max_fixes=2,
        timeout=30.0,
        skip_install=True,
        verify_command=None,
        json=True,
    )
    assert coding_cli.run_coding(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["task"] == "FizzBuzz"
    assert captured["task"] == "FizzBuzz"
    assert captured["model"] == "test-model"
    assert captured["workspace_prefix"] == "ab-cli"
    assert captured["install"] is False
    assert captured["verify_command"] is None

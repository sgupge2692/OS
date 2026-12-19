from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.local_coding_agent import resolve_workspace
from core.tools import ToolContext, build_tool_registry
from services.coding_e2e import CodingE2EError, run_todo_webapp_e2e


def _settings(tmp_path):
    return SimpleNamespace(
        data_root=tmp_path / "data",
        ollama_model="test-model",
    )


def test_e2e_happy_path_uses_dedicated_workspace(tmp_path, monkeypatch):
    import services.coding_e2e as mod

    settings = _settings(tmp_path)
    called = {}

    def fake_prepare_backend(workspace, *, install):
        called["backend"] = workspace / "backend"
        return Path(sys.executable)

    def fake_prepare_frontend(workspace, *, install):
        called["frontend"] = workspace / "frontend"
        return workspace / "frontend"

    def fake_agent(settings, **kwargs):
        called["agent"] = kwargs
        return {"status": "completed", "steps": 3, "fixes": 0}

    def fake_backend_tests(python, backend):
        return {"ok": True, "command": ["pytest"], "returncode": 0, "output": "1 passed"}

    def fake_frontend_tests(frontend):
        return {"ok": True, "command": ["npm", "test"], "returncode": 0, "output": "ok"}

    def fake_local(python, backend):
        return {
            "ok": True,
            "url": "http://127.0.0.1:12345",
            "checks": [{"name": "healthz", "ok": True}],
        }

    monkeypatch.setattr(mod, "_prepare_backend", fake_prepare_backend)
    monkeypatch.setattr(mod, "_prepare_frontend", fake_prepare_frontend)
    monkeypatch.setattr(mod, "_run_agent", fake_agent)
    monkeypatch.setattr(mod, "_run_backend_tests", fake_backend_tests)
    monkeypatch.setattr(mod, "_run_frontend_tests", fake_frontend_tests)
    monkeypatch.setattr(mod, "_run_local_smoke", fake_local)

    report = run_todo_webapp_e2e(
        settings,
        task="TODO管理Webアプリを作って",
        workspace_name="e2e-todo",
        install=False,
    )
    assert report["status"] == "completed"
    workspace = Path(report["workspace"])
    assert workspace == (tmp_path / "data" / "workspace" / "e2e-todo").resolve()
    assert (workspace / "backend" / "app" / "main.py").is_file()
    assert (workspace / "frontend" / "src" / "App.tsx").is_file()
    assert report["requirements"]["goal"]
    assert report["safety"] == {
        "workspace_isolated": True,
        "existing_project_modified": False,
        "commit_push_pr": False,
        "local_bind": "127.0.0.1",
    }
    assert called["agent"]["workspace"] == workspace / "backend"
    assert report["auto_fix"]["enabled"] is True
    assert report["auto_fix"]["max_fixes"] == 3
    assert report["auto_fix"]["status"] == "completed"
    assert report["auto_fix"]["fixes"] == 0
    assert report["auto_fix"]["fixed_count"] == 0
    assert report["auto_fix"]["unfixed_count"] == 0
    assert report["auto_fix"]["workspace_only"] is True
    assert report["auto_fix"]["safety_rules_relaxed"] is False
    assert report["generated"]["screen_plan"]["kind"] == "todo"
    assert report["generated"]["screen_plan"]["pages"]
    assert all(check["ok"] for check in report["checks"])


def test_e2e_never_overwrites_existing_workspace(tmp_path):
    settings = _settings(tmp_path)
    workspace = resolve_workspace(
        settings.data_root / "workspace", "existing", "TODO管理Webアプリを作って"
    )
    marker = workspace / "keep.txt"
    marker.write_text("existing", encoding="utf-8")
    with pytest.raises(CodingE2EError):
        run_todo_webapp_e2e(
            settings,
            task="TODO管理Webアプリを作って",
            workspace_name="existing",
            install=False,
        )
    assert marker.read_text(encoding="utf-8") == "existing"
    assert not (workspace / "backend").exists()


def test_e2e_records_failed_tests_and_skips_local(tmp_path, monkeypatch):
    import services.coding_e2e as mod

    settings = _settings(tmp_path)
    monkeypatch.setattr(mod, "_prepare_backend", lambda ws, *, install: Path(sys.executable))
    monkeypatch.setattr(mod, "_prepare_frontend", lambda ws, *, install: ws / "frontend")
    monkeypatch.setattr(
        mod,
        "_run_agent",
        lambda settings, **kwargs: {"status": "incomplete", "errors": ["max steps"]},
    )
    monkeypatch.setattr(
        mod,
        "_run_backend_tests",
        lambda python, backend: {"ok": False, "returncode": 1, "output": "failed"},
    )
    monkeypatch.setattr(
        mod,
        "_run_frontend_tests",
        lambda frontend: {"ok": True, "skipped": False, "output": "ok"},
    )
    local_called = []
    monkeypatch.setattr(mod, "_run_local_smoke", lambda *a: local_called.append(True))

    report = run_todo_webapp_e2e(
        settings,
        task="TODO管理Webアプリを作って",
        workspace_name="e2e-fail",
        install=False,
    )
    assert report["status"] == "failed"
    assert report["local"]["skipped"] is True
    assert local_called == []
    failed = {check["name"] for check in report["checks"] if not check["ok"]}
    assert {"coding_agent", "backend_tests", "local_start"} <= failed


def test_run_tests_rewrites_python_executable(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    fake_python = tmp_path / "fake-python"
    marker = tmp_path / "marker.txt"
    fake_python.write_text(
        f"#!/bin/sh\necho \"$@\" > {marker}\nexit 0\n", encoding="utf-8"
    )
    fake_python.chmod(0o755)
    registry = build_tool_registry()
    context = ToolContext(workspace=workspace, python_executable=str(fake_python))
    result = registry.execute("run_tests", {"command": "python -m pytest -q"}, context)
    assert result.ok, result.error
    assert "-m pytest -q" in marker.read_text(encoding="utf-8")


def test_cli_e2e_json(tmp_path, monkeypatch, capsys):
    from ryotaos import coding_cli

    fake_report = {
        "status": "completed",
        "workspace": str(tmp_path / "ws"),
        "requirements": {"goal": "TODO"},
        "checks": [{"name": "generate", "ok": True}],
        "agent": {"status": "completed", "steps": 2, "fixes": 0},
        "local": {"url": "http://127.0.0.1:9999", "ok": True},
    }
    captured = {}
    monkeypatch.setattr(
        coding_cli,
        "run_todo_webapp_e2e",
        lambda settings, **kwargs: captured.update(kwargs) or fake_report,
    )
    settings = SimpleNamespace(data_root=tmp_path, ollama_model="test-model")
    args = SimpleNamespace(
        code_command="e2e",
        task=None,
        task_file=None,
        workspace="e2e-todo",
        model=None,
        skip_install=True,
        skip_frontend=True,
        skip_agent=False,
        skip_local=False,
        timeout=30.0,
        json=True,
    )
    assert coding_cli.run_coding(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "completed"
    assert captured["task"] == "TODO管理Webアプリを作って"
    assert captured["install"] is False
    assert captured["run_frontend"] is False


def test_fitness_e2e_happy_path_saves_workflow_review(tmp_path, monkeypatch):
    import services.coding_e2e as mod
    from services.coding_e2e import run_fitness_webapp_e2e

    settings = _settings(tmp_path)
    called = {}

    def fake_prepare_backend(workspace, *, install):
        called["backend"] = workspace / "backend"
        return Path(sys.executable)

    def fake_prepare_frontend(workspace, *, install):
        called["frontend"] = workspace / "frontend"
        return workspace / "frontend"

    def fake_agent(settings, **kwargs):
        called["agent"] = kwargs
        return {"status": "completed", "steps": 2, "fixes": 0, "files_changed": []}

    def fake_backend_tests(python, backend):
        return {"ok": True, "command": ["pytest"], "returncode": 0, "output": "3 passed"}

    def fake_frontend_tests(frontend):
        return {"ok": True, "command": ["npm", "test"], "returncode": 0, "output": "ok"}

    def fake_frontend_build(frontend):
        return {
            "ok": True,
            "command": ["npm", "run", "build"],
            "returncode": 0,
            "output": "built",
        }

    def fake_local(python, backend):
        return {
            "ok": True,
            "url": "http://127.0.0.1:12345",
            "checks": [{"name": "create", "ok": True}],
        }

    def fake_docker(workspace, *, title, timeout):
        called["docker"] = {"title": title, "timeout": timeout}
        return {
            "ok": True,
            "skipped": False,
            "checks": [
                {"name": "docker_healthz", "ok": True},
                {"name": "docker_frontend", "ok": True},
            ],
        }

    monkeypatch.setattr(mod, "_prepare_backend", fake_prepare_backend)
    monkeypatch.setattr(mod, "_prepare_frontend", fake_prepare_frontend)
    monkeypatch.setattr(mod, "_run_agent", fake_agent)
    monkeypatch.setattr(mod, "_run_backend_tests", fake_backend_tests)
    monkeypatch.setattr(mod, "_run_frontend_tests", fake_frontend_tests)
    monkeypatch.setattr(mod, "_run_frontend_build", fake_frontend_build)
    monkeypatch.setattr(mod, "_run_fitness_local_smoke", fake_local)
    monkeypatch.setattr(mod, "_check_docker_compose", fake_docker)

    report = run_fitness_webapp_e2e(
        settings,
        workspace_name="e2e-fitness",
        install=False,
    )
    assert report["status"] == "completed"
    assert report["kind"] == "fitness"
    assert report["generated"]["kind"] == "fitness"
    workspace = Path(report["workspace"])
    assert workspace == (tmp_path / "data" / "workspace" / "e2e-fitness").resolve()
    assert report["design_review"]["decision"]
    assert len(report["design_review"]["opinions"]) == 8
    assert report["code_review"]["decision"] in (
        "not_reviewed",
        "approve_with_comments",
    )
    assert report["code_review"]["design_decision"] == report["design_review"]["decision"]
    stages = report["workflow"]["stages"]
    assert set(stages) == {
        "product_manager",
        "cto",
        "security_engineer",
        "software_engineer",
        "qa_engineer",
        "devops_engineer",
        "ceo",
    }
    assert stages["ceo"]["decision"] == "approve"
    assert stages["qa_engineer"]["status"] == "ok"
    assert stages["devops_engineer"]["status"] == "ok"
    review_file = workspace / "reviews" / "multi_agent_workflow.json"
    assert report["review_file"] == str(review_file)
    saved = json.loads(review_file.read_text(encoding="utf-8"))
    assert saved["task"] == "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"
    assert saved["design_review"]["decision"] == report["design_review"]["decision"]
    assert saved["stages"]["ceo"]["all_checks_passed"] is True
    assert report["safety"] == {
        "workspace_isolated": True,
        "existing_project_modified": False,
        "commit_push_pr": False,
        "local_bind": "127.0.0.1",
    }
    assert called["agent"]["app_label"] == "筋トレ管理"
    assert called["docker"]["title"] == "筋トレ管理"
    assert report["auto_fix"]["enabled"] is True
    assert report["auto_fix"]["max_fixes"] == 3
    assert report["auto_fix"]["status"] == "completed"
    assert report["auto_fix"]["fixes"] == 0
    assert report["auto_fix"]["fixed_count"] == 0
    assert report["auto_fix"]["unfixed_count"] == 0
    assert report["auto_fix"]["workspace_only"] is True
    assert report["auto_fix"]["safety_rules_relaxed"] is False
    plan = report["generated"]["screen_plan"]
    assert plan["kind"] == "fitness"
    assert [page["key"] for page in plan["pages"]] == [
        "record",
        "history",
        "analysis",
    ]
    assert all(check["ok"] for check in report["checks"])


def test_fitness_e2e_failed_tests_skip_local_and_docker(tmp_path, monkeypatch):
    import services.coding_e2e as mod
    from services.coding_e2e import run_fitness_webapp_e2e

    settings = _settings(tmp_path)
    monkeypatch.setattr(mod, "_prepare_backend", lambda ws, *, install: Path(sys.executable))
    monkeypatch.setattr(mod, "_prepare_frontend", lambda ws, *, install: ws / "frontend")
    monkeypatch.setattr(
        mod,
        "_run_agent",
        lambda settings, **kwargs: {"status": "completed", "steps": 1, "fixes": 0},
    )
    monkeypatch.setattr(
        mod,
        "_run_backend_tests",
        lambda python, backend: {"ok": False, "returncode": 1, "output": "failed"},
    )
    monkeypatch.setattr(
        mod,
        "_run_frontend_tests",
        lambda frontend: {"ok": True, "skipped": False, "output": "ok"},
    )
    monkeypatch.setattr(
        mod,
        "_run_frontend_build",
        lambda frontend: {"ok": True, "skipped": False, "output": "built"},
    )
    local_called = []
    docker_called = []
    monkeypatch.setattr(
        mod, "_run_fitness_local_smoke", lambda *a: local_called.append(True)
    )
    monkeypatch.setattr(
        mod,
        "_check_docker_compose",
        lambda *a, **kwargs: docker_called.append(True),
    )

    report = run_fitness_webapp_e2e(
        settings,
        workspace_name="e2e-fitness-fail",
        install=False,
    )
    assert report["status"] == "failed"
    assert report["local"]["skipped"] is True
    assert report["docker"]["skipped"] is True
    assert local_called == []
    assert docker_called == []
    failed = {check["name"] for check in report["checks"] if not check["ok"]}
    assert {"backend_tests", "local_start", "docker_compose"} <= failed
    assert Path(report["review_file"]).is_file()
    assert report["workflow"]["stages"]["ceo"]["decision"] == "blocked"


def test_cli_e2e_dispatches_fitness_task(tmp_path, monkeypatch, capsys):
    from ryotaos import coding_cli

    fake_report = {
        "status": "completed",
        "workspace": str(tmp_path / "ws"),
        "requirements": {"goal": "筋トレ管理"},
        "checks": [{"name": "generate", "ok": True}],
        "agent": None,
        "local": {"url": "http://127.0.0.1:9999", "ok": True},
        "review_file": str(tmp_path / "ws" / "reviews" / "multi_agent_workflow.json"),
    }
    captured = {}
    monkeypatch.setattr(
        coding_cli,
        "run_fitness_webapp_e2e",
        lambda settings, **kwargs: captured.update(kwargs) or fake_report,
    )
    settings = SimpleNamespace(data_root=tmp_path, ollama_model="test-model")
    args = SimpleNamespace(
        code_command="e2e",
        task="React + FastAPI + SQLiteで筋トレ管理Webアプリを作って",
        task_file=None,
        workspace="coding-e2e-todo",
        model=None,
        skip_install=True,
        skip_frontend=False,
        skip_agent=True,
        skip_local=False,
        skip_docker=False,
        timeout=30.0,
        json=True,
    )
    assert coding_cli.run_coding(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "completed"
    assert captured["task"] == "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"
    assert captured["workspace_name"] == "coding-e2e-fitness"
    assert captured["run_agent"] is False
    assert captured["run_docker"] is True


def test_auto_fix_summary_counts_detection_retest_and_outcomes():
    from services.coding_e2e import _auto_fix_summary

    agent = {
        "status": "completed",
        "fixes": 1,
        "duplicate_calls": 1,
        "files_changed": ["app.py"],
        "tests": [
            {"outcome": "failed", "returncode": 1, "ok": False},
            {"outcome": "passed", "returncode": 0, "ok": True},
        ],
        "tool_calls": [
            {
                "tool": "run_tests",
                "ok": True,
                "output": {"returncode": 1, "output": "AssertionError: boom"},
            },
            {
                "tool": "run_tests",
                "ok": True,
                "output": {"returncode": 0, "output": "1 passed"},
            },
        ],
    }
    summary = _auto_fix_summary(agent, enabled=True)
    assert summary["max_fixes"] == 3
    assert summary["failure_detected"] is True
    assert summary["error_retrieved"] is True
    assert summary["fix_applied"] is True
    assert summary["retest_count"] == 1
    assert summary["fixed_count"] == 1
    assert summary["unfixed_count"] == 0
    assert summary["duplicate_calls_prevented"] == 1

    unfixed = _auto_fix_summary(
        {
            "status": "incomplete",
            "fixes": 3,
            "tests": [
                {"outcome": "failed", "returncode": 1, "ok": False},
                {"outcome": "failed", "returncode": 1, "ok": False},
            ],
            "tool_calls": [],
            "files_changed": [],
        },
        enabled=True,
    )
    assert unfixed["failure_detected"] is True
    assert unfixed["fixed_count"] == 0
    assert unfixed["unfixed_count"] == 1
    assert unfixed["retest_count"] == 1

    skipped = _auto_fix_summary(None, enabled=False)
    assert skipped["max_fixes"] == 0
    assert skipped["fixed_count"] == 0

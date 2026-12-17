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

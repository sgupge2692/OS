from __future__ import annotations

import json

import pytest

from core.config import Settings
from services.gui_builder import GuiBuilderError, latest_builder_report, run_gui_builder


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_gui_builder_generates_dedicated_workspace_and_report(tmp_path):
    cfg = settings(tmp_path)
    result = run_gui_builder(
        cfg,
        spec="TODO管理アプリを作って",
        title="GUI TODO",
        workspace_name="gui-builder-test",
    )

    workspace = cfg.data_root / "workspace" / "gui-builder-test"
    assert workspace.is_dir()
    assert result["status"] == "completed"
    assert result["workspace"] == str(workspace)
    assert result["kind"] == "todo"
    assert "backend/app/main.py" in result["files"]
    assert result["screen_plan"]["pages"][0]["title"] == "タスク管理"
    assert result["tests"]["status"] == "not_run"
    assert result["auto_fix"]["enabled"] is False
    assert result["startup"]["status"] == "not_started"
    assert result["safety"]["workspace_isolated"] is True
    assert result["safety"]["commit_push_pr"] is False
    assert (workspace / "backend" / "app" / "main.py").exists()
    report_file = cfg.data_root / "builder" / "gui-builder-test-builder-report.json"
    assert report_file.exists()
    saved = json.loads(report_file.read_text(encoding="utf-8"))
    assert saved["workspace_name"] == "gui-builder-test"

    latest = latest_builder_report(cfg)
    assert latest is not None
    assert latest["workspace_name"] == "gui-builder-test"
    assert latest["report_file"] == str(report_file)


def test_gui_builder_validates_and_never_overwrites_existing_workspace(tmp_path):
    cfg = settings(tmp_path)
    with pytest.raises(GuiBuilderError, match="アプリ要件"):
        run_gui_builder(cfg, spec="  ")
    with pytest.raises(GuiBuilderError, match="TODO"):
        run_gui_builder(cfg, spec="計算機アプリを作って")
    with pytest.raises(GuiBuilderError, match="2000"):
        run_gui_builder(cfg, spec="TODO" + "あ" * 2000)

    workspace = cfg.data_root / "workspace" / "occupied"
    workspace.mkdir(parents=True)
    marker = workspace / "keep.txt"
    marker.write_text("keep\n", encoding="utf-8")
    with pytest.raises(GuiBuilderError, match="既存ワークスペース"):
        run_gui_builder(cfg, spec="TODO管理アプリを作って", workspace_name="occupied")
    assert marker.read_text(encoding="utf-8") == "keep\n"


def test_gui_builder_slugifies_names_and_auto_generates_unique_workspaces(tmp_path):
    cfg = settings(tmp_path)
    first = run_gui_builder(
        cfg, spec="TODO管理アプリを作って", workspace_name="../escape"
    )
    assert first["workspace_name"] == "escape"
    assert (
        cfg.data_root / "workspace" / "escape"
    ).resolve().parent == (cfg.data_root / "workspace").resolve()

    auto_one = run_gui_builder(cfg, spec="TODO管理アプリを作って")
    auto_two = run_gui_builder(cfg, spec="TODO管理アプリを作って")
    assert auto_one["workspace_name"].startswith("gui-builder-")
    assert auto_two["workspace_name"].startswith("gui-builder-")
    assert auto_one["workspace_name"] != auto_two["workspace_name"]

from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.web_app_generator import (
    WebAppError,
    generate_web_app,
)


def test_generates_todo_app(tmp_path):
    workspace = tmp_path / "todo-app"
    result = generate_web_app(
        workspace,
        "TODO管理アプリ。タスクを追加・完了・削除できる。",
        title="My TODO",
    )
    assert result.kind == "todo"
    assert "backend/app/main.py" in result.files
    assert "frontend/src/App.tsx" in result.files
    assert "compose.yaml" in result.files
    assert (workspace / "backend" / "tests" / "test_api.py").exists()
    assert "My TODO" in (workspace / "README.md").read_text(encoding="utf-8")
    assert "My TODO" in (workspace / "frontend" / "src" / "App.tsx").read_text(
        encoding="utf-8"
    )
    assert "My TODO API" in (workspace / "backend" / "app" / "main.py").read_text(
        encoding="utf-8"
    )


def test_templates_support_e2e_checks(tmp_path):
    workspace = tmp_path / "todo-app"
    generate_web_app(workspace, "TODO", title="E2E TODO")
    assert "/healthz" in (workspace / "backend" / "app" / "main.py").read_text(
        encoding="utf-8"
    )
    assert "/healthz" in (workspace / "backend" / "tests" / "test_api.py").read_text(
        encoding="utf-8"
    )
    assert (workspace / "frontend" / "Dockerfile").exists()
    assert "node_modules/" in (workspace / "frontend" / ".dockerignore").read_text(
        encoding="utf-8"
    )
    assert ".venv/" in (workspace / "backend" / ".dockerignore").read_text(
        encoding="utf-8"
    )
    package = (workspace / "frontend" / "package.json").read_text(encoding="utf-8")
    assert '"test": "vitest run"' in package
    assert '"vitest"' in package
    assert (workspace / "frontend" / "src" / "filter.test.ts").exists()
    compose = (workspace / "compose.yaml").read_text(encoding="utf-8")
    assert '"127.0.0.1:8000:8000"' in compose
    assert '"127.0.0.1:5173:5173"' in compose
    assert "0.0.0.0" not in compose


def test_generated_files_have_no_secret_placeholders(tmp_path):
    workspace = tmp_path / "todo-app"
    generate_web_app(workspace, "タスク管理", title="TODO")
    for path in workspace.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "__TITLE__" not in text
            assert "__SLUG__" not in text
            assert "__DESCRIPTION__" not in text
            assert "password" not in text.lower()


def test_sanitizes_title_for_embedded_code(tmp_path):
    workspace = tmp_path / "todo-app"
    result = generate_web_app(
        workspace,
        "TODO",
        title='My "TODO" <script>{x}</script>\\',
    )
    assert result.title == "My TODO scriptx/script"
    content = (workspace / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "<script>" not in content
    assert "{x}" not in content
    main = (workspace / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert 'My TODO scriptx/script API' in main


@pytest.mark.parametrize("title", ["", "   ", '""', "''"])
def test_rejects_empty_title(tmp_path, title):
    with pytest.raises(WebAppError):
        generate_web_app(tmp_path / "todo-app", "TODO", title=title)


def test_title_normalizes_newlines_and_control_chars(tmp_path):
    workspace = tmp_path / "todo-app"
    result = generate_web_app(
        workspace, "TODO", title="My\nTODO\t\r\x00App"
    )
    assert result.title == "My TODO App"
    assert "My\nTODO" not in (workspace / "README.md").read_text(encoding="utf-8")


def test_title_keeps_japanese_and_unicode(tmp_path):
    workspace = tmp_path / "todo-app"
    result = generate_web_app(workspace, "TODO", title="日本語 TODO 🚀 café")
    assert result.title == "日本語 TODO 🚀 café"
    assert "日本語 TODO 🚀 café" in (
        workspace / "frontend" / "src" / "App.tsx"
    ).read_text(encoding="utf-8")


def test_title_is_truncated_to_80_chars(tmp_path):
    workspace = tmp_path / "todo-app"
    result = generate_web_app(workspace, "TODO", title="A" * 200)
    assert result.title == "A" * 80


def test_title_and_spec_placeholders_are_not_rescanned(tmp_path):
    workspace = tmp_path / "todo-app"
    result = generate_web_app(
        workspace, "TODO __TITLE__ __SLUG__ 管理", title="__SLUG__"
    )
    assert result.title == "__SLUG__"
    assert "__SLUG__" in (workspace / "frontend" / "src" / "App.tsx").read_text(
        encoding="utf-8"
    )
    readme = (workspace / "README.md").read_text(encoding="utf-8")
    assert "TODO __TITLE__ __SLUG__ 管理" in readme


def test_path_traversal_title_stays_inside_workspace(tmp_path):
    workspace = tmp_path / "todo-app"
    result = generate_web_app(workspace, "TODO", title="../../etc/passwd")
    root = workspace.resolve()
    for name in result.files:
        target = (workspace / name).resolve()
        assert target.is_relative_to(root)
    written = sorted(
        str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()
    )
    assert written == sorted(result.files)
    assert not (tmp_path / "etc").exists()


def test_same_name_project_requires_force(tmp_path):
    workspace = tmp_path / "todo-app"
    generate_web_app(workspace, "TODO", title="First")
    with pytest.raises(WebAppError):
        generate_web_app(workspace, "TODO", title="Second")
    assert "First" in (workspace / "README.md").read_text(encoding="utf-8")
    result = generate_web_app(workspace, "TODO", title="Second", force=True)
    assert len(result.files) == len(set(result.files))
    assert "Second" in (workspace / "README.md").read_text(encoding="utf-8")


def test_only_template_files_are_written(tmp_path):
    from services.web_app_generator import TEMPLATES

    workspace = tmp_path / "todo-app"
    result = generate_web_app(workspace, "TODO")
    assert result.files == sorted(TEMPLATES)
    root = workspace.resolve()
    written = sorted(
        str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()
    )
    assert written == result.files


def test_rejects_non_todo_spec(tmp_path):
    with pytest.raises(WebAppError):
        generate_web_app(tmp_path / "x", "ブログを作る")


def test_rejects_empty_spec(tmp_path):
    with pytest.raises(WebAppError):
        generate_web_app(tmp_path / "x", "  ")


def test_existing_files_require_force(tmp_path):
    workspace = tmp_path / "todo-app"
    workspace.mkdir()
    (workspace / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(WebAppError):
        generate_web_app(workspace, "TODO")
    result = generate_web_app(workspace, "TODO", force=True)
    assert result.files
    assert (workspace / "keep.txt").exists()


def test_webapp_cli_wiring(tmp_path, monkeypatch, capsys):
    from ryotaos import coding_cli

    captured = {}

    def fake_generate(workspace, spec, **kwargs):
        captured["workspace"] = workspace
        captured["spec"] = spec
        return SimpleNamespace(
            kind="todo",
            title="TODO",
            workspace=str(workspace),
            files=["README.md"],
            to_dict=lambda: {"kind": "todo"},
        )

    monkeypatch.setattr(coding_cli, "generate_web_app", fake_generate)
    monkeypatch.setattr(
        coding_cli, "resolve_workspace", lambda base, name, task: tmp_path / "ws"
    )
    settings = SimpleNamespace(data_root=tmp_path)
    args = SimpleNamespace(
        code_command="webapp",
        spec="TODO アプリ",
        workspace=None,
        title="TODO",
        force=False,
        json=False,
    )
    assert coding_cli.run_coding(args, settings) == 0
    assert captured["spec"] == "TODO アプリ"
    assert "生成しました" in capsys.readouterr().out


def test_generator_does_not_write_outside_workspace(tmp_path):
    workspace = tmp_path / "todo-app"
    result = generate_web_app(workspace, "TODO")
    root = workspace.resolve()
    assert root.is_relative_to(tmp_path.resolve())
    for name in result.files:
        assert (workspace / name).resolve().is_relative_to(root)


def test_cli_rejects_workspace_traversal(tmp_path, capsys):
    from ryotaos import coding_cli

    settings = SimpleNamespace(data_root=tmp_path)
    args = SimpleNamespace(
        code_command="webapp",
        spec="TODO アプリ",
        workspace="../escape",
        title="TODO",
        force=False,
        json=False,
    )
    assert coding_cli.run_coding(args, settings) == 2
    assert "エラー" in capsys.readouterr().err
    assert not (tmp_path / "escape").exists()


def test_generates_fitness_app(tmp_path):
    from services.web_app_generator import FITNESS_TEMPLATES, detect_web_app_kind

    spec = "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"
    assert detect_web_app_kind(spec) == "fitness"
    workspace = tmp_path / "fitness-app"
    result = generate_web_app(workspace, spec)
    assert result.kind == "fitness"
    assert result.title == "筋トレ管理"
    assert result.files == sorted(FITNESS_TEMPLATES)
    assert "backend/app/main.py" in result.files
    assert "frontend/src/App.tsx" in result.files
    assert "compose.yaml" in result.files
    assert (workspace / "backend" / "tests" / "test_api.py").exists()
    main = (workspace / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert '"/api/workouts"' in main
    assert "Workout" in main
    readme = (workspace / "README.md").read_text(encoding="utf-8")
    assert "筋トレ管理" in readme
    assert "FITNESS_DB_PATH" in readme
    compose = (workspace / "compose.yaml").read_text(encoding="utf-8")
    assert "FITNESS_DB_PATH" in compose
    assert '"127.0.0.1:8000:8000"' in compose
    assert '"127.0.0.1:5173:5173"' in compose
    written = sorted(
        str(path.relative_to(workspace.resolve()))
        for path in workspace.rglob("*")
        if path.is_file()
    )
    assert written == sorted(result.files)


def test_fitness_templates_have_no_secret_placeholders(tmp_path):
    workspace = tmp_path / "fitness-app"
    generate_web_app(
        workspace,
        "筋トレ管理Webアプリを作って",
        title="My Fitness",
    )
    for path in workspace.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "__TITLE__" not in text
            assert "__SLUG__" not in text
            assert "__DESCRIPTION__" not in text
            assert "password" not in text.lower()


def test_fitness_app_has_pages_validation_chart_and_tests(tmp_path):
    workspace = tmp_path / "fitness-app"
    generate_web_app(
        workspace,
        "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って",
        title="Fitness Pro",
    )
    app = (workspace / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    for token in (
        "記録",
        "履歴",
        "分析",
        "page-nav",
        "validateInput",
        "validation-errors",
        'type="number"',
        "required",
        "totalVolume",
        "ProgressChart",
        "buildProgressPoints",
        "exerciseNames",
        "maxWeight",
        "filteredWorkouts",
    ):
        assert token in app, token
    for relative in (
        "frontend/src/ProgressChart.tsx",
        "frontend/src/analytics.ts",
        "frontend/src/analytics.test.ts",
    ):
        assert (workspace / relative).is_file()
    chart = (workspace / "frontend" / "src" / "ProgressChart.tsx").read_text(
        encoding="utf-8"
    )
    assert "polyline" in chart
    assert "aria-label" in chart
    analytics_test = (
        workspace / "frontend" / "src" / "analytics.test.ts"
    ).read_text(encoding="utf-8")
    assert "buildProgressPoints" in analytics_test
    assert "progressForExercise" in analytics_test


def test_fitness_app_has_progress_api_and_local_startup_guide(tmp_path):
    workspace = tmp_path / "fitness-app"
    generate_web_app(
        workspace,
        "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って",
    )
    main = (workspace / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert '"/api/workouts/progress"' in main
    assert "GROUP BY exercise, performed_on" in main
    assert "MAX(weight_kg)" in main
    tests = (workspace / "backend" / "tests" / "test_api.py").read_text(
        encoding="utf-8"
    )
    assert "test_progress_summary" in tests
    assert "/api/workouts/progress" in tests
    spec = (
        "React + FastAPI + SQLiteで筋トレ管理Webアプリ。"
        "種目登録、セット・重量・回数記録、トレーニング履歴、成長グラフ"
    )
    result = generate_web_app(tmp_path / "screen-plan-app", spec)
    plan = result.to_dict()["screen_plan"]
    assert plan["kind"] == "fitness"
    assert plan["source"] == "requirements-keywords"
    assert [page["key"] for page in plan["pages"]] == ["record", "history", "analysis"]
    assert plan["matched_requirements"] == [
        "種目登録",
        "セット・重量・回数記録",
        "トレーニング履歴",
        "成長グラフ",
        "SQLite保存",
    ]
    assert "error-auto-fix" in plan["features"]
    readme = (workspace / "README.md").read_text(encoding="utf-8")
    for token in (
        "複数ページ",
        "フォームバリデーション",
        "成長グラフ",
        "/api/workouts/progress",
        "ローカル起動確認",
        "docker compose up --build",
        "自動修正",
        "要件から生成した画面構成",
        "根拠:",
    ):
        assert token in readme, token
    compose = (workspace / "compose.yaml").read_text(encoding="utf-8")
    assert "FITNESS_DB_PATH" in compose
    assert "0.0.0.0" not in compose

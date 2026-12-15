import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from agents.coding_agent import (
    CodingError,
    agent_status,
    apply_plan,
    build_plan,
    detect_test_command,
    propose_branch,
    slugify_task,
    validate_patch,
)
from core.config import Settings
from ryotaos.cli import main


def git(repo: Path, *args: str):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)


def init_repo(tmp_path: Path, *, exit_code: int = 0) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert git(repo, "init", "-q", "-b", "main").returncode == 0
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "hello.txt").write_text("hello\n", encoding="utf-8")
    (repo / "check.py").write_text(f"import sys\nsys.exit({exit_code})\n", encoding="utf-8")
    git(repo, "add", "hello.txt", "check.py")
    assert git(repo, "commit", "-qm", "init").returncode == 0
    return repo


def make_patch(tmp_path: Path, repo: Path, new_text: str = "hello world\n") -> Path:
    (repo / "hello.txt").write_text(new_text, encoding="utf-8")
    diff = git(repo, "diff").stdout
    assert git(repo, "checkout", "--", "hello.txt").returncode == 0
    patch = tmp_path / "fix.diff"
    patch.write_text(diff, encoding="utf-8")
    return patch


def test_plan_is_read_only_and_ready(tmp_path):
    repo = init_repo(tmp_path)
    patch = make_patch(tmp_path, repo)
    test_command = shlex.join([sys.executable, "check.py"])

    plan = build_plan(repo, task="hello を更新", patch_path=patch, test_command=test_command)
    assert plan.ready is True
    assert plan.state.clean is True
    assert plan.state.base_exists is True
    assert plan.branch == "feature/hello"
    assert plan.patch is not None
    assert plan.patch.valid is True
    assert plan.patch.files == ["hello.txt"]
    assert (plan.patch.additions, plan.patch.deletions) == (1, 1)
    assert plan.test_command == [sys.executable, "check.py"]
    assert plan.steps[0].automatic is True
    assert any(step.automatic is False for step in plan.steps)
    assert "gh pr create --fill" in plan.next_commands

    assert (repo / "hello.txt").read_text(encoding="utf-8") == "hello\n"
    assert git(repo, "branch", "--show-current").stdout.strip() == "main"
    assert git(repo, "status", "--porcelain").stdout.strip() == ""


def test_plan_dirty_and_missing_patch(tmp_path):
    repo = init_repo(tmp_path)
    (repo / "untracked.txt").write_text("dirty", encoding="utf-8")

    plan = build_plan(repo, task="修正")
    assert plan.ready is False
    assert plan.patch is None
    assert any("worktree" in warning for warning in plan.warnings)
    assert any("パッチ未指定" in warning for warning in plan.warnings)

    with pytest.raises(CodingError, match="apply できません"):
        apply_plan(plan)


def test_plan_invalid_patch(tmp_path):
    repo = init_repo(tmp_path)
    bad = tmp_path / "bad.diff"
    bad.write_text("not a diff\n", encoding="utf-8")

    info = validate_patch(repo, bad)
    assert info.valid is False
    assert info.errors

    plan = build_plan(repo, task="修正", patch_path=bad, test_command="true")
    assert plan.ready is False
    assert plan.patch is not None and plan.patch.valid is False
    with pytest.raises(CodingError, match="apply できません"):
        apply_plan(plan)


def test_plan_missing_base_and_existing_branch(tmp_path):
    repo = init_repo(tmp_path)
    patch = make_patch(tmp_path, repo)

    plan = build_plan(repo, task="hello", patch_path=patch, base="nope", test_command="true")
    assert plan.state.base_exists is False
    assert plan.ready is False
    assert any("base" in warning for warning in plan.warnings)

    assert git(repo, "branch", "feature/hello").returncode == 0
    plan = build_plan(repo, task="hello", patch_path=patch, test_command="true")
    assert plan.ready is False
    assert any("既に存在" in warning for warning in plan.warnings)


def test_apply_success_does_not_commit(tmp_path):
    repo = init_repo(tmp_path)
    patch = make_patch(tmp_path, repo)
    before = git(repo, "rev-parse", "HEAD").stdout.strip()

    plan = build_plan(
        repo,
        task="hello を更新",
        patch_path=patch,
        test_command=shlex.join([sys.executable, "check.py"]),
    )
    result = apply_plan(plan)
    assert result["status"] == "applied"
    assert result["branch"] == "feature/hello"
    assert result["tests"]["returncode"] == 0
    assert result["changes"] == [" M hello.txt"]
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "hello world\n"
    assert git(repo, "branch", "--show-current").stdout.strip() == "feature/hello"
    assert git(repo, "rev-parse", "HEAD").stdout.strip() == before


def test_apply_tests_failed_keeps_changes(tmp_path):
    repo = init_repo(tmp_path, exit_code=1)
    patch = make_patch(tmp_path, repo)
    plan = build_plan(
        repo,
        task="hello を更新",
        patch_path=patch,
        test_command=shlex.join([sys.executable, "check.py"]),
    )
    result = apply_plan(plan)
    assert result["status"] == "tests_failed"
    assert result["tests"]["returncode"] == 1
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "hello world\n"
    assert git(repo, "rev-parse", "HEAD").stdout.strip() == git(repo, "rev-parse", "main").stdout.strip()


def test_apply_refuses_dirty_and_missing_patch_file(tmp_path):
    repo = init_repo(tmp_path)
    patch = make_patch(tmp_path, repo)
    plan = build_plan(repo, task="hello", patch_path=patch, test_command="true")

    (repo / "untracked.txt").write_text("dirty", encoding="utf-8")
    with pytest.raises(CodingError, match="worktree"):
        apply_plan(plan)
    (repo / "untracked.txt").unlink()

    patch.unlink()
    with pytest.raises(CodingError, match="パッチ適用に失敗"):
        apply_plan(plan)
    assert git(repo, "branch", "--show-current").stdout.strip() == "feature/hello"


def test_issue_plan_and_fetch_error(tmp_path, monkeypatch):
    repo = init_repo(tmp_path)
    patch = make_patch(tmp_path, repo)

    def fake_fetch(repo_path: Path, number: int) -> dict:
        assert repo_path == repo
        assert number == 64
        return {
            "number": 64,
            "title": "Fix bug",
            "body": "Details",
            "url": "https://example.com/64",
            "labels": ["bug"],
        }

    monkeypatch.setattr("agents.coding_agent.fetch_issue", fake_fetch)
    plan = build_plan(repo, issue_number=64, patch_path=patch, test_command="true")
    assert plan.source == "issue #64"
    assert plan.task == "Fix bug\n\nDetails"
    assert plan.branch == "feature/64-fix-bug"
    assert plan.issue["labels"] == ["bug"]


def test_issue_fetch_requires_gh(tmp_path, monkeypatch):
    repo = init_repo(tmp_path)
    monkeypatch.setattr("agents.coding_agent.shutil.which", lambda name: None)
    with pytest.raises(CodingError, match="gh"):
        build_plan(repo, issue_number=64)


def test_task_and_slug_helpers(tmp_path):
    repo = init_repo(tmp_path)
    patch = make_patch(tmp_path, repo)
    task_file = tmp_path / "task.md"
    task_file.write_text("タスク本文\n", encoding="utf-8")

    plan = build_plan(repo, task_file=str(task_file), patch_path=patch, test_command="true")
    assert plan.task == "タスク本文"
    assert plan.branch.startswith("feature/task-")

    assert slugify_task("Hello World") == "hello-world"
    assert propose_branch("日本語", issue_number=64).startswith("feature/64-task-")
    assert detect_test_command(repo) == []
    (repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    assert detect_test_command(repo) == ["python", "-m", "pytest", "-q"]
    assert detect_test_command(repo, "true") == ["true"]
    with pytest.raises(CodingError, match="同時"):
        build_plan(repo, task="a", task_file=str(task_file), patch_path=patch)
    with pytest.raises(CodingError, match="いずれか"):
        build_plan(repo, patch_path=patch)


def test_agent_status(tmp_path):
    repo = init_repo(tmp_path)
    state = agent_status(repo)
    assert state["clean"] is True
    assert state["branch"] == "main"
    assert state["base_exists"] is True


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_coding_cli_plan_and_apply(tmp_path, capsys):
    repo = init_repo(tmp_path)
    patch = make_patch(tmp_path, repo)
    cfg = settings(tmp_path)
    test_command = shlex.join([sys.executable, "check.py"])

    assert main(["code", "status", "--repo", str(repo), "--json"], settings=cfg) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["clean"] is True

    assert (
        main(
            [
                "code",
                "plan",
                "--repo",
                str(repo),
                "--task",
                "hello を更新",
                "--patch",
                str(patch),
                "--test",
                test_command,
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    plan = json.loads(capsys.readouterr().out)
    assert plan["ready"] is True
    assert plan["branch"] == "feature/hello"
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "hello\n"

    assert (
        main(
            [
                "code",
                "apply",
                "--repo",
                str(repo),
                "--task",
                "hello を更新",
                "--patch",
                str(patch),
                "--test",
                test_command,
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "applied"
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "hello world\n"

    assert main(["code", "plan", "--repo", str(repo), "--task", "修正"], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "Ready: no" in out
    assert "パッチ未指定" in out


def test_coding_cli_tests_failed_and_errors(tmp_path, capsys):
    repo = init_repo(tmp_path, exit_code=1)
    patch = make_patch(tmp_path, repo)
    cfg = settings(tmp_path)
    test_command = shlex.join([sys.executable, "check.py"])

    assert (
        main(
            [
                "code",
                "apply",
                "--repo",
                str(repo),
                "--task",
                "hello を更新",
                "--patch",
                str(patch),
                "--test",
                test_command,
            ],
            settings=cfg,
        )
        == 2
    )
    assert "テストが失敗" in capsys.readouterr().out

    assert main(["code", "status", "--repo", str(tmp_path / "missing")], settings=cfg) == 2
    assert "見つかりません" in capsys.readouterr().err

    assert main(["code", "plan", "--repo", str(repo)], settings=cfg) == 2
    assert "いずれか" in capsys.readouterr().err


@pytest.mark.parametrize("target", [".git/config", "../outside.txt"])
def test_validate_patch_rejects_unsafe_paths(tmp_path, target):
    repo = init_repo(tmp_path)
    patch = tmp_path / "unsafe.diff"
    patch.write_text(
        f"diff --git a/{target} b/{target}\n"
        f"--- a/{target}\n"
        f"+++ b/{target}\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n",
        encoding="utf-8",
    )

    info = validate_patch(repo, patch)

    assert info.valid is False
    assert target in info.files
    assert any("安全でないパス" in error for error in info.errors)

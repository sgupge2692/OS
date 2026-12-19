from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from agents.agent_company import DESIGN_ROLE_KEYS, build_design_review
from agents.coding_agent import build_plan
from core.config import Settings
from ryotaos.cli import main

FITNESS_APP = "ReactとFastAPIで筋トレ管理Webアプリを作って"
RISKY_FITNESS_APP = (
    "ReactとFastAPIで筋トレ管理Webアプリを作って。認証機能を追加し、本番公開する"
)


def _git(repo: Path, *args: str):
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-q", "-b", "main").returncode == 0
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "hello.txt").write_text("hello\n", encoding="utf-8")
    (repo / "check.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    _git(repo, "add", "hello.txt", "check.py")
    assert _git(repo, "commit", "-qm", "init").returncode == 0
    return repo


def _make_patch(tmp_path: Path, repo: Path) -> Path:
    (repo / "hello.txt").write_text("hello fitness\n", encoding="utf-8")
    diff = _git(repo, "diff").stdout
    assert _git(repo, "checkout", "--", "hello.txt").returncode == 0
    patch = tmp_path / "fitness.diff"
    patch.write_text(diff, encoding="utf-8")
    return patch


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_fitness_web_app_design_review_e2e():
    result = build_design_review(FITNESS_APP)
    data = result.to_dict()

    assert data["roles"] == list(DESIGN_ROLE_KEYS)
    assert [opinion["role"] for opinion in data["opinions"]] == list(DESIGN_ROLE_KEYS)
    opinions = {opinion["role"]: opinion for opinion in data["opinions"]}

    for role_key in DESIGN_ROLE_KEYS:
        opinion = opinions[role_key]
        assert opinion["rationale"]
        assert isinstance(opinion["concerns"], list)
        assert opinion["alternatives"]
        assert opinion["focus"]
        assert opinion["opinion"]["role"] == role_key

    assert data["requirements"]["goal"] == FITNESS_APP
    assert data["requirements"]["tasks"]
    assert "目的" in opinions["product_manager"]["rationale"]
    assert opinions["cto"]["rationale"]
    assert "実装タスク" in opinions["software_engineer"]["rationale"]
    assert "テストコマンド" in opinions["qa_engineer"]["rationale"]
    assert "認証=" in opinions["security_engineer"]["rationale"]
    assert "CI / Docker" in opinions["devops_engineer"]["rationale"]
    assert "UI" in opinions["ui_ux_designer"]["rationale"]
    assert "8 役職" in opinions["ceo"]["rationale"]
    assert any("テスト" in concern for concern in opinions["qa_engineer"]["concerns"])
    assert any("モバイル" in concern for concern in opinions["ui_ux_designer"]["concerns"])

    assert data["verification"]["independent_verification"] is False
    assert data["disagreements"]
    topics = {item["topic"] for item in data["disagreements"]}
    assert "推奨判断" in topics
    recommendation_disagreement = next(
        item for item in data["disagreements"] if item["topic"] == "推奨判断"
    )
    assert len(recommendation_disagreement["positions"]) >= 2
    assert recommendation_disagreement["summary"]
    assert "承認" in recommendation_disagreement["summary"]
    assert data["coding_context"]["disagreements"] == data["disagreements"]
    assert data["coding_context"]["goal"] == FITNESS_APP


def test_fitness_web_app_coding_agent_builds_plan_from_design(tmp_path):
    repo = _init_repo(tmp_path)
    patch = _make_patch(tmp_path, repo)
    plan = build_plan(
        repo,
        task=FITNESS_APP,
        patch_path=patch,
        test_command=f'"{sys.executable}" check.py',
        include_design=True,
    )

    assert plan.dry_run is True
    assert plan.design is not None
    assert [item["role"] for item in plan.design["opinions"]] == list(DESIGN_ROLE_KEYS)
    assert plan.design["disagreements"]
    assert plan.branch.startswith("feature/")
    assert plan.steps
    assert plan.next_commands
    assert plan.state.clean is True
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "hello\n"


def test_risky_fitness_app_requires_approval_and_is_not_executed(tmp_path, capsys):
    design = build_design_review(RISKY_FITNESS_APP)
    assert design.requires_user_approval is True
    assert design.decision == "needs_user_approval"
    assert design.coding_context["required_approvals"]

    repo = _init_repo(tmp_path)
    patch = _make_patch(tmp_path, repo)
    plan = build_plan(
        repo,
        task=RISKY_FITNESS_APP,
        patch_path=patch,
        test_command=f'"{sys.executable}" check.py',
        include_design=True,
    )
    assert plan.design is not None
    assert plan.design["requires_user_approval"] is True
    assert plan.ready is False
    assert any("設計レビュー" in warning for warning in plan.warnings)
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""

    rc = main(
        ["code", "design", "--task", RISKY_FITNESS_APP, "--json"],
        settings=_settings(tmp_path),
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["requires_user_approval"] is True
    assert payload["decision"] == "needs_user_approval"
    assert payload["coding_context"]["required_approvals"]

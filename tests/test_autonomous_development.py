from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config import Settings
from services.autonomous_development import (
    ApprovalRequiredError,
    AutonomousDevelopmentError,
    approve_delivery_request,
    execute_high_risk_delivery,
    run_autonomous_development,
)


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return (completed.stdout or "").strip()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")
    return repo


def _settings(tmp_path: Path, repo: Path):
    return Settings(
        repo_root=repo,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
        ollama_model="test-model",
    )


def _fake_agent(settings, *, workspace, task, **kwargs):
    Path(workspace, "fizzbuzz.py").write_text(
        "def fizzbuzz(n):\n"
        "    if n % 15 == 0:\n"
        "        return 'FizzBuzz'\n"
        "    if n % 3 == 0:\n"
        "        return 'Fizz'\n"
        "    if n % 5 == 0:\n"
        "        return 'Buzz'\n"
        "    return str(n)\n",
        encoding="utf-8",
    )
    Path(workspace, "test_fizzbuzz.py").write_text(
        "from fizzbuzz import fizzbuzz\n\n"
        "def test_fizzbuzz():\n"
        "    assert fizzbuzz(1) == '1'\n"
        "    assert fizzbuzz(3) == 'Fizz'\n"
        "    assert fizzbuzz(5) == 'Buzz'\n"
        "    assert fizzbuzz(15) == 'FizzBuzz'\n",
        encoding="utf-8",
    )
    return {
        "status": "completed",
        "summary": "FizzBuzz implemented",
        "workspace": str(workspace),
        "model": "test-model",
        "steps": 2,
        "tool_calls": [],
        "files_changed": ["fizzbuzz.py", "test_fizzbuzz.py"],
        "tests": [
            {"command": ["pytest"], "returncode": 0, "ok": True, "outcome": "passed"}
        ],
        "fixes": 0,
        "duplicate_calls": 0,
        "errors": [],
        "duration_ms": 100,
        "llm_calls": 2,
        "tokens_in": 100,
        "tokens_out": 50,
        "inference_ms": 80,
    }


class FakeAdapter:
    def __init__(self, *, ci_ok: bool = True):
        self.calls: list[tuple[str, dict]] = []
        self.ci_ok = ci_ok

    def commit_all(self, **kwargs):
        self.calls.append(("commit_all", kwargs))
        return {"ok": True}

    def push(self, **kwargs):
        self.calls.append(("push", kwargs))
        return {"ok": True}

    def create_pr(self, **kwargs):
        self.calls.append(("create_pr", kwargs))
        return {"ok": True, "url": "https://example.invalid/pr/1"}

    def wait_ci(self, **kwargs):
        self.calls.append(("wait_ci", kwargs))
        return {
            "ok": self.ci_ok,
            "status": "success" if self.ci_ok else "failed",
        }

    def merge(self, **kwargs):
        self.calls.append(("merge", kwargs))
        return {"ok": True}


def _run_ready_loop(
    tmp_path,
    monkeypatch,
    *,
    prefix="auto-demo",
    task="FizzBuzz の関数と pytest テストを作り、テストを通して",
):
    repo = _repo(tmp_path)
    settings = _settings(tmp_path, repo)
    monkeypatch.setattr(
        "services.autonomous_development._run_agent", _fake_agent
    )
    report = run_autonomous_development(
        settings,
        repo,
        task=task,
        workspace_prefix=prefix,
        test_command=[sys.executable, "-m", "pytest", "-o", "addopts=", "-q"],
    )
    return repo, settings, report


def test_autonomous_loop_runs_safe_stages_and_requests_high_risk_approval(tmp_path, monkeypatch):
    repo, settings, report = _run_ready_loop(tmp_path, monkeypatch)
    assert report["status"] == "awaiting_approval"
    assert report["stage"] == "approval"
    assert report["repo"] == str(repo)
    assert report["branch"].startswith("feature/")
    worktree = Path(report["worktree"])
    assert worktree.is_dir()
    assert (worktree / "fizzbuzz.py").is_file()
    assert report["agent"]["status"] == "completed"
    assert report["tests"]["ok"] is True
    assert report["tests"]["passed"] == 1
    assert report["review"]["decision"] in ("approve", "approve_with_comments")
    assert report["merge_decision"]["allowed"] is True
    assert report["safety"]["high_risk_requires_approval"] is True
    assert report["safety"]["commit_push_pr_merge_without_approval"] is False
    approval = report["approval_request"]
    assert approval["risk"] == "high"
    assert approval["status"] == "PREVIEWED"
    assert approval["requires_reauth"] is True
    assert approval["confirm_phrase_required"] is True
    assert len(approval["confirm_phrase"]) == 8
    assert Path(report["report_file"]).is_file()
    log = settings.data_root / "logs" / "autonomous_development.jsonl"
    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert entries[-1]["status"] == "awaiting_approval"
    assert entries[-1]["approval_id"] == approval["operation_id"]
    assert entries[-1]["merge_allowed"] is True
    assert entries[-1]["tokens"] == {"input": 100, "output": 50, "total": 150}
    assert entries[-1]["retries"]["fixes"] == 0
    assert _git(repo, "rev-parse", "main") == _git(worktree, "rev-parse", "HEAD")
    status = _git(worktree, "status", "--porcelain")
    assert "fizzbuzz.py" in status

    from core.gui_write import GuiWriteStore

    store = GuiWriteStore(settings.data_root / "gui_operations.db")
    operation = store.get(approval["operation_id"], approval["session_hash"])
    assert operation is not None
    assert operation.kind == "dev.autonomous.deliver"
    assert operation.risk == "high"
    assert operation.status == "PREVIEWED"
    assert operation.preview["target_store"] == "dev"

    from core.agent_control import control_center

    data = control_center(settings)
    pending = data["approvals"]["pending"]
    assert any(
        item["id"] == approval["operation_id"] and item["risk"] == "high"
        for item in pending
    )


def test_high_risk_delivery_requires_phrase_reauth_token_and_merges(tmp_path, monkeypatch):
    _, settings, report = _run_ready_loop(tmp_path, monkeypatch, prefix="auto-approve")
    approval = report["approval_request"]
    op_id = approval["operation_id"]
    phrase = approval["confirm_phrase"]

    with pytest.raises(ApprovalRequiredError):
        approve_delivery_request(
            settings,
            op_id,
            confirm_phrase_value=phrase,
            reauthenticated=False,
        )
    with pytest.raises(ApprovalRequiredError):
        approve_delivery_request(
            settings,
            op_id,
            confirm_phrase_value="WRONG123",
            reauthenticated=True,
        )

    approved = approve_delivery_request(
        settings,
        op_id,
        confirm_phrase_value=phrase,
        reauthenticated=True,
    )
    assert approved["operation"]["status"] == "APPROVED"
    token = approved["approval_token"]

    adapter = FakeAdapter()
    delivery = execute_high_risk_delivery(settings, op_id, token, adapter=adapter)
    assert delivery["status"] == "merged"
    assert delivery["merge_executed"] is True
    assert [name for name, _ in adapter.calls] == [
        "commit_all",
        "push",
        "create_pr",
        "wait_ci",
        "merge",
    ]
    assert adapter.calls[2][1]["body"]
    from core.gui_write import GuiWriteStore

    store = GuiWriteStore(settings.data_root / "gui_operations.db")
    operation = store.get(op_id, approval["session_hash"])
    assert operation is not None
    assert operation.status == "SUCCEEDED"
    assert operation.result["status"] == "merged"

    with pytest.raises(ApprovalRequiredError):
        execute_high_risk_delivery(settings, op_id, token, adapter=adapter)
    assert len(adapter.calls) == 5


def test_high_risk_delivery_does_not_merge_when_ci_fails(tmp_path, monkeypatch):
    _, settings, report = _run_ready_loop(tmp_path, monkeypatch, prefix="auto-ci-fail")
    approval = report["approval_request"]
    op_id = approval["operation_id"]
    approved = approve_delivery_request(
        settings,
        op_id,
        confirm_phrase_value=approval["confirm_phrase"],
        reauthenticated=True,
    )
    adapter = FakeAdapter(ci_ok=False)
    delivery = execute_high_risk_delivery(
        settings, op_id, approved["approval_token"], adapter=adapter
    )
    assert delivery["status"] == "failed"
    assert delivery["merge_executed"] is False
    assert "merge" not in [name for name, _ in adapter.calls]
    assert "CI" in (delivery["error"] or "")


def test_autonomous_loop_blocks_request_changes_without_approval_request(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    settings = _settings(tmp_path, repo)
    monkeypatch.setattr("services.autonomous_development._run_agent", _fake_agent)
    monkeypatch.setattr(
        "services.autonomous_development._code_review",
        lambda workspace, agent_result, design: {
            "decision": "request_changes",
            "decision_label": "要修正",
            "requires_user_approval": False,
            "summary": "要修正",
            "reviews": [
                {
                    "role": "qa_engineer",
                    "concerns": ["境界値テストが不足している"],
                }
            ],
        },
    )
    report = run_autonomous_development(
        settings,
        repo,
        task="FizzBuzz の関数と pytest テストを作り、テストを通して",
        workspace_prefix="auto-request-changes",
        test_command=[sys.executable, "-m", "pytest", "-o", "addopts=", "-q"],
    )
    assert report["status"] == "blocked"
    assert report["merge_decision"]["allowed"] is False
    assert any("コードレビュー" in reason for reason in report["merge_decision"]["reasons"])
    assert report["approval_request"] is None
    assert not (settings.data_root / "gui_operations.db").exists()
    assert report["review_findings"]["count"] == 1
    worktree = Path(report["worktree"])
    assert "fizzbuzz.py" in _git(worktree, "status", "--porcelain")
    assert _git(worktree, "rev-parse", "HEAD") == _git(repo, "rev-parse", "main")


def test_autonomous_loop_blocks_failed_tests_without_approval_request(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    settings = _settings(tmp_path, repo)
    monkeypatch.setattr("services.autonomous_development._run_agent", _fake_agent)
    monkeypatch.setattr(
        "services.autonomous_development._run_tests",
        lambda workspace, test_command: {
            "ok": False,
            "command": ["pytest"],
            "returncode": 1,
            "output": "1 failed",
            "passed": 0,
            "failed": 1,
            "errors": 0,
            "duration_ms": 5,
        },
    )
    report = run_autonomous_development(
        settings,
        repo,
        task="FizzBuzz の関数と pytest テストを作り、テストを通して",
        workspace_prefix="auto-test-fail",
    )
    assert report["status"] == "blocked"
    assert report["merge_decision"]["allowed"] is False
    assert any("テスト" in reason for reason in report["merge_decision"]["reasons"])
    assert report["approval_request"] is None
    assert not (settings.data_root / "gui_operations.db").exists()


def test_autonomous_loop_stops_before_implementation_when_design_needs_approval(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    settings = _settings(tmp_path, repo)
    called = []

    def fake_agent(*args, **kwargs):
        called.append(True)
        return _fake_agent(*args, **kwargs)

    monkeypatch.setattr("services.autonomous_development._run_agent", fake_agent)
    report = run_autonomous_development(
        settings,
        repo,
        task="認証付き管理画面を作る",
        workspace_prefix="auto-design-approval",
    )
    assert report["status"] == "needs_approval"
    assert report["stage"] == "design"
    assert called == []
    assert report["design_review"]["requires_user_approval"] is True
    assert report["agent"] is None
    assert report["approval_request"] is None
    assert report["safety"]["existing_project_modified"] is False


def test_autonomous_loop_rejects_existing_branch(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    settings = _settings(tmp_path, repo)
    _git(repo, "branch", "feature/existing")
    called = []

    def fake_agent(*args, **kwargs):
        called.append(True)
        return _fake_agent(*args, **kwargs)

    monkeypatch.setattr("services.autonomous_development._run_agent", fake_agent)
    report = run_autonomous_development(
        settings,
        repo,
        task="FizzBuzz の関数と pytest テストを作り、テストを通して",
        branch="feature/existing",
        workspace_prefix="auto-existing-branch",
    )
    assert report["status"] == "blocked"
    assert report["stage"] == "branch"
    assert called == []
    assert "既に存在" in report["merge_decision"]["reasons"][0]
    assert not Path(report["worktree"]).exists()


def test_autonomous_loop_rejects_empty_task_and_missing_issue(tmp_path):
    repo = _repo(tmp_path)
    settings = _settings(tmp_path, repo)
    with pytest.raises(AutonomousDevelopmentError):
        run_autonomous_development(settings, repo)
    with pytest.raises(AutonomousDevelopmentError):
        run_autonomous_development(settings, repo, task="x", task_file="y")


def test_cli_auto_json_and_auto_approve(tmp_path, monkeypatch, capsys):
    from ryotaos import coding_cli

    report = {
        "status": "awaiting_approval",
        "stage": "approval",
        "task": "FizzBuzz",
        "repo": "/repo",
        "branch": "feature/x",
        "base": "main",
        "worktree": "/tmp/worktree",
        "stages": [{"name": "branch", "status": "ok", "duration_ms": 1}],
        "design_review": {"decision": "approve", "requires_user_approval": False},
        "tests": {"ok": True, "passed": 1, "failed": 0, "errors": 0},
        "review": {"decision": "approve", "requires_user_approval": False},
        "merge_decision": {"allowed": True, "reasons": []},
        "approval_request": {
            "operation_id": "op-1",
            "confirm_phrase": "ABCDEFGH",
            "approval_center": "/write",
        },
        "report_file": str(tmp_path / "report.json"),
    }
    captured = {}
    monkeypatch.setattr(
        coding_cli,
        "run_autonomous_development",
        lambda settings, repo, **kwargs: captured.update(
            {"settings": settings, "repo": repo, **kwargs}
        )
        or report,
    )
    settings = SimpleNamespace(data_root=tmp_path, ollama_model="test-model")
    args = SimpleNamespace(
        code_command="auto",
        task="FizzBuzz",
        task_file=None,
        issue=None,
        repo="/repo",
        base="main",
        branch=None,
        workspace="auto-cli",
        model=None,
        max_steps=8,
        max_fixes=2,
        timeout=30.0,
        test=None,
        json=True,
    )
    assert coding_cli.run_coding(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "awaiting_approval"
    assert captured["repo"] == "/repo"
    assert captured["workspace_prefix"] == "auto-cli"
    assert captured["test_command"] is None

    calls = {}
    monkeypatch.setattr(
        coding_cli,
        "approve_delivery_request",
        lambda s, op_id, **kwargs: calls.update(
            {"op_id": op_id, "approve": kwargs}
        )
        or {"operation": {"status": "APPROVED"}, "approval_token": "token"},
    )
    monkeypatch.setattr(
        coding_cli,
        "execute_high_risk_delivery",
        lambda s, op_id, token, **kwargs: calls.update(
            {"execute": {"op_id": op_id, "token": token, **kwargs}}
        )
        or {
            "status": "merged",
            "steps": [{"step": "commit_all", "ok": True}],
            "error": None,
        },
    )
    approve_args = SimpleNamespace(
        code_command="auto-approve",
        operation_id="op-1",
        confirm_phrase="ABCDEFGH",
        session="autonomous-development",
        reauth=True,
        approve_only=False,
        json=True,
    )
    assert coding_cli.run_coding(approve_args, settings) == 0
    approve_payload = json.loads(capsys.readouterr().out)
    assert approve_payload["delivery"]["status"] == "merged"
    assert calls["approve"]["reauthenticated"] is True
    assert calls["execute"]["token"] == "token"

    approve_args.reauth = False

    def require_reauth(*args, **kwargs):
        raise ApprovalRequiredError("Highリスク操作は再認証が必要です")

    monkeypatch.setattr(coding_cli, "approve_delivery_request", require_reauth)
    assert coding_cli.run_coding(approve_args, settings) == 2
    assert "再認証" in capsys.readouterr().err

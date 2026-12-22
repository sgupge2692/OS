from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.config import Settings
from core.execution_trace import (
    STEP_LIMIT_REACHED,
    TASK_FAILED,
    TASK_STARTED,
    TOOL_CALLED,
    TRACE_LOG_NAME,
)
from core.gui_write import AuthenticationError
from services import autonomous_development
from services import self_improvement_fix as fix_module
from services.approval_flow import ApprovalError, ApprovalFlow
from services.gui_server import create_server
from services.self_improvement import (
    FIX_EXECUTION_FIELDS,
    SelfImprovementError,
    approval_payload_for_run,
    load_self_improvement_run,
    resume_self_improvement,
    run_self_improvement,
)
from services.self_improvement_approval import (
    DEFAULT_APPROVAL_SESSION,
    additional_approve_run,
    approve_fix_execution_request,
    create_additional_approval_request,
    create_fix_execution_request,
    decide_run,
    execute_fix_execution_request,
    fix_approve_run,
)
from tests.test_self_improvement_approval import Client

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SESSION = DEFAULT_APPROVAL_SESSION


def _settings(tmp_path: Path) -> Settings:
    repo = tmp_path / "repo"
    return Settings(
        repo_root=repo,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout


def _init_repo(cfg: Settings) -> Path:
    repo = cfg.repo_root
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "core").mkdir()
    (repo / "core" / "tools.py").write_text(
        '"""Fixture tools."""\n\nEXISTING = True\n', encoding="utf-8"
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_existing.py").write_text(
        "def test_existing():\n    assert True\n", encoding="utf-8"
    )
    (repo / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\n", encoding="utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")
    return repo


def _event(trace_id: str, event: str, timestamp: str, seq: int, **data) -> dict:
    return {
        "timestamp": timestamp,
        "trace_id": trace_id,
        "event": event,
        "seq": seq,
        "data": data,
    }


def _seed(cfg: Settings) -> None:
    events = []
    for index in range(3):
        events.append(
            _event(
                "repeat-trace",
                TOOL_CALLED,
                f"2026-12-20T10:00:0{index}+00:00",
                index + 1,
                tool="read_file",
            )
        )
    events.append(
        _event(
            "repeat-trace",
            TASK_FAILED,
            "2026-12-20T10:00:04+00:00",
            4,
            status="failed",
            model="m",
            failure_category="repeated_operation",
        )
    )
    events.extend(
        [
            _event(
                "steps-trace",
                TASK_STARTED,
                "2026-12-20T10:01:00+00:00",
                1,
                model="m",
                max_steps=2,
            ),
            _event(
                "steps-trace",
                STEP_LIMIT_REACHED,
                "2026-12-20T10:01:01+00:00",
                2,
                step=2,
                max_steps=2,
            ),
        ]
    )
    path = cfg.data_root / "logs" / TRACE_LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for entry in events:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _run_for(cfg: Settings, pattern_id: str, now: datetime = NOW) -> dict:
    data = run_self_improvement(cfg, window_days=7, now=now)
    for run in data["runs"]:
        if (run.get("proposal") or {}).get("pattern_id") == pattern_id:
            return run
    raise AssertionError(f"pattern not found: {pattern_id}")


def _flow(cfg: Settings) -> ApprovalFlow:
    return ApprovalFlow(cfg, dry_run=False, self_improvement_write=True)


def _prepare_ready(cfg: Settings) -> dict:
    _seed(cfg)
    _init_repo(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    decide_run(cfg, run["run_id"], "accept", session_hash=SESSION)
    state = load_self_improvement_run(cfg, run["run_id"])
    assert state["status"] == "ready_for_implementation"
    return state


def _success_writer(calls: list[dict]):
    def fake(
        settings,
        *,
        workspace,
        task,
        model,
        provider,
        max_steps,
        max_fixes,
        timeout_sec,
    ):
        calls.append(
            {
                "workspace": Path(workspace),
                "task": task,
                "max_steps": max_steps,
                "max_fixes": max_fixes,
            }
        )
        tools = Path(workspace) / "core" / "tools.py"
        tools.write_text(
            tools.read_text(encoding="utf-8") + "\nFOO = 1\n", encoding="utf-8"
        )
        (Path(workspace) / "tests" / "test_fix_work.py").write_text(
            "from core.tools import FOO\n\n\ndef test_fix_work():\n"
            "    assert FOO == 1\n",
            encoding="utf-8",
        )
        return {
            "status": "completed",
            "trace_id": "trace-fix-123",
            "files_changed": ["core/tools.py", "tests/test_fix_work.py"],
            "tests": [{"outcome": "passed"}],
            "summary": "safe fix",
            "errors": [],
        }

    return fake


def _request_and_approve(cfg: Settings, run_id: str) -> tuple[dict, str]:
    detail = create_fix_execution_request(
        cfg, run_id, session_hash=SESSION, flow=_flow(cfg)
    )
    operation = detail["operation"]
    assert operation["kind"] == "self_improve.fix_execute"
    assert operation["risk"] == "high"
    assert detail["requires_reauth"] is True
    assert detail["confirm_phrase"]
    approved = approve_fix_execution_request(
        cfg,
        operation["id"],
        detail["confirm_phrase"],
        reauthenticated=True,
        session_hash=SESSION,
    )
    return detail, approved["approval_token"]


def test_fix_pipeline_success_isolated_worktree_saves_only_required_fields(
    tmp_path, monkeypatch
):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    main_head_before = _git(cfg.repo_root, "rev-parse", "main").strip()
    calls: list[dict] = []
    monkeypatch.setattr(autonomous_development, "_run_agent", _success_writer(calls))

    detail, token = _request_and_approve(cfg, run_id)
    result = execute_fix_execution_request(
        cfg, detail["operation"]["id"], token, session_hash=SESSION
    )
    assert result["status"] == "SUCCEEDED"
    saved = load_self_improvement_run(cfg, run_id)
    assert saved["status"] == "fix_ready"
    fix = saved["fix_execution"]
    assert set(fix) == set(FIX_EXECUTION_FIELDS)
    assert fix["run_id"] == run_id
    assert fix["proposal_id"] == saved["proposal_id"]
    assert fix["trace_id"] == "trace-fix-123"
    assert fix["implementation_status"] == "completed"
    assert fix["changed_files"] == ["core/tools.py", "tests/test_fix_work.py"]
    assert fix["tests"]["ok"] is True
    assert fix["tests"]["passed"] >= 2
    assert fix["tests"]["failed"] == 0
    assert "output" not in fix["tests"]
    assert fix["review"]["decision"] in {"approve", "approve_with_comments"}
    assert fix["security"]["decision"] == "approved"
    assert fix["failure_reasons"] == []
    assert fix["duration_ms"] >= 0
    statuses = {item["name"]: item["status"] for item in saved["stages"]}
    assert statuses["coding_agent"] == "ok"
    assert statuses["tests"] == "ok"
    assert statuses["review"] == "ok"
    assert statuses["pr"] == "skipped"
    assert statuses["benchmark_comparison"] == "skipped"
    assert saved["approval"]["status"] == "approved"
    assert len(calls) == 1
    assert calls[0]["workspace"] != cfg.repo_root
    assert calls[0]["workspace"].is_dir()
    assert "変更してよいパス" in calls[0]["task"]
    assert _git(cfg.repo_root, "rev-parse", "main").strip() == main_head_before
    assert _git(cfg.repo_root, "status", "--porcelain") == ""
    branch = f"feature/self-improve-{run_id}"
    assert branch in _git(cfg.repo_root, "worktree", "list", "--porcelain")
    raw_run = (
        cfg.data_root / "self_improvement" / "runs" / f"{run_id}.json"
    ).read_text(encoding="utf-8")
    assert detail["confirm_phrase"] not in raw_run
    assert token not in raw_run
    assert "assert FOO == 1" not in raw_run

    resumed = resume_self_improvement(cfg, run_id, now=NOW)
    assert resumed["status"] == "fix_ready"
    assert resumed["fix_execution"] == fix
    assert resumed["transitions"] == saved["transitions"]
    assert resumed["approval"] == saved["approval"]

    with pytest.raises(ApprovalError):
        execute_fix_execution_request(
            cfg, detail["operation"]["id"], token, session_hash=SESSION
        )
    with pytest.raises((ApprovalError, SelfImprovementError)):
        create_fix_execution_request(
            cfg, run_id, session_hash=SESSION, flow=_flow(cfg)
        )


def test_fix_request_requires_approval_and_high_risk_additional_approval(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    _init_repo(cfg)
    medium = _run_for(cfg, "repeated_tool_call")
    high = _run_for(cfg, "max_steps_reached")

    with pytest.raises((ApprovalError, SelfImprovementError)):
        create_fix_execution_request(
            cfg, medium["run_id"], session_hash=SESSION, flow=_flow(cfg)
        )
    decide_run(cfg, medium["run_id"], "reject", session_hash=SESSION)
    assert load_self_improvement_run(cfg, medium["run_id"])["status"] == "rejected"
    with pytest.raises((ApprovalError, SelfImprovementError)):
        create_fix_execution_request(
            cfg, medium["run_id"], session_hash=SESSION, flow=_flow(cfg)
        )

    decide_run(cfg, high["run_id"], "accept", session_hash=SESSION)
    high_state = load_self_improvement_run(cfg, high["run_id"])
    assert high_state["additional_approval"]["required"] is True
    assert high_state["additional_approval"]["status"] == "pending"
    with pytest.raises((ApprovalError, SelfImprovementError)):
        create_fix_execution_request(
            cfg, high["run_id"], session_hash=SESSION, flow=_flow(cfg)
        )
    additional = create_additional_approval_request(
        cfg, high["run_id"], session_hash=SESSION
    )
    additional_approve_run(
        cfg,
        additional["operation_id"],
        additional["confirm_phrase"],
        session_hash=SESSION,
    )
    high_state = load_self_improvement_run(cfg, high["run_id"])
    assert high_state["status"] == "ready_for_implementation"
    detail = create_fix_execution_request(
        cfg, high["run_id"], session_hash=SESSION, flow=_flow(cfg)
    )
    assert detail["operation"]["risk"] == "high"
    assert high_state["proposal"]["pattern_id"] == "max_steps_reached"


def test_fix_approval_requires_reauth_phrase_valid_token_and_live_target(
    tmp_path, monkeypatch
):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    calls: list[dict] = []
    monkeypatch.setattr(autonomous_development, "_run_agent", _success_writer(calls))
    detail = create_fix_execution_request(
        cfg, run_id, session_hash=SESSION, flow=_flow(cfg)
    )
    operation = detail["operation"]
    with pytest.raises(ApprovalError):
        approve_fix_execution_request(
            cfg,
            operation["id"],
            detail["confirm_phrase"],
            reauthenticated=False,
            session_hash=SESSION,
        )
    with pytest.raises((ApprovalError, AuthenticationError)):
        approve_fix_execution_request(
            cfg,
            operation["id"],
            "wrong-phrase",
            reauthenticated=True,
            session_hash=SESSION,
        )
    assert load_self_improvement_run(cfg, run_id)["status"] == "ready_for_implementation"

    approved = approve_fix_execution_request(
        cfg,
        operation["id"],
        detail["confirm_phrase"],
        reauthenticated=True,
        session_hash=SESSION,
    )
    token = approved["approval_token"]
    with pytest.raises(ApprovalError):
        execute_fix_execution_request(
            cfg, operation["id"], "wrong-token", session_hash=SESSION
        )
    past = (datetime.now(UTC) - timedelta(minutes=15)).isoformat(timespec="seconds")
    with sqlite3.connect(cfg.data_root / "gui_operations.db") as connection:
        connection.execute(
            "UPDATE gui_operations SET expires_at = ?, approval_expires_at = ? WHERE id = ?",
            (past, past, operation["id"]),
        )
        connection.commit()
    with pytest.raises(ApprovalError):
        execute_fix_execution_request(
            cfg, operation["id"], token, session_hash=SESSION
        )
    assert load_self_improvement_run(cfg, run_id)["fix_execution"] is None
    assert calls == []


def test_fix_target_swap_after_preview_is_rejected_without_running(tmp_path, monkeypatch):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    calls: list[dict] = []
    monkeypatch.setattr(autonomous_development, "_run_agent", _success_writer(calls))
    detail, token = _request_and_approve(cfg, run_id)
    original_payload = approval_payload_for_run(state)
    path = cfg.data_root / "self_improvement" / "runs" / f"{run_id}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["proposal"]["proposed_improvement"] = "差し替えられた改善案"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    result = execute_fix_execution_request(
        cfg, detail["operation"]["id"], token, session_hash=SESSION
    )
    assert result["status"] == "FAILED"
    assert "変更" in (result["error"] or "")
    latest = load_self_improvement_run(cfg, run_id)
    assert latest["status"] == "ready_for_implementation"
    assert latest["fix_execution"] is None
    assert calls == []
    with pytest.raises(SelfImprovementError):
        fix_module.execute_approved_fix(cfg, original_payload)


def test_fix_rejects_out_of_scope_changes_without_tests_or_review(tmp_path, monkeypatch):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]

    def fake(settings, *, workspace, **kwargs):
        (Path(workspace) / "services").mkdir(exist_ok=True)
        (Path(workspace) / "services" / "outside.py").write_text(
            "VALUE = 1\n", encoding="utf-8"
        )
        return {
            "status": "completed",
            "trace_id": "trace-outside",
            "files_changed": ["services/outside.py"],
            "tests": [{"outcome": "passed"}],
        }

    monkeypatch.setattr(autonomous_development, "_run_agent", fake)
    detail, token = _request_and_approve(cfg, run_id)
    result = execute_fix_execution_request(
        cfg, detail["operation"]["id"], token, session_hash=SESSION
    )
    assert result["status"] == "SUCCEEDED"
    saved = load_self_improvement_run(cfg, run_id)
    fix = saved["fix_execution"]
    assert saved["status"] == "fix_blocked"
    assert fix["implementation_status"] == "blocked"
    assert fix["changed_files"] == ["services/outside.py"]
    assert fix["tests"] is None
    assert fix["review"] is None
    assert any("承認範囲外" in reason for reason in fix["failure_reasons"])
    statuses = {item["name"]: item["status"] for item in saved["stages"]}
    assert statuses["tests"] == "skipped"
    assert statuses["review"] == "skipped"
    assert statuses["pr"] == "skipped"
    assert _git(cfg.repo_root, "status", "--porcelain") == ""


def test_fix_agent_failure_and_test_failure_are_saved(tmp_path, monkeypatch):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]

    def failing_agent(settings, *, workspace, **kwargs):
        return {
            "status": "failed",
            "trace_id": "trace-failed",
            "files_changed": [],
            "tests": [],
        }

    monkeypatch.setattr(autonomous_development, "_run_agent", failing_agent)
    detail, token = _request_and_approve(cfg, run_id)
    result = execute_fix_execution_request(
        cfg, detail["operation"]["id"], token, session_hash=SESSION
    )
    assert result["status"] == "SUCCEEDED"
    saved = load_self_improvement_run(cfg, run_id)
    assert saved["status"] == "fix_failed"
    fix = saved["fix_execution"]
    assert fix["implementation_status"] == "failed"
    assert fix["trace_id"] == "trace-failed"
    assert fix["tests"] is None
    assert fix["review"] is None
    assert any("Coding Agent" in reason for reason in fix["failure_reasons"])

    cfg2 = _settings(tmp_path / "second")
    state2 = _prepare_ready(cfg2)
    run2 = state2["run_id"]

    def broken_test_agent(settings, *, workspace, **kwargs):
        tools = Path(workspace) / "core" / "tools.py"
        tools.write_text(
            tools.read_text(encoding="utf-8") + "\nBROKEN = 1\n", encoding="utf-8"
        )
        (Path(workspace) / "tests" / "test_broken_work.py").write_text(
            "from core.tools import BROKEN\n\n\ndef test_broken_work():\n"
            "    assert BROKEN == 2\n",
            encoding="utf-8",
        )
        return {
            "status": "completed",
            "trace_id": "trace-test-fail",
            "files_changed": ["core/tools.py", "tests/test_broken_work.py"],
            "tests": [{"outcome": "passed"}],
        }

    monkeypatch.setattr(autonomous_development, "_run_agent", broken_test_agent)
    detail2, token2 = _request_and_approve(cfg2, run2)
    result2 = execute_fix_execution_request(
        cfg2, detail2["operation"]["id"], token2, session_hash=SESSION
    )
    assert result2["status"] == "SUCCEEDED"
    saved2 = load_self_improvement_run(cfg2, run2)
    fix2 = saved2["fix_execution"]
    assert saved2["status"] == "fix_failed"
    assert fix2["implementation_status"] == "failed"
    assert fix2["tests"]["ok"] is False
    assert fix2["tests"]["failed"] >= 1
    assert "output" not in fix2["tests"]
    assert any("テスト" in reason for reason in fix2["failure_reasons"])
    assert fix2["review"] is not None
    assert fix2["security"] is not None
    assert fix_module.execute_approved_fix.__name__ == "execute_approved_fix"


def test_fix_review_failure_and_security_finding_block(tmp_path, monkeypatch):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    monkeypatch.setattr(autonomous_development, "_run_agent", _success_writer([]))
    monkeypatch.setattr(
        fix_module,
        "review_workspace_changes",
        lambda workspace, agent_result, design: {
            "decision": "request_changes",
            "decision_label": "要修正",
            "requires_user_approval": False,
            "summary": "修正が必要です",
            "reviews": [
                {
                    "role": "software_engineer",
                    "concerns": ["変更内容を確認してください"],
                }
            ],
        },
    )
    detail, token = _request_and_approve(cfg, run_id)
    result = execute_fix_execution_request(
        cfg, detail["operation"]["id"], token, session_hash=SESSION
    )
    assert result["status"] == "SUCCEEDED"
    saved = load_self_improvement_run(cfg, run_id)
    fix = saved["fix_execution"]
    assert saved["status"] == "fix_blocked"
    assert fix["implementation_status"] == "blocked"
    assert fix["review"]["decision"] == "request_changes"
    assert fix["security"]["decision"] == "blocked"
    assert any("コードレビュー" in reason for reason in fix["failure_reasons"])

    cfg2 = _settings(tmp_path / "second")
    state2 = _prepare_ready(cfg2)
    run2 = state2["run_id"]
    monkeypatch.setattr(autonomous_development, "_run_agent", _success_writer([]))
    monkeypatch.setattr(
        fix_module,
        "review_workspace_changes",
        lambda workspace, agent_result, design: {
            "decision": "approve",
            "decision_label": "承認",
            "requires_user_approval": False,
            "summary": "概ね良好です",
            "reviews": [
                {
                    "role": "security_engineer",
                    "concerns": ["秘密情報の扱いを確認してください"],
                }
            ],
        },
    )
    detail2, token2 = _request_and_approve(cfg2, run2)
    execute_fix_execution_request(
        cfg2, detail2["operation"]["id"], token2, session_hash=SESSION
    )
    saved2 = load_self_improvement_run(cfg2, run2)
    fix2 = saved2["fix_execution"]
    assert saved2["status"] == "fix_blocked"
    assert fix2["implementation_status"] == "blocked"
    assert fix2["security"]["decision"] == "blocked"
    assert fix2["security"]["findings"] == 1
    assert any("Security" in reason for reason in fix2["failure_reasons"])


def test_fix_agent_exception_is_sanitized_and_saved(tmp_path, monkeypatch):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]

    def boom(settings, *, workspace, **kwargs):
        raise RuntimeError("api_key=sk-super-secret-123456 tool output")

    monkeypatch.setattr(autonomous_development, "_run_agent", boom)
    detail = create_fix_execution_request(
        cfg, run_id, session_hash=SESSION, flow=_flow(cfg)
    )
    result = fix_approve_run(
        cfg,
        detail["operation"]["id"],
        detail["confirm_phrase"],
        session_hash=SESSION,
    )
    assert result["operation_status"] == "SUCCEEDED"
    saved = load_self_improvement_run(cfg, run_id)
    fix = saved["fix_execution"]
    assert saved["status"] == "fix_failed"
    assert fix["implementation_status"] == "failed"
    assert fix["failure_reasons"]
    raw = json.dumps(saved, ensure_ascii=False)
    assert "sk-super-secret-123456" not in raw
    assert "tool output" not in raw
    assert fix["failure_reasons"] == ["実行エラー: RuntimeError"]


def test_fix_concurrent_execution_and_double_execution_are_prevented(tmp_path, monkeypatch):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    calls: list[str] = []

    def slow_success(settings, *, workspace, **kwargs):
        calls.append(str(workspace))
        time.sleep(0.05)
        return _success_writer([])(settings, workspace=workspace, **kwargs)

    monkeypatch.setattr(autonomous_development, "_run_agent", slow_success)
    detail_one, token_one = _request_and_approve(cfg, run_id)
    detail_two, token_two = _request_and_approve(cfg, run_id)
    barrier = threading.Barrier(2)

    def worker(operation_id: str, token: str):
        barrier.wait()
        try:
            return execute_fix_execution_request(
                cfg, operation_id, token, session_hash=SESSION
            )
        except Exception as exc:
            return {"status": "ERROR", "error": str(exc)}

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda item: worker(*item),
                [
                    (detail_one["operation"]["id"], token_one),
                    (detail_two["operation"]["id"], token_two),
                ],
            )
        )
    statuses = [item["status"] for item in results]
    assert statuses.count("SUCCEEDED") == 1
    assert statuses.count("FAILED") >= 1
    assert len(calls) == 1
    saved = load_self_improvement_run(cfg, run_id)
    assert saved["status"] == "fix_ready"
    assert len(
        [item for item in saved["transitions"] if item["to"] == "fix_running"]
    ) == 1
    assert len(
        [item for item in saved["transitions"] if item["to"] == "fix_ready"]
    ) == 1
    assert _git(cfg.repo_root, "status", "--porcelain") == ""


def test_cli_fix_request_and_approve_flow(tmp_path, monkeypatch, capsys):
    from ryotaos.cli import main

    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    calls: list[dict] = []
    monkeypatch.setattr(autonomous_development, "_run_agent", _success_writer(calls))

    code = main(
        ["agent", "self-improve", "--fix-request", run_id, "--json"], settings=cfg
    )
    assert code == 0
    request = json.loads(capsys.readouterr().out)
    assert request["operation"]["risk"] == "high"
    assert request["confirm_phrase"]
    assert request["requires_reauth"] is True

    code = main(
        [
            "agent",
            "self-improve",
            "--fix-approve",
            request["operation_id"],
            "--confirm-phrase",
            request["confirm_phrase"],
            "--reauth",
            "--confirm",
            "--json",
        ],
        settings=cfg,
    )
    assert code == 0
    done = json.loads(capsys.readouterr().out)
    assert done["operation_status"] == "SUCCEEDED"
    assert done["run"]["status"] == "fix_ready"
    assert done["run"]["fix_execution"]["implementation_status"] == "completed"
    assert len(calls) == 1

    code = main(
        ["agent", "self-improve", "--detail", run_id], settings=cfg
    )
    assert code == 0
    output = capsys.readouterr().out
    assert "実装状態: completed" in output
    assert "変更可能パス" in output


def test_gui_fix_request_and_execute_flow(tmp_path, monkeypatch):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    calls: list[dict] = []
    monkeypatch.setattr(autonomous_development, "_run_agent", _success_writer(calls))
    flow = _flow(cfg)
    gui = create_server(cfg, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        csrf = client.login(flow.auth_token_path.read_text(encoding="utf-8").strip())
        status, _, page = client.request(
            "GET", f"/write/self-improve/{run_id}", json_response=False
        )
        assert status == 200
        assert "隔離 worktree で実装を依頼" in page
        assert "変更可能パス" in page
        status, _, raw = client.request(
            "POST",
            f"/write/self-improve/{run_id}/request",
            {"csrf_token": csrf, "action": "fix"},
        )
        assert status == 201, raw
        detail = json.loads(raw)
        phrase = detail["confirm_phrase"]
        operation_id = detail["operation_id"]
        assert detail["operation"]["risk"] == "high"
        assert load_self_improvement_run(cfg, run_id)["status"] == (
            "ready_for_implementation"
        )
        status, _, operation_page = client.request(
            "GET", f"/write/operations/{operation_id}", json_response=False
        )
        assert status == 200
        assert "confirm_phrase" in operation_page
        assert "reauth" in operation_page
        status, _, _ = client.approve(csrf, operation_id)
        assert status == 400
        status, _, raw = client.approve(
            csrf, operation_id, confirm_phrase=phrase, reauth="1"
        )
        assert status == 200, raw
        status, _, raw = client.execute(csrf, operation_id)
        assert status == 200, raw
        assert json.loads(raw)["status"] == "SUCCEEDED"
        saved = load_self_improvement_run(cfg, run_id)
        assert saved["status"] == "fix_ready"
        assert saved["fix_execution"]["implementation_status"] == "completed"
        assert len(calls) == 1
        assert phrase not in (
            cfg.data_root / "self_improvement" / "runs" / f"{run_id}.json"
        ).read_text(encoding="utf-8")
        assert phrase.encode("utf-8") not in (
            cfg.data_root / "gui_operations.db"
        ).read_bytes()
        assert flow.audit()["chain_valid"] is True
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)

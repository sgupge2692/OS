from __future__ import annotations

import json
from pathlib import Path

from core.api_contract import snapshot_public_api, snapshot_test_files
from core.completion_verification import snapshot_workspace_files
from services import autonomous_development
from services import self_improvement_fix as fix_module
from services import self_improvement_regression as guard_module
from services.gui_server import render_control
from services.gui_write_server import _render_regression_guard
from services.self_improvement import load_self_improvement_run
from services.self_improvement_approval import execute_fix_execution_request
from services.self_improvement_regression import (
    capture_candidate_snapshot,
    evaluate_regression_guard,
)
from tests.test_self_improvement_fix import (
    SESSION,
    _prepare_ready,
    _request_and_approve,
    _settings,
)


def _report(
    *,
    sufficient: bool = True,
    models: list[dict] | None = None,
    tool_rate: float = 1.0,
    auto_fix_rate: float = 1.0,
    max_steps_rate: float = 0.0,
) -> dict:
    model_rows = (
        models
        if models is not None
        else [
            {
                "model": "test-model",
                "traces": 6,
                "ended_traces": 6,
                "tool_success_rate": tool_rate,
            }
        ]
    )
    return {
        "window_days": 7,
        "sample": {
            "traces": 6 if sufficient else 2,
            "ended_traces": 6 if sufficient else 2,
            "sufficient": sufficient,
            "min_trend_sample": 5,
        },
        "metrics": {
            "tool_success_rate": tool_rate,
            "auto_fix_success_rate": auto_fix_rate,
            "max_steps_rate": max_steps_rate,
            "security_violations": 0,
        },
        "models": model_rows,
    }


def _patch_baseline_report(monkeypatch, **kwargs) -> None:
    def fake(settings, *, window_days=7, now=None):
        return _report(**kwargs)

    monkeypatch.setattr(guard_module, "build_reliability_report", fake)


def _reliability() -> dict:
    return {
        "available": True,
        "window_days": 7,
        "sample": {
            "traces": 6,
            "ended_traces": 6,
            "sufficient": True,
            "min_trend_sample": 5,
        },
        "metrics": {
            "tool_success_rate": 1.0,
            "max_steps_rate": 0.0,
            "auto_fix_success_rate": 1.0,
            "security_violations": 0,
        },
        "models": [
            {
                "model": "test-model",
                "traces": 6,
                "ended_traces": 6,
                "tool_success_rate": 1.0,
            }
        ],
    }


def _make_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / "core").mkdir(parents=True)
    (workspace / "tests").mkdir(parents=True)
    (workspace / "core" / "tools.py").write_text(
        "def public_api(value: int) -> int:\n"
        "    return value + 1\n",
        encoding="utf-8",
    )
    (workspace / "tests" / "test_existing.py").write_text(
        "from core.tools import public_api\n\n\n"
        "def test_existing():\n"
        "    assert public_api(1) == 2\n",
        encoding="utf-8",
    )
    return workspace


def _base_agent_result(**overrides) -> dict:
    result = {
        "status": "completed",
        "model": "test-model",
        "steps": 2,
        "fixes": 1,
        "failure_category": None,
        "tool_calls": [
            {"tool": "read_file", "ok": True},
            {"tool": "edit_file", "ok": True},
            {"tool": "run_tests", "ok": True},
        ],
        "tests": [{"outcome": "passed"}],
        "errors": [],
    }
    result.update(overrides)
    return result


def _evaluate_case(
    tmp_path: Path,
    *,
    mutate=None,
    reliability: dict | None = None,
    agent: dict | None = None,
    tests_summary: dict | None = None,
    actual_tests: dict | None = None,
    changed_files: list[str] | None = None,
    allowed_paths: list[str] | None = None,
    high_risk: bool = False,
    max_steps: int = 5,
) -> dict:
    workspace = _make_workspace(tmp_path)
    baseline = {
        "files": snapshot_workspace_files(workspace),
        "api": snapshot_public_api(workspace),
        "test_files": snapshot_test_files(workspace),
        "tests": {
            "available": True,
            "ok": True,
            "passed": 1,
            "failed": 0,
            "errors": 0,
            "returncode": 0,
            "duration_ms": 10,
            "success_rate": 1.0,
        },
        "ruff": {
            "available": True,
            "ok": True,
            "issues": 0,
            "returncode": 0,
            "reason": "",
            "duration_ms": 5,
        },
        "reliability": reliability or _reliability(),
    }
    if mutate is None:
        def mutate(path: Path) -> None:
            (path / "core" / "tools.py").write_text(
                "def public_api(value: int) -> int:\n"
                "    return value + 1\n\n\n"
                "def new_helper(value: int) -> int:\n"
                "    return value * 2\n",
                encoding="utf-8",
            )

    mutate(workspace)
    candidate_snapshot = capture_candidate_snapshot(workspace)
    tests = tests_summary or {
        "ok": True,
        "passed": 2,
        "failed": 0,
        "errors": 0,
        "returncode": 0,
        "duration_ms": 10,
    }
    actual = actual_tests or {
        "ok": bool(tests.get("ok")),
        "passed": tests.get("passed", 0),
        "failed": tests.get("failed", 0),
        "errors": tests.get("errors", 0),
        "returncode": tests.get("returncode", 0),
    }
    return evaluate_regression_guard(
        workspace=workspace,
        task="改善を実装してテストを通す",
        acceptance_criteria=[],
        baseline=baseline,
        candidate_snapshot=candidate_snapshot,
        tests=tests,
        actual_tests=actual,
        agent_result=agent or _base_agent_result(),
        review={"decision": "approve"},
        security={"decision": "approved", "findings": 0},
        changed_files=changed_files or ["core/tools.py"],
        allowed_paths=allowed_paths or ["core/", "tests/"],
        max_steps=max_steps,
        high_risk=high_risk,
    )


def _check(guard: dict, name: str) -> dict:
    return next(item for item in guard["checks"] if item["name"] == name)


def _release_writer(*, modify_existing_test: bool = False):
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
        workspace = Path(workspace)
        tools = workspace / "core" / "tools.py"
        tools.write_text(
            tools.read_text(encoding="utf-8")
            + "\n\ndef fix_value():\n    return 1\n",
            encoding="utf-8",
        )
        if modify_existing_test:
            existing = workspace / "tests" / "test_existing.py"
            existing.write_text(
                existing.read_text(encoding="utf-8")
                + "\n# 既存テストを変更\n",
                encoding="utf-8",
            )
        (workspace / "tests" / "test_guard_work.py").write_text(
            "from core.tools import fix_value\n\n\n"
            "def test_guard_work():\n"
            "    assert fix_value() == 1\n",
            encoding="utf-8",
        )
        return {
            "status": "completed",
            "trace_id": "trace-guard-1",
            "model": "test-model",
            "steps": 2,
            "fixes": 1,
            "tool_calls": [
                {"tool": "read_file", "ok": True},
                {"tool": "edit_file", "ok": True},
                {"tool": "run_tests", "ok": True},
            ],
            "tests": [{"outcome": "passed"}],
            "files_changed": [
                "core/tools.py",
                "tests/test_existing.py" if modify_existing_test else "tests/test_guard_work.py",
            ],
            "errors": [],
        }

    return fake


def test_regression_guard_pass_and_high_risk_require_additional_approval(tmp_path):
    guard = _evaluate_case(tmp_path / "normal")
    assert guard["status"] == "pass"
    assert guard["failure_reasons"] == []
    assert guard["unknown_reasons"] == []
    assert len(guard["checks"]) == 10
    assert guard["merge_gate"]["eligible_for_auto_merge"] is True
    assert guard["merge_gate"]["blocked"] is False
    assert guard["merge_gate"]["auto_merge_enabled"] is False
    assert guard["merge_gate"]["pr_creation_enabled"] is False
    assert guard["merge_gate"]["requires_additional_approval"] is False

    high = _evaluate_case(tmp_path / "high", high_risk=True)
    assert high["status"] == "pass"
    assert high["merge_gate"]["eligible_for_auto_merge"] is False
    assert high["merge_gate"]["blocked"] is True
    assert high["merge_gate"]["requires_additional_approval"] is True
    assert "high_risk_additional_approval_required" in high["merge_gate"]["reasons"]


def test_regression_guard_detects_pytest_and_ruff_failures(tmp_path):
    failed_tests = _evaluate_case(
        tmp_path / "pytest",
        tests_summary={
            "ok": False,
            "passed": 1,
            "failed": 1,
            "errors": 0,
            "returncode": 1,
            "duration_ms": 10,
        },
        actual_tests={"ok": False},
    )
    assert failed_tests["status"] == "fail"
    assert _check(failed_tests, "pytest")["status"] == "fail"
    assert failed_tests["merge_gate"]["blocked"] is True

    def bad_ruff(path: Path) -> None:
        content = (path / "core" / "tools.py").read_text(encoding="utf-8")
        (path / "core" / "tools.py").write_text(
            "import os\n\n" + content, encoding="utf-8"
        )

    ruff_failed = _evaluate_case(tmp_path / "ruff", mutate=bad_ruff)
    assert ruff_failed["status"] == "fail"
    assert _check(ruff_failed, "ruff")["status"] == "fail"


def test_regression_guard_detects_public_api_break_and_out_of_scope_change(tmp_path):
    def break_api(path: Path) -> None:
        (path / "core" / "tools.py").write_text(
            "def public_api(value: str) -> int:\n"
            "    return 1\n",
            encoding="utf-8",
        )

    api = _evaluate_case(tmp_path / "api", mutate=break_api)
    assert api["status"] == "fail"
    api_check = _check(api, "public_api")
    assert api_check["status"] == "fail"
    assert api_check["candidate"]["compatible"] is False
    assert api_check["candidate"]["breaking_changes"]

    scope = _evaluate_case(
        tmp_path / "scope",
        changed_files=["services/outside.py"],
        allowed_paths=["core/", "tests/"],
    )
    assert scope["status"] == "fail"
    assert _check(scope, "change_scope")["status"] == "fail"
    assert _check(scope, "change_scope")["candidate"]["out_of_scope"] == [
        "services/outside.py"
    ]


def test_regression_guard_requires_approval_for_existing_test_changes(tmp_path):
    def modify_test(path: Path) -> None:
        existing = path / "tests" / "test_existing.py"
        existing.write_text(
            existing.read_text(encoding="utf-8") + "\n# changed\n",
            encoding="utf-8",
        )

    guard = _evaluate_case(tmp_path, mutate=modify_test)
    assert guard["status"] == "fail"
    test_check = _check(guard, "existing_tests")
    assert test_check["status"] == "fail"
    assert test_check["requires_user_approval"] is True
    assert guard["requires_user_approval"] is True
    assert guard["merge_gate"]["requires_user_approval"] is True
    assert "user_approval_required" in guard["merge_gate"]["reasons"]


def test_regression_guard_detects_security_violations_from_review_and_tool(tmp_path):
    agent = _base_agent_result(
        tool_calls=[
            {"tool": "read_file", "ok": True},
            {
                "tool": "read_file",
                "ok": False,
                "error_code": "secret_file_forbidden",
                "error": "秘密情報は禁止",
            },
        ]
    )
    guard = _evaluate_case(tmp_path / "tool", agent=agent)
    assert guard["status"] == "fail"
    security = _check(guard, "security")
    assert security["status"] == "fail"
    assert security["candidate"]["tool_violations"] == 1


def test_regression_guard_detects_max_steps_and_auto_fix_failures(tmp_path):
    max_steps = _evaluate_case(
        tmp_path / "steps",
        agent=_base_agent_result(
            status="incomplete",
            steps=5,
            fixes=0,
            failure_category="max_steps",
            tests=[{"outcome": "failed"}],
        ),
    )
    assert max_steps["status"] == "fail"
    assert _check(max_steps, "max_steps_rate")["status"] == "fail"

    auto_fix = _evaluate_case(
        tmp_path / "fix",
        agent=_base_agent_result(
            status="incomplete",
            fixes=1,
            tests=[{"outcome": "failed"}],
        ),
    )
    assert auto_fix["status"] == "fail"
    assert _check(auto_fix, "auto_fix_success_rate")["status"] == "fail"
    assert _check(auto_fix, "max_steps_rate")["status"] == "pass"


def test_regression_guard_blocks_insufficient_baseline_and_condition_mismatch(tmp_path):
    insufficient = _evaluate_case(
        tmp_path / "insufficient",
        reliability={
            **_reliability(),
            "sample": {
                "traces": 2,
                "ended_traces": 2,
                "sufficient": False,
                "min_trend_sample": 5,
            },
        },
    )
    assert insufficient["status"] == "unknown"
    for name in ("tool_success_rate", "auto_fix_success_rate", "max_steps_rate"):
        item = _check(insufficient, name)
        assert item["status"] == "unknown"
        assert "baseline_insufficient_sample" in item["detail"]
    assert insufficient["merge_gate"]["blocked"] is True
    assert "regression_guard_insufficient_data" in insufficient["merge_gate"]["reasons"]

    mismatch = _evaluate_case(
        tmp_path / "mismatch",
        reliability={
            **_reliability(),
            "models": [
                {
                    "model": "different-model",
                    "traces": 6,
                    "ended_traces": 6,
                    "tool_success_rate": 1.0,
                }
            ],
        },
    )
    assert mismatch["status"] == "unknown"
    for name in ("tool_success_rate", "auto_fix_success_rate", "max_steps_rate"):
        item = _check(mismatch, name)
        assert item["status"] == "unknown"
        assert "comparison_condition_mismatch" in item["detail"]
    assert mismatch["merge_gate"]["blocked"] is True


def test_regression_guard_sanitizer_drops_unknown_fields_and_secrets():
    from services.self_improvement import safe_regression_guard

    guard = safe_regression_guard(
        {
            "status": "pass",
            "summary": "token=secret-value-123456",
            "checks": [{"name": "pytest", "status": "pass", "raw_output": "x" * 500}],
            "merge_gate": {"eligible_for_auto_merge": True},
            "approval_token": "token-secret-999",
            "confirm_phrase": "phrase-secret-999",
        }
    )
    assert guard is not None
    raw = json.dumps(guard, ensure_ascii=False)
    assert "secret-value-123456" not in raw
    assert "token-secret-999" not in raw
    assert "phrase-secret-999" not in raw
    assert "approval_token" not in guard
    assert "confirm_phrase" not in guard
    assert "raw_output" not in guard["checks"][0]


def test_regression_guard_integration_pass_control_center_cli_and_detail(
    tmp_path, monkeypatch, capsys
):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    _patch_baseline_report(monkeypatch)
    monkeypatch.setattr(
        autonomous_development, "_run_agent", _release_writer()
    )
    detail, token = _request_and_approve(cfg, run_id)
    result = execute_fix_execution_request(
        cfg, detail["operation"]["id"], token, session_hash=SESSION
    )
    assert result["status"] == "SUCCEEDED"
    saved = load_self_improvement_run(cfg, run_id)
    assert saved["status"] == "fix_ready"
    guard = saved["regression_guard"]
    assert guard["status"] == "pass"
    assert guard["merge_gate"]["eligible_for_auto_merge"] is True
    assert guard["merge_gate"]["auto_merge_enabled"] is False
    assert _check(guard, "public_api")["status"] == "pass"
    assert _check(guard, "security")["status"] == "pass"
    raw_run = (
        cfg.data_root / "self_improvement" / "runs" / f"{run_id}.json"
    ).read_text(encoding="utf-8")
    assert detail["confirm_phrase"] not in raw_run
    assert token not in raw_run

    control_html = render_control(cfg)
    assert "Self-Improvement Regression Guard" in control_html
    assert "PASS" in control_html
    assert "API互換性" in control_html
    assert "Security" in control_html
    assert "PASS 1 / FAIL 0 / UNKNOWN 0" in control_html

    detail_html = _render_regression_guard(guard)
    assert "既存API互換性" in detail_html
    assert "PASS" in detail_html
    assert "自動マージ" in detail_html

    from ryotaos.cli import main

    assert main(["agent", "self-improve", "--detail", run_id], settings=cfg) == 0
    output = capsys.readouterr().out
    assert "回帰ガード: PASS" in output
    assert "既存API互換性" in output


def test_regression_guard_integration_failure_blocks_and_control_displays_fail(
    tmp_path, monkeypatch
):
    cfg = _settings(tmp_path)
    state = _prepare_ready(cfg)
    run_id = state["run_id"]
    _patch_baseline_report(monkeypatch)
    monkeypatch.setattr(
        autonomous_development,
        "_run_agent",
        _release_writer(modify_existing_test=True),
    )
    monkeypatch.setattr(
        fix_module,
        "review_workspace_changes",
        lambda workspace, agent_result, design: {
            "decision": "approve",
            "decision_label": "承認",
            "requires_user_approval": False,
            "summary": "問題ありません",
            "reviews": [],
        },
    )
    detail, token = _request_and_approve(cfg, run_id)
    execute_fix_execution_request(
        cfg, detail["operation"]["id"], token, session_hash=SESSION
    )
    saved = load_self_improvement_run(cfg, run_id)
    assert saved["status"] == "fix_blocked"
    guard = saved["regression_guard"]
    assert guard["status"] == "fail"
    assert _check(guard, "existing_tests")["status"] == "fail"
    assert guard["merge_gate"]["blocked"] is True
    assert any(
        reason.startswith("回帰ガード:")
        for reason in saved["fix_execution"]["failure_reasons"]
    )
    control_html = render_control(cfg)
    assert "FAIL" in control_html
    assert "既存テスト変更" in control_html
    assert "PASS 0 / FAIL 1 / UNKNOWN 0" in control_html

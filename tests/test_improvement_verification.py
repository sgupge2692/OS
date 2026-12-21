from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from core.config import Settings
from core.improvement_verification import (
    ImprovementVerificationError,
    compare_benchmark_reports,
    verify_improvement,
)
from core.reliability_dashboard import build_reliability_dashboard
from ryotaos.cli import main


def _settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _report(
    *,
    test_success_rate=0.5,
    security_violations=1,
    total_tokens=1000,
    average_execution_time_ms=1200,
    benchmark_version="2",
    model="test-model",
    tool_prompt_profile="standard",
    context_length=8192,
    cases=None,
):
    if cases is None:
        cases = [{"id": "a", "task_success": test_success_rate >= 0.5, "metrics": {}}]
    return {
        "benchmark_version": benchmark_version,
        "suite": "default",
        "model": model,
        "conditions": {
            "benchmark_version": benchmark_version,
            "suite": "default",
            "model": model,
            "tool_prompt_profile": tool_prompt_profile,
            "model_details": {"context_length": context_length},
            "max_steps": 8,
            "max_fixes": 3,
            "timeout_sec": 120,
            "isolated_workspaces": True,
            "verification": "hidden pytest per case",
            "dependency_profile": "stdlib + pytest only; no network installs",
        },
        "summary": {
            "cases_total": len(cases),
            "test_success_rate": test_success_rate,
            "task_success_rate": test_success_rate,
            "security_violations": security_violations,
            "total_tokens": total_tokens,
            "average_execution_time_ms": average_execution_time_ms,
            "total_execution_time_ms": average_execution_time_ms * len(cases),
        },
        "cases": cases,
    }


def test_compare_reports_improved_when_conditions_match():
    pre = _report(test_success_rate=0.5, security_violations=2, total_tokens=1000)
    post = _report(test_success_rate=0.8, security_violations=1, total_tokens=800)
    result = compare_benchmark_reports(
        pre, post, improvement_id="imp-1", title="改善"
    )
    assert result["conditions_match"] is True
    assert result["mismatches"] == []
    assert result["effect"] == "improved"
    assert result["confirmed"] is True
    assert result["delta"]["test_success_rate"] == 0.3
    assert result["delta"]["security_violations"] == -1
    assert result["delta"]["total_tokens"] == -200
    assert result["delta"]["average_execution_time_ms"] == 0
    assert result["conditions"]["benchmark_version"]["match"] is True
    assert result["conditions"]["context_length"]["match"] is True
    assert result["read_only"] is True
    assert result["external_side_effects"] is False
    assert result["github_creation_enabled"] is False


def test_compare_reports_does_not_compare_when_conditions_differ():
    pre = _report(test_success_rate=0.4)
    post = _report(
        test_success_rate=0.9,
        model="other-model",
        tool_prompt_profile="explicit_schema",
        context_length=4096,
    )
    result = compare_benchmark_reports(pre, post)
    assert result["conditions_match"] is False
    assert result["effect"] == "unknown"
    assert result["confirmed"] is False
    assert "効果不明" in result["summary"]
    mismatch_fields = {item["field"] for item in result["mismatches"]}
    assert {"model", "tool_prompt_profile", "context_length"} <= mismatch_fields
    assert all(value is None for value in result["delta"].values())
    assert result["pre"]["test_success_rate"] == 0.4
    assert result["post"]["test_success_rate"] == 0.9


def test_compare_reports_regressed_and_unknown_without_metrics():
    pre = _report(test_success_rate=0.7, security_violations=0)
    post = _report(test_success_rate=0.7, security_violations=2)
    result = compare_benchmark_reports(pre, post)
    assert result["effect"] == "regressed"
    assert result["confirmed"] is True

    missing = _report(test_success_rate=0.7)
    missing["summary"].pop("test_success_rate")
    missing["cases"] = [{"id": "a", "metrics": {}}]
    result = compare_benchmark_reports(_report(), missing)
    assert result["conditions_match"] is True
    assert result["effect"] == "unknown"
    assert result["confirmed"] is False


def test_verify_improvement_saves_only_when_requested_and_dashboard_reads_result(tmp_path):
    cfg = _settings(tmp_path)
    pre_path = tmp_path / "pre.json"
    post_path = tmp_path / "post.json"
    pre_path.write_text(
        json.dumps(_report(test_success_rate=0.5)), encoding="utf-8"
    )
    post_path.write_text(
        json.dumps(_report(test_success_rate=0.75)), encoding="utf-8"
    )
    result = verify_improvement(pre_path, post_path)
    assert result["saved"] is False
    assert not (cfg.data_root).exists()

    results_file = cfg.data_root / "logs" / "improvement_verifications.jsonl"
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    result = verify_improvement(
        pre_path,
        post_path,
        improvement_id="imp-42",
        title="テスト修正改善",
        results_file=results_file,
        now=now,
    )
    assert result["saved"] is True
    assert results_file.is_file()
    dashboard = build_reliability_dashboard(cfg, now=now)
    saved = dashboard["improvement_results"][0]
    assert saved["improvement_id"] == "imp-42"
    assert saved["effect"] == "improved"
    assert saved["conditions_match"] is True
    assert saved["benchmark_version"] == "2"

    with pytest.raises(ImprovementVerificationError):
        verify_improvement(tmp_path / "missing.json", post_path)


def test_verify_cli_json_and_save(tmp_path, capsys):
    cfg = _settings(tmp_path)
    pre_path = tmp_path / "pre.json"
    post_path = tmp_path / "post.json"
    pre_path.write_text(
        json.dumps(_report(test_success_rate=0.5)), encoding="utf-8"
    )
    post_path.write_text(
        json.dumps(_report(test_success_rate=0.75)), encoding="utf-8"
    )
    code = main(
        [
            "agent",
            "verify",
            "--pre",
            str(pre_path),
            "--post",
            str(post_path),
            "--improvement-id",
            "cli-1",
            "--save",
            "--json",
        ],
        settings=cfg,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["effect"] == "improved"
    assert payload["saved"] is True
    assert (cfg.data_root / "logs" / "improvement_verifications.jsonl").is_file()

    code = main(
        [
            "agent",
            "verify",
            "--pre",
            str(pre_path),
            "--post",
            str(post_path),
        ],
        settings=cfg,
    )
    assert code == 0
    output = capsys.readouterr().out
    assert "改善検証: improved" in output
    assert "条件一致: はい" in output

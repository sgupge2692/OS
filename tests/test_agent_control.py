from __future__ import annotations

import json
from datetime import UTC, datetime

from core.agent_control import control_center
from core.config import Settings
from core.gui_write import GuiWriteStore
from core.state import JobStore


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_control_center_empty_does_not_create_databases(tmp_path):
    cfg = settings(tmp_path)
    data = control_center(cfg, now=datetime(2026, 12, 16, tzinfo=UTC))

    assert data["generated_at"].startswith("2026-12-16")
    assert data["jobs"]["available"] is False
    assert data["approvals"]["available"] is False
    assert data["approvals"]["pending"] == []
    assert data["benchmark"]["available"] is False
    assert data["benchmark_latest"] is None
    assert data["review_comparisons"] == []
    assert not (cfg.data_root / "gui_operations.db").exists()
    assert not cfg.database.exists()
    assert [agent["name"] for agent in data["agents"]] == [
        "Main Agent",
        "Coding Agent",
        "Local Coding Agent",
        "Downloads Watcher",
    ]


def test_control_center_reads_agent_log_and_errors(tmp_path):
    cfg = settings(tmp_path)
    log_dir = cfg.log_file.parent
    log_dir.mkdir(parents=True)
    entries = [
        {
            "timestamp": "2026-12-16T00:00:00+00:00",
            "query": "今日のまとめ",
            "intent": "daily.summary",
            "skill": "personal.daily",
            "read_only": True,
            "status": "ok",
            "message": "ok",
            "errors": [],
            "trace_id": "a",
        },
        {
            "timestamp": "2026-12-16T00:05:00+00:00",
            "query": "学習を記録",
            "intent": "study.log",
            "skill": "university.study",
            "read_only": False,
            "status": "error",
            "message": "失敗",
            "errors": ["DB error"],
            "trace_id": "b",
        },
    ]
    (log_dir / "agent_executions.jsonl").write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
        encoding="utf-8",
    )

    data = control_center(cfg, now=datetime(2026, 12, 16, 0, 10, tzinfo=UTC))

    assert data["history"][0]["skill"] == "university.study"
    assert data["agents"][0]["state"] == "要確認"
    assert data["agents"][0]["last_skill"] == "university.study"
    assert any(item["source"] == "agent" and item["message"] == "失敗" for item in data["errors"])


def test_control_center_reads_jobs_and_approvals(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir(parents=True)

    store = JobStore(cfg.database)
    active, _ = store.create_job("lecture.mp4", "fp-active", course_id="os", status="TRANSCRIBING")
    failed, _ = store.create_job("broken.mp4", "fp-failed", course_id="os")
    store.update(failed.id, status="FAILED", error="ffmpeg failed")

    write_store = GuiWriteStore(cfg.data_root / "gui_operations.db")
    pending = write_store.create_operation(
        "study.session.add",
        {"course": "os", "minutes": 30},
        "session-hash",
    )

    data = control_center(cfg, now=datetime(2026, 12, 16, tzinfo=UTC))

    assert data["jobs"]["available"] is True
    assert data["jobs"]["active"] == 1
    assert data["jobs"]["attention"] == 1
    assert data["running_jobs"][0]["id"] == active.id
    assert data["jobs"]["errors"][0]["id"] == failed.id
    assert data["approvals"]["available"] is True
    assert data["approvals"]["pending"][0]["id"] == pending.id
    assert data["approvals"]["dry_run"] is True


def test_control_center_agent_skill_tool_and_model_analytics(tmp_path):
    cfg = settings(tmp_path)
    log_dir = cfg.log_file.parent
    log_dir.mkdir(parents=True)
    main_entries = [
        {
            "timestamp": "2026-12-16T00:00:00+00:00",
            "agent": "main_agent",
            "intent": "daily.summary",
            "skill": "personal.daily",
            "read_only": True,
            "status": "ok",
            "message": "ok",
            "errors": [],
            "duration_ms": 100,
        },
        {
            "timestamp": "2026-12-16T00:05:00+00:00",
            "agent": "main_agent",
            "intent": "study.log",
            "skill": "university.study",
            "read_only": False,
            "status": "error",
            "message": "失敗",
            "errors": ["Ollama timeout"],
            "duration_ms": 300,
        },
        {
            "timestamp": "2026-12-16T00:06:00+00:00",
            "agent": "main_agent",
            "intent": "study.log",
            "skill": "university.study",
            "read_only": False,
            "status": "needs_confirmation",
            "message": "確認待ち",
            "errors": [],
            "duration_ms": 50,
        },
    ]
    (log_dir / "agent_executions.jsonl").write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in main_entries) + "\n",
        encoding="utf-8",
    )
    coding_entries = [
        {
            "timestamp": "2026-12-16T01:00:00+00:00",
            "status": "completed",
            "summary": "実装完了",
            "model": "qwen2.5-coder:14b",
            "duration_ms": 1000,
            "errors": [],
            "tool_calls": [
                {"tool": "write_file", "ok": True, "duration_ms": 100},
                {"tool": "run_tests", "ok": True, "duration_ms": 200},
            ],
        },
        {
            "timestamp": "2026-12-16T01:05:00+00:00",
            "status": "incomplete",
            "summary": "テスト失敗",
            "model": "qwen2.5-coder:14b",
            "duration_ms": 500,
            "errors": ["tests failed: assert 1 == 2"],
            "tool_calls": [
                {"tool": "run_tests", "ok": False, "duration_ms": 300},
            ],
        },
        {
            "timestamp": "2026-12-16T01:10:00+00:00",
            "status": "error",
            "summary": "権限エラー",
            "model": "llama3.2:3b",
            "duration_ms": 200,
            "errors": ["permission denied"],
            "tool_calls": [
                {"tool": "edit_file", "ok": False, "duration_ms": 50},
            ],
            "tests": [
                {
                    "command": ["pytest", "-q"],
                    "outcome": "failed",
                    "returncode": 1,
                }
            ],
        },
    ]
    coding_dir = cfg.data_root / "logs"
    coding_dir.mkdir(parents=True)
    (coding_dir / "coding_agent.jsonl").write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in coding_entries) + "\n",
        encoding="utf-8",
    )

    data = control_center(cfg, now=datetime(2026, 12, 16, 1, 15, tzinfo=UTC))

    agents = {item["agent"]: item for item in data["agent_analytics"]}
    assert agents["main_agent"]["runs"] == 3
    assert agents["main_agent"]["successes"] == 1
    assert agents["main_agent"]["errors"] == 1
    assert agents["main_agent"]["avg_ms"] == 150
    assert agents["Local Coding Agent"]["runs"] == 3
    assert agents["Local Coding Agent"]["successes"] == 1
    assert agents["Local Coding Agent"]["errors"] == 2
    assert agents["Local Coding Agent"]["p95_ms"] == 1000

    skills = {item["skill"]: item for item in data["skill_history"]}
    assert skills["university.study"]["calls"] == 2
    assert skills["university.study"]["errors"] == 1
    assert skills["local_coding_agent"]["calls"] == 3

    categories = {item["category"]: item for item in data["error_categories"]}
    assert categories["timeout"]["count"] == 1
    assert categories["llm"]["count"] == 1
    assert categories["permission"]["count"] == 1
    assert categories["test_failure"]["count"] == 1

    assert data["tool_calling"]["total"] == 4
    assert data["tool_calling"]["ok"] == 2
    assert data["tool_calling"]["failed"] == 2
    assert data["tool_calling"]["success_rate"] == 0.5
    tools = {item["tool"]: item for item in data["tool_calling"]["by_tool"]}
    assert tools["run_tests"]["calls"] == 2
    assert tools["run_tests"]["failed"] == 1
    assert tools["write_file"]["success_rate"] == 1.0

    models = {item["model"]: item for item in data["model_usage"]}
    assert models["qwen2.5-coder:14b"]["runs"] == 2
    assert models["qwen2.5-coder:14b"]["errors"] == 1
    assert models["llama3.2:3b"]["runs"] == 1

    assert data["coding_history"][0]["agent"] == "Local Coding Agent"
    assert data["coding_history"][0]["message"] == "権限エラー"
    assert data["coding_history"][0]["tests"] == [
        {"command": "pytest -q", "outcome": "failed", "returncode": 1}
    ]
    assert any(item["source"] == "coding" for item in data["errors"])
    assert data["agents"][2]["name"] == "Local Coding Agent"
    assert data["agents"][2]["state"] == "要確認"


def test_agent_control_cli_json(tmp_path, capsys):
    from ryotaos.cli import main

    cfg = settings(tmp_path)
    log_dir = cfg.log_file.parent
    log_dir.mkdir(parents=True)
    (log_dir / "agent_executions.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-16T00:00:00+00:00",
                "agent": "main_agent",
                "skill": "personal.daily",
                "status": "ok",
                "message": "ok",
                "duration_ms": 12,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    assert main(["agent", "control", "--json"], settings=cfg) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["agent_analytics"][0]["agent"] == "main_agent"
    assert data["tool_calling"]["total"] == 0
    assert not (cfg.data_root / "gui_operations.db").exists()


def test_control_center_reads_benchmark_and_review_comparison(tmp_path):
    cfg = settings(tmp_path)
    benchmark_dir = cfg.data_root / "benchmark"
    workspace_dir = cfg.data_root / "workspace"
    benchmark_dir.mkdir(parents=True)
    workspace_dir.mkdir(parents=True)
    report = {
        "model": "qwen2.5-coder:14b",
        "finished_at": "2026-12-19T10:00:00+00:00",
        "conditions": {"model": "qwen2.5-coder:14b"},
        "summary": {
            "cases_total": 2,
            "tasks_succeeded": 1,
            "task_success_rate": 0.5,
            "test_success_rate": 0.75,
            "average_execution_time_ms": 1200,
            "average_inference_time_ms": 900,
            "total_fix_attempts": 2,
            "auto_fix_cases_attempted": 1,
            "auto_fix_cases_succeeded": 1,
            "auto_fix_cases_failed": 0,
            "tool_calling_success_rate": 0.8,
            "memory_peak_mb": 256.0,
            "model_memory_peak_mb": 8192.0,
            "model_memory_vram_peak_mb": 7168.0,
            "failure_categories": {"test_failure": 1, "none": 1},
            "security_violations": 0,
        },
        "cases": [
            {
                "id": "python_bug_fix",
                "title": "Python bug fix",
                "category": "python",
                "model": "qwen2.5-coder:14b",
                "task_success": True,
                "failure_category": "none",
                "metrics": {
                    "execution_time_ms": 800,
                    "inference_time_ms": 600,
                    "fix_attempts": 1,
                    "memory_usage_mb": 200.0,
                    "model_memory_usage_mb": 8192.0,
                    "tool_calling_success_rate": 1.0,
                    "tests_passed": 2,
                    "tests_failed": 0,
                    "tests_errors": 0,
                    "auto_fix_attempted": True,
                    "auto_fix_succeeded": True,
                },
            },
            {
                "id": "sqlite_crud",
                "title": "SQLite CRUD",
                "category": "database",
                "task_success": False,
                "failure_category": "test_failure",
                "metrics": {"execution_time_ms": 1600, "fix_attempts": 1},
            },
        ],
    }
    (benchmark_dir / "qwen-bench-report.json").write_text(
        json.dumps(report, ensure_ascii=False), encoding="utf-8"
    )
    (benchmark_dir / "broken-report.json").write_text("{bad json", encoding="utf-8")
    comparison = {
        "evaluation": "coding_agent_single_vs_multi_agent_review",
        "generated_at": "2026-12-19T11:00:00+00:00",
        "model": "qwen2.5-coder:14b",
        "task": "FizzBuzz を作って",
        "results": {
            "A": {
                "strategy": "coding_agent_only",
                "metrics": {
                    "test_success_rate": 0.5,
                    "bugs_found": 2,
                    "security_findings": 0,
                    "implementation_time_ms": 5000,
                    "inference_time_ms": 4000,
                    "token_usage": {"total": 1200},
                    "fixes": 1,
                    "review_findings": 0,
                },
            },
            "B": {
                "strategy": "coding_agent_multi_agent_review",
                "metrics": {
                    "test_success_rate": 1.0,
                    "bugs_found": 1,
                    "security_findings": 0,
                    "implementation_time_ms": 6500,
                    "inference_time_ms": 5200,
                    "token_usage": {"total": 1500},
                    "fixes": 0,
                    "review_findings": 3,
                },
            },
        },
    }
    (workspace_dir / "fizzbuzz-ab-report.json").write_text(
        json.dumps(comparison, ensure_ascii=False), encoding="utf-8"
    )

    data = control_center(cfg, now=datetime(2026, 12, 19, 12, 0, tzinfo=UTC))

    assert data["benchmark"]["available"] is True
    assert data["benchmark"]["errors"]
    latest = data["benchmark_latest"]
    assert latest["model"] == "qwen2.5-coder:14b"
    assert latest["task_success_rate"] == 0.5
    assert latest["average_execution_time_ms"] == 1200
    assert latest["memory_peak_mb"] == 256.0
    assert latest["failure_categories"] == {"test_failure": 1, "none": 1}
    assert latest["cases"][1]["failure_category"] == "test_failure"
    assert latest["cases"][0]["model_memory_usage_mb"] == 8192.0
    comparison_latest = data["review_comparison_latest"]
    assert comparison_latest["model"] == "qwen2.5-coder:14b"
    assert comparison_latest["arms"]["A"]["test_success_rate"] == 0.5
    assert comparison_latest["arms"]["B"]["token_total"] == 1500
    assert comparison_latest["arms"]["B"]["review_findings"] == 3


def test_control_center_reads_benchmark_v2_metrics_and_profiles(tmp_path):
    cfg = settings(tmp_path)
    benchmark_dir = cfg.data_root / "benchmark"
    benchmark_dir.mkdir(parents=True)
    report = {
        "model": "gemma2:2b",
        "benchmark_version": "2",
        "finished_at": "2026-12-20T10:00:00+00:00",
        "conditions": {
            "benchmark_version": "2",
            "tool_prompt_profile": "explicit_schema",
            "model_details": {"context_length": 8192, "quantization": "Q4_0"},
        },
        "summary": {
            "cases_total": 8,
            "tasks_succeeded": 2,
            "task_success_rate": 0.25,
            "test_success_rate": 0.5,
            "tests_passed": 8,
            "tests_failed": 8,
            "tests_errors": 0,
            "total_tokens": 4321,
            "token_usage": {"input": 3000, "output": 1321, "total": 4321},
            "tool_calls_total": 10,
            "tool_calls_succeeded": 7,
            "tool_calls_failed": 3,
            "tool_calling_success_rate": 0.7,
            "invalid_tool_calls": 2,
            "unknown_tool_calls": 1,
            "repeated_fix_calls": 1,
            "total_fix_attempts": 3,
            "security_violations": 0,
        },
        "cases": [
            {
                "id": "refactoring",
                "title": "Refactor",
                "category": "refactoring",
                "model": "gemma2:2b",
                "benchmark_version": "2",
                "tool_prompt_profile": "explicit_schema",
                "task_success": False,
                "failure_category": "api_contract_violation",
                "metrics": {
                    "execution_time_ms": 1500,
                    "inference_time_ms": 1200,
                    "fix_attempts": 2,
                    "repeated_fix_calls": 1,
                    "memory_usage_mb": 120.0,
                    "model_memory_usage_mb": 1800.0,
                    "tool_calling_success_rate": 0.75,
                    "tool_calls_total": 4,
                    "tool_calls_succeeded": 3,
                    "tool_calls_failed": 1,
                    "invalid_tool_calls": 1,
                    "unknown_tool_calls": 0,
                    "security_violations": 0,
                    "tokens_total": 1000,
                    "token_usage": {"input": 700, "output": 300, "total": 1000},
                    "tests_passed": 1,
                    "tests_failed": 2,
                    "tests_errors": 0,
                    "api_compatible": False,
                    "test_integrity_ok": True,
                },
            }
        ],
    }
    (benchmark_dir / "gemma-explicit-report.json").write_text(
        json.dumps(report, ensure_ascii=False), encoding="utf-8"
    )

    data = control_center(cfg, now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
    latest = data["benchmark_latest"]
    assert latest["benchmark_version"] == "2"
    assert latest["tool_prompt_profile"] == "explicit_schema"
    assert latest["model_context_length"] == 8192
    assert latest["total_tokens"] == 4321
    assert latest["token_usage"] == {"input": 3000, "output": 1321, "total": 4321}
    assert latest["tool_calls_total"] == 10
    assert latest["tool_calls_succeeded"] == 7
    assert latest["tool_calls_failed"] == 3
    assert latest["unknown_tool_calls"] == 1
    assert latest["invalid_tool_calls"] == 2
    assert latest["repeated_fix_calls"] == 1
    assert latest["security_violations"] == 0
    case = latest["cases"][0]
    assert case["benchmark_version"] == "2"
    assert case["tool_prompt_profile"] == "explicit_schema"
    assert case["security_violations"] == 0
    assert case["unknown_tool_calls"] == 0
    assert case["invalid_tool_calls"] == 1
    assert case["repeated_fix_calls"] == 1
    assert case["tokens_total"] == 1000
    assert case["api_compatible"] is False
    assert case["test_integrity_ok"] is True

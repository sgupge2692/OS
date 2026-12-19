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

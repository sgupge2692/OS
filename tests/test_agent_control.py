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

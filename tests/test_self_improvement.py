from __future__ import annotations

import fcntl
import json
from datetime import UTC, datetime, timedelta

import pytest

from core.config import Settings
from core.execution_trace import (
    STEP_LIMIT_REACHED,
    TASK_FAILED,
    TASK_STARTED,
    TOOL_CALLED,
    TRACE_LOG_NAME,
)
from ryotaos.cli import main
from services.self_improvement import (
    STAGE_NAMES,
    SelfImprovementError,
    list_self_improvement_runs,
    load_self_improvement_run,
    resume_self_improvement,
    run_self_improvement,
)


def _settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _event(trace_id, event, timestamp, seq, **data):
    return {
        "timestamp": timestamp,
        "trace_id": trace_id,
        "event": event,
        "seq": seq,
        "data": data,
    }


def _write_trace(cfg, events):
    path = cfg.data_root / "logs" / TRACE_LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for entry in events:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _seed(cfg, reference: datetime | None = None):
    base = reference or datetime(2026, 12, 20, 10, 0, tzinfo=UTC)

    def timestamp(offset_seconds: int) -> str:
        return (base + timedelta(seconds=offset_seconds)).isoformat()

    events = []
    for index in range(3):
        events.append(
            _event(
                "repeat-trace",
                TOOL_CALLED,
                timestamp(index),
                index + 1,
                tool="read_file",
            )
        )
    events.append(
        _event(
            "repeat-trace",
            TASK_FAILED,
            timestamp(4),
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
                timestamp(60),
                1,
                model="m",
                max_steps=2,
            ),
            _event(
                "steps-trace",
                STEP_LIMIT_REACHED,
                timestamp(61),
                2,
                step=2,
                max_steps=2,
            ),
        ]
    )
    _write_trace(cfg, events)


def test_run_self_improvement_persists_resumable_awaiting_approval_state(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    data = run_self_improvement(cfg, window_days=7, now=now)
    assert data["run_count"] >= 1
    assert data["awaiting_approval"] == data["run_count"]
    assert data["github_creation_enabled"] is False
    assert data["read_only_analysis"] is True
    run = data["runs"][0]
    assert run["status"] == "awaiting_approval"
    assert run["stage"] == "approval"
    assert run["approval"]["status"] == "pending"
    assert run["safety"]["requires_user_approval"] is True
    assert run["safety"]["github_issue_created"] is False
    assert [item["name"] for item in run["stages"]] == list(STAGE_NAMES)
    assert [item["status"] for item in run["stages"][:5]] == [
        "ok",
        "ok",
        "ok",
        "ok",
        "awaiting",
    ]
    assert all(item["status"] == "pending" for item in run["stages"][5:])
    assert run["proposal"]["acceptance_criteria"]
    assert run["proposal"]["trace_ids"]
    state_path = (
        cfg.data_root
        / "self_improvement"
        / "runs"
        / f"{run['run_id']}.json"
    )
    assert state_path.is_file()
    assert not cfg.database.exists()
    loaded = load_self_improvement_run(cfg, run["run_id"])
    assert loaded["proposal_id"] == run["proposal_id"]
    assert run["run_id"] in {item["run_id"] for item in list_self_improvement_runs(cfg)}

    again = run_self_improvement(cfg, window_days=7, now=now)
    assert {item["run_id"] for item in again["runs"]} == {
        item["run_id"] for item in data["runs"]
    }
    assert len(list_self_improvement_runs(cfg, limit=100)) == data["run_count"]


def test_resume_self_improvement_is_safe_and_rejects_missing_or_corrupt_state(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    run = run_self_improvement(cfg, window_days=7, now=now)["runs"][0]
    resumed = resume_self_improvement(cfg, run["run_id"], now=now)
    assert resumed["resumed_at"] == now.isoformat()
    assert resumed["status"] == "awaiting_approval"

    with pytest.raises(SelfImprovementError):
        resume_self_improvement(cfg, "missing-run")

    bad = cfg.data_root / "self_improvement" / "runs" / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    assert all(item["run_id"] != "bad" for item in list_self_improvement_runs(cfg))


def test_self_improvement_blocks_concurrent_resume_without_bypassing_approval(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    run = run_self_improvement(cfg, window_days=7, now=now)["runs"][0]
    run_id = run["run_id"]
    lock_path = (
        cfg.data_root / "self_improvement" / "runs" / f"{run_id}.lock"
    )
    with lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(SelfImprovementError):
            resume_self_improvement(cfg, run_id, now=now)
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    resumed = resume_self_improvement(cfg, run_id, now=now)
    assert resumed["status"] == "awaiting_approval"
    assert resumed["stage"] == "approval"
    assert resumed["approval"] == run["approval"]
    assert resumed["approval"]["status"] == "pending"
    assert resumed["approval"]["decision"] is None


def test_self_improvement_empty_and_cli_json(tmp_path, capsys):
    cfg = _settings(tmp_path)
    data = run_self_improvement(cfg)
    assert data["run_count"] == 0
    assert not (cfg.data_root / "self_improvement").exists()
    assert not cfg.database.exists()

    _seed(cfg, reference=datetime.now(UTC) - timedelta(days=1))
    code = main(
        ["agent", "self-improve", "--days", "7", "--json"], settings=cfg
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_count"] >= 1
    assert payload["runs"][0]["status"] == "awaiting_approval"

    code = main(["agent", "self-improve", "--days", "7"], settings=cfg)
    assert code == 0
    output = capsys.readouterr().out
    assert "承認待ち" in output
    assert "GitHub Issue 自動作成: 無効" in output

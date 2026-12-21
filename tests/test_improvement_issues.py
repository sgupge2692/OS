from __future__ import annotations

import json
from datetime import UTC, datetime

from core.config import Settings
from core.execution_trace import (
    STEP_LIMIT_REACHED,
    TASK_FAILED,
    TASK_STARTED,
    TOOL_CALLED,
    TRACE_LOG_NAME,
)
from core.improvement_issues import generate_improvement_issues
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


def _seed_patterns(cfg):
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
    _write_trace(cfg, events)


def test_improvement_issues_contain_required_fields_and_are_draft_only(tmp_path):
    cfg = _settings(tmp_path)
    _seed_patterns(cfg)
    data = generate_improvement_issues(
        cfg,
        window_days=7,
        now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
    )
    assert data["draft_only"] is True
    assert data["read_only"] is True
    assert data["github_creation_enabled"] is False
    assert data["safety"]["auto_create"] is False
    assert data["issue_count"] == 2
    assert data["unique_issue_count"] == 2
    assert data["duplicate_count"] == 0
    issues = {item["pattern_id"]: item for item in data["issues"]}
    repeated = issues["repeated_tool_call"]
    assert repeated["overview"]
    assert repeated["occurrence_count"] == 1
    assert repeated["trace_ids"] == ["repeat-trace"]
    assert repeated["reproduction_conditions"]
    assert repeated["suspected_cause"]
    assert repeated["proposed_improvement"]
    assert repeated["acceptance_criteria"]
    assert repeated["priority"] == "medium"
    steps = issues["max_steps_reached"]
    assert steps["trace_ids"] == ["steps-trace"]
    assert steps["priority"] == "high"
    assert steps["draft_only"] is True
    assert steps["is_duplicate"] is False


def test_improvement_issues_detect_duplicates_by_pattern_title_and_fingerprint(tmp_path):
    cfg = _settings(tmp_path)
    _seed_patterns(cfg)
    data = generate_improvement_issues(
        cfg,
        now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        existing_issues=[
            {"number": 300, "pattern_id": "repeated_tool_call"},
            {"number": 301, "title": "max_steps 到達を削減する"},
            {"number": 302, "fingerprint": "not-a-match"},
        ],
    )
    assert data["issue_count"] == 2
    assert data["unique_issue_count"] == 0
    assert data["duplicate_count"] == 2
    by_id = {item["pattern_id"]: item for item in data["issues"]}
    assert by_id["repeated_tool_call"]["is_duplicate"] is True
    assert by_id["repeated_tool_call"]["duplicate_of"] == "300"
    assert by_id["max_steps_reached"]["duplicate_of"] == "301"


def test_improvement_issues_empty_and_read_only(tmp_path):
    cfg = _settings(tmp_path)
    data = generate_improvement_issues(cfg)
    assert data["issues"] == []
    assert data["issue_count"] == 0
    assert data["github_creation_enabled"] is False
    assert not (cfg.data_root / "logs").exists()
    assert not cfg.database.exists()


def test_improvements_cli_json_output(tmp_path, capsys):
    cfg = _settings(tmp_path)
    _seed_patterns(cfg)
    code = main(["agent", "improvements", "--json"], settings=cfg)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["draft_only"] is True
    assert payload["issue_count"] == 2
    code = main(["agent", "improvements"], settings=cfg)
    assert code == 0
    output = capsys.readouterr().out
    assert "GitHub 自動作成: 無効" in output
    assert "改善 Issue 下書き" in output

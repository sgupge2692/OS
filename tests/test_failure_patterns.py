from __future__ import annotations

import json
from datetime import UTC, datetime

from core.config import Settings
from core.execution_trace import (
    AUTO_FIX_ATTEMPTED,
    COMPLETION_VERIFIED,
    STEP_LIMIT_REACHED,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_STARTED,
    TEST_COMPLETED,
    TOOL_CALLED,
    TRACE_LOG_NAME,
)
from core.failure_patterns import detect_failure_patterns
from ryotaos.cli import main
from services.failure_learning import load_failure_records, record_failure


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


def _write_events(cfg, events):
    path = cfg.data_root / "logs" / TRACE_LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for entry in events:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _write_failures(cfg, records):
    path = cfg.data_root / "logs" / "failure_learning.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def test_failure_patterns_detect_all_patterns_and_deduplicate_trace_ids(tmp_path):
    cfg = _settings(tmp_path)
    ts = "2026-12-20T10:00:00+00:00"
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
    events.append(
        _event(
            "final-trace",
            TASK_STARTED,
            "2026-12-20T10:01:00+00:00",
            1,
            model="m",
        )
    )
    events.append(
        _event(
            "final-trace",
            TOOL_CALLED,
            "2026-12-20T10:01:01+00:00",
            2,
            tool="final",
        )
    )
    events.append(
        _event(
            "final-trace",
            TASK_FAILED,
            "2026-12-20T10:01:02+00:00",
            3,
            status="failed",
            model="m",
        )
    )
    events.extend(
        [
            _event(
                "api-trace",
                TASK_STARTED,
                "2026-12-20T10:02:00+00:00",
                1,
                model="m",
            ),
            _event(
                "api-trace",
                COMPLETION_VERIFIED,
                "2026-12-20T10:02:01+00:00",
                2,
                ok=False,
                api_compatible=False,
                reasons=["公開API互換性違反"],
            ),
            _event(
                "api-trace",
                TASK_FAILED,
                "2026-12-20T10:02:02+00:00",
                3,
                status="incomplete",
                model="m",
                failure_category="api_contract_violation",
            ),
        ]
    )
    events.extend(
        [
            _event(
                "steps-trace",
                TASK_STARTED,
                "2026-12-20T10:03:00+00:00",
                1,
                model="m",
                max_steps=2,
            ),
            _event(
                "steps-trace",
                STEP_LIMIT_REACHED,
                "2026-12-20T10:03:01+00:00",
                2,
                step=2,
                max_steps=2,
            ),
        ]
    )
    events.extend(
        [
            _event(
                "noedit-trace",
                TASK_STARTED,
                "2026-12-20T10:04:00+00:00",
                1,
                model="m",
            ),
            _event(
                "noedit-trace",
                TASK_COMPLETED,
                "2026-12-20T10:04:01+00:00",
                2,
                status="completed",
                model="m",
                files_changed_count=0,
            ),
        ]
    )
    events.extend(
        [
            _event(
                "test-trace",
                TASK_STARTED,
                "2026-12-20T10:05:00+00:00",
                1,
                model="m",
            ),
            _event(
                "test-trace",
                TEST_COMPLETED,
                "2026-12-20T10:05:01+00:00",
                2,
                ok=False,
                outcome="failed",
            ),
            _event(
                "test-trace",
                AUTO_FIX_ATTEMPTED,
                "2026-12-20T10:05:02+00:00",
                3,
                attempt=1,
                outcome="retry",
            ),
            _event(
                "test-trace",
                TASK_FAILED,
                "2026-12-20T10:05:03+00:00",
                4,
                status="incomplete",
                model="m",
                failure_category="test_failure",
            ),
        ]
    )
    old_event = [
        _event(
            "old-trace",
            TASK_STARTED,
            "2026-11-01T10:00:00+00:00",
            1,
            model="m",
        ),
        _event(
            "old-trace",
            TOOL_CALLED,
            "2026-11-01T10:00:01+00:00",
            2,
            tool="read_file",
        ),
        _event(
            "old-trace",
            TOOL_CALLED,
            "2026-11-01T10:00:02+00:00",
            3,
            tool="read_file",
        ),
        _event(
            "old-trace",
            TOOL_CALLED,
            "2026-11-01T10:00:03+00:00",
            4,
            tool="read_file",
        ),
    ]
    _write_events(cfg, events + old_event)
    _write_failures(
        cfg,
        [
            {
                "timestamp": ts,
                "trace_id": "final-trace",
                "task_type": "coding",
                "category": "tool_error",
                "model": "m",
                "status": "failed",
                "steps": 1,
                "fixes": 0,
                "duplicate_calls": 0,
                "errors": ["final is not a tool"],
                "tool_errors": [],
            },
            {
                "timestamp": ts,
                "trace_id": "",
                "task_type": "coding",
                "category": "test_failure",
                "model": "m",
                "status": "incomplete",
                "steps": 2,
                "fixes": 1,
                "duplicate_calls": 0,
                "errors": [],
                "tool_errors": [],
            },
        ],
    )
    data = detect_failure_patterns(
        cfg,
        window_days=7,
        now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
    )
    by_id = {item["id"]: item for item in data["patterns"]}
    assert set(by_id) == {
        "repeated_tool_call",
        "final_tool_misuse",
        "api_compatibility_violation",
        "max_steps_reached",
        "completion_without_file_edit",
        "test_failure_incomplete_fix",
    }
    assert "old-trace" not in by_id["repeated_tool_call"]["trace_ids"]
    assert "repeat-trace" in by_id["repeated_tool_call"]["trace_ids"]
    assert by_id["final_tool_misuse"]["trace_ids"] == ["final-trace"]
    assert by_id["final_tool_misuse"]["count"] == 1
    assert by_id["api_compatibility_violation"]["trace_ids"] == ["api-trace"]
    assert by_id["max_steps_reached"]["trace_ids"] == ["steps-trace"]
    assert by_id["completion_without_file_edit"]["trace_ids"] == ["noedit-trace"]
    assert set(by_id["test_failure_incomplete_fix"]["trace_ids"]) == {"test-trace"}
    assert by_id["test_failure_incomplete_fix"]["count"] == 2
    assert data["read_only"] is True
    assert data["total_patterns"] == 6


def test_failure_patterns_are_read_only_and_empty_without_logs(tmp_path):
    cfg = _settings(tmp_path)
    data = detect_failure_patterns(cfg)
    assert data["patterns"] == []
    assert data["total_occurrences"] == 0
    assert not (cfg.data_root / "logs").exists()
    assert not cfg.database.exists()


def test_record_failure_persists_trace_id(tmp_path):
    learning_file = tmp_path / "logs" / "failure_learning.jsonl"
    record_failure(
        learning_file,
        task="fix tests",
        model="m",
        result={
            "status": "incomplete",
            "trace_id": "trace-123",
            "tests": [{"outcome": "failed"}],
        },
    )
    loaded = load_failure_records(learning_file)
    assert loaded[0]["trace_id"] == "trace-123"


def test_patterns_cli_json(tmp_path, capsys):
    cfg = _settings(tmp_path)
    code = main(["agent", "patterns", "--json"], settings=cfg)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["patterns"] == []
    code = main(["agent", "patterns"], settings=cfg)
    assert code == 0
    assert "検出された失敗パターンはありません" in capsys.readouterr().out

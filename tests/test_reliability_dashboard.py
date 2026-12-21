from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from core.agent_control import control_center
from core.config import Settings
from core.execution_trace import (
    STEP_LIMIT_REACHED,
    TASK_FAILED,
    TASK_STARTED,
    TEST_COMPLETED,
    TOOL_CALLED,
    TOOL_COMPLETED,
    TRACE_LOG_NAME,
)
from core.reliability_dashboard import IMPROVEMENT_RESULTS_LOG_NAME
from services.gui_server import render_control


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


def _write_jsonl(path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for item in items:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")


def test_reliability_dashboard_aggregates_metrics_patterns_and_results(tmp_path):
    cfg = _settings(tmp_path)
    now = datetime.now(UTC)
    started = (now - timedelta(hours=1)).isoformat()
    events = [
        _event(
            "dash-trace",
            TASK_STARTED,
            started,
            1,
            model="dash-model",
            task_type="coding",
            max_steps=2,
        ),
        _event("dash-trace", TOOL_CALLED, started, 2, tool="bogus"),
        _event(
            "dash-trace",
            TOOL_COMPLETED,
            started,
            3,
            tool="bogus",
            ok=False,
            error_code="unknown_tool",
        ),
        _event(
            "dash-trace",
            STEP_LIMIT_REACHED,
            started,
            4,
            step=2,
            max_steps=2,
        ),
        _event(
            "dash-trace",
            TEST_COMPLETED,
            started,
            5,
            ok=False,
            outcome="failed",
        ),
        _event(
            "dash-trace",
            TASK_FAILED,
            (now - timedelta(minutes=30)).isoformat(),
            6,
            status="failed",
            model="dash-model",
            duration_ms=1200,
            tokens_in=10,
            tokens_out=5,
            failure_category="max_steps",
        ),
    ]
    _write_jsonl(cfg.data_root / "logs" / TRACE_LOG_NAME, events)
    _write_jsonl(
        cfg.data_root / "logs" / "failure_learning.jsonl",
        [
            {
                "timestamp": started,
                "trace_id": "dash-trace",
                "task_type": "coding",
                "category": "test_failure",
                "model": "dash-model",
                "status": "failed",
                "steps": 2,
                "fixes": 1,
                "duplicate_calls": 0,
                "errors": ["test failed"],
                "tool_errors": ["unknown_tool"],
            }
        ],
    )
    _write_jsonl(
        cfg.data_root / "logs" / IMPROVEMENT_RESULTS_LOG_NAME,
        [
            {
                "generated_at": now.isoformat(),
                "improvement_id": "improvement-max-steps",
                "title": "max_steps 到達を削減する",
                "effect": "improved",
                "conditions_match": True,
                "benchmark_version": "2",
                "summary": "成功率 +10%",
            }
        ],
    )

    data = control_center(cfg, now=now)
    reliability = data["reliability"]
    assert reliability["available"] is True
    assert reliability["read_only"] is True
    assert reliability["github_creation_enabled"] is False
    assert reliability["period_days"] == 30
    assert set(reliability["windows"]) == {"7", "30"}
    metrics = reliability["report"]["metrics"]
    assert metrics["task_success_rate"] == 0.0
    assert metrics["task_failure_rate"] == 1.0
    assert metrics["tool_success_rate"] == 0.0
    assert metrics["unknown_tool_rate"] == 1.0
    assert metrics["max_steps_rate"] == 1.0
    assert metrics["completion_verification_failure_rate"] is None
    assert reliability["report"]["models"][0]["model"] == "dash-model"
    assert {item["id"] for item in data["reliability_patterns"]} >= {
        "max_steps_reached",
        "test_failure_incomplete_fix",
    }
    candidates = reliability["improvement_candidates"]
    assert candidates
    assert all(item["draft_only"] for item in candidates)
    assert all(item["is_duplicate"] is False for item in candidates)
    assert data["improvement_results"][0]["effect"] == "improved"
    assert data["improvement_results"][0]["conditions_match"] is True


def test_reliability_dashboard_gui_section_and_empty_state(tmp_path):
    cfg = _settings(tmp_path)
    empty = render_control(cfg)
    assert "Agent Reliability Dashboard" in empty
    assert "改善 Issue 候補" in empty
    assert "GitHub への自動作成は無効" in empty
    assert not cfg.database.exists()
    assert not (cfg.data_root / "logs").exists()

    now = datetime.now(UTC)
    started = (now - timedelta(minutes=10)).isoformat()
    _write_jsonl(
        cfg.data_root / "logs" / TRACE_LOG_NAME,
        [
            _event(
                "gui-trace",
                TASK_STARTED,
                started,
                1,
                model="gui-model",
                max_steps=1,
            ),
            _event(
                "gui-trace",
                STEP_LIMIT_REACHED,
                started,
                2,
                step=1,
                max_steps=1,
            ),
            _event(
                "gui-trace",
                TASK_FAILED,
                started,
                3,
                status="failed",
                model="gui-model",
                duration_ms=500,
                failure_category="max_steps",
            ),
        ],
    )
    html = render_control(cfg)
    assert "Agent Reliability Dashboard" in html
    assert "タスク成功率（30日）" in html
    assert "タスク失敗率（30日）" in html
    assert "max_steps 到達" in html
    assert "gui-model" in html
    assert "max_steps 到達を削減する" in html

from __future__ import annotations

import json
from datetime import UTC, datetime

from core.config import Settings
from core.execution_trace import (
    AUTO_FIX_ATTEMPTED,
    COMPLETION_VERIFIED,
    FILE_CHANGED,
    STEP_LIMIT_REACHED,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_STARTED,
    TEST_COMPLETED,
    TOOL_CALLED,
    TOOL_COMPLETED,
    TRACE_LOG_NAME,
)
from core.reliability_analytics import (
    FAILURE_LOG_NAME,
    build_reliability_report,
    load_trace_records,
    reliability_overview,
)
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


def _write_failures(cfg, records):
    path = cfg.data_root / "logs" / FAILURE_LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def test_reliability_report_aggregates_traces_failures_and_models(tmp_path):
    cfg = _settings(tmp_path)
    _write_trace(
        cfg,
        [
            _event(
                "t1",
                TASK_STARTED,
                "2026-12-20T10:00:00+00:00",
                1,
                model="alpha",
                task_type="coding",
                max_steps=5,
            ),
            _event("t1", TOOL_CALLED, "2026-12-20T10:00:01+00:00", 2, tool="write_file"),
            _event(
                "t1",
                TOOL_COMPLETED,
                "2026-12-20T10:00:02+00:00",
                3,
                tool="write_file",
                ok=True,
            ),
            _event(
                "t1",
                FILE_CHANGED,
                "2026-12-20T10:00:03+00:00",
                4,
                path="app.py",
                tool="write_file",
            ),
            _event(
                "t1",
                TEST_COMPLETED,
                "2026-12-20T10:00:04+00:00",
                5,
                ok=False,
                outcome="failed",
            ),
            _event(
                "t1",
                AUTO_FIX_ATTEMPTED,
                "2026-12-20T10:00:05+00:00",
                6,
                attempt=1,
                outcome="retry",
            ),
            _event(
                "t1",
                TEST_COMPLETED,
                "2026-12-20T10:00:06+00:00",
                7,
                ok=True,
                outcome="passed",
            ),
            _event(
                "t1",
                COMPLETION_VERIFIED,
                "2026-12-20T10:00:07+00:00",
                8,
                ok=True,
            ),
            _event(
                "t1",
                TASK_COMPLETED,
                "2026-12-20T10:00:08+00:00",
                9,
                status="completed",
                model="alpha",
                duration_ms=1000,
                tokens_in=60,
                tokens_out=40,
                fixes=1,
            ),
            _event(
                "t2",
                TASK_STARTED,
                "2026-12-18T10:00:00+00:00",
                1,
                model="beta",
                task_type="coding",
                max_steps=3,
            ),
            _event("t2", TOOL_CALLED, "2026-12-18T10:00:01+00:00", 2, tool="bogus"),
            _event(
                "t2",
                TOOL_COMPLETED,
                "2026-12-18T10:00:02+00:00",
                3,
                tool="bogus",
                ok=False,
                error_code="unknown_tool",
            ),
            _event(
                "t2",
                STEP_LIMIT_REACHED,
                "2026-12-18T10:00:03+00:00",
                4,
                step=3,
                max_steps=3,
            ),
            _event(
                "t2",
                COMPLETION_VERIFIED,
                "2026-12-18T10:00:04+00:00",
                5,
                ok=False,
                reasons=["変更なし"],
            ),
            _event(
                "t2",
                TASK_FAILED,
                "2026-12-18T10:00:05+00:00",
                6,
                status="failed",
                model="beta",
                duration_ms=3000,
                tokens_in=20,
                tokens_out=10,
                failure_category="max_steps",
            ),
            _event(
                "t3",
                TASK_STARTED,
                "2026-12-10T10:00:00+00:00",
                1,
                model="alpha",
                task_type="coding",
            ),
            _event(
                "t3",
                TASK_COMPLETED,
                "2026-12-10T10:00:02+00:00",
                2,
                status="completed",
                model="alpha",
                duration_ms=500,
                tokens_in=10,
                tokens_out=10,
            ),
        ],
    )
    _write_failures(
        cfg,
        [
            {
                "timestamp": "2026-12-19T09:00:00+00:00",
                "task_type": "coding",
                "category": "test_failure",
                "model": "beta",
                "status": "failed",
                "steps": 3,
                "fixes": 1,
                "duplicate_calls": 0,
                "errors": ["test failed"],
                "tool_errors": ["unknown_tool"],
            },
            {
                "timestamp": "2026-12-01T09:00:00+00:00",
                "task_type": "coding",
                "category": "timeout",
                "model": "alpha",
                "status": "failed",
                "steps": 1,
                "fixes": 0,
                "duplicate_calls": 0,
                "errors": [],
                "tool_errors": [],
            },
        ],
    )
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    report = build_reliability_report(cfg, window_days=7, now=now)
    metrics = report["metrics"]

    assert report["read_only"] is True
    assert report["sample"]["traces"] == 2
    assert report["sample"]["ended_traces"] == 2
    assert report["sample"]["failure_records"] == 1
    assert metrics["task_success_rate"] == 0.5
    assert metrics["tasks_succeeded"] == 1
    assert metrics["tasks_failed"] == 1
    assert metrics["tool_calls_total"] == 2
    assert metrics["tool_calls_succeeded"] == 1
    assert metrics["unknown_tool_calls"] == 1
    assert metrics["unknown_tool_rate"] == 0.5
    assert metrics["max_steps_reached"] == 1
    assert metrics["max_steps_rate"] == 0.5
    assert metrics["auto_fix_attempts"] == 1
    assert metrics["auto_fix_success_rate"] == 1.0
    assert metrics["completion_verifications"] == 2
    assert metrics["completion_verification_failures"] == 1
    assert metrics["completion_verification_failure_rate"] == 0.5
    assert metrics["avg_execution_time_ms"] == 2000.0
    assert metrics["avg_tokens"] == 65.0
    assert metrics["failure_categories"] == {"test_failure": 1}
    assert metrics["error_categories"]["test_failure"] == 1
    assert metrics["error_categories"]["protocol"] == 1
    assert report["trends"]["available"] is False
    assert "サンプル不足" in report["trends"]["reason"]
    assert report["models"][0]["model"] in {"alpha", "beta"}
    by_model = {item["model"]: item for item in report["models"]}
    assert by_model["alpha"]["task_success_rate"] == 1.0
    assert by_model["beta"]["task_success_rate"] == 0.0
    assert by_model["beta"]["failure_categories"] == {"test_failure": 1}

    report_30 = build_reliability_report(cfg, window_days=30, now=now)
    assert report_30["sample"]["ended_traces"] == 3
    assert report_30["sample"]["failure_records"] == 2
    assert report_30["metrics"]["task_success_rate"] == 0.6667

    overview = reliability_overview(cfg, now=now)
    assert set(overview["windows"]) == {"7", "30"}
    assert overview["read_only"] is True
    assert json.dumps(overview, ensure_ascii=False)


def test_reliability_trend_available_only_with_sufficient_samples(tmp_path):
    cfg = _settings(tmp_path)
    events = []
    for index in range(5):
        trace_id = f"current-{index}"
        events.extend(
            [
                _event(
                    trace_id,
                    TASK_STARTED,
                    "2026-12-18T10:00:00+00:00",
                    1,
                    model="m",
                    task_type="coding",
                ),
                _event(
                    trace_id,
                    TASK_COMPLETED,
                    "2026-12-18T10:00:02+00:00",
                    2,
                    status="completed",
                    model="m",
                    duration_ms=100,
                    tokens_in=5,
                    tokens_out=5,
                ),
            ]
        )
        old_id = f"previous-{index}"
        events.extend(
            [
                _event(
                    old_id,
                    TASK_STARTED,
                    "2026-12-12T10:00:00+00:00",
                    1,
                    model="m",
                    task_type="coding",
                ),
                _event(
                    old_id,
                    TASK_FAILED,
                    "2026-12-12T10:00:02+00:00",
                    2,
                    status="failed",
                    model="m",
                    duration_ms=300,
                    tokens_in=5,
                    tokens_out=5,
                ),
            ]
        )
    _write_trace(cfg, events)
    report = build_reliability_report(
        cfg,
        window_days=7,
        now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
    )
    assert report["trends"]["available"] is True
    assert report["sample"]["trend_available"] is True
    assert report["trends"]["changes"]["task_success_rate"] == 1.0


def test_reliability_is_read_only_and_skips_corrupt_lines(tmp_path):
    cfg = _settings(tmp_path)
    report = build_reliability_report(
        cfg,
        window_days=7,
        now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
    )
    assert report["metrics"]["task_success_rate"] is None
    assert report["metrics"]["tool_success_rate"] is None
    assert report["metrics"]["avg_execution_time_ms"] is None
    assert not (cfg.data_root / "logs").exists()
    assert not cfg.database.exists()

    path = cfg.data_root / "logs" / TRACE_LOG_NAME
    path.parent.mkdir(parents=True)
    path.write_text(
        "{broken\n"
        + json.dumps(_event("bad", "UNKNOWN", "2026-12-20T10:00:00+00:00", 1))
        + "\n"
        + json.dumps(
            _event(
                "ok",
                TASK_STARTED,
                "2026-12-20T10:00:00+00:00",
                1,
                model="m",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    records = load_trace_records(cfg)
    assert len(records) == 1
    assert records[0]["trace_id"] == "ok"
    assert records[0]["status"] == "in_progress"


def test_reliability_cli_json_output(tmp_path, capsys):
    cfg = _settings(tmp_path)
    code = main(["agent", "reliability", "--days", "7", "--json"], settings=cfg)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["window_days"] == 7
    assert payload["read_only"] is True

    code = main(["agent", "reliability", "--days", "30"], settings=cfg)
    assert code == 0
    output = capsys.readouterr().out
    assert "期間: 直近 30 日" in output
    assert "タスク成功率" in output

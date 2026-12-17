from __future__ import annotations

import hashlib
import json
from datetime import date
from types import SimpleNamespace

import pytest

from core.behavior_analysis import BehaviorAnalysisError, analyze_behavior
from core.config import Settings
from core.focus import FocusStore
from core.study import StudyStore
from ryotaos.behavior_cli import run_behavior

TODAY = "2026-12-17"


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_missing_data_is_explicit_and_creates_no_databases(tmp_path):
    report = analyze_behavior(tmp_path, days=14, today=TODAY)
    assert report["readonly"] is True
    assert report["period"] == {
        "start": "2026-12-04",
        "end": "2026-12-17",
        "days": 14,
        "timezone": "Asia/Tokyo",
    }
    assert report["time_of_day"]["status"] == "unavailable"
    assert report["app_usage"]["status"] == "unavailable"
    assert report["plan_achievement"]["status"] == "unavailable"
    assert report["duration_progress"]["status"] == "unavailable"
    assert report["weekday"]["status"] == "insufficient"
    assert {gap["domain"] for gap in report["data_gaps"]} == {"focus", "study"}
    assert report["questions"] == []
    for name in ("focus.db", "study.db"):
        assert not (tmp_path / name).exists()


def test_validates_days_and_today(tmp_path):
    with pytest.raises(BehaviorAnalysisError):
        analyze_behavior(tmp_path, days=0)
    with pytest.raises(BehaviorAnalysisError):
        analyze_behavior(tmp_path, days=367)
    with pytest.raises(BehaviorAnalysisError):
        analyze_behavior(tmp_path, today="2026/12/17")


def test_period_boundaries_and_timezone_window(tmp_path):
    focus = FocusStore(tmp_path / "focus.db")
    focus.start_session(
        "before", 20, started_on="2026-12-10", started_at="2026-12-10T09:00:00+09:00"
    )
    focus.end_session(actual_minutes=20, ended_at="2026-12-10T09:20:00+09:00")
    focus.start_session(
        "start", 30, started_on="2026-12-11", started_at="2026-12-11T09:00:00+09:00"
    )
    focus.end_session(actual_minutes=30, ended_at="2026-12-11T09:30:00+09:00")
    focus.start_session(
        "end", 30, started_on="2026-12-17", started_at="2026-12-16T23:30:00+00:00"
    )
    focus.end_session(actual_minutes=30, ended_at="2026-12-17T00:00:00+00:00")

    report = analyze_behavior(tmp_path, days=7, today=TODAY)
    time_of_day = report["time_of_day"]
    assert time_of_day["sessions"] == 2
    assert time_of_day["status"] == "insufficient"
    assert time_of_day["best_window"] is None
    morning = next(item for item in time_of_day["buckets"] if item["window"] == "morning")
    assert morning["sessions"] == 2
    assert morning["focus_minutes"] == 60


def test_app_usage_requires_consent_and_does_not_judge_purpose(tmp_path):
    focus = FocusStore(tmp_path / "focus.db")
    focus.set_consent(True, confirmed=True)
    focus.record_app_usage("YouTube", 40, used_on="2026-12-16", category="entertainment")
    focus.record_app_switch("YouTube", "Anki", occurred_at="2026-12-16T10:00:00+09:00")
    before = _digest(tmp_path / "focus.db")
    report = analyze_behavior(tmp_path, days=14, today=TODAY)
    assert _digest(tmp_path / "focus.db") == before
    assert report["app_usage"]["status"] == "ok"
    assert report["app_usage"]["purpose_confirmation_required"] is True
    assert report["app_usage"]["questions"] == ["YouTube の利用は学習目的でしたか？"]
    assert report["questions"] == ["YouTube の利用は学習目的でしたか？"]
    assert report["app_switches"]["status"] == "ok"
    assert report["app_switches"]["count"] == 1
    assert report["app_switches"]["top_pairs"][0]["to_app"] == "Anki"

    focus.set_consent(False)
    disabled = analyze_behavior(tmp_path, days=14, today=TODAY)
    assert disabled["app_usage"]["status"] == "disabled"
    assert disabled["app_usage"]["by_app"] == []
    assert disabled["app_switches"]["status"] == "disabled"
    assert disabled["questions"] == []
    assert any("同意が無効" in line for line in disabled["limitations"])


def test_interruptions_recovery_breaks_and_five_session_trend(tmp_path):
    focus = FocusStore(tmp_path / "focus.db")
    session = focus.start_session(
        "OS", 60, started_on="2026-12-16", started_at="2026-12-16T09:00:00+09:00"
    )
    focus.add_interruption(
        "通知", category="notification", occurred_at="2026-12-16T09:10:00+09:00"
    )
    focus.pause_session(paused_at="2026-12-16T09:20:00+09:00")
    focus.resume_session(resumed_at="2026-12-16T09:28:00+09:00")
    focus.end_session(actual_minutes=52, ended_at="2026-12-16T10:00:00+09:00")
    assert focus.get_session(session.id).status == "completed"
    for offset in range(4):
        day = 12 + offset
        if day == 16:
            day = 17
        started = focus.start_session(
            f"topic{offset}",
            30,
            started_on=f"2026-12-{day:02d}",
            started_at=f"2026-12-{day:02d}T15:00:00+09:00",
        )
        focus.add_interruption(
            "通知",
            category="notification",
            occurred_at=started.started_at.replace("15:00", "15:10"),
        )
        focus.end_session(
            actual_minutes=30,
            ended_at=started.started_at.replace("15:00", "15:30"),
        )
    report = analyze_behavior(tmp_path, days=14, today=TODAY)
    assert report["interruptions"]["status"] == "ok"
    assert report["interruptions"]["total"] == 5
    assert report["interruption_recovery"]["metric"] == "pause_resume_proxy"
    assert report["interruption_recovery"]["avg_minutes"] == 8
    assert report["interruption_recovery"]["count"] == 1
    assert report["breaks"]["count"] == 1
    assert report["breaks"]["per_session"] == 0.2
    assert report["interruptions"]["per_session"] == 1.0
    assert report["time_of_day"]["status"] == "ok"
    assert report["time_of_day"]["best_window"]["label"] == "午後"
    assert any(finding["key"] == "focus_time_of_day" for finding in report["findings"])
    weekday_day = next(
        row for row in report["weekday"]["days"] if row["weekday"] == date(2026, 12, 16).weekday()
    )
    assert weekday_day["focus_sessions"] == 1
    assert any(finding["key"] == "interruption_rate" for finding in report["findings"])


def test_study_plan_duration_progress_and_weekday_trends(tmp_path):
    study = StudyStore(tmp_path / "study.db")
    study.add_session(
        studied_on="2026-12-15", course="OS", minutes=30, start_page=1, end_page=10
    )
    study.add_session(
        studied_on="2026-12-16", course="数学", minutes=45, start_page=1, end_page=6
    )
    study.add_session(
        studied_on="2026-12-17", course="OS", minutes=120, start_page=1, end_page=30
    )
    done = study.add_task(
        course="OS", title="完了課題", due_on="2026-12-17", estimated_minutes=60
    )
    study.complete_task(done.id)
    study.add_task(course="数学", title="未完了課題", due_on="2026-12-16", estimated_minutes=30)
    report = analyze_behavior(tmp_path, days=7, today=TODAY)
    assert report["plan_achievement"]["status"] == "ok"
    assert report["plan_achievement"]["rate_pct"] == 50.0
    assert report["plan_achievement"]["planned_tasks"] == 2
    assert report["duration_progress"]["status"] == "ok"
    buckets = {item["bucket"]: item for item in report["duration_progress"]["buckets"]}
    assert buckets["under_30"]["sessions"] == 0
    assert buckets["90_plus"]["pages"] == 30
    assert buckets["90_plus"]["avg_pages_per_session"] == 30.0
    study_va = report["plan_vs_actual"]["study"]
    assert study_va["status"] == "ok"
    assert study_va["planned_minutes"] == 90
    assert study_va["actual_minutes"] == 195
    assert study_va["difference_minutes"] == 105
    weekday = report["weekday"]
    assert weekday["status"] == "ok"
    thursday = next(row for row in weekday["days"] if row["weekday"] == 3)
    assert thursday["study_sessions"] == 1
    assert thursday["pages"] == 30
    assert any(finding["key"] == "plan_achievement" for finding in report["findings"])


def test_behavior_cli_json_and_error(tmp_path, capsys):
    settings = SimpleNamespace(data_root=tmp_path)
    args = SimpleNamespace(days=7, today=TODAY, json=True)
    assert run_behavior(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["period"]["days"] == 7
    assert payload["readonly"] is True
    bad = SimpleNamespace(days=0, today=TODAY, json=False)
    assert run_behavior(bad, settings) == 2
    assert "エラー" in capsys.readouterr().err


def test_settings_type_import_is_compatible(tmp_path):
    cfg = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )
    assert cfg.data_root == tmp_path / "data"

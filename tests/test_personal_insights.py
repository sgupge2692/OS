from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from core.career import CareerError, CareerStore
from core.fitness import FitnessStore
from core.focus import FocusStore
from core.personal_insights import (
    PersonalInsightsError,
    generate_personal_insights,
)
from core.study import StudyStore
from ryotaos.insights_cli import run_insights


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_empty_data_reports_insufficient_and_creates_no_files(tmp_path):
    report = generate_personal_insights(tmp_path, days=14, today="2026-12-17")
    assert report["readonly"] is True
    assert all(item["status"] == "unavailable" for item in report["domains"].values())
    assert len(report["data_gaps"]) == 4
    assert report["suggestions"][0]["key"] == "insufficient_data"
    assert report["suggestions"][0]["domains"] == [
        "study",
        "focus",
        "fitness",
        "career",
    ]
    assert any("データ不足" in line for line in report["limitations"])
    for name in ("study", "focus", "fitness", "career"):
        assert not (tmp_path / f"{name}.db").exists()


def test_cross_domain_insights_use_actual_evidence(tmp_path):
    today = "2026-12-17"
    study = StudyStore(tmp_path / "study.db")
    study.add_session(studied_on="2026-12-16", course="os", minutes=45)
    study.add_task(course="os", title="期限切れ課題", due_on="2026-12-16")

    focus = FocusStore(tmp_path / "focus.db")
    focus.start_session(
        "OS",
        30,
        started_on="2026-12-16",
        started_at="2026-12-16T09:00:00+00:00",
    )
    focus.add_interruption(
        "通知", category="notification", occurred_at="2026-12-16T09:10:00+00:00"
    )
    focus.end_session(actual_minutes=30, ended_at="2026-12-16T09:30:00+00:00")

    fitness = FitnessStore(tmp_path / "fitness.db")
    fitness.add_exercise(name="ベンチプレス")
    fitness.log_set(exercise="ベンチプレス", performed_on="2026-12-16", reps=8, weight_kg=60)
    fitness.log_wellness(logged_on="2026-12-16", sleep_hours=6.0, fatigue=7)

    career = CareerStore(tmp_path / "career.db")
    career.add_company(name="Example")
    career.add_application(company="Example", role="Engineer", es_deadline="2026-12-20")
    career.add_task(title="ES提出", due_on="2026-12-15")

    before = {
        path.name: _digest(path)
        for path in tmp_path.glob("*.db")
    }
    report = generate_personal_insights(tmp_path, days=14, today=today)
    after = {
        path.name: _digest(path)
        for path in tmp_path.glob("*.db")
    }
    assert before == after
    assert all(item["status"] == "ok" for item in report["domains"].values())
    keys = {item["key"] for item in report["suggestions"]}
    assert {"deadlines_both", "focus_quality", "fitness_recovery"} <= keys
    for suggestion in report["suggestions"]:
        assert suggestion["evidence"], suggestion["key"]
    deadlines = next(item for item in report["suggestions"] if item["key"] == "deadlines_both")
    assert "学習: 期限切れ1件 / 今日期限0件" in deadlines["evidence"]
    assert "就活: 期限切れ1件 / 今日期限0件" in deadlines["evidence"]
    focus_suggestion = next(item for item in report["suggestions"] if item["key"] == "focus_quality")
    assert any("中断 1.0回" in line for line in focus_suggestion["evidence"])
    fitness_suggestion = next(item for item in report["suggestions"] if item["key"] == "fitness_recovery")
    assert any("6.0時間" in line for line in fitness_suggestion["evidence"])


def test_partial_data_lists_gaps_without_speculating(tmp_path):
    study = StudyStore(tmp_path / "study.db")
    study.add_session(studied_on="2026-12-16", course="os", minutes=30)
    report = generate_personal_insights(tmp_path, days=14, today="2026-12-17")
    assert report["domains"]["study"]["status"] == "ok"
    gap_names = {gap["domain"] for gap in report["data_gaps"]}
    assert gap_names == {"focus", "fitness", "career"}
    assert any(
        "データ不足のドメイン" in line for line in report["limitations"]
    )
    for suggestion in report["suggestions"]:
        assert set(suggestion["domains"]) <= {"study", "focus", "fitness", "career"}
        assert suggestion["evidence"]


def test_focus_completion_maintains_with_evidence(tmp_path):
    focus = FocusStore(tmp_path / "focus.db")
    focus.start_session(
        "OS", 30, started_on="2026-12-16", started_at="2026-12-16T09:00:00+00:00"
    )
    focus.end_session(actual_minutes=30, ended_at="2026-12-16T09:30:00+00:00")
    report = generate_personal_insights(tmp_path, days=14, today="2026-12-17")
    maintain = next(
        item for item in report["suggestions"] if item["key"] == "focus_maintain"
    )
    assert maintain["priority"] == "low"
    assert any("完了率 1.0" in line for line in maintain["evidence"])


def test_period_boundaries_are_inclusive(tmp_path):
    study = StudyStore(tmp_path / "study.db")
    study.add_session(studied_on="2026-12-10", course="os", minutes=10)
    study.add_session(studied_on="2026-12-11", course="os", minutes=20)
    study.add_session(studied_on="2026-12-17", course="os", minutes=30)
    report = generate_personal_insights(tmp_path, days=7, today="2026-12-17")
    metrics = report["domains"]["study"]["metrics"]
    assert metrics["sessions"] == 2
    assert metrics["minutes"] == 50
    assert report["period"] == {
        "start": "2026-12-11",
        "end": "2026-12-17",
        "days": 7,
    }


def test_days_validation_and_readonly_career_error(tmp_path):
    with pytest.raises(PersonalInsightsError):
        generate_personal_insights(tmp_path, days=0)
    with pytest.raises(PersonalInsightsError):
        generate_personal_insights(tmp_path, today="2026/12/17")
    missing = tmp_path / "missing.db"
    with pytest.raises(CareerError):
        CareerStore(missing, readonly=True)
    assert not missing.exists()


def test_insights_cli_json(tmp_path, capsys):
    settings = SimpleNamespace(data_root=tmp_path)
    args = SimpleNamespace(days=7, today="2026-12-17", json=True)
    assert run_insights(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["period"]["days"] == 7
    assert payload["suggestions"][0]["key"] == "insufficient_data"

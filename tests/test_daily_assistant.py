from __future__ import annotations

import json
from datetime import date

from agents.daily_assistant import DailyAssistant, format_daily
from core.career import CareerStore
from core.config import Settings
from core.focus import FocusStore
from core.study import StudyStore
from ryotaos.cli import main

TODAY = date(2026, 12, 15)


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_daily_does_not_create_missing_databases(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()

    data = DailyAssistant(cfg).build(today=TODAY)

    assert not (cfg.data_root / "study.db").exists()
    assert not (cfg.data_root / "career.db").exists()
    assert not (cfg.data_root / "fitness.db").exists()
    assert data["metrics"]["today_items"] == 0
    sections = {section["key"]: section for section in data["sections"]}
    assert sections["fitness"]["available"] is False
    assert sections["development"]["available"] is False
    assert sections["goals"]["available"] is False
    assert data["improvement"]["available"] is False
    assert data["improvement"]["recommended_focus_minutes"] is None
    assert len(data["improvement"]["data_gaps"]) == 4
    assert "未登録" in format_daily(data)
    assert "データ不足" in format_daily(data)


def test_daily_prioritizes_overdue_and_upcoming_items(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    study = StudyStore(cfg.data_root / "study.db")
    study.add_task(
        course="OS",
        title="期限切れレポート",
        due_on="2026-12-14",
        priority="high",
        estimated_minutes=60,
    )
    study.add_task(
        course="数学",
        title="今日の演習",
        due_on="2026-12-15",
        priority="normal",
        estimated_minutes=30,
    )
    study.add_task(
        course="OS",
        title="来週の課題",
        due_on="2026-12-18",
        priority="high",
        estimated_minutes=90,
    )
    study.add_exam(course="OS", exam_on="2026-12-20", title="期末試験")

    career = CareerStore(cfg.data_root / "career.db")
    career.add_company(name="テスト株式会社")
    application = career.add_application(
        company="テスト株式会社",
        role="エンジニア",
        status="APPLIED",
        applied_on="2026-12-10",
        es_deadline="2026-12-19",
    )
    career.add_interview(
        application=application.id,
        scheduled_at="2026-12-16T10:00",
        round="1次",
    )
    career.add_task(title="ESを添削する", due_on="2026-12-15", priority="high")

    before = {
        name: (cfg.data_root / name).read_bytes()
        for name in ("study.db", "career.db")
    }
    data = DailyAssistant(cfg).build(today=TODAY)
    after = {
        name: (cfg.data_root / name).read_bytes()
        for name in ("study.db", "career.db")
    }
    assert before == after

    priority = data["priority"]
    assert priority[0]["title"] == "期限切れレポート"
    assert any(item["kind"] == "interview" for item in priority)
    assert any(item["kind"] == "exam" for item in priority)
    assert any(item["kind"] == "career_deadline" for item in priority)

    sections = {section["key"]: section for section in data["sections"]}
    assert len(sections["assignments"]["items"]) == 3
    assert sections["career"]["available"] is True
    assert sections["fitness"]["available"] is False
    assert data["metrics"]["overdue"] == 1
    assert "期限切れレポート" in format_daily(data)


def test_daily_cli_json(tmp_path, capsys):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    StudyStore(cfg.data_root / "study.db").add_task(
        course="OS", title="今日の課題", due_on="2026-12-15"
    )

    assert main(["daily", "--today", "2026-12-15", "--json"], settings=cfg) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["date"] == "2026-12-15"
    assert data["priority"][0]["title"] == "今日の課題"


def test_daily_integrates_personal_insights_with_evidence(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    study = StudyStore(cfg.data_root / "study.db")
    study.add_session(studied_on="2026-12-14", course="OS", minutes=45)
    study.add_task(course="OS", title="期限切れ課題", due_on="2026-12-14")
    focus = FocusStore(cfg.data_root / "focus.db")
    focus.start_session(
        "OS",
        25,
        started_on="2026-12-14",
        started_at="2026-12-14T09:00:00+00:00",
    )
    focus.end_session(actual_minutes=25, ended_at="2026-12-14T09:25:00+00:00")

    before = {
        name: (cfg.data_root / name).read_bytes()
        for name in ("study.db", "focus.db")
    }
    data = DailyAssistant(cfg).build(today=TODAY)
    after = {
        name: (cfg.data_root / name).read_bytes()
        for name in ("study.db", "focus.db")
    }
    assert before == after
    improvement = data["improvement"]
    assert improvement["available"] is True
    assert improvement["recommended_focus_minutes"] == 25
    assert improvement["focus_evidence"]
    assert improvement["suggestions"]
    assert any(
        suggestion["key"] == "study_deadlines"
        and suggestion["evidence"]
        for suggestion in improvement["suggestions"]
    )
    gap_domains = {gap["domain"] for gap in improvement["data_gaps"]}
    assert gap_domains == {"career", "fitness"}
    assert any(
        recommendation == "学習タスクの期限を確認する"
        for recommendation in data["recommendations"]
    )
    rendered = format_daily(data)
    assert "推奨集中時間: 25 分" in rendered
    assert "改善提案: 学習タスクの期限を確認する" in rendered
    assert "根拠:" in rendered


def test_daily_small_focus_data_does_not_invent_recommendation(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    study = StudyStore(cfg.data_root / "study.db")
    study.add_session(studied_on="2026-12-15", course="OS", minutes=30)
    FocusStore(cfg.data_root / "focus.db")
    data = DailyAssistant(cfg).build(today=TODAY)
    improvement = data["improvement"]
    assert improvement["recommended_focus_minutes"] is None
    assert any(
        suggestion["key"] == "study_focus_link"
        for suggestion in improvement["suggestions"]
    )
    assert not any(
        "夜" in suggestion["title"]
        for suggestion in improvement["suggestions"]
    )

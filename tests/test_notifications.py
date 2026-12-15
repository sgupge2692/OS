from __future__ import annotations

import json
from datetime import date

import pytest

from agents.main_agent import MainAgent
from core.career import CareerStore
from core.config import Settings
from core.notifications import NotificationEngine, NotificationError, format_notifications
from core.study import StudyStore
from ryotaos.cli import main
from services.gui_server import dispatch
from skills.registry import build_registry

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


def test_notifications_do_not_create_databases(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()

    data = NotificationEngine(cfg).build(today=TODAY)

    assert not (cfg.data_root / "study.db").exists()
    assert not (cfg.data_root / "career.db").exists()
    assert data["alerts"] == []
    assert data["counts"]["total"] == 0
    assert data["sources"]["study"] is False
    assert any("データがありません" in warning for warning in data["warnings"])
    assert "通知候補" in format_notifications(data)


def prepare_data(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    study = StudyStore(cfg.data_root / "study.db")
    study.add_task(
        course="OS",
        title="期限切れレポート",
        due_on="2026-12-14",
        priority="high",
    )
    study.add_task(course="OS", title="今日の演習", due_on="2026-12-15")
    study.add_task(course="OS", title="遠い課題", due_on="2027-01-30")
    study.add_exam(course="OS", exam_on="2026-12-18", title="期末試験")

    career = CareerStore(cfg.data_root / "career.db")
    career.add_company(name="テスト株式会社")
    application = career.add_application(
        company="テスト株式会社",
        role="エンジニア",
        status="APPLIED",
        applied_on="2026-12-10",
        es_deadline="2026-12-17",
    )
    career.add_interview(
        application=application.id,
        scheduled_at="2026-12-16T10:00",
        round="1次",
    )
    return cfg


def test_notifications_prioritize_and_deduplicate(tmp_path):
    cfg = prepare_data(tmp_path)
    before = {
        name: (cfg.data_root / name).read_bytes()
        for name in ("study.db", "career.db")
    }

    data = NotificationEngine(cfg).build(today=TODAY, days=14)

    after = {
        name: (cfg.data_root / name).read_bytes()
        for name in ("study.db", "career.db")
    }
    assert before == after
    alerts = data["alerts"]
    assert alerts[0]["severity"] == "critical"
    assert alerts[0]["title"] == "期限切れレポート"
    assert any(alert["kind"] == "interview" for alert in alerts)
    assert any(alert["kind"] == "exam" for alert in alerts)
    assert any(alert["kind"] == "career_deadline" for alert in alerts)
    assert all(alert["title"] != "遠い課題" for alert in alerts)
    assert data["counts"]["by_severity"]["critical"] == 1
    assert data["counts"]["by_severity"]["high"] >= 2
    ids = [alert["id"] for alert in alerts]
    assert len(ids) == len(set(ids))
    assert all(alert["action"] and alert["reason"] for alert in alerts)


def test_notifications_horizon_and_validation(tmp_path):
    cfg = prepare_data(tmp_path)
    data = NotificationEngine(cfg).build(today=TODAY, days=0, limit=2)
    assert data["counts"]["total"] == 2
    assert len(data["alerts"]) == 2

    with pytest.raises(NotificationError, match="today"):
        NotificationEngine(cfg).build(today="bad")
    with pytest.raises(NotificationError, match="limit"):
        NotificationEngine(cfg).build(today=TODAY, limit=0)


def test_notify_cli_json(tmp_path, capsys):
    cfg = prepare_data(tmp_path)
    assert main(["notify", "--today", "2026-12-15", "--json"], settings=cfg) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["date"] == "2026-12-15"
    assert data["counts"]["by_severity"]["critical"] == 1
    assert data["alerts"][0]["title"] == "期限切れレポート"


def test_main_agent_routes_notifications(tmp_path):
    cfg = prepare_data(tmp_path)
    agent = MainAgent(build_registry(), cfg)

    plan = agent.route("通知", today=TODAY)
    assert plan.intent == "notifications.list"
    assert plan.skill == "personal.notifications"
    assert plan.read_only is True

    plan = agent.route("7日以内のアラートを3件", today=TODAY)
    assert plan.payload["days"] == 7
    assert plan.payload["limit"] == 3

    result = agent.handle("通知", today=TODAY)
    assert result.status == "ok"
    assert result.output["outputs"]["notifications"]["counts"]["total"] >= 1
    assert "personnel" not in build_registry().names()
    assert "personal.notifications" in build_registry().names()


def test_gui_notifications_page(tmp_path):
    cfg = prepare_data(tmp_path)
    status, content_type, body = dispatch(cfg, "/notifications")
    assert status == 200
    assert "text/html" in content_type
    assert "通知候補" in body
    assert "期限切れレポート" in body
    assert "読み取り専用" in body

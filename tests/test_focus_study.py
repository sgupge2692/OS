from __future__ import annotations

import http.client
import json
import sqlite3
import threading

import pytest

from core.config import Settings
from core.focus import FocusStore
from core.focus_study import (
    FocusStudyError,
    candidate_tasks,
    finish_study_focus,
    review_session,
    start_study_focus,
)
from core.study import StudyStore
from ryotaos.cli import main
from services.gui_server import create_server


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


@pytest.fixture
def stores(tmp_path):
    (tmp_path / "data").mkdir()
    study = StudyStore(tmp_path / "data" / "study.db")
    focus = FocusStore(tmp_path / "data" / "focus.db")
    return study, focus


def test_candidates_query_and_ambiguous_task(stores):
    study, focus = stores
    focus.set_goal(daily_minutes=60, default_session_minutes=45)
    first = study.add_task(course="概論2", title="第3章を読む", estimated_minutes=90)
    second = study.add_task(course="OS", title="演習問題")
    study.add_task(course="OS", title="別の演習")
    study.add_task(course="OS", title="完了済み")
    done = [task for task in study.list_tasks(status="open") if task.title == "完了済み"][0]
    study.complete_task(done.id)

    candidates = candidate_tasks(study, focus, query="概論2")
    assert [item["id"] for item in candidates] == [first.id]
    assert candidates[0]["suggested_minutes"] == 90
    all_candidates = candidate_tasks(study, focus)
    assert all_candidates[0]["id"] == first.id
    assert {item["id"] for item in all_candidates} >= {first.id, second.id}
    assert candidate_tasks(study, focus, query="演習問題")[0]["suggested_minutes"] == 45

    with pytest.raises(FocusStudyError, match="複数"):
        start_study_focus(study, focus, query="OS", started_on="2026-12-16")
    with pytest.raises(FocusStudyError, match="見つかりません"):
        start_study_focus(study, focus, query="存在しない", started_on="2026-12-16")


def test_partial_flow_requires_user_confirmation_and_carries_over(stores):
    study, focus = stores
    task = study.add_task(
        course="概論2",
        title="第3章を読む",
        due_on="2026-12-16",
        estimated_minutes=90,
    )
    started = start_study_focus(
        study,
        focus,
        query="概論2",
        started_on="2026-12-16",
        started_at="2026-12-16T09:00:00+00:00",
    )
    session_id = started["session"]["id"]
    assert started["session"]["planned_minutes"] == 90
    assert started["session"]["study_task_id"] == task.id
    assert started["auto_completed"] is False

    # 時間経過・終了だけではタスクも学習履歴も更新しない
    with pytest.raises(FocusStudyError, match="進行中"):
        review_session(study, focus, session_id=session_id)
    focus.add_interruption(
        "通知確認",
        session_id=session_id,
        category="notification",
        occurred_at="2026-12-16T09:20:00+00:00",
    )
    ended = focus.end_session(
        session_id, actual_minutes=40, ended_at="2026-12-16T09:45:00+00:00"
    )
    assert ended.started_on == "2026-12-16"
    assert study.get_task(task.id).status == "open"
    assert study.summary()["sessions"] == 0

    review = review_session(study, focus, session_id=session_id)
    assert review["actual_minutes"] == 40
    assert review["remaining_minutes"] == 50
    assert review["requires_user_confirmation"] is True
    assert review["auto_completed"] is False
    assert review["recorded"] is False
    assert len(review["interruptions"]) == 1
    assert review["interruptions"][0]["category"] == "notification"

    with pytest.raises(FocusStudyError, match="確認"):
        finish_study_focus(
            study,
            focus,
            session_id=session_id,
            completed=False,
            carryover_date="2026-12-18",
        )
    assert study.summary()["sessions"] == 0

    result = finish_study_focus(
        study,
        focus,
        session_id=session_id,
        completed=False,
        confirmed=True,
        material="概論2テキスト",
        start_page=20,
        end_page=35,
        carryover_date="2026-12-18",
    )
    assert result["outcome"] == "carried_over"
    assert result["confirmed"] is True
    assert result["auto_completed"] is False
    assert result["study_session"]["minutes"] == 40
    assert result["study_session"]["start_page"] == 20
    assert result["study_session"]["end_page"] == 35
    assert result["task"]["status"] == "open"
    assert result["task"]["due_on"] == "2026-12-18"
    assert result["task"]["estimated_minutes"] == 50
    assert result["carryover"]["remaining_minutes"] == 50
    assert result["session"]["study_outcome"] == "carried_over"
    assert result["session"]["study_session_id"] == result["study_session"]["id"]
    assert result["session"]["carryover_task_id"] == task.id
    assert study.summary()["minutes"] == 40
    assert study.summary()["pages"] == 16

    with pytest.raises(FocusStudyError, match="確定"):
        finish_study_focus(
            study,
            focus,
            session_id=session_id,
            completed=True,
            confirmed=True,
        )


def test_completed_flow_updates_task_history_but_rejects_carryover(stores):
    study, focus = stores
    task = study.add_task(course="OS", title="演習1", estimated_minutes=30)
    started = start_study_focus(
        study,
        focus,
        task_id=task.id[:8],
        planned_minutes=30,
        started_on="2026-12-17",
        started_at="2026-12-17T10:00:00+00:00",
    )
    session_id = started["session"]["id"]
    focus.end_session(session_id, actual_minutes=25, ended_at="2026-12-17T10:25:00+00:00")
    assert study.get_task(task.id).status == "open"

    with pytest.raises(FocusStudyError, match="同時"):
        finish_study_focus(
            study,
            focus,
            session_id=session_id,
            completed=True,
            confirmed=True,
            carryover_date="2026-12-18",
        )

    result = finish_study_focus(
        study,
        focus,
        session_id=session_id,
        completed=True,
        confirmed=True,
        notes="演習1を完了",
    )
    assert result["outcome"] == "completed"
    assert result["task"]["status"] == "done"
    assert result["study_session"]["minutes"] == 25
    assert result["carryover"] is None
    assert study.get_task(task.id).completed_at is not None
    assert study.summary()["sessions"] == 1
    history = study.list_sessions(course="OS")
    assert history[0].notes == "演習1を完了"


def test_not_completed_without_carryover_keeps_task_open(stores):
    study, focus = stores
    task = study.add_task(course="OS", title="演習2", estimated_minutes=20)
    started = start_study_focus(
        study,
        focus,
        task_id=task.id,
        started_on="2026-12-17",
        started_at="2026-12-17T11:00:00+00:00",
    )
    session_id = started["session"]["id"]
    focus.end_session(session_id, actual_minutes=5, ended_at="2026-12-17T11:05:00+00:00")
    result = finish_study_focus(
        study,
        focus,
        session_id=session_id,
        completed=False,
        confirmed=True,
    )
    assert result["outcome"] == "not_completed"
    assert result["task"]["status"] == "open"
    assert result["task"]["due_on"] is None
    assert result["carryover"] is None


def test_zero_minute_session_can_be_confirmed_without_history_row(stores):
    study, focus = stores
    task = study.add_task(course="OS", title="準備", estimated_minutes=10)
    started = start_study_focus(
        study,
        focus,
        task_id=task.id,
        started_on="2026-12-17",
        started_at="2026-12-17T12:00:00+00:00",
    )
    session_id = started["session"]["id"]
    focus.end_session(session_id, actual_minutes=0, ended_at="2026-12-17T12:00:00+00:00")
    result = finish_study_focus(
        study,
        focus,
        session_id=session_id,
        completed=False,
        confirmed=True,
        carryover_date="2026-12-18",
    )
    assert result["study_session"] is None
    assert study.summary()["sessions"] == 0
    assert result["carryover"]["remaining_minutes"] == 10
    assert result["task"]["estimated_minutes"] == 10


def test_focus_study_cli_flow(tmp_path, capsys):
    cfg = settings(tmp_path)
    (tmp_path / "data").mkdir()
    study = StudyStore(tmp_path / "data" / "study.db")
    task = study.add_task(course="概論2", title="第4章", estimated_minutes=90)

    assert main(["focus", "study", "tasks", "--query", "概論2", "--json"], settings=cfg) == 0
    tasks = json.loads(capsys.readouterr().out)
    assert tasks[0]["id"] == task.id

    assert (
        main(
            [
                "focus",
                "study",
                "start",
                "--query",
                "概論2",
                "--minutes",
                "90",
                "--date",
                "2026-12-17",
                "--started-at",
                "2026-12-17T09:00:00+00:00",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    session = json.loads(capsys.readouterr().out)["session"]
    assert session["planned_minutes"] == 90

    assert (
        main(
            [
                "focus",
                "session",
                "end",
                "--minutes",
                "40",
                "--ended-at",
                "2026-12-17T09:45:00+00:00",
            ],
            settings=cfg,
        )
        == 0
    )
    capsys.readouterr()

    assert main(["focus", "study", "review", "--json"], settings=cfg) == 0
    review = json.loads(capsys.readouterr().out)
    assert review["requires_user_confirmation"] is True
    assert review["remaining_minutes"] == 50

    assert (
        main(
            [
                "focus",
                "study",
                "finish",
                "--not-completed",
                "--carryover-date",
                "2026-12-18",
                "--json",
            ],
            settings=cfg,
        )
        == 1
    )
    assert "確認" in json.loads(capsys.readouterr().out)["error"]

    assert (
        main(
            [
                "focus",
                "study",
                "finish",
                "--not-completed",
                "--carryover-date",
                "2026-12-18",
                "--confirm",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    finished = json.loads(capsys.readouterr().out)
    assert finished["outcome"] == "carried_over"
    assert finished["task"]["due_on"] == "2026-12-18"


def test_focus_page_shows_study_integration(tmp_path):
    cfg = settings(tmp_path)
    (tmp_path / "data").mkdir()
    study = StudyStore(tmp_path / "data" / "study.db")
    focus = FocusStore(tmp_path / "data" / "focus.db")
    task = study.add_task(course="概論2", title="第5章", estimated_minutes=60)
    started = start_study_focus(
        study,
        focus,
        task_id=task.id,
        started_on="2026-12-17",
        started_at="2026-12-17T09:00:00+00:00",
    )
    focus.end_session(
        started["session"]["id"],
        actual_minutes=20,
        ended_at="2026-12-17T09:20:00+00:00",
    )

    gui = create_server(cfg, "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = gui.server_address[:2]
        connection = http.client.HTTPConnection(host, port, timeout=5)
        try:
            connection.request("GET", "/focus", headers={"Host": f"{host}:{port}"})
            response = connection.getresponse()
            body = response.read().decode("utf-8")
        finally:
            connection.close()
        assert response.status == 200
        assert "Study 連携" in body
        assert "第5章" in body
        assert "未確認" in body
        assert "完了確認が必要" in body
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_focus_v5_migration_adds_study_columns(tmp_path):
    path = tmp_path / "focus.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE focus_consent (id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL);
            CREATE TABLE focus_goals (id TEXT PRIMARY KEY, daily_minutes INTEGER NOT NULL,
                weekly_minutes INTEGER, description TEXT, created_at TEXT NOT NULL,
                subject TEXT, default_session_minutes INTEGER NOT NULL DEFAULT 45);
            CREATE TABLE focus_sessions (id TEXT PRIMARY KEY, topic TEXT NOT NULL,
                started_on TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
                planned_minutes INTEGER NOT NULL, actual_minutes INTEGER, status TEXT NOT NULL,
                reflection TEXT, rating INTEGER, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, paused_at TEXT);
            CREATE TABLE focus_interruptions (id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES focus_sessions(id),
                occurred_at TEXT NOT NULL, reason TEXT NOT NULL,
                category TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE focus_app_usage (id TEXT PRIMARY KEY, app_name TEXT NOT NULL,
                minutes INTEGER NOT NULL, used_on TEXT NOT NULL, category TEXT NOT NULL,
                note TEXT, created_at TEXT NOT NULL);
            CREATE TABLE focus_breaks (id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES focus_sessions(id),
                started_at TEXT NOT NULL, ended_at TEXT, created_at TEXT NOT NULL);
            CREATE TABLE focus_app_switches (id TEXT PRIMARY KEY,
                session_id TEXT REFERENCES focus_sessions(id), occurred_at TEXT NOT NULL,
                from_app TEXT NOT NULL, to_app TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE focus_settings (id INTEGER PRIMARY KEY CHECK (id = 1),
                suggestion_id TEXT, session_minutes INTEGER NOT NULL DEFAULT 45,
                break_minutes INTEGER NOT NULL DEFAULT 10, preferred_start_hour INTEGER,
                app_warning_enabled INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
            CREATE TABLE focus_experiments (id TEXT PRIMARY KEY, name TEXT NOT NULL,
                hypothesis TEXT, variant_a TEXT NOT NULL, variant_b TEXT NOT NULL,
                metric TEXT NOT NULL DEFAULT 'focus_minutes', status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE focus_experiment_runs (id TEXT PRIMARY KEY,
                experiment_id TEXT NOT NULL REFERENCES focus_experiments(id),
                variant TEXT NOT NULL CHECK (variant IN ('a', 'b')),
                session_id TEXT REFERENCES focus_sessions(id), occurred_on TEXT NOT NULL,
                focus_minutes INTEGER NOT NULL, interruptions INTEGER NOT NULL DEFAULT 0,
                progress_pct INTEGER, focus_rating INTEGER, fatigue INTEGER, note TEXT,
                created_at TEXT NOT NULL);
            PRAGMA user_version = 4;
            """
        )
    store = FocusStore(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        columns = {row[1] for row in conn.execute("PRAGMA table_info(focus_sessions)")}
    assert {"study_task_id", "study_session_id", "study_outcome", "carryover_task_id"} <= columns
    assert store.list_sessions() == []

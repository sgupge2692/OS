from __future__ import annotations

import pytest

from core.focus import FocusError, FocusStore


@pytest.fixture
def store(tmp_path):
    return FocusStore(tmp_path / "focus.db")


def test_goal_set_and_latest(store):
    assert store.get_goal() is None
    first = store.set_goal(
        daily_minutes=60,
        weekly_minutes=420,
        description="試験対策",
        subject="OS",
        default_session_minutes=50,
    )
    assert first.daily_minutes == 60
    assert first.subject == "OS"
    assert first.default_session_minutes == 50
    assert store.get_goal() == first

    second = store.set_goal(daily_minutes=90)
    assert store.get_goal() == second
    assert store.get_goal().weekly_minutes is None
    assert store.get_goal().subject is None
    assert store.get_goal().default_session_minutes == 45

    with pytest.raises(FocusError):
        store.set_goal(daily_minutes=0)
    with pytest.raises(FocusError):
        store.set_goal(daily_minutes=60, weekly_minutes=30)


def test_app_usage_requires_explicit_consent(store):
    assert store.consent_status().enabled is False
    with pytest.raises(FocusError):
        store.record_app_usage("YouTube", 20)

    with pytest.raises(FocusError):
        store.set_consent(True)
    consent = store.set_consent(True, confirmed=True)
    assert consent.enabled is True

    usage = store.record_app_usage(
        "YouTube", 25, used_on="2026-12-16", category="entertainment", note="休憩"
    )
    assert usage.minutes == 25
    assert usage.used_on == "2026-12-16"

    disabled = store.set_consent(False)
    assert disabled.enabled is False
    with pytest.raises(FocusError):
        store.record_app_usage("YouTube", 10)
    assert [item.id for item in store.list_app_usage()] == [usage.id]

    with pytest.raises(FocusError):
        store.set_consent(True, confirmed=True)
        store.record_app_usage("YouTube", 0)
    with pytest.raises(FocusError):
        store.record_app_usage(" ", 5)
    with pytest.raises(FocusError):
        store.record_app_usage("App", 5, category="unknown")


def test_session_lifecycle_interruptions_and_reflection(store):
    session = store.start_session(
        "OS プロセス",
        45,
        started_on="2026-12-15",
        started_at="2026-12-15T09:00:00+00:00",
    )
    assert session.status == "active"
    assert store.active_session().id == session.id
    with pytest.raises(FocusError):
        store.start_session("別の勉強", 30)

    interruption = store.add_interruption(
        "通知が来た",
        category="notification",
        occurred_at="2026-12-15T09:10:00+00:00",
    )
    assert interruption.session_id == session.id
    with pytest.raises(FocusError):
        store.add_interruption("理由", category="unknown")

    ended = store.end_session(
        actual_minutes=40,
        ended_at="2026-12-15T09:45:00+00:00",
    )
    assert ended.status == "completed"
    assert ended.actual_minutes == 40
    assert ended.interruption_count == 1
    assert store.active_session() is None
    with pytest.raises(FocusError):
        store.end_session()

    reflected = store.reflect_session("集中できた", rating=4)
    assert reflected.reflection == "集中できた"
    assert reflected.rating == 4
    with pytest.raises(FocusError):
        store.reflect_session("bad", rating=6)
    with pytest.raises(FocusError):
        store.reflect_session("  ")

    with pytest.raises(FocusError):
        store.add_interruption("終了後", session_id=session.id)


def test_end_session_computes_elapsed_and_abandon(store):
    store.start_session(
        "数学",
        60,
        started_on="2026-12-14",
        started_at="2026-12-14T10:00:00+00:00",
    )
    ended = store.end_session(ended_at="2026-12-14T10:30:00+00:00")
    assert ended.actual_minutes == 30
    assert ended.status == "completed"

    store.start_session(
        "数学",
        60,
        started_on="2026-12-14",
        started_at="2026-12-14T11:00:00+00:00",
    )
    abandoned = store.end_session(
        abandon=True,
        actual_minutes=5,
        ended_at="2026-12-14T11:05:00+00:00",
    )
    assert abandoned.status == "abandoned"
    assert abandoned.actual_minutes == 5


def test_pause_resume_excludes_break_from_focus_minutes(store):
    store.start_session(
        "OS",
        60,
        started_on="2026-12-16",
        started_at="2026-12-16T09:00:00+00:00",
    )
    paused = store.pause_session(paused_at="2026-12-16T09:15:00+00:00")
    assert paused.paused is True
    assert paused.break_count == 1
    with pytest.raises(FocusError):
        store.pause_session(paused_at="2026-12-16T09:16:00+00:00")
    assert store.active_focus_minutes(now="2026-12-16T09:20:00+00:00") == 15

    resumed = store.resume_session(resumed_at="2026-12-16T09:25:00+00:00")
    assert resumed.paused is False
    with pytest.raises(FocusError):
        store.resume_session(resumed_at="2026-12-16T09:26:00+00:00")

    ended = store.end_session(ended_at="2026-12-16T09:50:00+00:00")
    assert ended.status == "completed"
    assert ended.actual_minutes == 40
    assert ended.break_count == 1
    breaks = store.list_breaks(session_id=ended.id)
    assert len(breaks) == 1
    assert breaks[0].to_dict()["return_minutes"] == 10


def test_end_while_paused_closes_break(store):
    store.start_session(
        "OS",
        30,
        started_on="2026-12-16",
        started_at="2026-12-16T10:00:00+00:00",
    )
    store.pause_session(paused_at="2026-12-16T10:10:00+00:00")
    ended = store.end_session(ended_at="2026-12-16T10:30:00+00:00")
    assert ended.actual_minutes == 10
    assert ended.paused is False
    assert ended.break_count == 1
    assert store.list_breaks(session_id=ended.id)[0].ended_at == "2026-12-16T10:30:00+00:00"


def test_focus_readonly_does_not_modify_database(store, tmp_path):
    store.set_goal(daily_minutes=60)
    before = (tmp_path / "focus.db").read_bytes()
    readonly = FocusStore(tmp_path / "focus.db", readonly=True)
    assert readonly.get_goal().daily_minutes == 60
    with pytest.raises(FocusError):
        readonly.set_goal(daily_minutes=90)
    assert (tmp_path / "focus.db").read_bytes() == before
    with pytest.raises(FocusError):
        FocusStore(tmp_path / "missing.db", readonly=True)


def test_end_and_reflect_validate_state(store):
    with pytest.raises(FocusError):
        store.end_session()
    with pytest.raises(FocusError):
        store.reflect_session("no session")
    session = store.start_session(
        "英語", 20, started_on="2026-12-15", started_at="2026-12-15T08:00:00+00:00"
    )
    with pytest.raises(FocusError):
        store.reflect_session("active", session_id=session.id)
    with pytest.raises(FocusError):
        store.end_session(actual_minutes=-1)
    with pytest.raises(FocusError):
        store.start_session(" ", 20)
    with pytest.raises(FocusError):
        store.start_session("topic", 0)


def test_analyze_focus_interruptions_apps_and_goal(store):
    store.set_consent(True, confirmed=True)
    store.set_goal(daily_minutes=60, weekly_minutes=300, description="OS 試験")
    store.record_app_usage(
        "YouTube", 30, used_on="2026-12-16", category="entertainment"
    )
    store.record_app_usage("Anki", 20, used_on="2026-12-16", category="study")

    store.start_session(
        "OS", 50, started_on="2026-12-15", started_at="2026-12-15T09:00:00+00:00"
    )
    store.add_interruption("通知", category="notification")
    store.add_interruption("自分", category="internal")
    store.end_session(
        actual_minutes=50, ended_at="2026-12-15T09:50:00+00:00"
    )
    store.reflect_session("良い集中", rating=4)

    store.start_session(
        "OS", 40, started_on="2026-12-16", started_at="2026-12-16T09:00:00+00:00"
    )
    store.end_session(actual_minutes=30, ended_at="2026-12-16T09:30:00+00:00")

    store.start_session(
        "DB", 40, started_on="2026-12-16", started_at="2026-12-16T10:00:00+00:00"
    )
    store.end_session(
        actual_minutes=10, abandon=True, ended_at="2026-12-16T10:10:00+00:00"
    )

    analysis = store.analyze(days=7, today="2026-12-16")

    assert analysis["period"] == {
        "start": "2026-12-10",
        "end": "2026-12-16",
        "days": 7,
    }
    assert analysis["sessions"] == 2
    assert analysis["abandoned_sessions"] == 1
    assert analysis["focus_minutes"] == 80
    assert analysis["avg_session_minutes"] == 40.0
    assert analysis["interruptions"] == 2
    assert analysis["interruptions_per_session"] == 0.67
    assert analysis["completion_rate"] == 0.67
    assert len(analysis["by_day"]) == 7
    assert analysis["by_topic"][0] == {
        "topic": "OS",
        "sessions": 2,
        "focus_minutes": 80,
    }
    assert analysis["interruptions_by_reason"][0]["count"] == 1
    assert {item["category"] for item in analysis["interruptions_by_category"]} == {
        "notification",
        "internal",
    }
    assert analysis["reflections"]["count"] == 1
    assert analysis["reflections"]["avg_rating"] == 4.0
    assert analysis["app_usage"]["total_minutes"] == 50
    assert analysis["app_usage"]["by_app"] == [
        {"app_name": "YouTube", "minutes": 30},
        {"app_name": "Anki", "minutes": 20},
    ]
    assert analysis["goal"]["daily_minutes"] == 60
    assert analysis["goal_progress"]["today_focus_minutes"] == 30
    assert analysis["goal_progress"]["achievement"] == 0.5


def test_analyze_filters_period_and_validates_days(store):
    store.start_session(
        "OS", 20, started_on="2026-12-01", started_at="2026-12-01T09:00:00+00:00"
    )
    store.end_session(actual_minutes=20, ended_at="2026-12-01T09:20:00+00:00")
    store.start_session(
        "OS", 30, started_on="2026-12-16", started_at="2026-12-16T09:00:00+00:00"
    )
    store.end_session(actual_minutes=30, ended_at="2026-12-16T09:30:00+00:00")

    recent = store.analyze(days=7, today="2026-12-16")
    assert recent["sessions"] == 1
    assert recent["focus_minutes"] == 30
    with pytest.raises(FocusError):
        store.analyze(days=0)
    with pytest.raises(FocusError):
        store.analyze(days=400)
    with pytest.raises(FocusError):
        store.analyze(today="2026/12/16")


def test_status_includes_active_session_and_progress(store):
    store.set_goal(daily_minutes=60)
    store.start_session(
        "OS", 45, started_on="2026-12-16", started_at="2026-12-16T09:00:00+00:00"
    )
    store.end_session(actual_minutes=30, ended_at="2026-12-16T09:30:00+00:00")
    store.start_session(
        "DB", 45, started_on="2026-12-16", started_at="2026-12-16T10:00:00+00:00"
    )
    status = store.status(day="2026-12-16")
    assert status["sessions"] == 1
    assert status["focus_minutes"] == 30
    assert status["daily_progress"] == 0.5
    assert status["active_session"]["topic"] == "DB"


def test_suggestions_are_soft_focus_and_rules_based(store):
    empty = store.suggest(today="2026-12-16")
    assert any("25 分" in item for item in empty["suggestions"])
    assert any("目標" in item for item in empty["suggestions"])
    assert empty["soft_focus"]["enforce_app_blocking"] is False
    assert empty["soft_focus"]["recommended_session_minutes"] == 25

    store.set_goal(daily_minutes=30)
    store.set_consent(True, confirmed=True)
    store.record_app_usage(
        "YouTube", 40, used_on="2026-12-16", category="entertainment"
    )
    store.start_session(
        "OS", 50, started_on="2026-12-16", started_at="2026-12-16T09:00:00+00:00"
    )
    for _ in range(3):
        store.add_interruption("通知", category="notification")
    store.end_session(actual_minutes=10, ended_at="2026-12-16T09:10:00+00:00")
    store.reflect_session("つらい", rating=2)
    store.start_session(
        "DB", 50, started_on="2026-12-16", started_at="2026-12-16T10:00:00+00:00"
    )
    store.end_session(
        abandon=True, actual_minutes=5, ended_at="2026-12-16T10:05:00+00:00"
    )

    result = store.suggest(days=7, today="2026-12-16")
    joined = "\n".join(result["suggestions"])
    assert "中断が多い" in joined
    assert "計画時間を短く" in joined or "完了率" in joined
    assert "娯楽系アプリ" in joined
    assert "振り返り評価" in joined
    assert result["soft_focus"]["enforce_app_blocking"] is False


def test_app_switch_analysis_and_break_return_require_consent(store):
    with pytest.raises(FocusError):
        store.record_app_switch("VS Code", "YouTube")
    store.set_consent(True, confirmed=True)
    store.set_goal(daily_minutes=30, weekly_minutes=300)
    session = store.start_session(
        "OS", 50, started_on="2026-12-16", started_at="2026-12-16T00:00:00+00:00"
    )
    store.pause_session(paused_at="2026-12-16T00:20:00+00:00")
    store.resume_session(resumed_at="2026-12-16T00:30:00+00:00")
    store.add_interruption("通知", occurred_at="2026-12-16T00:35:00+00:00")
    store.record_app_switch(
        "VS Code",
        "YouTube",
        session_id=session.id,
        occurred_at="2026-12-16T00:40:00+00:00",
    )
    store.end_session(ended_at="2026-12-16T00:50:00+00:00")
    assert store.get_session(session.id).actual_minutes == 40

    switches = store.list_app_switches(since="2026-12-16", until="2026-12-16")
    assert [(item.from_app, item.to_app) for item in switches] == [
        ("VS Code", "YouTube")
    ]
    with pytest.raises(FocusError):
        store.record_app_switch(" ", "YouTube")
    with pytest.raises(FocusError):
        store.record_app_switch("A", "B", session_id="missing")

    analysis = store.analyze(days=7, today="2026-12-16")
    assert analysis["app_switches"]["count"] == 1
    assert analysis["app_switches"]["by_pair"] == [
        {"from_app": "VS Code", "to_app": "YouTube", "count": 1}
    ]
    assert analysis["break_return"] == {
        "count": 1,
        "avg_minutes": 10.0,
        "median_minutes": 10,
        "min_minutes": 10,
        "max_minutes": 10,
    }
    morning = next(item for item in analysis["time_of_day"] if item["window"] == "morning")
    assert morning["sessions"] == 1
    assert morning["focus_minutes"] == 40
    assert morning["interruptions"] == 1
    assert analysis["goal_progress"]["days_met"] == 1
    assert analysis["goal_progress"]["weekly_achievement"] == 0.13


def test_adaptive_suggestions_require_confirmation_and_never_auto_apply(store):
    empty = store.adaptive_suggest(today="2026-12-16")
    assert [item["id"] for item in empty["suggestions"]] == ["start_small"]
    assert empty["automatic_changes"] is False
    assert empty["enforce_app_blocking"] is False
    assert empty["settings"]["session_minutes"] == 45
    assert empty["suggestions"][0]["requires_user_approval"] is True

    store.set_goal(daily_minutes=60, weekly_minutes=300)
    store.set_consent(True, confirmed=True)
    store.record_app_usage(
        "YouTube", 40, used_on="2026-12-16", category="entertainment"
    )
    session = store.start_session(
        "OS", 50, started_on="2026-12-16", started_at="2026-12-16T00:00:00+00:00"
    )
    store.add_interruption("通知", occurred_at="2026-12-16T00:10:00+00:00")
    store.add_interruption("通知", occurred_at="2026-12-16T00:20:00+00:00")
    store.end_session(
        abandon=True, actual_minutes=20, ended_at="2026-12-16T00:30:00+00:00"
    )
    assert store.get_settings()["suggestion_id"] is None

    adaptive = store.adaptive_suggest(days=7, today="2026-12-16")
    by_id = {item["id"]: item for item in adaptive["suggestions"]}
    assert {"break_45_10", "task_split", "sns_warning", "start_time"} <= set(by_id)
    for item in adaptive["suggestions"]:
        assert item["reason"]
        assert item["requires_user_approval"] is True
        assert item["evidence"]
    assert adaptive["settings"]["suggestion_id"] is None
    assert adaptive["enforce_app_blocking"] is False

    with pytest.raises(FocusError):
        store.apply_adaptive_suggestion("break_45_10", today="2026-12-16")
    with pytest.raises(FocusError):
        store.apply_adaptive_suggestion(
            "missing", today="2026-12-16", confirmed=True
        )
    assert store.get_settings()["session_minutes"] == 45

    applied = store.apply_adaptive_suggestion(
        "break_45_10", today="2026-12-16", confirmed=True
    )
    assert applied["applied"] == "break_45_10"
    assert applied["auto_applied"] is False
    assert applied["settings"]["session_minutes"] == 45
    assert applied["settings"]["break_minutes"] == 10
    assert applied["settings"]["suggestion_id"] == "break_45_10"

    applied_warning = store.apply_adaptive_suggestion(
        "sns_warning", today="2026-12-16", confirmed=True
    )
    assert applied_warning["settings"]["app_warning_enabled"] is True
    assert applied_warning["settings"]["session_minutes"] == 45
    assert applied_warning["enforce_app_blocking"] is False
    assert store.get_settings()["app_warning_enabled"] is True
    assert session.id


def test_focus_v2_database_migrates_to_v3(tmp_path):
    import sqlite3

    path = tmp_path / "focus.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "\n".join(
            [
                "CREATE TABLE focus_consent (id INTEGER PRIMARY KEY CHECK (id = 1),"
                " enabled INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);",
                "CREATE TABLE focus_goals (id TEXT PRIMARY KEY, daily_minutes INTEGER NOT NULL,"
                " weekly_minutes INTEGER, description TEXT, created_at TEXT NOT NULL,"
                " subject TEXT, default_session_minutes INTEGER NOT NULL DEFAULT 45);",
                "CREATE TABLE focus_sessions (id TEXT PRIMARY KEY, topic TEXT NOT NULL,"
                " started_on TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,"
                " planned_minutes INTEGER NOT NULL, actual_minutes INTEGER, status TEXT NOT NULL,"
                " reflection TEXT, rating INTEGER, created_at TEXT NOT NULL,"
                " updated_at TEXT NOT NULL, paused_at TEXT);",
                "CREATE TABLE focus_interruptions (id TEXT PRIMARY KEY,"
                " session_id TEXT NOT NULL REFERENCES focus_sessions(id),"
                " occurred_at TEXT NOT NULL, reason TEXT NOT NULL,"
                " category TEXT NOT NULL, created_at TEXT NOT NULL);",
                "CREATE TABLE focus_app_usage (id TEXT PRIMARY KEY, app_name TEXT NOT NULL,"
                " minutes INTEGER NOT NULL, used_on TEXT NOT NULL, category TEXT NOT NULL,"
                " note TEXT, created_at TEXT NOT NULL);",
                "CREATE TABLE focus_breaks (id TEXT PRIMARY KEY,"
                " session_id TEXT NOT NULL REFERENCES focus_sessions(id),"
                " started_at TEXT NOT NULL, ended_at TEXT, created_at TEXT NOT NULL);",
                "PRAGMA user_version = 2;",
            ]
        )
    )
    conn.commit()
    conn.close()

    store = FocusStore(path)
    assert store.get_settings()["session_minutes"] == 45
    assert store.list_app_switches() == []
    with sqlite3.connect(path) as check:
        version = check.execute("PRAGMA user_version").fetchone()[0]
    assert version == 5
    assert store.list_experiments() == []
    experiment = store.create_experiment("v3 移行後の実験")
    assert store.get_experiment(experiment.id).name == "v3 移行後の実験"


def test_focus_experiment_record_compare_and_inconclusive(store):
    experiment = store.create_experiment(
        "朝 vs 夜",
        hypothesis="朝の方が集中できる",
        variant_a="朝",
        variant_b="夜",
        metric="focus_minutes",
    )
    assert experiment.status == "active"
    assert store.list_experiments()[0].id == experiment.id
    with pytest.raises(FocusError):
        store.create_experiment("x", variant_a="same", variant_b="same")
    with pytest.raises(FocusError):
        store.create_experiment("x", metric="unknown")
    with pytest.raises(FocusError):
        store.create_experiment(" ")

    session = store.start_session(
        "OS", 45, started_on="2026-12-16", started_at="2026-12-16T09:00:00+00:00"
    )
    with pytest.raises(FocusError):
        store.record_experiment_run(experiment.id, "a", session_id=session.id)
    store.add_interruption("通知", occurred_at="2026-12-16T09:10:00+00:00")
    store.end_session(actual_minutes=40, ended_at="2026-12-16T09:40:00+00:00")
    first = store.record_experiment_run(
        experiment.id,
        "a",
        session_id=session.id,
        progress_pct=80,
        focus_rating=4,
        fatigue=2,
        note="集中できた",
    )
    assert first.focus_minutes == 40
    assert first.interruptions == 1
    assert first.occurred_on == "2026-12-16"
    assert first.session_id == session.id

    store.record_experiment_run(
        experiment.id, "b", focus_minutes=25, interruptions=2, occurred_on="2026-12-16"
    )
    store.record_experiment_run(experiment.id, "a", focus_minutes=20, occurred_on="2026-12-16")
    store.record_experiment_run(experiment.id, "b", focus_minutes=35, occurred_on="2026-12-16")
    insufficient = store.compare_experiment(experiment.id)
    assert insufficient["counts"] == {"a": 2, "b": 2, "total": 4}
    assert insufficient["sufficient_data"] is False
    assert insufficient["conclusive"] is False
    assert "不十分" in insufficient["interpretation"]
    assert insufficient["disclaimer"]

    store.record_experiment_run(experiment.id, "a", focus_minutes=21, occurred_on="2026-12-16")
    store.record_experiment_run(
        experiment.id,
        "b",
        focus_minutes=55,
        interruptions=1,
        progress_pct=90,
        focus_rating=5,
        fatigue=3,
        occurred_on="2026-12-16",
    )
    comparison = store.compare_experiment(experiment.id)
    assert comparison["counts"] == {"a": 3, "b": 3, "total": 6}
    assert comparison["sufficient_data"] is True
    assert comparison["primary_metric"] == "focus_minutes"
    assert comparison["primary_delta"] == 11.33
    assert comparison["direction"] == "b_better"
    assert comparison["conclusive"] is False
    assert "因果関係は断定できません" in comparison["interpretation"]
    assert comparison["disclaimer"]
    by_a = comparison["by_variant"]["a"]
    assert by_a["label"] == "朝"
    assert by_a["focus_minutes"] == 27.0
    assert by_a["interruptions"] == 0.33
    assert by_a["progress_pct"] == 80.0
    assert by_a["focus_rating"] == 4.0
    assert by_a["fatigue"] == 2.0
    by_b = comparison["by_variant"]["b"]
    assert by_b["label"] == "夜"
    assert by_b["focus_minutes"] == 38.33
    assert len(store.list_experiment_runs(experiment.id, variant="b")) == 3

    with pytest.raises(FocusError):
        store.record_experiment_run(experiment.id, "c", focus_minutes=10)
    with pytest.raises(FocusError):
        store.record_experiment_run(experiment.id, "a")
    with pytest.raises(FocusError):
        store.record_experiment_run(
            experiment.id, "a", focus_minutes=10, progress_pct=101
        )
    with pytest.raises(FocusError):
        store.record_experiment_run(
            experiment.id, "a", focus_minutes=10, focus_rating=0
        )
    with pytest.raises(FocusError):
        store.record_experiment_run("missing", "a", focus_minutes=10)

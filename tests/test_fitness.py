import pytest

from core.fitness import FitnessError, FitnessStore


@pytest.fixture
def store(tmp_path):
    return FitnessStore(tmp_path / "fitness.db")


def test_exercise_crud_and_validation(store):
    bench = store.add_exercise(name="ベンチプレス", muscle_group="chest", unit="kg")
    squat = store.add_exercise(name="スクワット", muscle_group="legs")

    assert store.get_exercise(bench.id) == bench
    assert store.find_exercise("ベンチプレス") == bench
    assert store.find_exercise(bench.id[:8]) is None
    assert [e.name for e in store.list_exercises(muscle_group="legs")] == ["スクワット"]
    assert [e.name for e in store.list_exercises()] == ["ベンチプレス", "スクワット"]

    with pytest.raises(FitnessError, match="同じ種目"):
        store.add_exercise(name="ベンチプレス")
    with pytest.raises(FitnessError, match="name"):
        store.add_exercise(name=" ")
    with pytest.raises(FitnessError, match="unit"):
        store.add_exercise(name="懸垂", unit="lb")
    assert squat.unit == "kg"


def test_log_set_creates_session_and_increments_set_index(store):
    store.add_exercise(name="ベンチプレス", muscle_group="chest")

    first = store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-14",
        weight_kg=60,
        reps=10,
        rpe=8,
        kind="push",
    )
    second = store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-14",
        weight_kg=60,
        reps=8,
        kind="push",
    )
    warmup = store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-14",
        weight_kg=40,
        reps=10,
        kind="push",
        is_warmup=True,
    )

    assert first.set_index == 1
    assert second.set_index == 2
    assert warmup.set_index == 3
    assert first.performed_on == "2026-12-14"
    assert first.exercise_name == "ベンチプレス"
    assert first.to_dict()["exercise"] == "ベンチプレス"
    assert len(store.list_sessions()) == 1
    assert len(store.list_sets(exercise="ベンチプレス")) == 3


def test_log_set_reuses_latest_kind_when_omitted(store):
    store.add_exercise(name="スクワット", muscle_group="legs")
    store.log_set(
        exercise="スクワット", performed_on="2026-12-14", weight_kg=100, reps=5, kind="legs"
    )
    second = store.log_set(
        exercise="スクワット", performed_on="2026-12-14", weight_kg=100, reps=5
    )
    assert second.set_index == 2
    assert len(store.list_sessions()) == 1


def test_log_set_validation(store):
    store.add_exercise(name="ベンチプレス")
    with pytest.raises(FitnessError, match="種目が見つかりません"):
        store.log_set(exercise="未知", performed_on="2026-12-14", reps=8)
    with pytest.raises(FitnessError, match="reps"):
        store.log_set(exercise="ベンチプレス", performed_on="2026-12-14", reps=0)
    with pytest.raises(FitnessError, match="weight_kg"):
        store.log_set(
            exercise="ベンチプレス", performed_on="2026-12-14", reps=8, weight_kg=0
        )
    with pytest.raises(FitnessError, match="rpe"):
        store.log_set(
            exercise="ベンチプレス", performed_on="2026-12-14", reps=8, rpe=11
        )
    with pytest.raises(FitnessError, match="kind"):
        store.log_set(
            exercise="ベンチプレス", performed_on="2026-12-14", reps=8, kind="arms"
        )
    with pytest.raises(FitnessError, match="YYYY-MM-DD"):
        store.log_set(exercise="ベンチプレス", performed_on="2026/12/14", reps=8)


def test_body_and_wellness_logs(store):
    metric = store.log_body(measured_on="2026-12-14", weight_kg=70.5, body_fat_pct=18.0)
    assert metric.weight_kg == 70.5
    assert store.get_body_metric(metric.id) == metric
    assert [m.id for m in store.list_body_metrics()] == [metric.id]

    with pytest.raises(FitnessError, match="どちらか"):
        store.log_body(measured_on="2026-12-14")
    with pytest.raises(FitnessError, match="weight_kg"):
        store.log_body(measured_on="2026-12-14", weight_kg=0)
    with pytest.raises(FitnessError, match="body_fat_pct"):
        store.log_body(measured_on="2026-12-14", body_fat_pct=100)

    log = store.log_wellness(logged_on="2026-12-14", sleep_hours=7.5, fatigue=6)
    assert store.latest_wellness() == log
    with pytest.raises(FitnessError, match="sleep_hours"):
        store.log_wellness(logged_on="2026-12-14", sleep_hours=25)
    with pytest.raises(FitnessError, match="fatigue"):
        store.log_wellness(logged_on="2026-12-14", fatigue=0)
    with pytest.raises(FitnessError, match="どちらか"):
        store.log_wellness(logged_on="2026-12-14")


def test_summary_totals_and_warnings(store):
    store.add_exercise(name="ベンチプレス", muscle_group="chest")
    store.add_exercise(name="スクワット", muscle_group="legs")
    store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-14",
        weight_kg=60,
        reps=10,
        rpe=8,
        kind="push",
    )
    store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-14",
        weight_kg=60,
        reps=8,
        rpe=9.5,
        kind="push",
    )
    store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-14",
        weight_kg=40,
        reps=10,
        kind="push",
        is_warmup=True,
    )
    store.log_set(
        exercise="スクワット",
        performed_on="2026-12-13",
        weight_kg=100,
        reps=8,
        kind="legs",
    )
    store.log_body(measured_on="2026-12-10", weight_kg=70)
    store.log_body(measured_on="2026-12-14", weight_kg=69.5, body_fat_pct=18)
    store.log_wellness(logged_on="2026-12-14", sleep_hours=6, fatigue=8)

    summary = store.summary(days=7, today="2026-12-14")

    assert summary["period"] == {
        "days": 7,
        "start": "2026-12-08",
        "end": "2026-12-14",
    }
    assert summary["sessions"] == 2
    assert summary["working_sets"] == 3
    assert summary["reps"] == 26
    assert summary["volume_kg"] == 1880.0
    assert summary["training_days"] == 2
    assert summary["consecutive_days"] == 2
    assert summary["last_session"] == "2026-12-14"
    assert summary["by_kind"][0] == {"kind": "push", "sessions": 1, "sets": 2}
    assert {item["muscle_group"] for item in summary["by_muscle"]} == {"chest", "legs"}
    assert summary["body"]["weight_kg"] == 69.5
    assert summary["body"]["weight_change_kg"] == -0.5
    assert summary["body"]["body_fat_pct"] == 18
    assert summary["wellness"]["fatigue"] == 8
    assert any("RPE" in warning for warning in summary["warnings"])
    assert any("疲労度" in warning for warning in summary["warnings"])


def test_summary_streak_and_empty_period(store):
    store.add_exercise(name="ベンチプレス", muscle_group="chest")
    for day in ("2026-12-12", "2026-12-13", "2026-12-14"):
        store.log_set(
            exercise="ベンチプレス", performed_on=day, weight_kg=50, reps=8, kind="push"
        )

    summary = store.summary(days=7, today="2026-12-14")
    assert summary["consecutive_days"] == 3
    assert summary["training_days"] == 3

    empty = store.summary(days=1, today="2026-12-20")
    assert empty["working_sets"] == 0
    assert any("記録がありません" in warning for warning in empty["warnings"])
    with pytest.raises(FitnessError, match="days"):
        store.summary(days=0)


def test_suggest_progressive_overload_rules(store):
    store.add_exercise(name="ベンチプレス", muscle_group="chest")
    store.add_exercise(name="スクワット", muscle_group="legs")
    store.add_exercise(name="懸垂", muscle_group="back", unit="bodyweight")
    store.add_exercise(name="ショルダープレス", muscle_group="shoulders")

    initial = store.suggest(exercise="ベンチプレス")
    assert initial["basis"] is None
    assert initial["suggestion"]["action"] == "start"
    assert initial["suggestion"]["reps"] == 8

    store.log_set(
        exercise="ベンチプレス", performed_on="2026-12-14", weight_kg=60, reps=8, rpe=8
    )
    bench = store.suggest(exercise="ベンチプレス")
    assert bench["suggestion"] == {
        "action": "weight",
        "weight_kg": 62.5,
        "reps": 8,
        "reason": "前回 8 回以上 → 重量を +2.5kg（8 回目標）",
    }

    store.log_set(
        exercise="スクワット", performed_on="2026-12-14", weight_kg=100, reps=8, rpe=8
    )
    assert store.suggest(exercise="スクワット")["suggestion"]["weight_kg"] == 105.0

    store.log_set(
        exercise="懸垂", performed_on="2026-12-14", reps=10, rpe=7
    )
    pullup = store.suggest(exercise="懸垂")
    assert pullup["suggestion"]["action"] == "reps"
    assert pullup["suggestion"]["weight_kg"] is None
    assert pullup["suggestion"]["reps"] == 11

    store.log_set(
        exercise="ショルダープレス",
        performed_on="2026-12-14",
        weight_kg=30,
        reps=6,
        rpe=8,
    )
    press = store.suggest(exercise="ショルダープレス")
    assert press["suggestion"]["action"] == "reps"
    assert press["suggestion"]["weight_kg"] == 30.0
    assert press["suggestion"]["reps"] == 7

    store.log_set(
        exercise="ベンチプレス", performed_on="2026-12-15", weight_kg=62.5, reps=8, rpe=9.5
    )
    hold = store.suggest(exercise="ベンチプレス")
    assert hold["basis"]["performed_on"] == "2026-12-15"
    assert hold["suggestion"]["action"] == "hold"
    assert hold["suggestion"]["weight_kg"] == 62.5
    assert hold["history"][0]["performed_on"] == "2026-12-15"
    assert hold["history"][1]["performed_on"] == "2026-12-14"
    assert hold["warnings"]


def test_database_is_isolated_and_uses_user_version(tmp_path):
    path = tmp_path / "fitness.db"
    store = FitnessStore(path)
    store.add_exercise(name="ベンチプレス")
    assert path.exists()
    assert not (tmp_path / "jobs.db").exists()
    assert not (tmp_path / "study.db").exists()

    import sqlite3

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_analytics_trends_records_and_readonly(tmp_path):
    from core.fitness import fitness_analytics

    db = tmp_path / "fitness.db"
    store = FitnessStore(db)
    store.add_exercise(name="ベンチプレス", muscle_group="chest")
    store.add_exercise(name="スクワット", muscle_group="legs")
    store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-11-25",
        weight_kg=50,
        reps=8,
        kind="push",
    )
    store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-10",
        weight_kg=60,
        reps=8,
        kind="push",
        rpe=8,
    )
    store.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-10",
        weight_kg=40,
        reps=10,
        kind="push",
        is_warmup=True,
    )
    store.log_set(
        exercise="スクワット",
        performed_on="2026-12-12",
        weight_kg=100,
        reps=5,
        kind="legs",
        rpe=9.5,
    )
    store.log_body(measured_on="2026-12-01", weight_kg=71.0, body_fat_pct=19.0)
    store.log_body(measured_on="2026-12-12", weight_kg=70.0, body_fat_pct=18.0)
    store.log_wellness(logged_on="2026-12-10", sleep_hours=7.0, fatigue=5)
    store.log_wellness(logged_on="2026-12-12", sleep_hours=6.0, fatigue=8)

    before = db.read_bytes()
    report = fitness_analytics(db, days=14, today="2026-12-14")
    assert db.read_bytes() == before
    assert report["available"] is True
    assert report["period"]["start"] == "2026-12-01"
    assert report["period"]["previous_start"] == "2026-11-17"
    assert report["totals"]["sessions"] == 2
    assert report["totals"]["working_sets"] == 2
    assert report["totals"]["volume_kg"] == 980.0
    assert report["totals"]["previous_volume_kg"] == 400.0
    assert report["totals"]["volume_change_pct"] == 145.0
    assert report["totals"]["training_days"] == 2
    assert report["totals"]["training_days_per_week"] == 1.0
    assert [item["muscle_group"] for item in report["by_muscle"]] == ["legs", "chest"]
    assert report["by_exercise"][0]["exercise"] == "スクワット"

    records = {item["exercise"]: item for item in report["personal_records"]}
    assert records["ベンチプレス"]["weight_kg"] == 60
    assert records["ベンチプレス"]["estimated_1rm_kg"] == 76.0
    assert records["スクワット"]["weight_kg"] == 100

    assert report["body"]["weight_change_kg"] == -1.0
    assert report["body"]["body_fat_change_pct"] == -1.0
    assert report["wellness"]["avg_sleep_hours"] == 6.5
    assert report["wellness"]["avg_fatigue"] == 6.5
    assert report["wellness"]["high_fatigue_days"] == 1
    assert any("疲労度8以上" in warning for warning in report["warnings"])
    assert any("RPE 9 以上" in warning for warning in report["warnings"])
    assert any("+145.0%" in item for item in report["highlights"])

    empty = fitness_analytics(tmp_path / "missing.db", days=14, today="2026-12-14")
    assert empty["available"] is False
    assert empty["warnings"] == ["フィットネス記録がありません"]
    assert not (tmp_path / "missing.db").exists()

    with pytest.raises(FitnessError, match="days"):
        fitness_analytics(db, days=0, today="2026-12-14")


def test_readonly_fitness_store_does_not_create_or_modify_db(tmp_path):
    db = tmp_path / "fitness.db"
    with pytest.raises(FitnessError, match="見つかりません"):
        FitnessStore(db, readonly=True)
    assert not db.exists()
    writer = FitnessStore(db)
    summary = writer.summary(days=7, today="2026-12-14")
    assert summary["sessions"] == 0
    before = db.read_bytes()
    readonly = FitnessStore(db, readonly=True)
    assert readonly.summary(days=7, today="2026-12-14")["warnings"]
    assert db.read_bytes() == before

from datetime import date

import pytest

from core.planning import (
    build_agenda,
    carryover_tasks,
    completed_on_tokyo,
    daily_review,
    list_reviews,
    week_start_for,
    weekly_review,
)
from core.study import StudyError, StudyStore

TODAY = "2026-12-14"


@pytest.fixture
def store(tmp_path):
    return StudyStore(tmp_path / "study.db")


def add_plan(store, *, days=None):
    return store.add_plan(
        course="os",
        material="教科書",
        start_page=1,
        end_page=20,
        exam_on="2026-12-20",
        daily_minutes=60,
        difficulty="normal",
        plan={
            "days": days
            or [
                {
                    "date": "2026-12-14",
                    "kind": "study",
                    "start_page": 1,
                    "end_page": 5,
                    "pages": 5,
                    "estimated_minutes": 15,
                },
                {
                    "date": "2026-12-15",
                    "kind": "study",
                    "start_page": 6,
                    "end_page": 10,
                    "pages": 5,
                    "estimated_minutes": 15,
                },
                {
                    "date": "2026-12-18",
                    "kind": "review",
                    "start_page": None,
                    "end_page": None,
                    "pages": 0,
                    "estimated_minutes": 20,
                    "review_of": ["2026-12-14"],
                },
            ],
            "study_days": 2,
            "review_days": 1,
            "shortfall_pages": 10,
        },
    )


def test_build_agenda_prioritizes_and_respects_capacity(store):
    plan = add_plan(store)
    overdue = store.add_task(
        course="os",
        title="期限切れ",
        due_on="2026-12-10",
        priority="high",
        estimated_minutes=20,
    )
    due_today = store.add_task(
        course="db",
        title="今日",
        due_on=TODAY,
        priority="normal",
        estimated_minutes=30,
    )
    future = store.add_task(
        course="db",
        title="今後",
        due_on="2026-12-16",
        priority="low",
        estimated_minutes=20,
    )
    undated = store.add_task(
        course="db",
        title="期限なし",
        priority="normal",
        estimated_minutes=10,
    )
    store.add_exam(course="os", exam_on="2026-12-20", title="期末")
    store.set_capacity(date=TODAY, available_minutes=90)

    result = build_agenda(store, today=TODAY, days=7, default_minutes=60)

    today = result["days"][0]
    today_ids = [item["task_id"] for item in today["items"] if item["task_id"]]
    assert today["available_minutes"] == 90
    assert today["planned_minutes"] == 75
    assert today["overbooked"] is False
    assert today_ids[0] == overdue.id
    assert due_today.id in today_ids
    assert undated.id in today_ids
    assert future.id not in today_ids
    assert today_ids.index(due_today.id) < today_ids.index(undated.id)
    assert result["days"][2]["items"][0]["task_id"] == future.id
    assert result["exams"][0]["days_left"] == 6
    assert result["exams"][0]["has_plan"] is True
    assert result["exams"][0]["shortfall_pages"] == 10
    assert any(item["plan_id"] == plan.id for item in today["items"])
    assert result["unscheduled"] == []


def test_agenda_overbook_warning_and_unscheduled(store):
    add_plan(store)
    store.add_task(
        course="db",
        title="大きいタスク",
        due_on=TODAY,
        estimated_minutes=120,
    )
    store.set_capacity(date=TODAY, available_minutes=10)

    result = build_agenda(store, today=TODAY, days=1, default_minutes=120)

    today = result["days"][0]
    assert today["overbooked"] is True
    assert today["planned_minutes"] == 15
    assert result["unscheduled"][0]["title"] == "大きいタスク"
    assert any("超えています" in warning for warning in result["warnings"])
    assert any("未配置" in warning for warning in result["warnings"])


def test_agenda_is_deterministic(store):
    add_plan(store)
    store.add_task(course="db", title="a", due_on="2026-12-10", estimated_minutes=10)
    store.add_task(course="db", title="b", estimated_minutes=10)

    first = build_agenda(store, today=TODAY, days=7, default_minutes=60)
    second = build_agenda(store, today=TODAY, days=7, default_minutes=60)

    assert first == second


def test_carryover_moves_overdue_manual_tasks_with_history(store):
    plan = add_plan(
        store,
        days=[
            {
                "date": "2026-12-13",
                "kind": "study",
                "start_page": 1,
                "end_page": 2,
                "pages": 2,
                "estimated_minutes": 20,
            }
        ],
    )
    plan_task = store.add_task(
        course="os",
        title="計画タスク",
        due_on="2026-12-13",
        plan_id=plan.id,
        plan_date="2026-12-13",
    )
    first = store.add_task(
        course="os", title="期限切れ1", due_on="2026-12-10", priority="high", estimated_minutes=30
    )
    second = store.add_task(course="os", title="期限切れ2", due_on="2026-12-11")
    third = store.add_task(course="os", title="期限切れ3", due_on="2026-12-12")
    store.set_capacity(date="2026-12-15", available_minutes=40)

    result = carryover_tasks(
        store,
        today=TODAY,
        days=4,
        default_minutes=40,
        max_per_day=1,
    )

    assert [item["task_id"] for item in result["moved"]] == [first.id, second.id, third.id]
    assert [item["to_due"] for item in result["moved"]] == [
        "2026-12-15",
        "2026-12-16",
        "2026-12-17",
    ]
    assert result["skipped"] == []
    assert store.get_task(first.id).due_on == "2026-12-15"
    assert store.get_task(plan_task.id).due_on == "2026-12-13"
    moves = store.list_task_moves(task_id=first.id)
    assert len(moves) == 1
    assert moves[0].reason == "planning carryover from 2026-12-14"
    assert any("計画タスク" in warning for warning in result["warnings"])


def test_carryover_caps_total_and_reports_skipped(store):
    for index in range(5):
        store.add_task(
            course="os",
            title=f"期限切れ{index}",
            due_on="2026-12-10",
            estimated_minutes=30,
        )
    store.set_capacity(date="2026-12-15", available_minutes=0)

    result = carryover_tasks(
        store,
        today=TODAY,
        days=2,
        default_minutes=0,
        max_total=3,
        max_per_day=1,
    )

    assert result["moved"] == []
    assert len(result["skipped"]) == 3
    assert result["remaining_overdue"] == 2
    assert any("上限 3 件" in warning for warning in result["warnings"])
    assert len(store.list_tasks(status="open")) == 5


def test_daily_review_saves_history_and_uses_analytics(store, monkeypatch):
    add_plan(store)
    store.add_session(
        studied_on=TODAY,
        course="os",
        minutes=30,
        start_page=1,
        end_page=5,
    )
    done = store.add_task(course="os", title="完了", due_on=TODAY)
    store.add_task(course="os", title="期限切れ", due_on="2026-12-10")
    monkeypatch.setattr("core.study._now", lambda: "2026-12-14T03:00:00+00:00")
    store.complete_task(done.id)

    result = daily_review(store, today=TODAY, default_minutes=120)

    assert result["actual_minutes"] == 30
    assert result["actual_pages"] == 5
    assert result["sessions"] == 1
    assert [task["id"] for task in result["completed"]] == [done.id]
    assert result["analytics"]["totals"]["sessions"] == 1
    assert result["review_id"]
    assert any("planning carry" in item for item in result["recommendations"])
    reviews = list_reviews(store, kind="daily")["reviews"]
    assert reviews[0]["id"] == result["review_id"]
    assert reviews[0]["summary"]["actual_minutes"] == 30


def test_weekly_review_uses_analytics_and_capacity(store, monkeypatch):
    add_plan(store)
    store.add_session(studied_on="2026-12-14", course="os", minutes=30)
    store.add_session(studied_on="2026-12-15", course="os", minutes=60)
    done = store.add_task(course="os", title="完了", due_on="2026-12-15")
    store.add_task(course="os", title="未完了", due_on="2026-12-18")
    monkeypatch.setattr("core.study._now", lambda: "2026-12-15T03:00:00+00:00")
    store.complete_task(done.id)
    store.set_capacity(date="2026-12-14", available_minutes=60)

    result = weekly_review(
        store,
        week_start="2026-12-14",
        today="2026-12-16",
        default_minutes=100,
    )

    assert result["week_start"] == "2026-12-14"
    assert result["week_end"] == "2026-12-20"
    assert result["sessions"] == 2
    assert result["minutes"] == 90
    assert result["available_minutes"] == 660
    assert result["completed_count"] == 1
    assert result["analytics"]["totals"]["minutes"] == 90
    assert len(result["plan_items"]) == 3
    assert len(result["open_week"]) == 1
    assert result["review_id"]
    assert any("未完了タスク" in item for item in result["recommendations"])


def test_week_start_and_tokyo_completed_date():
    assert week_start_for(date(2026, 12, 14)) == date(2026, 12, 14)
    assert week_start_for(date(2026, 12, 16)) == date(2026, 12, 14)
    assert completed_on_tokyo("2026-12-14T15:30:00+00:00") == date(2026, 12, 15)
    assert completed_on_tokyo(None) is None


def test_build_agenda_validation(store):
    with pytest.raises(StudyError, match="1-31"):
        build_agenda(store, today=TODAY, days=0)
    with pytest.raises(StudyError, match="default_minutes"):
        build_agenda(store, today=TODAY, days=1, default_minutes=-1)
    with pytest.raises(StudyError, match="未来"):
        weekly_review(store, week_start="2026-12-21", today=TODAY)


def test_build_agenda_ignores_tasks_outside_past_range(store):
    store.add_task(course="os", title="期限切れ", due_on="2026-12-10")
    store.add_task(course="os", title="今日", due_on=TODAY)

    result = build_agenda(store, today=TODAY, start="2026-12-01", days=3)

    assert all(day["items"] == [] for day in result["days"])
    assert result["unscheduled"] == []

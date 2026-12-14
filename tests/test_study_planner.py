import pytest

from core.config import Settings
from core.skill import SkillContext
from core.study import StudyError, StudyStore
from skills.registry import build_registry
from skills.university.study_planner import (
    create_plan,
    list_plans,
    plan_today,
    replan,
    show_plan,
)


@pytest.fixture
def store(tmp_path):
    return StudyStore(tmp_path / "study.db")


def test_create_plan_registers_today_task_idempotently(store):
    result = create_plan(
        store,
        course="os",
        material="教科書",
        start_page=1,
        end_page=20,
        exam_on="2026-12-21",
        from_date="2026-12-14",
        today="2026-12-14",
    )

    plan = result["plan"]
    task = result["task"]
    assert plan["status"] == "active"
    assert plan["revision"] == 1
    assert plan["study_days"] == 6
    assert task["due_on"] == "2026-12-14"
    assert task["title"].startswith("[計画] 教科書 p1-p4")
    assert task["plan_id"] == plan["id"]

    again = plan_today(store, plan_id=plan["id"], today="2026-12-14")
    assert again["task"]["id"] == task["id"]
    assert len(store.list_tasks(plan_id=plan["id"])) == 1


def test_create_plan_rejects_duplicate_active(store):
    create_plan(
        store,
        course="os",
        start_page=1,
        end_page=10,
        exam_on="2026-12-21",
        from_date="2026-12-14",
    )

    with pytest.raises(StudyError, match="replan"):
        create_plan(
            store,
            course="os",
            start_page=1,
            end_page=10,
            exam_on="2026-12-21",
            from_date="2026-12-14",
        )


def test_replan_preserves_history_and_cancels_old_tasks(store):
    first = create_plan(
        store,
        course="os",
        start_page=1,
        end_page=20,
        exam_on="2026-12-21",
        from_date="2026-12-14",
        today="2026-12-14",
    )
    old_plan = first["plan"]
    old_task = first["task"]
    store.add_session(
        studied_on="2026-12-14",
        course="os",
        minutes=30,
        start_page=1,
        end_page=4,
    )

    second = replan(
        store,
        plan_id=old_plan["id"],
        from_date="2026-12-15",
        today="2026-12-15",
    )

    new_plan = second["plan"]
    assert second["previous_plan_id"] == old_plan["id"]
    assert second["cancelled_tasks"] == 1
    assert new_plan["revision"] == 2
    assert new_plan["parent_id"] == old_plan["id"]
    assert new_plan["days"][0]["start_page"] == 5
    assert new_plan["status"] == "active"
    assert store.get_plan(old_plan["id"]).status == "superseded"
    assert store.get_task(old_task["id"]).status == "cancelled"
    assert store.get_task(second["task"]["id"]).due_on == "2026-12-15"
    assert [plan["revision"] for plan in list_plans(store)["plans"]] == [2, 1]
    assert show_plan(store, plan_id=old_plan["id"])["plan"]["days"] == old_plan["days"]


def test_replan_by_course_and_today_on_rest_day(store):
    first = create_plan(
        store,
        course="os",
        start_page=1,
        end_page=20,
        exam_on="2026-12-21",
        from_date="2026-12-14",
        rest_days="1",
        today="2026-12-14",
    )
    assert first["task"] is None

    today = plan_today(store, course="os", today="2026-12-14")
    assert today["day"] is None
    assert today["task"] is None
    assert "学習日ではありません" in today["warnings"][0]

    second = replan(
        store,
        course="os",
        from_date="2026-12-15",
        today="2026-12-15",
    )
    assert second["plan"]["revision"] == 2
    assert second["task"]["due_on"] == "2026-12-15"


def test_shortfall_is_reported(store):
    result = create_plan(
        store,
        course="os",
        start_page=1,
        end_page=100,
        exam_on="2026-12-16",
        from_date="2026-12-14",
        today="2026-12-14",
    )

    assert result["plan"]["shortfall_pages"] == 60
    assert result["warnings"]
    assert "不足" in result["warnings"][0]


def test_study_planner_skill_is_registered_and_runs(tmp_path):
    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )
    registry = build_registry()

    assert "university.plan" in registry
    result = registry.run(
        "university.plan",
        {
            "action": "create",
            "course": "os",
            "start_page": 1,
            "end_page": 10,
            "exam_on": "2026-12-21",
            "from_date": "2026-12-14",
            "today": "2026-12-14",
        },
        context=SkillContext(settings=settings),
    )

    assert result.status == "ok"
    assert result.outputs["plan"]["revision"] == 1
    assert (tmp_path / "data" / "study.db").exists()

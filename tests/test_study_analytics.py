import pytest

from core.config import Settings
from core.skill import SkillContext
from core.study import StudyError, StudyStore
from core.study_analytics import analyze
from skills.registry import build_registry

TODAY = "2026-12-14"


@pytest.fixture
def store(tmp_path):
    store = StudyStore(tmp_path / "study.db")
    store.add_session(
        studied_on="2026-12-14",
        course="os",
        minutes=30,
        start_page=1,
        end_page=10,
    )
    store.add_session(
        studied_on="2026-12-13",
        course="os",
        minutes=60,
        start_page=11,
        end_page=20,
    )
    store.add_session(studied_on="2026-12-12", course="os", minutes=15)
    store.add_session(
        studied_on="2026-12-10",
        course="db",
        minutes=20,
        start_page=1,
        end_page=5,
    )
    store.add_task(course="os", title="期限切れ", due_on="2026-12-10")
    store.add_task(course="os", title="今日", due_on="2026-12-14")
    store.add_task(course="db", title="今後", due_on="2026-12-16")
    store.add_task(course="os", title="期限なし")
    store.add_exam(course="os", exam_on="2026-12-20", title="期末")
    store.add_exam(course="db", exam_on="2026-12-25", title="中間")
    store.add_exam(course="os", exam_on="2027-02-01", title="遠い試験")
    store.add_plan(
        course="os",
        material="教科書",
        start_page=1,
        end_page=20,
        exam_on="2026-12-20",
        daily_minutes=60,
        difficulty="normal",
        plan={
            "shortfall_pages": 0,
            "study_days": 3,
            "review_days": 1,
        },
    )
    return store


def complete_task_in_period(store, monkeypatch):
    task = store.add_task(course="os", title="完了", due_on="2026-12-13")
    monkeypatch.setattr("core.study._now", lambda: "2026-12-13T00:00:00+00:00")
    store.complete_task(task.id)


def test_analyze_totals_courses_and_daily(store):
    result = analyze(store, days=7, today=TODAY)

    assert result["period"] == {
        "from": "2026-12-08",
        "to": "2026-12-14",
        "days": 7,
    }
    assert result["totals"] == {
        "sessions": 4,
        "minutes": 125,
        "pages": 25,
        "study_days": 4,
        "streak_days": 3,
        "avg_minutes_per_study_day": 31.2,
    }
    assert result["by_course"][0]["course"] == "os"
    assert result["by_course"][0]["minutes"] == 105
    assert result["by_course"][0]["share"] == 84.0
    assert result["by_course"][1]["course"] == "db"
    assert len(result["daily"]) == 7
    assert result["daily"][-1] == {
        "date": "2026-12-14",
        "sessions": 1,
        "minutes": 30,
        "pages": 10,
    }
    assert result["daily"][0] == {
        "date": "2026-12-08",
        "sessions": 0,
        "minutes": 0,
        "pages": 0,
    }


def test_tasks_and_recommendations(store, monkeypatch):
    complete_task_in_period(store, monkeypatch)

    result = analyze(store, days=7, today=TODAY)

    assert result["tasks"]["open"] == 4
    assert len(result["tasks"]["overdue"]) == 1
    assert len(result["tasks"]["due_today"]) == 1
    assert len(result["tasks"]["upcoming"]) == 1
    assert result["tasks"]["no_due"] == 1
    assert result["tasks"]["completed_in_period"] == 1
    assert any("期限切れタスク" in item for item in result["recommendations"])
    assert any("学習日数" in item for item in result["recommendations"])
    assert any("db" in item and "学習計画がありません" in item for item in result["recommendations"])
    assert result["warnings"]


def test_exams_and_plans(store):
    result = analyze(store, days=7, today=TODAY)

    assert result["exams"][0]["course"] == "os"
    assert result["exams"][0]["days_left"] == 6
    assert result["exams"][0]["has_plan"] is True
    assert result["exams"][1]["course"] == "db"
    assert result["exams"][1]["has_plan"] is False
    assert result["exams"][2]["days_left"] == 49
    assert result["plans"] == [
        {
            "id": result["plans"][0]["id"],
            "course": "os",
            "material": "教科書",
            "exam_on": "2026-12-20",
            "revision": 1,
            "study_days": 3,
            "review_days": 1,
            "shortfall_pages": 0,
        }
    ]


def test_exam_shortfall_recommendation(tmp_path):
    store = StudyStore(tmp_path / "study.db")
    store.add_exam(course="os", exam_on="2026-12-16", title="期末")
    store.add_plan(
        course="os",
        start_page=1,
        end_page=100,
        exam_on="2026-12-16",
        daily_minutes=60,
        difficulty="normal",
        plan={"shortfall_pages": 30, "study_days": 2, "review_days": 0},
    )

    result = analyze(store, days=7, today=TODAY)

    assert any("30 ページ不足" in item for item in result["recommendations"])


def test_course_filter_and_empty_store(tmp_path):
    store = StudyStore(tmp_path / "study.db")
    store.add_session(studied_on=TODAY, course="db", minutes=20)
    store.add_task(course="db", title="db task", due_on="2026-12-10")
    store.add_exam(course="os", exam_on="2026-12-20", title="os exam")

    filtered = analyze(store, days=7, course="db", today=TODAY)
    assert filtered["course"] == "db"
    assert filtered["totals"]["sessions"] == 1
    assert [item["course"] for item in filtered["by_course"]] == ["db"]
    assert filtered["exams"] == []
    assert len(filtered["tasks"]["overdue"]) == 1

    empty = analyze(StudyStore(tmp_path / "empty.db"), days=7, today=TODAY)
    assert empty["totals"]["sessions"] == 0
    assert empty["by_course"] == []
    assert empty["tasks"]["open"] == 0
    assert empty["recommendations"] == ["期間内に学習記録がありません。まず1セッション記録してください。"]


def test_validation(store):
    with pytest.raises(StudyError, match="1-3650"):
        analyze(store, days=0, today=TODAY)
    with pytest.raises(StudyError, match="YYYY-MM-DD"):
        analyze(store, days=7, today="2026/12/14")


def test_analytics_skill_is_registered_and_runs(tmp_path):
    store = StudyStore(tmp_path / "study.db")
    store.add_session(studied_on=TODAY, course="os", minutes=30)
    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path,
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )
    registry = build_registry()

    assert "university.analytics" in registry
    result = registry.run(
        "university.analytics",
        {"days": 7, "today": TODAY},
        context=SkillContext(settings=settings),
    )

    assert result.status == "ok"
    assert result.outputs["totals"]["sessions"] == 1
    assert result.outputs["period"]["to"] == TODAY

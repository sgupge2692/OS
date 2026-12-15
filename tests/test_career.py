import sqlite3
from datetime import UTC, datetime

import pytest

from core.career import TIMEZONE, CareerError, CareerStore


@pytest.fixture
def store(tmp_path):
    return CareerStore(tmp_path / "career.db")


def test_company_crud_search_and_duplicate(store):
    company = store.add_company(
        name="テスト 株式会社",
        industry="IT",
        location="東京",
        website="https://example.com",
        notes="企業研究メモ",
    )
    assert store.get_company(company.id) == company
    assert store.find_company("テスト 株式会社") == company
    assert store.find_company("テスト　株式会社") == company
    assert store.find_company(company.id[:8]) == company
    assert store.find_company("存在しない") is None

    with pytest.raises(CareerError, match="同じ企業"):
        store.add_company(name="テスト　株式会社")
    with pytest.raises(CareerError, match="name"):
        store.add_company(name=" ")

    assert [c.name for c in store.list_companies(query="it")] == ["テスト 株式会社"]
    assert [c.name for c in store.list_companies(query="東京")] == ["テスト 株式会社"]
    assert [c.name for c in store.list_companies(industry="IT")] == ["テスト 株式会社"]
    assert store.list_companies(industry="金融") == []

    updated = store.update_company(
        company.id, location="大阪", notes="更新メモ"
    )
    assert updated.location == "大阪"
    assert updated.notes == "更新メモ"
    assert updated.industry == "IT"

    with pytest.raises(CareerError, match="更新する項目"):
        store.update_company(company.id)
    with pytest.raises(CareerError, match="企業が見つかりません"):
        store.update_company("未知", notes="x")


def test_application_crud_and_status_history(store):
    store.add_company(name="テスト株式会社")
    application = store.add_application(
        company="テスト株式会社",
        role="エンジニア",
        status="APPLIED",
        source="リクナビ",
        es_deadline="2026-12-20",
        notes="第一志望",
        occurred_on="2026-12-14",
    )

    assert application.applied_on == "2026-12-14"
    assert application.status == "APPLIED"
    assert store.get_application(application.id) == application
    assert store.find_application(application.id[:8]) == application
    assert store.resolve_application(application.id) == application

    events = store.list_status_events(application.id)
    assert len(events) == 1
    assert events[0].status == "APPLIED"
    assert events[0].occurred_on == "2026-12-14"
    assert events[0].note == "応募を登録"

    with pytest.raises(CareerError, match="同じ企業・職種"):
        store.add_application(company="テスト株式会社", role="エンジニア")
    with pytest.raises(CareerError, match="status"):
        store.add_application(
            company="テスト株式会社", role="デザイナー", status="UNKNOWN"
        )
    with pytest.raises(CareerError, match="role"):
        store.add_application(company="テスト株式会社", role=" ")
    with pytest.raises(CareerError, match="YYYY-MM-DD"):
        store.add_application(
            company="テスト株式会社", role="デザイナー", es_deadline="2026/12/20"
        )
    with pytest.raises(CareerError, match="企業が見つかりません"):
        store.add_application(company="未知", role="エンジニア")

    with pytest.raises(CareerError, match="既に APPLIED"):
        store.change_status(application.id, "APPLIED")

    updated, event = store.change_status(
        application.id,
        "INTERVIEW",
        occurred_on="2026-12-15",
        note="一次面接へ",
    )
    assert updated.status == "INTERVIEW"
    assert event.status == "INTERVIEW"
    assert event.occurred_on == "2026-12-15"
    history = store.list_status_events(application.id)
    assert [item.status for item in history] == ["INTERVIEW", "APPLIED"]
    assert history[0].note == "一次面接へ"

    with pytest.raises(CareerError, match="status"):
        store.change_status(application.id, "UNKNOWN")
    with pytest.raises(CareerError, match="YYYY-MM-DD"):
        store.change_status(application.id, "OFFER", occurred_on="2026/12/20")


def test_status_applied_sets_applied_on(store):
    store.add_company(name="テスト株式会社")
    application = store.add_application(
        company="テスト株式会社",
        role="エンジニア",
        status="INTERESTED",
        occurred_on="2026-12-10",
    )
    assert application.applied_on is None

    updated, event = store.change_status(
        application.id, "APPLIED", occurred_on="2026-12-12"
    )
    assert updated.applied_on == "2026-12-12"
    assert event.status == "APPLIED"

    store.change_status(application.id, "DOCUMENT_SCREENING", occurred_on="2026-12-13")
    assert store.get_application(application.id).applied_on == "2026-12-12"


def test_update_application_and_filters(store):
    store.add_company(name="A社")
    store.add_company(name="B社")
    first = store.add_application(
        company="A社", role="エンジニア", status="APPLIED", occurred_on="2026-12-14"
    )
    store.add_application(
        company="B社", role="デザイナー", status="INTERESTED", occurred_on="2026-12-14"
    )
    store.add_application(
        company="A社", role="デザイナー", status="INTERESTED", occurred_on="2026-12-14"
    )

    updated = store.update_application(
        first.id,
        role="バックエンド",
        source="会社HP",
        es_deadline="2026-12-25",
        notes="更新",
    )
    assert updated.role == "バックエンド"
    assert updated.source == "会社HP"
    assert updated.es_deadline == "2026-12-25"

    cleared = store.update_application(first.id, es_deadline="")
    assert cleared.es_deadline is None

    with pytest.raises(CareerError, match="更新する項目"):
        store.update_application(first.id)
    with pytest.raises(CareerError, match="同じ企業・職種"):
        store.update_application(first.id, role="デザイナー")
    with pytest.raises(CareerError, match="応募が見つかりません"):
        store.update_application("未知", notes="x")

    assert len(store.list_applications()) == 3
    assert len(store.list_applications(company="A社")) == 2
    assert len(store.list_applications(status="INTERESTED")) == 2
    with pytest.raises(CareerError, match="status"):
        store.list_applications(status="UNKNOWN")


def test_interviews_timezone_and_status(store):
    store.add_company(name="テスト株式会社")
    application = store.add_application(
        company="テスト株式会社", role="エンジニア", occurred_on="2026-12-14"
    )

    interview = store.add_interview(
        application=application.id,
        scheduled_at="2026-12-20 14:00",
        round="1次",
        format="オンライン",
        location="Zoom",
        interviewer="人事",
        notes="準備する",
    )
    assert interview.scheduled_at == "2026-12-20T14:00+09:00"
    assert interview.status == "scheduled"
    assert store.get_interview(interview.id) == interview
    assert store.resolve_interview(interview.id[:8]) == interview

    utc = store.add_interview(
        application=application.id,
        scheduled_at="2026-12-21T05:00:00+00:00",
    )
    assert utc.scheduled_at == "2026-12-21T14:00+09:00"

    with pytest.raises(CareerError, match="scheduled_at"):
        store.add_interview(application=application.id, scheduled_at="2026/12/20 14:00")
    with pytest.raises(CareerError, match="応募が見つかりません"):
        store.add_interview(application="未知", scheduled_at="2026-12-20 14:00")

    upcoming = store.list_interviews(upcoming=True, today="2026-12-15")
    assert [item.id for item in upcoming] == [interview.id, utc.id]
    assert store.list_interviews(application=application.id, limit=1) == [interview]

    with pytest.raises(CareerError, match="limit"):
        store.list_interviews(limit=0)

    done = store.set_interview_status(interview.id, "done", notes="完了メモ")
    assert done.status == "done"
    assert done.notes == "完了メモ"
    cancelled = store.set_interview_status(utc.id, "cancelled")
    assert cancelled.status == "cancelled"
    with pytest.raises(CareerError, match="status"):
        store.set_interview_status(interview.id, "unknown")
    with pytest.raises(CareerError, match="面接が見つかりません"):
        store.resolve_interview("未知")


def test_questions_and_reverse_questions(store):
    store.add_company(name="テスト株式会社")
    application = store.add_application(
        company="テスト株式会社", role="エンジニア", occurred_on="2026-12-14"
    )
    other = store.add_application(
        company="テスト株式会社", role="デザイナー", occurred_on="2026-12-14"
    )
    interview = store.add_interview(
        application=application.id, scheduled_at="2026-12-20 14:00"
    )

    asked = store.add_question(
        application=application.id,
        question="自己紹介をお願いします",
        interview=interview.id,
    )
    assert asked.kind == "asked"
    assert asked.status == "asked"
    assert asked.interview_id == interview.id

    reverse = store.add_question(
        application=application.id,
        question="評価制度は？",
        kind="reverse",
    )
    assert reverse.status == "open"

    answered = store.add_question(
        application=application.id,
        question="志望動機は？",
        answer="挑戦したいから",
    )
    assert answered.status == "answered"

    with pytest.raises(CareerError, match="question"):
        store.add_question(application=application.id, question=" ")
    with pytest.raises(CareerError, match="kind"):
        store.add_question(application=application.id, question="x", kind="other")
    with pytest.raises(CareerError, match="status"):
        store.add_question(
            application=application.id, question="x", status="unknown"
        )
    with pytest.raises(CareerError, match="属していません"):
        store.add_question(
            application=other.id, question="x", interview=interview.id
        )

    assert len(store.list_questions(application=application.id)) == 3
    assert len(store.list_questions(kind="reverse")) == 1
    assert len(store.list_questions(status="open")) == 1

    updated = store.update_question(
        reverse.id, answer="成果主義です", status="asked"
    )
    assert updated.answer == "成果主義です"
    assert updated.status == "asked"
    with pytest.raises(CareerError, match="更新する項目"):
        store.update_question(reverse.id)
    with pytest.raises(CareerError, match="status"):
        store.update_question(reverse.id, status="unknown")
    assert store.resolve_question(reverse.id[:8]) == updated


def test_tasks_lifecycle(store):
    store.add_company(name="テスト株式会社")
    application = store.add_application(
        company="テスト株式会社", role="エンジニア", occurred_on="2026-12-14"
    )

    task = store.add_task(
        title="ESを書く",
        application=application.id,
        due_on="2026-12-18",
        priority="high",
        estimated_minutes=60,
        notes="志望動機から",
    )
    assert task.status == "open"
    assert task.priority == "high"
    assert task.estimated_minutes == 60
    assert task.company_name == "テスト株式会社"
    assert task.role == "エンジニア"
    assert store.resolve_task(task.id[:8]) == task

    assert len(store.list_tasks(application=application.id)) == 1
    assert len(store.list_tasks(due_within=3, today="2026-12-15")) == 1
    assert len(store.list_tasks(due_within=1, today="2026-12-15")) == 0

    done = store.complete_task(task.id)
    assert done.status == "done"
    assert done.completed_at
    assert store.complete_task(task.id) == done

    with pytest.raises(CareerError, match="title"):
        store.add_task(title=" ")
    with pytest.raises(CareerError, match="priority"):
        store.add_task(title="x", priority="urgent")
    with pytest.raises(CareerError, match="estimated_minutes"):
        store.add_task(title="x", estimated_minutes=-1)
    with pytest.raises(CareerError, match="TODOが見つかりません"):
        store.resolve_task("未知")


def test_deadlines_include_es_interviews_and_tasks(store):
    store.add_company(name="A社")
    store.add_company(name="B社")
    store.add_company(name="C社")
    a = store.add_application(
        company="A社",
        role="エンジニア",
        status="APPLIED",
        es_deadline="2026-12-18",
        occurred_on="2026-12-14",
    )
    store.add_application(
        company="B社",
        role="デザイナー",
        status="APPLIED",
        es_deadline="2026-12-10",
        occurred_on="2026-12-01",
    )
    store.add_application(
        company="C社",
        role="企画",
        status="OFFER",
        es_deadline="2026-12-16",
        occurred_on="2026-12-01",
    )
    interview = store.add_interview(
        application=a.id, scheduled_at="2026-12-17 10:00", round="1次"
    )
    cancelled = store.add_interview(
        application=a.id, scheduled_at="2026-12-16 10:00"
    )
    store.set_interview_status(cancelled.id, "cancelled")
    store.add_interview(application=a.id, scheduled_at="2026-12-14 10:00")
    overdue_task = store.add_task(
        title="締切タスク", application=a.id, due_on="2026-12-11"
    )
    done_task = store.add_task(
        title="完了タスク", application=a.id, due_on="2026-12-12"
    )
    store.complete_task(done_task.id)

    items = store.deadlines(days=7, today="2026-12-15")
    assert [item["date"] for item in items] == [
        "2026-12-10",
        "2026-12-11",
        "2026-12-17",
        "2026-12-18",
    ]
    assert items[0]["kind"] == "es_deadline"
    assert items[0]["company"] == "B社"
    assert items[1]["task_id"] == overdue_task.id
    assert items[1]["overdue"] is True
    assert items[2]["interview_id"] == interview.id
    assert items[2]["time"] == "10:00"
    assert items[2]["days_left"] == 2
    assert all(item["company"] != "C社" for item in items)

    only_a = store.deadlines(days=7, today="2026-12-15", company="A社")
    assert all(item["company"] == "A社" for item in only_a)
    assert {item["kind"] for item in only_a} == {"task", "interview", "es_deadline"}

    with pytest.raises(CareerError, match="days"):
        store.deadlines(days=-1)


def test_summary_analytics_and_warnings(store):
    store.add_company(name="A社")
    store.add_company(name="B社")
    active = store.add_application(
        company="A社",
        role="エンジニア",
        status="INTERESTED",
        es_deadline="2026-12-20",
        occurred_on="2026-11-01",
    )
    store.change_status(active.id, "INTERVIEW", occurred_on="2026-11-01")
    offered = store.add_application(
        company="B社", role="デザイナー", status="OFFER", occurred_on="2026-12-14"
    )
    store.add_application(
        company="B社", role="企画", status="REJECTED", occurred_on="2026-12-01"
    )
    store.add_interview(
        application=active.id, scheduled_at="2026-12-17 10:00"
    )
    done_interview = store.add_interview(
        application=offered.id, scheduled_at="2026-12-10 10:00"
    )
    store.set_interview_status(done_interview.id, "done")
    store.add_task(
        title="期限切れ", application=active.id, due_on="2026-12-10"
    )
    store.add_task(title="今日", application=active.id, due_on="2026-12-15")
    store.add_task(title="今後", application=active.id, due_on="2026-12-18")

    summary = store.summary(days=30, today="2026-12-15")

    assert summary["period"] == {
        "days": 30,
        "start": "2026-11-16",
        "end": "2026-12-15",
    }
    assert summary["companies"] == 2
    assert summary["applications"]["total"] == 3
    assert summary["applications"]["active"] == 1
    assert summary["applications"]["by_status"]["INTERVIEW"] == 1
    assert summary["applications"]["by_status"]["OFFER"] == 1
    assert summary["applications"]["by_status"]["REJECTED"] == 1
    assert summary["interviews"] == {"upcoming_7d": 1, "done_in_period": 1}
    assert summary["tasks"] == {
        "open": 3,
        "overdue": 1,
        "due_today": 1,
        "next_7d": 1,
    }
    assert summary["status_events_in_period"] == 2
    assert any("期限切れ" in warning for warning in summary["warnings"])
    assert any("面接" in warning for warning in summary["warnings"])
    assert any("動きのない" in warning for warning in summary["warnings"])
    assert summary["stale_applications"][0]["company"] == "A社"
    assert summary["recommendations"]


def test_summary_empty_and_validation(store):
    summary = store.summary(days=7, today="2026-12-15")
    assert summary["applications"]["total"] == 0
    assert summary["companies"] == 0
    assert any("応募が登録されていません" in warning for warning in summary["warnings"])
    assert summary["recommendations"]
    with pytest.raises(CareerError, match="days"):
        store.summary(days=0)


def test_database_is_isolated_and_uses_user_version(tmp_path):
    path = tmp_path / "career.db"
    store = CareerStore(path)
    store.add_company(name="テスト株式会社")
    assert path.exists()
    assert not (tmp_path / "jobs.db").exists()
    assert not (tmp_path / "study.db").exists()
    assert not (tmp_path / "fitness.db").exists()

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert {
            "companies",
            "applications",
            "status_events",
            "interviews",
            "questions",
            "career_tasks",
        } <= tables
    finally:
        conn.close()


def test_date_fields_accept_datetime_without_time_component(store):
    store.add_company(name="テスト株式会社")
    application = store.add_application(
        company="テスト株式会社",
        role="エンジニア",
        status="INTERESTED",
        es_deadline=datetime(2026, 12, 20, 15, 30, tzinfo=TIMEZONE),
        occurred_on=datetime(2026, 12, 15, 16, 30, tzinfo=UTC),
    )

    assert application.es_deadline == "2026-12-20"
    events = store.list_status_events(application.id)
    assert events[0].occurred_on == "2026-12-16"

    updated, event = store.change_status(
        application.id,
        "APPLIED",
        occurred_on=datetime(2026, 12, 17, 0, 30, tzinfo=TIMEZONE),
    )
    assert updated.applied_on == "2026-12-17"
    assert event.occurred_on == "2026-12-17"

    deadlines = store.deadlines(today="2026-12-15")
    assert deadlines[0]["date"] == "2026-12-20"
    assert deadlines[0]["days_left"] == 5

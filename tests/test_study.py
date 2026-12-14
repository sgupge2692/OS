import sqlite3

import pytest

from core.study import StudyError, StudyStore


@pytest.fixture
def store(tmp_path):
    return StudyStore(tmp_path / "study.db")


def test_add_and_list_session(store):
    session = store.add_session(
        studied_on="2026-12-14",
        course="operating_system",
        minutes=45,
        material="教科書",
        start_page=10,
        end_page=19,
        notes="プロセス",
    )

    assert session.minutes == 45
    assert session.start_page == 10
    assert store.get_session(session.id) == session
    assert [s.id for s in store.list_sessions()] == [session.id]


def test_duplicate_session_is_rejected(store):
    kwargs = {
        "studied_on": "2026-12-14",
        "course": "os",
        "minutes": 30,
        "start_page": 1,
        "end_page": 5,
    }
    store.add_session(**kwargs)

    with pytest.raises(StudyError, match="同じ学習記録"):
        store.add_session(**kwargs)

    store.add_session(**{**kwargs, "notes": "別メモ"})


def test_session_validation(store):
    with pytest.raises(StudyError, match="minutes"):
        store.add_session(studied_on="2026-12-14", course="os", minutes=0)
    with pytest.raises(StudyError, match="end_page"):
        store.add_session(
            studied_on="2026-12-14", course="os", minutes=10, start_page=10, end_page=5
        )
    with pytest.raises(StudyError, match="YYYY-MM-DD"):
        store.add_session(studied_on="2026/12/14", course="os", minutes=10)
    with pytest.raises(StudyError, match="course"):
        store.add_session(studied_on="2026-12-14", course=" ", minutes=10)


def test_summary_and_filters(store):
    store.add_session(
        studied_on="2026-12-10", course="os", minutes=30, start_page=10, end_page=19
    )
    store.add_session(
        studied_on="2026-12-14", course="os", minutes=60, start_page=20, end_page=20
    )
    store.add_session(studied_on="2026-12-14", course="db", minutes=20)

    summary = store.summary(course="os")

    assert summary["sessions"] == 2
    assert summary["minutes"] == 90
    assert summary["pages"] == 11
    assert summary["by_course"][0]["course"] == "os"
    assert len(store.list_sessions(course="os", since="2026-12-14")) == 1
    assert len(store.list_sessions(limit=1)) == 1


def test_task_lifecycle_and_carryover(store):
    overdue = store.add_task(course="os", title="p98-100", due_on="2026-12-10")
    overdue_two = store.add_task(course="os", title="p90-97", due_on="2026-12-11")
    future = store.add_task(course="os", title="p101-110", due_on="2026-12-20")
    no_due = store.add_task(course="os", title="復習")

    done = store.complete_task(overdue.id)
    assert done.status == "done"

    carried = store.carryover_tasks(today="2026-12-14", course="os")

    assert carried == 1
    tasks = {task.id: task for task in store.list_tasks()}
    assert tasks[overdue.id].status == "done"
    assert tasks[overdue.id].due_on == "2026-12-10"
    assert tasks[overdue_two.id].due_on == "2026-12-14"
    assert tasks[future.id].due_on == "2026-12-20"
    assert tasks[no_due.id].due_on is None


def test_complete_task_validation(store):
    with pytest.raises(StudyError, match="見つかりません"):
        store.complete_task("missing")

    task = store.add_task(course="os", title="x")
    assert store.complete_task(task.id).status == "done"
    assert store.complete_task(task.id).status == "done"


def test_task_filters_and_validation(store):
    store.add_task(course="os", title="a", due_on="2026-12-14")
    store.add_task(course="db", title="b")
    with pytest.raises(StudyError, match="status"):
        store.list_tasks(status="nope")
    assert len(store.list_tasks(course="os")) == 1
    assert len(store.list_tasks(status="open")) == 2


def test_exam_registration_and_upcoming(store):
    past = store.add_exam(course="os", exam_on="2026-12-01", title="中間")
    upcoming = store.add_exam(
        course="os",
        exam_on="2026-12-20",
        title="期末",
        exam_range="第1回〜第10回",
        location="A101",
    )

    assert store.get_exam(upcoming.id) == upcoming
    assert [e.id for e in store.list_exams(upcoming_only=True, today="2026-12-14")] == [
        upcoming.id
    ]
    assert len(store.list_exams()) == 2
    assert past.id != upcoming.id


def test_schema_version_and_reopen(tmp_path):
    path = tmp_path / "study.db"
    store = StudyStore(path)
    store.add_session(studied_on="2026-12-14", course="os", minutes=10)

    reopened = StudyStore(path)

    assert reopened.summary()["sessions"] == 1
    con = sqlite3.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 2
    con.close()


def test_connections_are_closed(tmp_path, monkeypatch):
    opened = []
    original = StudyStore._connect

    def track(self):
        conn = original(self)
        opened.append(conn)
        return conn

    monkeypatch.setattr(StudyStore, "_connect", track)
    store = StudyStore(tmp_path / "study.db")
    store.add_session(studied_on="2026-12-14", course="os", minutes=10)
    store.summary()

    assert len(opened) >= 4
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")


def test_v1_schema_migrates_to_v2(tmp_path):
    path = tmp_path / "study.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            course TEXT NOT NULL,
            title TEXT NOT NULL,
            due_on TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT
        );
        PRAGMA user_version = 1;
        """
    )
    con.close()

    store = StudyStore(path)

    con = sqlite3.connect(path)
    columns = {row[1] for row in con.execute("PRAGMA table_info(tasks)")}
    version = con.execute("PRAGMA user_version").fetchone()[0]
    con.close()
    assert {"plan_id", "plan_date"} <= columns
    assert version == 2
    assert store.list_plans() == []


def test_plan_persistence_and_history(store):
    payload = {
        "days": [
            {
                "date": "2026-12-14",
                "kind": "study",
                "start_page": 1,
                "end_page": 10,
                "pages": 10,
                "estimated_minutes": 30,
            }
        ],
        "study_days": 1,
        "review_days": 0,
        "shortfall_pages": 0,
    }
    plan = store.add_plan(
        course="os",
        material="教科書",
        start_page=1,
        end_page=10,
        exam_on="2026-12-20",
        daily_minutes=60,
        difficulty="normal",
        rest_weekdays="6,7",
        plan=payload,
    )

    assert store.get_plan(plan.id) == plan
    assert store.find_active_plan(course="os", material="教科書").id == plan.id
    assert store.list_plans(active_only=True)[0].id == plan.id
    assert plan.to_dict()["days"][0]["start_page"] == 1

    replacement = store.add_plan(
        course="os",
        material="教科書",
        start_page=1,
        end_page=10,
        exam_on="2026-12-20",
        daily_minutes=90,
        difficulty="hard",
        plan={**payload, "daily_minutes": 90},
        revision=2,
        parent_id=plan.id,
    )
    store.set_plan_status(plan.id, "superseded")

    assert store.get_plan(plan.id).status == "superseded"
    assert replacement.revision == 2
    assert replacement.parent_id == plan.id
    assert [p.id for p in store.list_plans()] == [replacement.id, plan.id]

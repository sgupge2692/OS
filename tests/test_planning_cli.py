import json

from core.config import Settings
from core.skill import SkillContext
from core.study import StudyStore
from ryotaos.cli import main
from skills.registry import build_registry

TODAY = "2026-12-14"


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def seed(tmp_path):
    store = StudyStore(tmp_path / "data" / "study.db")
    store.add_plan(
        course="os",
        material="教科書",
        start_page=1,
        end_page=10,
        exam_on="2026-12-20",
        daily_minutes=60,
        difficulty="normal",
        plan={
            "days": [
                {
                    "date": TODAY,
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
            ],
            "study_days": 2,
            "review_days": 0,
            "shortfall_pages": 0,
        },
    )
    store.add_task(
        course="os",
        title="期限切れ",
        due_on="2026-12-10",
        priority="high",
        estimated_minutes=30,
    )
    store.add_task(course="db", title="今日", due_on=TODAY, estimated_minutes=30)
    store.add_exam(course="os", exam_on="2026-12-20", title="期末")
    store.set_capacity(date=TODAY, available_minutes=60)
    return store


def test_planning_today_and_week_json(tmp_path, capsys):
    seed(tmp_path)
    cfg = settings(tmp_path)

    rc = main(["planning", "today", "--date", TODAY, "--json"], settings=cfg)

    assert rc == 0
    result = json.loads(capsys.readouterr().out)
    assert result["today"] == TODAY
    assert result["days"][0]["available_minutes"] == 60
    assert result["days"][0]["planned_minutes"] == 45
    assert result["unscheduled"][0]["title"] == "今日"
    assert result["exams"][0]["days_left"] == 6
    assert any("未配置" in warning for warning in result["warnings"])
    assert not (tmp_path / "data" / "jobs.db").exists()

    rc = main(
        ["planning", "week", "--start", TODAY, "--today", TODAY, "--days", "3", "--json"],
        settings=cfg,
    )
    assert rc == 0
    week = json.loads(capsys.readouterr().out)
    assert week["range"] == {"from": TODAY, "to": "2026-12-16", "days": 3}
    assert len(week["days"]) == 3


def test_planning_capacity_and_task_json(tmp_path, capsys):
    cfg = settings(tmp_path)

    rc = main(
        [
            "planning",
            "capacity",
            "set",
            "2026-12-15",
            "--minutes",
            "120",
            "--note",
            "図書館",
            "--json",
        ],
        settings=cfg,
    )
    assert rc == 0
    capacity = json.loads(capsys.readouterr().out)
    assert capacity["available_minutes"] == 120
    assert capacity["note"] == "図書館"

    rc = main(
        ["planning", "capacity", "list", "--from", "2026-12-15", "--json"],
        settings=cfg,
    )
    assert rc == 0
    assert len(json.loads(capsys.readouterr().out)) == 1

    rc = main(
        [
            "planning",
            "task",
            "add",
            "os",
            "p98-100",
            "--due",
            TODAY,
            "--minutes",
            "30",
            "--priority",
            "high",
            "--json",
        ],
        settings=cfg,
    )
    assert rc == 0
    task = json.loads(capsys.readouterr().out)
    assert task["due_on"] == TODAY
    assert task["priority"] == "high"
    assert task["estimated_minutes"] == 30


def test_planning_carry_and_reviews(tmp_path, capsys):
    store = seed(tmp_path)
    cfg = settings(tmp_path)

    rc = main(
        ["planning", "carry", "--date", TODAY, "--days", "3", "--minutes", "120", "--json"],
        settings=cfg,
    )
    assert rc == 0
    carried = json.loads(capsys.readouterr().out)
    assert carried["moved"][0]["to_due"] == "2026-12-15"
    assert store.list_task_moves()

    rc = main(["planning", "review", "daily", "--date", TODAY, "--no-save", "--json"], settings=cfg)
    assert rc == 0
    daily = json.loads(capsys.readouterr().out)
    assert daily["date"] == TODAY
    assert "review_id" not in daily
    assert daily["analytics"]["totals"]["sessions"] == 0

    rc = main(["planning", "review", "daily", "--date", TODAY, "--json"], settings=cfg)
    assert rc == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["review_id"]

    rc = main(["planning", "review", "list", "--kind", "daily", "--json"], settings=cfg)
    assert rc == 0
    reviews = json.loads(capsys.readouterr().out)["reviews"]
    assert reviews[0]["id"] == saved["review_id"]

    rc = main(
        ["planning", "review", "weekly", "--week-start", TODAY, "--date", TODAY, "--no-save", "--json"],
        settings=cfg,
    )
    assert rc == 0
    weekly = json.loads(capsys.readouterr().out)
    assert weekly["week_start"] == TODAY
    assert weekly["week_end"] == "2026-12-20"


def test_planning_validation(tmp_path, capsys):
    cfg = settings(tmp_path)

    rc = main(["planning", "today", "--date", TODAY, "--minutes", "-1"], settings=cfg)
    assert rc == 2
    assert "default_minutes" in capsys.readouterr().err

    rc = main(["planning", "week", "--days", "0"], settings=cfg)
    assert rc == 2
    assert "1-31" in capsys.readouterr().err

    rc = main(
        ["planning", "review", "weekly", "--week-start", "2026-12-21", "--date", TODAY],
        settings=cfg,
    )
    assert rc == 2
    assert "未来" in capsys.readouterr().err


def test_planning_skill_registered_and_runs(tmp_path):
    seed(tmp_path)
    cfg = settings(tmp_path)
    registry = build_registry()

    assert "university.planning" in registry
    result = registry.run(
        "university.planning",
        {"action": "today", "today": TODAY},
        context=SkillContext(settings=cfg),
    )
    assert result.status == "ok"
    assert result.outputs["today"] == TODAY
    assert result.outputs["days"][0]["planned_minutes"] == 45

    added = registry.run(
        "university.planning",
        {
            "action": "add_task",
            "course": "os",
            "title": "p101-110",
            "due_on": "2026-12-16",
            "priority": "high",
            "estimated_minutes": 20,
        },
        context=SkillContext(settings=cfg),
    )
    assert added.outputs["task"]["priority"] == "high"

    weekly = registry.run(
        "university.planning",
        {"action": "review_daily", "today": TODAY, "save": False},
        context=SkillContext(settings=cfg),
    )
    assert weekly.outputs["date"] == TODAY
    assert "review_id" not in weekly.outputs


def test_planning_skill_replan_delegates_to_study_planner(tmp_path):
    store = seed(tmp_path)
    cfg = settings(tmp_path)
    plan = store.find_active_plan(course="os")

    result = build_registry().run(
        "university.planning",
        {
            "action": "replan",
            "plan_id": plan.id,
            "current_page": 5,
            "today": TODAY,
        },
        context=SkillContext(settings=cfg),
    )

    assert result.status == "ok"
    assert result.outputs["previous_plan_id"] == plan.id
    assert result.outputs["plan"]["revision"] == 2
    assert result.outputs["plan"]["status"] == "active"

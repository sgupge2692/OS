import json
from datetime import date

from core.config import Settings
from core.skill import SkillContext
from core.study import StudyStore
from ryotaos.cli import main
from skills.registry import build_registry


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_study_log_and_status_json(tmp_path, capsys):
    cfg = settings(tmp_path)

    rc = main(
        [
            "study",
            "log",
            "operating_system",
            "--date",
            "2026-12-14",
            "--minutes",
            "45",
            "--start-page",
            "98",
            "--end-page",
            "100",
            "--json",
        ],
        settings=cfg,
    )

    assert rc == 0
    session = json.loads(capsys.readouterr().out)
    assert session["minutes"] == 45
    assert session["start_page"] == 98
    assert (tmp_path / "data" / "study.db").exists()
    assert not (tmp_path / "data" / "jobs.db").exists()

    rc = main(["study", "status", "--json"], settings=cfg)
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["sessions"] == 1
    assert summary["minutes"] == 45
    assert summary["pages"] == 3


def test_study_task_lifecycle_json(tmp_path, capsys):
    cfg = settings(tmp_path)

    rc = main(
        ["study", "task", "add", "os", "p98-100", "--due", "2026-12-10", "--json"],
        settings=cfg,
    )
    assert rc == 0
    task = json.loads(capsys.readouterr().out)
    assert task["status"] == "open"

    rc = main(["study", "task", "carry", "--date", "2026-12-14", "--json"], settings=cfg)
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["carried"] == 1

    rc = main(["study", "task", "done", task["id"], "--json"], settings=cfg)
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["status"] == "done"

    rc = main(["study", "task", "list", "--json"], settings=cfg)
    assert rc == 0
    tasks = json.loads(capsys.readouterr().out)
    assert len(tasks) == 1
    assert tasks[0]["due_on"] == "2026-12-14"


def test_study_exam_json(tmp_path, capsys, monkeypatch):
    cfg = settings(tmp_path)
    monkeypatch.setattr("core.study._today", lambda: date(2026, 12, 20))

    rc = main(
        [
            "study",
            "exam",
            "add",
            "os",
            "--date",
            "2026-12-20",
            "--title",
            "期末",
            "--range",
            "第1回〜第10回",
            "--json",
        ],
        settings=cfg,
    )
    assert rc == 0
    exam = json.loads(capsys.readouterr().out)
    assert exam["exam_range"] == "第1回〜第10回"

    rc = main(["study", "exam", "list", "--upcoming", "--json"], settings=cfg)
    assert rc == 0
    exams = json.loads(capsys.readouterr().out)
    assert len(exams) == 1
    assert exams[0]["id"] == exam["id"]


def test_study_invalid_date_is_reported(tmp_path, capsys):
    cfg = settings(tmp_path)

    rc = main(
        ["study", "log", "os", "--date", "2026/12/14", "--minutes", "10"],
        settings=cfg,
    )

    assert rc == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


def test_study_skill_is_registered_and_runs(tmp_path):
    registry = build_registry()
    settings_obj = settings(tmp_path)

    assert "university.study" in registry
    result = registry.run(
        "university.study",
        {
            "action": "log",
            "studied_on": "2026-12-14",
            "course": "os",
            "minutes": 20,
            "start_page": 1,
            "end_page": 2,
        },
        context=SkillContext(settings=settings_obj),
    )

    assert result.status == "ok"
    assert result.outputs["minutes"] == 20
    assert (tmp_path / "data" / "study.db").exists()


def test_study_plan_cli_create_today_and_replan(tmp_path, capsys):
    cfg = settings(tmp_path)

    rc = main(
        [
            "study",
            "plan",
            "create",
            "os",
            "--material",
            "教科書",
            "--start-page",
            "1",
            "--end-page",
            "20",
            "--exam",
            "2026-12-21",
            "--from",
            "2026-12-14",
            "--today",
            "2026-12-14",
            "--json",
        ],
        settings=cfg,
    )
    assert rc == 0
    created = json.loads(capsys.readouterr().out)
    plan = created["plan"]
    task = created["task"]
    assert plan["revision"] == 1
    assert task["due_on"] == "2026-12-14"

    rc = main(
        [
            "study",
            "plan",
            "today",
            "--plan-id",
            plan["id"],
            "--date",
            "2026-12-14",
            "--json",
        ],
        settings=cfg,
    )
    assert rc == 0
    today = json.loads(capsys.readouterr().out)
    assert today["task"]["id"] == task["id"]

    rc = main(
        [
            "study",
            "plan",
            "replan",
            "--plan-id",
            plan["id"],
            "--from",
            "2026-12-15",
            "--today",
            "2026-12-15",
            "--current-page",
            "4",
            "--json",
        ],
        settings=cfg,
    )
    assert rc == 0
    replanned = json.loads(capsys.readouterr().out)
    assert replanned["plan"]["revision"] == 2
    assert replanned["plan"]["parent_id"] == plan["id"]
    assert replanned["cancelled_tasks"] == 1
    assert replanned["task"]["due_on"] == "2026-12-15"

    rc = main(["study", "plan", "list", "--json"], settings=cfg)
    assert rc == 0
    plans = json.loads(capsys.readouterr().out)["plans"]
    assert [item["revision"] for item in plans] == [2, 1]

    rc = main(["study", "plan", "show", "--plan-id", plan["id"], "--json"], settings=cfg)
    assert rc == 0
    shown = json.loads(capsys.readouterr().out)["plan"]
    assert shown["status"] == "superseded"
    assert shown["days"] == plan["days"]


def test_study_plan_cli_rest_day_and_shortfall(tmp_path, capsys):
    cfg = settings(tmp_path)

    rc = main(
        [
            "study",
            "plan",
            "create",
            "os",
            "--start-page",
            "1",
            "--end-page",
            "100",
            "--exam",
            "2026-12-16",
            "--from",
            "2026-12-14",
            "--rest-days",
            "1",
            "--today",
            "2026-12-14",
            "--json",
        ],
        settings=cfg,
    )

    assert rc == 0
    result = json.loads(capsys.readouterr().out)
    assert result["plan"]["shortfall_pages"] == 80
    assert result["task"] is None
    assert result["warnings"]


def test_study_plan_cli_reports_duplicate(tmp_path, capsys):
    cfg = settings(tmp_path)
    args = [
        "study",
        "plan",
        "create",
        "os",
        "--start-page",
        "1",
        "--end-page",
        "10",
        "--exam",
        "2026-12-21",
        "--from",
        "2026-12-14",
    ]
    assert main(args, settings=cfg) == 0
    capsys.readouterr()

    assert main(args, settings=cfg) == 2
    assert "replan" in capsys.readouterr().err


def test_study_analytics_json_and_human(tmp_path, capsys):
    cfg = settings(tmp_path)
    store = StudyStore(cfg.data_root / "study.db")
    store.add_session(
        studied_on="2026-12-14",
        course="os",
        minutes=30,
        start_page=1,
        end_page=10,
    )
    store.add_task(course="os", title="期限切れ", due_on="2026-12-10")
    store.add_exam(course="os", exam_on="2026-12-20", title="期末")

    rc = main(
        ["study", "analytics", "--days", "7", "--today", "2026-12-14", "--json"],
        settings=cfg,
    )

    assert rc == 0
    result = json.loads(capsys.readouterr().out)
    assert result["totals"]["sessions"] == 1
    assert result["totals"]["pages"] == 10
    assert len(result["tasks"]["overdue"]) == 1
    assert result["exams"][0]["days_left"] == 6

    rc = main(
        ["study", "analytics", "--days", "7", "--today", "2026-12-14"],
        settings=cfg,
    )
    assert rc == 0
    output = capsys.readouterr().out
    assert "学習分析" in output
    assert "合計:" in output
    assert "タスク:" in output
    assert "推奨:" in output


def test_study_analytics_validation(tmp_path, capsys):
    cfg = settings(tmp_path)

    rc = main(["study", "analytics", "--days", "0", "--today", "2026-12-14"], settings=cfg)

    assert rc == 2
    assert "1-3650" in capsys.readouterr().err

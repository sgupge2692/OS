import json

from core.config import Settings
from core.skill import SkillContext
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


def test_study_exam_json(tmp_path, capsys):
    cfg = settings(tmp_path)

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

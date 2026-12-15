import json

from core.config import Settings
from core.skill import SkillContext
from ryotaos.cli import main
from skills.registry import build_registry

TODAY = "2026-12-15"


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_career_cli_end_to_end(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            [
                "career",
                "company",
                "add",
                "テスト株式会社",
                "--industry",
                "IT",
                "--location",
                "東京",
                "--notes",
                "企業研究メモ",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    company = json.loads(capsys.readouterr().out)
    assert company["name"] == "テスト株式会社"

    assert (
        main(
            ["career", "company", "list", "--query", "IT", "--json"],
            settings=cfg,
        )
        == 0
    )
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert (
        main(
            [
                "career",
                "company",
                "edit",
                "テスト株式会社",
                "--location",
                "大阪",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["location"] == "大阪"

    assert (
        main(
            [
                "career",
                "applications",
                "add",
                "テスト株式会社",
                "エンジニア",
                "--status",
                "APPLIED",
                "--source",
                "リクナビ",
                "--date",
                "2026-12-14",
                "--es-deadline",
                "2026-12-20",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    application = json.loads(capsys.readouterr().out)
    application_id = application["id"]
    assert application["applied_on"] == "2026-12-14"

    assert (
        main(
            ["career", "applications", "history", application_id, "--json"],
            settings=cfg,
        )
        == 0
    )
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert (
        main(
            [
                "career",
                "applications",
                "status",
                application_id,
                "INTERVIEW",
                "--date",
                "2026-12-15",
                "--note",
                "一次面接へ",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    changed = json.loads(capsys.readouterr().out)
    assert changed["application"]["status"] == "INTERVIEW"
    assert changed["event"]["note"] == "一次面接へ"

    assert (
        main(
            ["career", "applications", "show", application_id, "--json"],
            settings=cfg,
        )
        == 0
    )
    detail = json.loads(capsys.readouterr().out)
    assert len(detail["status_events"]) == 2

    assert (
        main(
            [
                "career",
                "interview",
                "add",
                application_id,
                "--scheduled",
                "2026-12-20 14:00",
                "--round",
                "1次",
                "--format",
                "オンライン",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    interview = json.loads(capsys.readouterr().out)
    interview_id = interview["id"]
    assert interview["scheduled_at"] == "2026-12-20T14:00+09:00"

    assert (
        main(
            [
                "career",
                "interview",
                "list",
                "--upcoming",
                "--today",
                TODAY,
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert (
        main(
            [
                "career",
                "question",
                "add",
                application_id,
                "志望動機は？",
                "--kind",
                "reverse",
                "--interview",
                interview_id,
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    question = json.loads(capsys.readouterr().out)
    assert question["status"] == "open"
    question_id = question["id"]

    assert (
        main(
            ["career", "question", "list", "--kind", "reverse", "--json"],
            settings=cfg,
        )
        == 0
    )
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert (
        main(
            [
                "career",
                "question",
                "answer",
                question_id,
                "--answer",
                "評価制度を確認したい",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "answered"

    assert (
        main(
            [
                "career",
                "task",
                "add",
                "ESを添削する",
                "--application",
                application_id,
                "--due",
                "2026-12-18",
                "--priority",
                "high",
                "--minutes",
                "60",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    task = json.loads(capsys.readouterr().out)
    assert task["estimated_minutes"] == 60
    task_id = task["id"]

    assert main(["career", "task", "list", "--json"], settings=cfg) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert main(["career", "task", "done", task_id, "--json"], settings=cfg) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "done"

    assert (
        main(
            ["career", "deadlines", "--today", TODAY, "--json"],
            settings=cfg,
        )
        == 0
    )
    deadlines = json.loads(capsys.readouterr().out)
    assert {item["kind"] for item in deadlines} == {"es_deadline", "interview"}

    assert (
        main(
            ["career", "summary", "--today", TODAY, "--json"],
            settings=cfg,
        )
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["applications"]["total"] == 1
    assert summary["applications"]["by_status"]["INTERVIEW"] == 1
    assert summary["interviews"]["upcoming_7d"] == 1

    assert (tmp_path / "data" / "career.db").exists()
    assert not (tmp_path / "data" / "jobs.db").exists()
    assert not (tmp_path / "data" / "study.db").exists()
    assert not (tmp_path / "data" / "fitness.db").exists()


def test_career_cli_human_output(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert main(["career", "company", "add", "A社"], settings=cfg) == 0
    assert "企業登録" in capsys.readouterr().out

    assert (
        main(
            [
                "career",
                "applications",
                "add",
                "A社",
                "エンジニア",
                "--status",
                "APPLIED",
                "--date",
                TODAY,
                "--es-deadline",
                "2026-12-20",
            ],
            settings=cfg,
        )
        == 0
    )
    assert "応募登録" in capsys.readouterr().out

    assert main(["career", "company", "show", "A社"], settings=cfg) == 0
    assert "応募:" in capsys.readouterr().out

    assert main(["career", "applications", "list"], settings=cfg) == 0
    assert "エンジニア" in capsys.readouterr().out

    assert main(["career", "deadlines", "--today", TODAY], settings=cfg) == 0
    assert "ES提出期限" in capsys.readouterr().out

    assert main(["career", "summary", "--today", TODAY], settings=cfg) == 0
    output = capsys.readouterr().out
    assert "応募: 1" in output
    assert "推奨:" in output


def test_career_cli_validation_errors(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            ["career", "applications", "add", "未知", "エンジニア"],
            settings=cfg,
        )
        == 2
    )
    assert "企業が見つかりません" in capsys.readouterr().err

    assert main(["career", "company", "add", "A社"], settings=cfg) == 0
    capsys.readouterr()

    assert main(["career", "company", "add", "A社"], settings=cfg) == 2
    assert "同じ企業" in capsys.readouterr().err

    assert (
        main(
            [
                "career",
                "applications",
                "add",
                "A社",
                "エンジニア",
                "--es-deadline",
                "2026/12/20",
            ],
            settings=cfg,
        )
        == 2
    )
    assert "YYYY-MM-DD" in capsys.readouterr().err

    assert main(["career", "applications", "status", "未知", "OFFER"], settings=cfg) == 2
    assert "応募が見つかりません" in capsys.readouterr().err

    assert main(["career", "summary", "--days", "0"], settings=cfg) == 2
    assert "days" in capsys.readouterr().err


def test_career_skills_registered_and_run(tmp_path):
    cfg = settings(tmp_path)
    registry = build_registry()

    assert "career.applications" in registry
    assert "career.interviews" in registry
    assert "career.analytics" in registry

    company = registry.run(
        "career.applications",
        {"action": "company_add", "name": "A社", "industry": "IT"},
        context=SkillContext(settings=cfg),
    )
    assert company.outputs["name"] == "A社"

    application = registry.run(
        "career.applications",
        {
            "action": "application_add",
            "company": "A社",
            "role": "エンジニア",
            "status": "APPLIED",
            "es_deadline": "2026-12-20",
            "occurred_on": TODAY,
        },
        context=SkillContext(settings=cfg),
    )
    application_id = application.outputs["id"]

    changed = registry.run(
        "career.applications",
        {
            "action": "application_status",
            "application": application_id,
            "status": "INTERVIEW",
            "occurred_on": TODAY,
            "note": "一次面接",
        },
        context=SkillContext(settings=cfg),
    )
    assert changed.outputs["application"]["status"] == "INTERVIEW"

    history = registry.run(
        "career.applications",
        {"action": "application_history", "application": application_id},
        context=SkillContext(settings=cfg),
    )
    assert len(history.outputs["status_events"]) == 2

    listed = registry.run(
        "career.applications",
        {"action": "application_list", "status": "INTERVIEW"},
        context=SkillContext(settings=cfg),
    )
    assert len(listed.outputs["applications"]) == 1

    interview = registry.run(
        "career.interviews",
        {
            "action": "interview_add",
            "application": application_id,
            "scheduled_at": "2026-12-20 14:00",
            "round": "1次",
        },
        context=SkillContext(settings=cfg),
    )
    assert interview.outputs["scheduled_at"] == "2026-12-20T14:00+09:00"
    interview_id = interview.outputs["id"]

    question = registry.run(
        "career.interviews",
        {
            "action": "question_add",
            "application": application_id,
            "question": "評価制度は？",
            "kind": "reverse",
            "interview": interview_id,
        },
        context=SkillContext(settings=cfg),
    )
    assert question.outputs["status"] == "open"

    answered = registry.run(
        "career.interviews",
        {
            "action": "question_answer",
            "question": question.outputs["id"],
            "answer": "成果主義",
        },
        context=SkillContext(settings=cfg),
    )
    assert answered.outputs["status"] == "answered"

    task = registry.run(
        "career.applications",
        {
            "action": "task_add",
            "title": "ES添削",
            "application": application_id,
            "due_on": "2026-12-18",
            "priority": "high",
        },
        context=SkillContext(settings=cfg),
    )
    assert task.outputs["priority"] == "high"

    deadlines = registry.run(
        "career.analytics",
        {"action": "deadlines", "days": 14, "today": TODAY},
        context=SkillContext(settings=cfg),
    )
    assert deadlines.outputs["deadlines"]

    summary = registry.run(
        "career.analytics",
        {"action": "summary", "days": 30, "today": TODAY},
        context=SkillContext(settings=cfg),
    )
    assert summary.outputs["applications"]["total"] == 1
    assert summary.outputs["warnings"]

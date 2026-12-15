import json

from core.config import Settings
from core.fitness import FitnessStore
from core.skill import SkillContext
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


def test_fitness_cli_records_and_reports(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            [
                "fitness",
                "exercise",
                "add",
                "ベンチプレス",
                "--muscle-group",
                "chest",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    exercise = json.loads(capsys.readouterr().out)
    assert exercise["name"] == "ベンチプレス"

    assert (
        main(
            [
                "fitness",
                "log",
                "ベンチプレス",
                "--date",
                TODAY,
                "--weight",
                "60",
                "--reps",
                "8",
                "--rpe",
                "8",
                "--kind",
                "push",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    workout_set = json.loads(capsys.readouterr().out)
    assert workout_set["set_index"] == 1
    assert workout_set["exercise"] == "ベンチプレス"
    assert workout_set["weight_kg"] == 60

    assert (
        main(
            ["fitness", "sets", "--exercise", "ベンチプレス", "--json"],
            settings=cfg,
        )
        == 0
    )
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert (
        main(
            [
                "fitness",
                "body",
                "log",
                "--date",
                TODAY,
                "--weight",
                "70.5",
                "--fat",
                "18",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    body = json.loads(capsys.readouterr().out)
    assert body["weight_kg"] == 70.5
    assert body["body_fat_pct"] == 18

    assert main(["fitness", "body", "list", "--json"], settings=cfg) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert (
        main(
            [
                "fitness",
                "wellness",
                "log",
                "--date",
                TODAY,
                "--sleep",
                "7",
                "--fatigue",
                "6",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    wellness = json.loads(capsys.readouterr().out)
    assert wellness["sleep_hours"] == 7
    assert wellness["fatigue"] == 6

    assert (
        main(
            ["fitness", "status", "--days", "7", "--today", TODAY, "--json"],
            settings=cfg,
        )
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["working_sets"] == 1
    assert summary["reps"] == 8
    assert summary["volume_kg"] == 480.0
    assert summary["body"]["weight_kg"] == 70.5

    assert (
        main(
            ["fitness", "suggest", "ベンチプレス", "--json"],
            settings=cfg,
        )
        == 0
    )
    suggest = json.loads(capsys.readouterr().out)
    assert suggest["suggestion"]["weight_kg"] == 62.5

    assert (tmp_path / "data" / "fitness.db").exists()
    assert not (tmp_path / "data" / "jobs.db").exists()
    assert not (tmp_path / "data" / "study.db").exists()


def test_fitness_cli_human_output(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert main(["fitness", "exercise", "add", "スクワット"], settings=cfg) == 0
    assert "種目追加" in capsys.readouterr().out

    assert (
        main(
            [
                "fitness",
                "log",
                "スクワット",
                "--date",
                TODAY,
                "--weight",
                "100",
                "--reps",
                "5",
            ],
            settings=cfg,
        )
        == 0
    )
    assert "set1" in capsys.readouterr().out

    assert main(["fitness", "sets"], settings=cfg) == 0
    assert "スクワット" in capsys.readouterr().out

    assert main(["fitness", "status", "--today", TODAY], settings=cfg) == 0
    output = capsys.readouterr().out
    assert "トレーニング: 1 セッション" in output
    assert "ボリューム: 500kg" in output

    assert main(["fitness", "suggest", "スクワット"], settings=cfg) == 0
    assert "目安:" in capsys.readouterr().out


def test_fitness_cli_validation_errors(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert main(["fitness", "log", "未知", "--reps", "8"], settings=cfg) == 2
    assert "種目が見つかりません" in capsys.readouterr().err

    assert main(["fitness", "exercise", "add", " "], settings=cfg) == 2
    assert "name" in capsys.readouterr().err

    assert main(["fitness", "body", "log"], settings=cfg) == 2
    assert "どちらか" in capsys.readouterr().err

    assert main(["fitness", "status", "--days", "0"], settings=cfg) == 2
    assert "days" in capsys.readouterr().err


def test_fitness_skill_registered_and_runs(tmp_path):
    cfg = settings(tmp_path)
    registry = build_registry()

    assert "health.fitness" in registry

    exercise = registry.run(
        "health.fitness",
        {"action": "exercise_add", "name": "ベンチプレス", "muscle_group": "chest"},
        context=SkillContext(settings=cfg),
    )
    assert exercise.status == "ok"
    assert exercise.outputs["name"] == "ベンチプレス"

    logged = registry.run(
        "health.fitness",
        {
            "action": "log",
            "exercise": "ベンチプレス",
            "performed_on": TODAY,
            "weight_kg": 60,
            "reps": 8,
            "rpe": 8,
        },
        context=SkillContext(settings=cfg),
    )
    assert logged.outputs["set_index"] == 1

    summary = registry.run(
        "health.fitness",
        {"action": "status", "days": 7, "today": TODAY},
        context=SkillContext(settings=cfg),
    )
    assert summary.outputs["working_sets"] == 1
    assert summary.outputs["reps"] == 8

    suggestion = registry.run(
        "health.fitness",
        {"action": "suggest", "exercise": "ベンチプレス"},
        context=SkillContext(settings=cfg),
    )
    assert suggestion.outputs["suggestion"]["weight_kg"] == 62.5

    body = registry.run(
        "health.fitness",
        {
            "action": "body_log",
            "measured_on": TODAY,
            "weight_kg": 70,
            "body_fat_pct": 18,
        },
        context=SkillContext(settings=cfg),
    )
    assert body.outputs["weight_kg"] == 70

    wellness = registry.run(
        "health.fitness",
        {
            "action": "wellness_log",
            "logged_on": TODAY,
            "sleep_hours": 7,
            "fatigue": 5,
        },
        context=SkillContext(settings=cfg),
    )
    assert wellness.outputs["fatigue"] == 5

    listed = registry.run(
        "health.fitness",
        {"action": "exercise_list"},
        context=SkillContext(settings=cfg),
    )
    assert listed.outputs["exercises"][0]["name"] == "ベンチプレス"


def test_fitness_cli_analytics_and_missing_db(tmp_path, capsys):
    cfg = settings(tmp_path)
    assert main(["fitness", "analytics", "--days", "14", "--today", TODAY], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "フィットネス記録がありません" in out
    assert not (cfg.data_root / "fitness.db").exists()

    store = FitnessStore(cfg.data_root / "fitness.db")
    store.add_exercise(name="ベンチプレス", muscle_group="chest")
    store.log_set(
        exercise="ベンチプレス",
        performed_on=TODAY,
        weight_kg=60,
        reps=8,
        kind="push",
    )
    assert (
        main(
            ["fitness", "analytics", "--days", "7", "--today", TODAY, "--json"],
            settings=cfg,
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["available"] is True
    assert report["totals"]["volume_kg"] == 480.0
    assert report["by_exercise"][0]["exercise"] == "ベンチプレス"

    assert main(["fitness", "analytics", "--days", "7", "--today", TODAY], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "セッション: 1" in out
    assert "ベンチプレス" in out
    assert "推定1RMの最高記録" in out

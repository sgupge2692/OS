from __future__ import annotations

import json

from core.config import Settings
from ryotaos.cli import main


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_focus_goal_and_consent_cli(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            [
                "focus",
                "goal",
                "set",
                "--daily-minutes",
                "60",
                "--weekly-minutes",
                "300",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    goal = json.loads(capsys.readouterr().out)
    assert goal["daily_minutes"] == 60

    assert main(["focus", "goal", "show", "--json"], settings=cfg) == 0
    assert json.loads(capsys.readouterr().out)["weekly_minutes"] == 300

    assert main(["focus", "consent", "status", "--json"], settings=cfg) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False

    assert main(["focus", "consent", "enable"], settings=cfg) == 2
    assert "確認" in capsys.readouterr().err

    assert main(["focus", "consent", "enable", "--confirm", "--json"], settings=cfg) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is True


def test_focus_app_log_requires_consent_cli(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            [
                "focus",
                "app",
                "log",
                "YouTube",
                "--minutes",
                "20",
                "--date",
                "2026-12-16",
                "--category",
                "entertainment",
            ],
            settings=cfg,
        )
        == 2
    )
    assert "同意" in capsys.readouterr().err
    assert (tmp_path / "data" / "focus.db").exists()
    assert not (tmp_path / "data" / "jobs.db").exists()

    assert main(["focus", "consent", "enable", "--confirm"], settings=cfg) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "focus",
                "app",
                "log",
                "YouTube",
                "--minutes",
                "20",
                "--date",
                "2026-12-16",
                "--category",
                "entertainment",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    usage = json.loads(capsys.readouterr().out)
    assert usage["app_name"] == "YouTube"
    assert usage["category"] == "entertainment"


def test_focus_session_cli_flow(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            [
                "focus",
                "session",
                "start",
                "--topic",
                "OS",
                "--goal-minutes",
                "45",
                "--date",
                "2026-12-16",
                "--started-at",
                "2026-12-16T09:00:00+00:00",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    session = json.loads(capsys.readouterr().out)
    assert session["status"] == "active"

    assert (
        main(
            [
                "focus",
                "session",
                "interrupt",
                "--reason",
                "通知",
                "--category",
                "notification",
                "--occurred-at",
                "2026-12-16T09:10:00+00:00",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["reason"] == "通知"

    assert (
        main(
            [
                "focus",
                "session",
                "end",
                "--minutes",
                "40",
                "--ended-at",
                "2026-12-16T09:40:00+00:00",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    ended = json.loads(capsys.readouterr().out)
    assert ended["status"] == "completed"
    assert ended["interruption_count"] == 1

    assert (
        main(
            [
                "focus",
                "session",
                "reflect",
                "--note",
                "集中できた",
                "--rating",
                "4",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    reflected = json.loads(capsys.readouterr().out)
    assert reflected["reflection"] == "集中できた"
    assert reflected["rating"] == 4

    assert main(["focus", "session", "list", "--json"], settings=cfg) == 0
    sessions = json.loads(capsys.readouterr().out)
    assert len(sessions) == 1
    assert sessions[0]["interruption_count"] == 1


def test_focus_status_analyze_suggest_cli(tmp_path, capsys):
    cfg = settings(tmp_path)
    main(["focus", "goal", "set", "--daily-minutes", "60"], settings=cfg)
    capsys.readouterr()
    main(
        [
            "focus",
            "session",
            "start",
            "--topic",
            "OS",
            "--goal-minutes",
            "30",
            "--date",
            "2026-12-16",
            "--started-at",
            "2026-12-16T09:00:00+00:00",
        ],
        settings=cfg,
    )
    capsys.readouterr()
    main(
        [
            "focus",
            "session",
            "end",
            "--minutes",
            "30",
            "--ended-at",
            "2026-12-16T09:30:00+00:00",
        ],
        settings=cfg,
    )
    capsys.readouterr()

    assert main(["focus", "status", "--day", "2026-12-16", "--json"], settings=cfg) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["focus_minutes"] == 30
    assert status["daily_progress"] == 0.5

    assert main(["focus", "analyze", "--days", "7", "--today", "2026-12-16", "--json"], settings=cfg) == 0
    analysis = json.loads(capsys.readouterr().out)
    assert analysis["sessions"] == 1
    assert analysis["focus_minutes"] == 30
    assert analysis["by_topic"][0]["topic"] == "OS"

    assert main(["focus", "suggest", "--days", "7", "--today", "2026-12-16", "--json"], settings=cfg) == 0
    suggestion = json.loads(capsys.readouterr().out)
    assert suggestion["soft_focus"]["enforce_app_blocking"] is False
    assert suggestion["suggestions"]


def test_focus_cli_validation_errors(tmp_path, capsys):
    cfg = settings(tmp_path)
    assert main(["focus", "goal", "set", "--daily-minutes", "0"], settings=cfg) == 2
    assert "1 以上" in capsys.readouterr().err

    assert main(["focus", "session", "end"], settings=cfg) == 2
    assert "進行中" in capsys.readouterr().err

    assert main(["focus", "analyze", "--days", "0"], settings=cfg) == 2
    assert "1〜366" in capsys.readouterr().err


def test_focus_adaptive_cli_requires_confirmation(tmp_path, capsys):
    cfg = settings(tmp_path)
    assert (
        main(
            [
                "focus",
                "app",
                "switch",
                "--from-app",
                "VS Code",
                "--to-app",
                "YouTube",
            ],
            settings=cfg,
        )
        == 2
    )
    assert "同意" in capsys.readouterr().err

    assert main(["focus", "consent", "enable", "--confirm"], settings=cfg) == 0
    capsys.readouterr()
    assert main(["focus", "goal", "set", "--daily-minutes", "60"], settings=cfg) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "focus",
                "app",
                "log",
                "YouTube",
                "--minutes",
                "40",
                "--date",
                "2026-12-16",
                "--category",
                "entertainment",
            ],
            settings=cfg,
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(
            [
                "focus",
                "session",
                "start",
                "--topic",
                "OS",
                "--goal-minutes",
                "50",
                "--date",
                "2026-12-16",
                "--started-at",
                "2026-12-16T09:00:00+09:00",
            ],
            settings=cfg,
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(
            [
                "focus",
                "app",
                "switch",
                "--from-app",
                "VS Code",
                "--to-app",
                "YouTube",
                "--occurred-at",
                "2026-12-16T09:20:00+09:00",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["to_app"] == "YouTube"
    assert main(["focus", "session", "pause"], settings=cfg) == 0
    capsys.readouterr()
    assert main(["focus", "session", "resume"], settings=cfg) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "focus",
                "session",
                "end",
                "--ended-at",
                "2026-12-16T09:50:00+09:00",
            ],
            settings=cfg,
        )
        == 0
    )
    capsys.readouterr()

    assert (
        main(
            [
                "focus",
                "adaptive",
                "show",
                "--today",
                "2026-12-16",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    adaptive = json.loads(capsys.readouterr().out)
    assert adaptive["observations"]["app_switches"]["count"] == 1
    assert adaptive["automatic_changes"] is False
    assert adaptive["enforce_app_blocking"] is False
    assert adaptive["suggestions"]

    assert (
        main(
            [
                "focus",
                "adaptive",
                "apply",
                "--suggestion-id",
                "break_45_10",
                "--today",
                "2026-12-16",
            ],
            settings=cfg,
        )
        == 2
    )
    assert "確認" in capsys.readouterr().err

    assert (
        main(
            [
                "focus",
                "adaptive",
                "apply",
                "--suggestion-id",
                "break_45_10",
                "--today",
                "2026-12-16",
                "--confirm",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    applied = json.loads(capsys.readouterr().out)
    assert applied["auto_applied"] is False
    assert applied["settings"]["session_minutes"] == 45
    assert applied["settings"]["break_minutes"] == 10

    assert main(["focus", "adaptive", "show", "--today", "2026-12-16"], settings=cfg) == 0
    output = capsys.readouterr().out
    assert "時間帯別" in output
    assert "すべてユーザー承認が必要" in output


def test_focus_experiment_cli_create_record_compare(tmp_path, capsys):
    cfg = settings(tmp_path)
    assert (
        main(
            [
                "focus",
                "experiment",
                "create",
                "--name",
                "朝 vs 夜",
                "--hypothesis",
                "朝が集中できる",
                "--variant-a",
                "朝",
                "--variant-b",
                "夜",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    experiment_id = created["id"]
    assert created["variant_a"] == "朝"

    assert main(["focus", "experiment", "list", "--json"], settings=cfg) == 0
    assert json.loads(capsys.readouterr().out)[0]["name"] == "朝 vs 夜"

    for variant, minutes in (("a", "40"), ("a", "20"), ("a", "30"), ("b", "25"), ("b", "35"), ("b", "55")):
        assert (
            main(
                [
                    "focus",
                    "experiment",
                    "record",
                    "--experiment-id",
                    experiment_id,
                    "--variant",
                    variant,
                    "--minutes",
                    minutes,
                    "--progress-pct",
                    "70",
                    "--focus-rating",
                    "4",
                    "--fatigue",
                    "2",
                    "--date",
                    "2026-12-16",
                ],
                settings=cfg,
            )
            == 0
        )
        capsys.readouterr()

    assert (
        main(
            [
                "focus",
                "experiment",
                "compare",
                experiment_id,
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    comparison = json.loads(capsys.readouterr().out)
    assert comparison["counts"] == {"a": 3, "b": 3, "total": 6}
    assert comparison["sufficient_data"] is True
    assert comparison["conclusive"] is False
    assert comparison["primary_delta"] == 8.33

    assert (
        main(["focus", "experiment", "compare", experiment_id], settings=cfg)
        == 0
    )
    output = capsys.readouterr().out
    assert "記録数: A 3 / B 3" in output
    assert "結論を断定: いいえ" in output

    assert (
        main(
            [
                "focus",
                "experiment",
                "record",
                "--experiment-id",
                experiment_id,
                "--variant",
                "a",
                "--minutes",
                "10",
                "--focus-rating",
                "9",
            ],
            settings=cfg,
        )
        == 2
    )
    assert "1〜5" in capsys.readouterr().err

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from core.backup import create_backup
from core.config import Settings
from core.study import StudyStore
from ryotaos.cli import main


def _settings(tmp_path: Path) -> Settings:
    data_root = tmp_path / "data"
    data_root.mkdir()
    return Settings(
        repo_root=tmp_path,
        data_root=data_root,
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=data_root / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _study(settings: Settings) -> StudyStore:
    store = StudyStore(settings.data_root / "study.db")
    store.add_session(studied_on="2026-12-31", course="os", minutes=45)
    return store


def _count(settings: Settings) -> int:
    path = settings.data_root / "study.db"
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return int(connection.execute("SELECT COUNT(*) FROM study_sessions").fetchone()[0])
    finally:
        connection.close()


def test_cli_backup_create_list_history_verify_and_restore_test(tmp_path: Path, capsys) -> None:
    settings = _settings(tmp_path)
    _study(settings)

    assert main(["backup", "create", "--label", "manual", "--json"], settings=settings) == 0
    created = json.loads(capsys.readouterr().out)
    backup_id = created["backup_id"]
    assert created["label"] == "manual"
    assert created["totals"]["databases"] == 1

    assert main(["backup", "list", "--json"], settings=settings) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [item["backup_id"] for item in listed] == [backup_id]

    assert main(["backup", "list"], settings=settings) == 0
    assert backup_id in capsys.readouterr().out

    assert main(["backup", "history", "--json"], settings=settings) == 0
    history = json.loads(capsys.readouterr().out)
    assert history[0]["action"] == "create"
    assert history[0]["backup_id"] == backup_id

    assert main(["backup", "verify", backup_id, "--json"], settings=settings) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["ok"] is True

    assert main(["backup", "verify", "20000101T000000Z-00000000"], settings=settings) == 1
    captured = capsys.readouterr()
    assert "検証失敗" in captured.err

    assert main(["backup", "restore-test", backup_id], settings=settings) == 0
    assert "復元テスト成功" in capsys.readouterr().out


def test_cli_restore_dry_run_requires_replace_and_restores_with_confirm(tmp_path: Path, capsys) -> None:
    settings = _settings(tmp_path)
    store = _study(settings)
    backup_id = create_backup(settings)["backup_id"]
    store.add_session(studied_on="2026-12-31", course="os", minutes=10)
    assert _count(settings) == 2

    assert main(["backup", "restore", backup_id], settings=settings) == 0
    output = capsys.readouterr().out
    assert "[dry-run]" in output
    assert _count(settings) == 2

    assert main(["backup", "restore", backup_id, "--confirm"], settings=settings) == 2
    captured = capsys.readouterr()
    assert "--replace" in captured.err
    assert _count(settings) == 2

    assert main(
        ["backup", "restore", backup_id, "--db", "study.db", "--replace", "--confirm", "--json"],
        settings=settings,
    ) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["applied"] is True
    assert restored["pre_restore_backup_id"]
    assert _count(settings) == 1

    assert main(["backup", "restore", "bad-id", "--confirm"], settings=settings) == 2
    assert "ID" in capsys.readouterr().err


def test_cli_restore_files_dry_run_and_confirm(tmp_path: Path, capsys) -> None:
    settings = _settings(tmp_path)
    _study(settings)
    source = tmp_path / "source"
    source.mkdir()
    (source / "memo.txt").write_text("hello", encoding="utf-8")
    backup_id = create_backup(settings, include_files=[source])["backup_id"]
    target = tmp_path / "target"

    assert main(
        [
            "backup",
            "restore-files",
            backup_id,
            "--source",
            "0",
            "--target",
            str(target),
        ],
        settings=settings,
    ) == 0
    output = capsys.readouterr().out
    assert "[dry-run]" in output
    assert not target.exists()

    assert main(
        [
            "backup",
            "restore-files",
            backup_id,
            "--source",
            "0",
            "--target",
            str(target),
            "--confirm",
            "--json",
        ],
        settings=settings,
    ) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["applied"] is True
    assert (target / "memo.txt").read_text(encoding="utf-8") == "hello"

    assert main(
        [
            "backup",
            "restore-files",
            backup_id,
            "--source",
            "9",
            "--target",
            str(target),
            "--confirm",
        ],
        settings=settings,
    ) == 2
    assert "ファイルセット" in capsys.readouterr().err


def test_cli_prune_defaults_to_dry_run_and_applies(tmp_path: Path, capsys) -> None:
    settings = _settings(tmp_path)
    _study(settings)
    old = create_backup(settings, now=datetime(2020, 1, 1, tzinfo=UTC))["backup_id"]
    recent = create_backup(settings, now=datetime(2020, 1, 2, tzinfo=UTC))["backup_id"]

    assert main(["backup", "prune", "--keep-last", "1", "--keep-days", "30"], settings=settings) == 0
    output = capsys.readouterr().out
    assert "[dry-run]" in output
    assert old in output
    assert main(["backup", "list", "--json"], settings=settings) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2

    assert main(
        ["backup", "prune", "--keep-last", "1", "--keep-days", "30", "--apply", "--json"],
        settings=settings,
    ) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["applied"] is True
    assert [item["backup_id"] for item in result["deleted"]] == [old]
    assert main(["backup", "list", "--json"], settings=settings) == 0
    remaining = [item["backup_id"] for item in json.loads(capsys.readouterr().out)]
    assert remaining == [recent]


def test_cli_backup_error_prints_message_and_returns_two(tmp_path: Path, capsys) -> None:
    settings = _settings(tmp_path)

    assert main(["backup", "create", "--json"], settings=settings) == 2
    captured = capsys.readouterr()
    assert "バックアップ対象" in captured.err

    assert main(["backup", "create", "--include-files", str(tmp_path / "missing")], settings=settings) == 2
    assert "見つかりません" in capsys.readouterr().err

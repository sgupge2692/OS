from __future__ import annotations

import json
import os
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from core.backup import (
    BackupError,
    create_backup,
    list_backups,
    list_history,
    prune_backups,
    restore_backup,
    restore_files,
    restore_test,
    verify_backup,
)
from core.config import Settings
from core.study import StudyStore


def _settings(tmp_path: Path, name: str = "data") -> Settings:
    data_root = tmp_path / name
    data_root.mkdir()
    return Settings(
        repo_root=tmp_path,
        data_root=data_root,
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=data_root / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _seed_study(settings: Settings, minutes: int = 45) -> StudyStore:
    store = StudyStore(settings.data_root / "study.db")
    store.add_session(studied_on="2026-12-31", course="os", minutes=minutes)
    return store


def _db_count(path: Path, table: str = "study_sessions") -> int:
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        connection.close()


def _snapshot_db(backup_dir: Path, name: str = "study.db") -> Path:
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    entry = next(item for item in manifest["databases"] if item["name"] == name)
    return backup_dir / entry["snapshot"]


def _remove_db_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(path) + suffix)
        if candidate.exists():
            candidate.unlink()


def test_create_backup_collects_databases_without_wal_and_records_manifest(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)
    (settings.data_root / "note.txt").write_text("not a database", encoding="utf-8")
    (settings.data_root / "folder.db").mkdir()
    custom = settings.data_root / "custom.db"
    connection = sqlite3.connect(custom)
    try:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO items (id) VALUES (1)")
        connection.commit()
    finally:
        connection.close()

    result = create_backup(
        settings,
        label="before study",
        now=datetime(2026, 12, 31, 12, 0, 5, tzinfo=UTC),
    )
    backup_dir = Path(result["path"])
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))

    assert result["backup_id"].startswith("20261231T120005Z-")
    assert manifest["schema_version"] == 1
    assert manifest["label"] == "before study"
    assert manifest["backup_id"] == result["backup_id"]
    names = [item["name"] for item in manifest["databases"]]
    assert names == ["study.db", "custom.db"]
    assert "fitness.db" in manifest["missing_databases"]
    assert manifest["file_sets"] == []
    for item in manifest["databases"]:
        snapshot = backup_dir / item["snapshot"]
        assert snapshot.is_file()
        assert not Path(str(snapshot) + "-wal").exists()
        assert not Path(str(snapshot) + "-shm").exists()
        assert item["integrity_check"] == "ok"
    assert _db_count(_snapshot_db(backup_dir), "study_sessions") == 1
    assert _db_count(_snapshot_db(backup_dir, "custom.db"), "items") == 1

    verification = verify_backup(settings, result["backup_id"])
    assert verification["ok"] is True
    assert verification["errors"] == []
    assert verification["databases"] == 2
    assert list_backups(settings)[0]["backup_id"] == result["backup_id"]
    history = list_history(settings)
    assert history[0]["action"] == "create"
    assert history[0]["status"] == "ok"
    assert history[0]["backup_id"] == result["backup_id"]


def test_backup_includes_empty_database(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    StudyStore(settings.data_root / "study.db")

    result = create_backup(settings, now=datetime(2026, 12, 31, tzinfo=UTC))

    snapshot = _snapshot_db(Path(result["path"]))
    assert _db_count(snapshot) == 0
    assert verify_backup(settings, result["backup_id"])["ok"] is True
    tested = restore_test(settings, result["backup_id"])
    assert tested["ok"] is True
    assert tested["cleaned_up"] is True


def test_verify_detects_tampered_missing_and_modified_manifest(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)

    first = create_backup(settings, now=datetime(2026, 12, 31, 1, tzinfo=UTC))
    first_dir = Path(first["path"])
    snapshot = _snapshot_db(first_dir)
    snapshot.write_bytes(b"broken sqlite file")
    tampered = verify_backup(settings, first["backup_id"])
    assert tampered["ok"] is False
    assert any("SHA-256" in error for error in tampered["errors"])
    with pytest.raises(BackupError):
        restore_test(settings, first["backup_id"])

    second = create_backup(settings, now=datetime(2026, 12, 31, 2, tzinfo=UTC))
    second_dir = Path(second["path"])
    _snapshot_db(second_dir).unlink()
    missing = verify_backup(settings, second["backup_id"])
    assert missing["ok"] is False
    assert any("存在しません" in error for error in missing["errors"])

    third = create_backup(settings, now=datetime(2026, 12, 31, 3, tzinfo=UTC))
    third_dir = Path(third["path"])
    manifest_path = third_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["label"] = "rewritten"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    modified = verify_backup(settings, third["backup_id"])
    assert modified["ok"] is False
    assert any("manifest" in error for error in modified["errors"])


def test_verify_ignores_broken_backup_in_list(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)
    valid = create_backup(settings, now=datetime(2026, 12, 31, 4, tzinfo=UTC))
    broken = (settings.data_root / "backups") / "20261231T050000Z-deadbeef"
    broken.mkdir()
    (broken / "manifest.json").write_text("{broken", encoding="utf-8")

    items = list_backups(settings)
    assert [item["backup_id"] for item in items] == [valid["backup_id"]]
    bad = verify_backup(settings, "20261231T050000Z-deadbeef")
    assert bad["ok"] is False


def test_create_backup_rejects_missing_and_overlapping_file_sources(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with pytest.raises(BackupError, match="バックアップ対象"):
        create_backup(settings)
    with pytest.raises(BackupError, match="見つかりません"):
        create_backup(settings, include_files=[tmp_path / "missing"])
    with pytest.raises(BackupError, match="バックアップ領域"):
        create_backup(settings, include_files=[settings.data_root])

    assert not (settings.data_root / "backups").exists()
    assert list_backups(settings) == []


def test_file_backup_restore_plan_overwrite_and_single_file(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)
    sources = tmp_path / "sources"
    folder = sources / "folder"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.txt").write_text("alpha", encoding="utf-8")
    (folder / "sub" / "b.txt").write_text("beta", encoding="utf-8")
    single = sources / "single.txt"
    single.write_text("single", encoding="utf-8")
    (sources / "sibling.txt").write_text("must not be copied", encoding="utf-8")

    result = create_backup(
        settings,
        include_files=[folder, single],
        now=datetime(2026, 12, 31, 6, tzinfo=UTC),
    )
    backup_dir = Path(result["path"])
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    file_sets = manifest["file_sets"]
    assert len(file_sets) == 2
    assert [entry["path"] for entry in file_sets[0]["files"]] == ["a.txt", "sub/b.txt"]
    assert [entry["path"] for entry in file_sets[1]["files"]] == ["single.txt"]
    assert result["totals"]["files"] == 3
    assert verify_backup(settings, result["backup_id"])["ok"] is True
    assert restore_test(settings, result["backup_id"])["file_count"] == 3

    target = tmp_path / "restored"
    dry_run = restore_files(settings, result["backup_id"], source_index=0, target_root=target)
    assert dry_run["applied"] is False
    assert dry_run["requires_replace"] is False
    assert not target.exists()

    applied = restore_files(
        settings,
        result["backup_id"],
        source_index=0,
        target_root=target,
        confirm=True,
    )
    assert applied["applied"] is True
    assert (target / "a.txt").read_text(encoding="utf-8") == "alpha"
    assert (target / "sub" / "b.txt").read_text(encoding="utf-8") == "beta"

    (target / "a.txt").write_text("changed", encoding="utf-8")
    plan = restore_files(settings, result["backup_id"], source_index=0, target_root=target)
    assert plan["requires_replace"] is True
    assert plan["would_overwrite"] == ["a.txt", "sub/b.txt"]
    with pytest.raises(BackupError, match="--replace"):
        restore_files(
            settings,
            result["backup_id"],
            source_index=0,
            target_root=target,
            confirm=True,
        )
    assert (target / "a.txt").read_text(encoding="utf-8") == "changed"

    restored = restore_files(
        settings,
        result["backup_id"],
        source_index=0,
        target_root=target,
        replace=True,
        confirm=True,
    )
    assert restored["applied"] is True
    assert (target / "a.txt").read_text(encoding="utf-8") == "alpha"

    single_target = tmp_path / "single-restored"
    restore_files(
        settings,
        result["backup_id"],
        source_index=1,
        target_root=single_target,
        confirm=True,
    )
    assert (single_target / "single.txt").read_text(encoding="utf-8") == "single"
    assert not (single_target / "sibling.txt").exists()


def test_file_backup_rejects_symlink_inside_source(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    real = tmp_path / "real.txt"
    real.write_text("secret", encoding="utf-8")
    (source / "link.txt").symlink_to(real)

    with pytest.raises(BackupError, match="シンボリックリンク"):
        create_backup(settings, include_files=[source])
    assert list_backups(settings) == []
    assert [path.name for path in (settings.data_root / "backups").iterdir()] == ["history.jsonl"]
    assert list_history(settings)[0]["status"] == "failed"


def test_restore_files_rejects_target_symlink_escape(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)
    source = tmp_path / "source"
    source.mkdir()
    (source / "escape.txt").write_text("content", encoding="utf-8")
    result = create_backup(settings, include_files=[source], now=datetime(2026, 12, 31, tzinfo=UTC))

    outside = tmp_path / "outside"
    outside.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    (target / "escape.txt").symlink_to(outside / "escape.txt")

    with pytest.raises(BackupError, match="復元先の外"):
        restore_files(settings, result["backup_id"], source_index=0, target_root=target, confirm=True)
    assert not (outside / "escape.txt").exists()


def test_restore_backup_requires_replace_and_creates_pre_restore_backup(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = _seed_study(settings, minutes=45)
    created = create_backup(
        settings,
        label="base",
        now=datetime(2026, 12, 31, 7, tzinfo=UTC),
    )
    store.add_session(studied_on="2026-12-31", course="os", minutes=10)
    assert _db_count(settings.data_root / "study.db") == 2

    plan = restore_backup(settings, created["backup_id"], databases=["study.db"])
    assert plan["applied"] is False
    assert plan["requires_replace"] is True
    assert _db_count(settings.data_root / "study.db") == 2
    assert len(list_backups(settings)) == 1

    with pytest.raises(BackupError, match="--replace"):
        restore_backup(
            settings,
            created["backup_id"],
            databases=["study.db"],
            confirm=True,
        )
    assert _db_count(settings.data_root / "study.db") == 2

    restored = restore_backup(
        settings,
        created["backup_id"],
        databases=["study.db"],
        replace=True,
        confirm=True,
        now=datetime(2026, 12, 31, 8, tzinfo=UTC),
    )
    assert restored["applied"] is True
    assert restored["pre_restore_backup_id"].startswith("20261231T080000Z-")
    assert _db_count(settings.data_root / "study.db") == 1
    pre_dir = (settings.data_root / "backups") / restored["pre_restore_backup_id"]
    assert _db_count(_snapshot_db(pre_dir)) == 2
    assert verify_backup(settings, restored["pre_restore_backup_id"])["ok"] is True
    assert list_history(settings)[0]["action"] == "restore"
    assert list_history(settings)[0]["status"] == "ok"


def test_restore_backup_can_create_missing_database_without_replace(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)
    created = create_backup(settings, now=datetime(2026, 12, 31, 9, tzinfo=UTC))
    db_path = settings.data_root / "study.db"
    _remove_db_files(db_path)

    plan = restore_backup(settings, created["backup_id"], databases=["study.db"])
    assert plan["applied"] is False
    assert plan["requires_replace"] is False
    assert plan["would_overwrite"] == []

    restored = restore_backup(
        settings,
        created["backup_id"],
        databases=["study.db"],
        confirm=True,
    )
    assert restored["applied"] is True
    assert restored["pre_restore_backup_id"] is None
    assert _db_count(db_path) == 1


def test_restore_backup_rejects_invalid_database_and_failed_verification(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)
    created = create_backup(settings, now=datetime(2026, 12, 31, 10, tzinfo=UTC))

    with pytest.raises(BackupError, match="DB"):
        restore_backup(settings, created["backup_id"], databases=["missing.db"], confirm=True)
    with pytest.raises(BackupError, match="検証"):
        restore_backup(settings, "20000101T000000Z-00000000")

    store = StudyStore(settings.data_root / "study.db")
    store.add_session(studied_on="2026-12-31", course="os", minutes=5)
    _snapshot_db(Path(created["path"])).unlink()
    with pytest.raises(BackupError, match="検証"):
        restore_backup(
            settings,
            created["backup_id"],
            databases=["study.db"],
            replace=True,
            confirm=True,
        )
    assert _db_count(settings.data_root / "study.db") == 2


def test_prune_backups_dry_run_apply_and_history(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)
    days = (1, 2, 3, 4)
    created = [
        create_backup(settings, label=f"day-{day}", now=datetime(2026, 1, day, tzinfo=UTC))
        for day in days
    ]
    now = datetime(2026, 2, 15, tzinfo=UTC)

    dry_run = prune_backups(settings, keep_last=2, keep_days=30, apply=False, now=now)
    assert dry_run["applied"] is False
    assert {item["backup_id"] for item in dry_run["deleted"]} == {
        created[0]["backup_id"],
        created[1]["backup_id"],
    }
    assert len(list_backups(settings)) == 4

    applied = prune_backups(settings, keep_last=2, keep_days=30, apply=True, now=now)
    assert applied["applied"] is True
    assert applied["ok"] is True
    remaining = [item["backup_id"] for item in list_backups(settings)]
    assert remaining == [created[3]["backup_id"], created[2]["backup_id"]]
    assert not Path(created[0]["path"]).exists()
    assert list_history(settings)[0]["action"] == "prune"
    assert list_history(settings)[0]["status"] == "ok"


def test_operations_reject_invalid_backup_id_and_keep_days(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with pytest.raises(BackupError, match="ID"):
        verify_backup(settings, "../escape")
    with pytest.raises(BackupError, match="keep_last"):
        prune_backups(settings, keep_last=0, apply=False)
    with pytest.raises(BackupError, match="keep_days"):
        prune_backups(settings, keep_last=2, keep_days=0, apply=False)


def test_restore_backup_rolls_back_committed_databases_on_commit_failure(
    tmp_path: Path, monkeypatch
) -> None:
    settings = _settings(tmp_path)
    store = _seed_study(settings, minutes=45)
    custom = settings.data_root / "custom.db"
    connection = sqlite3.connect(custom)
    try:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items (name) VALUES ('before')")
        connection.commit()
    finally:
        connection.close()
    created = create_backup(settings, now=datetime(2026, 12, 31, 11, tzinfo=UTC))
    store.add_session(studied_on="2026-12-31", course="os", minutes=5)
    with sqlite3.connect(custom) as con:
        con.execute("UPDATE items SET name = 'after' WHERE id = 1")
        con.commit()

    real_replace = os.replace

    def flaky_replace(source, destination):
        source_path = Path(source)
        destination_path = Path(destination)
        if (
            source_path.name.startswith(".custom.db.restore-")
            and destination_path == custom
        ):
            raise OSError("simulated disk failure")
        return real_replace(source, destination)

    monkeypatch.setattr("core.backup.os.replace", flaky_replace)
    with pytest.raises(BackupError, match="DB復元に失敗しました"):
        restore_backup(
            settings,
            created["backup_id"],
            databases=["study.db", "custom.db"],
            replace=True,
            confirm=True,
        )

    assert _db_count(settings.data_root / "study.db") == 2
    with sqlite3.connect(custom) as con:
        assert con.execute("SELECT name FROM items WHERE id = 1").fetchone()[0] == "after"
    assert [path.name for path in settings.data_root.iterdir() if path.name.startswith(".")] == []
    assert len(list_backups(settings)) == 2
    assert verify_backup(settings, restored_pre_backup_id(settings, created["backup_id"]))["ok"] is True


def restored_pre_backup_id(settings: Settings, original_id: str) -> str:
    return next(
        item["backup_id"]
        for item in list_backups(settings)
        if item["backup_id"] != original_id
    )


def test_list_backups_tolerates_invalid_totals(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _seed_study(settings)
    backup_id = "20261231T000000Z-deadbeef"
    backup_dir = settings.data_root / "backups" / backup_id
    backup_dir.mkdir(parents=True)
    (backup_dir / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "backup_id": backup_id,
                "created_at": "2026-12-31T00:00:00+00:00",
                "databases": [],
                "file_sets": [],
                "totals": {"databases": "bad", "files": [], "database_bytes": "x", "file_bytes": -1},
            }
        ),
        encoding="utf-8",
    )

    items = list_backups(settings)

    assert len(items) == 1
    assert items[0]["databases"] == 0
    assert items[0]["files"] == 0
    assert items[0]["total_bytes"] == 0


def test_backup_permissions_are_private(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX permissions only")
    settings = _settings(tmp_path)
    _seed_study(settings)
    source = tmp_path / "source"
    source.mkdir()
    (source / "note.txt").write_text("private", encoding="utf-8")

    result = create_backup(settings, include_files=[source])

    backup_dir = Path(result["path"])
    root = settings.data_root / "backups"
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
    for path in [
        backup_dir / "manifest.json",
        backup_dir / "databases" / "study.db",
        backup_dir / "files" / "0" / "note.txt",
        root / "history.jsonl",
    ]:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path

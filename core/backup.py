"""SQLite Backup APIを使ったバックアップ、検証、復元、保持管理。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from core.config import Settings
from core.version import __version__

BACKUP_DIR_NAME = "backups"
MANIFEST_NAME = "manifest.json"
HISTORY_NAME = "history.jsonl"
DATABASE_DIR_NAME = "databases"
FILES_DIR_NAME = "files"
MANIFEST_SCHEMA_VERSION = 1
KNOWN_DATABASE_NAMES = (
    "study.db",
    "fitness.db",
    "career.db",
    "focus.db",
    "knowledge.db",
    "jobs.db",
    "gui_operations.db",
    "improvement.db",
)
DEFAULT_KEEP_LAST = 14
DEFAULT_KEEP_DAYS = 30
HASH_CHUNK_SIZE = 1024 * 1024
_BACKUP_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")


class BackupError(Exception):
    """バックアップ・検証・復元の失敗。"""


def _now_utc(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds")


def _backup_root(settings: Settings, backup_root: str | Path | None = None) -> Path:
    root = Path(backup_root).expanduser() if backup_root else settings.data_root / BACKUP_DIR_NAME
    return root.resolve()


def _display_path(path: Path, settings: Settings) -> str:
    for base, prefix in ((settings.repo_root.resolve(), ""), (Path.home().resolve(), "~/")):
        try:
            relative = path.resolve().relative_to(base).as_posix()
        except ValueError:
            continue
        return f"{prefix}{relative}"
    return str(path.resolve())


def _validate_label(label: str) -> str:
    value = str(label or "").strip()
    if len(value) > 120:
        raise BackupError("ラベルは120文字以内にしてください")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise BackupError("ラベルに制御文字は使えません")
    return value


def _validate_backup_id(backup_id: str) -> str:
    value = str(backup_id or "")
    if not value or value in {".", ".."} or not _BACKUP_ID_RE.fullmatch(value):
        raise BackupError(f"不正なバックアップIDです: {backup_id}")
    return value


def _backup_dir(
    settings: Settings, backup_id: str, backup_root: str | Path | None = None
) -> Path:
    root = _backup_root(settings, backup_root)
    path = root / _validate_backup_id(backup_id)
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise BackupError("バックアップディレクトリがバックアップ領域の外を指しています")
    return path


def _new_backup_id(now: datetime, root: Path) -> str:
    for _ in range(20):
        candidate = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
        if not (root / candidate).exists():
            return candidate
    raise BackupError("一意なバックアップIDを生成できませんでした")


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _chmod_private(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    _chmod_private(path, 0o700)


def _append_history(root: Path, entry: dict[str, Any]) -> None:
    _ensure_private_dir(root)
    path = root / HISTORY_NAME
    with path.open("a", encoding="utf-8") as handle:
        _chmod_private(path, 0o600)
        handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _record_failure(
    root: Path,
    now: datetime,
    backup_id: str,
    label: str,
    exc: BaseException,
) -> None:
    try:
        _append_history(
            root,
            {
                "timestamp": _iso(now),
                "action": "create",
                "status": "failed",
                "backup_id": backup_id,
                "label": label,
                "error": f"{type(exc).__name__}: {exc}",
            },
        )
    except OSError:
        return


def _database_names(settings: Settings) -> list[str]:
    names = list(KNOWN_DATABASE_NAMES)
    root = settings.data_root
    if root.is_dir():
        for path in sorted(root.iterdir(), key=lambda item: item.name):
            if path.is_file() and path.suffix == ".db" and path.name not in names:
                names.append(path.name)
    return names


def _integrity_check(path: Path) -> str:
    try:
        source = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        try:
            rows = source.execute("PRAGMA integrity_check").fetchall()
        finally:
            source.close()
    except sqlite3.Error as exc:
        raise BackupError(f"integrity_checkに失敗しました: {path.name}: {exc}") from exc
    messages = [str(row[0]) for row in rows]
    if messages != ["ok"]:
        detail = "; ".join(messages[:10]) or "結果なし"
        raise BackupError(f"integrity_checkに失敗しました: {path.name}: {detail}")
    return "ok"


def _backup_sqlite(source_path: Path, destination_path: Path) -> None:
    _ensure_private_dir(destination_path.parent)
    source = sqlite3.connect(f"{source_path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        destination = sqlite3.connect(str(destination_path), timeout=30)
        try:
            source.backup(destination, pages=256, sleep=0.01)
            destination.execute("PRAGMA journal_mode=DELETE").fetchall()
            destination.commit()
            _chmod_private(destination_path, 0o600)
        finally:
            destination.close()
    except sqlite3.Error as exc:
        if destination_path.exists():
            destination_path.unlink()
        raise BackupError(f"SQLiteバックアップに失敗しました: {source_path.name}: {exc}") from exc
    finally:
        source.close()


def _copy_and_hash(source: Path, destination: Path) -> tuple[int, str]:
    _ensure_private_dir(destination.parent)
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as src, destination.open("xb") as dst:
        while chunk := src.read(HASH_CHUNK_SIZE):
            dst.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    _chmod_private(destination, 0o600)
    return size, digest.hexdigest()


def _copy_verified(
    source: Path,
    destination: Path,
    *,
    expected_size: int,
    expected_sha256: str,
) -> tuple[int, str]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as src, destination.open("xb") as dst:
        while chunk := src.read(HASH_CHUNK_SIZE):
            dst.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    actual_sha256 = digest.hexdigest()
    if size != expected_size or actual_sha256 != expected_sha256:
        destination.unlink(missing_ok=True)
        raise BackupError(f"ファイルのSHA-256検証に失敗しました: {source.name}")
    return size, actual_sha256


def _safe_member(base: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise BackupError(f"不正な相対パスです: {relative!r}")
    posix = PurePosixPath(relative)
    if posix.is_absolute() or ".." in posix.parts:
        raise BackupError(f"不正な相対パスです: {relative}")
    root = base.resolve()
    candidate = root.joinpath(*posix.parts).resolve()
    if not candidate.is_relative_to(root):
        raise BackupError(f"バックアップ領域外を指すパスです: {relative}")
    return candidate


def _safe_relative(relative: str) -> PurePosixPath:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise BackupError(f"不正な相対パスです: {relative!r}")
    posix = PurePosixPath(relative)
    if posix.is_absolute() or ".." in posix.parts:
        raise BackupError(f"不正な相対パスです: {relative}")
    return posix


def _validate_db_name(name: str) -> str:
    if not isinstance(name, str) or not name.endswith(".db") or Path(name).name != name:
        raise BackupError(f"不正なDB名です: {name!r}")
    return name


def _validate_file_sources(
    settings: Settings,
    backup_root: Path,
    sources: Iterable[str | Path],
) -> list[Path]:
    resolved: list[Path] = []
    seen: set[Path] = set()
    root = backup_root.resolve()
    for raw in sources:
        path = Path(raw).expanduser()
        if path.is_symlink():
            raise BackupError(f"シンボリックリンクはバックアップできません: {path}")
        path = path.resolve()
        if not path.exists():
            raise BackupError(f"ファイルバックアップ対象が見つかりません: {path}")
        if path == root or root.is_relative_to(path) or path.is_relative_to(root):
            raise BackupError("バックアップ領域自身はファイルバックアップ対象にできません")
        if path in seen:
            continue
        seen.add(path)
        resolved.append(path)
    return resolved


def _collect_files(source_root: Path) -> list[Path]:
    if source_root.is_file():
        return [source_root]
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(source_root, followlinks=False):
        current = Path(dirpath)
        dirnames.sort()
        filenames.sort()
        for name in dirnames:
            candidate = current / name
            if candidate.is_symlink():
                raise BackupError(f"シンボリックリンクはバックアップできません: {candidate}")
        for name in filenames:
            candidate = current / name
            if candidate.is_symlink():
                raise BackupError(f"シンボリックリンクはバックアップできません: {candidate}")
            if not candidate.is_file():
                raise BackupError(f"通常ファイルではありません: {candidate}")
            files.append(candidate)
    return files


def _backup_file_source(
    settings: Settings,
    source: Path,
    index: int,
    staging: Path,
) -> dict[str, Any]:
    if source.is_file():
        source_root = source.parent
        files = [source]
    else:
        source_root = source
        files = _collect_files(source_root)
    entries: list[dict[str, Any]] = []
    total_bytes = 0
    for file_path in files:
        relative = file_path.relative_to(source_root).as_posix()
        snapshot_relative = f"{FILES_DIR_NAME}/{index}/{relative}"
        destination = _safe_member(staging, snapshot_relative)
        size, digest = _copy_and_hash(file_path, destination)
        total_bytes += size
        entries.append(
            {
                "path": relative,
                "snapshot": snapshot_relative,
                "size_bytes": size,
                "sha256": digest,
            }
        )
    return {
        "index": index,
        "source_root": _display_path(source_root, settings),
        "file_count": len(entries),
        "total_bytes": total_bytes,
        "files": entries,
    }


def _manifest_bytes(manifest: dict[str, Any]) -> bytes:
    return (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def create_backup(
    settings: Settings,
    *,
    label: str = "",
    include_files: Sequence[str | Path] = (),
    now: datetime | None = None,
    backup_root: str | Path | None = None,
) -> dict[str, Any]:
    moment = _now_utc(now)
    label_value = _validate_label(label)
    root = _backup_root(settings, backup_root)
    file_sources = _validate_file_sources(settings, root, include_files)

    databases: list[tuple[str, Path]] = []
    missing: list[str] = []
    for name in _database_names(settings):
        path = settings.data_root / name
        if path.is_file():
            databases.append((name, path))
        else:
            missing.append(name)
    if not databases and not file_sources:
        raise BackupError("バックアップ対象のDBまたはファイルがありません")

    _ensure_private_dir(root)
    backup_id = _new_backup_id(moment, root)
    staging = Path(tempfile.mkdtemp(prefix=".tmp-", dir=root))
    final_dir = root / backup_id
    try:
        if not databases and not file_sources:
            raise BackupError("バックアップ対象がありません")
        manifest: dict[str, Any] = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "backup_id": backup_id,
            "created_at": _iso(moment),
            "label": label_value,
            "app_version": __version__,
            "databases": [],
            "missing_databases": missing,
            "file_sets": [],
            "totals": {},
        }
        database_bytes = 0
        for name, source_path in databases:
            dest = staging / DATABASE_DIR_NAME / name
            _backup_sqlite(source_path, dest)
            integrity = _integrity_check(dest)
            size = dest.stat().st_size
            database_bytes += size
            manifest["databases"].append(
                {
                    "name": name,
                    "snapshot": f"{DATABASE_DIR_NAME}/{name}",
                    "size_bytes": size,
                    "sha256": sha256_file(dest),
                    "integrity_check": integrity,
                }
            )

        file_count = 0
        file_bytes = 0
        for index, source in enumerate(file_sources):
            file_set = _backup_file_source(settings, source, index, staging)
            manifest["file_sets"].append(file_set)
            file_count += file_set["file_count"]
            file_bytes += file_set["total_bytes"]

        manifest["totals"] = {
            "databases": len(manifest["databases"]),
            "database_bytes": database_bytes,
            "file_sets": len(manifest["file_sets"]),
            "files": file_count,
            "file_bytes": file_bytes,
        }
        manifest_data = _manifest_bytes(manifest)
        manifest_path = staging / MANIFEST_NAME
        manifest_path.write_bytes(manifest_data)
        _chmod_private(manifest_path, 0o600)
        manifest_sha256 = hashlib.sha256(manifest_data).hexdigest()
        os.replace(staging, final_dir)
    except Exception as exc:
        shutil.rmtree(staging, ignore_errors=True)
        _record_failure(root, moment, backup_id, label_value, exc)
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"バックアップに失敗しました: {exc}") from exc

    history_entry = {
        "timestamp": _iso(moment),
        "action": "create",
        "status": "ok",
        "backup_id": backup_id,
        "label": label_value,
        "manifest_sha256": manifest_sha256,
        "database_count": manifest["totals"]["databases"],
        "file_count": manifest["totals"]["files"],
        "total_bytes": manifest["totals"]["database_bytes"] + manifest["totals"]["file_bytes"],
    }
    try:
        _append_history(root, history_entry)
    except OSError as exc:
        raise BackupError(f"バックアップ履歴を保存できません: {exc}") from exc

    return {**manifest, "path": str(final_dir), "manifest_sha256": manifest_sha256}


def _load_manifest(path: Path) -> dict[str, Any]:
    manifest_path = path / MANIFEST_NAME
    if not manifest_path.is_file():
        raise BackupError("manifest.jsonが見つかりません")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"manifest.jsonを読み込めません: {exc}") from exc
    if not isinstance(manifest, dict):
        raise BackupError("manifest.jsonの形式が不正です")
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise BackupError("対応していないmanifestのschema_versionです")
    return manifest


def _history_manifest_hash(root: Path, backup_id: str) -> str | None:
    path = root / HISTORY_NAME
    if not path.is_file():
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(entry, dict)
            and entry.get("action") == "create"
            and entry.get("status") == "ok"
            and entry.get("backup_id") == backup_id
            and isinstance(entry.get("manifest_sha256"), str)
        ):
            return entry["manifest_sha256"]
    return None


def _verify_manifest(
    path: Path,
    *,
    history_root: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    errors: list[str] = []
    manifest: dict[str, Any] = {}
    backup_id = path.name
    try:
        manifest = _load_manifest(path)
    except BackupError as exc:
        errors.append(str(exc))
        return (
            {
                "ok": False,
                "backup_id": backup_id,
                "backup_dir": str(path),
                "errors": errors,
                "databases": 0,
                "files": 0,
            },
            manifest,
        )

    if manifest.get("backup_id") != backup_id:
        errors.append("manifestのbackup_idがディレクトリ名と一致しません")
    manifest_path = path / MANIFEST_NAME
    expected_manifest_hash = _history_manifest_hash(history_root or path.parent, backup_id)
    if expected_manifest_hash is not None and manifest_path.is_file():
        if sha256_file(manifest_path) != expected_manifest_hash:
            errors.append("manifest.jsonのSHA-256がバックアップ履歴と一致しません")

    databases = manifest.get("databases")
    if not isinstance(databases, list):
        databases = []
        errors.append("manifestのdatabasesが配列ではありません")
    file_sets = manifest.get("file_sets", [])
    if not isinstance(file_sets, list):
        file_sets = []
        errors.append("manifestのfile_setsが配列ではありません")

    checked_databases = 0
    for entry in databases:
        if not isinstance(entry, dict):
            errors.append("DBエントリの形式が不正です")
            continue
        try:
            name = _validate_db_name(str(entry.get("name") or ""))
        except BackupError as exc:
            errors.append(str(exc))
            continue
        snapshot = entry.get("snapshot")
        if not isinstance(snapshot, str):
            errors.append(f"{name}: snapshotがありません")
            continue
        try:
            snapshot_path = _safe_member(path, snapshot)
        except BackupError as exc:
            errors.append(f"{name}: {exc}")
            continue
        if not snapshot_path.is_file():
            errors.append(f"{name}: スナップショットが存在しません")
            continue
        size = entry.get("size_bytes")
        digest = entry.get("sha256")
        actual_size = snapshot_path.stat().st_size
        if not isinstance(size, int) or actual_size != size:
            errors.append(f"{name}: サイズがmanifestと一致しません")
        if not isinstance(digest, str) or sha256_file(snapshot_path) != digest:
            errors.append(f"{name}: SHA-256がmanifestと一致しません")
        try:
            _integrity_check(snapshot_path)
        except BackupError as exc:
            errors.append(f"{name}: {exc}")
        checked_databases += 1

    checked_files = 0
    for file_set in file_sets:
        if not isinstance(file_set, dict) or not isinstance(file_set.get("files"), list):
            errors.append("ファイルセットの形式が不正です")
            continue
        index = file_set.get("index")
        if not isinstance(index, int) or index < 0:
            errors.append("ファイルセットのindexが不正です")
        for entry in file_set["files"]:
            if not isinstance(entry, dict):
                errors.append("ファイルエントリの形式が不正です")
                continue
            relative = entry.get("path")
            snapshot = entry.get("snapshot")
            if not isinstance(relative, str) or not isinstance(snapshot, str):
                errors.append("ファイルエントリにpathまたはsnapshotがありません")
                continue
            try:
                _safe_relative(relative)
                snapshot_path = _safe_member(path, snapshot)
            except BackupError as exc:
                errors.append(f"{relative}: {exc}")
                continue
            if not snapshot_path.is_file():
                errors.append(f"{relative}: スナップショットが存在しません")
                continue
            size = entry.get("size_bytes")
            digest = entry.get("sha256")
            if not isinstance(size, int) or snapshot_path.stat().st_size != size:
                errors.append(f"{relative}: サイズがmanifestと一致しません")
            if not isinstance(digest, str) or sha256_file(snapshot_path) != digest:
                errors.append(f"{relative}: SHA-256がmanifestと一致しません")
            checked_files += 1

    return (
        {
            "ok": not errors,
            "backup_id": backup_id,
            "backup_dir": str(path),
            "errors": errors,
            "databases": checked_databases,
            "files": checked_files,
        },
        manifest,
    )


def verify_backup(
    settings: Settings,
    backup_id: str,
    *,
    backup_root: str | Path | None = None,
) -> dict[str, Any]:
    root = _backup_root(settings, backup_root)
    path = _backup_dir(settings, backup_id, backup_root)
    result, _ = _verify_manifest(path, history_root=root)
    return result


def _count_value(value: Any, fallback: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return fallback
    return value


def list_backups(
    settings: Settings,
    *,
    limit: int = 50,
    backup_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    root = _backup_root(settings, backup_root)
    if not root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for child in root.iterdir():
        if not child.is_dir() or child.name.startswith("."):
            continue
        try:
            manifest = _load_manifest(child)
        except BackupError:
            continue
        if manifest.get("backup_id") != child.name:
            continue
        databases = manifest.get("databases")
        database_count = len(databases) if isinstance(databases, list) else 0
        totals = manifest.get("totals")
        if not isinstance(totals, dict):
            totals = {}
        items.append(
            {
                "backup_id": child.name,
                "created_at": manifest.get("created_at"),
                "label": manifest.get("label", ""),
                "databases": _count_value(totals.get("databases"), database_count),
                "files": _count_value(totals.get("files"), 0),
                "total_bytes": _count_value(totals.get("database_bytes"), 0)
                + _count_value(totals.get("file_bytes"), 0),
                "path": str(child),
            }
        )
    items.sort(key=lambda item: (str(item.get("created_at") or ""), item["backup_id"]), reverse=True)
    return items[:limit]


def list_history(
    settings: Settings,
    *,
    limit: int = 50,
    backup_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    root = _backup_root(settings, backup_root)
    path = root / HISTORY_NAME
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries[-limit:][::-1]


def _restore_sqlite(snapshot: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(f"{snapshot.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        target = sqlite3.connect(str(destination), timeout=30)
        try:
            source.backup(target, pages=256, sleep=0.01)
            target.execute("PRAGMA journal_mode=DELETE").fetchall()
            target.commit()
        finally:
            target.close()
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite復元に失敗しました: {snapshot.name}: {exc}") from exc
    finally:
        source.close()
    _integrity_check(destination)


def restore_test(
    settings: Settings,
    backup_id: str,
    *,
    backup_root: str | Path | None = None,
) -> dict[str, Any]:
    root = _backup_root(settings, backup_root)
    path = _backup_dir(settings, backup_id, backup_root)
    verification, manifest = _verify_manifest(path, history_root=root)
    if not verification["ok"]:
        raise BackupError("バックアップ検証に失敗しました: " + "; ".join(verification["errors"]))
    databases = manifest.get("databases") or []
    checked: list[dict[str, Any]] = []
    file_count = sum(
        len(file_set.get("files") or [])
        for file_set in manifest.get("file_sets") or []
        if isinstance(file_set, dict)
    )
    with tempfile.TemporaryDirectory(prefix="ryotaos-restore-test-") as temp_dir:
        temp_root = Path(temp_dir)
        for entry in databases:
            name = _validate_db_name(str(entry["name"]))
            snapshot = _safe_member(path, str(entry["snapshot"]))
            restored = temp_root / name
            _restore_sqlite(snapshot, restored)
            checked.append({"name": name, "integrity_check": "ok", "size_bytes": restored.stat().st_size})
    return {
        "ok": True,
        "backup_id": backup_id,
        "restored_databases": checked,
        "database_count": len(checked),
        "file_count": file_count,
        "cleaned_up": True,
    }


def _pre_restore_backup(
    settings: Settings,
    backup_id: str,
    now: datetime,
    backup_root: str | Path | None,
) -> str | None:
    if not any((settings.data_root / name).is_file() for name in _database_names(settings)):
        return None
    result = create_backup(
        settings,
        label=f"pre-restore:{backup_id}",
        now=now,
        backup_root=backup_root,
    )
    return str(result["backup_id"])


def _move_aside(path: Path) -> Path | None:
    if not path.exists() and not path.is_symlink():
        return None
    handle, temp_name = tempfile.mkstemp(prefix=f".{path.name}.old-", dir=path.parent)
    os.close(handle)
    old_path = Path(temp_name)
    old_path.unlink()
    os.replace(path, old_path)
    return old_path


def _discard_path(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _commit_prepared(
    prepared: Sequence[tuple[Path, Path]],
    *,
    cleanup_after_success: Sequence[Path] = (),
) -> None:
    old_targets: dict[Path, Path] = {}
    old_sidecars: dict[Path, Path] = {}
    committed: list[Path] = []
    try:
        for sidecar in cleanup_after_success:
            old = _move_aside(sidecar)
            if old is not None:
                old_sidecars[sidecar] = old
        for _, target in prepared:
            old = _move_aside(target)
            if old is not None:
                old_targets[target] = old
        for temp_path, target in prepared:
            os.replace(temp_path, target)
            committed.append(target)
    except Exception as exc:
        rollback_errors: list[str] = []
        for target in committed:
            old = old_targets.pop(target, None)
            try:
                if old is not None:
                    os.replace(old, target)
                else:
                    target.unlink(missing_ok=True)
            except OSError as rollback_exc:
                rollback_errors.append(f"{target}: {rollback_exc}")
        for original, old in [*old_targets.items(), *old_sidecars.items()]:
            try:
                os.replace(old, original)
            except OSError as rollback_exc:
                rollback_errors.append(f"{original}: {rollback_exc}")
        if rollback_errors:
            raise BackupError(
                "復元のロールバックに失敗しました: " + "; ".join(rollback_errors)
            ) from exc
        raise
    else:
        for old in [*old_targets.values(), *old_sidecars.values()]:
            _discard_path(old)


def restore_backup(
    settings: Settings,
    backup_id: str,
    *,
    databases: Sequence[str] | None = None,
    replace: bool = False,
    confirm: bool = False,
    now: datetime | None = None,
    backup_root: str | Path | None = None,
) -> dict[str, Any]:
    root = _backup_root(settings, backup_root)
    path = _backup_dir(settings, backup_id, backup_root)
    verification, manifest = _verify_manifest(path, history_root=root)
    if not verification["ok"]:
        raise BackupError("バックアップ検証に失敗しました: " + "; ".join(verification["errors"]))

    entries = manifest.get("databases") or []
    available = {str(entry.get("name")): entry for entry in entries if isinstance(entry, dict)}
    if databases:
        requested = [str(name) for name in databases]
        unknown = [name for name in requested if name not in available]
        if unknown:
            raise BackupError("バックアップに含まれないDBです: " + ", ".join(unknown))
        selected = [available[name] for name in requested]
    else:
        selected = [entry for entry in entries if isinstance(entry, dict)]
    if not selected:
        raise BackupError("復元対象のDBがありません")

    target_root = settings.data_root.resolve()
    plan: list[dict[str, Any]] = []
    would_overwrite: list[str] = []
    for entry in selected:
        name = _validate_db_name(str(entry["name"]))
        target = target_root / name
        exists = target.exists()
        if exists and not target.is_file():
            raise BackupError(f"復元先が通常ファイルではありません: {target}")
        if exists:
            would_overwrite.append(name)
        plan.append(
            {
                "name": name,
                "target": str(target),
                "exists": exists,
                "size_bytes": entry.get("size_bytes"),
                "sha256": entry.get("sha256"),
            }
        )
    if not confirm:
        return {
            "ok": True,
            "applied": False,
            "dry_run": True,
            "backup_id": backup_id,
            "target_root": str(target_root),
            "databases": plan,
            "would_overwrite": would_overwrite,
            "requires_replace": bool(would_overwrite and not replace),
        }
    if would_overwrite and not replace:
        raise BackupError(
            "既存DBを上書きするには --replace が必要です: " + ", ".join(would_overwrite)
        )

    moment = _now_utc(now)
    pre_restore_id: str | None = None
    if would_overwrite:
        pre_restore_id = _pre_restore_backup(settings, backup_id, moment, backup_root)

    target_root.mkdir(parents=True, exist_ok=True)
    prepared: list[tuple[Path, Path]] = []
    try:
        for entry in selected:
            name = _validate_db_name(str(entry["name"]))
            snapshot = _safe_member(path, str(entry["snapshot"]))
            target = target_root / name
            handle, temp_name = tempfile.mkstemp(prefix=f".{name}.restore-", dir=target_root)
            os.close(handle)
            temp_path = Path(temp_name)
            try:
                _restore_sqlite(snapshot, temp_path)
            except Exception:
                temp_path.unlink(missing_ok=True)
                raise
            prepared.append((temp_path, target))
        sidecars = [
            Path(f"{target}{suffix}")
            for _, target in prepared
            for suffix in ("-wal", "-shm")
        ]
        _commit_prepared(prepared, cleanup_after_success=sidecars)
    except Exception as exc:
        for temp_path, _ in prepared:
            temp_path.unlink(missing_ok=True)
        if isinstance(exc, BackupError):
            raise
        detail = f" (復元前バックアップ: {pre_restore_id})" if pre_restore_id else ""
        raise BackupError(f"DB復元に失敗しました: {exc}{detail}") from exc

    try:
        _append_history(
            root,
            {
                "timestamp": _iso(moment),
                "action": "restore",
                "status": "ok",
                "backup_id": backup_id,
                "databases": [item["name"] for item in plan],
                "pre_restore_backup_id": pre_restore_id,
            },
        )
    except OSError as exc:
        raise BackupError(f"復元履歴を保存できません: {exc}") from exc
    return {
        "ok": True,
        "applied": True,
        "dry_run": False,
        "backup_id": backup_id,
        "target_root": str(target_root),
        "databases": plan,
        "pre_restore_backup_id": pre_restore_id,
    }


def _file_target(relative: PurePosixPath, target_root: Path) -> Path:
    root = target_root.resolve()
    candidate = root.joinpath(*relative.parts).resolve()
    if not candidate.is_relative_to(root):
        raise BackupError(f"復元先の外を指すパスです: {relative}")
    return candidate


def restore_files(
    settings: Settings,
    backup_id: str,
    *,
    source_index: int,
    target_root: str | Path,
    replace: bool = False,
    confirm: bool = False,
    now: datetime | None = None,
    backup_root: str | Path | None = None,
) -> dict[str, Any]:
    root = _backup_root(settings, backup_root)
    path = _backup_dir(settings, backup_id, backup_root)
    verification, manifest = _verify_manifest(path, history_root=root)
    if not verification["ok"]:
        raise BackupError("バックアップ検証に失敗しました: " + "; ".join(verification["errors"]))
    file_sets = manifest.get("file_sets") or []
    selected = None
    for file_set in file_sets:
        if isinstance(file_set, dict) and file_set.get("index") == source_index:
            selected = file_set
            break
    if selected is None:
        raise BackupError(f"ファイルセットが見つかりません: {source_index}")
    target = Path(target_root).expanduser().resolve()
    if target.exists() and not target.is_dir():
        raise BackupError(f"復元先がディレクトリではありません: {target}")
    plan: list[dict[str, Any]] = []
    would_overwrite: list[str] = []
    for entry in selected.get("files") or []:
        relative = str(entry.get("path"))
        posix = _safe_relative(relative)
        destination = _file_target(posix, target)
        exists = destination.exists()
        if exists and (destination.is_symlink() or not destination.is_file()):
            raise BackupError(f"復元先が通常ファイルではありません: {destination}")
        if exists:
            would_overwrite.append(relative)
        plan.append(
            {
                "path": relative,
                "target": str(destination),
                "exists": exists,
                "size_bytes": entry.get("size_bytes"),
                "sha256": entry.get("sha256"),
            }
        )
    if not confirm:
        return {
            "ok": True,
            "applied": False,
            "dry_run": True,
            "backup_id": backup_id,
            "source_index": source_index,
            "target_root": str(target),
            "files": plan,
            "would_overwrite": would_overwrite,
            "requires_replace": bool(would_overwrite and not replace),
        }
    if would_overwrite and not replace:
        raise BackupError(
            "既存ファイルを上書きするには --replace が必要です: " + ", ".join(would_overwrite)
        )
    target.mkdir(parents=True, exist_ok=True)
    prepared: list[tuple[Path, Path]] = []
    try:
        for entry, item in zip(selected.get("files") or [], plan, strict=True):
            source = _safe_member(path, str(entry["snapshot"]))
            destination = Path(item["target"])
            destination.parent.mkdir(parents=True, exist_ok=True)
            handle, temp_name = tempfile.mkstemp(prefix=".restore-file-", dir=destination.parent)
            os.close(handle)
            temp_path = Path(temp_name)
            temp_path.unlink()
            try:
                _copy_verified(
                    source,
                    temp_path,
                    expected_size=int(entry["size_bytes"]),
                    expected_sha256=str(entry["sha256"]),
                )
            except Exception:
                temp_path.unlink(missing_ok=True)
                raise
            prepared.append((temp_path, destination))
        _commit_prepared(prepared)
    except Exception as exc:
        for temp_path, _ in prepared:
            temp_path.unlink(missing_ok=True)
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"ファイル復元に失敗しました: {exc}") from exc

    moment = _now_utc(now)
    try:
        _append_history(
            root,
            {
                "timestamp": _iso(moment),
                "action": "restore-files",
                "status": "ok",
                "backup_id": backup_id,
                "source_index": source_index,
                "files": [item["path"] for item in plan],
                "target_root": str(target),
            },
        )
    except OSError as exc:
        raise BackupError(f"復元履歴を保存できません: {exc}") from exc
    return {
        "ok": True,
        "applied": True,
        "dry_run": False,
        "backup_id": backup_id,
        "source_index": source_index,
        "target_root": str(target),
        "files": plan,
    }


def prune_backups(
    settings: Settings,
    *,
    keep_last: int = DEFAULT_KEEP_LAST,
    keep_days: int = DEFAULT_KEEP_DAYS,
    apply: bool = False,
    now: datetime | None = None,
    backup_root: str | Path | None = None,
) -> dict[str, Any]:
    if keep_last < 1:
        raise BackupError("keep_lastは1以上にしてください")
    if keep_days < 1:
        raise BackupError("keep_daysは1以上にしてください")
    moment = _now_utc(now)
    root = _backup_root(settings, backup_root)
    backups = list_backups(settings, limit=100000, backup_root=backup_root)
    keep_ids = {item["backup_id"] for item in backups[:keep_last]}
    cutoff = moment - timedelta(days=keep_days)
    delete_items: list[dict[str, Any]] = []
    keep_items: list[dict[str, Any]] = []
    for item in backups:
        created_at = item.get("created_at")
        try:
            created = datetime.fromisoformat(str(created_at))
        except ValueError:
            keep_items.append(item)
            continue
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if item["backup_id"] in keep_ids or created >= cutoff:
            keep_items.append(item)
        else:
            delete_items.append(item)
    if not apply:
        return {
            "ok": True,
            "applied": False,
            "keep_last": keep_last,
            "keep_days": keep_days,
            "deleted": delete_items,
            "kept": keep_items,
        }

    deleted: list[dict[str, Any]] = []
    errors: list[str] = []
    for item in delete_items:
        path = root / _validate_backup_id(str(item["backup_id"]))
        try:
            if not path.resolve().is_relative_to(root) or not path.is_dir():
                raise BackupError("バックアップディレクトリが不正です")
            shutil.rmtree(path)
            deleted.append(item)
        except (OSError, BackupError) as exc:
            errors.append(f"{item['backup_id']}: {exc}")
    try:
        _append_history(
            root,
            {
                "timestamp": _iso(moment),
                "action": "prune",
                "status": "ok" if not errors else "partial",
                "deleted": [item["backup_id"] for item in deleted],
                "kept": [item["backup_id"] for item in keep_items],
                "errors": errors,
            },
        )
    except OSError as exc:
        errors.append(f"履歴を保存できません: {exc}")
    return {
        "ok": not errors,
        "applied": True,
        "keep_last": keep_last,
        "keep_days": keep_days,
        "deleted": deleted,
        "kept": keep_items,
        "errors": errors,
    }

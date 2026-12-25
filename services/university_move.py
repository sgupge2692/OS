"""大学ファイルの承認付き移動（P2）。

プレビューと承認依頼の作成は読み取り専用で、実ファイルの移動は高リスク承認
（再認証・確認フレーズ・ワンタイムトークン）後の実行時のみ行う。
同名ファイルは上書きせず、途中で失敗した場合は移動済みファイルを元へ戻し、
判断内容をジャーナルへ記録する。
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

from core.config import Settings
from core.gui_write import GuiWriteStore
from core.university_paths import university_root_of
from services.approval_flow import ApprovalFlow
from services.university_organization import (
    UniversityOrganizationError,
    build_university_report,
    report_dir,
    scan_and_write_university_reports,
)

MOVE_KIND = "university.move"
DEFAULT_MOVE_SESSION = "university"
MAX_MOVE_ACTIONS = 200
JOURNAL_FILENAME = "move_journal.jsonl"
FINGERPRINT_FIELDS = (
    "source_root",
    "relative_source",
    "source",
    "destination",
    "proposed_filename",
    "size",
    "sha256",
)


class UniversityMoveError(Exception):
    """大学ファイル移動の検証・実行失敗。"""


def _utc_now(now: datetime | None = None) -> str:
    value = datetime.now(UTC) if now is None else now
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat(timespec="seconds")


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _plan_entries(plan: dict) -> list[dict]:
    moves: list[dict] = []
    for action in plan.get("actions", []):
        if action.get("action") != "move":
            continue
        moves.append(
            {
                "source_root": action.get("source_root"),
                "relative_source": action.get("relative_source"),
                "source": action.get("source"),
                "destination": action.get("destination"),
                "original_filename": action.get("original_filename"),
                "proposed_filename": action.get("proposed_filename"),
                "course": action.get("course"),
                "course_name": action.get("course_name"),
                "lecture_number": action.get("lecture_number"),
                "part_number": action.get("part_number"),
                "academic_year": action.get("academic_year"),
                "artifact_type": action.get("artifact_type"),
                "size": action.get("size"),
                "sha256": action.get("sha256"),
            }
        )
    return moves


def move_plan_fingerprint(moves: list[dict]) -> str:
    bound = [
        {field: item.get(field) for field in FINGERPRINT_FIELDS}
        for item in moves
    ]
    return hashlib.sha256(_canonical(bound).encode("utf-8")).hexdigest()


def build_move_preview(settings: Settings, *, now: datetime | None = None) -> dict:
    """移動対象だけを読み取り専用で抽出し、計画の指紋を付与する。"""
    report = build_university_report(settings, now=now)
    plan = report["plan"]
    moves = _plan_entries(plan)
    counts = plan.get("counts") or {}
    return {
        "schema": "university-org-move-preview-v1",
        "generated_at": _utc_now(now),
        "read_only": True,
        "executed": False,
        "plan_hash": move_plan_fingerprint(moves),
        "move_count": len(moves),
        "review_count": counts.get("review", 0),
        "skip_duplicate_count": counts.get("skip_duplicate", 0),
        "university_root": str(university_root_of(settings)),
        "moves": moves,
        "safety": {
            "overwrite": False,
            "follow_symlinks": False,
            "runs_review_actions": False,
            "max_move_actions": MAX_MOVE_ACTIONS,
            "dry_run_default": True,
        },
        "warnings": [
            "このプレビューは読み取り専用です。実ファイルは変更していません。",
            "実行は高リスク承認（再認証・確認フレーズ・ワンタイムトークン）後のみ可能です。",
            "同名ファイルの上書き、review の実行、シンボリックリンクの追跡は行いません。",
            "途中で失敗した場合は移動済みファイルを元へ戻し、ジャーナルへ記録します。",
        ],
    }


def _store(settings: Settings) -> GuiWriteStore:
    return GuiWriteStore(settings.data_root / "gui_operations.db")


def create_move_request(
    settings: Settings,
    *,
    session_hash: str = DEFAULT_MOVE_SESSION,
    request_id: str | None = None,
    store: GuiWriteStore | None = None,
    flow: ApprovalFlow | None = None,
) -> dict:
    preview = build_move_preview(settings)
    if preview["move_count"] == 0:
        raise UniversityMoveError("移動対象のファイルがありません")
    if preview["move_count"] > MAX_MOVE_ACTIONS:
        raise UniversityMoveError(
            f"一度に移動できる件数の上限を超えています: {preview['move_count']} > {MAX_MOVE_ACTIONS}"
        )
    active_store = store or (flow.store if flow is not None else _store(settings))
    active = flow or ApprovalFlow(settings, store=active_store, dry_run=True)
    detail = active.create(
        MOVE_KIND,
        {"plan_hash": preview["plan_hash"]},
        session_hash,
        request_id=request_id or uuid.uuid4().hex,
    )
    operation_id = detail["operation"]["id"]
    phrase = active_store.set_confirm_phrase(operation_id, session_hash)
    detail["operation_id"] = operation_id
    detail["confirm_phrase"] = phrase
    detail["requires_reauth"] = True
    detail["confirm_phrase_required"] = True
    detail["approval_center"] = f"/write/operations/{operation_id}"
    detail["plan_hash"] = preview["plan_hash"]
    detail["move_count"] = preview["move_count"]
    return detail


def approve_move_request(
    settings: Settings,
    operation_id: str,
    confirm_phrase_value: str,
    *,
    reauthenticated: bool = False,
    session_hash: str = DEFAULT_MOVE_SESSION,
    store: GuiWriteStore | None = None,
) -> dict:
    if not reauthenticated:
        raise UniversityMoveError("高リスク操作の承認には再認証が必要です")
    if not confirm_phrase_value:
        raise UniversityMoveError("確認フレーズを指定してください")
    store = store or _store(settings)
    operation = store.get(operation_id, session_hash)
    if operation is None:
        raise UniversityMoveError("操作が見つかりません")
    if operation.kind != MOVE_KIND:
        raise UniversityMoveError("大学ファイル移動の操作ではありません")
    current = build_move_preview(settings)
    if current["plan_hash"] != operation.payload.get("plan_hash"):
        raise UniversityMoveError(
            "計画が変更されました。再スキャンして新しい承認依頼を作成してください"
        )
    active = ApprovalFlow(settings, store=store, dry_run=True)
    approved, token = active.approve(
        operation_id,
        session_hash,
        operation.payload_hash,
        confirm_phrase_value=confirm_phrase_value,
        reauthenticated=True,
        request_id=f"approve-{operation_id}",
    )
    return {"operation": approved, "approval_token": token}


def execute_move_request(
    settings: Settings,
    operation_id: str,
    approval_token: str,
    *,
    session_hash: str = DEFAULT_MOVE_SESSION,
    store: GuiWriteStore | None = None,
) -> dict:
    store = store or _store(settings)
    operation = store.get(operation_id, session_hash)
    if operation is None:
        raise UniversityMoveError("操作が見つかりません")
    if operation.kind != MOVE_KIND:
        raise UniversityMoveError("大学ファイル移動の操作ではありません")
    active = ApprovalFlow(
        settings, store=store, dry_run=False, university_write=True
    )
    return active.execute(
        operation_id, session_hash, operation.payload_hash, approval_token
    )


def approve_and_execute_moves(
    settings: Settings,
    operation_id: str,
    confirm_phrase_value: str,
    *,
    reauthenticated: bool = False,
    session_hash: str = DEFAULT_MOVE_SESSION,
    store: GuiWriteStore | None = None,
) -> dict:
    approved = approve_move_request(
        settings,
        operation_id,
        confirm_phrase_value,
        reauthenticated=reauthenticated,
        session_hash=session_hash,
        store=store,
    )
    result = execute_move_request(
        settings,
        operation_id,
        approved["approval_token"],
        session_hash=session_hash,
        store=store,
    )
    return {
        "operation_id": operation_id,
        "kind": MOVE_KIND,
        "approved": True,
        "approval_token_consumed": True,
        "operation_status": result.get("status"),
        "execution": result,
    }


def _has_symlink_component(root: Path, target: Path) -> bool:
    try:
        relative = target.relative_to(root)
    except ValueError:
        return True
    if root.is_symlink():
        return True
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _validate_moves(settings: Settings, moves: list[dict]) -> list[str]:
    root = university_root_of(settings)
    errors: list[str] = []
    seen_sources: set[str] = set()
    seen_destinations: set[str] = set()
    for item in moves:
        label = str(item.get("relative_source") or item.get("original_filename") or "?")
        source_raw = item.get("source")
        destination_raw = item.get("destination")
        expected_sha = item.get("sha256")
        if not isinstance(source_raw, str) or not source_raw:
            errors.append(f"{label}: 移動元が不明です")
            continue
        if not isinstance(destination_raw, str) or not destination_raw:
            errors.append(f"{label}: 移動先が不明です")
            continue
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            errors.append(f"{label}: ハッシュが不明です")
            continue
        if source_raw in seen_sources:
            errors.append(f"{label}: 移動元が重複しています")
            continue
        if destination_raw in seen_destinations:
            errors.append(f"{label}: 移動先が重複しています")
            continue
        seen_sources.add(source_raw)
        seen_destinations.add(destination_raw)
        source = Path(source_raw)
        destination = Path(destination_raw)
        if destination == root or _has_symlink_component(root, destination):
            errors.append(f"{label}: 移動先にシンボリックリンクがあるか大学ルート外です")
            continue
        if destination.exists() or destination.is_symlink():
            errors.append(f"{label}: 移動先に同名ファイルが存在します（上書きしない）")
            continue
        if source.is_symlink() or not source.is_file():
            errors.append(f"{label}: 移動元が見つからないか通常ファイルではありません")
            continue
        try:
            stat = source.stat()
        except OSError as exc:
            errors.append(f"{label}: 移動元を確認できません: {exc}")
            continue
        if item.get("size") is not None and stat.st_size != item["size"]:
            errors.append(f"{label}: ファイルサイズが変更されています")
            continue
        try:
            digest = _sha256(source)
        except OSError as exc:
            errors.append(f"{label}: 移動元を読めません: {exc}")
            continue
        if digest != expected_sha:
            errors.append(f"{label}: ファイル内容が変更されています")
    return errors


def _journal_path(settings: Settings) -> Path:
    return report_dir(settings) / JOURNAL_FILENAME


def _append_journal(path: Path, event: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def _ensure_parent(root: Path, destination: Path) -> None:
    parent = destination.parent
    if _has_symlink_component(root, parent):
        raise UniversityMoveError("移動先の親ディレクトリにシンボリックリンクがあります")
    parent.mkdir(parents=True, exist_ok=True)
    if _has_symlink_component(root, parent):
        raise UniversityMoveError("移動先の親ディレクトリにシンボリックリンクがあります")


def _copy_move_no_overwrite(source: Path, destination: Path, sha256: str) -> None:
    tmp = destination.parent / f".{destination.name}.{uuid.uuid4().hex}.part"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out, open(source, "rb") as inp:
            shutil.copyfileobj(inp, out, length=1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        if _sha256(tmp) != sha256:
            raise UniversityMoveError("コピー後のハッシュが一致しません")
        try:
            os.link(tmp, destination)
        except FileExistsError as exc:
            raise UniversityMoveError("移動先に同名ファイルが存在します") from exc
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                raise UniversityMoveError("移動先に同名ファイルが存在します") from exc
            raise
        try:
            os.unlink(source)
        except OSError:
            try:
                os.unlink(destination)
            except OSError:
                pass
            raise
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _move_no_overwrite(source: Path, destination: Path, sha256: str) -> None:
    try:
        os.link(source, destination)
    except FileExistsError as exc:
        raise UniversityMoveError("移動先に同名ファイルが存在します") from exc
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise UniversityMoveError("移動先に同名ファイルが存在します") from exc
        if exc.errno == errno.EXDEV:
            _copy_move_no_overwrite(source, destination, sha256)
            return
        raise
    try:
        os.unlink(source)
    except OSError:
        try:
            os.unlink(destination)
        except OSError:
            pass
        raise


def _rollback(
    moved: list[dict],
    *,
    run_id: str,
    journal_path: Path,
    now: datetime | None = None,
) -> list[dict]:
    results: list[dict] = []
    for entry in reversed(moved):
        source = Path(entry["source"])
        destination = Path(entry["destination"])
        item = {
            "source": entry["source"],
            "destination": entry["destination"],
        }
        try:
            if source.exists() or source.is_symlink():
                raise UniversityMoveError("元のパスに別のファイルが存在します")
            _move_no_overwrite(destination, source, str(entry["sha256"]))
            item["ok"] = True
        except Exception as exc:  # noqa: BLE001 - ロールバック結果を記録する
            item["ok"] = False
            item["error"] = str(exc)
        results.append(item)
        try:
            _append_journal(
                journal_path,
                {
                    "run_id": run_id,
                    "event": "rollback_attempted",
                    **item,
                    "attempted_at": _utc_now(now),
                },
            )
        except OSError:
            pass
    return results


def execute_moves(
    settings: Settings,
    expected_plan_hash: str,
    *,
    operation_id: str | None = None,
    now: datetime | None = None,
) -> dict:
    """承認済みの計画指紋と一致する移動候補だけを実行する。"""
    preview = build_move_preview(settings, now=now)
    if preview["plan_hash"] != expected_plan_hash:
        raise UniversityMoveError(
            "計画が変更されました。再スキャンして新しい承認依頼を作成してください"
        )
    moves = preview["moves"]
    if not moves:
        raise UniversityMoveError("移動対象のファイルがありません")
    if len(moves) > MAX_MOVE_ACTIONS:
        raise UniversityMoveError(
            f"一度に移動できる件数の上限を超えています: {len(moves)} > {MAX_MOVE_ACTIONS}"
        )
    errors = _validate_moves(settings, moves)
    if errors:
        raise UniversityMoveError(
            "移動前の再検証に失敗しました: " + " / ".join(errors[:5])
        )
    root = university_root_of(settings)
    journal = _journal_path(settings)
    run_id = uuid.uuid4().hex
    try:
        _append_journal(
            journal,
            {
                "run_id": run_id,
                "event": "run_started",
                "operation_id": operation_id,
                "move_count": len(moves),
                "plan_hash": expected_plan_hash,
                "created_at": _utc_now(now),
            },
        )
    except OSError as exc:
        raise UniversityMoveError(f"移動ジャーナルを作成できません: {exc}") from exc

    moved: list[dict] = []
    try:
        for item in moves:
            source = Path(str(item["source"]))
            destination = Path(str(item["destination"]))
            _ensure_parent(root, destination)
            _move_no_overwrite(source, destination, str(item["sha256"]))
            entry = {
                "source": str(source),
                "destination": str(destination),
                "sha256": item["sha256"],
                "size": item.get("size"),
                "original_filename": item.get("original_filename"),
                "proposed_filename": item.get("proposed_filename"),
            }
            moved.append(entry)
            _append_journal(
                journal,
                {
                    "run_id": run_id,
                    "event": "file_moved",
                    **entry,
                    "moved_at": _utc_now(now),
                },
            )
    except Exception as exc:  # noqa: BLE001 - 失敗時は必ずロールバックする
        rollback = _rollback(moved, run_id=run_id, journal_path=journal, now=now)
        failed = [item for item in rollback if not item.get("ok")]
        if failed:
            raise UniversityMoveError(
                f"移動に失敗しました: {exc} / "
                f"ロールバック未完了 {len(failed)} 件（ジャーナルを確認してください）"
            ) from exc
        raise UniversityMoveError(
            f"移動に失敗し、{len(rollback)} 件をロールバックしました: {exc}"
        ) from exc

    reports_refreshed = False
    try:
        scan_and_write_university_reports(settings, now=now)
        reports_refreshed = True
    except UniversityOrganizationError:
        reports_refreshed = False
    try:
        _append_journal(
            journal,
            {
                "run_id": run_id,
                "event": "run_completed",
                "moved_count": len(moved),
                "reports_refreshed": reports_refreshed,
                "completed_at": _utc_now(now),
            },
        )
    except OSError:
        pass
    return {
        "run_id": run_id,
        "moved_count": len(moved),
        "moved": moved,
        "rollback": [],
        "journal": str(journal),
        "reports_refreshed": reports_refreshed,
        "university_root": str(root),
        "read_only": False,
        "executed": True,
    }

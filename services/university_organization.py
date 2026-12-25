"""大学ファイルの読み取り専用スキャン・重複検査・整理計画。

実ファイルの移動・削除・リネーム・上書きは一切行わない。書き込むのは
`data_root/university_organization/` 配下の JSON レポートだけ。
シンボリックリンクは辿らず、隠しファイル・ネストした Git リポジトリも除外する。
科目判定は NFKC 正規化と `config/courses.json` を使い、推測しない。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from core.config import Settings
from core.university_paths import (
    STANDARD_SUBDIRS,
    CourseLayout,
    UniversityLayoutError,
    course_dir_for,
    course_subdirs_for,
    load_course_layouts,
    university_root_of,
)
from services.university_naming import build_naming, review_reasons
from skills.university.course_generator import classify_course, normalize

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".m4v", ".webm"}
AUDIO_SUFFIXES = {".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg"}
TRANSCRIPT_SUFFIXES = {".txt", ".srt", ".vtt"}
TOP_LEVEL_MEDIA_SUFFIXES = VIDEO_SUFFIXES | AUDIO_SUFFIXES

SOURCE_PRIORITY = {"university": 0, "legacy": 1, "downloads": 2}
ACTION_ORDER = {"move": 0, "review": 1, "skip_duplicate": 2}
SOURCE_LABELS = {"university": "大学", "legacy": "旧保存", "downloads": "Downloads"}

SCHEMA_PREFIX = "university-org"
OUTPUT_DIR_NAME = "university_organization"
REPORT_FILES = (
    ("manifest", "manifest.json"),
    ("duplicates", "duplicates.json"),
    ("plan", "plan.json"),
)


class UniversityOrganizationError(Exception):
    """読み取り専用スキャン・整理計画の失敗。"""


@dataclass(frozen=True)
class ScanContext:
    settings: Settings
    courses: list[dict]
    layouts: dict[str, CourseLayout]
    files: dict[str, dict]
    roles: dict[str, dict]
    skipped_symlinks: int
    skipped_git_repos: tuple[str, ...]


def _utc_now(now: datetime | None = None) -> str:
    value = datetime.now(UTC) if now is None else now
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat(timespec="seconds")


def _load_courses(settings: Settings) -> list[dict]:
    path = settings.courses_file
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise UniversityOrganizationError(f"科目設定を読めません: {path}: {e}") from e
    courses = data.get("courses") if isinstance(data, dict) else None
    if not isinstance(courses, list):
        raise UniversityOrganizationError(f"科目設定の形式が不正です: {path}")
    return [
        course
        for course in courses
        if isinstance(course, dict)
        and isinstance(course.get("slug"), str)
        and course["slug"].strip()
    ]


def _display_source(entry: dict) -> str:
    root = entry.get("root", "")
    label = SOURCE_LABELS.get(root, root)
    return f"{label}:{entry.get('relative_path', '')}"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _match_course(value: str, courses: list[dict], *, allow_slug: bool = False) -> dict | None:
    if allow_slug:
        for course in courses:
            if course["slug"] == value:
                return course
        key = normalize(value)
        for course in courses:
            if normalize(str(course.get("name", ""))) == key:
                return course
    match = classify_course(value, courses)
    return match.course if match.status == "matched" else None


def _scan_tree(
    root: Path,
    source: str,
    *,
    relative_base: Path | None = None,
    skipped_symlinks: list[int],
    skipped_git_repos: set[str],
) -> list[dict]:
    """root 配下の通常ファイルをメタデータだけ収集する。"""
    if not root.exists():
        return []
    if root.is_symlink():
        skipped_symlinks[0] += 1
        return []
    base = relative_base or root
    entries: list[dict] = []
    if root.is_file():
        try:
            stat = root.stat()
            relative_path = root.relative_to(base).as_posix()
        except (OSError, ValueError):
            return []
        return [
            {
                "root": source,
                "path": str(root),
                "relative_path": relative_path,
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": None,
            }
        ]
    if not root.is_dir():
        return []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current = Path(dirpath)
        kept: list[str] = []
        for dirname in sorted(dirnames):
            if dirname.startswith("."):
                continue
            child = current / dirname
            if child.is_symlink():
                skipped_symlinks[0] += 1
                continue
            if (child / ".git").exists():
                try:
                    skipped_git_repos.add(child.relative_to(base).as_posix())
                except ValueError:
                    skipped_git_repos.add(child.name)
                continue
            kept.append(dirname)
        dirnames[:] = kept

        for filename in sorted(filenames):
            if filename.startswith("."):
                continue
            path = current / filename
            if path.is_symlink():
                skipped_symlinks[0] += 1
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if not path.is_file():
                continue
            try:
                relative_path = path.relative_to(base).as_posix()
            except ValueError:
                relative_path = path.name
            entries.append(
                {
                    "root": source,
                    "path": str(path),
                    "relative_path": relative_path,
                    "size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "sha256": None,
                }
            )
    return entries


def _add_entry(files: dict[str, dict], entry: dict) -> None:
    files.setdefault(entry["path"], entry)


def _scan_downloads(
    settings: Settings,
    courses: list[dict],
    *,
    files: dict[str, dict],
    roles: dict[str, dict],
    skipped_symlinks: list[int],
    skipped_git_repos: set[str],
) -> None:
    root = settings.downloads_dir
    if not root.exists() or root.is_symlink() or not root.is_dir():
        return
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return

    def add_tree(path: Path, *, role: dict) -> None:
        scanned = _scan_tree(
            path,
            "downloads",
            relative_base=root,
            skipped_symlinks=skipped_symlinks,
            skipped_git_repos=skipped_git_repos,
        )
        for entry in scanned:
            _add_entry(files, entry)
            roles[entry["path"]] = role

    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_symlink():
            skipped_symlinks[0] += 1
            continue
        if entry.is_file():
            suffix = entry.suffix.lower()
            if suffix in TOP_LEVEL_MEDIA_SUFFIXES:
                role_kind = "video" if suffix in VIDEO_SUFFIXES else "audio"
                scanned = _scan_tree(
                    entry,
                    "downloads",
                    relative_base=root,
                    skipped_symlinks=skipped_symlinks,
                    skipped_git_repos=skipped_git_repos,
                )
                for item in scanned:
                    _add_entry(files, item)
                    roles[item["path"]] = {"kind": role_kind}
            elif suffix in TRANSCRIPT_SUFFIXES:
                match = classify_course(entry.name, courses)
                if match.status != "matched" or match.course is None:
                    continue
                scanned = _scan_tree(
                    entry,
                    "downloads",
                    relative_base=root,
                    skipped_symlinks=skipped_symlinks,
                    skipped_git_repos=skipped_git_repos,
                )
                for item in scanned:
                    _add_entry(files, item)
                    roles[item["path"]] = {"kind": "transcript"}
            continue

        if not entry.is_dir():
            continue
        if entry.name.lower() == "transcripts":
            if (entry / ".git").exists():
                skipped_git_repos.add(entry.name)
                continue
            try:
                children = sorted(entry.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for child in children:
                if child.name.startswith("."):
                    continue
                if child.is_symlink():
                    skipped_symlinks[0] += 1
                    continue
                if not child.is_dir() or (child / ".git").exists():
                    if (child / ".git").exists():
                        skipped_git_repos.add(child.relative_to(root).as_posix())
                    continue
                course = _match_course(child.name, courses, allow_slug=True)
                if course is None:
                    continue
                add_tree(
                    child,
                    role={
                        "kind": "transcript_dir",
                        "course_slug": course["slug"],
                        "directory": child.name,
                    },
                )
            continue

        course = _match_course(entry.name, courses, allow_slug=True)
        if course is None:
            continue
        add_tree(
            entry,
            role={
                "kind": "course_dir",
                "course_slug": course["slug"],
                "directory": entry.name,
            },
        )


def _scan_context(settings: Settings) -> ScanContext:
    try:
        layouts = load_course_layouts(settings)
    except UniversityLayoutError as e:
        raise UniversityOrganizationError(str(e)) from e
    courses = _load_courses(settings)
    files: dict[str, dict] = {}
    roles: dict[str, dict] = {}
    skipped_symlinks = [0]
    skipped_git_repos: set[str] = set()

    university_root = university_root_of(settings)
    for entry in _scan_tree(
        university_root,
        "university",
        skipped_symlinks=skipped_symlinks,
        skipped_git_repos=skipped_git_repos,
    ):
        _add_entry(files, entry)

    legacy_root = settings.data_root / "university"
    if legacy_root != university_root:
        for entry in _scan_tree(
            legacy_root,
            "legacy",
            skipped_symlinks=skipped_symlinks,
            skipped_git_repos=skipped_git_repos,
        ):
            _add_entry(files, entry)

    _scan_downloads(
        settings,
        courses,
        files=files,
        roles=roles,
        skipped_symlinks=skipped_symlinks,
        skipped_git_repos=skipped_git_repos,
    )
    return ScanContext(
        settings=settings,
        courses=courses,
        layouts=layouts,
        files=files,
        roles=roles,
        skipped_symlinks=skipped_symlinks[0],
        skipped_git_repos=tuple(sorted(skipped_git_repos)),
    )


def _duplicate_report(
    files: dict[str, dict],
    *,
    generated_at: str,
) -> tuple[dict, dict[str, str], list[str]]:
    warnings: list[str] = []
    hashed = 0
    for entry in files.values():
        if entry.get("sha256") is not None:
            hashed += 1
            continue
        path = Path(entry["path"])
        try:
            entry["sha256"] = _sha256(path)
            hashed += 1
        except OSError as e:
            warnings.append(f"ハッシュを計算できません: {entry['relative_path']}: {e}")

    by_hash: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for entry in files.values():
        sha = entry.get("sha256")
        if entry["size"] > 0 and sha:
            by_hash[(entry["size"], sha)].append(entry)

    groups: list[dict] = []
    for (size, sha), entries in by_hash.items():
        if len(entries) < 2:
            continue
        ordered = sorted(entries, key=_retention_key)
        groups.append(
            {
                "sha256": sha,
                "size": size,
                "count": len(ordered),
                "wasted_bytes": size * (len(ordered) - 1),
                "files": [
                    {
                        "root": entry["root"],
                        "path": entry["path"],
                        "relative_path": entry["relative_path"],
                    }
                    for entry in ordered
                ],
            }
        )
    groups.sort(key=lambda g: (-g["wasted_bytes"], g["sha256"]))

    canonical: dict[str, str] = {}
    for group in groups:
        keep = group["files"][0]["path"]
        for item in group["files"][1:]:
            canonical[item["path"]] = keep

    report = {
        "schema": f"{SCHEMA_PREFIX}-duplicates-v1",
        "generated_at": generated_at,
        "read_only": True,
        "executed": False,
        "algorithm": "sha256 for all scanned files (zero-byte files excluded from duplicate groups)",
        "summary": {
            "groups": len(groups),
            "files": sum(group["count"] for group in groups),
            "potential_reclaim_bytes": sum(group["wasted_bytes"] for group in groups),
            "hashed_files": hashed,
        },
        "groups": groups,
        "warnings": warnings,
    }
    return report, canonical, warnings


def _retention_key(entry: dict) -> tuple[int, str, str]:
    return (
        SOURCE_PRIORITY.get(entry["root"], 99),
        entry["relative_path"],
        entry["path"],
    )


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


def _course_by_slug(courses: list[dict], slug: str | None) -> dict | None:
    if not slug:
        return None
    for course in courses:
        if course["slug"] == slug:
            return course
    return None


def _naming_for_entry(
    entry: dict,
    *,
    course: dict | None,
    identifier_source: str | None = None,
) -> dict:
    filename = Path(entry["path"]).name
    suffix = Path(filename).suffix
    source = identifier_source if identifier_source is not None else Path(filename).stem
    return build_naming(
        original_filename=filename,
        identifier_source=source,
        course=course,
        suffix=suffix,
    )


def _propose_destination(
    entry: dict,
    *,
    role: dict | None,
    context: ScanContext,
) -> tuple[str | None, str | None, Path | None, str | None, dict]:
    settings = context.settings
    courses = context.courses
    layouts = context.layouts

    if entry["root"] == "legacy":
        parts = PurePosixPath(entry["relative_path"]).parts
        if not parts:
            naming = _naming_for_entry(entry, course=None)
            return None, None, None, "旧保存先のパスを判定できません", naming
        course = _match_course(parts[0], courses, allow_slug=True)
        if course is None:
            naming = _naming_for_entry(entry, course=None)
            return None, None, None, "旧保存先の科目を判定できません", naming
        slug = course["slug"]
        naming = _naming_for_entry(entry, course=course)
        if len(parts) == 3 and parts[1] in STANDARD_SUBDIRS:
            subdirs = course_subdirs_for(settings, slug, layouts=layouts)
            proposed = naming["proposed_filename"]
            destination = subdirs[parts[1]] / proposed if proposed else None
            return slug, parts[1], destination, None, naming
        try:
            course_dir = course_dir_for(settings, slug, layouts=layouts)
        except UniversityLayoutError:
            course_dir = None
        return (
            slug,
            None,
            course_dir,
            "旧保存先の入れ子構造は移行先の確認が必要",
            naming,
        )

    if entry["root"] == "downloads":
        role = role or {}
        kind = role.get("kind")
        filename = Path(entry["path"]).name
        if kind in {"video", "audio", "transcript"}:
            match = classify_course(entry["relative_path"], courses)
            course = match.course if match.status == "matched" else None
            naming = _naming_for_entry(entry, course=course)
            if course is None:
                return None, None, None, None, naming
            slug = course["slug"]
            subdir_name = {
                "video": "lectures",
                "audio": "audio",
                "transcript": "transcripts",
            }[kind]
            subdirs = course_subdirs_for(settings, slug, layouts=layouts)
            proposed = naming["proposed_filename"]
            destination = subdirs[subdir_name] / proposed if proposed else None
            return slug, subdir_name, destination, None, naming
        if kind == "course_dir":
            slug = str(role.get("course_slug") or "")
            course = _course_by_slug(courses, slug)
            naming = _naming_for_entry(entry, course=course)
            if not slug:
                return None, None, None, "Downloads の科目フォルダを判定できません", naming
            try:
                course_dir = course_dir_for(settings, slug, layouts=layouts)
            except UniversityLayoutError:
                course_dir = None
            return (
                slug,
                "course_dir",
                course_dir,
                "Downloads の科目フォルダは既存資料との統合方針を要確認",
                naming,
            )
        if kind == "transcript_dir":
            slug = str(role.get("course_slug") or "")
            directory_name = str(role.get("directory") or "")
            course = _course_by_slug(courses, slug)
            if not slug or not directory_name:
                naming = _naming_for_entry(entry, course=course)
                return None, None, None, "Transcripts の科目フォルダを判定できません", naming
            subdirs = course_subdirs_for(settings, slug, layouts=layouts)
            naming = _naming_for_entry(
                entry,
                course=course,
                identifier_source=directory_name,
            )
            if filename.lower() in {"transcript.txt", "transcript.srt", "transcript.vtt"}:
                proposed = naming["proposed_filename"]
                destination = subdirs["transcripts"] / proposed if proposed else None
                return slug, "transcripts", destination, None, naming
            return (
                slug,
                "transcripts",
                None,
                "Transcripts 内のファイル名を判定できません",
                naming,
            )
    naming = _naming_for_entry(entry, course=None)
    return None, None, None, "整理対象の種別を判定できません", naming


def _destination_conflict(
    destination: Path,
    settings: Settings,
    *,
    original_filename: str,
) -> str | None:
    root = university_root_of(settings)
    if _has_symlink_component(root, destination):
        return "移動先にシンボリックリンクがあります"
    if destination.exists() or destination.is_symlink():
        return "移動先に同名ファイルが存在（上書きしない）"
    original_path = destination.parent / original_filename
    if original_path != destination and (original_path.exists() or original_path.is_symlink()):
        return "移動先に同名の元ファイルが存在（上書きしない）"
    return None


def _build_plan(
    context: ScanContext,
    *,
    generated_at: str,
    duplicate_canonical: dict[str, str],
) -> dict:
    settings = context.settings
    actions: list[dict] = []
    reserved_destinations: dict[str, str] = {}
    for entry in sorted(
        context.files.values(),
        key=lambda e: (SOURCE_PRIORITY.get(e["root"], 99), e["relative_path"], e["path"]),
    ):
        if entry["root"] == "university":
            continue
        path = entry["path"]
        role = context.roles.get(path)
        slug, subdir, destination, structural_reason, naming = _propose_destination(
            entry, role=role, context=context
        )

        canonical_path = duplicate_canonical.get(path)
        review_field_keys = list(naming["review_fields"])
        plan_review_reasons: list[str] = []
        review_required = False
        if canonical_path and canonical_path != path:
            keep = context.files.get(canonical_path, {"root": "", "relative_path": canonical_path})
            action = "skip_duplicate"
            reason = f"重複のためスキップ（保持: {_display_source(keep)}）"
        else:
            if structural_reason:
                plan_review_reasons.append(structural_reason)
                if "structure" not in review_field_keys:
                    review_field_keys.append("structure")
            for item in review_reasons(naming["review_fields"]):
                if item not in plan_review_reasons:
                    plan_review_reasons.append(item)

            if (
                destination is not None
                and naming["proposed_filename"] is not None
                and destination.name == naming["proposed_filename"]
            ):
                conflict = _destination_conflict(
                    destination,
                    settings,
                    original_filename=naming["original_filename"],
                )
                destination_key = str(destination)
                if conflict is None and destination_key in reserved_destinations:
                    conflict = (
                        "移動先が別の移動候補と重複（上書きしない）: "
                        f"{reserved_destinations[destination_key]}"
                    )
                if conflict is not None:
                    plan_review_reasons.append(conflict)
                    if "destination_conflict" not in review_field_keys:
                        review_field_keys.append("destination_conflict")

            if plan_review_reasons:
                action = "review"
                review_required = True
                reason = " / ".join(plan_review_reasons)
            elif destination is None:
                action = "review"
                review_required = True
                reason = "移動先を判定できません"
            else:
                action = "move"
                reason = "移動計画（未実行）"
                reserved_destinations[str(destination)] = _display_source(entry)

        actions.append(
            {
                "action": action,
                "source_root": entry["root"],
                "source": path,
                "source_path": path,
                "relative_source": entry["relative_path"],
                "size": entry["size"],
                "sha256": entry.get("sha256"),
                "course": slug or naming["course"],
                "course_name": naming["course_name"],
                "subdir": subdir,
                "destination": str(destination) if destination is not None else None,
                "destination_path": str(destination) if destination is not None else None,
                "original_filename": naming["original_filename"],
                "proposed_filename": naming["proposed_filename"],
                "lecture_number": naming["lecture_number"],
                "part_number": naming["part_number"],
                "academic_year": naming["academic_year"],
                "artifact_type": naming["artifact_type"],
                "review_required": review_required,
                "review_fields": review_field_keys,
                "review_reasons": plan_review_reasons,
                "reason": reason,
            }
        )

    actions.sort(
        key=lambda a: (
            ACTION_ORDER[a["action"]],
            SOURCE_PRIORITY.get(a["source_root"], 99),
            a["relative_source"],
        )
    )
    counts = {
        "move": sum(1 for action in actions if action["action"] == "move"),
        "review": sum(1 for action in actions if action["action"] == "review"),
        "skip_duplicate": sum(1 for action in actions if action["action"] == "skip_duplicate"),
        "total": len(actions),
    }
    return {
        "schema": f"{SCHEMA_PREFIX}-plan-v1",
        "generated_at": generated_at,
        "read_only": True,
        "executed": False,
        "university_root": str(university_root_of(settings)),
        "downloads_dir": str(settings.downloads_dir),
        "legacy_root": (
            str(settings.data_root / "university")
            if settings.data_root / "university" != university_root_of(settings)
            else None
        ),
        "counts": counts,
        "actions": actions,
        "notes": [
            "この計画は読み取り専用のプレビューです。移動・削除・リネームは実行していません。",
            "移動は承認後に行い、同名ファイルの上書きやシンボリックリンクの追跡は行いません。",
            "講義回・Part・年度・科目は明示情報だけを使い、不明な項目は review にしています。",
        ],
    }


def _manifest_file(entry: dict, action: dict | None) -> dict:
    item = dict(entry)
    if action is not None:
        item.update(
            {
                "original_filename": action.get("original_filename"),
                "proposed_filename": action.get("proposed_filename"),
                "course": action.get("course"),
                "course_name": action.get("course_name"),
                "lecture_number": action.get("lecture_number"),
                "part_number": action.get("part_number"),
                "academic_year": action.get("academic_year"),
                "artifact_type": action.get("artifact_type"),
                "source_path": entry["path"],
                "destination_path": action.get("destination"),
                "review_required": bool(action.get("review_required")),
                "review_fields": list(action.get("review_fields") or []),
            }
        )
        return item
    item.update(
        {
            "original_filename": Path(entry["path"]).name,
            "proposed_filename": None,
            "course": None,
            "course_name": None,
            "lecture_number": None,
            "part_number": None,
            "academic_year": None,
            "artifact_type": None,
            "source_path": entry["path"],
            "destination_path": entry["path"],
            "review_required": False,
            "review_fields": [],
        }
    )
    return item


def build_university_report(
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict:
    """スキャン・重複レポート・整理計画をメモリ上で作成する（書き込みなし）。"""
    generated_at = _utc_now(now)
    context = _scan_context(settings)
    duplicates, canonical, warnings = _duplicate_report(
        context.files, generated_at=generated_at
    )
    plan = _build_plan(context, generated_at=generated_at, duplicate_canonical=canonical)
    action_by_source = {action["source"]: action for action in plan["actions"]}
    manifest_files = [
        _manifest_file(entry, action_by_source.get(entry["path"]))
        for entry in sorted(
            context.files.values(),
            key=lambda e: (SOURCE_PRIORITY.get(e["root"], 99), e["relative_path"]),
        )
    ]
    by_root = {name: 0 for name in SOURCE_PRIORITY}
    for entry in manifest_files:
        by_root[entry["root"]] = by_root.get(entry["root"], 0) + 1
    manifest = {
        "schema": f"{SCHEMA_PREFIX}-manifest-v1",
        "generated_at": generated_at,
        "read_only": True,
        "executed": False,
        "university_root": str(university_root_of(settings)),
        "downloads_dir": str(settings.downloads_dir),
        "legacy_root": (
            str(settings.data_root / "university")
            if settings.data_root / "university" != university_root_of(settings)
            else None
        ),
        "summary": {
            "files": len(manifest_files),
            "bytes": sum(entry["size"] for entry in manifest_files),
            "by_root": by_root,
            "skipped_symlinks": context.skipped_symlinks,
            "skipped_git_repos": list(context.skipped_git_repos),
        },
        "files": manifest_files,
        "warnings": warnings,
    }
    return {"manifest": manifest, "duplicates": duplicates, "plan": plan}


def report_dir(settings: Settings, out_dir: Path | None = None) -> Path:
    if out_dir is None:
        return settings.data_root / OUTPUT_DIR_NAME
    return Path(out_dir).expanduser().resolve()


def write_university_reports(
    settings: Settings,
    report: dict,
    *,
    out_dir: Path | None = None,
) -> dict[str, Path]:
    """レポート JSON だけを書き出す。元データのフォルダには書き込まない。"""
    target = report_dir(settings, out_dir)
    target_resolved = target.resolve(strict=False)
    for forbidden in (university_root_of(settings), settings.downloads_dir, settings.data_root / "university"):
        forbidden_resolved = forbidden.resolve(strict=False)
        if target_resolved == forbidden_resolved or forbidden_resolved in target_resolved.parents:
            raise UniversityOrganizationError(
                f"レポート出力先に元データのフォルダは指定できません: {target}"
            )
    try:
        target.mkdir(parents=True, exist_ok=True)
        written: dict[str, Path] = {}
        for key, filename in REPORT_FILES:
            payload = report[key]
            path = target / filename
            tmp = target / f".{filename}.part"
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            tmp.replace(path)
            written[key] = path
    except OSError as e:
        raise UniversityOrganizationError(f"レポートを書き込めません: {target}: {e}") from e
    return written


def scan_and_write_university_reports(
    settings: Settings,
    *,
    out_dir: Path | None = None,
    now: datetime | None = None,
) -> tuple[dict, dict[str, Path]]:
    report = build_university_report(settings, now=now)
    written = write_university_reports(settings, report, out_dir=out_dir)
    return report, written


def load_saved_report(settings: Settings, *, out_dir: Path | None = None) -> dict | None:
    base = report_dir(settings, out_dir)
    report: dict = {}
    for key, filename in REPORT_FILES:
        path = base / filename
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        report[key] = data
    if not isinstance(report["plan"].get("actions"), list):
        return None
    return report


def load_saved_plan(settings: Settings, *, out_dir: Path | None = None) -> dict | None:
    report = load_saved_report(settings, out_dir=out_dir)
    return report["plan"] if report else None

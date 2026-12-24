"""大学データの科目別保存先を解決する。

`config/university_layout.json` がある場合は、科目 slug を既存の科目フォルダへ
対応付ける。対応表がない科目は従来どおり `<university_root>/<slug>` を使う。
ここではディレクトリを作成せず、パス解決と安全検証だけを行う。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from core.config import Settings

LAYOUT_RELATIVE_PATH = Path("config") / "university_layout.json"
STANDARD_SUBDIRS = (
    "lectures",
    "audio",
    "transcripts",
    "notes",
    "assignments",
    "anki",
    "exams",
)


class UniversityLayoutError(Exception):
    """科目フォルダ対応表の読み込み・検証の失敗。"""


@dataclass(frozen=True)
class CourseLayout:
    slug: str
    relative_dir: str
    subdirs: dict[str, str] = field(default_factory=dict)


def university_root_of(settings: Settings) -> Path:
    return settings.university_root or (settings.data_root / "university")


def layout_path(settings: Settings) -> Path:
    return settings.repo_root / LAYOUT_RELATIVE_PATH


def _validate_relative(value: str, *, label: str) -> str:
    raw = value.strip()
    if not raw:
        raise UniversityLayoutError(f"{label} が空です")
    if "\\" in raw or raw.startswith("/"):
        raise UniversityLayoutError(f"{label} は相対パスにしてください: {value}")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise UniversityLayoutError(f"{label} に不正なパス要素があります: {value}")
    return raw


def _safe_join(root: Path, relative: str, *, label: str) -> Path:
    relative = _validate_relative(relative, label=label)
    candidate = root
    for part in relative.split("/"):
        candidate = candidate / part
        if candidate.is_symlink():
            raise UniversityLayoutError(f"{label} にシンボリックリンクは使えません: {candidate}")
    root_resolved = root.resolve(strict=False)
    resolved = candidate.resolve(strict=False)
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise UniversityLayoutError(f"{label} が大学ルートの外を指しています: {relative}")
    return candidate


def load_course_layouts(settings: Settings) -> dict[str, CourseLayout]:
    path = layout_path(settings)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise UniversityLayoutError(f"科目フォルダ対応表を読めません: {path}: {e}") from e
    if not isinstance(data, dict):
        raise UniversityLayoutError(f"科目フォルダ対応表の形式が不正です: {path}")
    courses = data.get("courses")
    if not isinstance(courses, dict):
        raise UniversityLayoutError(f"科目フォルダ対応表に courses がありません: {path}")

    layouts: dict[str, CourseLayout] = {}
    for slug, value in courses.items():
        if not isinstance(slug, str) or not slug.strip():
            raise UniversityLayoutError(f"科目 slug が不正です: {path}")
        if "/" in slug or "\\" in slug or slug in {".", ".."}:
            raise UniversityLayoutError(f"科目 slug が不正です: {slug}")
        if not isinstance(value, dict):
            raise UniversityLayoutError(f"科目設定が不正です: {slug}")
        relative_dir = _validate_relative(str(value.get("relative_dir", "")), label=slug)
        subdirs: dict[str, str] = {}
        raw_subdirs = value.get("subdirs")
        if raw_subdirs is not None:
            if not isinstance(raw_subdirs, dict):
                raise UniversityLayoutError(f"subdirs が不正です: {slug}")
            for name, target in raw_subdirs.items():
                if name not in STANDARD_SUBDIRS:
                    raise UniversityLayoutError(f"未知のサブフォルダです: {slug}.{name}")
                subdirs[name] = _validate_relative(str(target), label=f"{slug}.{name}")
        layouts[slug] = CourseLayout(slug=slug, relative_dir=relative_dir, subdirs=subdirs)
    return layouts


def _course_dir(
    settings: Settings,
    slug: str,
    layouts: dict[str, CourseLayout] | None,
) -> Path:
    slug = _validate_relative(slug, label="slug")
    root = university_root_of(settings)
    layouts = load_course_layouts(settings) if layouts is None else layouts
    layout = layouts.get(slug)
    if layout is None:
        return _safe_join(root, slug, label=slug)
    return _safe_join(root, layout.relative_dir, label=slug)


def course_dir_for(
    settings: Settings,
    slug: str,
    *,
    layouts: dict[str, CourseLayout] | None = None,
) -> Path:
    return _course_dir(settings, slug, layouts)


def course_subdirs_for(
    settings: Settings,
    slug: str,
    *,
    layouts: dict[str, CourseLayout] | None = None,
) -> dict[str, Path]:
    layouts = load_course_layouts(settings) if layouts is None else layouts
    course_dir = _course_dir(settings, slug, layouts)
    layout = layouts.get(slug)
    configured = layout.subdirs if layout else {}
    return {
        name: _safe_join(course_dir, configured.get(name, name), label=f"{slug}.{name}")
        for name in STANDARD_SUBDIRS
    }


def course_subdir_for(
    settings: Settings,
    slug: str,
    name: str,
    *,
    layouts: dict[str, CourseLayout] | None = None,
) -> Path:
    if name not in STANDARD_SUBDIRS:
        raise UniversityLayoutError(f"未知のサブフォルダです: {name}")
    return course_subdirs_for(settings, slug, layouts=layouts)[name]

#!/usr/bin/env python3
"""Course Generator (v3)

科目フォルダを標準構成で作成し、config/courses.json に科目名とフォルダ名を登録する。
登録済みの科目は、ファイル名から判定できる(--resolve)。

判定は config/courses.json の filename_patterns を優先する。パターンはファイル名の
先頭一致で、科目名のあとに「第1回」「_2」「 2」「(1)」のような区切りが続く場合だけ
一致とする。複数の科目に一致した場合は推測せず ambiguous(保留) とする。

使い方:
    python3 skills/university/course_generator.py "マルチメディア情報処理"
        → フォルダ名を聞かれる(科目ごとに初回のみ)
    python3 skills/university/course_generator.py "機械学習" --slug machine_learning
    python3 skills/university/course_generator.py "機械学習" --pattern "機械学習" --pattern "ML"
    python3 skills/university/course_generator.py --resolve "マルチメディア情報処理第２回.mp4"
        → 該当する科目のフォルダ名を表示(見つからなければ終了コード 1)
    python3 skills/university/course_generator.py --resolve "Tp9-2026-3.mp4" --json
"""

import argparse
import json
import re
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import ConfigError, load_settings  # noqa: E402
from core.university_paths import (  # noqa: E402
    UniversityLayoutError,
    course_dir_for,
    course_subdirs_for,
)

SUBDIRS = [
    "lectures",
    "audio",
    "transcripts",
    "notes",
    "assignments",
    "anki",
    "exams",
]

# skills/university/course_generator.py -> リポジトリルート
REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_DIR = REPO_ROOT / "data" / "university"
COURSES_FILE = REPO_ROOT / "config" / "courses.json"

SLUG_RE = re.compile(r"[a-z0-9_]+")
# 科目名・パターンのあとに続いてよい文字(「第1回」「_2」「 2」「(1)」など)
BOUNDARY_CHARS = set(" \t_-([{#【「:：")


@dataclass
class CourseMatch:
    """ファイル名の科目判定結果。"""

    status: str  # "matched" | "unknown" | "ambiguous"
    course: dict | None = None
    candidates: list[dict] = field(default_factory=list)
    matched_pattern: str | None = None


def normalize(s: str) -> str:
    """全角・半角の違いをそろえる(「第１回」と「第1回」を同じに扱う)。"""
    return unicodedata.normalize("NFKC", s).strip()


def load_courses() -> list[dict]:
    if not COURSES_FILE.exists():
        return []
    with open(COURSES_FILE, encoding="utf-8") as f:
        return json.load(f)["courses"]


def save_courses(courses: list[dict]) -> None:
    COURSES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = COURSES_FILE.with_suffix(".json.part")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"courses": courses}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(COURSES_FILE)


def find_course(name: str, courses: list[dict]) -> dict | None:
    key = normalize(name)
    for c in courses:
        if normalize(c["name"]) == key:
            return c
    return None


def course_patterns(course: dict) -> list[str]:
    """科目の判定パターン。filename_patterns がなければ科目名を使う。"""
    raw = course.get("filename_patterns") or [course["name"]]
    patterns = []
    for p in raw:
        n = normalize(str(p))
        if n and n not in patterns:
            patterns.append(n)
    return patterns


def is_boundary(prev: str, nxt: str) -> bool:
    """パターンの直後の文字が科目名の区切りとして妥当か。

    "Tp3" が "Tp30" に一致しないよう、パターン末尾が数字のときは
    次の文字も数字なら区切りとみなさない。
    """
    if nxt in BOUNDARY_CHARS or nxt == "第":
        return True
    if nxt.isdigit():
        return not prev.isdigit()
    return False


def pattern_matches(stem: str, pattern: str) -> bool:
    if not stem.startswith(pattern):
        return False
    rest = stem[len(pattern):]
    if not rest:
        return True
    return is_boundary(pattern[-1], rest[0])


def classify_course(filename: str, courses: list[dict] | None = None) -> CourseMatch:
    """ファイル名から科目を判定する。推測せず、曖昧なら ambiguous を返す。"""
    courses = load_courses() if courses is None else courses
    stem = normalize(Path(filename).stem)

    matched: dict[str, tuple[dict, str]] = {}
    for c in courses:
        best: str | None = None
        for p in course_patterns(c):
            if pattern_matches(stem, p) and (best is None or len(p) > len(best)):
                best = p
        if best is not None:
            matched[c["slug"]] = (c, best)

    if not matched:
        return CourseMatch(status="unknown")

    if len(matched) > 1:
        candidates = [c for c, _ in matched.values()]
        return CourseMatch(status="ambiguous", candidates=candidates)

    course, pattern = next(iter(matched.values()))
    return CourseMatch(
        status="matched",
        course=course,
        candidates=[course],
        matched_pattern=pattern,
    )


def resolve_course(filename: str, courses: list[dict] | None = None) -> dict | None:
    """ファイル名から科目を判定する。曖昧・不明なら None(推測しない)。"""
    match = classify_course(filename, courses)
    return match.course if match.status == "matched" else None


def to_slug(name: str) -> str:
    """ASCII の科目名を machine_learning 形式に変換する(日本語は空になる)。"""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def decide_slug(name: str, courses: list[dict], slug_arg: str | None) -> tuple[str, bool]:
    """フォルダ名を決める。戻り値は (slug, 登録済みかどうか)。"""
    registered = find_course(name, courses)
    if registered:
        if slug_arg and slug_arg != registered["slug"]:
            raise ValueError(f"'{name}' は既に '{registered['slug']}' として登録されています")
        return registered["slug"], True

    slug = slug_arg or to_slug(name)
    if not slug:
        if not sys.stdin.isatty():
            raise ValueError("フォルダ名を決められません。--slug machine_learning のように指定してください")
        slug = input("フォルダ名(英数字とアンダースコア): ").strip()

    if not SLUG_RE.fullmatch(slug):
        raise ValueError(f"フォルダ名は英数字とアンダースコアだけにしてください: '{slug}'")
    if any(c["slug"] == slug for c in courses):
        raise ValueError(f"フォルダ名 '{slug}' は別の科目で使われています")
    return slug, False


def _add_patterns(course: dict, patterns: list[str] | None) -> list[str]:
    """既存科目にパターンを追加し、追加したものを返す。"""
    if not patterns:
        return []
    current = course.get("filename_patterns")
    if current is None:
        current = [course["name"]]
    added = []
    for p in patterns:
        n = normalize(p)
        if n and n not in [normalize(str(x)) for x in current]:
            current.append(n)
            added.append(n)
    if added:
        course["filename_patterns"] = current
    return added


def _configured_course_paths(slug: str) -> tuple[Path, dict[str, Path]] | None:
    try:
        settings = load_settings()
    except (ConfigError, UniversityLayoutError):
        return None
    return (
        course_dir_for(settings, slug),
        course_subdirs_for(settings, slug),
    )


def create_course(
    name: str,
    slug_arg: str | None = None,
    patterns: list[str] | None = None,
    *,
    course_paths_resolver: Callable[[str], tuple[Path, dict[str, Path]] | None] | None = None,
) -> tuple[Path, list[str], bool, list[str]]:
    """科目フォルダを作り、未登録なら courses.json に登録する。

    既にあるフォルダや中身には触れず、足りないサブフォルダだけを作る。
    戻り値は (科目フォルダ, 新しく作ったサブフォルダ, 新しく登録したか, 追加したパターン)。
    """
    courses = load_courses()
    slug, registered = decide_slug(name, courses, slug_arg)

    resolved = course_paths_resolver(slug) if course_paths_resolver else None
    if resolved is None:
        course_dir = BASE_DIR / slug
        subdirs = {sub: course_dir / sub for sub in SUBDIRS}
    else:
        course_dir, subdirs = resolved

    created = []
    for sub in SUBDIRS:
        d = subdirs[sub]
        if not d.exists():
            d.mkdir(parents=True)
            # 空フォルダもGitで追跡できるようにする
            (d / ".gitkeep").touch()
            created.append(sub)

    newly_registered = False
    added_patterns: list[str] = []
    if registered:
        course = find_course(name, courses)
        assert course is not None
        added_patterns = _add_patterns(course, patterns)
        if added_patterns:
            save_courses(courses)
    else:
        course = {"name": name, "slug": slug}
        if patterns:
            course["filename_patterns"] = [normalize(p) for p in patterns if normalize(p)]
        courses.append(course)
        save_courses(courses)
        newly_registered = True

    return course_dir, created, newly_registered, added_patterns


def _print_match(match: CourseMatch, filename: str, as_json: bool) -> int:
    if as_json:
        payload = {
            "status": match.status,
            "filename": filename,
            "slug": match.course["slug"] if match.course else None,
            "name": match.course["name"] if match.course else None,
            "matched_pattern": match.matched_pattern,
            "candidates": [
                {"slug": c["slug"], "name": c["name"]} for c in match.candidates
            ],
        }
        print(json.dumps(payload, ensure_ascii=False))
    elif match.status == "matched":
        assert match.course is not None
        print(match.course["slug"])
    elif match.status == "ambiguous":
        names = ", ".join(f"{c['name']}({c['slug']})" for c in match.candidates)
        print(f"科目を特定できません(複数一致): {filename} → {names}", file=sys.stderr)
    else:
        print(f"該当する科目がありません: {filename}", file=sys.stderr)
    return 0 if match.status == "matched" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="科目フォルダの作成・登録と、ファイル名からの科目判定")
    parser.add_argument("name", nargs="?", help="科目名(例: 'マルチメディア情報処理')")
    parser.add_argument("--slug", help="フォルダ名(英数字とアンダースコア)。省略すると聞かれる")
    parser.add_argument("--pattern", action="append", help="科目判定パターン(複数指定可)")
    parser.add_argument("--resolve", metavar="FILENAME", help="ファイル名から科目を判定し、フォルダ名を表示する")
    parser.add_argument("--json", action="store_true", help="--resolve の結果を JSON で出力する")
    args = parser.parse_args()

    if args.resolve:
        return _print_match(classify_course(args.resolve), args.resolve, args.json)

    if not args.name:
        parser.error("科目名を指定してください(または --resolve を使ってください)")

    try:
        course_dir, created, newly_registered, added_patterns = create_course(
            args.name,
            args.slug,
            args.pattern,
            course_paths_resolver=_configured_course_paths,
        )
    except (ValueError, UniversityLayoutError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1

    if created or newly_registered or added_patterns:
        print(f"作成しました: {course_dir}")
        for sub in created:
            print(f"  ├ {sub}/")
        if newly_registered:
            print(f"登録しました: {COURSES_FILE.relative_to(REPO_ROOT)}")
        for p in added_patterns:
            print(f"パターンを追加しました: {p}")
    else:
        print(f"変更なし: 既に作成・登録済みです: {course_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

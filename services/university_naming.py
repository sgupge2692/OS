"""大学ファイルの命名規則と命名情報の判定。

講義回・Part・年度・科目はファイル名やディレクトリ名の明示情報だけを使い、
推測しない。不足・不明な項目は review_fields に残して移動候補にしない。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from skills.university.course_generator import normalize

ARTIFACT_LABELS = {
    "video": "",
    "audio": "音声",
    "transcript": "文字起こし",
    "subtitle": "字幕",
}

SUFFIX_TO_ARTIFACT = {
    ".mp4": "video",
    ".mov": "video",
    ".mkv": "video",
    ".m4v": "video",
    ".webm": "video",
    ".m4a": "audio",
    ".mp3": "audio",
    ".wav": "audio",
    ".aac": "audio",
    ".flac": "audio",
    ".ogg": "audio",
    ".txt": "transcript",
    ".srt": "subtitle",
    ".vtt": "subtitle",
}

REVIEW_FIELD_LABELS = {
    "course": "科目",
    "lecture_number": "講義回",
    "part_number": "Part",
    "academic_year": "年度",
    "artifact_type": "資料種類",
    "destination_conflict": "同名衝突",
    "structure": "構造・種別",
}

REVIEW_REASON_BY_FIELD = {
    "course": "科目を判定できません",
    "lecture_number": "講義回を判定できません",
    "part_number": "Partを判定できません",
    "academic_year": "年度を判定できません",
    "artifact_type": "資料種類を判定できません",
}

TP_PATTERN = re.compile(
    r"^Tp(?P<lecture>\d+)"
    r"(?:[ _-]+(?P<year>\d{4}))?"
    r"(?:[ _-]+(?P<part>part[ _-]*\d+|\d+|video|動画))?$",
    re.IGNORECASE,
)
LECTURE_PATTERN = re.compile(r"第(?P<lecture>\d+)回")
PART_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])Part[ _-]*(?P<part>\d+)(?!\d)", re.IGNORECASE
)
TP_PART_PATTERN = re.compile(r"Part[ _-]*(?P<part>\d+)", re.IGNORECASE)
YEAR_PATTERN = re.compile(
    r"(?<![0-9A-Za-z])(?<!第)(?P<year>20\d{2})(?:年度)?(?![0-9A-Za-z])"
)


@dataclass(frozen=True)
class Identifier:
    lecture_number: int | None
    part_number: int | None
    academic_year: int | None


def _positive_int(value: str | None) -> int | None:
    if value is None:
        return None
    number = int(value)
    return number if number > 0 else None


def parse_identifier(value: str) -> Identifier:
    """ファイル名またはディレクトリ名から明示された講義回・年度・Partを読む。"""
    text = normalize(value)
    match = TP_PATTERN.fullmatch(text)
    if match:
        part_raw = match.group("part")
        part = None
        if part_raw is not None:
            if part_raw.isdigit():
                part = _positive_int(part_raw)
            else:
                part_match = TP_PART_PATTERN.fullmatch(part_raw)
                if part_match:
                    part = _positive_int(part_match.group("part"))
        return Identifier(
            lecture_number=_positive_int(match.group("lecture")),
            part_number=part,
            academic_year=_positive_int(match.group("year")),
        )

    lecture_match = LECTURE_PATTERN.search(text)
    part_match = PART_PATTERN.search(text)
    year_match = YEAR_PATTERN.search(text)
    return Identifier(
        lecture_number=_positive_int(lecture_match.group("lecture")) if lecture_match else None,
        part_number=_positive_int(part_match.group("part")) if part_match else None,
        academic_year=_positive_int(year_match.group("year")) if year_match else None,
    )


def artifact_type_for_suffix(suffix: str) -> str | None:
    return SUFFIX_TO_ARTIFACT.get(suffix.lower())


def _safe_course_name(name: str) -> str:
    value = normalize(name)
    value = re.sub(r"[\\/\x00-\x1f]", "_", value).strip()
    return value


def _format_proposed_filename(
    *,
    course_name: str,
    lecture_number: int,
    part_number: int,
    academic_year: int,
    artifact_type: str,
    suffix: str,
) -> str:
    del academic_year
    label = ARTIFACT_LABELS.get(artifact_type)
    if label is None:
        raise ValueError(f"未対応の資料種類です: {artifact_type}")
    stem = f"{course_name}_第{lecture_number:02d}回_Part{part_number:02d}"
    if label:
        stem = f"{stem}_{label}"
    return f"{stem}{suffix.lower()}"


def build_naming(
    *,
    original_filename: str,
    identifier_source: str,
    course: dict | None,
    suffix: str,
) -> dict:
    """命名情報と提案ファイル名を返す。必須項目が欠ける場合は提案名を None にする。"""
    artifact_type = artifact_type_for_suffix(suffix)
    identifier = parse_identifier(identifier_source)
    course_name = None
    if course is not None and isinstance(course.get("name"), str):
        course_name = _safe_course_name(course["name"]) or None

    lecture_number = identifier.lecture_number
    part_number = identifier.part_number
    academic_year = identifier.academic_year

    review_fields: list[str] = []
    if course is None or not course_name:
        review_fields.append("course")
    if lecture_number is None:
        review_fields.append("lecture_number")
    if part_number is None:
        review_fields.append("part_number")
    if academic_year is None:
        review_fields.append("academic_year")
    if artifact_type is None:
        review_fields.append("artifact_type")

    proposed_filename = None
    if not review_fields:
        assert course is not None and course_name is not None
        assert artifact_type is not None
        proposed_filename = _format_proposed_filename(
            course_name=course_name,
            lecture_number=lecture_number,
            part_number=part_number,
            academic_year=academic_year,
            artifact_type=artifact_type,
            suffix=suffix,
        )

    return {
        "original_filename": original_filename,
        "proposed_filename": proposed_filename,
        "course": course["slug"] if course is not None else None,
        "course_name": course_name,
        "lecture_number": lecture_number,
        "part_number": part_number,
        "academic_year": academic_year,
        "artifact_type": artifact_type,
        "review_fields": review_fields,
    }


def review_reasons(review_fields: list[str] | tuple[str, ...]) -> list[str]:
    reasons: list[str] = []
    for field in review_fields:
        reason = REVIEW_REASON_BY_FIELD.get(field)
        if reason and reason not in reasons:
            reasons.append(reason)
    return reasons

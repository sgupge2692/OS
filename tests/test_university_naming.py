from __future__ import annotations

from services.university_naming import build_naming, parse_identifier

COURSE = {"name": "オペレーティングシステム", "slug": "operating_system"}


def test_parse_identifier_from_tp_name():
    identifier = parse_identifier("Tp11-2020-1")
    assert identifier.lecture_number == 11
    assert identifier.academic_year == 2020
    assert identifier.part_number == 1


def test_parse_identifier_from_unified_name():
    identifier = parse_identifier("オペレーティングシステム_第3回_Part02_字幕")
    assert identifier.lecture_number == 3
    assert identifier.part_number == 2
    assert identifier.academic_year is None


def test_parse_identifier_does_not_guess_non_numeric_part():
    identifier = parse_identifier("Tp7 2020 Video")
    assert identifier.lecture_number == 7
    assert identifier.academic_year == 2020
    assert identifier.part_number is None


def test_build_naming_marks_missing_fields_as_review():
    naming = build_naming(
        original_filename="Tp7 2020 Video.mp4",
        identifier_source="Tp7 2020 Video",
        course=COURSE,
        suffix=".mp4",
    )
    assert naming["proposed_filename"] is None
    assert naming["review_fields"] == ["part_number"]


def test_build_naming_formats_video_and_derived_artifacts():
    video = build_naming(
        original_filename="Tp11-2026-3.mp4",
        identifier_source="Tp11-2026-3",
        course=COURSE,
        suffix=".mp4",
    )
    txt = build_naming(
        original_filename="transcript.txt",
        identifier_source="Tp11-2026-3",
        course=COURSE,
        suffix=".txt",
    )
    srt = build_naming(
        original_filename="transcript.srt",
        identifier_source="Tp11-2026-3",
        course=COURSE,
        suffix=".srt",
    )
    assert video["proposed_filename"] == "オペレーティングシステム_第11回_Part03.mp4"
    assert txt["proposed_filename"] == "オペレーティングシステム_第11回_Part03_文字起こし.txt"
    assert srt["proposed_filename"] == "オペレーティングシステム_第11回_Part03_字幕.srt"


def test_year_pattern_does_not_read_part_or_lecture_numbers():
    part_year = parse_identifier("オペレーティングシステム_第3回_Part2020")
    assert part_year.part_number == 2020
    assert part_year.academic_year is None
    lecture_only = parse_identifier("第2020回")
    assert lecture_only.academic_year is None


def test_part_pattern_requires_token_boundary():
    identifier = parse_identifier("オペレーティングシステム Depart3 第11回 2020年度")
    assert identifier.lecture_number == 11
    assert identifier.academic_year == 2020
    assert identifier.part_number is None


def test_tp_name_accepts_explicit_part_token():
    identifier = parse_identifier("Tp11-2020-Part01")
    assert identifier.lecture_number == 11
    assert identifier.academic_year == 2020
    assert identifier.part_number == 1
    naming = build_naming(
        original_filename="Tp11-2020-Part01.mp4",
        identifier_source="Tp11-2020-Part01",
        course=COURSE,
        suffix=".mp4",
    )
    assert naming["proposed_filename"] == "オペレーティングシステム_第11回_Part01.mp4"

from pathlib import Path

import pytest

from skills.university import course_generator as cg

COURSES = [
    {
        "name": "オペレーティングシステム",
        "slug": "operating_system",
        "filename_patterns": ["オペレーティングシステム", "Tp3", "Tp9", "Tp10"],
    },
    {"name": "マルチメディア情報処理", "slug": "multimedia_info_processing"},
]


@pytest.mark.parametrize(
    "filename",
    [
        "Tp9-2026-3.mp4",
        "Tp9-2020-1.mp4",
        "Tp10-2020-2.mp4",
        "Tp3 2026 3.mp4",
        "オペレーティングシステム1_1.mp4",
        "オペレーティングシステム 第5回講義 その3.mp4",
        "オペレーティングシステム第２回.mp4",
        "オペレーティングシステム 花田英輔 (1).mp4",
    ],
)
def test_classify_operating_system(filename):
    match = cg.classify_course(filename, COURSES)
    assert match.status == "matched"
    assert match.course["slug"] == "operating_system"


def test_classify_uses_course_name_without_patterns():
    match = cg.classify_course("マルチメディア情報処理第１回.mp4", COURSES)
    assert match.status == "matched"
    assert match.course["slug"] == "multimedia_info_processing"


def test_normalizes_full_width_and_spaces():
    match = cg.classify_course("Ｔｐ９－２０２６－３.mp4", COURSES)
    assert match.status == "matched"
    assert match.course["slug"] == "operating_system"


def test_does_not_match_more_digits_after_digit_pattern():
    # "Tp3" は "Tp30" に一致してはいけない
    match = cg.classify_course("Tp30 2020 1.mp4", COURSES)
    assert match.status == "unknown"


def test_does_not_match_when_pattern_is_part_of_word():
    match = cg.classify_course("OperatingSystem.mp4", COURSES)
    assert match.status == "unknown"


def test_unknown_is_not_guessed():
    match = cg.classify_course("２０２６年度データベース講義-20261006.mp4", COURSES)
    assert match.status == "unknown"
    assert match.course is None
    assert cg.resolve_course("２０２６年度データベース講義-20261006.mp4", COURSES) is None


def test_ambiguous_when_multiple_courses_match():
    courses = [
        {"name": "A", "slug": "a", "filename_patterns": ["Tp9"]},
        {"name": "B", "slug": "b", "filename_patterns": ["Tp9-2026"]},
    ]
    match = cg.classify_course("Tp9-2026-3.mp4", courses)
    assert match.status == "ambiguous"
    assert {c["slug"] for c in match.candidates} == {"a", "b"}
    assert cg.resolve_course("Tp9-2026-3.mp4", courses) is None


def test_resolve_prefers_only_course():
    match = cg.resolve_course("Tp9-2026-3.mp4", COURSES)
    assert match is not None
    assert match["slug"] == "operating_system"


def test_repo_config_classifies_real_examples():
    courses = cg.load_courses()
    for filename in ["Tp9-2026-3.mp4", "Tp3 2026 3.mp4", "Tp10-2020-1.mp4", "Tp11-2026-3.mp4"]:
        match = cg.classify_course(filename, courses)
        assert match.status == "matched"
        assert match.course["slug"] == "operating_system"
    assert cg.classify_course("マルチメディア情報処理第3回.mp4", courses).status == "matched"
    db = cg.classify_course("２０２６年度データベース講義-20261006_162330-会議の録音.mp4", courses)
    assert db.status == "matched"
    assert db.course["slug"] == "database"
    assert cg.classify_course("データベース", courses).status == "matched"


def test_unicode_normalization():
    assert cg.normalize("Ｔｐ９　第１回") == "Tp9 第1回"


def test_create_course_registers_patterns(monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "BASE_DIR", tmp_path / "university")
    monkeypatch.setattr(cg, "COURSES_FILE", tmp_path / "config" / "courses.json")

    course_dir, created, registered, added = cg.create_course(
        "機械学習", "machine_learning", ["ML", "機械学習"]
    )
    assert registered is True
    assert "audio" in created
    assert added == []
    assert (course_dir / "audio" / ".gitkeep").exists()

    courses = cg.load_courses()
    assert courses == [
        {
            "name": "機械学習",
            "slug": "machine_learning",
            "filename_patterns": ["ML", "機械学習"],
        }
    ]


def test_create_course_adds_pattern_without_touching_existing_dirs(monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "BASE_DIR", tmp_path / "university")
    monkeypatch.setattr(cg, "COURSES_FILE", tmp_path / "config" / "courses.json")
    cg.create_course("機械学習", "machine_learning", ["ML"])

    # 既存ファイルは消さない
    marker = tmp_path / "university" / "machine_learning" / "notes" / "keep.txt"
    marker.write_text("keep", encoding="utf-8")

    _, created, registered, added = cg.create_course(
        "機械学習", None, ["ML", "MachineLearning"]
    )
    assert registered is False
    assert created == []
    assert added == ["MachineLearning"]
    assert marker.read_text(encoding="utf-8") == "keep"
    assert cg.load_courses()[0]["filename_patterns"] == ["ML", "MachineLearning"]


def test_create_course_rejects_slug_change(monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "BASE_DIR", tmp_path / "university")
    monkeypatch.setattr(cg, "COURSES_FILE", tmp_path / "config" / "courses.json")
    cg.create_course("機械学習", "machine_learning")
    with pytest.raises(ValueError):
        cg.create_course("機械学習", "ml")


def test_missing_courses_file_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "COURSES_FILE", Path(tmp_path) / "nope.json")
    assert cg.load_courses() == []

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from core.config import Settings
from core.university_paths import (
    UniversityLayoutError,
    course_dir_for,
    course_subdirs_for,
    load_course_layouts,
)
from ryotaos.cli import main
from services.gui_server import render_university
from services.university_organization import (
    UniversityOrganizationError,
    build_university_report,
    load_saved_plan,
    scan_and_write_university_reports,
)

COURSES = {
    "courses": [
        {
            "name": "オペレーティングシステム",
            "slug": "operating_system",
            "filename_patterns": ["オペレーティングシステム", "Tp11"],
        },
        {
            "name": "マルチメディア情報処理",
            "slug": "multimedia_info_processing",
            "filename_patterns": ["マルチメディア情報処理"],
        },
        {
            "name": "データベース",
            "slug": "database",
            "filename_patterns": ["データベース", "2026年度データベース講義"],
        },
    ]
}
LAYOUT = {
    "courses": {
        "operating_system": {"relative_dir": "既存/OS"},
        "multimedia_info_processing": {
            "relative_dir": "既存/マルチメディア",
            "subdirs": {
                "lectures": "授業動画",
                "audio": "音声",
                "transcripts": "文字起こし",
            },
        },
        "database": {"relative_dir": "既存/DB"},
    }
}


def make_settings(tmp_path) -> Settings:
    repo = tmp_path / "repo"
    config = repo / "config"
    config.mkdir(parents=True)
    courses = config / "courses.json"
    courses.write_text(json.dumps(COURSES, ensure_ascii=False), encoding="utf-8")
    (config / "university_layout.json").write_text(
        json.dumps(LAYOUT, ensure_ascii=False), encoding="utf-8"
    )
    return Settings(
        repo_root=repo,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=courses,
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
        university_root=tmp_path / "02_University",
    )


def prepare_fixture(tmp_path):
    settings = make_settings(tmp_path)
    university = settings.university_root
    assert university is not None
    downloads = settings.downloads_dir
    legacy = settings.data_root / "university" / "operating_system"
    directories = [
        university / "Study" / ".git",
        legacy / "lectures",
        legacy / "audio",
        legacy / "transcripts",
        downloads / "Transcripts" / "Tp11-2026-3",
        downloads / "オペレーティングシステム",
        downloads / "salon-app",
    ]
    for path in directories:
        path.mkdir(parents=True, exist_ok=True)
    (university / "既存" / "OS" / "lectures").mkdir(parents=True, exist_ok=True)

    (university / "既存" / "OS" / "既存メモ.txt").write_text("existing", encoding="utf-8")
    (university / "既存" / "OS" / "lectures" / "Tp11-2020-2.mp4").write_bytes(b"existing-different")
    (university / "Study" / "notes.md").write_text("nested git", encoding="utf-8")
    (university / ".hidden.txt").write_text("hidden", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (university / "link.txt").symlink_to(outside)

    (legacy / "lectures" / "Tp11-2020-1.mp4").write_bytes(b"video-shared")
    (legacy / "lectures" / "オペレーティングシステム 花田英輔.mp4").write_bytes(b"video-shared")
    (legacy / "audio" / "Tp11-2020-1.m4a").write_bytes(b"audio-shared")
    (legacy / "transcripts" / "Tp11-2020-1.txt").write_text("transcript", encoding="utf-8")

    (downloads / "Tp11-2026-3.mp4").write_bytes(b"video-new")
    (downloads / "Tp11-2020-2.mp4").write_bytes(b"video-conflict")
    (downloads / "Tp11-2020-1.m4a").write_bytes(b"audio-shared")
    (downloads / "２０２６年度データベース講義-20261006_162330-会議の録音.mp4").write_bytes(
        b"db-video"
    )
    (downloads / "Transcripts" / "Tp11-2026-3" / "transcript.txt").write_text(
        "new transcript", encoding="utf-8"
    )
    (downloads / "Transcripts" / "Tp11-2026-3" / "transcript.srt").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8"
    )
    (downloads / "オペレーティングシステム" / "資料.pdf").write_bytes(b"pdf")
    (downloads / "salon-app" / "app.ts").write_text("ignored", encoding="utf-8")
    (downloads / "メモ.txt").write_text("personal", encoding="utf-8")
    (downloads / "link.mp4").symlink_to(outside)
    return settings


def snapshot(root: Path) -> dict[str, tuple[int, int]]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            result[str(path.relative_to(root))] = (-1, -1)
        elif path.is_file():
            stat = path.stat()
            result[str(path.relative_to(root))] = (stat.st_size, stat.st_mtime_ns)
    return result


def test_layout_resolution_and_validation(tmp_path):
    settings = make_settings(tmp_path)
    layouts = load_course_layouts(settings)
    assert set(layouts) == {"operating_system", "multimedia_info_processing", "database"}
    assert course_dir_for(settings, "operating_system") == settings.university_root / "既存" / "OS"
    subdirs = course_subdirs_for(settings, "multimedia_info_processing")
    assert subdirs["lectures"] == settings.university_root / "既存" / "マルチメディア" / "授業動画"
    assert subdirs["audio"] == settings.university_root / "既存" / "マルチメディア" / "音声"
    assert subdirs["notes"] == settings.university_root / "既存" / "マルチメディア" / "notes"

    bad = settings.repo_root / "config" / "university_layout.json"
    bad.write_text(
        json.dumps({"courses": {"operating_system": {"relative_dir": "../outside"}}}),
        encoding="utf-8",
    )
    with pytest.raises(UniversityLayoutError):
        load_course_layouts(settings)


def test_report_and_plan_are_read_only(tmp_path):
    settings = prepare_fixture(tmp_path)
    before = snapshot(tmp_path)
    report = build_university_report(settings)

    assert report["manifest"]["read_only"] is True
    assert report["manifest"]["executed"] is False
    assert report["plan"]["read_only"] is True
    assert report["plan"]["executed"] is False
    assert snapshot(tmp_path) == before

    summary = report["manifest"]["summary"]
    assert "Study" in summary["skipped_git_repos"]
    assert summary["skipped_symlinks"] >= 2
    manifest_paths = {item["path"] for item in report["manifest"]["files"]}
    assert str(settings.university_root / "Study" / "notes.md") not in manifest_paths
    assert str(settings.university_root / ".hidden.txt") not in manifest_paths
    assert str(settings.university_root / "link.txt") not in manifest_paths
    assert str(settings.downloads_dir / "salon-app" / "app.ts") not in manifest_paths
    assert str(settings.downloads_dir / "メモ.txt") not in manifest_paths

    duplicates = report["duplicates"]
    assert duplicates["summary"]["groups"] >= 2
    assert duplicates["summary"]["potential_reclaim_bytes"] > 0

    actions = report["plan"]["actions"]
    by_source = {(a["source_root"], a["relative_source"]): a for a in actions}

    moved = by_source[("legacy", "operating_system/lectures/Tp11-2020-1.mp4")]
    assert moved["action"] == "move"
    assert moved["proposed_filename"] == "オペレーティングシステム_第11回_Part01.mp4"
    assert moved["destination"] == str(
        settings.university_root / "既存" / "OS" / "lectures" / "オペレーティングシステム_第11回_Part01.mp4"
    )
    assert moved["course"] == "operating_system"
    assert moved["lecture_number"] == 11
    assert moved["part_number"] == 1
    assert moved["academic_year"] == 2020
    assert moved["artifact_type"] == "video"
    assert moved["review_required"] is False

    dup_legacy = by_source[("legacy", "operating_system/lectures/オペレーティングシステム 花田英輔.mp4")]
    assert dup_legacy["action"] == "skip_duplicate"
    dup_download = by_source[("downloads", "Tp11-2020-1.m4a")]
    assert dup_download["action"] == "skip_duplicate"

    moved_download = by_source[("downloads", "Tp11-2026-3.mp4")]
    assert moved_download["action"] == "move"
    assert moved_download["proposed_filename"] == "オペレーティングシステム_第11回_Part03.mp4"
    assert moved_download["destination"] == str(
        settings.university_root / "既存" / "OS" / "lectures" / "オペレーティングシステム_第11回_Part03.mp4"
    )
    assert moved_download["academic_year"] == 2026
    assert moved_download["review_fields"] == []
    assert moved_download["source_path"] == str(settings.downloads_dir / "Tp11-2026-3.mp4")
    assert moved_download["destination_path"] == moved_download["destination"]
    assert len(moved_download["sha256"]) == 64

    conflict = by_source[("downloads", "Tp11-2020-2.mp4")]
    assert conflict["action"] == "review"
    assert "上書きしない" in conflict["reason"]
    assert conflict["review_required"] is True
    assert "destination_conflict" in conflict["review_fields"]

    db_name = "２０２６年度データベース講義-20261006_162330-会議の録音.mp4"
    db_action = by_source[("downloads", db_name)]
    assert db_action["action"] == "review"
    assert db_action["course"] == "database"
    assert db_action["academic_year"] == 2026
    assert db_action["proposed_filename"] is None
    assert db_action["destination"] is None
    assert db_action["review_required"] is True
    assert set(db_action["review_fields"]) == {"lecture_number", "part_number"}
    assert "講義回を判定できません" in db_action["reason"]
    assert "Partを判定できません" in db_action["reason"]

    txt = by_source[("downloads", "Transcripts/Tp11-2026-3/transcript.txt")]
    assert txt["action"] == "move"
    assert txt["original_filename"] == "transcript.txt"
    assert txt["proposed_filename"] == "オペレーティングシステム_第11回_Part03_文字起こし.txt"
    assert txt["artifact_type"] == "transcript"
    assert txt["destination"] == str(
        settings.university_root
        / "既存"
        / "OS"
        / "transcripts"
        / "オペレーティングシステム_第11回_Part03_文字起こし.txt"
    )
    assert Path(txt["destination"]).suffix == ".txt"
    srt = by_source[("downloads", "Transcripts/Tp11-2026-3/transcript.srt")]
    assert srt["action"] == "move"
    assert srt["original_filename"] == "transcript.srt"
    assert srt["proposed_filename"] == "オペレーティングシステム_第11回_Part03_字幕.srt"
    assert srt["artifact_type"] == "subtitle"
    assert srt["destination"] == str(
        settings.university_root
        / "既存"
        / "OS"
        / "transcripts"
        / "オペレーティングシステム_第11回_Part03_字幕.srt"
    )
    assert Path(srt["destination"]).suffix == ".srt"

    manifest_by_path = {item["path"]: item for item in report["manifest"]["files"]}
    manifest_video = manifest_by_path[str(settings.downloads_dir / "Tp11-2026-3.mp4")]
    assert manifest_video["original_filename"] == "Tp11-2026-3.mp4"
    assert manifest_video["proposed_filename"] == "オペレーティングシステム_第11回_Part03.mp4"
    assert manifest_video["course"] == "operating_system"
    assert manifest_video["lecture_number"] == 11
    assert manifest_video["part_number"] == 3
    assert manifest_video["academic_year"] == 2026
    assert manifest_video["artifact_type"] == "video"
    assert manifest_video["source_path"] == str(settings.downloads_dir / "Tp11-2026-3.mp4")
    assert manifest_video["destination_path"] == str(
        settings.university_root / "既存" / "OS" / "lectures" / "オペレーティングシステム_第11回_Part03.mp4"
    )
    assert manifest_video["sha256"] == hashlib.sha256(b"video-new").hexdigest()
    assert manifest_video["review_required"] is False
    manifest_transcript = manifest_by_path[
        str(settings.downloads_dir / "Transcripts" / "Tp11-2026-3" / "transcript.txt")
    ]
    assert manifest_transcript["proposed_filename"] == "オペレーティングシステム_第11回_Part03_文字起こし.txt"
    assert manifest_transcript["artifact_type"] == "transcript"
    assert manifest_transcript["sha256"] == hashlib.sha256(b"new transcript").hexdigest()
    manifest_conflict = manifest_by_path[str(settings.downloads_dir / "Tp11-2020-2.mp4")]
    assert manifest_conflict["review_required"] is True

    course_dir_file = by_source[("downloads", "オペレーティングシステム/資料.pdf")]
    assert course_dir_file["action"] == "review"
    assert "統合方針" in course_dir_file["reason"]

    assert not (settings.university_root / "既存" / "DB").exists()
    assert snapshot(tmp_path) == before


def test_scan_writes_reports_outside_source_roots(tmp_path):
    settings = prepare_fixture(tmp_path)
    before_sources = {
        "university": snapshot(settings.university_root),
        "downloads": snapshot(settings.downloads_dir),
        "legacy": snapshot(settings.data_root / "university"),
    }
    report, written = scan_and_write_university_reports(settings)

    assert set(written) == {"manifest", "duplicates", "plan"}
    for path in written.values():
        assert path.exists()
        assert path.parent == settings.data_root / "university_organization"
        assert json.loads(path.read_text(encoding="utf-8"))
    saved_plan = load_saved_plan(settings)
    assert saved_plan == report["plan"]
    for key, original in before_sources.items():
        assert snapshot(
            {
                "university": settings.university_root,
                "downloads": settings.downloads_dir,
                "legacy": settings.data_root / "university",
            }[key]
        ) == original

    with pytest.raises(UniversityOrganizationError):
        scan_and_write_university_reports(settings, out_dir=settings.university_root / "out")
    with pytest.raises(UniversityOrganizationError):
        scan_and_write_university_reports(settings, out_dir=settings.downloads_dir)


def test_university_cli_scan_and_plan(tmp_path, capsys):
    settings = prepare_fixture(tmp_path)
    config = tmp_path / "settings.json"
    config.write_text(
        json.dumps(
            {
                "data_root": str(settings.data_root),
                "university_root": str(settings.university_root),
                "downloads_dir": str(settings.downloads_dir),
                "log_file": str(settings.log_file),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    code = main(["--settings", str(config), "university", "plan", "--json"])
    assert code == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["read_only"] is True
    assert plan["counts"]["move"] >= 1
    assert any(
        action.get("proposed_filename") == "オペレーティングシステム_第11回_Part03.mp4"
        for action in plan["actions"]
    )

    code = main(["--settings", str(config), "university", "scan"])
    assert code == 0
    output = capsys.readouterr().out
    assert "読み取り専用" in output
    assert "実ファイルの移動・削除・リネームは実行していません" in output
    assert "提案ファイル名" in output
    assert "オペレーティングシステム_第11回_Part03.mp4" in output
    assert (settings.data_root / "university_organization" / "manifest.json").exists()
    assert (settings.data_root / "university_organization" / "duplicates.json").exists()
    assert (settings.data_root / "university_organization" / "plan.json").exists()


def test_plan_marks_second_move_to_same_destination_for_review(tmp_path):
    settings = make_settings(tmp_path)
    legacy = settings.data_root / "university" / "operating_system" / "transcripts"
    legacy.mkdir(parents=True)
    (legacy / "Tp11-2026-3.txt").write_text("legacy version", encoding="utf-8")
    settings.downloads_dir.mkdir()
    (settings.downloads_dir / "Tp11-2026-3.txt").write_text(
        "downloads version", encoding="utf-8"
    )

    report = build_university_report(settings)
    actions = report["plan"]["actions"]
    legacy_action = next(a for a in actions if a["source_root"] == "legacy")
    downloads_action = next(a for a in actions if a["source_root"] == "downloads")
    assert legacy_action["action"] == "move"
    assert downloads_action["action"] == "review"
    assert "別の移動候補" in downloads_action["reason"]


def test_naming_marks_missing_fields_as_review(tmp_path):
    settings = make_settings(tmp_path)
    settings.downloads_dir.mkdir()
    (settings.downloads_dir / "Tp11 2020 Video.mp4").write_bytes(b"video")
    (settings.downloads_dir / "Tp11.mp4").write_bytes(b"other-video")
    (settings.downloads_dir / "オペレーティングシステム 花田英輔.mp4").write_bytes(b"named-video")

    report = build_university_report(settings)
    by_name = {a["original_filename"]: a for a in report["plan"]["actions"]}

    missing_part = by_name["Tp11 2020 Video.mp4"]
    assert missing_part["action"] == "review"
    assert missing_part["lecture_number"] == 11
    assert missing_part["academic_year"] == 2020
    assert missing_part["part_number"] is None
    assert missing_part["proposed_filename"] is None
    assert missing_part["destination"] is None
    assert missing_part["review_fields"] == ["part_number"]
    assert missing_part["review_required"] is True

    missing_year_part = by_name["Tp11.mp4"]
    assert missing_year_part["action"] == "review"
    assert missing_year_part["lecture_number"] == 11
    assert missing_year_part["academic_year"] is None
    assert missing_year_part["part_number"] is None
    assert set(missing_year_part["review_fields"]) == {"academic_year", "part_number"}

    named = by_name["オペレーティングシステム 花田英輔.mp4"]
    assert named["action"] == "review"
    assert named["course"] == "operating_system"
    assert named["proposed_filename"] is None
    assert set(named["review_fields"]) == {
        "lecture_number",
        "part_number",
        "academic_year",
    }


def test_study_compatibility_for_renamed_transcript(tmp_path):
    from skills.university.summarize import default_out_dir

    settings = prepare_fixture(tmp_path)
    report = build_university_report(settings)
    actions = report["plan"]["actions"]
    txt = next(
        a
        for a in actions
        if a["source_root"] == "downloads"
        and a["relative_source"] == "Transcripts/Tp11-2026-3/transcript.txt"
    )
    destination = Path(txt["destination"])
    assert destination.parent.name == "transcripts"
    assert destination.suffix == ".txt"
    assert default_out_dir(destination) == destination.parent.parent / "notes"


def test_university_gui_shows_naming_fields(tmp_path):
    settings = prepare_fixture(tmp_path)
    html = render_university(settings)
    for text in (
        "元ファイル名",
        "提案ファイル名",
        "年度",
        "講義回",
        "Part",
        "資料種類",
        "保存先",
        "判定理由",
        "要確認項目",
        "オペレーティングシステム_第11回_Part03.mp4",
        "オペレーティングシステム_第11回_Part03_文字起こし.txt",
        "オペレーティングシステム_第11回_Part03_字幕.srt",
        "Tp11-2020-2.mp4",
    ):
        assert text in html
    assert "移動先に同名の元ファイルが存在（上書きしない）" in html


def test_structural_review_is_listed_in_review_fields(tmp_path):
    settings = make_settings(tmp_path)
    transcript_dir = settings.downloads_dir / "Transcripts" / "Tp11-2026-3"
    transcript_dir.mkdir(parents=True)
    (transcript_dir / "notes.txt").write_text("unknown transcript name", encoding="utf-8")

    report = build_university_report(settings)
    action = next(
        a for a in report["plan"]["actions"] if a["relative_source"].endswith("notes.txt")
    )
    assert action["action"] == "review"
    assert action["review_required"] is True
    assert action["destination"] is None
    assert "structure" in action["review_fields"]
    assert "Transcripts 内のファイル名を判定できません" in action["reason"]

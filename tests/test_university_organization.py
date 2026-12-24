from __future__ import annotations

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
    assert moved["destination"] == str(
        settings.university_root / "既存" / "OS" / "lectures" / "Tp11-2020-1.mp4"
    )

    dup_legacy = by_source[("legacy", "operating_system/lectures/オペレーティングシステム 花田英輔.mp4")]
    assert dup_legacy["action"] == "skip_duplicate"
    dup_download = by_source[("downloads", "Tp11-2020-1.m4a")]
    assert dup_download["action"] == "skip_duplicate"

    moved_download = by_source[("downloads", "Tp11-2026-3.mp4")]
    assert moved_download["action"] == "move"
    assert moved_download["destination"] == str(
        settings.university_root / "既存" / "OS" / "lectures" / "Tp11-2026-3.mp4"
    )

    conflict = by_source[("downloads", "Tp11-2020-2.mp4")]
    assert conflict["action"] == "review"
    assert "上書きしない" in conflict["reason"]

    db_name = "２０２６年度データベース講義-20261006_162330-会議の録音.mp4"
    db_action = by_source[("downloads", db_name)]
    assert db_action["action"] == "move"
    assert db_action["course"] == "database"
    assert db_action["destination"] == str(
        settings.university_root / "既存" / "DB" / "lectures" / db_name
    )

    txt = by_source[("downloads", "Transcripts/Tp11-2026-3/transcript.txt")]
    assert txt["action"] == "move"
    assert txt["destination"] == str(
        settings.university_root / "既存" / "OS" / "transcripts" / "Tp11-2026-3.txt"
    )
    srt = by_source[("downloads", "Transcripts/Tp11-2026-3/transcript.srt")]
    assert srt["action"] == "move"
    assert srt["destination"] == str(
        settings.university_root / "既存" / "OS" / "transcripts" / "Tp11-2026-3.srt"
    )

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

    code = main(["--settings", str(config), "university", "scan"])
    assert code == 0
    output = capsys.readouterr().out
    assert "読み取り専用" in output
    assert "実ファイルの移動・削除・リネームは実行していません" in output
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

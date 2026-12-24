import json
from pathlib import Path

import pytest

from core.config import Settings
from core.state import JobStore
from services import lecture_pipeline as lp
from skills.media.video_to_audio import ConversionResult
from skills.university.transcribe import TranscriptionError, TranscriptionResult

COURSES = [
    {
        "name": "オペレーティングシステム",
        "slug": "operating_system",
        "filename_patterns": ["オペレーティングシステム", "Tp9"],
    }
]


def make_settings(tmp_path, courses=None):
    courses_file = tmp_path / "config" / "courses.json"
    courses_file.parent.mkdir(parents=True, exist_ok=True)
    courses_file.write_text(
        json.dumps({"courses": COURSES if courses is None else courses}, ensure_ascii=False),
        encoding="utf-8",
    )
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=courses_file,
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def video(settings):
    settings.downloads_dir.mkdir(parents=True, exist_ok=True)
    path = settings.downloads_dir / "Tp9-2026-3.mp4"
    path.write_bytes(b"video")
    return path


def make_fakes(fail_convert=False, fail_transcribe=False):
    calls = {"convert": 0, "transcribe": 0}

    def convert_fn(source, out_dir, force=False):
        calls["convert"] += 1
        if fail_convert:
            raise lp.ConversionError("convert boom")
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{Path(source).stem}.m4a"
        out.write_bytes(b"audio")
        return ConversionResult(output=out, duration_sec=1.0)

    def transcribe_fn(audio, out_dir, force=False):
        calls["transcribe"] += 1
        if fail_transcribe:
            raise TranscriptionError("transcribe boom")
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{Path(audio).stem}.txt"
        out.write_text("[00:00:00] test\n", encoding="utf-8")
        return TranscriptionResult(output=out, segment_count=1)

    return convert_fn, transcribe_fn, calls


def test_success_moves_original_and_records_job(settings, video):
    convert_fn, transcribe_fn, calls = make_fakes()
    store = JobStore(settings.database)

    result = lp.process_lecture(
        video, settings=settings, store=store, convert_fn=convert_fn, transcribe_fn=transcribe_fn
    )

    assert result.status == "DONE"
    assert result.course_id == "operating_system"
    assert not video.exists()
    course = settings.data_root / "university" / "operating_system"
    lecture = course / "lectures" / "Tp9-2026-3.mp4"
    audio = course / "audio" / "Tp9-2026-3.m4a"
    transcript = course / "transcripts" / "Tp9-2026-3.txt"
    assert lecture.read_bytes() == b"video"
    assert audio.read_bytes() == b"audio"
    assert transcript.exists()
    assert result.lecture == str(lecture)
    assert calls == {"convert": 1, "transcribe": 1}

    job = store.list_jobs()[0]
    assert job.status == "DONE"
    assert job.outputs["lecture"] == str(lecture)
    assert job.outputs["audio"] == str(audio)
    assert job.outputs["transcript"] == str(transcript)
    assert job.attempts == 1


def test_no_move_keeps_original(settings, video):
    convert_fn, transcribe_fn, _ = make_fakes()
    result = lp.process_lecture(
        video,
        settings=settings,
        move=False,
        convert_fn=convert_fn,
        transcribe_fn=transcribe_fn,
    )
    assert result.status == "DONE"
    assert video.exists()
    assert result.lecture == str(video)


def test_unknown_course_needs_review_without_moving(settings):
    settings.downloads_dir.mkdir(parents=True, exist_ok=True)
    source = settings.downloads_dir / "謎の講義.mp4"
    source.write_bytes(b"video")
    convert_fn, transcribe_fn, calls = make_fakes()

    result = lp.process_lecture(
        source, settings=settings, convert_fn=convert_fn, transcribe_fn=transcribe_fn
    )

    assert result.status == "NEEDS_REVIEW"
    assert source.exists()
    assert calls == {"convert": 0, "transcribe": 0}
    assert not (settings.data_root / "university").exists()
    assert JobStore(settings.database).list_jobs()[0].status == "NEEDS_REVIEW"


def test_ambiguous_course_needs_review(tmp_path):
    courses = [
        {"name": "A", "slug": "a", "filename_patterns": ["Tp9"]},
        {"name": "B", "slug": "b", "filename_patterns": ["Tp9-2026"]},
    ]
    settings = make_settings(tmp_path, courses)
    settings.downloads_dir.mkdir(parents=True)
    source = settings.downloads_dir / "Tp9-2026-3.mp4"
    source.write_bytes(b"video")

    result = lp.process_lecture(source, settings=settings)

    assert result.status == "NEEDS_REVIEW"
    assert "複数一致" in result.error
    assert source.exists()


def test_explicit_course_overrides_filename(settings):
    settings.downloads_dir.mkdir(parents=True)
    source = settings.downloads_dir / "unknown.mp4"
    source.write_bytes(b"video")
    convert_fn, transcribe_fn, _ = make_fakes()

    result = lp.process_lecture(
        source,
        settings=settings,
        course_id="operating_system",
        convert_fn=convert_fn,
        transcribe_fn=transcribe_fn,
    )
    assert result.status == "DONE"
    assert result.course_id == "operating_system"


def test_convert_failure_keeps_source(settings, video):
    convert_fn, transcribe_fn, _ = make_fakes(fail_convert=True)
    store = JobStore(settings.database)

    result = lp.process_lecture(
        video, settings=settings, store=store, convert_fn=convert_fn, transcribe_fn=transcribe_fn
    )

    assert result.status == "FAILED"
    assert "convert boom" in result.error
    assert video.exists()
    assert not (settings.data_root / "university" / "operating_system" / "lectures" / video.name).exists()
    job = store.list_jobs()[0]
    assert job.status == "FAILED"
    assert "convert boom" in job.error


def test_transcribe_failure_keeps_source_and_audio(settings, video):
    convert_fn, transcribe_fn, _ = make_fakes(fail_transcribe=True)
    store = JobStore(settings.database)

    result = lp.process_lecture(
        video, settings=settings, store=store, convert_fn=convert_fn, transcribe_fn=transcribe_fn
    )

    assert result.status == "FAILED"
    assert "transcribe boom" in result.error
    assert video.exists()
    audio = settings.data_root / "university" / "operating_system" / "audio" / "Tp9-2026-3.m4a"
    assert audio.exists()
    assert not (settings.data_root / "university" / "operating_system" / "transcripts" / "Tp9-2026-3.txt").exists()


def test_rerun_is_idempotent(settings, video):
    convert_fn, transcribe_fn, calls = make_fakes()
    first = lp.process_lecture(
        video,
        settings=settings,
        move=False,
        convert_fn=convert_fn,
        transcribe_fn=transcribe_fn,
    )
    second = lp.process_lecture(
        video,
        settings=settings,
        move=False,
        convert_fn=convert_fn,
        transcribe_fn=transcribe_fn,
    )

    assert first.status == "DONE"
    assert second.status == "DONE"
    assert second.skipped is True
    assert calls == {"convert": 1, "transcribe": 1}
    assert len(JobStore(settings.database).list_jobs()) == 1


def test_done_job_reprocesses_when_output_missing(settings, video):
    convert_fn, transcribe_fn, calls = make_fakes()
    lp.process_lecture(
        video,
        settings=settings,
        move=False,
        convert_fn=convert_fn,
        transcribe_fn=transcribe_fn,
    )
    transcript = settings.data_root / "university" / "operating_system" / "transcripts" / "Tp9-2026-3.txt"
    transcript.unlink()

    result = lp.process_lecture(
        video,
        settings=settings,
        move=False,
        convert_fn=convert_fn,
        transcribe_fn=transcribe_fn,
    )

    assert result.status == "DONE"
    assert transcript.exists()
    assert calls == {"convert": 2, "transcribe": 2}


def test_dry_run_does_not_write(settings, video):
    result = lp.process_lecture(video, settings=settings, dry_run=True)
    assert result.status == "READY"
    assert result.dry_run is True
    assert result.course_id == "operating_system"
    assert not settings.data_root.exists()


def test_retry_failed_job(settings, video):
    bad_convert, bad_transcribe, _ = make_fakes(fail_transcribe=True)
    store = JobStore(settings.database)
    failed = lp.process_lecture(
        video,
        settings=settings,
        store=store,
        convert_fn=bad_convert,
        transcribe_fn=bad_transcribe,
    )
    assert failed.status == "FAILED"

    good_convert, good_transcribe, _ = make_fakes()
    result = lp.process_lecture(
        None,
        settings=settings,
        store=store,
        job_id=failed.job_id,
        convert_fn=good_convert,
        transcribe_fn=good_transcribe,
    )

    assert result.status == "DONE"
    assert not video.exists()
    job = store.get(failed.job_id)
    assert job is not None
    assert job.attempts == 2


def test_collision_same_content_keeps_source(settings, video):
    convert_fn, transcribe_fn, _ = make_fakes()
    lectures = settings.data_root / "university" / "operating_system" / "lectures"
    lectures.mkdir(parents=True)
    (lectures / video.name).write_bytes(b"video")

    result = lp.process_lecture(
        video, settings=settings, convert_fn=convert_fn, transcribe_fn=transcribe_fn
    )

    assert result.status == "DONE"
    assert video.exists()
    assert result.warnings
    assert "移動しません" in result.warnings[0]


def test_collision_different_content_uses_new_name(settings, video):
    convert_fn, transcribe_fn, _ = make_fakes()
    lectures = settings.data_root / "university" / "operating_system" / "lectures"
    lectures.mkdir(parents=True)
    (lectures / video.name).write_bytes(b"other")

    result = lp.process_lecture(
        video, settings=settings, convert_fn=convert_fn, transcribe_fn=transcribe_fn
    )

    assert result.status == "DONE"
    assert not video.exists()
    assert (lectures / "Tp9-2026-3-1.mp4").read_bytes() == b"video"
    assert result.warnings


def test_batch_continues_after_unknown(settings):
    settings.downloads_dir.mkdir(parents=True)
    good = settings.downloads_dir / "Tp9-2026-3.mp4"
    good.write_bytes(b"video")
    bad = settings.downloads_dir / "謎.mp4"
    bad.write_bytes(b"unknown video")
    convert_fn, transcribe_fn, _ = make_fakes()

    results = lp.process_batch(
        settings.downloads_dir,
        settings=settings,
        convert_fn=convert_fn,
        transcribe_fn=transcribe_fn,
    )

    by_name = {Path(r.source).name: r for r in results}
    assert by_name["Tp9-2026-3.mp4"].status == "DONE"
    assert by_name["謎.mp4"].status == "NEEDS_REVIEW"
    assert bad.exists()


def test_batch_rejects_missing_directory(settings):
    with pytest.raises(lp.PipelineError):
        lp.process_batch(settings.downloads_dir / "nope", settings=settings)


def test_university_root_and_layout_mapping_are_used(tmp_path):
    from dataclasses import replace

    base = make_settings(tmp_path)
    layout_file = tmp_path / "config" / "university_layout.json"
    layout_file.write_text(
        json.dumps(
            {
                "courses": {
                    "operating_system": {
                        "relative_dir": "既存/OS",
                        "subdirs": {
                            "lectures": "講義動画",
                            "audio": "音声",
                            "transcripts": "文字起こし",
                        },
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    settings = replace(base, university_root=tmp_path / "02_University")
    settings.downloads_dir.mkdir(parents=True)
    source = settings.downloads_dir / "Tp9-2026-3.mp4"
    source.write_bytes(b"video")
    convert_fn, transcribe_fn, _ = make_fakes()

    result = lp.process_lecture(
        source,
        settings=settings,
        convert_fn=convert_fn,
        transcribe_fn=transcribe_fn,
    )

    course = settings.university_root / "既存" / "OS"
    assert result.status == "DONE"
    assert (course / "講義動画" / source.name).read_bytes() == b"video"
    assert (course / "音声" / "Tp9-2026-3.m4a").exists()
    assert (course / "文字起こし" / "Tp9-2026-3.txt").exists()
    assert not (settings.data_root / "university" / "operating_system").exists()

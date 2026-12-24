"""Lecture Pipeline

講義動画1本を「科目判定 → 音声化 → 検証 → 文字起こし → 配置 → 記録」する。
原本は音声と文字起こしが成功したときだけ lectures/ へ移動する。失敗時は元の場所に
残し、既存出力は --force なしで上書きしない。
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from core.config import Settings, load_settings
from core.state import ACTIVE_STATUSES, Job, JobStore
from core.university_paths import UniversityLayoutError, course_subdirs_for
from skills.media.video_to_audio import (
    ConversionError,
    ConversionResult,
    convert,
)
from skills.university.course_generator import classify_course, normalize
from skills.university.transcribe import (
    TranscriptionError,
    TranscriptionResult,
    transcribe_file,
)

logger = logging.getLogger("ryotaos.lecture")


class PipelineError(Exception):
    """パイプラインの前提条件エラー。"""


@dataclass
class PipelineResult:
    job_id: str | None
    status: str
    source: str
    course_id: str | None = None
    audio: str | None = None
    transcript: str | None = None
    lecture: str | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    skipped: bool = False
    dry_run: bool = False

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "source": self.source,
            "course_id": self.course_id,
            "audio": self.audio,
            "transcript": self.transcript,
            "lecture": self.lecture,
            "error": self.error,
            "warnings": self.warnings,
            "skipped": self.skipped,
            "dry_run": self.dry_run,
        }


def fingerprint(path: Path) -> str:
    """サイズと更新時刻による軽量な fingerprint(内容ハッシュではない)。"""
    stat = path.stat()
    return f"size={stat.st_size};mtime_ns={stat.st_mtime_ns}"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_courses(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise PipelineError(f"科目設定を解析できません: {path}: {e}") from e
    courses = data.get("courses") if isinstance(data, dict) else None
    if not isinstance(courses, list):
        raise PipelineError(f"科目設定の形式が不正です: {path}")
    return courses


def _find_course(selector: str, courses: list[dict]) -> dict | None:
    key = normalize(selector)
    for course in courses:
        if course.get("slug") == selector or normalize(str(course.get("name", ""))) == key:
            return course
    return None


def _ensure_course_dirs(subdirs: dict[str, Path]) -> None:
    for directory in subdirs.values():
        directory.mkdir(parents=True, exist_ok=True)


def _outputs_exist(outputs: dict) -> bool:
    paths = [outputs.get("audio"), outputs.get("transcript"), outputs.get("lecture")]
    return all(p and Path(p).exists() for p in paths)


def _move_to_lectures(source: Path, lectures_dir: Path) -> tuple[Path, list[str]]:
    """原本を lectures/ へ移動する。上書き・削除はしない。"""
    warnings: list[str] = []
    dest = lectures_dir / source.name
    if not dest.exists():
        shutil.move(str(source), str(dest))
        return dest, warnings

    if _sha256(source) == _sha256(dest):
        warnings.append(
            "同名・同一内容の動画が既にあるため、元ファイルは移動しません（削除もしません）"
        )
        return dest, warnings

    index = 1
    while True:
        candidate = lectures_dir / f"{source.stem}-{index}{source.suffix}"
        if not candidate.exists():
            break
        if _sha256(candidate) == _sha256(source):
            warnings.append(
                f"同名・同一内容の動画が既にあるため、元ファイルは移動しません: {candidate.name}"
            )
            return candidate, warnings
        index += 1

    shutil.move(str(source), str(candidate))
    warnings.append(f"同名の別ファイルがあるため {candidate.name} として保存しました")
    return candidate, warnings


def _result_from_job(job: Job, *, skipped: bool) -> PipelineResult:
    outputs = job.outputs
    return PipelineResult(
        job_id=job.id,
        status=job.status,
        source=job.source_path,
        course_id=job.course_id,
        audio=outputs.get("audio"),
        transcript=outputs.get("transcript"),
        lecture=outputs.get("lecture"),
        error=job.error,
        warnings=list(job.warnings),
        skipped=skipped,
    )


def _needs_review(
    store: JobStore | None,
    source: Path,
    fp: str,
    reason: str,
    course_id: str | None = None,
    dry_run: bool = False,
) -> PipelineResult:
    if dry_run:
        return PipelineResult(
            job_id=None,
            status="NEEDS_REVIEW",
            source=str(source),
            course_id=course_id,
            error=reason,
            dry_run=True,
        )
    assert store is not None
    job, created = store.create_job(source, fp, course_id=course_id, status="NEEDS_REVIEW")
    if not created and job.status == "DONE" and _outputs_exist(job.outputs):
        return _result_from_job(job, skipped=True)
    job = store.update(job.id, status="NEEDS_REVIEW", error=reason)
    logger.info("needs review: %s (%s)", source.name, reason)
    return _result_from_job(job, skipped=False)


def process_lecture(
    source_path: str | Path | None = None,
    *,
    settings: Settings | None = None,
    store: JobStore | None = None,
    course_id: str | None = None,
    force: bool = False,
    move: bool = True,
    dry_run: bool = False,
    job_id: str | None = None,
    convert_fn: Callable[..., ConversionResult] | None = None,
    transcribe_fn: Callable[..., TranscriptionResult] | None = None,
) -> PipelineResult:
    """講義動画を1本処理する。失敗しても例外を投げず PipelineResult を返す。"""
    settings = settings or load_settings()
    if store is None:
        store = JobStore(settings.database) if (not dry_run or job_id) else None

    if job_id:
        assert store is not None
        job = store.get(job_id)
        if job is None:
            return PipelineResult(job_id, "FAILED", str(source_path or ""), error="ジョブが見つかりません")
        source = Path(job.source_path)
    else:
        if source_path is None:
            raise PipelineError("source_path または job_id が必要です")
        source = Path(source_path).expanduser()
        if not source.is_absolute():
            source = (Path.cwd() / source).resolve()

    if not source.is_file():
        return PipelineResult(
            job_id,
            "FAILED",
            str(source),
            error=f"ファイルが見つかりません: {source}",
        )

    fp = fingerprint(source)
    courses = _load_courses(settings.courses_file)

    selected: dict | None = None
    if course_id:
        selected = _find_course(course_id, courses)
        if selected is None:
            return _needs_review(
                store,
                source,
                fp,
                f"指定された科目が設定にありません: {course_id}",
                course_id=course_id,
                dry_run=dry_run,
            )
    else:
        match = classify_course(source.name, courses)
        if match.status != "matched":
            if match.status == "ambiguous":
                names = ", ".join(f"{c['name']}({c['slug']})" for c in match.candidates)
                reason = f"科目を特定できません(複数一致): {names}"
            else:
                reason = "ファイル名から科目を判定できません"
            return _needs_review(store, source, fp, reason, dry_run=dry_run)
        selected = match.course

    assert selected is not None
    slug = selected["slug"]
    try:
        subdirs = course_subdirs_for(settings, slug)
    except UniversityLayoutError as e:
        return _needs_review(
            store,
            source,
            fp,
            f"科目フォルダの設定が不正です: {e}",
            course_id=slug,
            dry_run=dry_run,
        )
    audio_dir = subdirs["audio"]
    transcript_dir = subdirs["transcripts"]
    lecture_dir = subdirs["lectures"]
    audio_path = audio_dir / f"{source.stem}.m4a"
    transcript_path = transcript_dir / f"{source.stem}.txt"

    if dry_run:
        return PipelineResult(
            job_id=None,
            status="READY",
            source=str(source),
            course_id=slug,
            audio=str(audio_path),
            transcript=str(transcript_path),
            lecture=str(lecture_dir / source.name) if move else str(source),
            dry_run=True,
        )

    assert store is not None
    _ensure_course_dirs(subdirs)

    if job_id:
        assert job is not None
    else:
        job, created = store.create_job(
            source, fp, course_id=slug, status="DISCOVERED"
        )
        if not created and not force:
            if job.status == "DONE" and _outputs_exist(job.outputs):
                logger.info("skip done: %s", source.name)
                return _result_from_job(job, skipped=True)
            if job.status == "FAILED":
                logger.info("skip failed (use jobs retry): %s", source.name)
                return _result_from_job(job, skipped=True)
            if job.status in ACTIVE_STATUSES:
                logger.info("resume active job: %s (%s)", source.name, job.status)

    assert job is not None
    job = store.update(
        job.id,
        status="READY",
        course_id=slug,
        attempts=job.attempts + 1,
        error=None,
        warnings=[],
    )
    logger.info("start: %s -> %s", source.name, slug)

    outputs = {
        "video": str(source),
        "audio": str(audio_path),
        "transcript": str(transcript_path),
        "lecture": None,
    }
    warnings: list[str] = []

    try:
        store.update(job.id, status="CONVERTING", outputs=outputs)
        convert_call = convert_fn or convert
        audio_result = convert_call(source, out_dir=audio_dir, force=force)
        audio_path = Path(audio_result.output)
        outputs["audio"] = str(audio_path)

        store.update(job.id, status="TRANSCRIBING", outputs=outputs)
        transcribe_call = transcribe_fn or transcribe_file
        transcript_result = transcribe_call(audio_path, out_dir=transcript_dir, force=force)
        transcript_path = Path(transcript_result.output)
        outputs["transcript"] = str(transcript_path)

        store.update(job.id, status="ORGANIZING", outputs=outputs)
        if move:
            lecture_path, move_warnings = _move_to_lectures(source, lecture_dir)
            outputs["video"] = str(lecture_path)
            outputs["lecture"] = str(lecture_path)
            warnings.extend(move_warnings)
        else:
            outputs["lecture"] = str(source)

        store.update(
            job.id,
            status="DONE",
            outputs=outputs,
            warnings=warnings,
            error=None,
        )
        logger.info("done: %s", source.name)
    except (ConversionError, TranscriptionError, OSError) as e:
        store.update(job.id, status="FAILED", outputs=outputs, error=str(e))
        logger.error("failed: %s (%s)", source.name, e)
    except Exception as e:  # 想定外でも原本を失わず、状態を残す
        store.update(job.id, status="FAILED", outputs=outputs, error=f"予期しないエラー: {e}")
        logger.exception("unexpected failure: %s", source.name)

    job = store.get(job.id)
    assert job is not None
    return _result_from_job(job, skipped=False)


def process_batch(
    directory: str | Path,
    pattern: str = "*.mp4",
    **kwargs,
) -> list[PipelineResult]:
    """ディレクトリ内の動画を順番に処理する。1件失敗しても続行する。"""
    base = Path(directory).expanduser()
    if not base.is_dir():
        raise PipelineError(f"ディレクトリが見つかりません: {base}")
    files = sorted(
        p for p in base.glob(pattern) if p.is_file() and not p.name.startswith(".")
    )
    return [process_lecture(path, **kwargs) for path in files]

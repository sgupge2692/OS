#!/usr/bin/env python3
"""Markdown Note Generator

時刻付き文字起こしと、任意の要約 JSON から科目ノートを生成する。
要約がなくても、一定間隔の抜粋と全文でノートを作れる。

出力:
    <notes_dir>/<stem>.md

音声が `transcripts/`（旧構成は `文字起こし/`）にある場合、既定の出力先は
その隣の `notes/`（旧構成は `ノート/`）になる。

使い方:
    python skills/university/note_generator.py <transcript.txt>
    python skills/university/note_generator.py <transcript.txt> --summary <summary.json>
    python skills/university/note_generator.py <transcript.txt> --out-dir <folder>
    python skills/university/note_generator.py <transcript.txt> --force
    python skills/university/note_generator.py <transcript.txt> --json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.skill import SkillContext, SkillResult, skill  # noqa: E402
from skills.university.summarize import (  # noqa: E402
    SummarizeError,
    default_out_dir,
    format_duration,
    format_timestamp,
    infer_course,
    parse_transcript,
)

BACKEND = "note-v1"
FALLBACK_INTERVAL_SEC = 300
FALLBACK_MAX_POINTS = 12


class NoteError(Exception):
    """ノート生成または出力の失敗。"""


class OutputExistsError(NoteError):
    """既存ノートを上書きしようとした。"""


@dataclass(frozen=True)
class NoteResult:
    transcript: Path
    markdown_path: Path
    summary_path: Path | None
    used_summary: bool
    warnings: tuple[str, ...] = ()
    skipped: bool = False

    def to_dict(self) -> dict:
        return {
            "transcript": str(self.transcript),
            "markdown_path": str(self.markdown_path),
            "summary_path": str(self.summary_path) if self.summary_path else None,
            "used_summary": self.used_summary,
            "skipped": self.skipped,
            "warnings": list(self.warnings),
        }


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + "…"


def _find_summary(
    transcript: Path,
    *,
    out_dir: Path | None,
    summary: str | Path | None,
) -> Path | None:
    if summary is not None:
        path = Path(summary).expanduser()
        if not path.exists():
            raise NoteError(f"要約 JSON が見つかりません: {path}")
        return path

    candidates: list[Path] = []
    if out_dir is not None:
        candidates.append(out_dir / f"{transcript.stem}.summary.json")
    candidates.append(default_out_dir(transcript) / f"{transcript.stem}.summary.json")
    candidates.append(transcript.parent / f"{transcript.stem}.summary.json")
    for path in candidates:
        if path.exists():
            return path
    return None


def _load_summary(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise NoteError(f"要約 JSON を読めません: {path}: {e}") from e
    if not isinstance(data, dict):
        raise NoteError(f"要約 JSON の形式が不正です: {path}")
    if not isinstance(data.get("key_points"), list) and not str(data.get("overview", "")).strip():
        raise NoteError(f"要約 JSON に概要も要点もありません: {path}")
    return data


def _fallback_points(segments: list[tuple[int, str]]) -> list[dict]:
    points: list[dict] = []
    last_seconds = segments[-1][0]
    used: set[int] = set()
    for boundary in range(0, last_seconds + 1, FALLBACK_INTERVAL_SEC):
        for index, (seconds, text) in enumerate(segments):
            if index not in used and seconds >= boundary:
                points.append(
                    {
                        "timestamp": format_timestamp(seconds),
                        "seconds": seconds,
                        "text": _clip(text, 160),
                    }
                )
                used.add(index)
                break
        if len(points) >= FALLBACK_MAX_POINTS:
            break
    return points


def _summary_points(summary: dict) -> list[dict]:
    points = summary.get("key_points")
    if not isinstance(points, list):
        return []
    cleaned = []
    for point in points:
        if not isinstance(point, dict):
            continue
        text = str(point.get("text", "")).strip()
        if not text:
            continue
        timestamp = str(point.get("timestamp", "")).strip()
        cleaned.append({"timestamp": timestamp, "text": text})
    return cleaned


def _summary_keywords(summary: dict) -> list[dict]:
    keywords = summary.get("keywords")
    if not isinstance(keywords, list):
        return []
    cleaned = []
    for keyword in keywords:
        if not isinstance(keyword, dict):
            continue
        term = str(keyword.get("term", "")).strip()
        if not term:
            continue
        cleaned.append({"term": term, "count": keyword.get("count", 0)})
    return cleaned


def render_note(
    *,
    transcript: Path,
    segments: list[tuple[int, str]],
    summary: dict | None,
    summary_path: Path | None,
    course: str | None,
) -> str:
    duration_sec = segments[-1][0]
    if summary is not None:
        try:
            duration_sec = int(summary.get("duration_sec", duration_sec))
        except (TypeError, ValueError):
            duration_sec = segments[-1][0]
    lines = [f"# {transcript.stem}", ""]
    if course:
        lines.append(f"- 科目: {course}")
    lines.append(f"- 元ファイル: `{transcript.name}`")
    if summary_path is not None:
        lines.append(f"- 要約: `{summary_path.name}`")
    else:
        lines.append("- 要約: なし（抜粋で代替）")
    lines.extend(
        [
            f"- 生成日時: {datetime.now().astimezone().isoformat(timespec='seconds')}",
            f"- 長さ: {format_duration(duration_sec)}",
            f"- 文字起こし: {len(segments)} セグメント",
            f"- ノート方式: {BACKEND}",
            "",
        ]
    )

    if summary is not None:
        overview = str(summary.get("overview", "")).strip()
        lines.extend(["## 概要", "", overview or "要約に概要がありません。", ""])

        keywords = _summary_keywords(summary)
        if keywords:
            lines.extend(["## キーワード", ""])
            for keyword in keywords:
                lines.append(f"- {keyword['term']} ({keyword['count']})")
            lines.append("")

        points = _summary_points(summary)
        point_heading = "## 要点"
    else:
        points = _fallback_points(segments)
        point_heading = "## 抜粋"

    lines.extend([point_heading, ""])
    if points:
        for point in points:
            timestamp = point.get("timestamp") or "??:??:??"
            lines.append(f"- **{timestamp}** {point['text']}")
    else:
        lines.append("- なし")
    lines.append("")

    lines.extend(
        [
            "<details>",
            f"<summary>文字起こし全文（{len(segments)} セグメント）</summary>",
            "",
        ]
    )
    for seconds, text in segments:
        lines.append(f"- **{format_timestamp(seconds)}** {text}")
    lines.extend(["", "</details>", ""])

    return "\n".join(lines)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def generate_note(
    transcript: str | Path,
    *,
    summary: str | Path | None = None,
    out_dir: str | Path | None = None,
    force: bool = False,
) -> NoteResult:
    path = Path(transcript).expanduser()
    if not path.exists():
        raise NoteError(f"文字起こしが見つかりません: {path}")
    if not path.is_file():
        raise NoteError(f"文字起こしがファイルではありません: {path}")

    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise NoteError(f"文字起こしを UTF-8 として読めません: {path}") from e

    try:
        segments, warnings = parse_transcript(text)
    except SummarizeError as e:
        raise NoteError(str(e)) from e

    destination = Path(out_dir).expanduser() if out_dir is not None else default_out_dir(path)
    summary_path = _find_summary(path, out_dir=destination, summary=summary)
    summary_data = _load_summary(summary_path) if summary_path else None

    course = None
    if summary_data is not None:
        course = summary_data.get("course") or None
    if not course:
        course = infer_course(path)

    markdown_path = destination / f"{path.stem}.md"
    if not force and markdown_path.exists():
        raise OutputExistsError(f"ノートが既に存在します（上書きするには --force）: {markdown_path}")

    content = render_note(
        transcript=path,
        segments=segments,
        summary=summary_data,
        summary_path=summary_path,
        course=course,
    )
    _atomic_write_text(markdown_path, content)

    return NoteResult(
        transcript=path,
        markdown_path=markdown_path,
        summary_path=summary_path,
        used_summary=summary_data is not None,
        warnings=tuple(warnings),
    )


@skill(
    "university.note",
    "0.1.0",
    "文字起こしと要約から Markdown ノートを生成する",
    capabilities=("university", "transcript", "summary", "notes", "markdown"),
    risk_level="low",
    input_schema={
        "transcript": "文字起こし TXT のパス（必須）",
        "summary": "要約 JSON のパス（任意。自動検出もする）",
        "out_dir": "出力先（任意）",
        "force": "既存ノートを上書きする（任意、既定 false）",
    },
    output_schema={"markdown_path": "生成した Markdown ノートのパス"},
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    transcript = payload.get("transcript")
    if not transcript:
        raise NoteError("payload.transcript は必須です")

    result = generate_note(
        transcript,
        summary=payload.get("summary"),
        out_dir=payload.get("out_dir"),
        force=bool(payload.get("force", False)),
    )
    return SkillResult(outputs=result.to_dict(), warnings=list(result.warnings))


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="文字起こしと要約から Markdown ノートを生成する")
    parser.add_argument("transcript", type=Path, help="文字起こし TXT")
    parser.add_argument("--summary", type=Path, help="要約 JSON (省略時は自動検出)")
    parser.add_argument("--out-dir", type=Path, help="出力先 (既定: transcripts の隣の notes)")
    parser.add_argument("--force", action="store_true", help="既存ノートを上書きする")
    parser.add_argument("--json", action="store_true", help="結果を JSON で出力する")
    args = parser.parse_args(argv)

    try:
        result = generate_note(
            args.transcript,
            summary=args.summary,
            out_dir=args.out_dir,
            force=args.force,
        )
    except (NoteError, OSError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
    else:
        print(f"ノート: {result.markdown_path}")
        print(f"要約: {result.summary_path.name if result.summary_path else 'なし'}")
        for warning in result.warnings:
            print(f"警告: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Lecture Summarizer

時刻付き文字起こしから、ローカル・決定論的に講義要約を生成する。
外部 API は使わない。意味的要約ではなく、重要文・キーワード・章立ての抽出である。

入力:
    [00:00:00] 本文
    [00:01:23] 本文

出力:
    <out_dir>/<stem>.summary.json
    <out_dir>/<stem>.summary.md

音声が `transcripts/`（旧構成は `文字起こし/`）にある場合、既定の出力先は
その隣の `notes/` になる。

使い方:
    python skills/university/summarize.py <transcript.txt>
    python skills/university/summarize.py <transcript.txt> --out-dir <folder>
    python skills/university/summarize.py <transcript.txt> --max-points 15
    python skills/university/summarize.py <transcript.txt> --force
    python skills/university/summarize.py <transcript.txt> --json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.skill import SkillContext, SkillResult, skill  # noqa: E402

SCHEMA_VERSION = 1
BACKEND = "extractive-v1"
DEFAULT_MAX_POINTS = 12
DEFAULT_OUTLINE_INTERVAL_SEC = 300
MAX_UNIT_CHARS = 160
MAX_UNIT_GAP_SEC = 25

TIMESTAMP_RE = re.compile(r"^\[(?:(\d{1,3}):)?(\d{1,2}):(\d{2})\]\s*(.*)$")
TOKEN_RE = re.compile(r"[一-龯々]{2,}|[ァ-ヴー]{3,}|[A-Za-z][A-Za-z0-9_+-]{2,}")
SENTENCE_END = ("。", "．", "！", "？", ".", "!", "?")
OUT_DIR_NAMES = {"transcripts": "notes", "文字起こし": "ノート"}

STOPWORDS = {
    "今回",
    "場合",
    "必要",
    "可能",
    "実際",
    "内容",
    "説明",
    "部分",
    "方法",
    "問題",
    "以上",
    "以下",
    "一つ",
    "最初",
    "最後",
    "同じ",
    "よう",
    "こちら",
    "そう",
    "これ",
    "それ",
    "あれ",
    "どこ",
    "もの",
    "こと",
    "ため",
    "ところ",
    "感じ",
    "話",
    "時点",
    "状態",
    "自分",
}


class SummarizeError(Exception):
    """要約または出力の失敗。"""


class OutputExistsError(SummarizeError):
    """既存出力を上書きしようとした。"""


@dataclass(frozen=True)
class SummaryResult:
    transcript: Path
    json_path: Path
    markdown_path: Path
    summary: dict
    warnings: tuple[str, ...] = ()
    skipped: bool = False

    def to_dict(self) -> dict:
        return {
            "transcript": str(self.transcript),
            "json_path": str(self.json_path),
            "markdown_path": str(self.markdown_path),
            "skipped": self.skipped,
            "warnings": list(self.warnings),
            "summary": self.summary,
        }


@dataclass(frozen=True)
class Unit:
    seconds: int
    text: str
    tokens: tuple[str, ...]


def format_timestamp(seconds: int) -> str:
    seconds = max(int(seconds), 0)
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def format_duration(seconds: int) -> str:
    seconds = max(int(seconds), 0)
    hours, remainder = divmod(seconds, 3600)
    minutes = remainder // 60
    if hours:
        return f"{hours}時間{minutes}分"
    return f"{minutes}分"


def default_out_dir(transcript: Path) -> Path:
    name = OUT_DIR_NAMES.get(transcript.parent.name)
    if name:
        return transcript.parent.parent / name
    return transcript.parent / "notes"


def infer_course(transcript: Path) -> str | None:
    if transcript.parent.name in OUT_DIR_NAMES:
        return transcript.parent.parent.name
    return None


def _clean_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", " ", normalized).strip()


def _parse_timestamp(match: re.Match) -> int:
    hours_text, minutes_text, seconds_text = match.group(1), match.group(2), match.group(3)
    hours = int(hours_text) if hours_text is not None else None
    minutes = int(minutes_text)
    seconds = int(seconds_text)
    if seconds >= 60 or (hours is not None and minutes >= 60):
        raise ValueError("時刻の範囲が不正です")
    return (hours or 0) * 3600 + minutes * 60 + seconds


def parse_transcript(text: str) -> tuple[list[tuple[int, str]], list[str]]:
    segments: list[tuple[int, str]] = []
    warnings: list[str] = []
    ignored = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = TIMESTAMP_RE.match(line)
        if not match:
            if segments:
                seconds, previous = segments[-1]
                segments[-1] = (seconds, _clean_text(f"{previous} {line}"))
            else:
                ignored += 1
            continue
        try:
            seconds = _parse_timestamp(match)
        except ValueError:
            ignored += 1
            continue
        body = _clean_text(match.group(4))
        if body:
            segments.append((seconds, body))

    if ignored:
        warnings.append(f"時刻なし・不正な行を {ignored} 行スキップしました")
    if not segments:
        raise SummarizeError("時刻付きの本文が見つかりません")

    segments.sort(key=lambda item: item[0])
    return segments, warnings


def _tokens(text: str) -> tuple[str, ...]:
    normalized = unicodedata.normalize("NFKC", text).lower()
    return tuple(
        token
        for token in TOKEN_RE.findall(normalized)
        if token not in STOPWORDS and not token.isdigit()
    )


def _build_units(segments: list[tuple[int, str]]) -> list[Unit]:
    units: list[Unit] = []
    buffer: list[str] = []
    start: int | None = None
    last: int | None = None

    def flush() -> None:
        nonlocal buffer
        if not buffer or start is None:
            return
        text = _clean_text(" ".join(buffer))
        if text:
            units.append(Unit(seconds=start, text=text, tokens=_tokens(text)))
        buffer = []

    for seconds, text in segments:
        proposed = " ".join([*buffer, text])
        if buffer and (
            (last is not None and seconds - last > MAX_UNIT_GAP_SEC)
            or len(proposed) > MAX_UNIT_CHARS
        ):
            flush()

        if not buffer:
            start = seconds
        buffer.append(text)
        last = seconds

        if text.endswith(SENTENCE_END) and len(" ".join(buffer)) >= 60:
            flush()

    flush()
    return units


def _score_units(units: list[Unit]) -> list[float]:
    frequency: Counter[str] = Counter()
    unit_tokens: list[Counter[str]] = []
    for unit in units:
        counts = Counter(unit.tokens)
        unit_tokens.append(counts)
        frequency.update(counts)

    if not frequency:
        return [0.0 for _ in units]

    raw_scores: list[float] = []
    for index, (unit, counts) in enumerate(zip(units, unit_tokens, strict=True)):
        unique = set(counts)
        if not unique:
            raw_scores.append(0.01)
            continue
        signal = sum(frequency[token] for token in unique) / math.sqrt(len(unique))
        length_factor = min(max(len(unit.text) / 80, 0.5), 1.5)
        position_factor = 1.15 if index == 0 else (1.05 if index >= len(units) * 0.85 else 1.0)
        raw_scores.append(signal * length_factor * position_factor)

    peak = max(raw_scores) or 1.0
    return [score / peak for score in raw_scores]


def _select_indices(units: list[Unit], scores: list[float], max_points: int) -> list[int]:
    count = min(max_points, len(units))
    if count == 0:
        return []

    chosen: set[int] = {0}
    if count >= 2:
        chosen.add(len(units) - 1)

    selected_tokens: set[str] = set()
    for index in chosen:
        selected_tokens.update(units[index].tokens)

    remaining = [index for index in range(len(units)) if index not in chosen]
    while len(chosen) < count and remaining:
        def value(index: int) -> float:
            tokens = set(units[index].tokens)
            union = tokens | selected_tokens
            overlap = len(tokens & selected_tokens) / len(union) if union else 0.0
            return scores[index] * (1.0 - 0.55 * overlap)

        best = max(remaining, key=value)
        chosen.add(best)
        remaining.remove(best)
        selected_tokens.update(units[best].tokens)

    return sorted(chosen)


def _keywords(units: list[Unit], limit: int = 10) -> list[dict]:
    frequency: Counter[str] = Counter()
    for unit in units:
        frequency.update(unit.tokens)
    ordered = sorted(frequency.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
    return [{"term": term, "count": count} for term, count in ordered[:limit]]


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + "…"


def _outline(units: list[Unit], interval_sec: int, duration_sec: int) -> list[dict]:
    outline: list[dict] = []
    used: set[int] = set()
    for boundary in range(0, duration_sec + 1, interval_sec):
        for index, unit in enumerate(units):
            if index not in used and unit.seconds >= boundary:
                outline.append(
                    {
                        "timestamp": format_timestamp(unit.seconds),
                        "seconds": unit.seconds,
                        "text": _clip(unit.text, 120),
                    }
                )
                used.add(index)
                break
    return outline


def build_summary(
    segments: list[tuple[int, str]],
    *,
    source_name: str,
    course: str | None,
    max_points: int,
    outline_interval_sec: int,
) -> dict:
    units = _build_units(segments)
    if not units:
        raise SummarizeError("要約できる本文がありません")

    scores = _score_units(units)
    indices = _select_indices(units, scores, max_points)
    duration_sec = segments[-1][0]

    key_points = [
        {
            "timestamp": format_timestamp(units[index].seconds),
            "seconds": units[index].seconds,
            "text": units[index].text,
            "score": round(scores[index], 4),
        }
        for index in indices
    ]
    overview = _clip(" ".join(unit.text for unit in units[:3]), 300)

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "backend": BACKEND,
        "source": source_name,
        "course": course,
        "duration_sec": duration_sec,
        "segment_count": len(segments),
        "unit_count": len(units),
        "overview": overview,
        "keywords": _keywords(units),
        "key_points": key_points,
        "outline": _outline(units, outline_interval_sec, duration_sec),
    }


def render_markdown(summary: dict) -> str:
    lines = [
        f"# {Path(summary['source']).stem} 要約",
        "",
        f"- 元ファイル: {summary['source']}",
    ]
    if summary.get("course"):
        lines.append(f"- 科目: {summary['course']}")
    lines.extend(
        [
            f"- 生成日時: {summary['generated_at']}",
            f"- 長さ: {format_duration(summary['duration_sec'])}",
            f"- 方式: {summary['backend']}（ローカル抽出。意味的要約ではありません）",
            "",
            "## 概要",
            "",
            summary["overview"],
            "",
            "## キーワード",
            "",
        ]
    )
    if summary["keywords"]:
        for keyword in summary["keywords"]:
            lines.append(f"- {keyword['term']} ({keyword['count']})")
    else:
        lines.append("- なし")

    lines.extend(["", "## 要点", ""])
    if summary["key_points"]:
        for point in summary["key_points"]:
            lines.append(f"- **{point['timestamp']}** {point['text']}")
    else:
        lines.append("- なし")

    if summary["outline"]:
        lines.extend(["", "## 章立て", ""])
        for item in summary["outline"]:
            lines.append(f"- **{item['timestamp']}** {item['text']}")

    return "\n".join(lines) + "\n"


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


def summarize_transcript(
    transcript: str | Path,
    *,
    out_dir: str | Path | None = None,
    max_points: int = DEFAULT_MAX_POINTS,
    outline_interval_sec: int = DEFAULT_OUTLINE_INTERVAL_SEC,
    force: bool = False,
) -> SummaryResult:
    path = Path(transcript).expanduser()
    if not path.exists():
        raise SummarizeError(f"文字起こしが見つかりません: {path}")
    if not path.is_file():
        raise SummarizeError(f"文字起こしがファイルではありません: {path}")
    if max_points < 1:
        raise SummarizeError("max_points は 1 以上で指定してください")
    if outline_interval_sec < 1:
        raise SummarizeError("outline_interval は 1 秒以上で指定してください")

    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise SummarizeError(f"文字起こしを UTF-8 として読めません: {path}") from e

    segments, warnings = parse_transcript(text)
    summary = build_summary(
        segments,
        source_name=path.name,
        course=infer_course(path),
        max_points=max_points,
        outline_interval_sec=outline_interval_sec,
    )

    destination = Path(out_dir).expanduser() if out_dir is not None else default_out_dir(path)
    destination.mkdir(parents=True, exist_ok=True)
    json_path = destination / f"{path.stem}.summary.json"
    markdown_path = destination / f"{path.stem}.summary.md"

    if not force and (json_path.exists() or markdown_path.exists()):
        raise OutputExistsError(
            f"要約が既に存在します（上書きするには --force）: {markdown_path}"
        )

    _atomic_write_text(json_path, json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    _atomic_write_text(markdown_path, render_markdown(summary))

    return SummaryResult(
        transcript=path,
        json_path=json_path,
        markdown_path=markdown_path,
        summary=summary,
        warnings=tuple(warnings),
    )


@skill(
    "university.summarize",
    "0.1.0",
    "時刻付き文字起こしからローカル抽出要約を生成する",
    capabilities=("university", "transcript", "summary", "markdown"),
    risk_level="low",
    input_schema={
        "transcript": "文字起こし TXT のパス（必須）",
        "out_dir": "出力先（任意）",
        "max_points": "要点の最大数（任意、既定 12）",
        "force": "既存出力を上書きする（任意、既定 false）",
    },
    output_schema={
        "json_path": "要約 JSON のパス",
        "markdown_path": "要約 Markdown のパス",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    transcript = payload.get("transcript")
    if not transcript:
        raise SummarizeError("payload.transcript は必須です")

    result = summarize_transcript(
        transcript,
        out_dir=payload.get("out_dir"),
        max_points=int(payload.get("max_points", DEFAULT_MAX_POINTS)),
        outline_interval_sec=int(
            payload.get("outline_interval_sec", DEFAULT_OUTLINE_INTERVAL_SEC)
        ),
        force=bool(payload.get("force", False)),
    )
    return SkillResult(outputs=result.to_dict(), warnings=list(result.warnings))


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="時刻付き文字起こしから要約を生成する")
    parser.add_argument("transcript", type=Path, help="文字起こし TXT")
    parser.add_argument("--out-dir", type=Path, help="出力先 (既定: transcripts の隣の notes)")
    parser.add_argument(
        "--max-points",
        type=int,
        default=DEFAULT_MAX_POINTS,
        help=f"要点の最大数 (既定: {DEFAULT_MAX_POINTS})",
    )
    parser.add_argument(
        "--outline-interval",
        type=int,
        default=DEFAULT_OUTLINE_INTERVAL_SEC,
        help=f"章立ての間隔秒 (既定: {DEFAULT_OUTLINE_INTERVAL_SEC})",
    )
    parser.add_argument("--force", action="store_true", help="既存の要約を上書きする")
    parser.add_argument("--json", action="store_true", help="結果を JSON で出力する")
    args = parser.parse_args(argv)

    try:
        result = summarize_transcript(
            args.transcript,
            out_dir=args.out_dir,
            max_points=args.max_points,
            outline_interval_sec=args.outline_interval,
            force=args.force,
        )
    except (SummarizeError, OSError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
    else:
        print(f"要約: {result.markdown_path}")
        print(f"JSON: {result.json_path}")
        print(f"要点: {len(result.summary['key_points'])} 件")
        for warning in result.warnings:
            print(f"警告: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

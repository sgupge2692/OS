#!/usr/bin/env python3
"""Transcribe (v2)

音声ファイル(m4a など)をローカルで文字起こしして .txt を出力する。
Apple Silicon 上で mlx-whisper を使う(外部 API 不要)。

出力先:
    音声が audio/ にある場合は、その隣の transcripts/(旧構成の「音声」なら「文字起こし」)。
    それ以外は音声と同じフォルダ。--out-dir で指定もできる。

使い方:
    python skills/university/transcribe.py <音声ファイル>
    python skills/university/transcribe.py <音声ファイル> --out-dir <出力フォルダ>
    python skills/university/transcribe.py <音声ファイル> --model mlx-community/whisper-small-mlx
    python skills/university/transcribe.py <音声ファイル> --force   # 出力済みでも上書き
"""

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MODEL = "mlx-community/whisper-medium-mlx"
DEFAULT_LANGUAGE = "ja"

# 音声フォルダ名 -> 文字起こしフォルダ名(音声がこの名前のフォルダにあれば、隣の対応するフォルダへ出力)
OUT_DIR_NAMES = {
    "audio": "transcripts",   # data/university/<科目>/audio -> transcripts
    "音声": "文字起こし",        # 旧構成(デスクトップの科目フォルダ)
}


class TranscriptionError(Exception):
    """文字起こしまたは出力検証の失敗。"""


@dataclass
class TranscriptionResult:
    output: Path
    segment_count: int = 0
    skipped: bool = False


def fmt_time(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def default_out_dir(audio: Path) -> Path:
    name = OUT_DIR_NAMES.get(audio.parent.name)
    if name:
        return audio.parent.parent / name
    return audio.parent


def _load_transcriber() -> Callable:
    try:
        import mlx_whisper
    except ImportError as e:
        raise TranscriptionError(
            "mlx-whisper が入っていません (uv pip install mlx-whisper)"
        ) from e
    return mlx_whisper.transcribe


def _format_segments(segments: list[dict]) -> list[str]:
    lines = []
    for seg in segments:
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        lines.append(f"[{fmt_time(float(seg.get('start', 0)))}] {text}\n")
    return lines


def transcribe_file(
    audio_path: str | Path,
    out_dir: str | Path | None = None,
    model: str = DEFAULT_MODEL,
    force: bool = False,
    language: str = DEFAULT_LANGUAGE,
    transcriber: Callable | None = None,
) -> TranscriptionResult:
    """音声を文字起こしして txt を書き出す。空文字なら失敗として扱う。"""
    audio = Path(audio_path).expanduser()
    if not audio.is_file():
        raise TranscriptionError(f"ファイルが見つかりません: {audio}")

    out_dir_path = Path(out_dir).expanduser() if out_dir else default_out_dir(audio)
    out = out_dir_path / f"{audio.stem}.txt"

    if out.exists() and not force:
        if out.stat().st_size == 0:
            raise TranscriptionError(
                f"既存の文字起こしが空です。作り直すには --force を指定してください: {out}"
            )
        return TranscriptionResult(output=out, skipped=True)

    out_dir_path.mkdir(parents=True, exist_ok=True)

    if transcriber is None:
        transcriber = _load_transcriber()

    try:
        result = transcriber(str(audio), path_or_hf_repo=model, language=language)
    except TranscriptionError:
        raise
    except Exception as e:
        raise TranscriptionError(f"文字起こしに失敗しました: {e}") from e

    lines = _format_segments(list((result or {}).get("segments") or []))
    if not lines:
        raise TranscriptionError("文字起こし結果が空でした")

    tmp = out.with_suffix(".txt.part")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(lines)
        if tmp.stat().st_size == 0:
            raise TranscriptionError("文字起こし結果が空でした")
        tmp.replace(out)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    return TranscriptionResult(output=out, segment_count=len(lines))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="音声を文字起こしして txt を出力する")
    parser.add_argument("audio", type=Path, help="音声ファイルのパス")
    parser.add_argument("--out-dir", type=Path, help="出力フォルダ (既定: 音声の隣の「transcripts」)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"モデル (既定: {DEFAULT_MODEL})")
    parser.add_argument("--language", default=DEFAULT_LANGUAGE, help=f"言語 (既定: {DEFAULT_LANGUAGE})")
    parser.add_argument("--force", action="store_true", help="出力済みでも上書きする")
    parser.add_argument("--json", action="store_true", help="結果を JSON で出力する")
    args = parser.parse_args(argv)

    try:
        result = transcribe_file(
            args.audio,
            out_dir=args.out_dir,
            model=args.model,
            force=args.force,
            language=args.language,
        )
    except TranscriptionError as e:
        if args.json:
            print(json.dumps({"status": "error", "error": str(e)}, ensure_ascii=False))
        else:
            print(f"エラー: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    "status": "skipped" if result.skipped else "transcribed",
                    "output": str(result.output),
                    "segment_count": result.segment_count,
                },
                ensure_ascii=False,
            )
        )
    elif result.skipped:
        print(f"スキップ: 既に存在します: {result.output}")
    else:
        print(f"完了: {result.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

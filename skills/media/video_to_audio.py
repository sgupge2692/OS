#!/usr/bin/env python3
"""Video To Audio (v2)

MP4 などの動画から音声(m4a / AAC 128kbps)を取り出す。
既存の m4a は --force がない限り上書きしない。途中経過は一時ファイルに書き、
検証に成功したときだけ atomic rename する。

使い方:
    python skills/media/video_to_audio.py <video_file>
    python skills/media/video_to_audio.py <video_file> --out-dir <folder>
    python skills/media/video_to_audio.py <video_file> --force
    python skills/media/video_to_audio.py <video_file> --json
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_BITRATE = "128k"


class ConversionError(Exception):
    """音声化または出力検証の失敗。"""


@dataclass
class ConversionResult:
    output: Path
    duration_sec: float
    skipped: bool = False


def _parse_duration(data: dict) -> float:
    streams = data.get("streams") or []
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if not audio:
        raise ConversionError("音声ストリームがありません")

    values = []
    for source in (audio[0].get("duration"), (data.get("format") or {}).get("duration")):
        try:
            values.append(float(source))
        except (TypeError, ValueError):
            continue
    if not values or max(values) <= 0:
        raise ConversionError("音声の長さを確認できません")
    return max(values)


def validate_audio(
    path: Path,
    ffprobe: str = "ffprobe",
    runner=subprocess.run,
) -> float:
    """ffprobe で音声ストリームと長さを検証し、長さ(秒)を返す。"""
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=codec_type,duration",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(path),
    ]
    try:
        proc = runner(cmd, check=False, capture_output=True, text=True)
    except FileNotFoundError as e:
        raise ConversionError(f"ffprobe が見つかりません: {e}") from e
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip()
        raise ConversionError(f"ffprobe に失敗しました: {detail or proc.returncode}")
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as e:
        raise ConversionError("ffprobe の出力を解析できません") from e
    return _parse_duration(data)


def convert(
    video_path: str | Path,
    out_dir: str | Path | None = None,
    force: bool = False,
    bitrate: str = DEFAULT_BITRATE,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    runner=subprocess.run,
) -> ConversionResult:
    """動画を m4a に変換する。既存の有効な出力は --force なしでスキップする。"""
    video = Path(video_path).expanduser()
    if not video.is_file():
        raise ConversionError(f"ファイルが見つかりません: {video}")

    out_dir_path = Path(out_dir).expanduser() if out_dir else video.parent
    out_dir_path.mkdir(parents=True, exist_ok=True)
    output = out_dir_path / f"{video.stem}.m4a"

    if output.exists() and not force:
        try:
            duration = validate_audio(output, ffprobe=ffprobe, runner=runner)
        except ConversionError as e:
            raise ConversionError(
                f"既存の音声が不正です。上書きするには --force を指定してください: {output} ({e})"
            ) from e
        return ConversionResult(output=output, duration_sec=duration, skipped=True)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{video.stem}.", suffix=".part.m4a", dir=out_dir_path
    )
    os.close(fd)
    tmp = Path(tmp_name)

    cmd = [
        ffmpeg,
        "-nostdin",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video),
        "-vn",
        "-c:a",
        "aac",
        "-b:a",
        bitrate,
        str(tmp),
    ]

    try:
        try:
            proc = runner(cmd, check=False, capture_output=True, text=True)
        except FileNotFoundError as e:
            raise ConversionError(f"ffmpeg が見つかりません: {e}") from e
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip()
            raise ConversionError(f"ffmpeg に失敗しました: {detail or proc.returncode}")

        duration = validate_audio(tmp, ffprobe=ffprobe, runner=runner)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise ConversionError("変換結果が空です")
        os.replace(tmp, output)
        os.chmod(output, 0o644)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    return ConversionResult(output=output, duration_sec=duration)


def _print_result(result: ConversionResult, as_json: bool) -> None:
    if as_json:
        print(
            json.dumps(
                {
                    "status": "skipped" if result.skipped else "converted",
                    "output": str(result.output),
                    "duration_sec": round(result.duration_sec, 3),
                },
                ensure_ascii=False,
            )
        )
    elif result.skipped:
        print(f"スキップ: 既に有効な音声があります: {result.output}")
    else:
        print(f"完了: {result.output} ({result.duration_sec:.1f}秒)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="動画から音声(m4a)を取り出す")
    parser.add_argument("video", type=Path, help="動画ファイルのパス")
    parser.add_argument("--out-dir", type=Path, help="出力フォルダ (既定: 動画と同じフォルダ)")
    parser.add_argument("--force", action="store_true", help="既存の音声があっても上書きする")
    parser.add_argument("--bitrate", default=DEFAULT_BITRATE, help=f"音声ビットレート (既定: {DEFAULT_BITRATE})")
    parser.add_argument("--json", action="store_true", help="結果を JSON で出力する")
    args = parser.parse_args(argv)

    try:
        result = convert(
            args.video,
            out_dir=args.out_dir,
            force=args.force,
            bitrate=args.bitrate,
        )
    except ConversionError as e:
        if args.json:
            print(json.dumps({"status": "error", "error": str(e)}, ensure_ascii=False))
        else:
            print(f"エラー: {e}", file=sys.stderr)
        return 1

    _print_result(result, args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())

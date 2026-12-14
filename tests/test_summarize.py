import json

import pytest

from core.registry import SkillRegistry
from skills.registry import build_registry
from skills.university import summarize


def make_transcript(tmp_path, name="lecture.txt", lines=None):
    path = tmp_path / "course" / "transcripts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines or DEFAULT_LINES) + "\n", encoding="utf-8")
    return path


DEFAULT_LINES = [
    "[00:00:00] オペレーティングシステムの講義を始めます。プロセスの基本について説明します。",
    "[00:00:10] プロセスとは実行中のプログラムのことです。プロセスはメモリ空間を持ちます。",
    "[00:00:20] 複数のプロセスを同時に実行する仕組みを多重プロセスと呼びます。",
    "[00:00:30] プロセスは生成され、実行され、終了します。親プロセスが子プロセスを作ります。",
    "[00:00:40] スレッドはプロセス内の実行単位です。スレッドはメモリを共有します。",
    "[00:00:50] プロセス間通信にはパイプや共有メモリを使います。",
    "[00:01:00] 共有メモリは高速ですが同期が必要です。パイプは順序を保証します。",
    "[00:01:10] 排他制御にはセマフォやミューテックスを使います。",
    "[00:01:20] デッドロックは複数のプロセスが互いに待ち合う状態です。",
    "[00:01:30] デッドロックを防ぐには資源の獲得順序を統一します。",
    "[00:01:40] スケジューラは実行するプロセスを選択します。",
    "[00:01:50] ラウンドロビンは時間片でプロセスを切り替えます。",
    "[00:02:00] 優先度スケジューリングは重要なプロセスを先に実行します。",
    "[00:02:10] コンテキストスイッチにはコストがかかります。",
    "[00:02:20] プロセスの状態には実行可能、実行中、待機があります。",
    "[00:02:30] 状態遷移を理解することが重要です。",
    "[00:02:40] 本日のまとめとして、プロセスとスレッドの違いを確認します。",
    "[00:02:50] 次回はプロセス間通信の詳細を扱います。",
]


def test_parse_transcript_merges_untimed_lines():
    segments, warnings = summarize.parse_transcript(
        "[00:01:02] 見出し\n続きの文\n[00:01:10] 次の文"
    )

    assert segments[0] == (62, "見出し 続きの文")
    assert segments[1] == (70, "次の文")
    assert warnings == []


def test_parse_transcript_skips_invalid_timestamp():
    segments, warnings = summarize.parse_transcript(
        "前置き\n[00:00:00] 本文\n[00:99:00] 不正"
    )

    assert segments == [(0, "本文")]
    assert warnings


def test_summarize_creates_files_and_schema(tmp_path):
    transcript = make_transcript(tmp_path)

    result = summarize.summarize_transcript(transcript, max_points=6)

    assert result.markdown_path.exists()
    assert result.json_path.exists()
    summary = json.loads(result.json_path.read_text(encoding="utf-8"))
    assert summary["schema_version"] == summarize.SCHEMA_VERSION
    assert summary["backend"] == summarize.BACKEND
    assert summary["source"] == "lecture.txt"
    assert summary["course"] == "course"
    assert summary["duration_sec"] == 170
    assert summary["segment_count"] == len(DEFAULT_LINES)
    assert 1 <= len(summary["key_points"]) <= 6
    seconds = [point["seconds"] for point in summary["key_points"]]
    assert seconds == sorted(seconds)
    assert any(keyword["term"] == "プロセス" for keyword in summary["keywords"])
    assert summary["overview"]
    assert summary["outline"]

    markdown = result.markdown_path.read_text(encoding="utf-8")
    assert "## 要点" in markdown
    assert "## キーワード" in markdown
    assert "プロセス" in markdown


def test_summarize_uses_default_notes_dir(tmp_path):
    transcript = make_transcript(tmp_path)

    result = summarize.summarize_transcript(transcript)

    assert result.markdown_path.parent == transcript.parent.parent / "notes"
    assert result.json_path.parent == transcript.parent.parent / "notes"


def test_existing_output_requires_force(tmp_path):
    transcript = make_transcript(tmp_path)
    summarize.summarize_transcript(transcript)

    with pytest.raises(summarize.OutputExistsError):
        summarize.summarize_transcript(transcript)

    result = summarize.summarize_transcript(transcript, force=True)
    assert result.markdown_path.exists()


def test_max_points_is_respected(tmp_path):
    transcript = make_transcript(tmp_path)

    result = summarize.summarize_transcript(transcript, max_points=3)

    assert len(result.summary["key_points"]) == 3


def test_unicode_filename_and_short_transcript(tmp_path):
    transcript = make_transcript(
        tmp_path,
        name="講義 第1回 (後半).txt",
        lines=["[00:00:00] 短い講義です。重要なプロセスの話をします。"],
    )

    result = summarize.summarize_transcript(transcript, out_dir=tmp_path / "出力先")

    assert result.markdown_path.name == "講義 第1回 (後半).summary.md"
    assert result.markdown_path.parent == tmp_path / "出力先"
    assert result.summary["key_points"][0]["text"]


def test_empty_transcript_fails(tmp_path):
    transcript = make_transcript(tmp_path, lines=["", "  "])

    with pytest.raises(summarize.SummarizeError, match="時刻付き"):
        summarize.summarize_transcript(transcript)


def test_no_timestamp_fails(tmp_path):
    transcript = make_transcript(tmp_path, lines=["時刻のない本文だけです"])

    with pytest.raises(summarize.SummarizeError, match="時刻付き"):
        summarize.summarize_transcript(transcript)


def test_skill_run_via_registry(tmp_path):
    transcript = make_transcript(tmp_path)
    registry = build_registry()

    assert "university.summarize" in registry
    result = registry.run("university.summarize", {"transcript": str(transcript)})

    assert result.status == "ok"
    assert result.outputs["markdown_path"].endswith(".summary.md")
    assert result.errors == []
    assert result.duration_ms >= 0


def test_skill_run_requires_transcript():
    registry = SkillRegistry()
    from skills.university.summarize import run

    registry.register(summarize.SKILL_SPEC, run)
    result = registry.run("university.summarize", {})

    assert result.status == "error"
    assert any("transcript" in error for error in result.errors)


def test_cli_json(tmp_path, capsys):
    transcript = make_transcript(tmp_path)
    out_dir = tmp_path / "out"

    rc = summarize.main(
        [str(transcript), "--out-dir", str(out_dir), "--max-points", "4", "--json"]
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["source"] == "lecture.txt"
    assert len(payload["summary"]["key_points"]) == 4
    assert (out_dir / "lecture.summary.md").exists()

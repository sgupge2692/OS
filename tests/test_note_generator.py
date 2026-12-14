import json

import pytest

from skills.registry import build_registry
from skills.university import note_generator, summarize

LINES = [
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
    "[00:02:00] 本日のまとめとして、プロセスとスレッドの違いを確認します。",
]


def make_transcript(tmp_path, name="lecture.txt", lines=None):
    path = tmp_path / "course" / "transcripts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines or LINES) + "\n", encoding="utf-8")
    return path


def test_note_with_summary(tmp_path):
    transcript = make_transcript(tmp_path)
    summary = summarize.summarize_transcript(transcript)

    result = note_generator.generate_note(transcript)

    assert result.markdown_path == tmp_path / "course" / "notes" / "lecture.md"
    assert result.used_summary is True
    assert result.summary_path == summary.json_path
    content = result.markdown_path.read_text(encoding="utf-8")
    assert "# lecture" in content
    assert "- 科目: course" in content
    assert "- 要約: `lecture.summary.json`" in content
    assert "## 概要" in content
    assert "## キーワード" in content
    assert "## 要点" in content
    assert "<details>" in content
    assert "文字起こし全文" in content
    assert "**00:00:00**" in content


def test_note_without_summary_uses_excerpts(tmp_path):
    transcript = make_transcript(tmp_path)

    result = note_generator.generate_note(transcript)

    assert result.used_summary is False
    assert result.summary_path is None
    content = result.markdown_path.read_text(encoding="utf-8")
    assert "- 要約: なし" in content
    assert "## 抜粋" in content
    assert "## 要点" not in content
    assert "**00:00:00**" in content


def test_existing_note_requires_force(tmp_path):
    transcript = make_transcript(tmp_path)
    note_generator.generate_note(transcript)

    with pytest.raises(note_generator.OutputExistsError):
        note_generator.generate_note(transcript)

    result = note_generator.generate_note(transcript, force=True)
    assert result.markdown_path.exists()


def test_explicit_summary_and_custom_out_dir(tmp_path):
    transcript = make_transcript(tmp_path)
    summary = summarize.summarize_transcript(transcript)
    custom = tmp_path / "custom"

    result = note_generator.generate_note(
        transcript,
        summary=summary.json_path,
        out_dir=custom,
    )

    assert result.markdown_path == custom / "lecture.md"
    assert result.summary_path == summary.json_path


def test_auto_detects_summary_from_default_notes(tmp_path):
    transcript = make_transcript(tmp_path)
    summarize.summarize_transcript(transcript)
    custom = tmp_path / "custom"

    result = note_generator.generate_note(transcript, out_dir=custom)

    assert result.used_summary is True
    assert result.markdown_path == custom / "lecture.md"


def test_missing_explicit_summary_fails(tmp_path):
    transcript = make_transcript(tmp_path)

    with pytest.raises(note_generator.NoteError, match="見つかりません"):
        note_generator.generate_note(transcript, summary=tmp_path / "missing.json")


def test_invalid_summary_fails(tmp_path):
    transcript = make_transcript(tmp_path)
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")

    with pytest.raises(note_generator.NoteError, match="要約 JSON"):
        note_generator.generate_note(transcript, summary=bad)


def test_summary_without_content_fails(tmp_path):
    transcript = make_transcript(tmp_path)
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"source": "lecture.txt"}), encoding="utf-8")

    with pytest.raises(note_generator.NoteError, match="概要も要点"):
        note_generator.generate_note(transcript, summary=empty)


def test_unicode_filename(tmp_path):
    transcript = make_transcript(tmp_path, name="講義 第1回 (後半).txt")

    result = note_generator.generate_note(transcript, out_dir=tmp_path / "出力先")

    assert result.markdown_path.name == "講義 第1回 (後半).md"
    assert result.markdown_path.exists()


def test_empty_transcript_fails(tmp_path):
    transcript = make_transcript(tmp_path, lines=["", "  "])

    with pytest.raises(note_generator.NoteError, match="時刻付き"):
        note_generator.generate_note(transcript)


def test_skill_registered_and_runs(tmp_path):
    transcript = make_transcript(tmp_path)
    registry = build_registry()

    assert "university.note" in registry
    result = registry.run("university.note", {"transcript": str(transcript)})

    assert result.status == "ok"
    assert result.outputs["used_summary"] is False
    assert result.outputs["markdown_path"].endswith(".md")


def test_skill_run_requires_transcript():
    result = build_registry().run("university.note", {})

    assert result.status == "error"
    assert any("transcript" in error for error in result.errors)


def test_cli_json(tmp_path, capsys):
    transcript = make_transcript(tmp_path)

    rc = note_generator.main([str(transcript), "--out-dir", str(tmp_path / "out"), "--json"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["used_summary"] is False
    assert payload["markdown_path"].endswith("lecture.md")
    assert (tmp_path / "out" / "lecture.md").exists()

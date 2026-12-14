import json
from pathlib import Path

import pytest

from skills.university import transcribe as tr


class FakeTranscriber:
    def __init__(self, segments=None, error=None):
        self.segments = segments
        self.error = error
        self.calls = []

    def __call__(self, path, **kwargs):
        self.calls.append((path, kwargs))
        if self.error:
            raise self.error
        if self.segments is None:
            self.segments = [
                {"start": 0, "text": " こんにちは "},
                {"start": 61.9, "text": "次の話"},
                {"start": 3661, "text": "   "},
            ]
        return {"segments": self.segments}


@pytest.fixture
def audio(tmp_path):
    p = tmp_path / "講義 第１回.m4a"
    p.write_bytes(b"audio")
    return p


def test_fmt_time():
    assert tr.fmt_time(0) == "00:00:00"
    assert tr.fmt_time(59.9) == "00:00:59"
    assert tr.fmt_time(3661) == "01:01:01"


def test_default_out_dir_maps_audio_to_transcripts(tmp_path):
    audio = tmp_path / "course" / "audio" / "a.m4a"
    assert tr.default_out_dir(audio) == tmp_path / "course" / "transcripts"


def test_default_out_dir_maps_legacy_names(tmp_path):
    audio = tmp_path / "course" / "音声" / "a.m4a"
    assert tr.default_out_dir(audio) == tmp_path / "course" / "文字起こし"


def test_default_out_dir_falls_back_to_same_folder(tmp_path):
    audio = tmp_path / "other" / "a.m4a"
    assert tr.default_out_dir(audio) == tmp_path / "other"


def test_transcribe_writes_timestamped_txt(audio, tmp_path):
    fake = FakeTranscriber()
    out_dir = tmp_path / "transcripts"

    result = tr.transcribe_file(audio, out_dir=out_dir, transcriber=fake)

    assert result.skipped is False
    assert result.segment_count == 2
    assert result.output == out_dir / "講義 第１回.txt"
    assert result.output.read_text(encoding="utf-8") == (
        "[00:00:00] こんにちは\n[00:01:01] 次の話\n"
    )
    assert not (out_dir / "講義 第１回.txt.part").exists()
    assert fake.calls[0][0] == str(audio)
    assert fake.calls[0][1]["language"] == "ja"
    assert fake.calls[0][1]["path_or_hf_repo"] == tr.DEFAULT_MODEL


def test_uses_default_out_dir_beside_audio(tmp_path):
    audio = tmp_path / "course" / "audio" / "a.m4a"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"audio")

    result = tr.transcribe_file(audio, transcriber=FakeTranscriber())

    assert result.output == tmp_path / "course" / "transcripts" / "a.txt"


def test_existing_output_is_skipped(audio, tmp_path):
    out = tmp_path / "transcripts" / "講義 第１回.txt"
    out.parent.mkdir(parents=True)
    out.write_text("既存\n", encoding="utf-8")
    fake = FakeTranscriber()

    result = tr.transcribe_file(audio, out_dir=out.parent, transcriber=fake)

    assert result.skipped is True
    assert out.read_text(encoding="utf-8") == "既存\n"
    assert fake.calls == []


def test_force_regenerates_existing(audio, tmp_path):
    out = tmp_path / "transcripts" / "講義 第１回.txt"
    out.parent.mkdir(parents=True)
    out.write_text("既存\n", encoding="utf-8")

    result = tr.transcribe_file(audio, out_dir=out.parent, force=True, transcriber=FakeTranscriber())

    assert result.skipped is False
    assert "こんにちは" in out.read_text(encoding="utf-8")


def test_empty_existing_requires_force(audio, tmp_path):
    out = tmp_path / "transcripts" / "講義 第１回.txt"
    out.parent.mkdir(parents=True)
    out.write_text("", encoding="utf-8")
    fake = FakeTranscriber()

    with pytest.raises(tr.TranscriptionError, match="--force"):
        tr.transcribe_file(audio, out_dir=out.parent, transcriber=fake)
    assert fake.calls == []


def test_empty_segments_is_failure(audio, tmp_path):
    out_dir = tmp_path / "transcripts"
    with pytest.raises(tr.TranscriptionError, match="空"):
        tr.transcribe_file(audio, out_dir=out_dir, transcriber=FakeTranscriber(segments=[]))

    assert not (out_dir / "講義 第１回.txt").exists()
    assert not (out_dir / "講義 第１回.txt.part").exists()


def test_blank_segments_are_failure(audio, tmp_path):
    with pytest.raises(tr.TranscriptionError, match="空"):
        tr.transcribe_file(
            audio,
            out_dir=tmp_path / "transcripts",
            transcriber=FakeTranscriber(segments=[{"start": 0, "text": "   "}]),
        )


def test_transcriber_exception_is_wrapped(audio, tmp_path):
    with pytest.raises(tr.TranscriptionError, match="失敗"):
        tr.transcribe_file(
            audio,
            out_dir=tmp_path / "transcripts",
            transcriber=FakeTranscriber(error=RuntimeError("model boom")),
        )


def test_missing_input_raises(tmp_path):
    with pytest.raises(tr.TranscriptionError, match="見つかりません"):
        tr.transcribe_file(tmp_path / "nope.m4a", transcriber=FakeTranscriber())


def test_cli_json(tmp_path, capsys):
    audio = tmp_path / "a.m4a"
    audio.write_bytes(b"audio")
    import skills.university.transcribe as module

    original = module.transcribe_file
    module.transcribe_file = lambda *a, **k: tr.TranscriptionResult(Path("out.txt"), 1)
    try:
        rc = module.main([str(audio), "--json"])
    finally:
        module.transcribe_file = original

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"status": "transcribed", "output": "out.txt", "segment_count": 1}

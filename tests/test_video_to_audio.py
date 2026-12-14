import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from skills.media import video_to_audio as vta


class FakeRunner:
    def __init__(self, duration="12.5", audio=True, ffmpeg_rc=0, ffprobe_rc=0, bad_json=False):
        self.duration = duration
        self.audio = audio
        self.ffmpeg_rc = ffmpeg_rc
        self.ffprobe_rc = ffprobe_rc
        self.bad_json = bad_json
        self.ffmpeg_calls = 0
        self.ffprobe_calls = 0

    def __call__(self, cmd, **kwargs):
        self.calls = getattr(self, "calls", [])
        self.calls.append(cmd)
        program = Path(cmd[0]).name
        if program == "ffmpeg":
            self.ffmpeg_calls += 1
            if self.ffmpeg_rc != 0:
                return SimpleNamespace(returncode=self.ffmpeg_rc, stdout="", stderr="ffmpeg boom")
            Path(cmd[-1]).write_bytes(b"fake-audio")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if program == "ffprobe":
            self.ffprobe_calls += 1
            if self.ffprobe_rc != 0:
                return SimpleNamespace(returncode=self.ffprobe_rc, stdout="", stderr="probe boom")
            if self.bad_json:
                return SimpleNamespace(returncode=0, stdout="not json", stderr="")
            streams = [{"codec_type": "audio", "duration": self.duration}] if self.audio else []
            payload = {"streams": streams, "format": {"duration": self.duration}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        raise AssertionError(f"unexpected command: {cmd}")


@pytest.fixture
def video(tmp_path):
    p = tmp_path / "講義 第１回.mp4"
    p.write_bytes(b"video")
    return p


def test_convert_writes_m4a_atomically(video, tmp_path):
    out_dir = tmp_path / "audio"
    runner = FakeRunner()
    result = vta.convert(video, out_dir=out_dir, runner=runner)

    assert result.skipped is False
    assert result.output == out_dir / "講義 第１回.m4a"
    assert result.output.read_bytes() == b"fake-audio"
    assert result.duration_sec == 12.5
    assert list(out_dir.glob(".*.part.m4a")) == []

    ffmpeg_cmd = runner.calls[0]
    assert ffmpeg_cmd[0] == "ffmpeg"
    assert "-vn" in ffmpeg_cmd
    assert "-y" in ffmpeg_cmd
    assert ffmpeg_cmd[-1].endswith(".part.m4a")
    assert str(result.output) not in ffmpeg_cmd


def test_convert_defaults_next_to_video(video):
    result = vta.convert(video, runner=FakeRunner())
    assert result.output == video.with_suffix(".m4a")
    assert result.output.exists()


def test_existing_valid_output_is_skipped_without_force(video, tmp_path):
    out = tmp_path / "audio" / "講義 第１回.m4a"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"existing")
    runner = FakeRunner()

    result = vta.convert(video, out_dir=out.parent, runner=runner)

    assert result.skipped is True
    assert result.output == out
    assert out.read_bytes() == b"existing"
    assert runner.ffmpeg_calls == 0


def test_existing_invalid_output_requires_force(video, tmp_path):
    out = tmp_path / "audio" / "講義 第１回.m4a"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"broken")
    runner = FakeRunner(audio=False)

    with pytest.raises(vta.ConversionError, match="--force"):
        vta.convert(video, out_dir=out.parent, runner=runner)
    assert out.read_bytes() == b"broken"
    assert runner.ffmpeg_calls == 0


def test_force_overwrites_valid_output(video, tmp_path):
    out = tmp_path / "audio" / "講義 第１回.m4a"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"old")
    runner = FakeRunner()

    result = vta.convert(video, out_dir=out.parent, force=True, runner=runner)

    assert result.skipped is False
    assert out.read_bytes() == b"fake-audio"
    assert runner.ffmpeg_calls == 1


def test_ffmpeg_failure_leaves_no_output(video, tmp_path):
    out_dir = tmp_path / "audio"
    with pytest.raises(vta.ConversionError, match="ffmpeg"):
        vta.convert(video, out_dir=out_dir, runner=FakeRunner(ffmpeg_rc=1))

    assert not (out_dir / "講義 第１回.m4a").exists()
    assert list(out_dir.glob(".*.part.m4a")) == []


def test_probe_failure_leaves_no_output(video, tmp_path):
    out_dir = tmp_path / "audio"
    with pytest.raises(vta.ConversionError, match="音声ストリーム"):
        vta.convert(video, out_dir=out_dir, runner=FakeRunner(audio=False))

    assert not (out_dir / "講義 第１回.m4a").exists()
    assert list(out_dir.glob(".*.part.m4a")) == []


def test_missing_input_raises(tmp_path):
    with pytest.raises(vta.ConversionError, match="見つかりません"):
        vta.convert(tmp_path / "nope.mp4", runner=FakeRunner())


def test_validate_audio_rejects_bad_json(tmp_path):
    audio = tmp_path / "a.m4a"
    audio.write_bytes(b"x")
    with pytest.raises(vta.ConversionError, match="解析"):
        vta.validate_audio(audio, runner=FakeRunner(bad_json=True))


def test_validate_audio_rejects_missing_duration(tmp_path):
    audio = tmp_path / "a.m4a"
    audio.write_bytes(b"x")
    runner = FakeRunner()
    runner.duration = None
    with pytest.raises(vta.ConversionError, match="長さ"):
        vta.validate_audio(audio, runner=runner)


def test_cli_returns_nonzero_on_error(tmp_path, capsys):
    rc = vta.main([str(tmp_path / "nope.mp4")])
    assert rc == 1
    assert "エラー" in capsys.readouterr().err


def test_cli_json_error(tmp_path, capsys):
    rc = vta.main([str(tmp_path / "nope.mp4"), "--json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error"

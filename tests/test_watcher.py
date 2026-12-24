import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config import Settings
from services import downloads_watcher as dw
from services.lecture_pipeline import PipelineResult

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=downloads,
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def stat(size=10, mtime_ns=1, mtime=0.0):
    return SimpleNamespace(st_size=size, st_mtime_ns=mtime_ns, st_mtime=mtime)


def test_is_candidate(tmp_path):
    good = tmp_path / "Tp9.mp4"
    good.write_bytes(b"x")
    upper = tmp_path / "Tp10.MP4"
    upper.write_bytes(b"x")
    crdownload = tmp_path / "x.mp4.crdownload"
    crdownload.write_bytes(b"x")
    part = tmp_path / "x.mp4.part"
    part.write_bytes(b"x")
    hidden = tmp_path / ".x.mp4"
    hidden.write_bytes(b"x")
    other = tmp_path / "x.txt"
    other.write_bytes(b"x")

    assert dw.is_candidate(good)
    assert dw.is_candidate(upper)
    assert not dw.is_candidate(crdownload)
    assert not dw.is_candidate(part)
    assert not dw.is_candidate(hidden)
    assert not dw.is_candidate(other)
    assert not dw.is_candidate(tmp_path)


def test_wait_until_stable_returns_true():
    stats = iter([stat()] * 3)
    times = iter([30.0, 40.0, 50.0])
    assert dw.wait_until_stable(
        Path("x.mp4"),
        stable_checks=3,
        quiet_sec=30,
        now=lambda: next(times),
        stat_fn=lambda p: next(stats),
        sleep=lambda s: None,
        max_checks=5,
    )


def test_wait_until_stable_rejects_changing_size():
    sizes = [10, 11, 10]
    times = iter([30.0, 40.0, 50.0])
    stats = iter([stat(size=s) for s in sizes])
    assert not dw.wait_until_stable(
        Path("x.mp4"),
        quiet_sec=0,
        now=lambda: next(times),
        stat_fn=lambda p: next(stats),
        sleep=lambda s: None,
        max_checks=3,
    )


def test_wait_until_stable_requires_quiet_period():
    stats = iter([stat(mtime=100.0)] * 3)
    times = iter([110.0, 120.0, 129.0])
    assert not dw.wait_until_stable(
        Path("x.mp4"),
        stable_checks=3,
        quiet_sec=30,
        now=lambda: next(times),
        stat_fn=lambda p: next(stats),
        sleep=lambda s: None,
        max_checks=3,
    )


def test_wait_until_stable_rejects_empty_file():
    stats = iter([stat(size=0)] * 3)
    times = iter([30.0, 40.0, 50.0])
    assert not dw.wait_until_stable(
        Path("x.mp4"),
        quiet_sec=0,
        now=lambda: next(times),
        stat_fn=lambda p: next(stats),
        sleep=lambda s: None,
        max_checks=3,
    )


def test_wait_until_stable_missing_file():
    def missing(path):
        raise FileNotFoundError

    assert not dw.wait_until_stable(Path("x.mp4"), stat_fn=missing, sleep=lambda s: None)


class FakePipeline:
    def __init__(self, status="DONE", error=None):
        self.status = status
        self.error = error
        self.calls = []

    def __call__(self, path, **kwargs):
        self.calls.append((Path(path), kwargs))
        return PipelineResult(
            job_id="job",
            status=self.status,
            source=str(path),
            course_id="operating_system",
            error=self.error,
        )


def test_scan_only_processes_candidates(settings):
    (settings.downloads_dir / "a.mp4").write_bytes(b"a")
    (settings.downloads_dir / "b.crdownload").write_bytes(b"b")
    (settings.downloads_dir / "c.mp4.part").write_bytes(b"c")
    (settings.downloads_dir / ".hidden.mp4").write_bytes(b"h")
    (settings.downloads_dir / "d.MP4").write_bytes(b"d")
    (settings.downloads_dir / "sub").mkdir()

    pipeline = FakePipeline()
    watcher = dw.DownloadsWatcher(
        settings,
        pipeline_fn=pipeline,
        stable_fn=lambda *a, **k: True,
        quiet=True,
    )
    results = watcher.scan()

    assert [p.name for p, _ in pipeline.calls] == ["a.mp4", "d.MP4"]
    assert len(results) == 2
    assert pipeline.calls[0][1]["dry_run"] is False
    assert pipeline.calls[0][1]["move"] is False
    assert pipeline.calls[0][1]["settings"] is settings


def test_unresolved_file_is_logged_only_once(settings):
    source = settings.downloads_dir / "謎.mp4"
    source.write_bytes(b"video")
    pipeline = FakePipeline("NEEDS_REVIEW", error="unknown")
    watcher = dw.DownloadsWatcher(
        settings, pipeline_fn=pipeline, stable_fn=lambda *a, **k: True, quiet=True
    )

    watcher.scan()
    watcher.scan()
    assert len(pipeline.calls) == 1

    reloaded = dw.DownloadsWatcher(
        settings, pipeline_fn=pipeline, stable_fn=lambda *a, **k: True, quiet=True
    )
    reloaded.scan()
    assert len(pipeline.calls) == 1

    source.write_bytes(b"video-changed")
    watcher.scan()
    assert len(pipeline.calls) == 2


def test_watcher_auto_move_can_be_enabled_explicitly(settings):
    from dataclasses import replace

    (settings.downloads_dir / "a.mp4").write_bytes(b"a")
    pipeline = FakePipeline("DONE")
    watcher = dw.DownloadsWatcher(
        replace(settings, watcher_auto_move=True),
        pipeline_fn=pipeline,
        stable_fn=lambda *a, **k: True,
        quiet=True,
    )
    watcher.scan()
    assert pipeline.calls[0][1]["move"] is True


def test_done_file_is_processed_again_on_new_event(settings):
    source = settings.downloads_dir / "Tp9.mp4"
    source.write_bytes(b"video")
    pipeline = FakePipeline("DONE")
    watcher = dw.DownloadsWatcher(
        settings, pipeline_fn=pipeline, stable_fn=lambda *a, **k: True, quiet=True
    )

    watcher.scan()
    watcher.scan()
    assert len(pipeline.calls) == 2


def test_scan_passes_dry_run(settings):
    (settings.downloads_dir / "a.mp4").write_bytes(b"a")
    pipeline = FakePipeline("READY")
    watcher = dw.DownloadsWatcher(
        settings,
        dry_run=True,
        pipeline_fn=pipeline,
        stable_fn=lambda *a, **k: True,
        quiet=True,
    )
    watcher.scan()
    assert pipeline.calls[0][1]["dry_run"] is True


def test_scan_missing_downloads_dir(tmp_path):
    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "nope",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )
    watcher = dw.DownloadsWatcher(settings, quiet=True)
    assert watcher.candidates() == []


def test_shell_scripts_have_valid_syntax():
    for script in [
        REPO_ROOT / "services" / "downloads_watcher" / "service.sh",
        REPO_ROOT / "services" / "downloads_watcher" / "downloads_watcher.sh",
    ]:
        proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr


def test_watcher_cli_help():
    from ryotaos.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["watcher", "run", "--help"])
    assert exc.value.code == 0


def test_pipeline_exception_does_not_stop_scan(settings):
    (settings.downloads_dir / "a.mp4").write_bytes(b"a")
    (settings.downloads_dir / "b.mp4").write_bytes(b"b")
    calls = []

    def pipeline(path, **kwargs):
        calls.append(Path(path).name)
        raise RuntimeError("boom")

    watcher = dw.DownloadsWatcher(
        settings, pipeline_fn=pipeline, stable_fn=lambda *a, **k: True, quiet=True
    )
    assert watcher.scan() == []
    assert calls == ["a.mp4", "b.mp4"]


def test_watcher_status_on_non_darwin_is_explicit(settings):
    settings.log_file.parent.mkdir(parents=True)
    (settings.log_file.parent / dw.WATCHER_LOG_NAME).write_text("log\n", encoding="utf-8")

    result = dw.watcher_status(settings, platform="linux")

    assert result["supported"] is False
    assert result["state"] == "確認対象外"
    assert "launchd" in result["detail"]
    assert result["log_updated_at"] is not None


def test_watcher_status_parses_launchd_state(settings):
    def runner(command, **kwargs):
        assert command[-1] == f"gui/{dw.os.getuid()}/{dw.WATCHER_LABEL}"
        return subprocess.CompletedProcess(
            command,
            0,
            stdout="state = running\npid = 4242\nlast exit code = 0\n",
            stderr="",
        )

    result = dw.watcher_status(settings, platform="darwin", runner=runner)

    assert result["supported"] is True
    assert result["loaded"] is True
    assert result["state"] == "running"
    assert result["pid"] == 4242
    assert result["last_exit"] == 0


def test_watcher_status_unregistered(settings):
    def runner(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 1, stdout="", stderr="Could not find service"
        )

    result = dw.watcher_status(settings, platform="darwin", runner=runner)

    assert result["loaded"] is False
    assert result["state"] == "未登録"
    assert "Could not find" in result["detail"]

from __future__ import annotations

import socket

from core.config import Settings
from core.study import StudyStore
from ryotaos.cli import main


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_gui_check_without_databases(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert main(["gui", "--check"], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "GUI OK" in out
    assert "study=未作成" in out
    assert not cfg.data_root.exists()


def test_gui_check_with_database(tmp_path, capsys):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    StudyStore(cfg.data_root / "study.db").add_session(
        studied_on="2026-12-15", course="os", minutes=45
    )

    assert main(["gui", "--check", "--port", "0"], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "study=あり" in out
    assert "127.0.0.1:0" in out


def test_gui_rejects_remote_host_and_invalid_port(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert main(["gui", "--host", "0.0.0.0", "--check"], settings=cfg) == 2
    assert "loopback" in capsys.readouterr().err

    assert main(["gui", "--port", "70000", "--check"], settings=cfg) == 2
    assert "ポートが不正" in capsys.readouterr().err


def test_gui_allows_container_bind_only_for_wildcard(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            ["gui", "--host", "0.0.0.0", "--allow-container-bind", "--check"],
            settings=cfg,
        )
        == 0
    )
    captured = capsys.readouterr()
    assert "GUI OK" in captured.out
    assert "警告" in captured.err

    assert (
        main(
            ["gui", "--host", "192.168.1.10", "--allow-container-bind", "--check"],
            settings=cfg,
        )
        == 2
    )
    assert "loopback" in capsys.readouterr().err


def test_gui_domain_write_flag_is_loopback_only_and_exclusive(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            ["gui", "--host", "0.0.0.0", "--allow-container-bind", "--enable-domain-write"],
            settings=cfg,
        )
        == 2
    )
    assert "loopback" in capsys.readouterr().err

    assert (
        main(
            ["gui", "--enable-domain-write", "--enable-focus-write"],
            settings=cfg,
        )
        == 2
    )
    assert "同時に指定できません" in capsys.readouterr().err


def test_gui_reports_port_in_use_without_leaking_process(tmp_path, capsys):
    cfg = settings(tmp_path)
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        assert (
            main(
                ["gui", "--host", "127.0.0.1", "--port", str(port), "--enable-dry-run"],
                settings=cfg,
            )
            == 2
        )
    finally:
        holder.close()
    err = capsys.readouterr().err
    assert f"ポート {port} は既に使用されています" in err
    assert "既存の RyotaOS GUI" in err


def test_gui_university_write_flag_is_loopback_only_and_exclusive(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            ["gui", "--host", "0.0.0.0", "--allow-container-bind", "--enable-university-write"],
            settings=cfg,
        )
        == 2
    )
    assert "loopback" in capsys.readouterr().err

    assert (
        main(
            ["gui", "--enable-university-write", "--enable-dry-run"],
            settings=cfg,
        )
        == 2
    )
    assert "同時に指定できません" in capsys.readouterr().err

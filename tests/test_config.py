import json
from pathlib import Path

import pytest

from core.config import ConfigError, load_settings

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_defaults(tmp_path):
    settings = load_settings(env={}, repo_root=tmp_path)
    assert settings.data_root == (tmp_path / "data").resolve()
    assert settings.university_root == (tmp_path / "data" / "university").resolve()
    assert settings.watcher_auto_move is False
    assert settings.downloads_dir == (Path.home() / "Downloads").resolve()
    assert settings.courses_file == (tmp_path / "config" / "courses.json").resolve()
    assert settings.database == (tmp_path / "data" / "jobs.db").resolve()
    assert settings.poll_interval_sec == 10.0
    assert settings.stable_checks == 3
    assert settings.quiet_sec == 30.0
    assert settings.llm_enabled is True
    assert settings.ollama_base_url == "http://127.0.0.1:11434"
    assert settings.ollama_model == "qwen2.5-coder:14b"
    assert settings.llm_timeout_sec == 120.0
    assert settings.llm_max_tokens == 2048


def test_settings_file_and_env_override(tmp_path):
    config = tmp_path / "config" / "settings.json"
    config.parent.mkdir()
    config.write_text(
        json.dumps(
            {
                "data_root": "mydata",
                "university_root": "my_university",
                "downloads_dir": "~/DL",
                "courses_file": "my_courses.json",
                "database": "db/jobs.db",
                "log_file": "mylogs/app.log",
                "stability": {
                    "poll_interval_sec": 2,
                    "stable_checks": 5,
                    "quiet_sec": 7,
                },
                "watcher": {"auto_move": True},
                "llm": {
                    "enabled": False,
                    "base_url": "http://127.0.0.1:11500",
                    "model": "gemma2:2b",
                    "timeout_sec": 30,
                    "max_tokens": 512,
                },
            }
        ),
        encoding="utf-8",
    )

    settings = load_settings(
        config,
        env={
            "RYOTAOS_DATA_ROOT": str(tmp_path / "override"),
            "RYOTAOS_UNIVERSITY_ROOT": str(tmp_path / "university_override"),
        },
        repo_root=tmp_path,
    )
    assert settings.data_root == (tmp_path / "override").resolve()
    assert settings.university_root == (tmp_path / "university_override").resolve()
    assert settings.watcher_auto_move is True
    assert settings.downloads_dir == (Path.home() / "DL").resolve()
    assert settings.courses_file == (tmp_path / "my_courses.json").resolve()
    assert settings.database == (tmp_path / "db" / "jobs.db").resolve()
    assert settings.log_file == (tmp_path / "mylogs" / "app.log").resolve()
    assert settings.poll_interval_sec == 2.0
    assert settings.stable_checks == 5
    assert settings.quiet_sec == 7.0
    assert settings.llm_enabled is False
    assert settings.ollama_base_url == "http://127.0.0.1:11500"
    assert settings.ollama_model == "gemma2:2b"
    assert settings.llm_timeout_sec == 30.0
    assert settings.llm_max_tokens == 512


def test_default_settings_file_is_used_if_present(tmp_path):
    config = tmp_path / "config" / "settings.json"
    config.parent.mkdir()
    config.write_text('{"data_root": "custom"}', encoding="utf-8")
    settings = load_settings(env={}, repo_root=tmp_path)
    assert settings.data_root == (tmp_path / "custom").resolve()


def test_invalid_json_raises(tmp_path):
    config = tmp_path / "bad.json"
    config.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(config, env={}, repo_root=tmp_path)


def test_example_settings_loads(tmp_path):
    example = tmp_path / "config" / "settings.example.json"
    example.parent.mkdir()
    example.write_text(
        (REPO_ROOT / "config" / "settings.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    settings = load_settings(example, env={}, repo_root=tmp_path)
    assert settings.data_root == (tmp_path / "data").resolve()
    assert settings.university_root == (tmp_path / "data" / "university").resolve()
    assert settings.watcher_auto_move is False
    assert settings.database == (tmp_path / "data" / "jobs.db").resolve()


def test_university_root_env_overrides_settings_file(tmp_path):
    config = tmp_path / "settings.json"
    config.write_text(
        json.dumps({"university_root": "from_file"}, ensure_ascii=False),
        encoding="utf-8",
    )
    settings = load_settings(
        config,
        env={"RYOTAOS_UNIVERSITY_ROOT": str(tmp_path / "from_env")},
        repo_root=tmp_path,
    )
    assert settings.university_root == (tmp_path / "from_env").resolve()

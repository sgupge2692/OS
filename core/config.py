"""設定の読み込み。

個人パスは `config/settings.json` または環境変数で指定する。コードに絶対パスを
ハードコードしない。設定ファイルがない場合はリポジトリ内の既定値を使う。

環境変数:
    RYOTAOS_DATA_ROOT
    RYOTAOS_UNIVERSITY_ROOT
    RYOTAOS_DOWNLOADS_DIR
    RYOTAOS_COURSES_FILE
    RYOTAOS_DATABASE
    RYOTAOS_LOG_FILE
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class ConfigError(Exception):
    """設定の読み込み・検証の失敗。"""


@dataclass(frozen=True)
class Settings:
    repo_root: Path
    data_root: Path
    downloads_dir: Path
    courses_file: Path
    database: Path
    log_file: Path
    university_root: Path | None = None
    watcher_auto_move: bool = False
    poll_interval_sec: float = 10.0
    stable_checks: int = 3
    quiet_sec: float = 30.0
    llm_enabled: bool = True
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5-coder:14b"
    llm_timeout_sec: float = 120.0
    llm_max_tokens: int = 2048

    def __post_init__(self) -> None:
        if self.university_root is None:
            object.__setattr__(self, "university_root", self.data_root / "university")


def _expand(value: str | Path, base: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def _as_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def load_settings(
    path: str | Path | None = None,
    *,
    env: dict[str, str] | None = None,
    repo_root: Path | None = None,
) -> Settings:
    """設定を読み込む。path が None なら config/settings.json があれば使う。"""
    root = Path(repo_root) if repo_root else REPO_ROOT
    root = root.resolve()
    environ = os.environ if env is None else env

    config_path = Path(path).expanduser() if path else root / "config" / "settings.json"
    data: dict = {}
    if config_path.exists():
        try:
            with open(config_path, encoding="utf-8") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise ConfigError(f"設定ファイルを解析できません: {config_path}: {e}") from e
        if not isinstance(data, dict):
            raise ConfigError(f"設定ファイルの形式が不正です: {config_path}")

    data_root = _expand(environ.get("RYOTAOS_DATA_ROOT", data.get("data_root", "data")), root)
    university_raw = environ.get("RYOTAOS_UNIVERSITY_ROOT", data.get("university_root"))
    university_root = (
        data_root / "university"
        if university_raw is None
        else _expand(university_raw, root)
    )
    downloads = environ.get(
        "RYOTAOS_DOWNLOADS_DIR", data.get("downloads_dir", "~/Downloads")
    )
    courses = environ.get(
        "RYOTAOS_COURSES_FILE", data.get("courses_file", "config/courses.json")
    )
    database = environ.get("RYOTAOS_DATABASE", data.get("database", "data/jobs.db"))
    log_file = environ.get("RYOTAOS_LOG_FILE", data.get("log_file", "logs/ryotaos.log"))

    stability = data.get("stability") if isinstance(data.get("stability"), dict) else {}
    llm = data.get("llm") if isinstance(data.get("llm"), dict) else {}
    watcher = data.get("watcher") if isinstance(data.get("watcher"), dict) else {}

    return Settings(
        repo_root=root,
        data_root=data_root,
        downloads_dir=_expand(downloads, root),
        courses_file=_expand(courses, root),
        database=_expand(database, root),
        log_file=_expand(log_file, root),
        university_root=university_root,
        watcher_auto_move=_as_bool(watcher.get("auto_move"), False),
        poll_interval_sec=_as_float(stability.get("poll_interval_sec"), 10.0),
        stable_checks=_as_int(stability.get("stable_checks"), 3),
        quiet_sec=_as_float(stability.get("quiet_sec"), 30.0),
        llm_enabled=_as_bool(environ.get("RYOTAOS_LLM_ENABLED", llm.get("enabled")), True),
        ollama_base_url=str(
            environ.get("RYOTAOS_OLLAMA_URL", llm.get("base_url", "http://127.0.0.1:11434"))
        ),
        ollama_model=str(
            environ.get("RYOTAOS_OLLAMA_MODEL", llm.get("model", "qwen2.5-coder:14b"))
        ),
        llm_timeout_sec=_as_float(
            environ.get("RYOTAOS_LLM_TIMEOUT_SEC", llm.get("timeout_sec")), 120.0
        ),
        llm_max_tokens=_as_int(environ.get("RYOTAOS_LLM_MAX_TOKENS", llm.get("max_tokens")), 2048),
    )

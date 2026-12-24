"""Downloads Watcher

Downloads 直下の講義動画を検知し、完了を確認してから Lecture Pipeline に渡す。
1件処理するごとに状態を SQLite に残し、次の動画を待つ。

完了判定:
    - 一時ファイル (.crdownload / .download / .part / .tmp) は対象外
    - 10秒間隔×3回、サイズと更新時刻が同じ
    - かつ一定時間 (既定30秒) 更新されていない
    - 処理前に ffprobe 検証 (Pipeline 内) を行う

使い方:
    python -m ryotaos watcher run
    python -m ryotaos watcher run --once
    python -m ryotaos watcher run --dry-run --quiet
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from core.config import Settings, load_settings
from services.lecture_pipeline import PipelineResult, process_lecture

logger = logging.getLogger("ryotaos.watcher")

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".m4v", ".webm"}
TEMP_SUFFIXES = {".crdownload", ".download", ".part", ".tmp"}
WATCHER_LABEL = "com.ryotaos.downloads-watcher"
WATCHER_LOG_NAME = "downloads_watcher.log"
WATCHER_STATE_NAME = "watcher_state.json"


def _load_suppressed(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    suppressed = data.get("suppressed") if isinstance(data, dict) else None
    if not isinstance(suppressed, dict):
        return {}
    return {
        str(source): str(fingerprint)
        for source, fingerprint in suppressed.items()
        if isinstance(source, str) and isinstance(fingerprint, str)
    }


def _save_suppressed(path: Path, suppressed: dict[str, str]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_text(
            json.dumps({"suppressed": suppressed}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError as e:
        logger.warning("Watcher 状態を保存できません: %s (%s)", path, e)


def watcher_status(
    settings: Settings,
    *,
    platform: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict:
    """launchd の Watcher 状態を読み取る。状態確認以外の操作はしない。"""
    platform_value = sys.platform if platform is None else platform
    log_path = settings.log_file.parent / WATCHER_LOG_NAME
    result = {
        "label": WATCHER_LABEL,
        "supported": platform_value == "darwin",
        "loaded": False,
        "state": "確認対象外",
        "pid": None,
        "last_exit": None,
        "detail": "",
        "log_updated_at": (
            datetime.fromtimestamp(log_path.stat().st_mtime).isoformat(timespec="minutes")
            if log_path.exists()
            else None
        ),
    }
    if platform_value != "darwin":
        result["detail"] = "macOS launchd 以外では稼働状態を確認できません。"
        return result

    command = ["launchctl", "print", f"gui/{os.getuid()}/{WATCHER_LABEL}"]
    run = runner or subprocess.run
    try:
        completed = run(
            command,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        result["state"] = "確認失敗"
        result["detail"] = str(exc)
        return result

    if completed.returncode != 0:
        result["state"] = "未登録"
        result["detail"] = (completed.stderr or "").strip()[:200]
        return result

    result["loaded"] = True
    for line in completed.stdout.splitlines():
        name, separator, value = line.partition(" = ")
        if not separator:
            continue
        key = name.strip()
        value = value.strip()
        if key == "state":
            result["state"] = value
        elif key == "pid":
            try:
                result["pid"] = int(value)
            except ValueError:
                result["pid"] = value
        elif key == "last exit code":
            try:
                result["last_exit"] = int(value)
            except ValueError:
                result["last_exit"] = value
    if result["state"] == "確認対象外":
        result["state"] = "不明"
    return result


def is_candidate(path: Path) -> bool:
    """処理対象の動画ファイルか。"""
    if not path.is_file():
        return False
    if path.name.startswith("."):
        return False
    suffix = path.suffix.lower()
    if suffix in TEMP_SUFFIXES:
        return False
    if any(path.name.lower().endswith(s) for s in TEMP_SUFFIXES):
        return False
    return suffix in VIDEO_SUFFIXES


def _file_fingerprint(path: Path) -> str:
    stat = path.stat()
    return f"size={stat.st_size};mtime_ns={stat.st_mtime_ns}"


def wait_until_stable(
    path: Path,
    *,
    poll_interval: float = 10.0,
    stable_checks: int = 3,
    quiet_sec: float = 30.0,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
    stat_fn: Callable[[Path], os.stat_result] = os.stat,
    max_checks: int | None = None,
) -> bool:
    """サイズと更新時刻が連続して安定し、一定時間更新がなければ True。"""
    previous: tuple[int, int] | None = None
    stable_count = 0
    checks = 0
    while True:
        checks += 1
        if max_checks is not None and checks > max_checks:
            return False
        try:
            stat = stat_fn(path)
        except (FileNotFoundError, OSError):
            return False
        state = (stat.st_size, stat.st_mtime_ns)
        if state == previous:
            stable_count += 1
        else:
            previous = state
            stable_count = 1

        if (
            stable_count >= stable_checks
            and stat.st_size > 0
            and now() - stat.st_mtime >= quiet_sec
        ):
            return True
        sleep(poll_interval)


class DownloadsWatcher:
    def __init__(
        self,
        settings: Settings,
        *,
        dry_run: bool = False,
        quiet: bool = False,
        poll_interval: float | None = None,
        stable_checks: int | None = None,
        quiet_sec: float | None = None,
        pipeline_fn: Callable[..., PipelineResult] | None = None,
        stable_fn: Callable[..., bool] | None = None,
        auto_move: bool | None = None,
    ):
        self.settings = settings
        self.dry_run = dry_run
        self.quiet = quiet
        self.poll_interval = settings.poll_interval_sec if poll_interval is None else poll_interval
        self.stable_checks = settings.stable_checks if stable_checks is None else stable_checks
        self.quiet_sec = settings.quiet_sec if quiet_sec is None else quiet_sec
        self.pipeline_fn = pipeline_fn or process_lecture
        self.stable_fn = stable_fn or wait_until_stable
        # 原本の自動移動は明示設定なしでは無効。整理計画の承認後にのみ有効化する。
        self.auto_move = settings.watcher_auto_move if auto_move is None else auto_move
        self.state_path = settings.data_root / WATCHER_STATE_NAME
        # 未分類・失敗したファイルを、同じ内容のまま何度も再処理しない
        # (プロセス再起動後も繰り返さないよう状態を保存する)
        self._suppressed: dict[str, str] = _load_suppressed(self.state_path)

    def candidates(self) -> list[Path]:
        root = self.settings.downloads_dir
        if not root.is_dir():
            logger.warning("Downloads が見つかりません: %s", root)
            return []
        try:
            entries = list(root.iterdir())
        except OSError as e:
            logger.warning("Downloads を読めません: %s (%s)", root, e)
            return []
        return sorted((p for p in entries if is_candidate(p)), key=lambda p: p.name)

    def _print(self, result: PipelineResult) -> None:
        if self.quiet:
            return
        name = Path(result.source).name
        if result.status == "DONE":
            label = "スキップ(完了済み)" if result.skipped else "完了"
            print(f"{label}: {name} -> {result.course_id}")
        elif result.status == "READY":
            print(f"[dry-run] {name} -> {result.course_id}")
        else:
            print(f"{result.status}: {name}: {result.error}")
        for warning in result.warnings:
            print(f"警告: {warning}")

    def _set_suppressed(self, path: Path, fingerprint: str) -> None:
        self._suppressed[str(path)] = fingerprint
        if not self.dry_run:
            _save_suppressed(self.state_path, self._suppressed)

    def _clear_suppressed(self, path: Path) -> None:
        if self._suppressed.pop(str(path), None) is not None and not self.dry_run:
            _save_suppressed(self.state_path, self._suppressed)

    def handle(self, path: Path) -> PipelineResult | None:
        try:
            fingerprint = _file_fingerprint(path)
        except OSError:
            return None

        if self._suppressed.get(str(path)) == fingerprint:
            logger.debug("suppress repeated event: %s", path.name)
            return None

        if not self.stable_fn(
            path,
            poll_interval=self.poll_interval,
            stable_checks=self.stable_checks,
            quiet_sec=self.quiet_sec,
        ):
            return None

        try:
            result = self.pipeline_fn(
                path,
                settings=self.settings,
                dry_run=self.dry_run,
                move=self.auto_move,
            )
        except Exception as e:  # 1件の失敗で監視を止めない
            logger.exception("pipeline error: %s", path.name)
            self._set_suppressed(path, fingerprint)
            if not self.quiet:
                print(f"FAILED: {path.name}: {e}")
            return None

        if result.status in ("NEEDS_REVIEW", "FAILED"):
            self._set_suppressed(path, fingerprint)
        else:
            self._clear_suppressed(path)

        self._print(result)
        return result

    def scan(self) -> list[PipelineResult]:
        results = []
        for path in self.candidates():
            result = self.handle(path)
            if result is not None:
                results.append(result)
        return results

    def run(self) -> None:
        logger.info("監視開始: %s", self.settings.downloads_dir)
        self.scan()  # 監視開始前に置かれていた動画も処理する
        while True:
            time.sleep(self.poll_interval)
            self.scan()


def run_once(settings: Settings, **kwargs) -> list[PipelineResult]:
    watcher = DownloadsWatcher(settings, **kwargs)
    return watcher.scan()


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Downloads の講義動画を自動処理する")
    parser.add_argument("--once", action="store_true", help="1回だけスキャンして終了する")
    parser.add_argument("--dry-run", action="store_true", help="判定だけ行い、変換・移動しない")
    parser.add_argument("--quiet", action="store_true", help="標準出力を抑制する")
    parser.add_argument("--poll-interval", type=float, help="スキャン間隔(秒)")
    parser.add_argument("--stable-checks", type=int, help="安定とみなす連続観測回数")
    parser.add_argument("--quiet-secs", type=float, help="更新なしとみなす秒数")
    args = parser.parse_args(argv)

    settings = load_settings()
    watcher = DownloadsWatcher(
        settings,
        dry_run=args.dry_run,
        quiet=args.quiet,
        poll_interval=args.poll_interval,
        stable_checks=args.stable_checks,
        quiet_sec=args.quiet_secs,
    )
    if not args.once:
        watcher.run()
        return 0

    results = watcher.scan()
    return 0 if all(r.status in ("DONE", "READY") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

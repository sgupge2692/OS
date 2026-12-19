"""GUI App Builder の生成・レポート読み取り。

自然言語の仕様から既存 Web App Generator で専用ワークスペースへ生成し、
結果を読み取り専用で確認できるレポートとして保存する。
既存ワークスペースの上書き、外部公開、commit/push は行わない。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from agents.local_coding_agent import CodingAgentRunError, resolve_workspace, slugify
from core.config import Settings
from services.web_app_generator import (
    WebAppError,
    detect_web_app_kind,
    generate_web_app,
)

BUILDER_DIR_NAME = "builder"
MAX_SPEC_LENGTH = 2000
MAX_TITLE_LENGTH = 80
MAX_WORKSPACE_NAME_LENGTH = 80


class GuiBuilderError(Exception):
    """GUI App Builder の入力・生成エラー。"""


def _workspace_name(settings: Settings, requested: str | None, spec: str) -> str:
    raw = (requested or "").strip()
    if len(raw) > MAX_WORKSPACE_NAME_LENGTH:
        raise GuiBuilderError(
            f"ワークスペース名は{MAX_WORKSPACE_NAME_LENGTH}文字以内にしてください"
        )
    if raw:
        return slugify(raw, fallback="app")
    base = f"gui-builder-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    root = settings.data_root / "workspace"
    candidate = base
    suffix = 2
    while (root / candidate).exists():
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def _report_path(settings: Settings, workspace_name: str) -> Path:
    return settings.data_root / BUILDER_DIR_NAME / f"{workspace_name}-builder-report.json"


def run_gui_builder(
    settings: Settings,
    *,
    spec: str,
    title: str | None = None,
    workspace_name: str | None = None,
) -> dict:
    task = (spec or "").strip()
    if not task:
        raise GuiBuilderError("アプリ要件を入力してください")
    if len(task) > MAX_SPEC_LENGTH:
        raise GuiBuilderError(f"アプリ要件は{MAX_SPEC_LENGTH}文字以内にしてください")
    app_title = (title or "").strip()
    if len(app_title) > MAX_TITLE_LENGTH:
        raise GuiBuilderError(f"タイトルは{MAX_TITLE_LENGTH}文字以内にしてください")
    try:
        detect_web_app_kind(task)
    except WebAppError as exc:
        raise GuiBuilderError(str(exc)) from exc
    name = _workspace_name(settings, workspace_name, task)
    try:
        workspace = resolve_workspace(settings.data_root / "workspace", name, task)
    except CodingAgentRunError as exc:
        raise GuiBuilderError(str(exc)) from exc
    if any(workspace.iterdir()):
        raise GuiBuilderError(
            f"既存ワークスペースは変更しません: {workspace}（別のワークスペース名を指定してください）"
        )
    try:
        generated = generate_web_app(workspace, task, title=app_title or None)
    except WebAppError as exc:
        raise GuiBuilderError(str(exc)) from exc

    report = {
        "status": "completed",
        "generated_at": datetime.now(UTC).isoformat(),
        "spec": task,
        "title": generated.title,
        "kind": generated.kind,
        "workspace": str(workspace),
        "workspace_name": workspace.name,
        "files": list(generated.files),
        "screen_plan": dict(generated.screen_plan),
        "tests": {
            "status": "not_run",
            "backend": {"ok": None, "skipped": True},
            "frontend": {"ok": None, "skipped": True},
            "checks": [],
            "note": "GUIビルダーでは生成のみ実行します。テストは `code e2e` で実行できます。",
        },
        "auto_fix": {
            "enabled": False,
            "max_fixes": 0,
            "status": "not_run",
            "fixes": 0,
            "fixed_count": 0,
            "unfixed_count": 0,
            "history": [],
            "note": "GUIビルダーでは auto-fix を実行しません。`code e2e` のレポートで確認できます。",
        },
        "startup": {
            "status": "not_started",
            "url": None,
            "health": None,
            "note": "GUIビルダーではサーバーを起動しません。README の手順または `code e2e` で確認できます。",
        },
        "errors": [],
        "safety": {
            "workspace_isolated": True,
            "existing_project_modified": False,
            "commit_push_pr": False,
            "external_publish": False,
        },
    }
    report_file = _report_path(settings, workspace.name)
    try:
        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        raise GuiBuilderError(f"レポートを保存できません: {exc}") from exc
    report["report_file"] = str(report_file)
    return report


def latest_builder_report(settings: Settings) -> dict | None:
    directory = settings.data_root / BUILDER_DIR_NAME
    if not directory.exists():
        return None
    files = [path for path in directory.glob("*-builder-report.json") if path.is_file()]
    files.sort(key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
    for path in files:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            raw.setdefault("report_file", str(path))
            return raw
    return None

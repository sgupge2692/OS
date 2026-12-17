from __future__ import annotations

import json
import shutil
from types import SimpleNamespace

import pytest

from core.config import REPO_ROOT
from core.ios_readiness import check_iphone_readiness
from ryotaos.gui_cli import GuiError, run_gui


def test_real_repo_is_iphone_ready():
    report = check_iphone_readiness(REPO_ROOT)
    assert report["ready"] is True
    assert all(item["ok"] for item in report["checks"])
    assert report["policy"] == {
        "external_exposure_enabled": False,
        "auth_change_required": False,
        "loopback_only": True,
        "approval_flow_default_enabled": False,
        "offline_cache_enabled": False,
    }
    assert any("外部公開" in note for note in report["notes"])


def test_corrupted_assets_are_reported(tmp_path):
    shutil.copytree(REPO_ROOT / "services", tmp_path / "services")
    manifest = tmp_path / "services" / "gui_assets" / "manifest.webmanifest"
    manifest.write_text('{"name": "RyotaOS", "start_url": "https://evil"}', encoding="utf-8")
    sw = tmp_path / "services" / "gui_assets" / "sw.js"
    sw.write_text("self.addEventListener('fetch', () => caches.open('x'));", encoding="utf-8")
    report = check_iphone_readiness(tmp_path)
    assert report["ready"] is False
    failed = {item["name"] for item in report["checks"] if not item["ok"]}
    assert {"manifest", "service_worker", "no_external_assets"} <= failed


def test_missing_assets_are_not_ready(tmp_path):
    report = check_iphone_readiness(tmp_path)
    assert report["ready"] is False
    assert len(report["checks"]) == 6


def test_gui_readiness_cli_json(capsys):
    settings = SimpleNamespace(repo_root=REPO_ROOT)
    args = SimpleNamespace(
        host="127.0.0.1",
        port=8765,
        allow_container_bind=False,
        enable_dry_run=False,
        enable_focus_write=False,
        check=False,
        readiness=True,
        json=True,
    )
    assert run_gui(args, settings) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ready"] is True
    assert report["policy"]["loopback_only"] is True


def test_gui_readiness_rejects_non_loopback_host():
    settings = SimpleNamespace(repo_root=REPO_ROOT)
    args = SimpleNamespace(
        host="0.0.0.0",
        port=8765,
        allow_container_bind=False,
        enable_dry_run=False,
        enable_focus_write=False,
        check=False,
        readiness=True,
        json=False,
    )
    with pytest.raises(GuiError):
        run_gui(args, settings)

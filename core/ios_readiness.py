"""iPhone からローカル GUI を安全に使うための読み取り専用チェック。"""

from __future__ import annotations

import json
import struct
from pathlib import Path

REQUIRED_MANIFEST_KEYS = ("name", "short_name", "start_url", "scope", "display", "icons")
EXPECTED_ICONS = {
    "icon-192.png": 192,
    "icon-512.png": 512,
    "apple-touch-icon.png": 180,
}
EXTERNAL_MARKERS = ("http://", "https://")
POLICY_NOTES = (
    "外部公開・LAN 公開・認証方式の変更は行わない。接続経路はユーザーが管理する。",
    "承認フロー（Dry-run / Focus / ドメイン書き込み）は既定で無効で、loopback 限定の明示フラグが必要。",
    (
        "Service Worker はページ・API・個人データをキャッシュしない。"
        "到達できない場合は再起動案内ページのみ返し、オフライン閲覧は対象外。"
    ),
    "HTTPS が必要な場合はユーザー管理のトンネル等を使い、RyotaOS は証明書や公開設定を変更しない。",
)


def _png_size(path: Path) -> tuple[int, int] | None:
    try:
        data = path.read_bytes()[:24]
    except OSError:
        return None
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", data[16:24])


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": ok, "detail": detail}


def check_iphone_readiness(repo_root: Path) -> dict:
    root = repo_root.expanduser().resolve()
    assets = root / "services" / "gui_assets"
    checks: list[dict] = []

    manifest_path = assets / "manifest.webmanifest"
    manifest_ok = False
    manifest_detail = "manifest.webmanifest がありません"
    if manifest_path.is_file():
        try:
            raw = manifest_path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                missing = [key for key in REQUIRED_MANIFEST_KEYS if key not in parsed]
                external = any(marker in raw for marker in EXTERNAL_MARKERS)
                if missing:
                    manifest_detail = "必須キー不足: " + ", ".join(missing)
                elif external:
                    manifest_detail = "外部 URL が含まれています"
                elif parsed.get("display") != "standalone" or parsed.get("start_url") != "/":
                    manifest_detail = "standalone / start_url=/ ではありません"
                else:
                    manifest_ok = True
                    manifest_detail = "standalone、start_url=/、外部 URL なし"
            else:
                manifest_detail = "manifest が JSON オブジェクトではありません"
        except (OSError, json.JSONDecodeError) as exc:
            manifest_detail = f"manifest を解析できません: {exc}"
    checks.append(_check("manifest", manifest_ok, manifest_detail))

    icon_details: list[str] = []
    icons_ok = True
    for filename, expected in EXPECTED_ICONS.items():
        size = _png_size(assets / filename)
        if size != (expected, expected):
            icons_ok = False
            icon_details.append(f"{filename}: {size or 'なし'}")
        else:
            icon_details.append(f"{filename}: {expected}x{expected}")
    checks.append(_check("icons", icons_ok, " / ".join(icon_details)))

    sw_path = assets / "sw.js"
    sw_ok = False
    sw_detail = "sw.js がありません"
    if sw_path.is_file():
        sw_text = sw_path.read_text(encoding="utf-8")
        no_cache_write = "caches.open" not in sw_text
        has_fetch = "addEventListener(\"fetch\"" in sw_text or "addEventListener('fetch'" in sw_text
        has_cleanup = "caches.delete" in sw_text
        sw_ok = no_cache_write and has_fetch and has_cleanup
        sw_detail = (
            "キャッシュ書き込みなし・fetch 処理あり・既存キャッシュ削除あり"
            if sw_ok
            else "Service Worker の非キャッシュ方針を確認できません"
        )
    checks.append(_check("service_worker", sw_ok, sw_detail))

    pwa_path = assets / "pwa.js"
    pwa_ok = False
    pwa_detail = "pwa.js がありません"
    if pwa_path.is_file():
        pwa_text = pwa_path.read_text(encoding="utf-8")
        pwa_ok = "/sw.js" in pwa_text and (assets / "sw.js").is_file()
        pwa_detail = "同一オリジン /sw.js を登録" if pwa_ok else "Service Worker 登録を確認できません"
    checks.append(_check("pwa_registration", pwa_ok, pwa_detail))

    server_path = root / "services" / "gui_server.py"
    csp_ok = False
    csp_detail = "gui_server.py がありません"
    if server_path.is_file():
        server_text = server_path.read_text(encoding="utf-8")
        csp_ok = "default-src 'none'" in server_text and "Cache-Control" in server_text
        csp_detail = (
            "CSP default-src 'none' と Cache-Control を維持"
            if csp_ok
            else "CSP / Cache-Control の設定を確認できません"
        )
    checks.append(_check("csp_and_no_store", csp_ok, csp_detail))

    external_assets = []
    if manifest_path.is_file():
        text = manifest_path.read_text(encoding="utf-8")
        if any(marker in text for marker in EXTERNAL_MARKERS):
            external_assets.append("manifest.webmanifest")
    checks.append(
        _check(
            "no_external_assets",
            not external_assets,
            "外部 URL なし" if not external_assets else "外部 URL: " + ", ".join(external_assets),
        )
    )

    return {
        "ready": all(item["ok"] for item in checks),
        "repo_root": str(root),
        "checks": checks,
        "policy": {
            "external_exposure_enabled": False,
            "auth_change_required": False,
            "loopback_only": True,
            "approval_flow_default_enabled": False,
            "offline_cache_enabled": False,
        },
        "notes": list(POLICY_NOTES),
    }

from __future__ import annotations

import http.client
import json
import struct
import threading

import pytest

from core.config import Settings
from services.gui_server import create_server


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


@pytest.fixture
def server(tmp_path):
    (tmp_path / "data").mkdir()
    gui = create_server(settings(tmp_path), "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        yield gui
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def request(server, path, method="GET"):
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        connection.request(method, path, headers={"Host": f"{host}:{port}"})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_manifest_is_valid_and_installable(server):
    status, headers, body = request(server, "/manifest.webmanifest")
    assert status == 200
    assert headers["Content-Type"].startswith("application/manifest+json")
    assert headers["Cache-Control"] == "no-store"
    manifest = json.loads(body)
    assert manifest["name"] == "RyotaOS"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["lang"] == "ja"
    sizes = {icon["sizes"] for icon in manifest["icons"]}
    assert sizes == {"192x192", "512x512"}
    assert all(icon["src"].startswith("/static/") for icon in manifest["icons"])
    assert "https://" not in body.decode("utf-8")
    assert "http://" not in body.decode("utf-8")


def test_pwa_icons_are_png_with_expected_dimensions(server):
    for path, size in (
        ("/static/icon-192.png", 192),
        ("/static/icon-512.png", 512),
        ("/static/apple-touch-icon.png", 180),
    ):
        status, headers, body = request(server, path)
        assert status == 200
        assert headers["Content-Type"] == "image/png"
        assert headers["Cache-Control"] == "no-store"
        assert body[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = struct.unpack(">II", body[16:24])
        assert (width, height) == (size, size)


def test_service_worker_never_caches_personal_pages(server):
    status, headers, body = request(server, "/sw.js")
    assert status == 200
    assert headers["Content-Type"].startswith("text/javascript")
    assert headers["Cache-Control"] == "no-store"
    script = body.decode("utf-8")
    assert "self.addEventListener(\"fetch\"" in script
    assert "caches.open" not in script
    assert "cache.put" not in script
    assert "addAll" not in script
    assert "https://" not in script
    assert "http://" not in script


def test_pwa_registration_is_same_origin(server):
    status, headers, body = request(server, "/static/pwa.js")
    assert status == 200
    assert headers["Content-Type"].startswith("text/javascript")
    script = body.decode("utf-8")
    assert "serviceWorker" in script
    assert 'register("/sw.js"' in script
    assert "https://" not in script
    assert "http://" not in script


def test_pages_link_pwa_assets_and_keep_strict_csp(server):
    status, headers, body = request(server, "/focus")
    assert status == 200
    html = body.decode("utf-8")
    assert '<link rel="manifest" href="/manifest.webmanifest">' in html
    assert '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">' in html
    assert '<script src="/static/pwa.js" defer></script>' in html
    assert 'name="apple-mobile-web-app-capable" content="yes"' in html
    assert 'name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"' in html
    assert "@media (max-width: 480px)" in html
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp
    assert "script-src 'self'" in csp
    assert "worker-src 'self'" in csp
    assert "manifest-src 'self'" in csp
    assert "unsafe-eval" not in csp
    assert headers["Cache-Control"] == "no-store"


def test_assets_support_head_and_reject_missing(server):
    status, headers, body = request(server, "/manifest.webmanifest", method="HEAD")
    assert status == 200
    assert body == b""
    assert int(headers["Content-Length"]) > 0

    status, _, _ = request(server, "/static/missing.js")
    assert status == 404

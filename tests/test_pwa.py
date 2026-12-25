from __future__ import annotations

import http.client
import json
import shutil
import struct
import subprocess
import textwrap
import threading
from pathlib import Path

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
    sw_csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in sw_csp
    assert "connect-src 'self'" in sw_csp
    script = body.decode("utf-8")
    assert "self.addEventListener(\"fetch\"" in script
    assert "caches.open" not in script
    assert "cache.put" not in script
    assert "addAll" not in script
    assert "localStorage" not in script
    assert "sessionStorage" not in script
    assert "indexedDB" not in script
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
    assert "connect-src" not in csp
    assert "unsafe-eval" not in csp
    assert headers["Cache-Control"] == "no-store"


def test_assets_support_head_and_reject_missing(server):
    status, headers, body = request(server, "/manifest.webmanifest", method="HEAD")
    assert status == 200
    assert body == b""
    assert int(headers["Content-Length"]) > 0

    status, _, _ = request(server, "/static/missing.js")
    assert status == 404


def _run_service_worker(scenario):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node が必要です")
    script = Path(__file__).resolve().parents[1] / "services" / "gui_assets" / "sw.js"
    harness = textwrap.dedent(
        """
        const fs = require("fs");
        const vm = require("vm");
        const scriptPath = process.argv[1];
        const scenario = process.argv[2];
        const listeners = {};
        const fetchCalls = [];
        let cacheAccess = 0;
        const sandbox = {
          URL,
          Response,
          Promise,
          fetch(request) {
            fetchCalls.push({ url: request.url, method: request.method, mode: request.mode });
            if (scenario === "offline") {
              return Promise.reject(new TypeError("Load failed"));
            }
            return Promise.resolve(
              new Response("network-body", {
                status: 200,
                headers: { "Content-Type": "text/plain; charset=utf-8" },
              })
            );
          },
          caches: {
            keys() { cacheAccess += 1; return Promise.resolve([]); },
            delete() { cacheAccess += 1; return Promise.resolve(true); },
            open() { throw new Error("caches.open must not be used"); },
          },
          self: {
            location: { origin: "http://127.0.0.1:8765" },
            addEventListener(type, fn) { listeners[type] = fn; },
            skipWaiting() { return Promise.resolve(); },
            clients: { claim() { return Promise.resolve(); } },
          },
        };
        vm.createContext(sandbox);
        vm.runInContext(fs.readFileSync(scriptPath, "utf8"), sandbox);

        async function runFetchEvent(request) {
          let responded = null;
          listeners.fetch({
            request,
            respondWith(promise) { responded = promise; },
            waitUntil(promise) { return promise; },
          });
          if (responded === null) {
            return { intercepted: false };
          }
          const response = await responded;
          return {
            intercepted: true,
            status: response.status,
            contentType: response.headers.get("content-type") || "",
            cacheControl: response.headers.get("cache-control") || "",
            csp: response.headers.get("content-security-policy") || "",
            body: await response.text(),
          };
        }

        (async () => {
          const results = {};
          if (scenario === "api") {
            results.api = await runFetchEvent({
              method: "GET",
              url: "http://127.0.0.1:8765/healthz",
              mode: "cors",
              headers: { get: () => "application/json" },
            });
            results.post = await runFetchEvent({
              method: "POST",
              url: "http://127.0.0.1:8765/write/preview",
              mode: "cors",
              headers: { get: () => "application/x-www-form-urlencoded" },
            });
            results.crossOrigin = await runFetchEvent({
              method: "GET",
              url: "https://example.com/",
              mode: "navigate",
              headers: { get: () => "text/html" },
            });
          } else {
            results.navigation = await runFetchEvent({
              method: "GET",
              url: "http://127.0.0.1:8765/",
              mode: "navigate",
              headers: { get: () => "text/html" },
            });
          }
          console.log(JSON.stringify({ results, fetchCalls, cacheAccess }));
        })().catch((error) => {
          console.error(error);
          process.exit(1);
        });
        """
    )
    completed = subprocess.run(
        [node, "-e", harness, str(script), scenario],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return json.loads(completed.stdout)


def test_service_worker_navigation_passes_through_when_online():
    result = _run_service_worker("online")
    navigation = result["results"]["navigation"]
    assert navigation["intercepted"] is True
    assert navigation["status"] == 200
    assert navigation["body"] == "network-body"
    assert len(result["fetchCalls"]) == 1
    assert result["cacheAccess"] == 0


def test_service_worker_returns_offline_guidance_when_network_fails():
    result = _run_service_worker("offline")
    navigation = result["results"]["navigation"]
    assert navigation["intercepted"] is True
    assert navigation["status"] == 503
    assert navigation["contentType"].startswith("text/html")
    assert navigation["cacheControl"] == "no-store"
    assert "default-src 'none'" in navigation["csp"]
    assert "RyotaOS に接続できません" in navigation["body"]
    assert "--enable-domain-write" in navigation["body"]
    assert navigation["body"].count("http://") == 0
    assert "https://" not in navigation["body"]
    assert result["cacheAccess"] == 0


def test_service_worker_does_not_interfere_with_api_post_or_cross_origin():
    result = _run_service_worker("api")
    assert result["results"] == {
        "api": {"intercepted": False},
        "post": {"intercepted": False},
        "crossOrigin": {"intercepted": False},
    }
    assert result["fetchCalls"] == []
    assert result["cacheAccess"] == 0


def test_gui_serves_http_and_restarts_after_stop(tmp_path):
    cfg = settings(tmp_path)
    (tmp_path / "data").mkdir()
    first = create_server(cfg, "127.0.0.1", 0)
    port = first.server_address[1]
    thread = threading.Thread(target=first.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, body = request(first, "/healthz")
        assert status == 200
        assert body == b"ok\n"
        status, _, page = request(first, "/")
        assert status == 200
        assert "RyotaOS" in page.decode("utf-8")
    finally:
        first.shutdown()
        first.server_close()
        thread.join(timeout=5)

    with pytest.raises(OSError):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            connection.request("GET", "/healthz")
            connection.getresponse()
        finally:
            connection.close()

    second = create_server(cfg, "127.0.0.1", port)
    thread2 = threading.Thread(target=second.serve_forever, daemon=True)
    thread2.start()
    try:
        status, _, body = request(second, "/healthz")
        assert status == 200
        assert body == b"ok\n"
        status, _, page = request(second, "/")
        assert status == 200
        assert "RyotaOS" in page.decode("utf-8")
    finally:
        second.shutdown()
        second.server_close()
        thread2.join(timeout=5)
